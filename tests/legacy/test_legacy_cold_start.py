# -*- coding: utf-8 -*-
"""原引擎冷启动提速的回归测试（零网络，不起真引擎）。

实测由来（2026-11-06，D:\\J2 安装版运行时）：
  · import web_server：包里没有字节码，首次 19.7s / 之后 2.6–3.4s；预编译后 1.6–1.7s；
  · 依赖探测（Chrome/Node/Hypit CLI/Kino）串行，冷态 5.4s；
  · 第一次 health 里同步跑 NVENC 实测编码，冷态 13.1s —— 而就绪探活正是那第一次。
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_bootstrap():
    spec = importlib.util.spec_from_file_location(
        "legacy_bootstrap_under_test", ROOT / "legacy_compat" / "legacy_bootstrap.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LB = _load_bootstrap()


# ---------------- NVENC 后台实测 ----------------

def _fake_web_server(gate: threading.Event, calls: list):
    W = types.SimpleNamespace()
    W._NVENC = {"checked": False, "available": False, "reason": ""}

    def _nvenc_probe():
        calls.append(time.monotonic())
        if not W._NVENC["checked"]:
            W._NVENC["checked"] = True
            gate.wait(5)                      # 模拟冷态 ffmpeg 硬编实测
            W._NVENC["available"] = True
        return dict(W._NVENC)

    W._nvenc_probe = _nvenc_probe
    W.health = lambda: {"nvenc": W._nvenc_probe()}
    return W


def test_health_does_not_wait_for_nvenc_and_never_reports_false_negative():
    gate, calls = threading.Event(), []
    W = _fake_web_server(gate, calls)
    thread = LB._install_nvenc_warmup(W)
    assert thread is not None
    t = time.monotonic()
    nv = W.health()["nvenc"]
    assert time.monotonic() - t < 0.5, "health 不能等 NVENC 实测"
    # 原实现并发调用会拿到 checked=True/available=False 的假结论；实测中必须是「检测中」
    assert nv == {"checked": False, "available": False, "reason": "NVENC 检测中"}
    gate.set()
    thread.join(5)
    assert W.health()["nvenc"] == {"checked": True, "available": True, "reason": ""}
    assert len(calls) == 2              # 后台一次 + 实测完成后的一次读取，没有重复实测


def test_warmup_is_skipped_when_engine_has_no_nvenc_probe():
    assert LB._install_nvenc_warmup(types.SimpleNamespace(health=lambda: {})) is None


def test_warmup_failure_still_unblocks_health():
    W = types.SimpleNamespace()

    def boom():
        raise RuntimeError("ffmpeg 不存在")

    W._nvenc_probe = boom
    thread = LB._install_nvenc_warmup(W)
    thread.join(5)
    with pytest.raises(RuntimeError):   # 实测结束后行为与原函数一致（原函数自己兜底异常）
        W._nvenc_probe()


# ---------------- Agents SDK 后台预加载 ----------------

def _fake_runtime(gate: threading.Event, enabled=True):
    state = {"loaded": False}

    def _sdk():
        gate.wait(5)
        state["loaded"] = True
        return object(), None

    rt = types.SimpleNamespace(
        enabled=lambda: enabled, _sdk=_sdk,
        runtime_status=lambda: {"enabled": enabled, "sdk_available": True,
                                "sdk_version": "0.22.3", "tracing_disabled": state["loaded"] or None,
                                "error": ""})
    return types.SimpleNamespace(bch_agent_runtime=rt), state


def test_agents_sdk_loads_in_background_and_status_says_loading():
    gate = threading.Event()
    W, state = _fake_runtime(gate)
    thread = LB._install_agents_sdk_warmup(W)
    t = time.monotonic()
    st = W.bch_agent_runtime.runtime_status()
    assert time.monotonic() - t < 0.5
    assert st["loading"] is True and st["sdk_available"] is None and st["error"] == ""
    gate.set()
    thread.join(5)
    assert state["loaded"] is True
    st = W.bch_agent_runtime.runtime_status()
    assert "loading" not in st and st["tracing_disabled"] is True   # 加载完与原函数一致


def test_agents_sdk_warmup_respects_switch_off():
    gate = threading.Event()
    gate.set()
    W, state = _fake_runtime(gate, enabled=False)
    LB._install_agents_sdk_warmup(W).join(5)
    assert state["loaded"] is False, "开关关着就不该加载 SDK"


# ---------------- 依赖探测并行 ----------------

def test_dependency_probes_run_in_parallel(monkeypatch, tmp_path):
    pkg = tmp_path / "pkg"
    hypit = pkg / "vendor" / "hypit"
    for rel in ("node/node.exe", "bin/hypit.mjs", "catalog.json",
                "browser/chrome-headless-shell-win64/chrome-headless-shell.exe"):
        (hypit / rel).parent.mkdir(parents=True, exist_ok=True)
        (hypit / rel).write_text("{}" if rel.endswith(".json") else "x", encoding="utf-8")
    kino = pkg / "runtime" / "kino" / "python.exe"
    kino.parent.mkdir(parents=True)
    kino.write_text("x", encoding="utf-8")
    monkeypatch.setattr(LB, "PKG_ROOT", pkg)

    active, peak, lock = [0], [0], threading.Lock()

    def slow_probe(exe, args, timeout=25.0):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.3)
        with lock:
            active[0] -= 1
        return 0, "%s-ok" % Path(exe).stem

    monkeypatch.setattr(LB, "_run_probe", slow_probe)
    sys.modules.setdefault("bch_hypit_tools", types.SimpleNamespace(
        _default_config_path=lambda: tmp_path / "config.ini", hypit_read_settings=lambda p: {}))
    t = time.monotonic()
    out = LB._dependency_probes()
    elapsed = time.monotonic() - t
    assert peak[0] == 4, "四个探测应同时在跑"
    assert elapsed < 0.9, "串行要 1.2s，并行应 ≈ 0.3s，实际 %.2fs" % elapsed
    # 结果与串行实现字段一致
    assert out["hypit"]["node"]["ok"] and out["hypit"]["cli"]["ok"] and out["hypit"]["browser"]["ok"]
    assert out["kino"]["ok"] and out["kino"]["version"] == "python-ok"


def test_missing_binaries_are_reported_not_probed(monkeypatch, tmp_path):
    monkeypatch.setattr(LB, "PKG_ROOT", tmp_path / "empty")
    called = []
    monkeypatch.setattr(LB, "_run_probe", lambda *a, **k: called.append(a) or (0, "x"))
    sys.modules.setdefault("bch_hypit_tools", types.SimpleNamespace(
        _default_config_path=lambda: tmp_path / "c.ini", hypit_read_settings=lambda p: {}))
    out = LB._dependency_probes()
    assert called == []
    assert out["hypit"]["node"] == {"path": str(tmp_path / "empty" / "vendor" / "hypit" / "node" / "node.exe"),
                                    "present": False, "ok": False, "version": "missing"}
    assert out["kino"]["ok"] is False


# ---------------- 打包预编译 ----------------

def test_build_script_precompiles_after_legacy_refresh():
    text = (ROOT / "scripts" / "build_electron_candidate.ps1").read_text(encoding="utf-8")
    refresh = text.index("legacy 铺入完成，受维护源码/模板/配置已刷新")
    compile_step = text.index("precompile_legacy.py")
    assert compile_step > refresh, "必须在源码刷新之后编译，否则 pyc 对应的是旧源码"


def test_precompile_uses_mtime_independent_invalidation():
    """安装器复制会改 mtime：timestamp 模式的 pyc 装完全部失效，必须用 hash 模式。"""
    text = (ROOT / "scripts" / "precompile_legacy.py").read_text(encoding="utf-8")
    assert '"--invalidation-mode", "unchecked-hash"' in text


def test_repo_legacy_bootstrap_copy_matches_compat_source():
    a = (ROOT / "legacy_compat" / "legacy_bootstrap.py").read_bytes()
    b = ROOT / "legacy" / "app" / "src" / "legacy_bootstrap.py"
    if b.is_file():
        assert b.read_bytes() == a
