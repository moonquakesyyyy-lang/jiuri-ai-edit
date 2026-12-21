# -*- coding: utf-8 -*-
"""任务历史隐藏、账本恢复与作品归属。"""
from __future__ import annotations

import time

from tests.backend.conftest import mix_request


def _body(imported, out_dir, tag=""):
    body = mix_request([imported[n]["asset_id"] for n in ("视频 一.mp4", "视频 二.mp4")],
                       out_dir, target_duration_seconds=2, width=540, height=960)
    body["client_request_id"] = f"delete-{tag}-{time.time_ns()}"
    return body


def _wait(api, task_id: str, timeout: float = 120.0, manager=None) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _s, snap, _h = api.get(f"/api/v1/tasks/{task_id}")
        if snap.get("state") in ("succeeded", "failed", "cancelled") and not (
                manager and manager._current and manager._current["task_id"] == task_id):
            return snap
        time.sleep(0.1)
    raise AssertionError("等待任务终态超时")


def test_delete_finished_task_keeps_outputs_by_default(api, imported, tmp_path, service):
    request = _body(imported, tmp_path / "out")
    status, created, _h = api.create(request)
    assert status == 201
    snap = _wait(api, created["task_id"], manager=service.ctx.manager)
    outputs = [item if isinstance(item, str) else item["path"]
               for item in snap["result"]["output_files"]]
    assert outputs

    status, body, _h = api.delete(f"/api/v1/tasks/{created['task_id']}")
    assert status == 200 and body["deleted"] is True
    assert body["removed_files"] == []

    status, detail, _h = api.get(f"/api/v1/tasks/{created['task_id']}")
    assert status == 200 and detail["history_hidden"] is True
    status, listing, _h = api.get("/api/v1/tasks?limit=200")
    assert created["task_id"] not in [task["task_id"] for task in listing["tasks"]]
    status, replay, headers = api.create(request)
    assert status == 200 and replay["task_id"] == created["task_id"]
    assert headers["idempotent-replay"] == "true"
    assert api.delete(f"/api/v1/tasks/{created['task_id']}?remove_outputs=true")[1] == body
    from pathlib import Path
    assert all(Path(item).is_file() for item in outputs)


def test_delete_with_remove_outputs_deletes_files(api, imported, tmp_path, service):
    _s, created, _h = api.create(_body(imported, tmp_path / "out2", tag="b"))
    snap = _wait(api, created["task_id"], manager=service.ctx.manager)
    outputs = [item if isinstance(item, str) else item["path"]
               for item in snap["result"]["output_files"]]

    status, body, _h = api.delete(
        f"/api/v1/tasks/{created['task_id']}?remove_outputs=true")
    assert status == 200
    assert sorted(body["removed_files"]) == sorted(outputs)
    from pathlib import Path
    assert not any(Path(item).exists() for item in outputs)


def test_delete_rejects_running_task(api, imported, tmp_path):
    _s, created, _h = api.create(mix_request(
        [imported[n]["asset_id"] for n in ("视频 一.mp4", "视频 二.mp4", "视频 三.mp4")],
        tmp_path / "run", target_duration_seconds=90, width=1080, height=1920,
        micro_zoom=True, output_count=2))
    status, body, _h = api.delete(f"/api/v1/tasks/{created['task_id']}")
    assert status == 409
    assert "尚未结束" in str(body)
    api.post(f"/api/v1/tasks/{created['task_id']}/cancel")


def test_task_list_exposes_session_owner_and_filters(api, imported, tmp_path, service):
    _s, created, _h = api.create(_body(imported, tmp_path / "own", tag="c"))
    _wait(api, created["task_id"], manager=service.ctx.manager)
    db = service.ctx.db
    db.execute("INSERT INTO agent_sessions(session_id,workspace,created_at,updated_at) VALUES(?,?,?,?)",
               ("sess_taskowner01", "test-workspace", "now", "now"))
    db.execute(
        "INSERT OR REPLACE INTO agent_submission_intents(session_id,client_request_id,kind,"
        "plan_revision,confirmation_id,request_digest,state,task_id,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("sess_taskowner01", "own-1", "render", 1, "", "d", "submitted",
         created["task_id"], "2026-11-14T00:00:00+08:00", "2026-11-14T00:00:00+08:00"))

    _s, listing, _h = api.get("/api/v1/tasks?limit=200")
    owned = next(item for item in listing["tasks"] if item["task_id"] == created["task_id"])
    assert owned["session_id"] == "sess_taskowner01"

    _s, filtered, _h = api.get("/api/v1/tasks?limit=200&session_id=sess_taskowner01")
    assert [item["task_id"] for item in filtered["tasks"]] == [created["task_id"]]

    _s, other, _h = api.get("/api/v1/tasks?limit=200&session_id=sess_other")
    assert other["tasks"] == []
