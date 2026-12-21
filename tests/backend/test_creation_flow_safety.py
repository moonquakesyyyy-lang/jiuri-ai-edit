from __future__ import annotations

import json
import socket
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.creation_flow import CreationFlowService
from jiuri.db import Database


@pytest.fixture
def creation(tmp_path, monkeypatch):
    def forbidden_io(*args, **kwargs):
        pytest.fail("安全回归禁止联网或提交渲染")

    monkeypatch.setattr(socket.socket, "connect", forbidden_io)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden_io)
    monkeypatch.setattr(socket, "create_connection", forbidden_io)
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    databases = []

    def open_service():
        database = Database(tmp_path / "safety.sqlite")
        databases.append(database)
        settings = SimpleNamespace(get=lambda key, default=None: default,
                                   output_dir=lambda: tmp_path / "outputs")
        assets = AssetStore(database, settings)
        context = SimpleNamespace(db=database, settings=settings, assets=assets, legacy=None,
                                  manager=SimpleNamespace(create=forbidden_io))
        sessions = AgentSessionService(context)
        context.agent_sessions = sessions
        return sessions

    sessions = open_service()
    session_id = sessions.create_session("agent", output_dir=str(tmp_path / "outputs"))["session"]["session_id"]
    source = tmp_path / "synthetic-source.mp4"
    source.write_bytes(b"metadata fixture; never rendered")
    sessions.db.execute(
        "INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        ("asset-safety", str(source), source.name, 60, 1920, 1080, 30, 1, "stamp"),
    )
    sessions._store_manifest(session_id, {"files": [sessions.ctx.assets.require("asset-safety")]})
    yield SimpleNamespace(sessions=sessions, sid=session_id, flow=CreationFlowService(sessions),
                          root=tmp_path, reopen=open_service)
    for database in databases:
        if not database.closed:
            database.close()


def save_brief(creation, **changes):
    service = creation.sessions._creation_briefs()
    current = service.get(creation.sid)
    content = dict(current["content"])
    if current["revision"] == 0:
        content.update(objective="展示绘本翻页细节", output_count=2,
                       target_duration_seconds=12.0, aspect_ratio="9:16")
    content.update(changes)
    return service.save(creation.sid, content, current["revision"], f"brief-{current['revision'] + 1}")


def build_plan(creation):
    return creation.sessions.build_plan(creation.sid, "strategy")


def step(flow, identifier):
    return next(item for item in flow["steps"] if item["id"] == identifier)


def capture_calls(monkeypatch, sessions):
    calls = []

    def dispatch(*args, **kwargs):
        calls.append((args, kwargs))
        return {"ok": True, "result": {}}

    monkeypatch.setattr(sessions, "call_tool", dispatch)
    return calls


def strings(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from strings(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from strings(child)
    elif isinstance(value, str):
        yield value


@pytest.mark.parametrize("changed", ["brief", "manifest"])
def test_changed_source_rejects_stale_continue_before_dispatch(creation, monkeypatch, changed):
    save_brief(creation)
    before = creation.flow.snapshot(creation.sid)
    if changed == "brief":
        save_brief(creation, objective="改为展示内页知识点")
    else:
        creation.sessions._store_manifest(creation.sid, {
            "files": [creation.sessions.ctx.assets.require("asset-safety")],
        })
    calls = capture_calls(monkeypatch, creation.sessions)
    with pytest.raises(SessionError) as failure:
        creation.flow.continue_flow(creation.sid, before["source_version"], "stale-source")
    assert failure.value.code == "E_CREATION_STALE"
    assert calls == []


@pytest.mark.parametrize("confirmation_state", ["pending", "submitting", "unknown"])
def test_confirmation_states_block_fresh_continue_dispatch(creation, monkeypatch, confirmation_state):
    save_brief(creation)
    build_plan(creation)
    confirmation = creation.sessions._create_confirmation(
        creation.sid, "", "render_preview", {"plan_revision": 1, "seconds": 10},
    )
    creation.sessions.db.execute(
        "UPDATE agent_session_confirmations SET state=? WHERE session_id=? AND confirmation_id=?",
        (confirmation_state, creation.sid, confirmation["confirmation_id"]),
    )
    calls = capture_calls(monkeypatch, creation.sessions)
    for request_id in ("fresh-one", "fresh-two"):
        current = creation.flow.snapshot(creation.sid)
        response = creation.flow.continue_flow(creation.sid, current["source_version"], request_id)
        assert response["action"] == "confirm"
    assert calls == []
    assert len(creation.sessions.db.query("SELECT * FROM agent_session_confirmations")) == 1


@pytest.mark.parametrize("intent_state", ["pending", "unknown"])
def test_unresolved_execution_blocks_ui_and_chat_continue(creation, monkeypatch, intent_state):
    save_brief(creation)
    build_plan(creation)
    creation.sessions.db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,state,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (creation.sid, "lost-execution", "preview", 1, intent_state, "stamp", "stamp"),
    )
    calls = capture_calls(monkeypatch, creation.sessions)
    current = creation.flow.snapshot(creation.sid)
    with pytest.raises(SessionError) as failure:
        creation.flow.continue_flow(creation.sid, current["source_version"], "fresh-ui")
    assert failure.value.code == "E_CREATION_BLOCKED"
    creation.sessions._active[creation.sid] = "fresh-chat"
    creation.sessions._run_turn(creation.sid, "fresh-chat", "继续")
    assert calls == []
    assert creation.sid not in creation.sessions._active


@pytest.mark.parametrize("route", ["ui", "chat"])
@pytest.mark.parametrize("restart", [False, True])
def test_lost_analysis_response_blocks_new_request_ids(creation, route, restart):
    save_brief(creation, workflow="replicate", reference_asset_id="asset-safety")
    submitted = []

    def lose_response(asset_id, mode, client_request_id):
        assert mode.offline_only is True
        submitted.append(client_request_id)
        raise OSError("synthetic response lost after analysis accepted")

    analysis = SimpleNamespace(create=lose_response, _public=lambda value: value)
    creation.sessions.ctx.analysis = analysis
    original = creation.flow.snapshot(creation.sid)
    with pytest.raises(OSError, match="response lost"):
        creation.flow.continue_flow(creation.sid, original["source_version"], "original-request")
    with pytest.raises(SessionError) as replay:
        creation.flow.continue_flow(creation.sid, original["source_version"], "original-request")
    assert replay.value.code == "E_CREATION_UNKNOWN"
    assert len(submitted) == 1
    if restart:
        creation.sessions.db.close()
        creation.sessions = creation.reopen()
        creation.sessions.ctx.analysis = analysis
        creation.flow = CreationFlowService(creation.sessions)
    if route == "ui":
        current = creation.flow.snapshot(creation.sid)
        try:
            creation.flow.continue_flow(creation.sid, current["source_version"], "fresh-ui")
        except SessionError as failure:
            assert failure.code in ("E_CREATION_BLOCKED", "E_CREATION_UNKNOWN")
        except OSError:
            pass
    else:
        creation.sessions._active[creation.sid] = "fresh-chat"
        creation.sessions._run_turn(creation.sid, "fresh-chat", "继续")
    assert len(submitted) == 1, f"未知拆解提交被再次调用，新幂等键为 {submitted}"


@pytest.mark.parametrize("had_brief", [False, True])
def test_unrelated_patch_cannot_rebind_old_plan_to_new_brief(creation, had_brief):
    if had_brief:
        save_brief(creation)
    original = build_plan(creation)
    new_brief = save_brief(creation, objective="新目标：全程展示内页", target_duration_seconds=24.0)
    assert step(creation.flow.snapshot(creation.sid), "plan")["state"] == "blocked"
    before = creation.sessions.db._conn.total_changes
    with pytest.raises(SessionError) as rejected:
        creation.sessions._apply_options(creation.sid, original["revision"], {"fps": 25})
    assert rejected.value.code == 'E_PLAN_INVALID'
    assert creation.sessions.db._conn.total_changes == before
    patched = creation.sessions.current_plan(creation.sid)
    assert patched == original
    assert patched["options"]["target_duration_seconds"] == original["options"]["target_duration_seconds"]
    binding = patched.get("source", {}).get("creation_brief_binding", {})
    assert binding.get("revision") != new_brief["revision"], (
        "只改 fps 的旧方案被标成符合新档案，时长和镜头仍沿用旧内容"
    )
    assert step(creation.flow.snapshot(creation.sid), "plan")["state"] == "blocked"


def test_reproposed_plan_uses_current_brief_when_user_has_no_numeric_override(creation):
    save_brief(creation)
    original = build_plan(creation)
    updated = save_brief(creation, output_count=5, target_duration_seconds=24.0, aspect_ratio="16:9")
    intent = creation.sessions._parse_intent(creation.sid, "按最新创作档案重新生成混剪方案", "regenerate")
    proposed = creation.sessions.call_tool(
        creation.sid, "propose_plan", {"mode": "strategy", "options": intent["options"]},
    )
    assert proposed["ok"] is True
    plan = proposed["result"]["plan"]
    assert plan["revision"] == original["revision"] + 1
    assert plan["source"]["creation_brief_binding"]["revision"] == updated["revision"]
    actual = {key: plan["options"][key] for key in ("output_count", "target_duration_seconds", "width", "height")}
    assert actual == {"output_count": 5, "target_duration_seconds": 24.0, "width": 1920, "height": 1080}


def test_flow_continue_rebuilds_plan_from_updated_brief(creation):
    save_brief(creation)
    build_plan(creation)
    save_brief(creation, output_count=5, target_duration_seconds=24.0)
    current = creation.flow.snapshot(creation.sid)
    response = creation.flow.continue_flow(creation.sid, current["source_version"], "regenerate-flow")
    assert response["result"]["ok"] is True
    plan = creation.sessions.current_plan(creation.sid)
    assert plan["options"]["output_count"] == 5
    assert plan["options"]["target_duration_seconds"] == 24


@pytest.mark.parametrize("analysis_state", ["running", "failed", "partial", "succeeded"])
def test_replicate_cannot_preview_strategy_plan_before_reference_mapping(creation, analysis_state):
    save_brief(creation, workflow="replicate", reference_asset_id="asset-safety")
    creation.sessions.append_event(creation.sid, "", "tool_result", {
        "tool": "analyze_reference", "ok": True, "result": {"analysis": {
            "analysis_id": "analysis-fixture", "reference_asset_id": "asset-safety", "state": analysis_state,
        }},
    })
    build_plan(creation)
    current = creation.flow.snapshot(creation.sid)
    if analysis_state != "succeeded":
        assert step(current, "reference")["state"] in ("running", "blocked")
    assert current["next_action"]["kind"] in ("observe", "open_reference"), (
        "复刻参考片尚未完成确认映射，普通 strategy 方案却解锁预览"
    )


def test_live_reference_change_invalidates_previously_read_flow(creation, monkeypatch):
    save_brief(creation, workflow="replicate", reference_asset_id="asset-safety")
    live = {"analysis_id": "analysis-live", "reference_asset_id": "asset-safety", "state": "running"}
    creation.sessions.append_event(creation.sid, "", "tool_result", {
        "tool": "analyze_reference", "ok": True, "result": {"analysis": dict(live)},
    })
    creation.sessions.ctx.analysis = SimpleNamespace(snapshot=lambda analysis_id: dict(live))
    before = creation.flow.snapshot(creation.sid)
    assert before["next_action"]["kind"] == "observe"
    live["state"] = "succeeded"
    after = creation.flow.snapshot(creation.sid)
    assert after["source_version"] != before["source_version"]
    assert after["next_action"]["kind"] == "open_reference"
    calls = capture_calls(monkeypatch, creation.sessions)
    with pytest.raises(SessionError) as stale:
        creation.flow.continue_flow(creation.sid, before["source_version"], "outdated-analysis")
    assert stale.value.code == "E_CREATION_STALE"
    assert calls == []


def test_live_reference_identity_mismatch_cannot_reuse_success_event(creation):
    save_brief(creation, workflow="replicate", reference_asset_id="asset-safety")
    creation.sessions.append_event(creation.sid, "", "tool_result", {
        "tool": "analyze_reference", "ok": True, "result": {"analysis": {
            "analysis_id": "analysis-mismatch", "reference_asset_id": "asset-safety", "state": "succeeded",
        }},
    })
    creation.sessions.ctx.analysis = SimpleNamespace(snapshot=lambda analysis_id: {
        "analysis_id": analysis_id, "reference_asset_id": "asset-other-project", "state": "succeeded",
    })
    current = creation.flow.snapshot(creation.sid)
    assert step(current, "reference")["state"] != "complete", (
        "实时分析身份与当前参考素材不一致，却继续采信历史成功事件"
    )
    _, context = creation.sessions._model_context(creation.sid, "核对复刻进度", "inspect-reference")
    assert step(context["creation_flow"], "reference")["state"] != "complete"


def test_successful_continue_replay_returns_original_result_without_new_dispatch(creation, monkeypatch):
    save_brief(creation)
    original = creation.flow.snapshot(creation.sid)
    first = creation.flow.continue_flow(creation.sid, original["source_version"], "completed-request")
    assert first["result"]["ok"] is True
    calls = capture_calls(monkeypatch, creation.sessions)
    replay = creation.flow.continue_flow(creation.sid, original["source_version"], "completed-request")
    assert replay["result"] == first["result"]
    assert creation.sessions.current_plan(creation.sid)["revision"] == 1
    assert calls == []


def test_changed_reference_cannot_reuse_previous_analysis(creation, monkeypatch):
    sessions = creation.sessions
    save_brief(creation, workflow="replicate", reference_asset_id="asset-safety")
    sessions.append_event(creation.sid, "", "tool_result", {
        "tool": "analyze_reference", "ok": True, "result": {"analysis": {
            "analysis_id": "analysis-old", "reference_asset_id": "asset-safety", "state": "succeeded",
        }},
    })
    other = {**sessions.ctx.assets.require("asset-safety"), "asset_id": "asset-new-reference"}
    sessions._store_manifest(creation.sid, {"files": [sessions.ctx.assets.require("asset-safety"), other]})
    save_brief(creation, reference_asset_id="asset-new-reference")
    current = creation.flow.snapshot(creation.sid)
    assert step(current, "reference")["state"] == "pending"
    assert current["next_action"]["kind"] == "analyze_reference"
    calls = capture_calls(monkeypatch, sessions)
    creation.flow.continue_flow(creation.sid, current["source_version"], "changed-reference")
    assert calls[0][0][1] == "analyze_reference"
    assert calls[0][0][2]["reference_asset_id"] == "asset-new-reference"


def test_failed_continue_is_not_reported_as_successful_run(creation, monkeypatch):
    save_brief(creation)
    monkeypatch.setattr(creation.sessions, "call_tool", lambda *args, **kwargs: {
        "ok": False, "error": {"code": "E_PLAN_INVALID", "message": "synthetic plan rejected"}, "result": {},
    })
    creation.sessions._active[creation.sid] = "failed-step"
    creation.sessions._run_turn(creation.sid, "failed-step", "继续")
    events = creation.sessions.events(creation.sid)
    terminal = [event for event in events if event["type"] in ("run_finished", "run_failed")]
    assert len(terminal) == 1
    assert terminal[0]["type"] == "run_failed" or terminal[0]["payload"].get("ok") is False


def test_flow_model_context_redacts_persisted_task_error_and_private_fields(creation):
    save_brief(creation)
    plan = build_plan(creation)
    key = "sk-syntheticFlowSafety123456"
    path = r"C:\FlowSafetyPrivate\project.mp4"
    message = f"输出失败 {key} {path}"
    creation.sessions.db.execute(
        "INSERT INTO tasks(task_id,type,state,request,error,created_at) VALUES(?,?,?,?,?,?)",
        ("task-safety", "mix", "failed", "{}", json.dumps({"message": message}), "stamp"),
    )
    creation.sessions.db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,task_id,kind,plan_revision,state,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (creation.sid, "task-safety", "task-safety", "render", plan["revision"], "submitted", "stamp", "stamp"),
    )
    _, state = creation.sessions._model_context(creation.sid, "讨论创作", "read-context")
    flow = state["creation_flow"]
    assert step(flow, "render")["state"] == "blocked"
    wire = "\n".join(strings(state))
    assert key not in wire and path not in wire and "FlowSafetyPrivate" not in wire
    encoded_flow = json.dumps(flow)
    for field in ("source_version", "confirmation_digest", "pending_confirmation_ids", '"path"'):
        assert field not in encoded_flow
    assert json.loads(creation.sessions.db.query_one("SELECT error FROM tasks WHERE task_id='task-safety'")["error"])["message"] == message
