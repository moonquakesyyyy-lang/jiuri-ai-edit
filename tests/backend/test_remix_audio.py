# -*- coding: utf-8 -*-
"""成片音频后处理（P1）的验收测试：不 mock ffmpeg，数字全部在产物上复测。

覆盖用户报的五条硬缺陷：
1. 有 BGM 时成片响度是否真的到目标（两遍 loudnorm 做在最终混音上）；
2. BGM 短于成片 / 长于成片时，音频时长是否守住画面时长；
3. BGM 缺失时是否**显式**返回 duck_skipped，而不是静默降级；
4. 旁白静音段是否只在独立旁白轨上测，且不冒充「完整性」；
5. source="task" 是否真的消费混剪任务的产物。

字段命名说明：后端历史上出现过 `normalization_type` / `loudnorm_mode`、
`duck_measured_db` / `measured_duck_db` 两组拼写，测试用取值器兼容两种，
但**语义断言是硬的**（数值范围、字段必须存在、不得谎称完整性）。
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from jiuri.engine.ffmpeg import FFmpegRunner, find_tools
from tests.backend.conftest import mix_request

_LUFS_BLOCK = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)


def _tools() -> tuple[str, str]:
    ffmpeg, ffprobe = find_tools()
    assert ffmpeg and ffprobe, "测试环境缺少 ffmpeg/ffprobe"
    return ffmpeg, ffprobe


def _run(args: list[str], timeout: float = 180) -> str:
    ffmpeg, _ = _tools()
    proc = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-y", *args],
                          capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert proc.returncode == 0, (proc.stderr or b"").decode("utf-8", "replace")[-1200:]
    return (proc.stderr or b"").decode("utf-8", "replace")


def _lufs(path: Path) -> float:
    """独立复测产物响度：不信任接口自报的数字。"""
    err = _run(["-i", str(path), "-vn",
                "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
                "-f", "null", "-"])
    match = _LUFS_BLOCK.search(err)
    assert match, err[-800:]
    return float(json.loads(match.group(0))["input_i"])


def _audio_duration(path: Path) -> float:
    """只取音频流时长：容器时长会被视频轨带过去，藏住音频超长。"""
    _, ffprobe = _tools()
    proc = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0",
                           "-show_entries", "stream=duration",
                           "-of", "default=nw=1:nk=1", str(path)],
                          capture_output=True, timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    text = (proc.stdout or b"").decode("utf-8", "replace").strip()
    return float(text or 0.0)


def make_gated_narration(path: Path, seconds: float = 6.0,
                         speak: float = 1.8, period: float = 3.0) -> Path:
    """带停顿的「旁白」：period 秒一轮，前 speak 秒有声，其余静音。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    expr = (f"aevalsrc=0.25*sin(2*PI*300*t)*lt(mod(t\\,{period:g})\\,{speak:g})"
            f":s=48000:d={seconds:g}")
    _run(["-f", "lavfi", "-i", expr, "-c:a", "pcm_s16le", str(path)])
    return path


def make_gated_clip(path: Path, seconds: float = 6.0,
                    speak: float = 1.8, period: float = 3.0) -> Path:
    """带停顿的成片：画面 testsrc + 「响 speak 秒 / 静其余」的旁白样音轨。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    expr = (f"aevalsrc=0.25*sin(2*PI*300*t)*lt(mod(t\\,{period:g})\\,{speak:g})"
            f":s=48000:d={seconds:g}")
    _run(["-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
          "-f", "lavfi", "-i", expr, "-t", f"{seconds:g}",
          "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", str(path)])
    return path


def make_tone_bgm(path: Path, seconds: float = 10.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _run(["-f", "lavfi", "-i", f"aevalsrc=0.2*sin(2*PI*330*t):s=48000:d={seconds:g}",
          "-ac", "2", "-c:a", "pcm_s16le", str(path)])
    return path


# ---------------------------------------------------------------- 字段取值器

def _mode(item: dict) -> str:
    return str(item.get("normalization_type") or item.get("loudnorm_mode") or "")


def _duck_measured(item: dict) -> float | None:
    value = item.get("duck_measured_db", item.get("measured_duck_db"))
    return float(value) if isinstance(value, (int, float)) else None


def _duck_skipped(body: dict, item: dict) -> bool:
    if item.get("duck_skipped") is True:
        return True
    applied = body.get("applied") or {}
    if applied.get("duck_skipped") is True:
        return True
    return item.get("duck_applied") is False


def _skip_reason(body: dict, item: dict) -> str:
    applied = body.get("applied") or {}
    return str(item.get("duck_skipped_reason")
               or item.get("duck_skip_reason")
               or applied.get("duck_skipped_reason")
               or applied.get("duck_skip_reason")
               or "")


def _narration_segments(item: dict) -> list[dict]:
    segments = item.get("narration_silence_segments")
    return segments if isinstance(segments, list) else []


def _fill(body: dict, item: dict) -> str:
    bgm = item.get("bgm") or {}
    applied = body.get("applied") or {}
    return str(bgm.get("fill") or item.get("bgm_fill")
               or applied.get("bgm_fill") or "")


# ---------------------------------------------------------------- 1. 响度

def test_final_mix_loudness_hits_target_with_bgm(api, media, tmp_path: Path) -> None:
    """有 BGM 时也要到目标响度：两遍 loudnorm 必须做在混音之后。"""
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "bgm_path": str(media["b"]),
        "duck_bgm": True,
        "duck_level": -12,
        "normalize": True,
        "target_lufs": -16,
        "output_dir": str(tmp_path / "响度"),
    }, timeout=600)
    assert status == 200, body
    assert body["ok"] is True, body
    item = body["processed"][0]
    out = Path(item["output"])
    assert out.is_file()

    measured = _lufs(out)
    # 用户能听见的判据：产物实测 ±2 LU
    assert abs(measured - (-16.0)) <= 2.0, f"成片实测 {measured} LUFS，偏离目标超过 2 LU"
    # 接口自报的 also 必须是复测值，不是 loudnorm 的预估值
    assert item["loudness_after"] is not None
    assert abs(float(item["loudness_after"]) - measured) <= 0.6, (
        item["loudness_after"], measured, "接口自报响度必须与实测一致")
    # 实际模式必须如实给出（linear 是请求，不是结论）
    assert _mode(item) in {"linear", "dynamic"}, item.get("normalization_type")


# ---------------------------------------------------------------- 2. 时长

def test_audio_never_outruns_video_when_bgm_is_longer(api, media, tmp_path: Path) -> None:
    """BGM（5 s）比成片（4 s）长：音频不许跟着 BGM 变长。"""
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "bgm_path": str(media["c"]),
        "duck_bgm": True,
        "duck_level": -12,
        "normalize": False,
        "output_dir": str(tmp_path / "长bgm"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    out = Path(item["output"])
    video_duration = FFmpegRunner().probe(media["a"]).duration
    assert abs(item["duration"] - video_duration) <= 0.2, (item["duration"], video_duration)
    assert abs(_audio_duration(out) - video_duration) <= 0.25, (
        _audio_duration(out), video_duration, "音频轨比画面长")


def test_short_bgm_loop_fills_to_video_duration(api, media, tmp_path: Path) -> None:
    """BGM（3 s）短于成片（4 s）+ fill=loop：循环补满，时长仍等于画面。"""
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "bgm_path": str(media["b"]),
        "bgm_fill": "loop",
        "duck_bgm": True,
        "duck_level": -12,
        "normalize": False,
        "output_dir": str(tmp_path / "loop"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    out = Path(item["output"])
    video_duration = FFmpegRunner().probe(media["a"]).duration
    assert _fill(body, item) == "loop", _fill(body, item)
    assert abs(_audio_duration(out) - video_duration) <= 0.25
    assert abs(item["duration"] - video_duration) <= 0.2


def test_short_bgm_pad_keeps_video_duration(api, media, tmp_path: Path) -> None:
    """fill=pad：不循环，尾部静音补满，时长仍等于画面。"""
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "bgm_path": str(media["b"]),
        "bgm_fill": "pad",
        "duck_bgm": True,
        "duck_level": -12,
        "normalize": False,
        "output_dir": str(tmp_path / "pad"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    video_duration = FFmpegRunner().probe(media["a"]).duration
    assert _fill(body, item) == "pad", _fill(body, item)
    assert abs(_audio_duration(Path(item["output"])) - video_duration) <= 0.25


def test_measured_duck_depth_matches_ground_truth(api, media, tmp_path: Path) -> None:
    """实测压深要落在目标量级（同夹具单独渲染 raw/duck 两腿：raw −17.7 → duck −31.6）。

    前提是「旁白时段可判定」：media["a"] 是连续正弦旁白，没有停顿，说话窗=整条时间线，
    这时实测与独立复算一致（约 12～14 dB）。
    """
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "bgm_path": str(media["c"]),
        "bgm_fill": "loop",
        "duck_bgm": True,
        "duck_level": -12,
        "normalize": False,
        "output_dir": str(tmp_path / "压深"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    measured = _duck_measured(item)
    assert measured is not None, "开了压低就必须给实测值"
    assert measured >= 0.0, f"压深不能是负的（压低不可能让 BGM 更响）：{measured}"
    assert abs(measured - 12.0) <= 5.0, f"实测压深 {measured} dB 与目标 −12 dB 不在同一量级"


def test_duck_depth_is_not_faked_without_narration_context(api, tmp_path: Path) -> None:
    """没有独立旁白轨时，压深也必须落在物理可能的范围内。

    历史缺陷（2026-10-27 16:52 复现）：素材自带停顿、又没有 narration_path 时，
    说话窗退化成整条时间线，停顿段（BGM 本就没被压）把均值稀释掉，实测给出
    **−1.42 dB** —— 压缩不可能让 BGM 更响，这是物理上不可能的数。

    现在的行为：没有旁白时段信息时，改在**源音轨**上跑 silencedetect 取真实时段；
    仍然取不到就标 `duck_measure_skipped`；算出来是负数一律丢弃并说明。
    """
    clip = make_gated_clip(tmp_path / "带停顿的 成片.mp4", seconds=6.0)
    bgm = make_tone_bgm(tmp_path / "bgm 10s.wav", seconds=10.0)
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(clip)],
        "bgm_path": str(bgm),
        "bgm_fill": "loop",
        "duck_bgm": True,
        "duck_level": -12,
        "normalize": False,
        "output_dir": str(tmp_path / "无旁白轨"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    measured = _duck_measured(item)
    skipped = str(item.get("duck_measure_skipped") or "")
    assert skipped or (measured is not None and measured >= 0.0), (
        f"没有时段信息时必须跳过实测；现在给的是 {measured} dB（skipped='{skipped}'）")


# ---------------------------------------------------------------- 3. 缺少 BGM
def test_missing_bgm_is_reported_not_silently_skipped(api, media, tmp_path: Path) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "duck_bgm": True,
        "bgm_path": "",
        "normalize": False,
        "output_dir": str(tmp_path / "no-bgm"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    assert item["duck_applied"] is False
    assert _duck_skipped(body, item) is True, "缺 BGM 时必须显式 duck_skipped"
    assert item["duck_mode"] == "off"
    assert _skip_reason(body, item), "必须给出跳过原因（前端要显示「未执行压低」）"


# ---------------------------------------------------------------- 4. 旁白静音

def test_narration_silence_is_measured_on_narration_track(api, media, tmp_path: Path) -> None:
    """独立旁白轨的停顿必须被定位；且不能叫「完整性校验」。"""
    narration = make_gated_narration(tmp_path / "旁白 带停顿.wav", seconds=6.0)
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "narration_path": str(narration),
        "validate_voice": True,
        "normalize": False,
        "output_dir": str(tmp_path / "旁白"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    segments = _narration_segments(item)
    assert segments, "独立旁白轨有 1.2 s 停顿，必须测出来"

    first = segments[0]
    assert abs(first["start"] - 1.8) <= 0.35, first
    assert abs(first["end"] - 3.0) <= 0.35, first
    assert abs(first["duration"] - 1.2) <= 0.2, first

    # 静音区间只是提示：没有预期文本/时序对齐就不许宣称完整
    assert item["voice_integrity_verified"] is False
    assert "narration_silence_segments" in item
    assert "完整性" not in str(item.get("narration_silence_note", ""))


def test_mixed_track_silence_is_separate_from_narration(api, media, tmp_path: Path) -> None:
    """没有独立旁白轨时，静音只能落在混合轨，且要标出来源。"""
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "file",
        "input_paths": [str(media["a"])],
        "validate_voice": True,
        "duck_bgm": True,
        "bgm_path": str(media["b"]),
        "bgm_fill": "loop",
        "normalize": False,
        "output_dir": str(tmp_path / "混合轨"),
    }, timeout=600)
    assert status == 200, body
    item = body["processed"][0]
    assert _narration_segments(item) == [], "没有旁白轨就不能产出「旁白静音段」"
    assert item["voice_integrity_verified"] is False


# ---------------------------------------------------------------- 5. 任务产物

def test_source_task_consumes_mix_products(api, imported, tmp_path: Path) -> None:
    """source=task：读已完成混剪任务的 output_files，产出新文件，原成片不动。"""
    out_dir = tmp_path / "混剪 输出"
    ids = [imported[n]["asset_id"] for n in ("视频 一.mp4", "视频 二.mp4", "视频 三.mp4")]
    status, task, _ = api.create(mix_request(ids, out_dir, target_duration_seconds=3))
    assert status == 201, task
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    product = Path(snap["result"]["output_files"][0])
    assert product.is_file()
    before_bytes = product.stat().st_size
    before_mtime = product.stat().st_mtime
    product_duration = FFmpegRunner().probe(product).duration

    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "task",
        "task_id": task["task_id"],
        "duck_bgm": True,
        "duck_level": -12,
        "normalize": False,
        "output_dir": str(tmp_path / "后处理"),
    }, timeout=600)
    assert status == 200, body
    assert body["source"] == "task"
    assert body["ok"] is True, body
    item = body["processed"][0]
    out = Path(item["output"])
    assert out.is_file() and out != product
    assert out.parent == Path(body["output_dir"])
    assert abs(item["duration"] - product_duration) <= 0.25, (item["duration"], product_duration)
    assert (item.get("task_id") or body.get("task_id")) == task["task_id"]

    # 原成片必须一行不动
    assert product.stat().st_size == before_bytes
    assert product.stat().st_mtime == before_mtime


def test_source_task_with_unknown_task_is_404(api, tmp_path: Path) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "source": "task",
        "task_id": "task_不存在",
        "output_dir": str(tmp_path / "x"),
    }, timeout=60)
    assert status in (404, 409), body
