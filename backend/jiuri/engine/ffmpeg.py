# -*- coding: utf-8 -*-
"""FFmpeg 执行层：定位、探测、结构化进度、取消与进程树回收。

为什么不用 shell 字符串：中文/空格路径一律走 argv 数组，不经 cmd.exe 二次解析，
也不会把用户路径拼进命令串里（命令注入面直接消失）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .. import errors
from ..paths import ffmpeg_dir_candidates

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if IS_WIN else 0

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".flv", ".avi", ".webm", ".m4v", ".ts", ".mts", ".m2ts", ".wmv", ".3gp"}
AUDIO_EXTS = {".mp3", ".wav", ".aac", ".flac", ".m4a", ".ogg", ".wma"}


class EngineError(RuntimeError):
    def __init__(self, code: str, message: str, detail: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail[:4000]}


class Cancelled(EngineError):
    def __init__(self, message: str = "任务已取消"):
        super().__init__(errors.E_CANCELLED, message)


@dataclass
class MediaInfo:
    path: str
    exists: bool = False
    readable: bool = False
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_video: bool = False
    has_audio: bool = False
    video_codec: str = ""
    audio_codec: str = ""
    size_bytes: int = 0
    rotation: int = 0
    error: str = ""

    @property
    def is_video(self) -> bool:
        return self.exists and self.readable and self.has_video and self.duration > 0.05

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "duration": round(self.duration, 3),
            "width": self.width,
            "height": self.height,
            "fps": round(self.fps, 3),
            "has_video": self.has_video,
            "has_audio": self.has_audio,
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
            "size_bytes": self.size_bytes,
            "rotation": self.rotation,
        }


def _iter_exe_dirs() -> Iterable[Path]:
    seen = set()
    for d in ffmpeg_dir_candidates():
        for sub in (d, d / "bin"):
            try:
                key = str(sub).lower()
            except Exception:
                continue
            if key in seen:
                continue
            seen.add(key)
            yield sub


def find_tools(explicit_dir: str | os.PathLike | None = None) -> tuple[str | None, str | None]:
    """返回 (ffmpeg, ffprobe) 绝对路径；找不到给 None。

    顺序：显式目录（配置）→ 程序自带 tools/ffmpeg → PATH。
    不静默借用开发机上的历史安装目录。
    """
    exe = ".exe" if IS_WIN else ""
    dirs: list[Path] = []
    if explicit_dir:
        p = Path(explicit_dir)
        dirs += [p, p / "bin"]
    dirs += list(_iter_exe_dirs())
    for name, holder in (("ffmpeg", 0), ("ffprobe", 1)):
        found = None
        for d in dirs:
            cand = d / (name + exe)
            if cand.is_file():
                found = str(cand)
                break
        if not found:
            found = shutil.which(name)
        if holder == 0:
            ffmpeg = found
        else:
            ffprobe = found
    return ffmpeg, ffprobe


def tools_status(explicit_dir: str | None = None) -> dict:
    ffmpeg, ffprobe = find_tools(explicit_dir)
    return {
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "ffmpeg_available": bool(ffmpeg),
        "ffprobe_available": bool(ffprobe),
        "ffmpeg_version": _version_of(ffmpeg),
        "ffprobe_version": _version_of(ffprobe),
    }


#: `-version` 结果缓存：键 = (路径, 修改时间, 大小)。
#: health 是最常被打的接口（前端轮询 + 每次切页），以前每次都起两个子进程跑 `-version`，
#: 热态约 60ms、冷态（杀软首扫）实测 2.3s，界面上就是「点了要等一下」。
#: 可执行文件不换，版本号不会变；换了文件（mtime/大小变）键就变，自动重新探测。
_VERSION_CACHE: dict[tuple[str, int, int], str] = {}
_VERSION_LOCK = threading.Lock()


def _version_key(exe: str) -> tuple[str, int, int] | None:
    try:
        st = os.stat(exe)
    except OSError:
        return None
    return (os.path.normcase(os.path.abspath(exe)), int(st.st_mtime_ns), int(st.st_size))


def _version_of(exe: str | None) -> str:
    if not exe:
        return ""
    key = _version_key(exe)
    if key is not None:
        with _VERSION_LOCK:
            hit = _VERSION_CACHE.get(key)
        if hit is not None:
            return hit
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, timeout=8,
                             creationflags=CREATE_NO_WINDOW)
        first = (out.stdout or b"").decode("utf-8", "replace").splitlines()
        version = first[0].strip() if first else ""
    except Exception:
        return ""                     # 失败不缓存：下次还会再试
    if key is not None and version:
        with _VERSION_LOCK:
            _VERSION_CACHE[key] = version
    return version


def _kill_tree(proc: subprocess.Popen) -> None:
    """杀整棵进程树：ffmpeg 可能带子进程，只 terminate 父进程会留孤儿。"""
    if proc.poll() is not None:
        return
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10,
                           creationflags=CREATE_NO_WINDOW)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


@dataclass
class RunResult:
    returncode: int
    stderr: str = ""
    stdout: str = ""


class FFmpegRunner:
    """一个任务一个 runner。所有子进程都登记，取消/关闭时统一回收。"""

    def __init__(self, ffmpeg: str | None = None, ffprobe: str | None = None,
                 cancel_event: threading.Event | None = None,
                 log: Callable[[str], None] | None = None,
                 timeout: float | None = None):
        auto_ffmpeg, auto_ffprobe = find_tools()
        self.ffmpeg = ffmpeg or auto_ffmpeg
        self.ffprobe = ffprobe or auto_ffprobe
        self.cancel_event = cancel_event or threading.Event()
        self.log = log or (lambda _m: None)
        self.timeout = timeout
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    # ---------------- 基础 ----------------
    def require(self) -> None:
        if not self.ffmpeg:
            raise EngineError(errors.E_FFMPEG_MISSING, "未找到 ffmpeg，请安装或在设置中指定目录")
        if not self.ffprobe:
            raise EngineError(errors.E_FFPROBE_MISSING, "未找到 ffprobe，请安装或在设置中指定目录")

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancel(self) -> None:
        if self.cancelled():
            raise Cancelled()

    def kill_all(self) -> None:
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            _kill_tree(p)

    def _spawn(self, cmd: Sequence[str], stdin=subprocess.DEVNULL) -> subprocess.Popen:
        proc = subprocess.Popen(
            list(cmd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=stdin,
            creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
        )
        with self._lock:
            self._procs.add(proc)
        return proc

    def _release(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)

    # ---------------- 探测 ----------------
    def probe(self, path: str | os.PathLike) -> MediaInfo:
        p = Path(path)
        info = MediaInfo(path=str(p))
        if not p.exists():
            info.error = errors.E_ASSET_MISSING
            return info
        info.exists = True
        try:
            info.size_bytes = p.stat().st_size
        except OSError as exc:
            info.error = f"{errors.E_ASSET_UNREADABLE}: {exc}"
            return info
        if not self.ffprobe:
            info.error = errors.E_FFPROBE_MISSING
            return info
        cmd = [self.ffprobe, "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", str(p)]
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=30,
                                 creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            info.error = "ffprobe 超时"
            return info
        if out.returncode != 0:
            info.error = (out.stderr or b"").decode("utf-8", "replace")[-400:] or "ffprobe 失败"
            return info
        try:
            data = json.loads((out.stdout or b"").decode("utf-8", "replace") or "{}")
        except Exception as exc:
            info.error = f"ffprobe 输出无法解析: {exc}"
            return info
        info.readable = True
        fmt = data.get("format") or {}
        try:
            info.duration = float(fmt.get("duration") or 0.0)
        except (TypeError, ValueError):
            info.duration = 0.0
        for st in data.get("streams") or []:
            kind = st.get("codec_type")
            if kind == "video" and not info.has_video:
                info.has_video = True
                info.video_codec = str(st.get("codec_name") or "")
                info.width = int(st.get("width") or 0)
                info.height = int(st.get("height") or 0)
                info.fps = _parse_rate(st.get("avg_frame_rate") or st.get("r_frame_rate"))
                try:
                    info.rotation = abs(int(float((st.get("tags") or {}).get("rotate") or 0)))
                except (TypeError, ValueError):
                    info.rotation = 0
                if not info.duration:
                    try:
                        info.duration = float(st.get("duration") or 0.0)
                    except (TypeError, ValueError):
                        pass
            elif kind == "audio" and not info.has_audio:
                info.has_audio = True
                info.audio_codec = str(st.get("codec_name") or "")
        if info.rotation in (90, 270):
            info.width, info.height = info.height, info.width
        if not info.has_video:
            info.error = errors.E_ASSET_NO_VIDEO
        return info

    def verify_video(self, path: str | os.PathLike, min_duration: float = 0.2) -> MediaInfo:
        info = self.probe(path)
        if not info.exists:
            raise EngineError(errors.E_OUTPUT_INVALID, "输出文件未生成", str(path))
        if not info.has_video or info.duration < min_duration:
            raise EngineError(errors.E_OUTPUT_INVALID,
                              "输出文件无法解析出有效视频流",
                              f"duration={info.duration} size={info.size_bytes} err={info.error}")
        return info

    # ---------------- 执行 ----------------
    def run(self, args: Sequence[str], duration: float | None = None,
            on_progress: Callable[[float], None] | None = None,
            stage_note: str = "", timeout: float | None = None) -> RunResult:
        """执行 ffmpeg。args 是输出文件之前的参数（不含 -y / -progress）。"""
        self.require()
        self.check_cancel()
        cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-y",
               "-progress", "pipe:1", "-nostats"] + [str(a) for a in args]
        self.log("[ffmpeg] " + _pretty(cmd))
        proc = self._spawn(cmd)
        err_tail: list[str] = []
        started = time.time()
        limit = timeout or self.timeout
        cancelled = False

        def read_err() -> None:
            assert proc.stderr is not None
            buf = b""
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                buf = (buf + chunk)[-8192:]
            err_tail.append(buf.decode("utf-8", "replace"))

        t_err = threading.Thread(target=read_err, daemon=True)
        t_err.start()

        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                if self.cancelled():
                    cancelled = True
                    _kill_tree(proc)
                    break
                if limit and (time.time() - started) > limit:
                    _kill_tree(proc)
                    raise EngineError(errors.E_TIMEOUT, "FFmpeg 执行超时", stage_note)
                line = raw.decode("utf-8", "replace").strip()
                if not line or on_progress is None or not duration:
                    continue
                frac = _progress_fraction(line, duration)
                if frac is not None:
                    on_progress(max(0.0, min(1.0, frac)))
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                proc.wait(timeout=10)
        finally:
            self._release(proc)
            t_err.join(timeout=2)

        stderr = err_tail[0] if err_tail else ""
        if cancelled or self.cancelled():
            raise Cancelled()
        if proc.returncode != 0:
            raise EngineError(errors.E_FFMPEG_FAILED,
                              f"FFmpeg 返回码 {proc.returncode}",
                              stderr[-2000:] or _pretty(cmd))
        return RunResult(returncode=proc.returncode, stderr=stderr)

    def capture(self, args: Sequence[str], timeout: float = 60) -> str:
        self.require()
        cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-y"] + [str(a) for a in args]
        out = subprocess.run(cmd, capture_output=True, timeout=timeout,
                             creationflags=CREATE_NO_WINDOW)
        text = (out.stderr or b"").decode("utf-8", "replace")
        if out.returncode != 0:
            raise EngineError(errors.E_FFMPEG_FAILED, f"FFmpeg 返回码 {out.returncode}", text[-2000:])
        return text


def _parse_rate(rate: object) -> float:
    try:
        s = str(rate or "0/1")
        if "/" in s:
            a, b = s.split("/", 1)
            b_f = float(b)
            return float(a) / b_f if b_f else 0.0
        return float(s)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def _progress_fraction(line: str, duration: float) -> float | None:
    """解析 -progress 的键值行。out_time_us 是微秒（out_time_ms 名字骗人，也是微秒）。"""
    if "=" not in line:
        return None
    key, _, val = line.partition("=")
    key = key.strip()
    if key not in ("out_time_us", "out_time_ms"):
        return None
    try:
        us = float(val.strip())
    except ValueError:
        return None
    if us <= 0 or duration <= 0:
        return 0.0
    return us / 1_000_000.0 / duration


def _pretty(cmd: Sequence[str]) -> str:
    out = []
    for c in cmd:
        c = str(c)
        out.append('"%s"' % c if (" " in c or not c) else c)
    return " ".join(out)


def check_output_dir(path: str | os.PathLike) -> Path:
    """输出目录必须可写。用真实写文件验证，不信 os.access（Windows 上会骗人）。"""
    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise EngineError(errors.E_OUTPUT_UNWRITABLE, "输出目录无法创建", str(exc))
    probe = p / f".jiuri_write_test_{os.getpid()}_{int(time.time()*1000)}"
    try:
        probe.write_bytes(b"jiuri")
        probe.unlink()
    except OSError as exc:
        raise EngineError(errors.E_OUTPUT_UNWRITABLE, "输出目录不可写", str(exc))
    return p


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}B"
        n /= 1024.0
    return f"{n:.1f}GB"
