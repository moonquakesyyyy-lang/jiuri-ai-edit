from __future__ import annotations

import json
import shutil

import pytest

from agent_harness import new_session, persist_task
from conftest import Api
from jiuri.agent_session_service import AgentSessionService, now_iso
from jiuri.server import JiuriService


def seed_intent(service, sid, key, kind, state="submitted", task_state="succeeded", output=None):
    task_id = "task_" + key
    request = {"client_request_id": key, "type": "replicate", "output_dir": str(output.parent) if output else "",
               "options": {}, "inputs": {"shot_mapping": []}}
    persist_task(service.manager, request, task_id)
    fields = {"state": task_state, "stage": "done" if task_state == "succeeded" else task_state}
    if task_state == "succeeded":
        fields["result"] = {"output_files": [str(output)], "output_dir": str(output.parent)}
    service.manager.store.update(task_id, **fields)
    stamp = now_iso()
    service.db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,state,task_id,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?)", (sid, key, kind, state,
                                  "" if state in ("unknown", "pending") else task_id, stamp, stamp))
    return task_id


def events(api, sid):
    status, body, _ = api.get("/api/v1/agent/sessions/%s/events?after_seq=0&limit=1000" % sid)
    assert status == 200, body
    return [event["payload"] for event in body["events"] if event["type"] == "execution_result"]


@pytest.fixture
def restart_service(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    services = []

    def build():
        service = JiuriService(token="restart-test", start_worker=False)
        services.append(service)
        service.start()
        return service, Api(service.base_url, service.token)

    yield build
    for service in services:
        service.stop()


@pytest.fixture
def output(media, tmp_path):
    target = tmp_path / "完成 成片.mp4"
    shutil.copyfile(media["a"], target)
    return target


@pytest.mark.parametrize("kind", ["render", "preview"])
@pytest.mark.parametrize("state", ["submitted", "resolved", "unknown", "pending"])
def test_startup_reports_completed_intent_without_observe(restart_service, output, kind, state):
    service, api = restart_service()
    sid = new_session(api)
    task_id = seed_intent(service, sid, "completed", kind, state, output=output)
    assert events(api, sid) == []
    service.stop()
    restarted, restored = restart_service()
    status, session, _ = restored.get("/api/v1/agent/sessions/" + sid)
    assert status == 200
    results = events(restored, sid)
    assert len(results) == 1, results
    assert results[0]["task_id"] == task_id
    assert results[0]["kind"] == kind and results[0]["state"] == "succeeded"
    assert results[0]["files"][0]["exists"]
    messages = restored.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    assert sum(str(output) in message["text"] for message in messages) == 1
    assert restarted.db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"] == 1
    if state in ("pending", "unknown"):
        assert session["session"]["task_binding"]["task_id"] == task_id


def test_startup_reports_all_history_beyond_task_list_limit_once(restart_service, output):
    service, api = restart_service()
    sid = new_session(api)
    task_ids = [seed_intent(service, sid, "history_%03d" % index,
                            "preview" if index % 2 else "render", output=output) for index in range(205)]
    service.db.execute("UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
                       (json.dumps({"system": "v2", "task_id": task_ids[-1]}), sid))
    service.stop()
    restarted, restored = restart_service()
    results = events(restored, sid)
    assert {result["task_id"] for result in results} == set(task_ids)
    assert len(results) == 205
    assert restored.get("/api/v1/agent/sessions/" + sid)[1]["session"]["task_binding"]["task_id"] == task_ids[-1]
    before = restored.get("/api/v1/agent/sessions/%s/messages?limit=500" % sid)[1]["messages"]
    restarted.stop()
    again, replayed = restart_service()
    assert events(replayed, sid) == results
    assert replayed.get("/api/v1/agent/sessions/%s/messages?limit=500" % sid)[1]["messages"] == before
    assert again.db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"] == 205


@pytest.mark.parametrize("kind", ["render", "preview"])
def test_startup_reports_interrupted_task(restart_service, kind):
    service, api = restart_service()
    sid = new_session(api)
    task_id = seed_intent(service, sid, "unfinished", kind, task_state="queued")
    service.stop()
    restarted, restored = restart_service()
    results = events(restored, sid)
    assert len(results) == 1, results
    assert results[0]["task_id"] == task_id and results[0]["kind"] == kind
    assert results[0]["state"] == "failed" and results[0]["error"]["code"] == "E_INTERRUPTED"
    assert restarted.interrupted == [task_id]
    assert results[0]["files"] == []


def test_startup_missing_latest_intent_keeps_unknown_and_previous_binding(restart_service, output):
    service, api = restart_service()
    sid = new_session(api)
    previous = seed_intent(service, sid, "previous", "render", output=output)
    service.db.execute("UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
                       (json.dumps({"system": "v2", "task_id": previous}), sid))
    stamp = now_iso()
    service.db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,state,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?)", (sid, "not-in-ledger", "render", "unknown", stamp, stamp))
    service.stop()
    restarted, restored = restart_service()
    assert len(events(restored, sid)) == 1
    intent = restarted.db.query_one("SELECT * FROM agent_submission_intents WHERE client_request_id=?", ("not-in-ledger",))
    assert intent["state"] == "unknown" and intent["task_id"] == ""
    assert restored.get("/api/v1/agent/sessions/" + sid)[1]["session"]["task_binding"]["task_id"] == previous
    observed = restored.post("/api/v1/agent/sessions/%s/tools/observe_execution" % sid, {"args": {}})[1]
    assert observed["result"]["observed"] == "unknown"
    assert restarted.db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"] == 1


def test_startup_reported_result_is_not_rewritten(restart_service, output):
    service, api = restart_service()
    sid = new_session(api)
    task_id = seed_intent(service, sid, "reported", "render", output=output)
    service.ctx.agent_sessions._report_task_result(sid, service.manager.snapshot(task_id), "render")
    before = events(api, sid)
    messages = api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    service.stop()
    _, restored = restart_service()
    assert events(restored, sid) == before
    assert restored.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"] == messages


def test_startup_old_unknown_result_keeps_newer_task_binding(restart_service, output):
    service, api = restart_service()
    sid = new_session(api)
    old = seed_intent(service, sid, "older-unknown", "preview", "unknown", output=output)
    new = seed_intent(service, sid, "newer-submitted", "render", output=output)
    service.db.execute("UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
                       (json.dumps({"system": "v2", "task_id": new}), sid))
    service.stop()
    restarted, restored = restart_service()
    assert {result["task_id"] for result in events(restored, sid)} == {old, new}
    assert restored.get("/api/v1/agent/sessions/" + sid)[1]["session"]["task_binding"]["task_id"] == new
    previous = restarted.db.query_one("SELECT state,task_id FROM agent_submission_intents WHERE client_request_id=?",
                                      ("older-unknown",))
    assert previous["state"] == "resolved" and previous["task_id"] == old


def test_startup_write_failure_rolls_back_result_and_prevents_ready(restart_service, output, monkeypatch):
    service, api = restart_service()
    sid = new_session(api)
    task_id = seed_intent(service, sid, "startup-write-failure", "render", output=output)
    service.stop()
    original = AgentSessionService._add_message

    def fail_message(*args, **kwargs):
        raise RuntimeError("startup result message failed")

    monkeypatch.setattr(AgentSessionService, "_add_message", fail_message)
    failed = JiuriService(token="restart-test", start_worker=False)
    try:
        with pytest.raises(RuntimeError, match="startup result message failed"):
            failed.start()
        assert failed.port == 0 and failed.server is None
        assert failed.db.query_one(
            "SELECT COUNT(*) AS n FROM agent_session_events WHERE event_type='execution_result'")["n"] == 0
        assert failed.db.query_one("SELECT COUNT(*) AS n FROM agent_session_messages")["n"] == 0
    finally:
        failed.stop()
    monkeypatch.setattr(AgentSessionService, "_add_message", original)
    restarted, restored = restart_service()
    assert [result["task_id"] for result in events(restored, sid)] == [task_id]
    assert restarted.db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"] == 1
