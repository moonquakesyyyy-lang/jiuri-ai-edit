from __future__ import annotations

import copy
import json
import threading

import pytest

from agent_harness import (ask_confirmation, confirmation_row, intent_rows, persist_task,
                           session_with_plan, task_rows, tool)
from jiuri.agent_session_service import AgentSessionService, SessionError, _digest, _dumps


def _approve(service, sid, confirmation):
    return service.ctx.agent_sessions.confirm(
        sid, confirmation["confirmation_id"], "approve", confirmation["digest"])


def _parent(service, api, media, monkeypatch, kind="render", strategy=False):
    sid, plan = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    if strategy:
        plan = sessions.build_plan(sid, "strategy")
    calls = []

    def persist(request):
        calls.append(copy.deepcopy(request))
        task_id = "task_retry_%d" % (len(service.ctx.manager.store.list(limit=200)) + 1)
        persist_task(service.ctx.manager, request, task_id=task_id)
        return service.ctx.manager.snapshot(task_id), True

    monkeypatch.setattr(service.ctx.manager, "create", persist)
    if kind == "preview":
        result = sessions.call_tool(sid, "render_preview", {"explicit": True})["result"]
    else:
        result = _approve(service, sid, ask_confirmation(api, sid))["result"]
    task_id = result["task_id"]
    service.ctx.manager.store.update(
        task_id, state="failed", stage="interrupted", message="服务重启导致任务中断",
        error={"code": "E_INTERRUPTED", "message": "服务重启导致任务中断"})
    sessions._report_task_result(sid, service.ctx.manager.snapshot(task_id), kind)
    return sid, plan, task_id, calls


def _retry(service, sid, task_id):
    result = service.ctx.agent_sessions.call_tool(sid, "retry_execution", {"task_id": task_id})
    assert result["ok"], result
    return result["result"]


def _intent(service, sid, key):
    return next(row for row in intent_rows(service, sid) if row["client_request_id"] == key)


@pytest.mark.parametrize("kind", ["preview", "render"])
def test_same_plan_returns_original_failed_task_with_failure_note(
        service, api, media, monkeypatch, kind):
    sid, _, task_id, _ = _parent(service, api, media, monkeypatch, kind)
    manager = service.ctx.manager
    monkeypatch.setattr(manager, "create", lambda request: (
        manager.find_by_client_request(request["client_request_id"]), False))
    if kind == "preview":
        result = service.ctx.agent_sessions.call_tool(
            sid, "render_preview", {"explicit": True})["result"]
    else:
        result = _approve(service, sid, ask_confirmation(api, sid))["result"]
    assert result["task_id"] == task_id
    assert result["state"] == "failed" and result["created"] is False
    assert "失败" in result["note"]
    assert "已进入真实队列" not in result["note"]


@pytest.mark.parametrize("kind,strategy", [("preview", False), ("render", True)])
def test_retry_requires_confirmation_and_clones_only_request_key(
        service, api, media, monkeypatch, kind, strategy):
    sid, plan, parent, calls = _parent(service, api, media, monkeypatch, kind, strategy)
    sessions = service.ctx.agent_sessions
    original = copy.deepcopy(service.ctx.manager.snapshot(parent)["request"])
    manifest = copy.deepcopy(sessions.manifest(sid))
    pending = _retry(service, sid, parent)
    assert pending["requires_confirmation"] is True
    confirmation = pending["confirmation"]
    args = confirmation["args"]
    assert confirmation["action"] == "retry_execution"
    assert args["source_task_id"] == parent and args["kind"] == kind
    assert args["source_request"] == original
    assert args["source_request_digest"] == _digest(original)
    assert args["plan_digest"] == _digest(plan)
    assert args["manifest_digest"] == _digest(manifest)
    assert len(calls) == 1
    outcome = _approve(service, sid, confirmation)["result"]
    assert outcome["source_task_id"] == parent
    assert outcome["task_id"] != parent and outcome["created"] is True
    expected = {**original, "client_request_id": "agsess:%s:retry:%s" % (sid, parent)}
    assert calls[1] == expected
    assert len(expected["client_request_id"]) <= 64
    assert service.ctx.manager.snapshot(parent)["request"] == original
    assert sessions.current_plan(sid) == plan and sessions.manifest(sid) == manifest
    assert sessions.get_session(sid)["session"]["task_binding"]["task_id"] == outcome["task_id"]
    repeated = _retry(service, sid, parent)
    assert repeated["task_id"] == outcome["task_id"] and repeated["created"] is False
    assert len(calls) == 2


@pytest.mark.parametrize("same_confirmation", [False, True])
def test_concurrent_confirmations_reserve_exactly_one_child(
        service, api, media, monkeypatch, same_confirmation):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    first = _retry(service, sid, parent)["confirmation"]
    second = first if same_confirmation else _retry(service, sid, parent)["confirmation"]
    original_create = service.ctx.manager.create
    entered = threading.Event()
    release = threading.Event()

    def blocked(request):
        entered.set()
        assert release.wait(15)
        return original_create(request)

    monkeypatch.setattr(service.ctx.manager, "create", blocked)
    results = []

    def approve_first():
        try:
            results.append(("ok", _approve(service, sid, first)))
        except SessionError as exc:
            results.append(("error", exc.code))

    worker = threading.Thread(target=approve_first)
    worker.start()
    assert entered.wait(15)
    try:
        if same_confirmation:
            with pytest.raises(SessionError) as exc:
                _approve(service, sid, second)
            assert exc.value.code == "E_CONFIRMATION_IN_FLIGHT"
        else:
            result = _approve(service, sid, second)["result"]
            assert result["state"] == "unknown" and result["found"] is False
            assert result["source_task_id"] == parent
        pending = _retry(service, sid, parent)
        assert pending["state"] == "unknown" and pending["found"] is False
    finally:
        release.set()
        worker.join(20)
    assert results[0][0] == "ok", results
    child = results[0][1]["result"]
    assert len(calls) == 2
    assert len(task_rows(service, child["client_request_id"])) == 1
    assert _retry(service, sid, parent)["task_id"] == child["task_id"]


@pytest.mark.parametrize("recovery", ["observe", "restart", "retry"])
def test_accepted_response_loss_recovers_child_without_resubmit(
        service, api, media, monkeypatch, recovery):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    confirmation = _retry(service, sid, parent)["confirmation"]
    create = service.ctx.manager.create
    accepted = []

    def lose_response(request):
        task, _ = create(request)
        accepted.append(task["task_id"])
        raise TimeoutError("response lost")

    monkeypatch.setattr(service.ctx.manager, "create", lose_response)
    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_EXECUTION_UNKNOWN"
    before = [row for row in intent_rows(service, sid) if row["task_id"] != parent][0]
    assert before["state"] == "unknown"
    monkeypatch.setattr(service.ctx.manager, "create", lambda _: pytest.fail("duplicate submit"))
    sessions = service.ctx.agent_sessions
    if recovery == "restart":
        sessions = AgentSessionService(service.ctx)
        sessions.recover_task_results()
        result = sessions.get_session(sid)["session"]["task_binding"]
    elif recovery == "retry":
        result = _retry(service, sid, parent)
    else:
        result = sessions.call_tool(sid, "observe_execution", {})["result"]
    assert result["task_id"] == accepted[0]
    assert len(calls) == 2 and len(task_rows(service, before["client_request_id"])) == 1
    assert json.loads(confirmation_row(service, sid, confirmation["confirmation_id"])["request_body"])[
        "client_request_id"] == before["client_request_id"]


def test_claim_crash_preserves_pending_and_different_confirmation_cannot_resubmit(
        service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    first = _retry(service, sid, parent)["confirmation"]
    second = _retry(service, sid, parent)["confirmation"]
    claim = sessions._claim_confirmation(sid, first["confirmation_id"], first["digest"], "approve")
    assert claim["intent_owned"] is True
    before = _intent(service, sid, first["args"]["client_request_id"])
    assert before["state"] == "pending" and before["task_id"] == ""
    fresh = AgentSessionService(service.ctx)
    monkeypatch.setattr(service.ctx.manager, "create", lambda _: pytest.fail("crash resubmit"))
    repeated = fresh.call_tool(sid, "retry_execution", {"task_id": parent})["result"]
    assert repeated["state"] == "unknown" and repeated["found"] is False
    result = fresh.confirm(sid, second["confirmation_id"], "approve", second["digest"])["result"]
    assert result["state"] == "unknown"
    assert _intent(service, sid, first["args"]["client_request_id"]) == before
    assert len(calls) == 1


@pytest.mark.parametrize("state", ["pending", "unknown", "submitted"])
def test_existing_unresolved_intent_is_not_overwritten_or_resubmitted(
        service, api, media, monkeypatch, state):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    confirmation = _retry(service, sid, parent)["confirmation"]
    sessions._claim_confirmation(sid, confirmation["confirmation_id"], confirmation["digest"], "approve")
    key = confirmation["args"]["client_request_id"]
    service.ctx.db.execute("UPDATE agent_submission_intents SET state=? WHERE client_request_id=?", (state, key))
    before = _intent(service, sid, key)
    monkeypatch.setattr(service.ctx.manager, "create", lambda _: pytest.fail("unresolved submit"))
    result = _retry(service, sid, parent)
    assert result["state"] == "unknown" and result["client_request_id"] == key
    assert _intent(service, sid, key) == before and len(calls) == 1


@pytest.mark.parametrize("change", ["plan", "plan_body", "manifest", "manifest_body", "dir", "source", "terminal"])
def test_retry_confirmation_revalidates_current_snapshot(
        service, api, media, monkeypatch, tmp_path, change):
    sid, plan, parent, calls = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    confirmation = _retry(service, sid, parent)["confirmation"]
    if change == "plan":
        sessions._apply_options(sid, plan["revision"], {"fps": 25})
    elif change == "plan_body":
        plan["options"]["fps"] = 25
        service.ctx.db.execute("UPDATE agent_session_plans SET plan=? WHERE session_id=?", (_dumps(plan), sid))
    elif change == "manifest":
        tool(api, sid, "inspect_materials", {"root": str(media["a"].parent), "max_depth": 0})
    elif change == "manifest_body":
        manifest = sessions.manifest(sid)
        manifest["assets"][0]["name"] = "changed"
        service.ctx.db.execute("UPDATE agent_sessions SET asset_manifest=? WHERE session_id=?", (_dumps(manifest), sid))
    elif change == "dir":
        service.ctx.db.execute("UPDATE agent_sessions SET output_dir=? WHERE session_id=?", (str(tmp_path / "moved"), sid))
    elif change == "source":
        request = service.ctx.manager.snapshot(parent)["request"]
        request["options"]["fps"] = 25
        service.ctx.manager.store.update(parent, request=request)
    else:
        service.ctx.manager.store.update(parent, state="queued", error=None)
    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code in ("E_CONFIRMATION_STALE", "E_RETRY_UNAVAILABLE")
    assert len(calls) == 1
    assert len(intent_rows(service, sid)) == 1


def test_cross_session_and_unowned_tasks_are_rejected(service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    other, _ = session_with_plan(api, media)
    result = service.ctx.agent_sessions.call_tool(other, "retry_execution", {"task_id": parent})
    assert result["ok"] is False and result["result"]["code"] == "E_RETRY_UNAVAILABLE"
    confirmation = _retry(service, sid, parent)["confirmation"]
    with pytest.raises(SessionError) as exc:
        _approve(service, other, confirmation)
    assert exc.value.code == "E_CONFIRMATION_NOT_FOUND"
    assert len(calls) == 1


@pytest.mark.parametrize("state,code", [("running", None), ("succeeded", None), ("cancelled", "E_CANCELLED"),
                                       ("failed", "E_ENGINE")])
def test_only_interrupted_failure_can_be_retried(service, api, media, monkeypatch, state, code):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    service.ctx.manager.store.update(parent, state=state, error={"code": code})
    result = service.ctx.agent_sessions.call_tool(sid, "retry_execution", {"task_id": parent})
    assert result["ok"] is False and result["result"]["code"] == "E_RETRY_UNAVAILABLE"
    assert len(calls) == 1


def test_failed_child_builds_next_attempt_and_old_parent_returns_existing_child(
        service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch, strategy=True)
    first = _approve(service, sid, _retry(service, sid, parent)["confirmation"])["result"]
    child = first["task_id"]
    service.ctx.manager.store.update(child, state="failed", stage="interrupted",
                                     error={"code": "E_INTERRUPTED", "message": "interrupted"})
    second = _approve(service, sid, _retry(service, sid, child)["confirmation"])["result"]
    assert second["task_id"] not in (parent, child)
    assert second["client_request_id"] == "agsess:%s:retry:%s" % (sid, child)
    assert second["source_task_id"] == child
    assert calls[0]["seed"] == calls[1]["seed"] == calls[2]["seed"]
    repeated = _retry(service, sid, parent)
    assert repeated["task_id"] == child and repeated["state"] == "failed"
    assert "失败" in repeated["note"] and len(calls) == 3


@pytest.mark.parametrize("change", ["digest", "type", "manifest_revision", "missing_material", "limits"])
def test_prepare_rejects_changed_or_invalid_source(service, api, media, monkeypatch, change):
    sid, plan, parent, calls = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    if change == "digest":
        service.ctx.db.execute("UPDATE agent_submission_intents SET request_digest='broken' WHERE session_id=?", (sid,))
    elif change == "type":
        task = service.ctx.manager.snapshot(parent)
        task["request"]["type"] = "hypit"
        service.ctx.manager.store.update(parent, type="hypit", request=task["request"])
        service.ctx.db.execute("UPDATE agent_submission_intents SET request_digest=? WHERE session_id=?",
                               (_digest(task["request"]), sid))
    elif change == "manifest_revision":
        service.ctx.db.execute("UPDATE agent_sessions SET asset_manifest_revision=9 WHERE session_id=?", (sid,))
    elif change == "missing_material":
        assets = sessions._assets_by_id(sid)
        for asset in assets.values():
            asset["path"] = "X:/not-present/retry.mp4"
        monkeypatch.setattr(sessions, "_assets_by_id", lambda _: assets)
    else:
        monkeypatch.setattr(sessions, "validate_plan", lambda *_: {"ok": False, "blockers": ["超过本地限额"]})
    result = sessions.call_tool(sid, "retry_execution", {"task_id": parent})
    assert result["ok"] is False
    assert result["result"]["code"] in ("E_RETRY_UNAVAILABLE", "E_CONFIRMATION_STALE", "E_PLAN_INVALID")
    assert sessions.pending_confirmations(sid) == [] and len(calls) == 1


def test_expired_retry_confirmation_cannot_submit(service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    confirmation = _retry(service, sid, parent)["confirmation"]
    expired = "2000-01-01T00:00:00+00:00"
    digest = sessions._digest_of(sessions._row(sid), "retry_execution", confirmation["args"], expired)
    service.ctx.db.execute("UPDATE agent_session_confirmations SET expires_at=?,digest=? WHERE confirmation_id=?",
                           (expired, digest, confirmation["confirmation_id"]))
    with pytest.raises(SessionError) as exc:
        sessions.confirm(sid, confirmation["confirmation_id"], "approve", digest)
    assert exc.value.code == "E_CONFIRMATION_EXPIRED" and len(calls) == 1


@pytest.mark.parametrize("found", [False, True])
def test_other_unknown_intent_is_queried_before_old_parent_retry(
        service, api, media, monkeypatch, found):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    confirmation = _retry(service, sid, parent)["confirmation"]
    request = copy.deepcopy(service.ctx.manager.snapshot(parent)["request"])
    request["client_request_id"] = "another-unresolved-request"
    service.ctx.db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,request_digest,"
        "state,created_at,updated_at) VALUES(?,?,?,?,?,'unknown','2099','2099')",
        (sid, request["client_request_id"], "preview", 1, _digest(request)))
    if found:
        persist_task(service.ctx.manager, request, "task_later_unknown")
    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_EXECUTION_UNKNOWN"
    result = _retry(service, sid, parent)
    assert result["client_request_id"] == request["client_request_id"]
    if found:
        assert result["task_id"] == "task_later_unknown" and result["observed"] == "recovered"
    else:
        assert result["observed"] == "unknown" and result["found"] is False
    assert len(calls) == 1


def test_strategy_normal_repeat_preserves_original_seed_then_allows_retry(
        service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch, strategy=True)
    original = copy.deepcopy(service.ctx.manager.snapshot(parent)["request"])
    original_intent = intent_rows(service, sid)[0]
    repeated = _approve(service, sid, ask_confirmation(api, sid))["result"]
    assert repeated["task_id"] == parent and repeated["created"] is False
    preserved = _intent(service, sid, original["client_request_id"])
    assert preserved["request_digest"] == _digest(original)
    assert preserved["confirmation_id"] == original_intent["confirmation_id"]
    retried = _approve(service, sid, _retry(service, sid, parent)["confirmation"])["result"]
    assert retried["task_id"] != parent and len(calls) == 2
    assert calls[1]["seed"] == original["seed"]


def test_concurrent_normal_strategy_confirmations_preserve_first_request(
        service, api, media, monkeypatch):
    sid, _ = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    sessions.build_plan(sid, "strategy")
    first = ask_confirmation(api, sid)
    second = ask_confirmation(api, sid)
    entered = threading.Event()
    release = threading.Event()
    requests = []

    def blocked_create(request):
        requests.append(copy.deepcopy(request))
        entered.set()
        assert release.wait(15)
        persist_task(service.ctx.manager, request, "task_normal_race")
        return service.ctx.manager.snapshot("task_normal_race"), True

    monkeypatch.setattr(service.ctx.manager, "create", blocked_create)
    outcome = []
    worker = threading.Thread(target=lambda: outcome.append(_approve(service, sid, first)))
    worker.start()
    assert entered.wait(15)
    try:
        with pytest.raises(SessionError) as exc:
            _approve(service, sid, second)
        assert exc.value.code == "E_EXECUTION_UNKNOWN"
        assert len(requests) == 1
    finally:
        release.set()
        worker.join(20)
    assert outcome[0]["result"]["task_id"] == "task_normal_race"
    intent = intent_rows(service, sid)[0]
    assert intent["request_digest"] == _digest(requests[0])
    repeated = _approve(service, sid, ask_confirmation(api, sid))["result"]
    assert repeated["task_id"] == "task_normal_race" and len(requests) == 1


def test_normal_existing_task_without_session_intent_is_rejected(
        service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    service.ctx.db.execute("DELETE FROM agent_submission_intents WHERE session_id=?", (sid,))
    with pytest.raises(SessionError) as exc:
        _approve(service, sid, ask_confirmation(api, sid))
    assert exc.value.code == "E_EXECUTION_CONFLICT" and len(calls) == 1


def test_child_key_without_session_intent_cannot_bypass_confirmation(
        service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    request = copy.deepcopy(service.ctx.manager.snapshot(parent)["request"])
    request["client_request_id"] = "agsess:%s:retry:%s" % (sid, parent)
    persist_task(service.ctx.manager, request, "task_unowned_child")
    result = service.ctx.agent_sessions.call_tool(sid, "retry_execution", {"task_id": parent})
    assert result["ok"] is False and result["result"]["code"] == "E_RETRY_UNAVAILABLE"
    binding = service.ctx.agent_sessions.get_session(sid)["session"]["task_binding"]
    assert binding["task_id"] == parent and len(calls) == 1


def test_child_key_preoccupied_after_confirmation_is_rejected_at_claim(
        service, api, media, monkeypatch):
    sid, _, parent, calls = _parent(service, api, media, monkeypatch)
    confirmation = _retry(service, sid, parent)["confirmation"]
    request = {**confirmation["args"]["source_request"],
               "client_request_id": confirmation["args"]["client_request_id"]}
    persist_task(service.ctx.manager, request, "task_claim_unowned")
    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_RETRY_UNAVAILABLE"
    assert len(intent_rows(service, sid)) == 1 and len(calls) == 1
    assert confirmation_row(service, sid, confirmation["confirmation_id"])["state"] == "pending"


@pytest.mark.parametrize("recovery", ["observe", "startup"])
@pytest.mark.parametrize("foreign_state", ["succeeded", "failed", "queued"])
def test_conflicting_child_request_cannot_be_adopted_by_recovery(
        service, api, media, monkeypatch, recovery, foreign_state):
    sid, _, parent, _ = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    confirmation = _retry(service, sid, parent)["confirmation"]

    def conflicting_create(request):
        foreign = copy.deepcopy(request)
        foreign["options"]["width"] = 640
        persist_task(service.ctx.manager, foreign, "task_conflicting_child")
        service.ctx.manager.store.update("task_conflicting_child", state=foreign_state)
        return service.ctx.manager.snapshot("task_conflicting_child"), False

    monkeypatch.setattr(service.ctx.manager, "create", conflicting_create)
    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_RETRY_UNAVAILABLE"
    if recovery == "observe":
        result = sessions.call_tool(sid, "observe_execution", {})
        assert result["ok"] is False and result["result"]["code"] == "E_EXECUTION_CONFLICT"
    else:
        fresh = AgentSessionService(service.ctx)
        assert "task_conflicting_child" not in fresh.recover_task_results()
        assert "task_conflicting_child" not in fresh.recover_task_results()
        conflicts = [event for event in fresh.events(sid) if event["type"] == "execution_state"
                     and (event["payload"].get("error") or {}).get("code") == "E_EXECUTION_CONFLICT"]
        assert len(conflicts) == 1
    binding = sessions.get_session(sid)["session"]["task_binding"]
    assert binding["task_id"] == parent
    intent = _intent(service, sid, confirmation["args"]["client_request_id"])
    assert intent["state"] in ("pending", "unknown") and intent["task_id"] == ""
    assert not any(event["type"] == "execution_result" and event["payload"]["task_id"] == "task_conflicting_child"
                   for event in sessions.events(sid))


def test_bound_task_with_changed_request_is_rejected_before_watching(
        service, api, media, monkeypatch):
    sid, _, parent, _ = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    request = service.ctx.manager.snapshot(parent)["request"]
    request["options"]["width"] = 640
    service.ctx.manager.store.update(parent, request=request)
    monkeypatch.setattr(sessions, "_watch_task", lambda *_: pytest.fail("conflicting watch"))
    result = sessions.call_tool(sid, "observe_execution", {})
    assert result["ok"] is False and result["result"]["code"] == "E_EXECUTION_CONFLICT"


def test_recovery_empty_digest_keeps_legacy_intent_compatibility(
        service, api, media, monkeypatch):
    sid, _, parent, _ = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    service.ctx.db.execute("UPDATE agent_submission_intents SET request_digest='' WHERE session_id=?", (sid,))
    result = sessions.call_tool(sid, "observe_execution", {})
    assert result["ok"] is True and result["result"]["task_id"] == parent
    fresh = AgentSessionService(service.ctx)
    fresh.recover_task_results()
    assert fresh.get_session(sid)["session"]["task_binding"]["task_id"] == parent


@pytest.mark.parametrize("field", ["task_key", "request_key"])
def test_nonempty_intent_digest_checks_both_request_keys(service, api, media, monkeypatch, field):
    sid, _, parent, _ = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    task = service.ctx.manager.snapshot(parent)
    intent = intent_rows(service, sid)[0]
    if field == "task_key":
        task["client_request_id"] = "wrong-top-level-key"
    else:
        task["request"]["client_request_id"] = "wrong-request-key"
        intent["request_digest"] = _digest(task["request"])
    assert sessions._intent_matches_task(intent, task) is False


def test_real_service_restart_keeps_conflicting_intent_unknown(
        service, api, media, monkeypatch):
    from conftest import Api
    from jiuri.server import JiuriService

    sid, _, parent, _ = _parent(service, api, media, monkeypatch)
    sessions = service.ctx.agent_sessions
    confirmation = _retry(service, sid, parent)["confirmation"]
    claim = sessions._claim_confirmation(sid, confirmation["confirmation_id"], confirmation["digest"], "approve")
    foreign = copy.deepcopy(claim["request"])
    foreign["options"]["width"] = 640
    persist_task(service.ctx.manager, foreign, "task_restart_conflict")
    service.ctx.manager.store.update("task_restart_conflict", state="succeeded")
    service.stop()
    restarted = JiuriService(token="retry-restart-test", start_worker=False)
    try:
        restarted.start()
        restored = Api(restarted.base_url, restarted.token)
        status, body, _ = restored.get("/api/v1/agent/sessions/" + sid)
        assert status == 200 and body["session"]["task_binding"]["task_id"] == parent
        observed = restarted.ctx.agent_sessions.call_tool(sid, "observe_execution", {})
        assert observed["ok"] is False and observed["result"]["code"] == "E_EXECUTION_CONFLICT"
        assert not any(event["type"] == "execution_result" and event["payload"]["task_id"] == "task_restart_conflict"
                       for event in restarted.ctx.agent_sessions.events(sid))
    finally:
        restarted.stop()
