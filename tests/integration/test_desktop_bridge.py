# -*- coding: utf-8 -*-
"""桌面桥单元测试（不依赖真实窗口）：拖放队列、路径打开、窗口控制的降级行为。

真实窗口内的拖放/拖动属于人工验收项，见 docs/backend-delivery.md 的「待实测」。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT / "backend", ROOT / "desktop"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from bridge import DesktopBridge  # noqa: E402


class FakeNative:
    def __init__(self, hwnd: int = 1234):
        self.Handle = type("H", (), {"ToInt32": staticmethod(lambda: hwnd)})()


class FakeWindow:
    def __init__(self):
        self.native = FakeNative()
        self.calls: list[str] = []

    def minimize(self):
        self.calls.append("minimize")

    def maximize(self):
        self.calls.append("maximize")

    def restore(self):
        self.calls.append("restore")

    def destroy(self):
        self.calls.append("destroy")

    def evaluate_js(self, script):
        self.calls.append("js:" + script)
        return None


def test_drop_queue_roundtrip():
    bridge = DesktopBridge()
    assert bridge.takeDroppedFiles() == []
    bridge._push_drop([r"C:\素材\视频 一.mp4", r"C:\素材\视频 二.mp4"])
    assert bridge.takeDroppedFiles() == [r"C:\素材\视频 一.mp4", r"C:\素材\视频 二.mp4"]
    assert bridge.takeDroppedFiles() == []


def test_push_drop_notifies_frontend_with_paths():
    """协议：宿主必须把绝对路径作为参数传给 __JIURI_NATIVE_DROP__（前端 App.vue 按 paths 接收）。"""
    bridge = DesktopBridge()
    win = FakeWindow()
    bridge.attach(win)
    path = r"C:\素材 目录\片段 一.mp4"
    bridge._push_drop([path])
    for _ in range(60):
        if any("__JIURI_NATIVE_DROP__" in c for c in win.calls):
            break
        time.sleep(0.05)
    js = [c for c in win.calls if "__JIURI_NATIVE_DROP__" in c]
    assert js, "未向页面发送原生拖放通知"
    assert "__JIURI_NATIVE_DROP__(" in js[-1]
    assert "片段 一.mp4" in js[-1], f"通知里没有路径参数: {js[-1]}"
    # 队列仍可用（供 takeDroppedFiles 主动拉取），两种方式不冲突
    assert bridge.takeDroppedFiles() == [path]


def test_resolve_dropped_files_waits_for_native_queue():
    import threading
    import time
    bridge = DesktopBridge()
    threading.Timer(0.15, lambda: bridge._push_drop([r"C:\a b\片段.mp4"])).start()
    got = bridge.resolveDroppedFiles(1)
    assert got == [r"C:\a b\片段.mp4"]


def test_resolve_dropped_files_returns_empty_without_drop():
    bridge = DesktopBridge()
    started = time.time()
    assert bridge.resolveDroppedFiles(1) == []
    assert time.time() - started >= 1.5, "没有拖入时应等待窗口期再返回空，而不是立刻假装成功"


def test_open_path_rejects_missing(tmp_path):
    bridge = DesktopBridge()
    with pytest.raises(RuntimeError):
        bridge.openPath(str(tmp_path / "不存在"))


def test_open_path_opens_existing_dir(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(os, "startfile", lambda p: opened.append(p), raising=False)
    bridge = DesktopBridge()
    target = tmp_path / "输出 目录"
    target.mkdir()
    assert bridge.openPath(str(target)) is True
    assert opened and opened[0] == str(target)


def test_window_controls_without_window_are_safe():
    bridge = DesktopBridge()
    assert bridge.minimize() is False
    assert bridge.toggleMaximize() is False
    assert bridge.close() is False
    assert bridge.dragWindow() is False


def test_window_controls_delegate_to_window():
    bridge = DesktopBridge()
    win = FakeWindow()
    bridge.attach(win)
    assert bridge.minimize() is True
    assert bridge.toggleMaximize() is True
    assert bridge.close() is True
    assert win.calls == ["minimize", "maximize", "destroy"]


def test_drag_window_uses_caption_hittest(monkeypatch):
    calls = []

    class FakeUser32:
        def ReleaseCapture(self):
            calls.append("release")

        def SendMessageW(self, hwnd, msg, wparam, lparam):
            calls.append((hwnd, msg, wparam, lparam))
            return 0

    import ctypes
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"user32": FakeUser32()})(), raising=False)
    bridge = DesktopBridge()
    bridge.attach(FakeWindow())
    assert bridge.dragWindow() is True
    assert calls[0] == "release"
    assert calls[1] == (1234, 0xA1, 2, 0)


def test_app_info_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    bridge = DesktopBridge(app_version="2.0.0")
    info = bridge.appInfo()
    assert info["version"] == "2.0.0"
    assert info["desktop"] is True
    assert info["dataDir"].endswith("data")
    assert "installed" in info["drop"]


def test_bridge_exposes_only_contract_methods():
    """js_api 会被 pywebview 递归遍历公开属性：必须只有契约方法，没有内部对象。"""
    bridge = DesktopBridge()
    public = [n for n in dir(bridge) if not n.startswith("_")]
    assert set(public) == {
        "attach", "appInfo", "close", "dragWindow", "dropStatus", "installNativeDrop",
        "minimize", "openPath", "pickDirectory", "pickFiles", "resolveDroppedFiles",
        "takeDroppedFiles", "toggleMaximize",
        # 原引擎（完整专业工作台）接线：协议见 docs/legacy-bridge-contract.md
        "legacyInfo", "legacyHealth", "legacyInventory", "legacyRestart",
    }, public

