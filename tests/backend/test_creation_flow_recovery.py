from __future__ import annotations

import json

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.creation_flow import CreationFlowService, digest
from test_creation_flow_safety import creation, save_brief


def receipt(sessions, sid, request_id):
    row = sessions.db.query_one(
        "SELECT result FROM agent_session_idempotency WHERE session_id=? AND key=?",
        (sid, "creation:" + request_id),
    )
    assert row is not None
    return json.loads(row["result"])


def seed_receipt(sessions, sid, request_id, action, run_id, **fields):
    stored = {"state": "pending", "action": action, "run_id": run_id, **fields}
    version = "a" * 64
    sessions.db.execute(
        "INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) VALUES(?,?,?,?,?)",
        (sid, "creation:" + request_id, digest({"source_version": version}), json.dumps(stored), "stamp"),
    )
    return version


def interrupt_result(monkeypatch, sessions, tool):
    original = sessions.append_event

    def append(session_id, run_id, event_type, payload=None):
        if event_type == "tool_result" and (payload or {}).get("tool") == tool:
            raise OSError("synthetic lost tool result")
        return original(session_id, run_id, event_type, payload)

    monkeypatch.setattr(sessions, "append_event", append)


def prohibit_dispatch(monkeypatch, sessions):
    def forbidden(*args, **kwargs):
        pytest.fail("Recovery must query existing effects, not dispatch tools or create tasks")

    monkeypatch.setattr(sessions, "call_tool", forbidden)
    monkeypatch.setattr(sessions.ctx.manager, "create", forbidden)


def reopen(creation):
    creation.sessions.db.close()
    sessions = creation.reopen()
    return sessions, CreationFlowService(sessions)


def recover_via_continue(flow, sid, request_id="recover-original"):
    current = flow.snapshot(sid)
    assert current["next_action"]["kind"] == "recover"
    response = flow.continue_flow(sid, current["source_version"], request_id)
    assert response["action"] == "recover"
    assert response["result"]["ok"] is True, response
    assert response["result"]["result"]["recovered"] == 1
    return response


def test_saved_plan_effect_recovers_after_result_event_loss_and_restart(creation, monkeypatch):
    sessions = creation.sessions
    save_brief(creation)
    interrupt_result(monkeypatch, sessions, "propose_plan")
    before = creation.flow.snapshot(creation.sid)
    with pytest.raises(OSError, match="lost tool result"):
        creation.flow.continue_flow(creation.sid, before["source_version"], "lost-plan")
    plan = sessions.current_plan(creation.sid)
    assert plan["revision"] == 1
    stored = receipt(sessions, creation.sid, "lost-plan")
    assert stored["state"] == "pending"
    assert stored["atomic_effect"] is True
    assert stored["effect"]["tool"] == "propose_plan"
    assert stored["effect"]["result"]["plan"] == plan
    assert stored["effect"]["result"]["validation"]["ok"] is True
    assert not sessions.db.query("SELECT 1 FROM agent_session_events WHERE event_type='tool_result'")
    restarted, flow = reopen(creation)
    prohibit_dispatch(monkeypatch, restarted)
    recovered = recover_via_continue(flow, creation.sid)
    assert recovered["flow"]["next_action"]["kind"] == "preview"
    replay = flow.continue_flow(creation.sid, before["source_version"], "lost-plan")
    assert replay["result"] == stored["effect"]
    assert receipt(restarted, creation.sid, "lost-plan")["state"] == "done"
    assert restarted.current_plan(creation.sid) == plan
    assert flow.recover(creation.sid)["ok"] is False
    assert len(restarted.db.query("SELECT * FROM agent_session_plans")) == 1
    assert restarted.db.query("SELECT * FROM tasks") == []


def setup_scan(creation, monkeypatch):
    sessions = creation.sessions
    asset = sessions.ctx.assets.require("asset-safety")
    sessions.db.execute(
        "UPDATE agent_sessions SET asset_manifest='',asset_manifest_revision=0,material_root=? WHERE session_id=?",
        (str(creation.root), creation.sid),
    )
    scans = []

    def scan(root, **kwargs):
        assert not sessions.db.in_transaction, "Filesystem scanning must occur outside the DB transaction"
        assert not sessions._lock._is_owned(), "Filesystem scanning must occur outside the session lock"
        scans.append(root)
        return {"state": "complete", "files": [asset], "normalized_root": root,
                "scanned": 1, "valid": 1, "failed": 0, "errors": [], "total_duration": 60}

    monkeypatch.setattr(sessions.ctx.assets, "scan_directory", scan)
    return scans


def test_manifest_effect_recovers_without_rescanning(creation, monkeypatch):
    sessions = creation.sessions
    save_brief(creation)
    scans = setup_scan(creation, monkeypatch)
    interrupt_result(monkeypatch, sessions, "inspect_materials")
    before = creation.flow.snapshot(creation.sid)
    assert before["next_action"]["kind"] == "inspect_materials"
    with pytest.raises(OSError, match="lost tool result"):
        creation.flow.continue_flow(creation.sid, before["source_version"], "lost-scan")
    manifest = sessions.manifest(creation.sid)
    stored = receipt(sessions, creation.sid, "lost-scan")
    assert manifest["revision"] == 1
    assert stored["effect"]["result"]["manifest_revision"] == 1
    assert stored["effect"]["result"]["assets"] == manifest["assets"]
    restarted, flow = reopen(creation)
    prohibit_dispatch(monkeypatch, restarted)
    recovered = recover_via_continue(flow, creation.sid)
    assert recovered["flow"]["next_action"]["kind"] == "propose_plan"
    replay = flow.continue_flow(creation.sid, before["source_version"], "lost-scan")
    assert replay["result"] == stored["effect"]
    assert restarted.manifest(creation.sid) == manifest
    assert len(scans) == 1


@pytest.mark.parametrize("action", ["propose_plan", "inspect_materials"])
def test_effect_write_failure_rolls_back_entity_and_allows_explicit_retry(creation, monkeypatch, action):
    sessions = creation.sessions
    save_brief(creation)
    if action == "inspect_materials":
        setup_scan(creation, monkeypatch)
    before_manifest = sessions.manifest(creation.sid)
    original_record = CreationFlowService.record_effect

    def fail_effect(flow, sid, run_id, tool, result):
        assert sessions._lock._is_owned()
        assert sessions.db.in_transaction
        original_record(flow, sid, run_id, tool, result)
        assert receipt(sessions, sid, "rollback-step").get("effect")
        raise OSError("synthetic effect transaction failure")

    monkeypatch.setattr(CreationFlowService, "record_effect", fail_effect)
    before = creation.flow.snapshot(creation.sid)
    with pytest.raises(OSError, match="effect transaction failure"):
        creation.flow.continue_flow(creation.sid, before["source_version"], "rollback-step")
    assert sessions.current_plan(creation.sid) is None
    assert sessions.manifest(creation.sid) == before_manifest
    assert "effect" not in receipt(sessions, creation.sid, "rollback-step")
    restarted, flow = reopen(creation)
    prohibit_dispatch(monkeypatch, restarted)
    recovered = recover_via_continue(flow, creation.sid)
    assert recovered["flow"]["next_action"]["kind"] == action
    replay = flow.continue_flow(creation.sid, before["source_version"], "rollback-step")
    assert replay["result"]["ok"] is False
    assert replay["result"]["result"]["code"] == "E_CREATION_INTERRUPTED"
    assert restarted.current_plan(creation.sid) is None
    assert restarted.manifest(creation.sid) == before_manifest


@pytest.mark.parametrize(("action", "tool"), [("preview", "render_preview"), ("prepare_render", "start_render")])
def test_confirmation_only_interruption_recovers_then_retries_confirmation(creation, monkeypatch, action, tool):
    sessions = creation.sessions
    save_brief(creation)
    sessions.build_plan(creation.sid, "strategy")
    if action == "prepare_render":
        output = creation.root / "completed-preview.mp4"
        output.write_bytes(b"synthetic preview ledger fixture")
        sessions.db.execute(
            "INSERT INTO tasks(task_id,type,state,request,result,created_at) VALUES(?,?,?,?,?,?)",
            ("preview-before-interruption", "mix", "succeeded", "{}",
             json.dumps({"output_files": [str(output)]}), "stamp"),
        )
        sessions.db.execute(
            "INSERT INTO agent_submission_intents(session_id,client_request_id,task_id,kind,plan_revision,state,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (creation.sid, "preview-before-interruption", "preview-before-interruption",
             "preview", 1, "submitted", "stamp", "stamp"),
        )
    tasks_before = [dict(row) for row in sessions.db.query("SELECT * FROM tasks")]

    def interrupt_confirmation(*args, **kwargs):
        raise OSError("synthetic interruption before confirmation insert")

    monkeypatch.setattr(sessions, "_create_confirmation", interrupt_confirmation)
    before = creation.flow.snapshot(creation.sid)
    assert before["next_action"]["kind"] == action
    with pytest.raises(OSError, match="before confirmation insert"):
        creation.flow.continue_flow(creation.sid, before["source_version"], "no-confirmation")
    pending = receipt(sessions, creation.sid, "no-confirmation")
    assert pending["state"] == "pending"
    assert pending["confirmation_only"] is True
    assert pending["atomic_effect"] is False
    assert sessions.db.query("SELECT * FROM agent_session_confirmations") == []
    restarted, flow = reopen(creation)
    with monkeypatch.context() as recovery_guard:
        prohibit_dispatch(recovery_guard, restarted)
        recovered = recover_via_continue(flow, creation.sid)
        assert recovered["flow"]["next_action"]["kind"] == action
        replay = flow.continue_flow(creation.sid, before["source_version"], "no-confirmation")
        assert replay["result"]["tool"] == tool
        assert replay["result"]["ok"] is False
        assert replay["result"]["result"]["code"] == "E_CREATION_INTERRUPTED"
        assert receipt(restarted, creation.sid, "no-confirmation")["state"] == "done"
        assert restarted.db.query("SELECT * FROM agent_session_confirmations") == []
    current = flow.snapshot(creation.sid)
    retry = flow.continue_flow(creation.sid, current["source_version"], "retry-confirmation-only")
    assert retry["result"]["ok"] is True
    assert retry["result"]["result"]["requires_confirmation"] is True
    confirmation = retry["result"]["result"]["confirmation"]
    assert confirmation["state"] == "pending"
    assert confirmation["action"] == tool
    replay = flow.continue_flow(creation.sid, current["source_version"], "retry-confirmation-only")
    assert replay["result"]["result"]["confirmation"]["confirmation_id"] == confirmation["confirmation_id"]
    assert len(restarted.db.query("SELECT * FROM agent_session_confirmations")) == 1
    assert [dict(row) for row in restarted.db.query("SELECT * FROM tasks")] == tasks_before


@pytest.mark.parametrize(("action", "tool"), [("preview", "render_preview"), ("prepare_render", "start_render")])
@pytest.mark.parametrize("reject", [False, True])
def test_unique_confirmation_recovers_without_approval_or_duplicate(creation, monkeypatch, action, tool, reject):
    sessions = creation.sessions
    save_brief(creation)
    sessions.build_plan(creation.sid, "strategy")
    if action == "prepare_render":
        output = creation.root / "preview-evidence.mp4"
        output.write_bytes(b"synthetic completed preview ledger; no renderer")
        sessions.db.execute(
            "INSERT INTO tasks(task_id,type,state,request,result,created_at) VALUES(?,?,?,?,?,?)",
            ("preview-fixture", "mix", "succeeded", "{}", json.dumps({"output_files": [str(output)]}), "stamp"),
        )
        sessions.db.execute(
            "INSERT INTO agent_submission_intents(session_id,client_request_id,task_id,kind,plan_revision,state,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (creation.sid, "preview-fixture", "preview-fixture", "preview", 1, "submitted", "stamp", "stamp"),
        )
    tasks_before = [dict(row) for row in sessions.db.query("SELECT * FROM tasks")]
    interrupt_result(monkeypatch, sessions, tool)
    before = creation.flow.snapshot(creation.sid)
    assert before["next_action"]["kind"] == action
    with pytest.raises(OSError, match="lost tool result"):
        creation.flow.continue_flow(creation.sid, before["source_version"], "lost-confirmation")
    stored = receipt(sessions, creation.sid, "lost-confirmation")
    confirmation = dict(sessions.db.query_one("SELECT * FROM agent_session_confirmations"))
    assert confirmation["run_id"] == stored["run_id"]
    assert confirmation["action"] == tool
    assert creation.flow.snapshot(creation.sid)["next_action"]["kind"] == "confirm"
    if reject:
        sessions.confirm(creation.sid, confirmation["confirmation_id"], "reject", confirmation["digest"], origin="ui")
    restarted, flow = reopen(creation)
    prohibit_dispatch(monkeypatch, restarted)
    if reject:
        recover_via_continue(flow, creation.sid)
    else:
        assert flow.recover(creation.sid)["result"]["recovered"] == 1
    replay = flow.continue_flow(creation.sid, before["source_version"], "lost-confirmation")
    recovered = replay["result"]["result"]
    assert recovered["confirmation"]["confirmation_id"] == confirmation["confirmation_id"]
    assert recovered["confirmation"]["state"] == ("rejected" if reject else "pending")
    assert recovered["requires_confirmation"] is (not reject)
    assert len(restarted.db.query("SELECT * FROM agent_session_confirmations")) == 1
    assert [dict(row) for row in restarted.db.query("SELECT * FROM tasks")] == tasks_before


@pytest.mark.parametrize("mismatch", ["session", "run", "action", "ambiguous"])
def test_confirmation_recovery_requires_unique_session_run_action(creation, monkeypatch, mismatch):
    sessions = creation.sessions
    save_brief(creation)
    seed_receipt(sessions, creation.sid, "original", "preview", "original-run")
    other = sessions.create_session("agent")["session"]["session_id"] if mismatch == "session" else creation.sid
    run_id = "other-run" if mismatch == "run" else "original-run"
    tool = "start_render" if mismatch == "action" else "render_preview"
    sessions._create_confirmation(other, run_id, tool, {"plan_revision": 0})
    if mismatch == "ambiguous":
        sessions._create_confirmation(other, run_id, tool, {"plan_revision": 0})
    prohibit_dispatch(monkeypatch, sessions)
    assert creation.flow.recover(creation.sid)["ok"] is False
    assert receipt(sessions, creation.sid, "original")["state"] == "pending"
    assert sessions.db.query("SELECT * FROM tasks") == []


def test_record_effect_scopes_receipts_to_session_and_run(creation):
    sessions = creation.sessions
    save_brief(creation)
    other = sessions.create_session("agent")["session"]["session_id"]
    for sid, request_id, run_id in ((creation.sid, "own", "shared-run"),
                                    (other, "other-session", "shared-run"),
                                    (creation.sid, "other-run", "different-run")):
        seed_receipt(sessions, sid, request_id, "propose_plan", run_id, atomic_effect=True)
    with sessions._lock, sessions.db.transaction():
        creation.flow.record_effect(creation.sid, "shared-run", "propose_plan", {"marker": "OWN_EFFECT"})
    assert receipt(sessions, creation.sid, "own")["effect"]["result"]["marker"] == "OWN_EFFECT"
    assert "effect" not in receipt(sessions, other, "other-session")
    assert "effect" not in receipt(sessions, creation.sid, "other-run")


def test_effect_tool_mismatch_is_not_replayed_as_success(creation, monkeypatch):
    sessions = creation.sessions
    save_brief(creation)
    seed_receipt(sessions, creation.sid, "mismatch", "propose_plan", "original-run", atomic_effect=True,
                 effect={"tool": "inspect_materials", "ok": True, "result": {"marker": "WRONG_TOOL"}})
    prohibit_dispatch(monkeypatch, sessions)
    assert creation.flow.recover(creation.sid)["ok"] is True
    result = receipt(sessions, creation.sid, "mismatch")["response"]["result"]
    assert result["ok"] is False
    assert result["result"]["code"] == "E_CREATION_INTERRUPTED"


def test_active_run_blocks_ui_recover_even_with_current_version(creation, monkeypatch):
    sessions = creation.sessions
    save_brief(creation)
    seed_receipt(sessions, creation.sid, "in-flight", "propose_plan", "original-run", atomic_effect=True)
    sessions._active[creation.sid] = "original-run"
    prohibit_dispatch(monkeypatch, sessions)
    before = receipt(sessions, creation.sid, "in-flight")
    current = creation.flow.snapshot(creation.sid)
    with pytest.raises(SessionError) as failure:
        creation.flow.continue_flow(creation.sid, current["source_version"], "ui-recover")
    assert failure.value.code in ("E_SESSION_BUSY", "E_CREATION_BLOCKED")
    assert receipt(sessions, creation.sid, "in-flight") == before


def test_unknown_analysis_without_effect_stays_pending_and_never_creates(creation, monkeypatch):
    from jiuri.analysis import store

    sessions = creation.sessions
    save_brief(creation)
    seed_receipt(sessions, creation.sid, "unknown-analysis", "analyze_reference", "original-run",
                 reference_asset_id="asset-safety", atomic_effect=False)
    looked_up = []

    def find(key):
        looked_up.append(key)
        return None

    monkeypatch.setattr(store, "find_by_client_request", find)
    prohibit_dispatch(monkeypatch, sessions)
    for index in range(3):
        current = creation.flow.snapshot(creation.sid)
        response = creation.flow.continue_flow(creation.sid, current["source_version"], f"query-{index}")
        assert response["result"]["ok"] is False
        assert receipt(sessions, creation.sid, "unknown-analysis")["state"] == "pending"
    assert looked_up == [f"agent:{creation.sid}:original-run:asset-safety"] * 3
