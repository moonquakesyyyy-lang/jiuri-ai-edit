# -*- coding: utf-8 -*-
"""生命周期：关停回收进程树、重启识别中断任务、任务记录持久化。"""
from __future__ import annotations

import time

from tests.backend.conftest import Api, ffmpeg_children, mix_request


def _long(imported, out_dir, tag=""):
    body = mix_request([imported[n]["asset_id"] for n in
                        ("视频 一.mp4", "视频 二.mp4", "视频 三.mp4")],
                       out_dir, target_duration_seconds=90, width=1080, height=1920,
                       micro_zoom=True, output_count=2)
    body["client_request_id"] = f"life-{tag}-{time.time_ns()}"
    return body


def test_stop_kills_running_ffmpeg_and_cancels_task(service, api, imported, tmp_path):
    import os
    _s, task, _h = api.create(_long(imported, tmp_path / "stop"))
    deadline = time.time() + 60
    while time.time() < deadline:
        _s, snap, _h = api.get(f"/api/v1/tasks/{task['task_id']}")
        if snap.get("stage") == "rendering":
            break
        time.sleep(0.1)
    # 进了 rendering 不等于 ffmpeg 已经起来：进程还在窗口里排队，这里等到真的看见
    # 子进程为止（固定 sleep 在机器忙时会扑空）。
    deadline = time.time() + 30
    while time.time() < deadline and not ffmpeg_children(os.getpid()):
        time.sleep(0.2)
    assert ffmpeg_children(os.getpid()), "关停前应有 ffmpeg 在跑"

    service.stop()
    deadline = time.time() + 15
    while time.time() < deadline and ffmpeg_children(os.getpid()):
        time.sleep(0.2)
    assert not ffmpeg_children(os.getpid()), "服务关停后仍有 ffmpeg 残留"


def test_queued_task_marked_interrupted_after_restart(service, api, imported, tmp_path):
    _s, running, _h = api.create(_long(imported, tmp_path / "restart", tag="a"))
    time.sleep(0.3)
    _s, queued, _h = api.create(_long(imported, tmp_path / "restart", tag="b"))
    assert queued["state"] == "queued"
    service.stop()

    from jiuri.server import JiuriService
    svc2 = JiuriService(token="t2")
    svc2.start()
    try:
        assert queued["task_id"] in svc2.interrupted
        client = Api(svc2.base_url, svc2.token)
        _s, snap, _h = client.get(f"/api/v1/tasks/{queued['task_id']}")
        assert snap["state"] == "failed"
        assert snap["error"]["code"] == "E_INTERRUPTED"
        assert "未自动恢复" in snap["error"]["message"]
    finally:
        svc2.stop()


def test_task_record_persists_across_restart(service, api, imported, tmp_path):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "persist",
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    done = api.wait(task["task_id"], timeout=120)
    assert done["state"] == "succeeded"
    service.stop()

    from jiuri.server import JiuriService
    svc2 = JiuriService(token="t3")
    svc2.start()
    try:
        client = Api(svc2.base_url, svc2.token)
        _s, snap, _h = client.get(f"/api/v1/tasks/{task['task_id']}")
        assert snap["state"] == "succeeded"
        assert snap["result"]["output_files"] == done["result"]["output_files"]
        # 历史事件可从库里恢复（内存缓存已随进程消失）
        events = list(client.events(task["task_id"]))
        assert any(e["event_type"] == "result" for e in events)
    finally:
        svc2.stop()
