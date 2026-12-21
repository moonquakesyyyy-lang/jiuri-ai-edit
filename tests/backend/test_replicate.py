# -*- coding: utf-8 -*-
"""逐镜复刻：映射真实驱动出片 + 映射校验。"""
from __future__ import annotations

from pathlib import Path

from jiuri.engine.ffmpeg import FFmpegRunner


def _replicate_body(imported, out_dir, shots):
    return {
        "schema_version": 1,
        "client_request_id": "rep-" + str(abs(hash(str(shots)))),
        "type": "replicate",
        "inputs": {
            "asset_ids": [a["asset_id"] for a in imported.values()],
            "reference_asset_id": imported["参考 视频.mp4"]["asset_id"],
            "shot_mapping": shots,
        },
        "options": {"width": 540, "height": 960, "fps": 30,
                    "target_duration_seconds": 6, "output_count": 1},
        "output_dir": str(out_dir),
    }


def test_replicate_renders_mapped_shots(api, imported, tmp_path):
    shots = [
        {"shot_id": "shot_001", "reference_start_seconds": 0, "reference_end_seconds": 2,
         "source_asset_id": imported["视频 一.mp4"]["asset_id"],
         "source_start_seconds": 0.5, "source_end_seconds": 2.5},
        {"shot_id": "shot_002", "reference_start_seconds": 2, "reference_end_seconds": 4,
         "source_asset_id": imported["视频 三.mp4"]["asset_id"],
         "source_start_seconds": 1.0, "source_end_seconds": 3.0},
        {"shot_id": "shot_003", "reference_start_seconds": 4, "reference_end_seconds": 6,
         "source_asset_id": imported["无音轨 素材.mp4"]["asset_id"],
         "source_start_seconds": 0.0, "source_end_seconds": 1.5},
    ]
    body = _replicate_body(imported, tmp_path / "复刻 输出", shots)
    status, task, _ = api.create(body)
    assert status == 201, task
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    out = Path(snap["result"]["output_files"][0])
    assert out.is_file()
    info = FFmpegRunner().probe(out)
    assert (info.width, info.height) == (540, 960)
    assert 5.4 < info.duration < 6.6, f"映射总时长 5.5s，实际 {info.duration}"
    assert snap["result"]["summary"]["shots"] == 3
    assert snap["result"]["summary"]["reference_duration"] > 5.5
    mapping = snap["result"]["summary"]["mapping"]
    assert [m["shot_id"] for m in mapping] == ["shot_001", "shot_002", "shot_003"]


def test_replicate_requires_mapping(api, imported, tmp_path):
    body = _replicate_body(imported, tmp_path / "x", [])
    status, payload, _ = api.create(body)
    assert status == 422
    assert payload["error"]["code"] == "E_VALIDATION"


def test_shot_edit_without_reference_has_edit_filename(api, imported, tmp_path):
    shots = [{'shot_id': 's1', 'reference_start_seconds': 0, 'reference_end_seconds': 1,
              'source_asset_id': imported['视频 一.mp4']['asset_id'],
              'source_start_seconds': 0, 'source_end_seconds': 1}]
    body = _replicate_body(imported, tmp_path / 'edit', shots)
    body['inputs'].pop('reference_asset_id')
    status, task, _ = api.create(body)
    assert status == 201, task
    result = api.wait(task['task_id'])
    assert result['state'] == 'succeeded', result.get('error')
    assert Path(result['result']['output_files'][0]).name.startswith('九日AI剪辑_剪辑_')


def test_replicate_rejects_unknown_source_asset(api, imported, tmp_path):
    shots = [{"shot_id": "s1", "reference_start_seconds": 0, "reference_end_seconds": 2,
              "source_asset_id": "asset_not_in_list",
              "source_start_seconds": 0, "source_end_seconds": 1}]
    status, payload, _ = api.create(_replicate_body(imported, tmp_path / "x", shots))
    assert status == 422
    assert payload["error"]["code"] == "E_VALIDATION"


def test_replicate_rejects_invalid_source_range(api, imported, tmp_path):
    shots = [{"shot_id": "s1", "reference_start_seconds": 0, "reference_end_seconds": 2,
              "source_asset_id": imported["视频 一.mp4"]["asset_id"],
              "source_start_seconds": 3, "source_end_seconds": 1}]
    status, payload, _ = api.create(_replicate_body(imported, tmp_path / "x", shots))
    assert status == 422
    assert payload["error"]["code"] == "E_VALIDATION"


def test_replicate_clamps_range_beyond_asset_duration(api, imported, tmp_path):
    """源区间超出素材时长：按素材末尾截断并在日志里说明，不静默少一段。"""
    shots = [{"shot_id": "s1", "reference_start_seconds": 0, "reference_end_seconds": 2,
              "source_asset_id": imported["视频 二.mp4"]["asset_id"],
              "source_start_seconds": 2.5, "source_end_seconds": 99}]
    status, task, _ = api.create(_replicate_body(imported, tmp_path / "clamp", shots))
    assert status == 201
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    events = list(api.events(task["task_id"], after_seq=0))
    assert any("已截断" in (e["message"] or "") for e in events)
