# -*- coding: utf-8 -*-
"""SSE：断线重连按 seq 续订、终态及时收流、缓存缺口触发 resync。"""
from __future__ import annotations

import time

from tests.backend.conftest import Api, mix_request


def test_sse_reconnect_resumes_without_duplicates(api, imported, tmp_path):
    body = mix_request([imported[n]["asset_id"] for n in
                        ("视频 一.mp4", "视频 二.mp4", "视频 三.mp4")],
                       tmp_path / "sse", target_duration_seconds=5)
    _s, task, _h = api.create(body)
    tid = task["task_id"]

    seen: list[int] = []
    stream = api.events(tid)
    for event in stream:
        seen.append(event["seq"])
        if len(seen) >= 3:
            break
    stream.close()  # 模拟前端断线
    assert seen, "首批事件为空"

    rest = list(api.events(tid, after_seq=seen[-1]))
    seqs = seen + [e["seq"] for e in rest]
    assert seqs == sorted(set(seqs)), f"重连后出现重复/乱序: {seqs}"
    assert rest[-1]["state"] == "succeeded"
    snap = api.wait(tid)
    assert snap["state"] == "succeeded"


def test_sse_closes_immediately_when_task_already_terminal(api, imported, tmp_path):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "done",
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    snap = api.wait(task["task_id"], timeout=120)
    started = time.time()
    events = list(api.events(task["task_id"], after_seq=snap["last_event_seq"]))
    elapsed = time.time() - started
    assert events == []
    assert elapsed < 5.0, f"终态任务的事件流应立刻结束，实际 {elapsed:.1f}s"


def test_sse_resync_when_buffer_overflowed(tmp_path, monkeypatch):
    """事件缓存有界：after_seq 落在窗口外时必须发 resync，而不是假装补齐。"""
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    from jiuri.server import JiuriService
    from tests.backend.conftest import make_clip

    svc = JiuriService(token="t", event_buffer=5)
    svc.start()
    try:
        client = Api(svc.base_url, svc.token)
        clip = make_clip(tmp_path / "素材 溢出.mp4", 2.0, "320x240")
        asset = client.import_assets([str(clip)])["assets"][0]
        body = mix_request([asset["asset_id"]], tmp_path / "out", target_duration_seconds=2)
        _s, task, _h = client.create(body)
        snap = client.wait(task["task_id"], timeout=120)
        assert snap["last_event_seq"] > 5
        first = list(client.events(task["task_id"], after_seq=1))
        assert first[0]["event_type"] == "resync"
        assert first[0]["result"]["task_id"] == task["task_id"]
        assert first[-1]["state"] == "succeeded"
    finally:
        svc.stop()
