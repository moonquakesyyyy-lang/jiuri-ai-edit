# -*- coding: utf-8 -*-
"""桌面原生桥：窗口控制、文件/目录选择、结果目录打开、原生拖放。

为什么不用浏览器那套：
- `File` 对象在 WebView2 里拿不到绝对路径，拖放必须走 Windows 原生 WM_DROPFILES / OLE。
  这里关闭 WebView2 自己的外部拖放（AllowExternalDrop=False），把 OLE 拖放交还宿主窗体，
  再从 `DataFormats.FileDrop` 取真实路径。拿不到就明确返回失败，不让前端以为拿到了。
- 顶部拖动区用 WM_NCLBUTTONDOWN + HTCAPTION 交给 Windows 自己拖，按钮/输入框不受影响。
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import threading
import time
from pathlib import Path
from typing import Any

WM_NCLBUTTONDOWN = 0xA1
HTCAPTION = 2
GA_ROOT = 2


class DesktopBridge:
    """pywebview 的 js_api 对象。方法名与前端契约保持一致（camelCase）。"""

    def __init__(self, window=None, service=None, app_version: str = "2.0.0", legacy=None):
        self._window = window
        self._service = service
        self._legacy = legacy
        self._app_version = app_version
        self._drop_queue: queue.Queue[list[str]] = queue.Queue(maxsize=32)
        self._drop_ok = False
        self._drop_scheduled = False
        self._drop_err = ""
        self._drop_ext_disabled = False
        self._last_dir = ""
        self._lock = threading.Lock()

    # ---------------- 基础 ----------------
    def attach(self, window) -> None:
        """窗口创建后回填引用。注意：不能用公开属性名保存 window——
        pywebview 会递归遍历 js_api 的公开属性并尝试序列化，撞上 .NET 窗口对象会爆栈。"""
        self._window = window

    def _hwnd(self) -> int:
        native = getattr(self._window, "native", None)
        if native is None:
            return 0
        try:
            return int(native.Handle.ToInt32())
        except Exception:
            return 0

    def _notify_js(self, script: str) -> None:
        """JS 通知放后台线程：evaluate_js 会等 JS 执行完，在 UI 线程里直接调会卡死消息泵。"""
        def run():
            try:
                self._window.evaluate_js(script)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def _require_window(self):
        if self._window is None:
            raise RuntimeError("桌面窗口尚未就绪")
        return self._window

    # ---------------- 文件/目录 ----------------
    def pickFiles(self) -> list[str]:
        import webview
        win = self._require_window()
        result = win.create_file_dialog(
            webview.FileDialog.OPEN, allow_multiple=True,
            file_types=("视频文件 (*.mp4;*.mov;*.mkv;*.flv;*.avi;*.webm;*.m4v;*.ts)",
                        "所有文件 (*.*)"))
        if not result:
            return []
        return [str(p) for p in result]

    def pickDirectory(self) -> str | None:
        import webview
        win = self._require_window()
        result = win.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None
        if isinstance(result, (list, tuple)):
            return str(result[0]) if result else None
        return str(result)

    def openPath(self, path: str = "") -> bool:
        """打开输出目录/文件。空串 = 打开用户数据目录（验证页用）。"""
        from jiuri import paths
        target = str(path or "").strip()
        if not target:
            target = str(paths.user_data_dir())
        p = Path(target)
        if not p.exists():
            raise RuntimeError(f"路径不存在: {target}")
        os.startfile(str(p))  # noqa: S606 - 桌面壳的明确职责
        if p.is_dir():
            self._last_dir = str(p)
        return True

    # ---------------- 原生拖放 ----------------
    def installNativeDrop(self) -> bool:
        """把拖放接管到宿主窗体。

        关键：pywebview 的 loaded 回调跑在**工作线程**，直接写 WinForms 属性会跨线程互等死锁
        （实测：窗口卡在 loaded 之后、HTTP 被 GIL 饿死）。这里只做 BeginInvoke 投递，
        真正的属性写入与事件订阅在 UI 线程执行；结果通过 dropStatus() 异步查询。
        """
        if self._drop_ok or self._drop_scheduled:
            return True
        try:
            form = self._window.native
            from System import Action
            form.BeginInvoke(Action(self._install_drop_on_ui))
            self._drop_scheduled = True
            return True
        except Exception as exc:
            self._drop_err = f"{type(exc).__name__}: {exc}"
            return False

    def _install_drop_on_ui(self) -> None:
        """必须在 UI 线程执行（由 BeginInvoke 调度进来）。"""
        try:
            from System.Windows.Forms import DataFormats, DragDropEffects
            form = self._window.native
            # 1) 关掉 WebView2 自己的外部拖放，让 OLE 拖放落到宿主窗体
            try:
                form.webview.AllowExternalDrop = False
                self._drop_ext_disabled = True
            except Exception as exc:
                self._drop_ext_disabled = False
                self._drop_err = f"AllowExternalDrop: {type(exc).__name__}: {exc}"
            form.AllowDrop = True

            def on_enter(sender, e):
                try:
                    if e.Data.GetDataPresent(DataFormats.FileDrop):
                        e.Effect = DragDropEffects.Copy
                except Exception:
                    pass

            def on_drop(sender, e):
                try:
                    if not e.Data.GetDataPresent(DataFormats.FileDrop):
                        return
                    raw = e.Data.GetData(DataFormats.FileDrop)
                    paths = [str(x) for x in raw if str(x)]
                    if paths:
                        self._push_drop(paths)
                except Exception as exc:  # 拖放失败不能崩窗口
                    self._drop_err = f"{type(exc).__name__}: {exc}"

            form.DragEnter += on_enter
            form.DragDrop += on_drop
            self._drop_ok = True
        except Exception as exc:
            self._drop_err = f"{type(exc).__name__}: {exc}"

    def _push_drop(self, paths: list[str]) -> None:
        try:
            self._drop_queue.put_nowait(paths)
        except queue.Full:
            try:
                self._drop_queue.get_nowait()
                self._drop_queue.put_nowait(paths)
            except Exception:
                pass
        # 协议：宿主直接把绝对路径作为参数传给前端（前端 App.vue 按 paths 接收）。
        # 队列仍然保留，供 takeDroppedFiles()/resolveDroppedFiles() 主动拉取，两种方式不混用。
        literal = json.dumps(paths, ensure_ascii=False)
        self._notify_js(
            "window.__JIURI_NATIVE_DROP__ && window.__JIURI_NATIVE_DROP__(" + literal + ");")

    def takeDroppedFiles(self) -> list[str]:
        """取走当前拖放队列（不等待）。"""
        paths: list[str] = []
        while True:
            try:
                paths.extend(self._drop_queue.get_nowait())
            except queue.Empty:
                break
        return paths

    def resolveDroppedFiles(self, count: int = 0) -> list[str]:
        """契约方法：等待原生拖放把路径送进来（DOM 的 File 对象没有绝对路径）。"""
        expect = max(1, int(count or 1))
        deadline = time.time() + 2.0
        collected: list[str] = []
        while time.time() < deadline and len(collected) < expect:
            try:
                collected.extend(self._drop_queue.get(timeout=0.1))
            except queue.Empty:
                continue
        if not collected:
            collected.extend(self.takeDroppedFiles())
        return collected

    def dropStatus(self) -> dict:
        return {"installed": self._drop_ok, "webviewExternalDropDisabled": self._drop_ext_disabled,
                "error": self._drop_err, "pending": self._drop_queue.qsize()}

    # ---------------- 窗口控制 ----------------
    def dragWindow(self) -> bool:
        hwnd = self._hwnd()
        if not hwnd:
            return False
        try:
            user32 = ctypes.windll.user32
            user32.ReleaseCapture()
            user32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
            return True
        except Exception:
            return False

    def minimize(self) -> bool:
        try:
            self._require_window().minimize()
            return True
        except Exception:
            return False

    def toggleMaximize(self) -> bool:
        try:
            win = self._require_window()
        except Exception:
            return False
        try:
            native = getattr(win, "native", None)
            maximized = False
            if native is not None:
                try:
                    maximized = str(native.WindowState) == "Maximized"
                except Exception:
                    maximized = False
            if maximized:
                win.restore()
            else:
                win.maximize()
            return True
        except Exception:
            return False

    def close(self) -> bool:
        try:
            self._require_window().destroy()
            return True
        except Exception:
            return False

    # ---------------- 原引擎（兼容服务） ----------------
    def legacyInfo(self) -> dict:
        """完整专业工作台要用的连接信息：就绪状态、真实地址、引擎来源与版本。

        前端只读这里的 baseUrl 去内嵌原 Web 工作台；未就绪时把 error 原样显示，
        不得自动切演示数据（任务书 §4 Gemini.2 / §7）。
        """
        if self._legacy is None:
            return {"ready": False, "engineOrigin": "legacy",
                    "error": "原引擎兼容服务未随本次启动启用（--no-legacy 或缺包）"}
        try:
            return self._legacy.info()
        except Exception as exc:
            return {"ready": False, "engineOrigin": "legacy", "error": repr(exc)}

    def legacyHealth(self) -> dict:
        if self._legacy is None:
            return {"ready": False, "error": "未启用"}
        try:
            return self._legacy.health()
        except Exception as exc:
            return {"ready": False, "error": repr(exc)}

    def legacyInventory(self) -> dict:
        """21 模块 + handler 来源 + 全部 /api 路由 + 引擎模块探针（功能矩阵的数据源）。"""
        if self._legacy is None:
            return {"ok": False, "error": "未启用"}
        try:
            data = self._legacy.inventory()
            data["ok"] = True
            return data
        except Exception as exc:
            return {"ok": False, "error": repr(exc)}

    def legacyRestart(self) -> dict:
        if self._legacy is None:
            return {"ok": False, "error": "未启用"}
        try:
            self._legacy.stop()
            self._legacy.start()
            return {"ok": True, **self._legacy.info()}
        except Exception as exc:
            return {"ok": False, "error": repr(exc), "detail": getattr(exc, "detail", "")}

    # ---------------- 信息 ----------------
    def appInfo(self) -> dict:
        from jiuri import paths
        out = ""
        try:
            out = self._service.settings.output_dir() if self._service else ""
        except Exception:
            out = ""
        return {
            "version": self._app_version,
            "desktop": True,
            "dataDir": str(paths.user_data_dir()),
            "logsDir": str(paths.logs_dir()),
            "outputDir": out,
            "drop": self.dropStatus(),
            "ffmpegDir": str(paths.resource("tools", "ffmpeg")),
            "legacy": self.legacyInfo(),
        }
