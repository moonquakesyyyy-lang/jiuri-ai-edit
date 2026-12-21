# -*- coding: utf-8 -*-
"""幂等提交：同一 client_request_id 只建一个任务。"""
from __future__ import annotations

from tests.backend.conftest import mix_request


def test_same_client_request_id_creates_one_task(api, imported, tmp_path):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "idem",
                       target_duration_seconds=2)
    body["client_request_id"] = "fixed-request-id-001"
    status1, task1, headers1 = api.create(body)
    status2, task2, headers2 = api.create(body)
    assert status1 == 201 and headers1.get("idempotent-replay") == "false"
    assert status2 == 200 and headers2.get("idempotent-replay") == "true"
    assert task1["task_id"] == task2["task_id"]

    _s, listing, _h = api.get("/api/v1/tasks?limit=50")
    matches = [t for t in listing["tasks"] if t["client_request_id"] == "fixed-request-id-001"]
    assert len(matches) == 1
    snap = api.wait(task1["task_id"], timeout=120)
    assert snap["state"] == "succeeded"


def test_different_client_request_ids_create_distinct_tasks(api, imported, tmp_path):
    bodies = []
    for i in range(2):
        body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "idem2",
                           target_duration_seconds=2)
        body["client_request_id"] = f"distinct-{i}"
        bodies.append(body)
    _s1, t1, _h1 = api.create(bodies[0])
    _s2, t2, _h2 = api.create(bodies[1])
    assert t1["task_id"] != t2["task_id"]
    api.wait(t1["task_id"], timeout=120)
    api.wait(t2["task_id"], timeout=120)
