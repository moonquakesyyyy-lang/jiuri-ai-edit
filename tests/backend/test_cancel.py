# -*- coding: utf-8 -*-
"""取消：排队中取消不启动渲染；运行中取消要停进程树；终态不能再取消。"""
from __future__ import annotations

import time

from tests.backend.conftest import ffmpeg_children, mix_request


def _long_body(imported, out_dir, tag=""):
    body = mix_request([imported[n]["asset_id"] for n in
                        ("视频 一.mp4", "视频 二.mp4", "视频 三.mp4")],
                       out_dir, target_duration_seconds=90, width=1080, height=1920,
                       micro_zoom=True, output_count=2)
    body["client_request_id"] = f"cancel-{tag}-{time.time_ns()}"
    return body


def _wait_stage(api, task_id: str, stage: str, timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _s, snap, _h = api.get(f"/api/v1/tasks/{task_id}")
        if snap.get("stage") == stage:
            return snap
        if snap.get("state") in ("succeeded", "failed", "cancelled"):
            return snap
        time.sleep(0.1)
    raise AssertionError(f"等待 stage={stage} 超时")


def test_cancel_queued_task_never_renders(api, imported, tmp_path):
    import os
    _s, first, _h = api.create(_long_body(imported, tmp_path / "q"))
    _wait_stage(api, first["task_id"], "rendering")
    _s, second, _h = api.create(_long_body(imported, tmp_path / "q", tag="b"))
    assert second["state"] == "queued"

    status, cancelled, _h = api.post(f"/api/v1/tasks/{second['task_id']}/cancel")
    assert status == 200
    assert cancelled["state"] == "cancelled"
    snap = api.wait(second["task_id"], timeout=10)
    assert snap["state"] == "cancelled"
    assert snap["result"] is None
    events = list(api.events(second["task_id"]))
    assert [e["event_type"] for e in events] == ["state", "state"]
    assert all(e["stage"] != "rendering" for e in events), "排队任务取消后不得进入渲染"

    api.post(f"/api/v1/tasks/{first['task_id']}/cancel")
    api.wait(first["task_id"], timeout=60)


def test_cancel_running_task_stops_process_tree(api, imported, tmp_path):
    out_dir = tmp_path / "run"
    _s, task, _h = api.create(_long_body(imported, out_dir))
    snap = _wait_stage(api, task["task_id"], "rendering")
    assert snap["state"] == "running"
    # 固定 sleep 在满负载跑全量时不够：ffmpeg 可能还没被拉起就断言了。
    # 改成有界轮询，等子进程真正出现（意图不变，只是不再依赖机器快慢）。
    deadline = time.time() + 10
    children_before: list = []
    while time.time() < deadline:
        children_before = ffmpeg_children(__import__("os").getpid())
        if children_before:
            break
        time.sleep(0.2)
    assert children_before, "取消前应有 ffmpeg 子进程在跑"

    status, payload, _h = api.post(f"/api/v1/tasks/{task['task_id']}/cancel")
    assert status == 200
    assert payload["state"] in ("cancelling", "cancelled")
    final = api.wait(task["task_id"], timeout=60)
    assert final["state"] == "cancelled"
    assert final["error"]["code"] == "E_CANCELLED"

    deadline = time.time() + 15
    while time.time() < deadline and ffmpeg_children(__import__("os").getpid()):
        time.sleep(0.2)
    assert not ffmpeg_children(__import__("os").getpid()), "取消后仍有 ffmpeg 残留进程"
    assert not list(out_dir.glob("*.mp4")), "取消的任务不得把半成品写进输出目录"


def test_cancel_finished_task_conflicts(api, imported, tmp_path):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "done",
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    api.wait(task["task_id"], timeout=120)
    status, payload, _h = api.post(f"/api/v1/tasks/{task['task_id']}/cancel")
    assert status == 409
    assert payload["error"]["code"] == "E_CONFLICT"


def test_cancel_unknown_task_404(api):
    status, payload, _h = api.post("/api/v1/tasks/task_nope/cancel")
    assert status == 404
    assert payload["error"]["code"] == "E_NOT_FOUND"
