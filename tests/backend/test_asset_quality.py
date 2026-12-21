"""本地素材画质提示：真实 FFmpeg 只读抽样和版本化缓存。"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from jiuri.engine.asset_quality import analyze_asset
from jiuri.engine.ffmpeg import FFmpegRunner, find_tools
from tests.backend.conftest import make_clip


def _make_clip(path: Path, *, source: str, extra_filter: str = "") -> Path:
    ffmpeg, _ = find_tools()
    if not ffmpeg:
        import pytest
        pytest.skip("测试环境缺少 ffmpeg")
    path.parent.mkdir(parents=True, exist_ok=True)
    filters = ["scale=320:180"]
    if extra_filter:
        filters.append(extra_filter)
    subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", source, "-t", "4",
        "-vf", ",".join(filters), "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", str(path),
    ], check=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return path


def _asset(path: Path) -> dict:
    from jiuri.engine.ffmpeg import FFmpegRunner
    info = FFmpegRunner().probe(path)
    st = path.stat()
    return {"asset_id": path.stem, "path": str(path), "duration": info.duration,
            "width": info.width, "height": info.height, "fps": info.fps,
            "has_audio": info.has_audio, "size_bytes": st.st_size, "mtime": st.st_mtime}


def test_quality_analysis_detects_black_frames_and_does_not_modify_source(tmp_path):
    path = _make_clip(
        tmp_path / "black.mp4", source="color=c=black:size=320x180:rate=25:duration=4")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    result = analyze_asset(_asset(path), FFmpegRunner())
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["black_analysis_available"] is True
    assert result["black_frame_ratio"] > 0.9
    assert "黑帧占比较高" in result["warnings"]
    assert before == after


def test_quality_analysis_reports_blur_signal_without_rejecting_asset(tmp_path):
    sharp = make_clip(tmp_path / "sharp.mp4", 4.0, "320x180", pattern="testsrc2", audio=False)
    path = tmp_path / "blur.mp4"
    ffmpeg, _ = find_tools()
    subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(sharp),
        "-vf", "gblur=sigma=12", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", str(path),
    ], check=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    result = analyze_asset(_asset(path), FFmpegRunner())
    assert result["blur_analysis_available"] is True
    assert result["blur_score"] is not None
    assert result["asset_id"] == "blur"
    sharp_result = analyze_asset(_asset(sharp), FFmpegRunner())
    assert sharp_result["blur_score"] < result["blur_score"]


def test_quality_cache_key_tracks_current_file_version(tmp_path):
    from jiuri.engine.asset_quality import _cache_key

    path = _make_clip(
        tmp_path / "cached.mp4", source="testsrc=size=320x180:rate=25:duration=4")
    asset = _asset(path)
    before = _cache_key(asset)
    with path.open("ab") as stream:
        stream.write(b"x")
    assert _cache_key(asset) != before
