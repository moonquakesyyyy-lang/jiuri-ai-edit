from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from jiuri import api as api_module
from jiuri import upgrade_backup as recovery
from jiuri.agent_session_service import SessionError
from jiuri.server import JiuriService
from jiuri.version import APP_VERSION


def headers(service) -> dict:
    return {"Authorization": "Bearer " + service.token}


def create_category(client, service, request_id: str):
    return client.post("/api/v1/task-categories", headers=headers(service),
                       json={"name": "升级恢复测试", "client_request_id": request_id})


def test_backup_then_cancel_restarts_manager_and_analysis(service):
    client = TestClient(service.app)
    with client:
        backed_up = client.post("/api/v1/upgrade/backup", headers=headers(service))
        assert backed_up.status_code == 200, backed_up.text
        assert backed_up.json()["verified"] is True

        blocked = create_category(client, service, "upgrade-blocked-1")
        assert blocked.status_code == 503
        body = blocked.json()
        assert (body.get("detail") or body.get("error") or {}).get("code") == "E_UPGRADE_PREPARING"

        cancelled = client.post("/api/v1/upgrade/cancel", headers=headers(service))
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["resumed"] is True

        resumed = create_category(client, service, "upgrade-blocked-1")
        assert resumed.status_code == 200, resumed.text
    assert service.manager._worker is not None and service.manager._worker.is_alive()
    assert service.analysis._worker is not None and service.analysis._worker.is_alive()


def test_backup_failure_restarts_services_and_accepts_writes(service, monkeypatch):
    def fail_backup(*_args, **_kwargs):
        raise RuntimeError("fixture backup failure")

    monkeypatch.setattr(api_module, "create_backup", fail_backup)
    client = TestClient(service.app)
    with client:
        failed = client.post("/api/v1/upgrade/backup", headers=headers(service))
        assert failed.status_code == 503
        assert failed.json()["detail"]["code"] == "E_UPGRADE_BACKUP_FAILED"

        resumed = create_category(client, service, "upgrade-after-failure-1")
        assert resumed.status_code == 200, resumed.text
    assert service.manager._worker is not None and service.manager._worker.is_alive()
    assert service.analysis._worker is not None and service.analysis._worker.is_alive()


def test_partial_resume_failure_is_reported_after_other_services_resume(service, monkeypatch):
    original_start_analysis = api_module._start_analysis_after_upgrade

    def fail_backup(*_args, **_kwargs):
        raise RuntimeError("fixture backup failure")

    def fail_analysis(_service):
        raise RuntimeError("fixture analysis restart failure")

    monkeypatch.setattr(api_module, "create_backup", fail_backup)
    monkeypatch.setattr(api_module, "_start_analysis_after_upgrade", fail_analysis)
    client = TestClient(service.app)
    with client:
        failed = client.post("/api/v1/upgrade/backup", headers=headers(service))
        assert failed.status_code == 503
        detail = failed.json()["detail"]
        assert detail["code"] == "E_UPGRADE_RESUME_FAILED"
        assert "analysis" in detail["message"]
        monkeypatch.setattr(api_module, "_start_analysis_after_upgrade", original_start_analysis)
        retried = client.post("/api/v1/upgrade/cancel", headers=headers(service))
        assert retried.status_code == 200, retried.text
    assert service.manager._worker is not None and service.manager._worker.is_alive()
    assert service.analysis._worker is not None and service.analysis._worker.is_alive()


def test_agent_quiesce_reports_active_run_and_blocks_new_turns(service):
    sessions = service.ctx.agent_sessions
    session_id = sessions.create_session("agent")["session"]["session_id"]
    sessions._active[session_id] = "run_fixture"
    gate = threading.Event()
    thread = threading.Thread(target=gate.wait, name="agent-turn-run_fixture", daemon=True)
    thread.start()
    try:
        with pytest.raises(SessionError) as busy:
            sessions.quiesce(timeout=0.2)
        assert busy.value.code == "E_UPGRADE_BUSY"
        with pytest.raises(SessionError) as blocked:
            sessions.submit_message(session_id, "继续")
        assert blocked.value.code == "E_UPGRADE_PREPARING"
    finally:
        gate.set()
        thread.join(1)
        sessions.resume()
        sessions._active.pop(session_id, None)


def test_cancel_resume_keeps_queued_tasks(service, monkeypatch, tmp_path):
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    monkeypatch.setattr("jiuri.engine.ffmpeg.find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    service.ctx.manager._adapters["mix"] = lambda _ctx, _req: {"output_files": []}
    service.ctx.manager.shutdown()
    task = service.ctx.manager.create({
        "type": "mix", "client_request_id": "queued-upgrade",
        "output_dir": str(tmp_path),
    })[0]
    assert task["state"] == "queued"

    client = TestClient(service.app)
    with client:
        assert client.post("/api/v1/upgrade/backup", headers=headers(service)).status_code == 200
        assert client.post("/api/v1/upgrade/cancel", headers=headers(service)).status_code == 200

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if service.ctx.manager.snapshot(task["task_id"])["state"] in (
                "succeeded", "failed", "cancelled"):
            break
        time.sleep(0.01)
    assert service.ctx.manager.snapshot(task["task_id"])["state"] == "succeeded"


def test_healthy_route_commits_after_startup_recovery_only(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    db = sqlite3.connect(root / "tasks.db")
    db.execute("CREATE TABLE records(value TEXT)")
    db.execute("INSERT INTO records VALUES ('old')")
    db.commit()
    receipt = recovery.create_backup(root, db)
    db.close()
    (root / recovery.PENDING_FILE).write_text(json.dumps({
        "backup_id": receipt["backup_id"], "manifest_sha256": receipt["manifest_sha256"],
        "data_root": str(root.resolve()), "from": "1.0.0", "to": APP_VERSION,
        "attempted": False,
    }), encoding="utf-8")

    svc = JiuriService(data_dir=str(root), token="upgrade-token", start_worker=False)
    try:
        client = TestClient(svc.app)
        with client:
            healthy = client.post("/api/v1/upgrade/healthy", headers={
                "Authorization": "Bearer upgrade-token"})
            assert healthy.status_code == 200, healthy.text
            assert healthy.json()["completed"] is True
        assert not (root / recovery.PENDING_FILE).exists()
    finally:
        svc.stop()


def test_service_initialization_failure_releases_runtime_lock(tmp_path, monkeypatch):
    import jiuri.server as server_module

    root = tmp_path / "data"
    original = server_module.create_app

    def fail_create(_ctx):
        raise RuntimeError("fixture create_app failure")

    monkeypatch.setattr(server_module, "create_app", fail_create)
    with pytest.raises(RuntimeError, match="fixture create_app failure"):
        JiuriService(data_dir=str(root), token="upgrade-token", start_worker=False)
    monkeypatch.setattr(server_module, "create_app", original)
    svc = JiuriService(data_dir=str(root), token="upgrade-token", start_worker=False)
    try:
        assert svc.ctx.runtime_lock_held is True
    finally:
        svc.stop()
