# -*- coding: utf-8 -*-
"""参考视频自动拆分镜头：FFmpeg 场景检测找切点，再整理成逐镜复刻用的区间表。

只读源文件，不写任何产物。检测失败或没找到切点时按固定间隔切，并如实标出 method。
"""
from __future__ import annotations

import re
import subprocess

from .. import errors
from .ffmpeg import EngineError, FFmpegRunner

#: 场景变化阈值：0.3 在实拍带货片上能找到硬切，又不会把运镜当切点。
SCENE_THRESHOLD = 0.3
#: 短于这个长度的镜头并入前一镜（闪切、转场残帧）。
MIN_SHOT_SECONDS = 1.0
#: 长于这个长度的镜头按等分拆开，避免一镜 20 秒没法逐镜对齐。
MAX_SHOT_SECONDS = 6.0
#: 没有切点时的固定间隔。
FALLBACK_SHOT_SECONDS = 3.0
#: 最多返回这么多镜，超出时合并最短的相邻镜。
MAX_SHOTS = 60

_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


def detect_cut_times(runner: FFmpegRunner, path: str, threshold: float = SCENE_THRESHOLD,
                     timeout: float = 120) -> list[float]:
    """返回场景切点时间（秒，升序）。缩到 160 宽再检测，30 秒素材约 0.5 秒。"""
    vf = "scale=160:-2,select='gt(scene,%.3f)',showinfo" % threshold
    try:
        text = runner.capture(["-i", str(path), "-an", "-sn", "-vf", vf, "-f", "null", "-"],
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        raise EngineError(errors.E_TIMEOUT, "拆分镜头超时", str(path))
    except EngineError as exc:
        if exc.code != errors.E_FFMPEG_FAILED:
            raise
        raise EngineError(errors.E_FFMPEG_FAILED, "拆分镜头失败", exc.detail)
    times: list[float] = []
    for line in text.splitlines():
        if "showinfo" not in line:
            continue
        m = _PTS_RE.search(line)
        if m:
            times.append(float(m.group(1)))
    return sorted(set(times))


def build_shot_ranges(cuts: list[float], duration: float,
                      min_len: float = MIN_SHOT_SECONDS,
                      max_len: float = MAX_SHOT_SECONDS,
                      max_shots: int = MAX_SHOTS) -> list[dict]:
    """把切点整理成首尾相接、覆盖 [0, duration] 的区间列表。"""
    if duration <= 0:
        return []
    bounds = [0.0]
    for t in sorted(cuts):
        if t <= 0 or t >= duration:
            continue
        if t - bounds[-1] < min_len:
            continue                      # 太近：并入前一镜
        bounds.append(t)
    if duration - bounds[-1] < min_len and len(bounds) > 1:
        bounds.pop()                      # 末镜太短：并入前一镜
    bounds.append(duration)

    ranges: list[tuple[float, float]] = []
    for a, b in zip(bounds, bounds[1:]):
        length = b - a
        parts = max(1, int(-(-length // max_len)))    # ceil
        step = length / parts
        for i in range(parts):
            ranges.append((a + step * i, b if i == parts - 1 else a + step * (i + 1)))

    while len(ranges) > max_shots:
        # 合并相邻两镜中总长最短的一对
        k = min(range(len(ranges) - 1), key=lambda i: ranges[i + 1][1] - ranges[i][0])
        ranges[k:k + 2] = [(ranges[k][0], ranges[k + 1][1])]

    return [{"start": round(a, 2), "end": round(b, 2)} for a, b in ranges]


def _annotate_ranges(ranges: list[dict], cuts: list[float], *, fallback: bool) -> list[dict]:
    """Label detector boundaries separately from duration-based subdivisions."""
    detected = sorted(float(t) for t in cuts)
    annotated = []
    for item in ranges:
        start, end = float(item["start"]), float(item["end"])
        if fallback:
            source = "fixed_interval"
        elif start <= 0.02:
            source = "start"
        elif any(abs(start - cut) <= 0.03 for cut in detected):
            source = "detected"
        else:
            source = "duration_split"
        annotated.append({**item, "source": source})
    return annotated


def detect_shots(runner: FFmpegRunner, path: str, duration: float) -> dict:
    """场景检测 + 整理。检测本身失败时退回固定间隔，并给出原因。"""
    method = "scene"
    note = ""
    try:
        cuts = detect_cut_times(runner, path)
    except EngineError as exc:
        cuts = []
        method = "interval"
        note = "画面检测没成功（%s），已按每 %g 秒切一镜" % (exc.message, FALLBACK_SHOT_SECONDS)
    if method == "scene" and not cuts:
        method = "interval"
        note = "没检测到明显的换镜头，已按每 %g 秒切一镜" % FALLBACK_SHOT_SECONDS
    if method == "interval":
        shots = build_shot_ranges([], duration, max_len=FALLBACK_SHOT_SECONDS)
    else:
        shots = build_shot_ranges(cuts, duration)
    shots = _annotate_ranges(shots, cuts, fallback=method == "interval")
    return {"method": method, "note": note, "duration": round(duration, 3),
            "cut_count": len(cuts), "shots": shots,
            "detector": "ffmpeg_scene", "threshold": SCENE_THRESHOLD,
            "min_shot_seconds": MIN_SHOT_SECONDS,
            "max_shot_seconds": MAX_SHOT_SECONDS}
