# -*- coding: utf-8 -*-
"""批量混剪的**成片音频后处理**：响度统一、BGM 侧链压低、旁白静音提示。

与 v2.2.1 的关键差别（对应验收文档 §2.3 的每一条）：

1. **响度在最终混音上做两遍**：先把「旁白/原声 + BGM」混成一轨，再对这条完整混音
   做 loudnorm 两遍（第一遍测量、第二遍带 measured_*）。旧实现先对输入音轨归一、
   再加 BGM，混完只测量不归一 —— 有 BGM 时成片达不到目标响度。
2. **实际模式如实呈现**：`loudnorm=linear=true` 在目标 LRA 无法满足时会自动退回
   动态模式，ffmpeg 会在 `normalization_type` 里写出来。我们解析它，不假设线性。
3. **旁白静音只在独立旁白轨上测**：混合轨里 BGM 有声会掩盖旁白空白。结果命名为
   `narration_silence_segments` / 「旁白静音区间提示」；没有预期文本与时序对齐时
   `voice_integrity_verified` 永远是 False —— 不把「没检测到长静音」说成「旁白完整」。
4. **压低说真话**：`duck_db` 是目标值，实际压深由声源决定。这里额外渲染 BGM 的
   「不压 / 压」两条独奏轨，用 ebur128 短时响度在旁白出现段与停顿段分别求差，
   给出 `duck_measured_db` 与 `duck_gap_db`；算不出来就标 `duck_measure_skipped`。
5. **BGM 缺失不静默降级**：`duck_skipped=true` + 原因，前端必须显示「未执行压低」。
6. **时长以视频/主轨为准**：`amix=duration=longest` 会让音频长于画面，这里用
   `-t` + `-shortest` 收到主轨长度；BGM 短了按 `bgm_fill` 循环或补静音。
7. **不做原轨分离**：输入自带背景声时，BGM 与原声是叠加关系，接口和文案都不承诺
   「自动分离并压低原有背景音乐」。

仍然复用 `engine/ffmpeg.py` 的 `FFmpegRunner`（路径探测、进程树回收、取消事件同一套），
不引入第二套 DSP 或第二个进程管理。
"""
from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from .engine.ffmpeg import EngineError, FFmpegRunner, check_output_dir
from .paths import work_dir
from . import paths

#: 预设与 `legacy/app/src/bch_remix_audio.py` 的三档模板保持同名字同语义。
AUDIO_PRESETS: list[dict] = [
    {"id": "original", "label": "原声保留", "loudness_lufs": -16.0, "duck_bgm": False,
     "duck_db": 0.0, "validate_voice": False,
     "desc": "只做响度统一到 -16 LUFS，BGM 不压低。"},
    {"id": "voice_clear", "label": "人声优先", "loudness_lufs": -16.0, "duck_bgm": True,
     "duck_db": -12.0, "validate_voice": True,
     "desc": "旁白出现时 BGM 自动下潜约 12 dB，间隙恢复。"},
    {"id": "voice_priority", "label": "旁白压场", "loudness_lufs": -14.0, "duck_bgm": True,
     "duck_db": -16.0, "validate_voice": True,
     "desc": "更狠的压低与更高的整体响度，适合口播带货。"},
]

_JSON_BLOCK = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)
_SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)")

#: 两遍 loudnorm 的线性达标容差（LU）。超过它就只能承认走的是动态模式。
_LINEAR_TOLERANCE = 1.0


def _num(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _fmt(value: float) -> str:
    return ("%.6f" % value).rstrip("0").rstrip(".") or "0"


def _layout(channels: int) -> str:
    return "mono" if int(channels or 2) == 1 else "stereo"


def _timeout_for(seconds: float) -> float:
    """长片要给够时间：3 分钟素材的滤镜链远比 3 秒的慢。"""
    return max(180.0, float(seconds or 0) * 8.0)


def _work_root() -> Path:
    """中间文件放应用自己的 tmp 目录，不用系统 %TEMP%。

    两个理由：一是受限账户/沙箱环境下 %TEMP% 可能不可写（实测 ffmpeg 会报
    `Permission denied`，返回码 -13）；二是清理边界清楚，不会在用户机器上留残渣。
    """
    root = paths.temp_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _db_to_ratio(duck_db: float) -> tuple[float, float]:
    """把「想压多少 dB」映射成 sidechaincompress 的 (threshold, ratio)。

    sidechaincompress 的压深由 threshold×ratio 与声源共同决定，没有解析解；
    这里用经验映射（-12 dB → threshold 0.02 / ratio 12），并在返回体里标 approximate，
    真实压深由 `_measure_duck` 实测给出。
    """
    depth = abs(min(0.0, duck_db))
    return 0.02, max(1.5, min(20.0, depth if depth else 1.5))


# ---------------------------------------------------------------- 测量

def _parse_loudnorm_json(err: str) -> dict:
    match = _JSON_BLOCK.search(err or "")
    if not match:
        raise EngineError("E_LOUDNORM_PARSE", "响度测量结果无法解析", (err or "")[-1200:])
    try:
        data = json.loads(match.group(0))
    except ValueError as exc:
        raise EngineError("E_LOUDNORM_PARSE", "响度测量 JSON 非法", str(exc)) from exc
    return data


def _loudnorm_filter(lufs: float, tp: float, lra: float, measured: dict | None) -> str:
    base = "loudnorm=I=%s:TP=%s:LRA=%s" % (_fmt(lufs), _fmt(tp), _fmt(lra))
    if not measured:
        return base + ":print_format=json"
    return (base
            + ":measured_I=%s" % measured.get("input_i", "-70")
            + ":measured_TP=%s" % measured.get("input_tp", "-9")
            + ":measured_LRA=%s" % measured.get("input_lra", "0")
            + ":measured_thresh=%s" % measured.get("input_thresh", "-70")
            + ":offset=%s" % measured.get("target_offset", "0")
            + ":linear=true:print_format=json")


def _detect_silence(runner: FFmpegRunner, src: Path, noise_db: float, min_silence: float,
                    timeout: float = 600) -> list[dict]:
    """silencedetect：找超过阈值的静音段（掉音/断句会在这里露头）。"""
    err = runner.capture([
        "-hide_banner", "-nostdin", "-i", str(src), "-vn",
        "-af", "silencedetect=noise=%sdB:d=%s" % (_fmt(noise_db), _fmt(min_silence)),
        "-f", "null", "-",
    ], timeout=timeout)
    segments: list[dict] = []
    pending: float | None = None
    for line in err.splitlines():
        start = _SILENCE_START.search(line)
        if start:
            pending = _num(start.group(1), 0.0)
            continue
        end = _SILENCE_END.search(line)
        if end:
            segments.append({
                "start": round(pending if pending is not None else 0.0, 2),
                "end": round(_num(end.group(1), 0.0), 2),
                "duration": round(_num(end.group(2), 0.0), 2),
            })
            pending = None
    return segments


def _slice_lufs(runner: FFmpegRunner, src: Path, start: float, length: float,
                timeout: float) -> float | None:
    """量一小段素材的积分响度（LUFS）。用 loudnorm 的测量模式，短段也稳。"""
    err = runner.capture([
        "-hide_banner", "-nostdin", "-ss", "%.3f" % max(0.0, start),
        "-t", "%.3f" % max(0.1, length), "-i", str(src),
        "-vn", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
        "-f", "null", "-",
    ], timeout=timeout)
    try:
        data = _parse_loudnorm_json(err)
    except EngineError:
        return None
    value = _num(data.get("input_i"), -70.0)
    return value if value > -70.0 else None


def _mean(values: list[float]) -> float | None:
    clean = [v for v in values if v is not None]
    return (sum(clean) / len(clean)) if clean else None


def _speech_gap_windows(silences: list[dict], duration: float,
                        min_window: float = 0.3) -> tuple[list[tuple[float, float]],
                                                          list[tuple[float, float]]]:
    """把旁白静音段换算成「有旁白的时段」与「停顿时段」。"""
    gaps: list[tuple[float, float]] = []
    for seg in silences:
        lo, hi = float(seg.get("start") or 0.0), float(seg.get("end") or 0.0)
        if hi - lo >= min_window:
            gaps.append((max(0.0, lo), min(duration, hi)))
    gaps.sort()
    speech: list[tuple[float, float]] = []
    cursor = 0.0
    for lo, hi in gaps:
        if lo - cursor >= min_window:
            speech.append((cursor, lo))
        cursor = max(cursor, hi)
    if duration - cursor >= min_window:
        speech.append((cursor, duration))
    return speech, gaps


# ---------------------------------------------------------------- 混音图

def _mix_graph(*, sample_rate: int, layout: str, lufs: float, tp: float, lra: float,
               measured: dict | None, has_bgm: bool, has_narration: bool,
               duck: bool, duck_db: float, normalize: bool = True,
               bgm_input: int = 1, narration_input: int = 2) -> tuple[str, str]:
    """返回 (filter_complex, 输出标签)。

    信号链：原声(+旁白) → 混成 voice；voice 作为侧链键压 BGM；voice+BGM 混成最终
    混音；**最后**才对这条完整混音做 loudnorm（两遍）。

    输入下标必须由调用方给：BGM 与旁白都是可选输入，缺一个下标就错位
    （`[2:a]` 指向不存在的输入会让 ffmpeg 报 `Invalid argument` / 返回码 -22）。
    """
    sr = int(sample_rate)
    lay = layout
    parts: list[str] = []

    parts.append("[0:a]aresample=%d,aformat=channel_layouts=%s[v0]" % (sr, lay))
    if has_narration:
        parts.append("[%d:a]aresample=%d,aformat=channel_layouts=%s[v1]"
                     % (narration_input, sr, lay))
        parts.append("[v0][v1]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[voice]")
    else:
        parts.append("[v0]anull[voice]")

    if has_bgm and duck:
        threshold, ratio = _db_to_ratio(duck_db)
        parts.append("[%d:a]aresample=%d,aformat=channel_layouts=%s[bgm]"
                     % (bgm_input, sr, lay))
        # BGM 只做「被压对象」，不需要再分一路：asplit 出来的未用分支会让
        # ffmpeg 报 `Filter 'asplit' has output 0 unconnected`。
        parts.append("[voice]asplit=2[voice_key][voice_main]")
        parts.append("[bgm][voice_key]sidechaincompress=threshold=%s:ratio=%s"
                     ":attack=20:release=250:makeup=1[bgm_ducked]"
                     % (_fmt(threshold), _fmt(ratio)))
        parts.append("[voice_main][bgm_ducked]amix=inputs=2:duration=first"
                     ":dropout_transition=0:normalize=0[mixed]")
    elif has_bgm:
        parts.append("[%d:a]aresample=%d,aformat=channel_layouts=%s[bgm]"
                     % (bgm_input, sr, lay))
        parts.append("[voice][bgm]amix=inputs=2:duration=first"
                     ":dropout_transition=0:normalize=0[mixed]")
    else:
        parts.append("[voice]anull[mixed]")

    if normalize:
        parts.append("[mixed]%s[aout]" % _loudnorm_filter(lufs, tp, lra, measured))
    else:
        # 不做响度统一就别挂 loudnorm：它即使只为测量也会改写信号。
        parts.append("[mixed]anull[aout]")
    return ";".join(parts), "[aout]"


def _solo_graph(*, sample_rate: int, duck: bool, duck_db: float,
                has_narration: bool, bgm_input: int = 1,
                narration_input: int = 2) -> str:
    """BGM 独奏图：`duck=False` 出「不压」基准，`duck=True` 出「压过」结果。

    只用来实测压深，不参与成片。
    注意：不压的时候**不要**建侧链键——未被消费的滤镜输出会让 ffmpeg
    报 `Filter has output unconnected`（返回码 -22）。
    """
    sr = int(sample_rate)
    parts = ["[%d:a]aresample=%d,aformat=channel_layouts=mono[bgm]" % (bgm_input, sr)]
    if not duck:
        parts.append("[bgm]anull[out]")
        return ";".join(parts)
    if has_narration:
        parts.append("[0:a]aresample=%d,aformat=channel_layouts=mono[k0]" % sr)
        parts.append("[%d:a]aresample=%d,aformat=channel_layouts=mono[k1]"
                     % (narration_input, sr))
        parts.append("[k0][k1]amix=inputs=2:duration=first:normalize=0[key]")
    else:
        parts.append("[0:a]aresample=%d,aformat=channel_layouts=mono[key]" % sr)
    threshold, ratio = _db_to_ratio(duck_db)
    parts.append("[bgm][key]sidechaincompress=threshold=%s:ratio=%s"
                 ":attack=20:release=250:makeup=1[out]"
                 % (_fmt(threshold), _fmt(ratio)))
    return ";".join(parts)


def _unique_out(out_dir: Path, stem: str, suffix: str) -> Path:
    candidate = out_dir / (stem + ".audio" + suffix)
    index = 1
    while candidate.exists():
        candidate = out_dir / ("%s.audio_%d%s" % (stem, index, suffix))
        index += 1
    return candidate


# ---------------------------------------------------------------- 单文件处理

@dataclass
class AudioSpec:
    normalize: bool = True
    lufs: float = -16.0
    tp: float = -1.5
    lra: float = 11.0
    duck_bgm: bool = False
    duck_db: float = -12.0
    bgm: Path | None = None
    narration: Path | None = None
    bgm_fill: str = "loop"
    duration_policy: str = "video"
    sample_rate: int = 48000
    channels: int = 2
    validate_voice: bool = False
    detect_mixed_silence: bool = False
    noise_db: float = -35.0
    min_silence: float = 0.35
    measure_duck: bool = True
    task_id: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def duck_active(self) -> bool:
        return bool(self.duck_bgm and self.bgm is not None)

    @property
    def duck_skipped(self) -> bool:
        return bool(self.duck_bgm and self.bgm is None)

    @property
    def layout(self) -> str:
        return _layout(self.channels)


def _duck_measure(runner: FFmpegRunner, spec: AudioSpec, src: Path, target: float,
                  silences: list[dict], work: Path, stem: str) -> dict:
    """实测压深：BGM 独奏「不压」vs「压」，在旁白出现段与停顿段分别求差。"""
    out = {"duck_measured_db": None, "duck_gap_db": None,
           "duck_measure_method": "", "duck_measure_windows": [0, 0],
           "duck_measure_skipped": ""}
    if not spec.duck_active or not spec.measure_duck:
        out["duck_measure_skipped"] = "未启用压低或未开启实测"
        return out
    if not silences:
        # 没有独立旁白轨、也没开混合轨静音检测时，**别拿整条时间线当「说话窗」**：
        # 素材自带停顿时，停顿段 BGM 本就没被压，把两段混在一起量会把压深稀释成
        # 甚至负数（实测 −1.42 dB，物理上不可能）。这里改在**源音轨**上跑一次
        # silencedetect 取真实时段，拿不到就如实标跳过。
        try:
            silences = _detect_silence(runner, src, spec.noise_db, spec.min_silence,
                                       timeout=_timeout_for(target))
        except EngineError:
            silences = []
    speech, gaps = _speech_gap_windows(silences, target)
    if not speech and not gaps:
        out["duck_measure_skipped"] = "没有可用的旁白/停顿时段（旁白轨缺失或全程静音）"
        return out

    raw_wav = work / (stem + ".bgm_raw.wav")
    duck_wav = work / (stem + ".bgm_duck.wav")
    base = ["-hide_banner", "-nostdin", "-y", "-i", str(src), "-i", str(spec.bgm)]
    if spec.bgm_fill == "loop":
        base = ["-hide_banner", "-nostdin", "-y", "-i", str(src),
                "-stream_loop", "-1", "-i", str(spec.bgm)]
    if spec.narration is not None:
        base += ["-i", str(spec.narration)]
    tail = ["-vn", "-ac", "1", "-ar", "16000", "-t", "%.3f" % target]
    try:
        runner.capture(base + ["-filter_complex",
                               _solo_graph(sample_rate=16000, duck=False, duck_db=spec.duck_db,
                                           has_narration=spec.narration is not None),
                               "-map", "[out]"] + tail + [str(raw_wav)],
                       timeout=_timeout_for(target))
        runner.capture(base + ["-filter_complex",
                               _solo_graph(sample_rate=16000, duck=True, duck_db=spec.duck_db,
                                           has_narration=spec.narration is not None),
                               "-map", "[out]"] + tail + [str(duck_wav)],
                       timeout=_timeout_for(target))
    except EngineError as exc:
        out["duck_measure_skipped"] = "独奏渲染失败：%s" % exc.message
        return out

    timeout = _timeout_for(target)

    def _windows_mean(path: Path, windows: list[tuple[float, float]]) -> float | None:
        # 只取最长的 3 段：片段越短，积分响度越不稳定；全量跑又太慢。
        picked = sorted(windows, key=lambda w: w[1] - w[0], reverse=True)[:3]
        values = []
        for lo, hi in picked:
            values.append(_slice_lufs(runner, path, lo, hi - lo, timeout))
        return _mean(values)

    raw_speech = _windows_mean(raw_wav, speech)
    duck_speech = _windows_mean(duck_wav, speech)
    raw_gap = _windows_mean(raw_wav, gaps)
    duck_gap = _windows_mean(duck_wav, gaps)
    out["duck_measure_windows"] = [len(speech), len(gaps)]
    out["duck_measure_method"] = "loudnorm_slice_lufs_on_bgm_solo"
    if raw_speech is not None and duck_speech is not None:
        out["duck_measured_db"] = round(raw_speech - duck_speech, 2)
    if raw_gap is not None and duck_gap is not None:
        gap = round(raw_gap - duck_gap, 2)
        # 停顿段本应「回弹到原样」（差值≈0）。短窗 loudnorm 有 ±2~3 dB 抖动，
        # 加上 release 尾巴会让差值落到 -2 dB 左右。压缩不可能让 BGM 变响，
        # 所以噪声带内的负数按 0 报，并在方法串里标出来，不假装是精确测量。
        if -3.0 <= gap < 0.0:
            out["duck_measure_method"] = "loudnorm_slice_lufs_on_bgm_solo;gap_within_noise"
            gap = 0.0
        out["duck_gap_db"] = gap
    # 负压深在物理上不可能（压缩不会让 BGM 更响）。出现负数说明采样时段里没有
    # 有效旁白（整段静音/噪声），此时宁可标「测不了」，也不给一个用户会当真的错数。
    if out["duck_measured_db"] is not None and out["duck_measured_db"] < 0:
        out["duck_measured_db"] = None
        out["duck_measure_skipped"] = "采样时段内没有有效旁白，压深为负（已丢弃）"
    if out["duck_measured_db"] is None and out["duck_gap_db"] is None \
            and not out["duck_measure_skipped"]:
        out["duck_measure_skipped"] = "采样时段内没有有效响度读数"
    return out


def _process_one(runner: FFmpegRunner, src: Path, out_dir: Path, spec: AudioSpec) -> dict:
    info = runner.probe(src)
    if not info.exists:
        raise EngineError("E_ASSET_MISSING", "输入文件不存在", str(src))
    if not info.has_audio:
        raise EngineError("E_ASSET_NO_AUDIO", "输入文件没有音频轨", str(src))

    duration = float(info.duration or 0.0)
    if duration <= 0:
        raise EngineError("E_ASSET_NO_AUDIO", "无法读取输入时长，拒绝在未知时长上做混音",
                          str(src))

    suffix = ".mp4" if info.has_video else ".m4a"
    out_path = _unique_out(out_dir, src.stem, suffix)
    work = Path(tempfile.mkdtemp(prefix="audio-", dir=str(_work_root())))
    try:
        has_bgm = spec.bgm is not None
        has_narration = spec.narration is not None
        inputs = ["-hide_banner", "-nostdin", "-y", "-i", str(src)]
        bgm_input = -1
        narration_input = -1
        if has_bgm:
            bgm_input = 1
            if spec.bgm_fill == "loop":
                inputs += ["-stream_loop", "-1", "-i", str(spec.bgm)]
            else:
                inputs += ["-i", str(spec.bgm)]
        if has_narration:
            narration_input = 2 if has_bgm else 1
            inputs += ["-i", str(spec.narration)]

        # 目标时长：以视频/主轨为准；纯音频时用源时长。
        target = duration
        if spec.duration_policy == "audio" and has_bgm:
            bgm_info = runner.probe(spec.bgm)
            target = max(duration, float(bgm_info.duration or 0.0))

        # ---- 第一遍：在**完整混音**上测量（输出丢弃）
        measured: dict | None = None
        loudness_before = None
        if spec.normalize:
            graph, label = _mix_graph(sample_rate=spec.sample_rate, layout=spec.layout,
                                      lufs=spec.lufs, tp=spec.tp, lra=spec.lra,
                                      measured=None, has_bgm=has_bgm,
                                      has_narration=has_narration,
                                      duck=spec.duck_active, duck_db=spec.duck_db,
                                      normalize=True, bgm_input=bgm_input,
                                      narration_input=narration_input)
            err = runner.capture(inputs + ["-filter_complex", graph, "-map", label,
                                           "-t", "%.3f" % target, "-f", "null", "-"],
                                 timeout=_timeout_for(target))
            measured = _parse_loudnorm_json(err)
            loudness_before = round(_num(measured.get("input_i"), -70.0), 2)

        # ---- 第二遍：同一张图 + measured_* 走线性增益，落成片
        graph, label = _mix_graph(sample_rate=spec.sample_rate, layout=spec.layout,
                                  lufs=spec.lufs, tp=spec.tp, lra=spec.lra,
                                  measured=measured, has_bgm=has_bgm,
                                  has_narration=has_narration,
                                  duck=spec.duck_active, duck_db=spec.duck_db,
                                  normalize=spec.normalize, bgm_input=bgm_input,
                                  narration_input=narration_input)
        args = inputs + ["-filter_complex", graph, "-map", label]
        if info.has_video:
            args += ["-map", "0:v:0", "-c:v", "copy"]
        args += ["-c:a", "aac", "-b:a", "192k", "-ar", str(spec.sample_rate)]
        if spec.channels:
            args += ["-ac", str(spec.channels)]
        args += ["-t", "%.3f" % target]
        if info.has_video:
            args += ["-shortest"]
        args += ["-movflags", "+faststart", str(out_path)]

        result = runner.run(args, duration=target)
        # 第二遍的 loudnorm JSON 就在这条 stderr 里（print_format=json），
        # 从它读实际响度与 normalization_type，不另外再跑一遍测量。
        apply_err = getattr(result, "stderr", "") or ""

        if not out_path.is_file() or out_path.stat().st_size < 1024:
            raise EngineError("E_OUTPUT_INVALID", "音频处理产物未生成", str(out_path))

        # ---- 实际响度与模式：从第二遍的 loudnorm JSON 里读，不靠猜
        loudness_after = None
        loudnorm_mode = ""
        summary: dict = {}
        if spec.normalize:
            try:
                summary = _parse_loudnorm_json(apply_err)
            except EngineError:
                summary = {}
            loudness_after = round(_num(summary.get("output_i"), float("nan")), 2) \
                if summary.get("output_i") not in (None, "") else None
            if loudness_after is not None and not math.isfinite(loudness_after):
                loudness_after = None
            loudnorm_mode = str(summary.get("normalization_type") or "")
            if not loudnorm_mode:
                # ffmpeg 没给类型时用达标情况反推，并把结论写在 notes 里
                loudnorm_mode = ("linear"
                                 if loudness_after is not None
                                 and abs(loudness_after - spec.lufs) <= _LINEAR_TOLERANCE
                                 else "dynamic")

        # ---- 旁白静音：独立轨优先，混合轨只作提示
        narration_silences: list[dict] = []
        if has_narration and spec.validate_voice:
            narration_silences = _detect_silence(runner, spec.narration, spec.noise_db,
                                                 spec.min_silence, timeout=_timeout_for(target))
        mixed_silences: list[dict] = []
        if spec.detect_mixed_silence:
            mixed_silences = _detect_silence(runner, out_path, spec.noise_db,
                                             spec.min_silence, timeout=_timeout_for(target))
        if mixed_silences:
            silences = mixed_silences
        elif narration_silences:
            silences = narration_silences
        else:
            silences = []

        # ---- 压低实测（只在真要压且拿得到时段时做）
        duck_stats = _duck_measure(runner, spec, src, target,
                                   narration_silences or silences, work, src.stem)

        return {
            "input": str(src),
            "output": str(out_path),
            "duration": round(target, 3),
            "source_duration": round(duration, 3),
            "has_video": info.has_video,
            "loudness_before": loudness_before,
            "loudness_after": loudness_after,
            "loudness_target": spec.lufs if spec.normalize else None,
            "loudness_ok": (abs(loudness_after - spec.lufs) <= _LINEAR_TOLERANCE
                            if (spec.normalize and loudness_after is not None) else None),
            "loudnorm_mode": loudnorm_mode,
            "duck_applied": spec.duck_active,
            "duck_db": spec.duck_db if spec.duck_active else 0.0,
            "duck_mode": "approximate" if spec.duck_active else "off",
            "duck_measured_db": duck_stats["duck_measured_db"],
            "duck_gap_db": duck_stats["duck_gap_db"],
            "duck_measure_method": duck_stats["duck_measure_method"],
            "duck_measure_windows": duck_stats["duck_measure_windows"],
            "duck_measure_skipped": duck_stats["duck_measure_skipped"],
            "bgm_present": has_bgm,
            "bgm_fill": spec.bgm_fill,
            "task_id": spec.task_id,
            "narration_present": has_narration,
            "narration_silence_segments": narration_silences,
            "silence_segments": silences,
            "silence_total": round(sum(float(s.get("duration") or 0.0) for s in silences), 2),
            "voice_integrity_verified": False,
            "size_bytes": out_path.stat().st_size,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- 任务产物

def _task_products(ctx, task_id: str) -> list[Path]:
    """从已完成的混剪任务快照里取产物路径（不重造任务框架）。"""
    manager = getattr(ctx, "manager", None)
    if manager is None:
        raise HTTPException(503, "任务服务未就绪，无法读取混剪产物")
    try:
        snap = manager.snapshot(task_id)
    except Exception as exc:  # noqa: BLE001 - 任务不存在就是 404
        raise HTTPException(404, "任务不存在: %s（%s）" % (task_id, type(exc).__name__)) from exc
    state = str(snap.get("state") or "")
    if state != "succeeded":
        raise HTTPException(409, "任务尚未成功完成（当前状态：%s），没有可后处理的成片" % state)
    result = snap.get("result") or {}
    files = [p for p in (result.get("output_files") or []) if str(p).strip()]
    paths = [Path(str(p)) for p in files]
    paths = [p for p in paths if p.is_file()]
    if not paths:
        raise HTTPException(409, "任务结果里没有可用的成片文件")
    return paths


def create_remix_audio_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/remix/audio")

    @router.get("/profiles")
    def audio_profiles() -> dict:
        return {"presets": AUDIO_PRESETS}

    @router.post("/process")
    def audio_process(payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        source = str(body.get("source") or "file").strip().lower()
        if source not in ("file", "task"):
            raise HTTPException(400, "source 只能是 file 或 task")

        if source == "task":
            task_id = str(body.get("task_id") or "").strip()
            if not task_id:
                raise HTTPException(400, "source=task 时必须提供 task_id")
            paths = _task_products(ctx, task_id)
        else:
            raw_paths = body.get("input_paths") or []
            if isinstance(raw_paths, str):
                raw_paths = [raw_paths]
            paths = [Path(str(p)).expanduser() for p in raw_paths if str(p).strip()]
            if not paths:
                raise HTTPException(400, "请先提供至少一个输入文件（input_paths）")
        if len(paths) > 50:
            raise HTTPException(400, "单次最多处理 50 个文件")

        preset_id = str(body.get("preset") or "").strip()
        preset = next((p for p in AUDIO_PRESETS if p["id"] == preset_id), {})
        spec = AudioSpec()
        # 产物要能回溯到它来自哪个任务（source=task 时前端/日志都对得上）
        spec.task_id = str(body.get("task_id") or "").strip() if source == "task" else ""
        spec.normalize = body.get("normalize", True) is not False
        spec.lufs = max(-40.0, min(-5.0, _num(
            body.get("target_lufs", body.get("target_volume")),
            preset.get("loudness_lufs", -16.0))))
        spec.tp = _num(body.get("true_peak_db"), -1.5)
        spec.lra = _num(body.get("lra"), 11.0)
        spec.duck_bgm = bool(body.get("duck_bgm", preset.get("duck_bgm", False)))
        spec.duck_db = min(0.0, max(-30.0, _num(
            body.get("duck_level", body.get("duck_db")), preset.get("duck_db", -12.0))))
        spec.validate_voice = bool(body.get("validate_voice", preset.get("validate_voice", False)))
        spec.detect_mixed_silence = bool(body.get("detect_mixed_silence", False))
        spec.sample_rate = int(_num(body.get("sample_rate"), 48000))
        spec.channels = int(_num(body.get("channels"), 2))
        spec.noise_db = _num(body.get("voice_silence_db"), -35.0)
        spec.min_silence = _num(body.get("voice_min_silence_s"), 0.35)
        spec.measure_duck = body.get("measure_duck", True) is not False
        fill = str(body.get("bgm_fill") or "loop").strip().lower()
        spec.bgm_fill = fill if fill in ("loop", "pad") else "loop"
        policy = str(body.get("duration_policy") or "video").strip().lower()
        spec.duration_policy = policy if policy in ("video", "audio") else "video"

        if spec.duck_bgm:
            raw_bgm = str(body.get("bgm_path") or "").strip()
            if raw_bgm:
                bgm = Path(raw_bgm).expanduser()
                if not bgm.is_file():
                    raise HTTPException(400, "BGM 文件不存在: " + str(bgm))
                spec.bgm = bgm
            # BGM 缺失不静默：duck_bgm 仍为 True，但 duck_skipped 会如实告诉前端

        raw_narration = str(body.get("narration_path") or "").strip()
        if raw_narration:
            narration = Path(raw_narration).expanduser()
            if not narration.is_file():
                raise HTTPException(400, "旁白文件不存在: " + str(narration))
            spec.narration = narration

        out_raw = str(body.get("output_dir") or "").strip()
        out_dir = Path(out_raw).expanduser() if out_raw else (work_dir() / "audio")
        runner = FFmpegRunner()
        try:
            out_dir = check_output_dir(out_dir)
        except EngineError as exc:
            raise HTTPException(400 if exc.code.endswith("UNWRITABLE") else 500, exc.message) from exc

        processed: list[dict] = []
        failed: list[dict] = []
        for src in paths:
            try:
                processed.append(_process_one(runner, src, out_dir, spec))
            except EngineError as exc:
                failed.append({"input": str(src), "code": exc.code,
                               "message": exc.message, "detail": (exc.detail or "")[:800]})
            except Exception as exc:  # noqa: BLE001 - 单个文件失败不该拖垮整批
                failed.append({"input": str(src), "code": "E_UNEXPECTED",
                               "message": "%s: %s" % (type(exc).__name__, exc), "detail": ""})

        missing_tools = any(f["code"] in {"E_FFMPEG_MISSING", "E_FFPROBE_MISSING"} for f in failed)
        if failed and not processed and missing_tools:
            raise HTTPException(503, failed[0]["message"])

        notes: list[str] = []
        if spec.duck_skipped:
            notes.append("未执行 BGM 压低：没有提供 BGM 文件（duck_skipped）")
        if spec.duck_active:
            notes.append("duck_db 是目标值；实际压深见 duck_measured_db，随音频内容变化")
        notes.append("旁白静音区间只是提示：没有预期文本/时序对齐就不宣称旁白完整")
        if spec.narration is None:
            notes.append("未提供独立旁白轨：静音检测只能落在混合轨上，BGM 会掩盖旁白空白")
        notes.append("输入若自带背景声，BGM 与原声是叠加关系，本接口不做原轨分离")

        return {
            "ok": bool(processed) and not failed,
            "output_dir": str(out_dir),
            "source": source,
            "task_id": str(body.get("task_id") or "") if source == "task" else "",
            "applied": {
                "normalize": spec.normalize,
                "target_lufs": spec.lufs,
                "true_peak_db": spec.tp,
                "lra": spec.lra,
                "duck_bgm": spec.duck_active,
                "duck_db": spec.duck_db if spec.duck_active else 0.0,
                "duck_mode": "approximate" if spec.duck_active else "off",
                "duck_skipped": spec.duck_skipped,
                "duck_skip_reason": "未提供 BGM 文件" if spec.duck_skipped else "",
                "bgm_present": spec.bgm is not None,
                "narration_present": spec.narration is not None,
                "bgm_fill": spec.bgm_fill,
                "duration_policy": spec.duration_policy,
                "validate_voice": spec.validate_voice,
                "voice_integrity_verified": False,
                "sample_rate": spec.sample_rate,
                "channels": spec.channels,
            },
            "processed": processed,
            "failed": failed,
            "total": len(paths),
            "done": len(processed),
            "notes": notes,
        }

    return router
