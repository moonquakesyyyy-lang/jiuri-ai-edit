import json
import threading
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.agent_tool_policy import GROUP_LABELS, TOOL_GROUPS, UI_ONLY_TOOLS, discover_group, select_tools
from jiuri.agent_tool_registry import TOOLS
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database


@pytest.fixture
def policy(tmp_path, monkeypatch):
    database = Database(tmp_path / "policy.db")
    settings = Settings(tmp_path / "settings.json")
    assets = AssetStore(database, settings)
    sessions = AgentSessionService(SimpleNamespace(db=database, settings=settings, assets=assets, analysis=object()))
    sid = sessions.create_session("agent", material_root=str(tmp_path / "materials"),
                                  output_dir=str(tmp_path / "outputs"))["session"]["session_id"]
    monkeypatch.setattr(sessions, "get_session", lambda *args: pytest.fail("recursive get_session"))
    yield sessions, sid
    database.close()


def materials(sessions, sid):
    sessions._store_manifest(sid, {"files": [{"asset_id": "asset_one", "width": 320,
        "height": 240, "duration": 5, "has_audio": True, "path": "D:/private/media.mp4"}]})


def plan(sessions, sid):
    sessions._save_plan(sid, {"mode": "strategy", "shots": []}, "test", "test")


def intent(sessions, sid, state="submitted", task_id="task_policy", kind="render"):
    sessions.db.execute("INSERT INTO agent_submission_intents(session_id,client_request_id,kind,state,task_id,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (sid, "request_" + task_id, kind, state, task_id, "stamp", "stamp"))


def task(sessions, sid, state="succeeded", code="", task_id="task_policy", kind="mix", stage="done", bind=True):
    sessions.db.execute("INSERT INTO tasks(task_id,client_request_id,type,state,stage,request,error,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)", (task_id, "request_" + task_id, kind, state, stage, "{}",
                                  json.dumps({"code": code}), "stamp"))
    intent(sessions, sid, task_id=task_id, kind="speech_render" if kind == "speech_render" else "render")
    if bind:
        sessions._update(sid, task_binding=json.dumps({"system": "v2", "task_id": task_id}))


def confirmation(sessions, sid, state="pending", action="start_render", expires=""):
    sessions.db.execute("INSERT INTO agent_session_confirmations(session_id,confirmation_id,action,args,digest,state,"
        "created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)", (sid, "confirmation_one", action, "{}", "digest", state,
                                                        "stamp", expires))


def generation(sessions, sid, status, group="story", request_state="submitted"):
    table = "agent_story_generations" if group == "story" else "agent_speech_generations"
    sessions.db.execute(f"INSERT INTO {table}(generation_id,session_id,prepare_request_id,prepare_digest,status,"
        "record_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", ("generation_one", sid, "prepare_one", "digest",
        status, json.dumps({"request_state": request_state}), "stamp", "stamp"))


def reasons(result):
    return {item["tool"]: item["reason"] for item in result["unavailable"]}


def test_stage_changes_from_empty_to_materials_plan_result(policy):
    sessions, sid = policy
    empty = select_tools(sessions, sid, "")
    assert empty["stage"] == "empty"
    assert "discover_tools" in empty["tools"]
    assert "inspect_materials" in empty["tools"]
    assert not {"render_preview", "start_render"}.intersection(empty["tools"])
    materials(sessions, sid)
    assert select_tools(sessions, sid, "")["stage"] == "materials"
    plan(sessions, sid)
    planned = select_tools(sessions, sid, "")
    assert planned["stage"] == "plan"
    assert {"validate_plan", "render_preview", "start_render"} <= set(planned["tools"])
    task(sessions, sid)
    finished = select_tools(sessions, sid, "")
    assert finished["stage"] == "result"
    assert {"observe_execution", "open_result", "prepare_audio_post"} <= set(finished["tools"])


def test_groups_cover_registered_model_tools_and_have_labels():
    assert set(GROUP_LABELS) == set(TOOL_GROUPS)
    discovered = {name for group in TOOL_GROUPS for name in discover_group(group)}
    assert discovered == set(TOOLS) - UI_ONLY_TOOLS
    assert discover_group("unknown") == []
    assert discover_group({"tools": ["made_up"]}) == []


def test_ui_only_never_exposed_even_with_direct_request_and_all_groups(policy):
    sessions, sid = policy
    result = select_tools(sessions, sid, " ".join(UI_ONLY_TOOLS), groups=tuple(TOOL_GROUPS))
    assert not UI_ONLY_TOOLS.intersection(result["tools"])
    assert not UI_ONLY_TOOLS.intersection(reasons(result))


def test_discovery_does_not_register_model_supplied_names(policy, monkeypatch):
    sessions, sid = policy
    monkeypatch.setitem(TOOLS, "model_added_tool", {"read_only": True})
    result = select_tools(sessions, sid, "model_added_tool", groups=["model_added_tool", {"tool": "model_added_tool"}])
    assert "model_added_tool" not in result["tools"]
    assert "model_added_tool" not in discover_group("meta")


@pytest.mark.parametrize("text,group,tool_name", [
    ("切换口播配音", "speech", "prepare_speech_draft"),
    ("改做故事分镜", "story", "prepare_story_draft"),
    ("我要联网调研", "research", "research_web"),
    ("处理字幕", "subtitle", "get_subtitle_draft"),
    ("检查精剪", "precut", "get_precut_draft"),
])
def test_request_can_switch_workflows(policy, text, group, tool_name):
    sessions, sid = policy
    plan(sessions, sid)
    result = select_tools(sessions, sid, text)
    assert group in result["groups"]
    assert tool_name in result["tools"]


def test_discovered_group_has_same_prerequisites_and_no_retained_state(policy):
    sessions, sid = policy
    discovered = select_tools(sessions, sid, "", groups=("speech", "render"))
    assert "prepare_speech_draft" in discovered["tools"]
    assert "prepare_speech_generation" in reasons(discovered)
    assert "render_preview" in reasons(discovered)
    assert "speech" not in select_tools(sessions, sid, "")["groups"]
    assert "speech" in select_tools(sessions, sid, "", groups="speech")["groups"]


@pytest.mark.parametrize("state", ["pending", "unknown", "submitting", "future_state"])
def test_unresolved_intent_blocks_discovered_mutations_and_prioritizes_query(policy, state):
    sessions, sid = policy
    materials(sessions, sid)
    plan(sessions, sid)
    intent(sessions, sid, state=state, task_id="")
    result = select_tools(sessions, sid, "", groups=tuple(TOOL_GROUPS))
    assert result["stage"] == ("pending" if state in ("pending", "submitting") else "unknown")
    assert result["tools"][0] == "observe_execution"
    assert {"render_preview", "start_render", "prepare_story_draft", "prepare_speech_draft"} <= set(reasons(result))


@pytest.mark.parametrize("status", ["queued", "running", "unknown", "future_state"])
@pytest.mark.parametrize("group", ["story", "speech"])
def test_generation_state_is_local_and_queries_remain_available(policy, status, group):
    sessions, sid = policy
    generation(sessions, sid, status, group)
    result = select_tools(sessions, sid, "", groups=("story", "speech"))
    assert result["stage"] == ("pending" if status in ("queued", "running") else "unknown")
    observe = "observe_story_generation" if group == "story" else "observe_speech_generation"
    assert observe in result["tools"]
    assert "prepare_" + group + "_draft" in reasons(result)


def test_other_sessions_do_not_supply_state_tasks_or_discoveries(policy):
    sessions, sid = policy
    sessions.get_session = lambda *args: AgentSessionService.get_session(sessions, *args)
    other = sessions.create_session("agent")["session"]["session_id"]
    sessions.get_session = lambda *args: pytest.fail("recursive get_session")
    materials(sessions, other)
    plan(sessions, other)
    generation(sessions, other, "unknown")
    task(sessions, other)
    result = select_tools(sessions, sid, "", groups=("execution", "story"))
    assert result["stage"] == "empty"
    assert {"observe_execution", "open_result", "observe_story_generation"} <= set(reasons(result))


@pytest.mark.parametrize("state,code,allowed", [
    ("failed", "E_INTERRUPTED", True), ("failed", "E_BAD_INPUT", False),
    ("cancelled", "E_INTERRUPTED", False), ("interrupted", "E_INTERRUPTED", False),
])
def test_retry_only_exposes_interrupted_failed_jobs(policy, state, code, allowed):
    sessions, sid = policy
    task(sessions, sid, state=state, code=code)
    result = select_tools(sessions, sid, "重试任务")
    assert ("retry_execution" in result["tools"]) is allowed


def test_latest_analysis_status_wins_over_old_success(policy):
    sessions, sid = policy
    for state in ("succeeded", "running"):
        sessions.append_event(sid, "run-one", "tool_result", {"tool": "observe_reference", "ok": True,
            "result": {"analysis": {"analysis_id": "analysis_one", "state": state}}})
    result = select_tools(sessions, sid, "复刻")
    assert "observe_reference" in result["tools"]
    assert "prepare_reference_shot" in reasons(result)


def test_archived_project_only_exposes_read_tools(policy):
    sessions, sid = policy
    materials(sessions, sid)
    plan(sessions, sid)
    sessions.db.execute("UPDATE project_space_index SET archived=1 WHERE session_id=?", (sid,))
    result = select_tools(sessions, sid, "", groups=tuple(TOOL_GROUPS))
    assert result["stage"] == "archived"
    assert all(TOOLS[name]["read_only"] for name in result["tools"])
    assert "validate_plan" in result["tools"]
    assert "inspect_materials" in reasons(result)
    assert "start_render" in reasons(result)


def test_brief_selects_reference_without_events_or_request_text(policy):
    sessions, sid = policy
    sessions._creation_briefs().save(sid, {"workflow": "replicate"}, 0, "brief-one")
    result = select_tools(sessions, sid, "")
    assert "reference" in result["groups"]
    assert "analyze_reference" in reasons(result)


@pytest.mark.parametrize("binding", [False, True])
def test_speech_task_blocks_even_when_binding_or_task_id_is_missing(policy, binding):
    sessions, sid = policy
    task(sessions, sid, state="running", kind="speech_render", bind=binding)
    sessions.db.execute("UPDATE agent_submission_intents SET task_id='' WHERE session_id=?", (sid,))
    confirmation(sessions, sid, state="approved", action="speech_render")
    result = select_tools(sessions, sid, "", groups=("speech",))
    assert result["stage"] == "pending"
    assert "observe_speech_render" in result["tools"]
    assert "prepare_speech_draft" in reasons(result)


def test_no_task_queries_have_reasons_but_explicit_task_request_is_preserved(policy):
    sessions, sid = policy
    result = select_tools(sessions, sid, "查询任务并取消")
    assert {"observe_execution", "cancel_execution"} <= set(reasons(result))
    explicit = select_tools(sessions, sid, "查询并取消 task_explicit")
    assert {"observe_execution", "cancel_execution"} <= set(explicit["tools"])


def test_missing_root_has_actionable_reason(policy):
    sessions, sid = policy
    sessions._update(sid, material_root="")
    assert "inspect_materials" in reasons(select_tools(sessions, sid, ""))


def test_expired_confirmation_does_not_block_plan(policy):
    sessions, sid = policy
    plan(sessions, sid)
    confirmation(sessions, sid, expires="2000-01-01T00:00:00+00:00")
    assert select_tools(sessions, sid, "")["stage"] == "plan"


def test_selection_is_read_only_in_nested_database_transaction_without_session_lock(policy):
    sessions, sid = policy

    class ForbiddenLock:
        def __enter__(self):
            pytest.fail("policy acquired the session lock")

        def __exit__(self, *args):
            pass

    sessions._lock = ForbiddenLock()
    before = sessions.db._conn.total_changes
    with sessions.db.transaction():
        result = select_tools(sessions, sid, "")
    assert result["stage"] == "empty"
    assert sessions.db._conn.total_changes == before


def test_local_policy_never_probes_gateway_or_returns_paths_and_secrets(policy, monkeypatch):
    from jiuri.legacy_api import LegacyGateway

    sessions, sid = policy
    monkeypatch.setattr(LegacyGateway, "request", lambda *args, **kwargs: pytest.fail("network probe"))
    materials(sessions, sid)
    result = select_tools(sessions, sid, "故事口播精剪复刻", groups=tuple(TOOL_GROUPS))
    serialized = json.dumps(result, ensure_ascii=False)
    assert "D:/private" not in serialized
    assert set(result) == {"stage", "tools", "groups", "unavailable"}


def test_missing_session_preserves_server_error(policy):
    sessions, sid = policy
    with pytest.raises(SessionError) as error:
        select_tools(sessions, "missing", "")
    assert error.value.code == "E_SESSION_NOT_FOUND"


def test_long_history_queries_are_bounded_and_ignore_other_tools(policy):
    sessions, sid = policy
    payload = json.dumps({"tool": "inspect_materials", "ok": True, "result": {"path": "private"}})
    sessions.db.executemany("INSERT INTO agent_session_events(session_id,seq,run_id,event_type,payload,ts) "
        "VALUES(?,?,?,?,?,?)", [(sid, index + 100, "old", "tool_result", payload, "stamp") for index in range(1000)])
    queries = []
    sessions.db._conn.set_trace_callback(queries.append)
    try:
        result = select_tools(sessions, sid, "")
    finally:
        sessions.db._conn.set_trace_callback(None)
    event_query = next(query for query in queries if "SELECT payload FROM agent_session_events" in query)
    assert "LIMIT 64" in event_query and "json_extract(payload,'$.tool')" in event_query
    assert "reference" not in result["groups"]


def test_database_transaction_does_not_wait_for_other_thread_session_lock(policy):
    sessions, sid = policy
    locked = threading.Event()
    release = threading.Event()

    def hold_lock():
        with sessions._lock:
            locked.set()
            release.wait(5)

    worker = threading.Thread(target=hold_lock, daemon=True)
    worker.start()
    assert locked.wait(2)
    try:
        with sessions.db.transaction():
            assert select_tools(sessions, sid, "")["stage"] == "empty"
    finally:
        release.set()
        worker.join(2)
