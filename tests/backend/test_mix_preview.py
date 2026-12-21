from pathlib import Path
import subprocess

import pytest

from agent_harness import session_with_plan
from jiuri.engine.ffmpeg import EngineError, FFmpegRunner
from jiuri.validation import normalize_request
from tests.backend.conftest import mix_request


def test_agent_strategy_preview_uses_render_seed(service, api, media):
    sid, _ = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    plan = sessions.build_plan(sid, "strategy", {"target_duration_seconds": 4, "output_count": 2})
    data = sessions._row(sid)
    preview = sessions._task_request(data, plan, "preview", 2)
    render = sessions._task_request(data, plan, "render")
    assert preview["seed"] == render["seed"]
    assert preview["mix_preview"] == {"plan_duration_seconds": 4}
    assert preview["options"]["target_duration_seconds"] == 2
    assert render["options"]["output_count"] == 2
    assert "mix_preview" not in render


def test_preview_preserves_source_offsets_and_full_shot_effects():
    from jiuri.engine.mix import preview_plan

    plan = [{"asset_id": "a", "start": 1, "duration": 3, "zoom": True},
            {"asset_id": "b", "start": 2, "duration": 4, "zoom": True}]
    preview = preview_plan(plan, 5)
    assert preview == [
        {"asset_id": "a", "start": 1, "duration": 3, "zoom": True, "zoom_duration": 3},
        {"asset_id": "b", "start": 2, "duration": 2, "zoom": True, "zoom_duration": 4}]
    assert plan[1]["duration"] == 4 and "zoom_duration" not in plan[0]


@pytest.mark.parametrize("preview,count", [([], 1), ({}, 1),
    ({"plan_duration_seconds": 1}, 1), ({"plan_duration_seconds": 4}, 2),
    ({"plan_duration_seconds": 4, "other": True}, 1)])
def test_preview_contract_rejects_invalid_settings(tmp_path, preview, count):
    request = mix_request(["asset"], tmp_path, target_duration_seconds=2, output_count=count)
    with pytest.raises(EngineError):
        normalize_request({**request, "mix_preview": preview})


def _frame(runner, filename, seconds):
    return subprocess.run([runner.ffmpeg, "-v", "error", "-ss", str(seconds), "-i", filename,
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True, timeout=30).stdout


def test_preview_matches_full_output_prefix_with_zoom(api, imported, tmp_path):
    assets = [imported[name]["asset_id"] for name in ("视频 一.mp4", "视频 二.mp4")]
    request = mix_request(assets, tmp_path / "render", target_duration_seconds=6,
        width=320, height=256, fps=15, golden_three_seconds=False, micro_zoom=True)
    request["seed"] = "same-preview-timeline"
    status, task, _ = api.create(request)
    assert status == 201, task
    rendered = api.wait(task["task_id"])
    assert rendered["state"] == "succeeded", rendered
    preview_request = {**request, "client_request_id": "same-preview-timeline",
        "output_dir": str(tmp_path / "preview"),
        "options": {**request["options"], "target_duration_seconds": 2},
        "mix_preview": {"plan_duration_seconds": 6}}
    status, task, _ = api.create(preview_request)
    assert status == 201, task
    preview = api.wait(task["task_id"])
    assert preview["state"] == "succeeded", preview
    full_shot = rendered["result"]["plan_snapshot"][0]["shots"][0]
    short_shot = preview["result"]["plan_snapshot"][0]["shots"][0]
    assert short_shot["asset_id"] == full_shot["asset_id"]
    assert short_shot["start"] == full_shot["start"]
    assert short_shot["zoom_duration"] == full_shot["duration"] == 3
    runner = FFmpegRunner()
    full = rendered["result"]["output_files"][0]
    short = preview["result"]["output_files"][0]
    assert abs(runner.probe(Path(short)).duration - 2) < .15
    for seconds in (.2, .8, 1.6):
        a, b = _frame(runner, full, seconds), _frame(runner, short, seconds)
        assert len(a) == len(b) == 320 * 256 * 3
        assert sum(abs(x-y) for x, y in zip(a, b)) / len(a) < 3
