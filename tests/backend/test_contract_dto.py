# -*- coding: utf-8 -*-
"""契约 DTO 守护测试：字段名/嵌套一旦漂移，先让测试红。

背景（第二轮验收 P0）：前端按自己定义的 `id / duration_seconds / thumbnail_url` 取值，
真实接口返回 `asset_id / duration / thumbnail`，导致 id=undefined、任务 422。
后端侧的防线是：把真实字段集合写死成断言，并配 `docs/api-samples/` 真实样例。
"""
from __future__ import annotations

from tests.backend.conftest import mix_request

ASSET_KEYS = {
    "asset_id", "path", "name", "duration", "width", "height", "fps",
    "has_audio", "video_codec", "size_bytes", "thumbnail", "created_at",
    "thumbnail_url", "media_url",
}

EVENT_KEYS = {
    "task_id", "seq", "timestamp", "event_type", "state", "stage",
    "progress", "message", "result", "error",
}

SNAPSHOT_KEYS = {
    "task_id", "client_request_id", "type", "state", "stage", "progress", "message",
    "request", "result", "error", "output_dir", "created_at", "started_at",
    "finished_at", "seq", "last_event_seq", "events_available_from", "queue_position",
}


def test_asset_dto_fields_are_stable(api, media):
    body = api.import_assets([str(media["a"])])
    asset = body["assets"][0]
    assert set(asset) == ASSET_KEYS, (
        "素材字段与契约不一致；前端 fixture 请使用 docs/api-samples/asset-import.json"
    )
    assert isinstance(asset["asset_id"], str) and asset["asset_id"].startswith("asset_")
    assert isinstance(asset["duration"], (int, float)) and asset["duration"] > 0
    assert isinstance(asset["thumbnail"], str)


def test_health_dto_nesting(api):
    _s, health, _h = api.get("/api/v1/health")
    # 引擎能力在 engine 下、业务能力在 capabilities 下——前端不要再读顶层 ffmpeg_available
    assert "ffmpeg_available" not in health
    assert health["engine"]["ffmpeg_available"] is True
    assert health["capabilities"]["mix"]["available"] is True
    assert health["capabilities"]["replicate"]["available"] is True
    assert health["frontend"]["mode"] in ("dist", "fallback")


def test_task_snapshot_fields(api, imported, tmp_path):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "dto",
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    snap = api.wait(task["task_id"], timeout=120)
    assert SNAPSHOT_KEYS <= set(snap), SNAPSHOT_KEYS - set(snap)
    assert snap["state"] == "succeeded"
    assert snap["result"]["output_files"]


def test_event_envelope_fields(api, imported, tmp_path):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "dto-events",
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    events = list(api.events(task["task_id"]))
    assert events
    for event in events:
        # The envelope keeps the original contract keys and may add
        # scheduler diagnostics such as queue_position.
        assert EVENT_KEYS <= set(event), EVENT_KEYS - set(event)
    queued = [event for event in events if event.get("state") == "queued"]
    assert queued and int(queued[0].get("queue_position") or 0) >= 1


def test_settings_never_returns_api_key(api):
    api.put("/api/v1/settings", {"llm": {"api_key": "sk-should-not-leak"}})
    _s, body, _h = api.get("/api/v1/settings")
    assert body["llm"]["api_key"] == ""
    assert body["llm"]["api_key_set"] is True


def test_samples_match_contract(api):
    """docs/api-samples 里的真实样例必须与当前实现同构（防止样例过期误导前端）。"""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "docs" / "api-samples"
    sample = json.loads((root / "asset-import.json").read_text(encoding="utf-8"))
    assert set(sample["assets"][0]) == ASSET_KEYS
    health = json.loads((root / "health.json").read_text(encoding="utf-8"))
    assert "ffmpeg_available" in health["engine"]
    assert "available" in health["capabilities"]["mix"]
