# -*- coding: utf-8 -*-
"""引擎公共件：执行上下文、单段渲染、拼接、输出命名。

三条纪律：
1. 进度只由真实 FFmpeg 的 out_time 换算，不猜百分比。
2. 每段编码参数完全一致，拼接才敢用 -c copy；不一致就重编码，不赌。
3. 输出先落工作目录，校验通过才改名到输出目录——半成品不进用户目录。
"""
from __future__ import annotations

import os
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

from .. import errors
from ..paths import work_dir
from .ffmpeg import EngineError, FFmpegRunner


@dataclass
class Ctx:
    """一次任务执行的上下文。emit(stage, progress, message) 写事件。"""
    task_id: str
    runner: FFmpegRunner
    emit: Callable[[str, float | None, str], None]
    log: Callable[[str], None]
    assets: object = None
    work_dir: Path = field(default_factory=work_dir)
    report_result: Callable[[dict], None] | None = None

    def check_cancel(self) -> None:
        self.runner.check_cancel()

    def stage(self, name: str, progress: float | None, message: str) -> None:
        self.check_cancel()
        self.emit(name, progress, message)


def safe_stem(text: str, limit: int = 60) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "")).strip(" .")
    return (cleaned or "未命名")[:limit]


def unique_output(output_dir: Path, prefix: str, index: int) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"{prefix}_{stamp}_{index:02d}"
    out = output_dir / f"{base}.mp4"
    n = 1
    while out.exists():
        n += 1
        out = output_dir / f"{base}_{n}.mp4"
    return out


def write_concat_list(segments: Sequence[Path], list_file: Path) -> Path:
    """concat demuxer 清单。单引号路径要转义，中文/空格/反斜杠都按规范写。"""
    lines = []
    for seg in segments:
        p = str(Path(seg).resolve()).replace("'", "'\\''")
        lines.append(f"file '{p}'")
    list_file.parent.mkdir(parents=True, exist_ok=True)
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return list_file


def _audio_args(has_audio: bool, fade_in: float) -> tuple[list[str], list[str]]:
    """返回 (输入参数, 音频映射/编码参数)。无音轨素材补等长静音，保证每段流结构一致。"""
    inputs: list[str] = []
    if has_audio:
        af = ["-af", f"afade=t=in:st=0:d={fade_in:.2f}"] if fade_in > 0 else []
        return inputs, ["-map", "0:a:0"] + af + ["-c:a", "aac", "-b:a", "192k",
                                                 "-ar", "44100", "-ac", "2"]
    inputs = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    return inputs, ["-map", "1:a:0", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2"]


def render_segment(ctx: Ctx, src: Path, out: Path, start: float, duration: float,
                   width: int, height: int, fps: int, has_audio: bool,
                   zoom: bool = False, fade_in: float = 0.0,
                   on_progress: Callable[[float], None] | None = None,
                   zoom_duration: float | None = None) -> Path:
    """把源素材标准化成一段严格等长、参数统一的片段。"""
    duration = max(0.1, round(float(duration), 3))
    start = max(0.0, round(float(start), 3))
    vf = [
        f"scale={width}:{height}:force_original_aspect_ratio=increase",
        f"crop={width}:{height}",
        f"fps={fps}",
    ]
    if zoom:
        # 真·微变焦：以画面中心为锚点，在片段时长内从 1.0 缓慢推到 1.05
        vf.append(
            "zoompan=z='min(1+0.05*on/{frames},1.05)'"
            ":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d=1:s={width}x{height}:fps={fps}".replace(
                "{frames}", str(max(1, int((zoom_duration or duration) * fps))))
        )
    vf += ["setsar=1", "format=yuv420p"]

    a_inputs, a_args = _audio_args(has_audio, fade_in)
    args = ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(src)] + a_inputs
    args += ["-vf", ",".join(vf), "-map", "0:v:0"] + a_args
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-g", str(max(2, fps * 2)),
             "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out)]
    out.parent.mkdir(parents=True, exist_ok=True)
    ctx.runner.run(args, duration=duration, on_progress=on_progress,
                   stage_note=f"渲染片段 {out.name}")
    if not out.is_file() or out.stat().st_size < 1024:
        raise EngineError(errors.E_ENGINE, "片段渲染未产出有效文件", str(out))
    return out


def concat_segments(ctx: Ctx, segments: Sequence[Path], out: Path,
                    on_progress: Callable[[float], None] | None = None,
                    stage: str = "concatenating") -> Path:
    """拼接。先 -c copy（快），校验不通过再重编码兜底（稳）。"""
    if not segments:
        raise EngineError(errors.E_ENGINE, "没有可拼接的片段")
    list_file = out.parent / "concat.txt"
    write_concat_list(segments, list_file)
    total = 0.0
    for seg in segments:
        try:
            total += ctx.runner.probe(seg).duration
        except Exception:
            pass
    ctx.runner.run(["-f", "concat", "-safe", "0", "-i", str(list_file),
                    "-c", "copy", "-movflags", "+faststart", str(out)],
                   duration=total or None, on_progress=on_progress, stage_note="拼接片段")
    try:
        info = ctx.runner.verify_video(out, min_duration=0.2)
        if total > 0 and abs(info.duration - total) / total > 0.08:
            raise EngineError(errors.E_OUTPUT_INVALID,
                              f"拼接时长偏差过大 {info.duration:.2f}s vs {total:.2f}s")
        return out
    except EngineError:
        ctx.log("[拼接] -c copy 结果校验不通过，改用重编码拼接")
        ctx.runner.run(["-f", "concat", "-safe", "0", "-i", str(list_file),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        "-ar", "44100", "-ac", "2", "-movflags", "+faststart", str(out)],
                       duration=total or None, on_progress=on_progress, stage_note="重编码拼接")
        ctx.runner.verify_video(out, min_duration=0.2)
        return out


def publish(src: Path, dst: Path) -> Path:
    """工作目录 → 输出目录。同盘用 replace，跨盘用 copy2 再删。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        import shutil
        shutil.copy2(src, dst)
        try:
            src.unlink()
        except OSError:
            pass
    return dst


def seeded_shuffle(items: Sequence, seed: str) -> list:
    pool = list(items)
    random.Random(seed).shuffle(pool)
    return pool


def clamp_int(value, low: int, high: int, default: int) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, v))


def clamp_float(value, low: float, high: float, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, v))


def timestamp_tag() -> str:
    return time.strftime("%Y%m%d_%H%M%S")
