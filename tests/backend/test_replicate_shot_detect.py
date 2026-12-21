# -*- coding: utf-8 -*-
"""爆款复刻：导入参考视频后自动拆分镜头。

第 5 轮验收：分镜表写死 2 镜（0–3s、3–7.5s），30 秒参考片只复刻出 7.5 秒。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from jiuri.engine.ffmpeg import EngineError, FFmpegRunner, find_tools
from jiuri.engine import shots as shots_mod
from jiuri.engine.shots import build_shot_ranges, detect_shots


# ---------------------------------------------------------------- 纯整理逻辑
def _covers(ranges, duration):
    assert ranges[0]["start"] == 0
    assert ranges[-1]["end"] == round(duration, 2)
    for a, b in zip(ranges, ranges[1:]):
        assert a["end"] == b["start"]


def test_ranges_follow_cuts_and_cover_whole_video():
    r = build_shot_ranges([1.9, 3.6, 5.4], 7.5)
    assert [(x["start"], x["end"]) for x in r] == [(0, 1.9), (1.9, 3.6), (3.6, 5.4), (5.4, 7.5)]
    _covers(r, 7.5)


def test_close_cuts_merge_and_short_tail_merges():
    # 0.13 太靠前、2.3 离 2.0 太近、9.6 离结尾 10 太近
    r = build_shot_ranges([0.13, 2.0, 2.3, 5.0, 9.6], 10.0)
    assert [(x["start"], x["end"]) for x in r] == [(0, 2.0), (2.0, 5.0), (5.0, 10.0)]


def test_long_shot_is_split_evenly():
    r = build_shot_ranges([], 20.0, max_len=6.0)
    assert len(r) == 4
    assert all(abs((x["end"] - x["start"]) - 5.0) < 0.01 for x in r)
    _covers(r, 20.0)


def test_shot_count_is_capped():
    cuts = [i * 1.5 for i in range(1, 200)]
    r = build_shot_ranges(cuts, 300.0, max_shots=20)
    assert len(r) == 20
    _covers(r, 300.0)


def test_zero_duration_returns_empty():
    assert build_shot_ranges([1.0], 0) == []


def test_detect_failure_falls_back_to_interval(monkeypatch):
    def boom(*_a, **_k):
        raise EngineError("E_FFMPEG_FAILED", "拆分镜头失败")
    monkeypatch.setattr(shots_mod, "detect_cut_times", boom)
    out = detect_shots(FFmpegRunner(), "x.mp4", 9.0)
    assert out["method"] == "interval"
    assert "拆分镜头失败" in out["note"]
    assert len(out["shots"]) == 3
    assert all(shot["source"] == "fixed_interval" for shot in out["shots"])


def test_detected_boundaries_are_separate_from_duration_subdivisions(monkeypatch):
    monkeypatch.setattr(shots_mod, "detect_cut_times", lambda *_a, **_k: [2.0])
    out = detect_shots(FFmpegRunner(), "x.mp4", 14.0)
    assert out["method"] == "scene"
    assert out["detector"] == "ffmpeg_scene"
    assert out["threshold"] == shots_mod.SCENE_THRESHOLD
    assert [shot["source"] for shot in out["shots"]] == [
        "start", "detected", "duration_split",
    ]


# ---------------------------------------------------------------- 真实 FFmpeg
def _three_scene_clip(path: Path) -> Path:
    ffmpeg, _ = find_tools()
    if not ffmpeg:
        pytest.skip("测试环境缺少 ffmpeg")
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", "testsrc=size=480x270:rate=25:duration=3",
           "-f", "lavfi", "-i", "smptebars=size=480x270:rate=25:duration=3",
           "-f", "lavfi", "-i", "color=c=red:size=480x270:rate=25:duration=3",
           "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True, timeout=120,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return path


def test_api_detects_real_scene_cuts(api, tmp_path):
    clip = _three_scene_clip(tmp_path / "三段 参考.mp4")
    asset = api.import_assets([str(clip)])["assets"][0]
    status, body, _ = api.post(f"/api/v1/assets/{asset['asset_id']}/shots")
    assert status == 200, body
    assert body["method"] == "scene", body
    starts = [s["start"] for s in body["shots"]]
    assert len(body["shots"]) == 3, body
    assert abs(starts[1] - 3.0) < 0.2 and abs(starts[2] - 6.0) < 0.2, body
    assert abs(body["shots"][-1]["end"] - asset["duration"]) < 0.05


def test_api_unknown_asset(api):
    status, body, _ = api.post("/api/v1/assets/asset_nope/shots")
    assert status >= 400
