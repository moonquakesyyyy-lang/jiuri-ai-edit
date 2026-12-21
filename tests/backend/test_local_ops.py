from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from jiuri.db import DB_SCHEMA_VERSION
from jiuri.local_ops_api import create_local_ops_router
from jiuri.local_ops_service import LocalOpsService, USAGE_NOTE
from jiuri.server import JiuriService


def make_client(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    service = JiuriService(token="local-ops-test-session-token", start_worker=False)
    app = FastAPI()
    app.include_router(create_local_ops_router(service.ctx))
    return service, TestClient(app)


def insert_task(db, *, task_id, state, created_at, started_at=None, finished_at=None,
                message="", error=None):
    db.execute(
        "INSERT INTO tasks(task_id,type,state,stage,progress,message,request,error,created_at,"
        "started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (task_id, "render", state, "done", 1, message, "{}",
         json.dumps(error) if error else None, created_at, started_at, finished_at),
    )


def test_overview_reports_interrupted_and_unknown_usage_without_leaking_secrets(tmp_path,
                                                                                monkeypatch):
    service, client = make_client(tmp_path, monkeypatch)
    try:
        secret = "sk-local-ops-very-private"
        provider_secret = "provider-secret-local-ops"
        service.settings.update({
            "llm": {"api_key": secret},
            "model_hub": {
                "providers": [{"id": "local", "name": "Local provider", "base_url": "",
                               "protocol": "openai", "api_key": provider_secret,
                               "api_key2": "", "models": []}],
                "assignments": {"chat": {"provider": "local", "model": "gpt-local"}},
            },
        })
        insert_task(service.db, task_id="ordinary-failure", state="failed",
                    created_at="2026-01-01T00:00:00+00:00",
                    error={"code": "E_RENDER", "message": "render failed"})
        insert_task(service.db, task_id="interrupted", state="failed",
                    created_at="2026-01-02T00:00:00+00:00",
                    error={"code": "E_INTERRUPTED", "message": "server restarted"})
        service.db.execute(
            "INSERT INTO agent_submission_intents(session_id,client_request_id,state,created_at,updated_at)"
            " VALUES(?,?,?,?,?)", ("session", "submission", "unknown", "t", "t"))
        service.db.execute(
            "INSERT INTO agent_session_confirmations(session_id,confirmation_id,action,args,digest,"
            "state,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)",
            ("session", "confirmation", "render", "{}", "digest", "pending", "t", "later"),
        )
        response = client.get("/api/v1/ops/local/overview")
        assert response.status_code == 200
        body = response.json()
        assert body["scope"] == "single-user-local"
        assert body["runtime"]["db_schema_version"] == DB_SCHEMA_VERSION
        assert body["runtime"]["db_ok"] is True
        assert body["tasks"]["total"] == 2
        assert body["tasks"]["failed"] == 1
        assert body["tasks"]["interrupted"] == 1
        assert sum(body["tasks"][key] for key in
                   ("queued", "running", "cancelling", "succeeded", "failed", "cancelled",
                    "interrupted")) == body["tasks"]["total"]
        assert body["pending"]["confirmations"] == 1
        assert body["pending"]["unknown_submissions"] == 1
        assert body["pending"]["pending_submissions"] == 0
        assert body["usage"]["total_cost_cny"] is None
        assert body["usage"]["total_tokens"] is None
        assert "未知" in body["usage"]["note"]
        serialized = json.dumps(body, ensure_ascii=False)
        assert secret not in serialized
        assert provider_secret not in serialized
        assert service.token not in serialized
    finally:
        client.close()
        service.stop()


def test_tasks_filter_hidden_and_calculate_real_duration(tmp_path, monkeypatch):
    service, client = make_client(tmp_path, monkeypatch)
    try:
        insert_task(service.db, task_id="visible", state="succeeded",
                    created_at="2026-01-01T00:00:00+00:00",
                    started_at="2026-01-01T00:00:01+00:00",
                    finished_at="2026-01-01T00:00:04.250000+00:00")
        insert_task(service.db, task_id="hidden", state="failed",
                    created_at="2026-01-02T00:00:00+00:00")
        secret = "task-secret-local-ops"
        insert_task(service.db, task_id="visible-failure", state="failed",
                    created_at="2026-01-03T00:00:00+00:00",
                    error={"code": "E_RENDER", "message": f"api_key={secret}"})
        service.settings.update({"llm": {"api_key": secret}})
        service.db.execute(
            "INSERT INTO task_history(task_id,hidden,updated_at) VALUES(?,?,?)",
            ("hidden", 1, "2026-01-02T00:00:01+00:00"),
        )
        body = client.get("/api/v1/ops/local/tasks?limit=50").json()
        assert body["total"] == 2
        assert {item["task_id"] for item in body["items"]} == {"visible", "visible-failure"}
        visible = next(item for item in body["items"] if item["task_id"] == "visible")
        failure = next(item for item in body["items"] if item["task_id"] == "visible-failure")
        assert visible["duration_ms"] == 3250
        assert visible["can_cancel"] is False
        assert visible["error_message"] == ""
        assert secret not in json.dumps(body)
        assert secret not in failure["error_message"]
        assert client.get("/api/v1/ops/local/tasks?state=failed").json()["total"] == 1

        insert_task(service.db, task_id="restarted", state="failed",
                    created_at="2026-01-03T00:00:00+00:00",
                    error={"code": "E_INTERRUPTED", "message": "server restarted"})
        interrupted = client.get("/api/v1/ops/local/tasks?state=interrupted").json()
        assert interrupted["total"] == 1
        assert interrupted["items"][0]["task_id"] == "restarted"
        assert interrupted["items"][0]["state"] == "interrupted"
        assert interrupted["items"][0]["duration_ms"] is None
        assert interrupted["items"][0]["started_at"] is None
        assert interrupted["items"][0]["finished_at"] is None
    finally:
        client.close()
        service.stop()


def test_api_rejects_unknown_task_state(tmp_path, monkeypatch):
    service, client = make_client(tmp_path, monkeypatch)
    try:
        response = client.get("/api/v1/ops/local/tasks?state=made-up")
        assert response.status_code == 422
    finally:
        client.close()
        service.stop()


def test_audit_redacts_session_event_and_marks_unavailable_usage(tmp_path, monkeypatch):
    service, client = make_client(tmp_path, monkeypatch)
    try:
        secret = "sk-audit-test-secret-value"
        service.settings.update({"llm": {"api_key": secret}})
        service.db.execute(
            "INSERT INTO agent_session_events(session_id,seq,run_id,event_type,payload,ts)"
            " VALUES(?,?,?,?,?,?)",
            ("session-safe-id", 1, "run-safe-id", "tool_result",
             json.dumps({"label": f"Authorization: Bearer {secret}", "result": {
                 "response": {"usage": {"total_tokens": 17}}}}), "2026"),
        )
        body = client.get("/api/v1/ops/local/audit?limit=10").json()
        assert body["total"] == 1
        assert body["events"][0]["source"] == "agent_session"
        assert body["events"][0]["session_id"] == "session-safe-id"
        assert body["events"][0]["usage_tokens"] == 17
        assert body["events"][0]["cost_cny"] is None
        assert body["events"][0]["summary"] != secret
        assert secret not in json.dumps(body)
        assert body["usage_note"] == USAGE_NOTE
        assert client.get("/api/v1/ops/local/overview").json()["usage"]["total_tokens"] == 17
    finally:
        client.close()
        service.stop()


def test_model_summary_reads_assignment_without_returning_key_material(tmp_path, monkeypatch):
    service, client = make_client(tmp_path, monkeypatch)
    try:
        secret = "provider-secret-local-ops"
        raw = {"providers": [{"id": "safe-provider", "name": "Safe",
                              "base_url": "https://example.test/v1",
                              "protocol": "openai", "api_key": secret, "api_key2": "",
                              "models": [{"id": "chat-model", "kinds": ["chat"],
                                          "protocol": "openai"}]}],
               "assignments": {"chat": {"provider": "safe-provider", "model": "chat-model"}}}
        service.settings.update({"model_hub": raw})
        summary = LocalOpsService(service.ctx)._model_summary()
        assert summary["total_providers"] == 1
        assert summary["configured_uses"] == 1
        assert summary["uses"][0]["configured"] is True
        assert secret not in json.dumps(summary)
    finally:
        client.close()
        service.stop()
