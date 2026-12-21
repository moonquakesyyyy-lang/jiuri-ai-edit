"""First-stream black/silence candidates for human review.

The log limit bounds parsing only; FFmpegRunner.capture collects process output.
EOF timestamps are retained as measured, including frame/audio tail differences.
"""
from __future__ import annotations

import math
import re
import subprocess
import time

from .ffmpeg import EngineError


INTERVAL_TIMEOUT_SECONDS = 60.0
MAX_INTERVALS_PER_KIND = 200
MAX_PARSE_LOG_BYTES = 1024 * 1024
MEDIA_END_TOLERANCE_SECONDS = 0.25
BLACK_THRESHOLDS = {"min_seconds": 0.3, "picture_black_ratio": 0.98, "pixel_black_threshold": 0.1}
SILENCE_THRESHOLDS = {"noise_db": -50, "min_seconds": 0.4}
_EVENT = re.compile(r"(black_start|black_end|black_duration|silence_start|silence_end|silence_duration)\s*:\s*([^\s|]+)")
_LABEL = re.compile(r"\b(?:black_start|black_end|black_duration|silence_start|silence_end|silence_duration)\b")


def _stage(kind, status, code):
    return {"status": status, "code": code,
            "stream": "0:v:0" if kind == "black" else "0:a:0",
            "thresholds": dict(BLACK_THRESHOLDS if kind == "black" else SILENCE_THRESHOLDS),
            "ranges": None, "truncated": False}


def interval_report(sha256, audio_present, *, status="skipped", code="DECODE_NOT_COMPLETED"):
    return {"version": 1, "source_sha256": sha256, "timeout_seconds": 0.0,
            "elapsed_ms": 0.0, "max_intervals_per_kind": MAX_INTERVALS_PER_KIND,
            "black": _stage("black", status, code),
            "silence": _stage("silence", "not_applicable", "NO_AUDIO")
            if audio_present is False else _stage("silence", status, code)}


def _number(raw):
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Invalid interval timestamp")
    return value


def parse_intervals(log: str, kind: str, duration: float) -> dict:
    """Parse all events before exposing completed or bounded partial results."""
    if kind not in ("black", "silence"):
        raise ValueError("Unknown interval kind")
    if not isinstance(log, str) or len(log.encode("utf-8")) > MAX_PARSE_LOG_BYTES:
        return _stage(kind, "failed", "LOG_LIMIT_EXCEEDED")
    ranges = []
    count = 0
    previous_end = 0.0
    pending = None
    try:
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            raise ValueError("Invalid media duration")
        for line in log.splitlines():
            labels = [label for label in _LABEL.findall(line) if label.startswith(kind + "_")]
            if not labels:
                continue
            events = [(name, raw) for name, raw in _EVENT.findall(line) if name.startswith(kind + "_")]
            if labels != [name for name, _ in events]:
                raise ValueError("Malformed interval event")
            names = [name for name, _ in events]
            values = [_number(raw) for _, raw in events]
            if kind == "black" and names == ["black_start", "black_end", "black_duration"]:
                start, end, measured_duration = values
            elif kind == "silence" and names == ["silence_start"]:
                if pending is not None or values[0] < previous_end:
                    raise ValueError("Unordered silence start")
                pending = values[0]
                continue
            elif kind == "silence" and names == ["silence_end", "silence_duration"] and pending is not None:
                start = pending
                end, measured_duration = values
                pending = None
            else:
                raise ValueError("Unpaired interval event")
            if start < previous_end or end <= start or abs((end - start) - measured_duration) > 0.02:
                raise ValueError("Invalid interval ordering or duration")
            if end > duration + MEDIA_END_TOLERANCE_SECONDS:
                raise ValueError("Interval exceeds media duration")
            previous_end = end
            count += 1
            if count <= MAX_INTERVALS_PER_KIND:
                ranges.append({"start": start, "end": end})
        if pending is not None:
            raise ValueError("Unclosed EOF interval")
    except (ValueError, OverflowError):
        return _stage(kind, "failed", "PARSE_FAILED")
    truncated = count > MAX_INTERVALS_PER_KIND
    return {**_stage(kind, "partial" if truncated else "completed",
                     "INTERVAL_LIMIT_EXCEEDED" if truncated else "OK"),
            "ranges": ranges, "truncated": truncated}


def inspect_intervals(source, runner, sha256, audio_present, timeout_seconds, duration):
    report = interval_report(sha256, audio_present, code="BUDGET_EXHAUSTED")
    if timeout_seconds < 1:
        return report
    report["timeout_seconds"] = min(INTERVAL_TIMEOUT_SECONDS, timeout_seconds)
    args = ["-v", "info", "-nostats", "-xerror", "-err_detect", "explode",
            "-protocol_whitelist", "file,pipe", "-i", str(source), "-map", "0:v:0"]
    if audio_present:
        args += ["-map", "0:a:0"]
    args += ["-sn", "-dn", "-vf", "blackdetect=d=0.3:pic_th=0.98:pix_th=0.10"]
    if audio_present:
        args += ["-af", "silencedetect=n=-50dB:d=0.4"]
    args += ["-f", "null", "-"]
    started = time.monotonic()
    try:
        log = runner.capture(args, timeout=report["timeout_seconds"])
        report["black"] = parse_intervals(log, "black", duration)
        if audio_present:
            report["silence"] = parse_intervals(log, "silence", duration)
    except (EngineError, OSError, subprocess.TimeoutExpired) as error:
        timed_out = isinstance(error, subprocess.TimeoutExpired) or (
            isinstance(error, EngineError) and error.code == "E_TIMEOUT")
        status = "timeout" if timed_out else "failed"
        code = "INTERVAL_TIMEOUT" if timed_out else "INTERVAL_FAILED"
        report["black"] = _stage("black", status, code)
        if audio_present:
            report["silence"] = _stage("silence", status, code)
    finally:
        report["elapsed_ms"] = round(max(0.0, time.monotonic() - started) * 1000, 2)
    return report
