"""本地成片技术检查，所有测量绑定同一 SHA-256。

inspect_output 返回固定字段；decode.ok 仅表示全部音视频流完成解码。
audio 测量第一音轨，未知或非有限读数为 None，失败时 audio 为 None。
warnings 为可读提示，decode.code 为稳定状态码；原始工具输出不进入报告。
limits 给出单文件准入和各阶段秒数上限，两遍 hash 共用 30 秒预算。
probe 的 30 秒由 FFmpegRunner 保证，结束时复算 hash 并核对文件身份。
intervals v1 独立检查第一音视频流，最多 60 秒；330 秒调度预算预留
最终 hash 剩余额度及 5 秒收尾。同步文件读取按块检查时间。
支持自包含 MP4/MOV、Matroska/WebM、AVI、FLV 容器。

准入、hash 超时和文件变化抛 EngineError，code 分别为 E_OUTPUT_PATH_INVALID、
E_OUTPUT_SIZE_LIMIT、E_OUTPUT_DURATION_LIMIT、E_OUTPUT_DURATION_INVALID、
E_OUTPUT_HASH_TIMEOUT、E_OUTPUT_CHANGED、E_OUTPUT_UNREADABLE。
探测、解码、响度工具失败返回报告；异常 message/detail 均不含输入路径。
"""
from __future__ import annotations

import hashlib
import math
import os
import stat
import subprocess
import time
from pathlib import Path

from .ffmpeg import EngineError, FFmpegRunner
from .output_quality_intervals import (
    INTERVAL_TIMEOUT_SECONDS, MAX_PARSE_LOG_BYTES, inspect_intervals, interval_report,
)
from ..remix_audio_api import _parse_loudnorm_json


MAX_SIZE_BYTES = 1024 * 1024 * 1024
MAX_DURATION_SECONDS = 600.0
HASH_TIMEOUT_SECONDS = 30.0
PROBE_TIMEOUT_SECONDS = 30.0
DECODE_TIMEOUT_SECONDS = 120.0
AUDIO_TIMEOUT_SECONDS = 120.0
HASH_CHUNK_BYTES = 1024 * 1024
TOTAL_BUDGET_SECONDS = 330.0
FINALIZE_RESERVE_SECONDS = 5.0


def _finite(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _signature(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _assert_unchanged(source: Path, stream, initial: os.stat_result) -> None:
    try:
        stable = (_signature(source.stat()) == _signature(initial)
                  and _signature(os.fstat(stream.fileno()))[:4] == _signature(initial)[:4])
    except OSError:
        stable = False
    if not stable:
        raise EngineError("E_OUTPUT_CHANGED", "检查期间文件发生变化，请对稳定成片重新检查")


def _local_path(path: str | os.PathLike) -> Path:
    try:
        raw = os.fspath(path)
        if not isinstance(raw, str) or not raw or "://" in raw or "\x00" in raw:
            raise ValueError
        if raw.startswith(("\\\\", "//")):
            raise ValueError
        source = Path(raw).resolve(strict=True)
        if str(source).startswith(("\\\\", "//")):
            raise ValueError
        return source
    except (OSError, TypeError, ValueError, RuntimeError):
        raise EngineError("E_OUTPUT_PATH_INVALID", "需要可读取的本地普通文件") from None


def _self_contained(header: bytes) -> bool:
    return (header[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")
            or header.startswith(b"\x1aE\xdf\xa3")
            or (header.startswith(b"RIFF") and header[8:12] == b"AVI ")
            or header.startswith(b"FLV\x01"))


def _decode_status(ok: bool, code: str, message: str, timed_out: bool = False) -> dict:
    return {"ok": ok, "code": code, "message": message, "timed_out": timed_out,
            "timeout_seconds": DECODE_TIMEOUT_SECONDS}


def _tool_failure(exc: Exception, stage: str) -> tuple[str, str, bool]:
    timed_out = (isinstance(exc, subprocess.TimeoutExpired)
                 or isinstance(exc, EngineError) and exc.code == "E_TIMEOUT")
    if timed_out:
        return f"E_OUTPUT_{stage}_TIMEOUT", "检查超时，未完成该阶段", True
    if isinstance(exc, EngineError) and exc.code in (
        "E_CANCELLED", "E_FFMPEG_MISSING", "E_FFPROBE_MISSING",
    ):
        return exc.code, "检查已取消或所需工具不可用", False
    return f"E_OUTPUT_{stage}_FAILED", "检查失败，请确认成片可正常读取和解码", False


def _measure(source: Path, runner: FFmpegRunner, report: dict) -> None:
    try:
        info = runner.probe(source)
    except (EngineError, OSError, subprocess.TimeoutExpired, ValueError) as exc:
        report["decode"] = _decode_status(False, *_tool_failure(exc, "PROBE"))
        return
    if not info.readable or not info.has_video:
        timed_out = "超时" in info.error or "timeout" in info.error.lower()
        report["decode"] = _decode_status(
            False, "E_OUTPUT_PROBE_TIMEOUT" if timed_out else "E_OUTPUT_PROBE_FAILED",
            "探测超时" if timed_out else "无法探测有效视频流", timed_out,
        )
        return
    duration = _finite(info.duration)
    if duration is None or duration <= 0:
        raise EngineError("E_OUTPUT_DURATION_INVALID", "无法确定有效时长，停止同步检查")
    if duration > MAX_DURATION_SECONDS:
        raise EngineError("E_OUTPUT_DURATION_LIMIT", "视频时长超过 600 秒同步检查上限")
    report.update(duration=duration, width=info.width, height=info.height,
                  video_codec=info.video_codec, audio_present=info.has_audio)
    try:
        runner.capture([
            "-v", "error", "-xerror", "-err_detect", "explode",
            "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-map", "0:v", "-map", "0:a?", "-sn", "-dn", "-f", "null", "-",
        ], timeout=DECODE_TIMEOUT_SECONDS)
    except (EngineError, OSError, subprocess.TimeoutExpired) as exc:
        report["decode"] = _decode_status(False, *_tool_failure(exc, "DECODE"))
        return
    report["decode"] = _decode_status(True, "OK", "全部音视频流已完成解码")
    if not info.has_audio:
        report["warnings"].append("成片没有音轨")
        return
    try:
        stderr = runner.capture([
            "-v", "info", "-xerror", "-err_detect", "explode",
            "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-af", "loudnorm=print_format=json", "-f", "null", "-",
        ], timeout=AUDIO_TIMEOUT_SECONDS)
        measured = _parse_loudnorm_json(stderr)
        report["audio"] = {"integrated_lufs": _finite(measured.get("input_i")),
                           "true_peak_dbfs": _finite(measured.get("input_tp"))}
        if any(value is None for value in report["audio"].values()):
            report["warnings"].append("第一音轨响度或真峰值不可测，读数为 null")
    except (EngineError, OSError, subprocess.TimeoutExpired) as exc:
        code, message, _ = _tool_failure(exc, "AUDIO")
        report["warnings"].append(f"{code}: {message}")


def inspect_output(path: str | os.PathLike, runner: FFmpegRunner | None = None) -> dict:
    """同步检查已登记的本地成片；调用方负责登记归属校验及并发控制。"""
    source = _local_path(path)
    try:
        initial = source.stat()
        if not stat.S_ISREG(initial.st_mode):
            raise EngineError("E_OUTPUT_PATH_INVALID", "需要可读取的本地普通文件")
        if initial.st_size > MAX_SIZE_BYTES:
            raise EngineError("E_OUTPUT_SIZE_LIMIT", "文件超过 1 GiB 同步检查上限")
        report = {
            "sha256": None, "size_bytes": initial.st_size, "duration": None,
            "width": None, "height": None, "video_codec": None, "audio_present": None,
            "decode": _decode_status(False, "E_OUTPUT_UNCHECKED", "尚未完成检查"),
            "audio": None, "warnings": [], "scope": "technical_only",
            "limits": {"max_size_bytes": MAX_SIZE_BYTES,
                       "max_duration_seconds": MAX_DURATION_SECONDS,
                       "hash_timeout_seconds": HASH_TIMEOUT_SECONDS,
                       "probe_timeout_seconds": PROBE_TIMEOUT_SECONDS,
                       "decode_timeout_seconds": DECODE_TIMEOUT_SECONDS,
                       "audio_timeout_seconds": AUDIO_TIMEOUT_SECONDS,
                       "interval_timeout_seconds": INTERVAL_TIMEOUT_SECONDS,
                       "total_budget_seconds": TOTAL_BUDGET_SECONDS,
                       "finalize_reserve_seconds": FINALIZE_RESERVE_SECONDS,
                       "interval_parse_log_max_bytes": MAX_PARSE_LOG_BYTES},
        }
        with source.open("rb", buffering=0) as stream:
            try:
                _assert_unchanged(source, stream, initial)
                digest = hashlib.sha256()
                hash_started = time.monotonic()
                deadline = hash_started + HASH_TIMEOUT_SECONDS
                remaining = initial.st_size
                header = b""
                while remaining:
                    chunk = stream.read(min(HASH_CHUNK_BYTES, remaining))
                    if time.monotonic() > deadline:
                        raise EngineError("E_OUTPUT_HASH_TIMEOUT", "文件 hash 计算超过 30 秒上限")
                    if not chunk:
                        raise EngineError("E_OUTPUT_CHANGED", "检查期间文件发生变化")
                    if not header:
                        header = chunk[:16]
                    digest.update(chunk)
                    remaining -= len(chunk)
                hash_elapsed = time.monotonic() - hash_started
                _assert_unchanged(source, stream, initial)
                report["sha256"] = digest.hexdigest()
                active_runner = None
                if _self_contained(header):
                    active_runner = runner if runner is not None else FFmpegRunner()
                    _measure(source, active_runner, report)
                else:
                    report["decode"] = _decode_status(
                        False, "E_OUTPUT_CONTAINER_UNSUPPORTED",
                        "文件头无效或容器不受支持；支持 MP4/MOV、Matroska/WebM、AVI、FLV",
                    )
                if not report["decode"]["ok"]:
                    report["warnings"].append(report["decode"]["message"])
                report["intervals"] = interval_report(report["sha256"], report["audio_present"])
                if report["decode"]["ok"]:
                    available = (TOTAL_BUDGET_SECONDS - (time.monotonic() - hash_started)
                                 - max(0.0, HASH_TIMEOUT_SECONDS - hash_elapsed)
                                 - FINALIZE_RESERVE_SECONDS)
                    report["intervals"] = inspect_intervals(
                        source, active_runner, report["sha256"], report["audio_present"], available,
                        report["duration"])
                _assert_unchanged(source, stream, initial)
                stream.seek(0)
                verified = hashlib.sha256()
                deadline = time.monotonic() + max(0.0, HASH_TIMEOUT_SECONDS - hash_elapsed)
                remaining = initial.st_size
                while remaining:
                    chunk = stream.read(min(HASH_CHUNK_BYTES, remaining))
                    if time.monotonic() > deadline:
                        raise EngineError("E_OUTPUT_HASH_TIMEOUT", "文件 hash 计算超过 30 秒上限")
                    if not chunk:
                        raise EngineError("E_OUTPUT_CHANGED", "检查期间文件发生变化")
                    verified.update(chunk)
                    remaining -= len(chunk)
                if verified.hexdigest() != report["sha256"]:
                    raise EngineError("E_OUTPUT_CHANGED", "检查期间文件内容发生变化")
                return report
            finally:
                _assert_unchanged(source, stream, initial)
    except OSError:
        raise EngineError("E_OUTPUT_UNREADABLE", "本地成片读取失败") from None
