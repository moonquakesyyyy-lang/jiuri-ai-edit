# -*- coding: utf-8 -*-
"""流畅性：health 不再每次起子进程问 ffmpeg 版本号。

health 被前端轮询、每次切页也会打；以前每次跑两遍 `ffmpeg -version` / `ffprobe -version`，
热态约 60ms、冷态实测 2.3s。版本号只跟可执行文件有关，按 (路径, mtime, 大小) 缓存。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from jiuri.engine import ffmpeg as F  # noqa: E402


class _Out:
    def __init__(self, text: str):
        self.stdout = text.encode()


def _fake_exe(tmp_path, name="ffmpeg.exe", content=b"v1"):
    p = tmp_path / name
    p.write_bytes(content)
    return str(p)


def test_version_is_probed_once_per_executable(tmp_path, monkeypatch):
    F._VERSION_CACHE.clear()
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return _Out("ffmpeg version 7.1 Copyright\n")

    monkeypatch.setattr(F.subprocess, "run", fake_run)
    exe = _fake_exe(tmp_path)
    assert [F._version_of(exe) for _ in range(5)] == ["ffmpeg version 7.1 Copyright"] * 5
    assert len(calls) == 1, "同一个可执行文件只该起一次子进程"


def test_replaced_executable_is_probed_again(tmp_path, monkeypatch):
    F._VERSION_CACHE.clear()
    answers = iter(["ffmpeg version 7.1", "ffmpeg version 8.0"])
    monkeypatch.setattr(F.subprocess, "run", lambda cmd, **kw: _Out(next(answers) + "\n"))
    exe = _fake_exe(tmp_path)
    assert F._version_of(exe) == "ffmpeg version 7.1"
    Path(exe).write_bytes(b"a much longer replacement binary")   # 大小变了
    os.utime(exe, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    assert F._version_of(exe) == "ffmpeg version 8.0"


def test_failed_probe_is_not_cached(tmp_path, monkeypatch):
    F._VERSION_CACHE.clear()
    state = {"n": 0}

    def flaky(cmd, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise OSError("杀软正在扫描")
        return _Out("ffmpeg version 7.1\n")

    monkeypatch.setattr(F.subprocess, "run", flaky)
    exe = _fake_exe(tmp_path)
    assert F._version_of(exe) == ""
    assert F._version_of(exe) == "ffmpeg version 7.1"   # 失败那次没被记住


def test_tools_status_repeat_calls_spawn_nothing(tmp_path, monkeypatch):
    """模拟 health 被连打 10 次：只有第一次真起子进程。"""
    F._VERSION_CACHE.clear()
    ffmpeg = _fake_exe(tmp_path, "ffmpeg.exe")
    ffprobe = _fake_exe(tmp_path, "ffprobe.exe")
    monkeypatch.setattr(F, "find_tools", lambda explicit=None: (ffmpeg, ffprobe))
    calls = []
    monkeypatch.setattr(F.subprocess, "run", lambda cmd, **kw: (calls.append(cmd), _Out("x version 1\n"))[1])
    for _ in range(10):
        status = F.tools_status(None)
    assert status["ffmpeg_version"] == "x version 1"
    assert len(calls) == 2, calls


# ---------------- Hypit 自检：health 不等过期后的完整重测 ----------------

import threading  # noqa: E402

from jiuri import hypit_health as H  # noqa: E402


def _slow_probe(monkeypatch, results):
    """把真实探测换成：每次调用都卡在一个事件上，并依次返回 results。"""
    gate = threading.Event()
    calls = {"n": 0}

    def fake():
        calls["n"] += 1
        if calls["n"] > 1:
            gate.wait(5)
        return dict(results[min(calls["n"] - 1, len(results) - 1)])

    monkeypatch.setattr(H, "_probe_uncached", fake)
    return gate, calls


def test_summary_expired_cache_returns_immediately_and_refreshes(monkeypatch):
    H.clear_cache()
    gate, calls = _slow_probe(monkeypatch, [
        {"ok": True, "code": None, "message": "就绪", "checks": []},
        {"ok": False, "code": "E_X", "message": "坏了", "checks": [{"id": "runtime", "ok": False}]},
    ])
    assert H.summary()["ready"] is True              # 首次：同步探测
    monkeypatch.setattr(H, "CACHE_TTL_SECONDS", 0.0)  # 立刻过期
    assert H.summary()["ready"] is True              # 不阻塞：先回旧值（后台那次卡在 gate 上）
    assert calls["n"] == 2
    assert H.summary()["ready"] is True              # 刷新进行中：不重复起线程
    assert calls["n"] == 2
    gate.set()
    for _ in range(100):
        if not H._REFRESHING:
            break
        threading.Event().wait(0.02)
    monkeypatch.setattr(H, "CACHE_TTL_SECONDS", 60.0)
    assert H.summary()["ready"] is False             # 后台结果到位
    H.clear_cache()


def test_summary_first_call_and_after_clear_are_synchronous(monkeypatch):
    H.clear_cache()
    gate, calls = _slow_probe(monkeypatch, [{"ok": False, "code": "E_X", "message": "x", "checks": []}])
    gate.set()
    assert H.summary()["ready"] is False             # 没有旧值时不编「可用」
    H.clear_cache()
    assert H.summary()["ready"] is False
    assert calls["n"] == 2
    H.clear_cache()
