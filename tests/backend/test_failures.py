# -*- coding: utf-8 -*-
"""失败路径：FFmpeg 异常退出、素材被删、目录不可写、非法参数、空素材。"""
from __future__ import annotations

from pathlib import Path

import pytest

from jiuri.engine.ffmpeg import EngineError, FFmpegRunner
from tests.backend.conftest import mix_request


def test_ffmpeg_nonzero_exit_surfaces_as_engine_error(tmp_path):
    runner = FFmpegRunner()
    runner.require()
    with pytest.raises(EngineError) as exc:
        runner.run(["-i", str(tmp_path / "不存在.mp4"), str(tmp_path / "out.mp4")])
    assert exc.value.code == "E_FFMPEG_FAILED"
    assert "返回码" in exc.value.message


def test_deleted_asset_fails_task(api, imported, tmp_path, media):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "gone",
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    api.wait(task["task_id"], timeout=60)
    # 再建一个任务，执行前把源文件删掉（模拟素材被移动/清理）
    body2 = mix_request([imported["视频 二.mp4"]["asset_id"]], tmp_path / "gone",
                        target_duration_seconds=2)
    _s, task2, _h = api.create(body2)
    target = media["b"]
    backup = target.with_suffix(".bak")
    target.replace(backup)
    try:
        snap = api.wait(task2["task_id"], timeout=60)
    finally:
        backup.replace(target)
    assert snap["state"] == "failed"
    assert snap["error"]["code"] == "E_ASSET_MISSING"


def test_unwritable_output_dir_fails_fast(api, imported, tmp_path):
    blocker = tmp_path / "不是目录"
    blocker.write_text("x", encoding="utf-8")
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], blocker,
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    snap = api.wait(task["task_id"], timeout=60)
    assert snap["state"] == "failed"
    assert snap["error"]["code"] == "E_OUTPUT_UNWRITABLE"


@pytest.mark.parametrize("patch,field", [
    ({"type": "unknown"}, "type"),
    ({"inputs": {"asset_ids": []}}, "asset_ids"),
    ({"options": {"width": 541, "height": 960}}, "width"),
    ({"options": {"fps": 0}}, "fps"),
    ({"options": {"output_count": 999}}, "output_count"),
    ({"options": {"target_duration_seconds": 100000}}, "target_duration_seconds"),
    ({"schema_version": 2}, "schema_version"),
])
def test_invalid_requests_are_rejected(api, imported, tmp_path, patch, field):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "bad")
    body.update(patch)
    if field == "asset_ids":
        body["inputs"] = {"asset_ids": [], "reference_asset_id": None, "shot_mapping": []}
    status, payload, _h = api.create(body)
    assert status == 422, (field, payload)
    assert payload["error"]["code"] == "E_VALIDATION"


def test_missing_output_dir_rejected(api, imported):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], Path("x"))
    body["output_dir"] = ""
    status, payload, _h = api.create(body)
    assert status == 422
    assert payload["error"]["code"] == "E_VALIDATION"


def test_task_list_and_unknown_task(api):
    status, payload, _h = api.get("/api/v1/tasks?limit=10")
    assert status == 200 and isinstance(payload["tasks"], list)
    status, payload, _h = api.get("/api/v1/tasks/task_nope")
    assert status == 404
    assert payload["error"]["code"] == "E_NOT_FOUND"
