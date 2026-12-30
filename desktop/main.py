# -*- coding: utf-8 -*-
"""九日AI剪辑 桌面启动器：进程内起本地服务 → 无边框窗口 → 关闭时收尾。

设计约束：
1. 服务只监听 127.0.0.1 的动态端口，令牌每次启动重新生成，注入页面而不进 URL。
2. 生产模式加载后端托管的 `frontend/dist`（缺失时退到最小验证页并在页面顶部标注）；
   开发模式 `--dev-url http://127.0.0.1:5173` 接前端开发服务器。
3. 窗口关闭 = 取消运行中任务 + 杀掉 FFmpeg 进程树 + 停服务；不留孤儿进程。
4. 启动链路可无界面自检：`--smoke` 起服务、打健康接口、退出，CI 可跑。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

# 窗口版（console=False）没有控制台：sys.stdout/stderr 为 None。
# 任何库去碰它们（uvicorn 日志、print）都会炸，所以先接管成空流。
if sys.stdout is None or sys.stderr is None:
    _null = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = _null
    if sys.stderr is None:
        sys.stderr = _null

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = Path(__file__).resolve().parent
for extra in (ROOT / "backend", DESKTOP):
    if not getattr(sys, "frozen", False) and str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from jiuri import paths  # noqa: E402
from jiuri.version import APP_NAME, APP_VERSION, BUILD_ID  # noqa: E402
from jiuri.server import JiuriService  # noqa: E402

from bridge import DesktopBridge  # noqa: E402
from legacy_supervisor import LegacyStartError, LegacySupervisor  # noqa: E402
from proxy_env import sanitize_no_proxy_env  # noqa: E402


def _log(message: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    log_path = None
    try:
        paths.ensure_dirs()
        log_path = paths.logs_dir() / "desktop.log"
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        # 主日志路径写不进去时,兜底写 %TEMP%
        try:
            import tempfile
            fallback = Path(tempfile.gettempdir()) / "jiuri-desktop.log"
            with fallback.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                if log_path:
                    fh.write(f"[WARN] 原日志路径写入失败: {log_path}\n")
        except OSError:
            pass
    if os.environ.get("JIURI_DEBUG"):
        print(line, flush=True)


def _health(base_url: str, token: str) -> dict:
    req = urllib.request.Request(base_url + "/api/v1/health")
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _set_app_identity() -> None:
    """任务栏/Alt-Tab 独立身份，别被并进 python.exe。"""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Jiuri.JiuriAIEdit.Desktop.2")
    except Exception:
        pass
    # 进程一死就带走整棵子进程树：FFmpeg 不会在关窗/崩溃后继续占资源
    from jiuri.winjob import install_kill_on_close_job
    ok = install_kill_on_close_job()
    _log(f"进程回收作业对象: {'已启用' if ok else '未启用（退化为常规清理）'}")


def _pid_alive(pid: int) -> bool:
    try:
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return True  # 查不到就当活着，避免误杀


def _run_watchdog(pid: int, timeout: float, marker: str) -> int:
    """独立进程看门狗：主进程 UI 线程卡死时，Python 线程会一起被 GIL 饿死，
    进程内 watchdog 不可靠，所以用独立进程轮询「loaded 标记 + 父进程存活」。"""
    import subprocess
    deadline = time.time() + timeout
    while time.time() < deadline:
        if Path(marker).is_file():
            return 0
        if not _pid_alive(pid):
            return 0
        time.sleep(0.3)
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, timeout=15,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass
    try:
        Path(marker + ".timeout").write_text(
            f"window not loaded within {timeout}s (pid={pid})", encoding="utf-8")
    except OSError:
        pass
    return 3


def _start_watchdog(data_dir: Path, timeout: float = 25.0) -> tuple[subprocess.Popen | None, Path]:
    """只在冒烟模式启用：超时未 loaded 就杀掉整棵进程树，并以非零码报告。"""
    marker = Path(data_dir) / "window-loaded.marker"
    try:
        marker.unlink()
    except OSError:
        pass
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--watchdog-pid", str(os.getpid()),
               "--watchdog-timeout", str(timeout), "--watchdog-marker", str(marker)]
    else:
        cmd = [sys.executable, str(Path(__file__).resolve()), "--watchdog-pid", str(os.getpid()),
               "--watchdog-timeout", str(timeout), "--watchdog-marker", str(marker)]
    try:
        proc = subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return proc, marker
    except Exception as exc:
        _log(f"看门狗启动失败: {exc}")
        return None, marker


def _start_legacy(data_dir: Path, background: bool = True) -> LegacySupervisor | None:
    """拉起原引擎兼容服务。失败不阻断 v2 启动，但必须留下可读原因（前端口径 = 未就绪）。

    默认后台线程启动：原引擎首次健康探测要跑 NVENC 实编测试（约 20s），
    不能让 v2 窗口跟着等（用户先看到 v2 基础工作台，原引擎就绪后再点亮入口）。
    """
    legacy_dir = data_dir / "legacy"
    sup = LegacySupervisor(data_dir=legacy_dir, log_dir=paths.logs_dir())
    ok, reason = sup.availability()
    if not ok:
        sup.error = reason
        _log(f"原引擎兼容服务不可用: {reason}")
        return sup

    def _boot():
        try:
            sup.start()
            info = sup.info()
            _log(f"原引擎兼容服务已就绪: {info['baseUrl']} | 版本 {info['sourceVersion']} | "
                 f"模块 {info['moduleCount']} | 运行时 {info['runtimeVersion']}")
        except LegacyStartError as exc:
            _log(f"原引擎兼容服务启动失败: {exc}\n{exc.detail}")
        except Exception:
            _log("原引擎兼容服务启动异常:\n" + traceback.format_exc())

    if background:
        threading.Thread(target=_boot, name="legacy-boot", daemon=True).start()
    else:
        _boot()
    return sup


def _run_window(svc: JiuriService, args, legacy: LegacySupervisor | None = None) -> None:
    import webview

    data_dir = Path(args.data_dir or paths.user_data_dir())
    marker = data_dir / "window-loaded.marker"
    wd_proc = None
    if args.smoke_window:
        wd_proc, marker = _start_watchdog(data_dir, timeout=25.0)

    bridge = DesktopBridge(service=svc, app_version=APP_VERSION, legacy=legacy)
    url = args.dev_url or (svc.base_url + "/")
    _log(f"[phase] create_window begin tid={threading.get_ident()} url={url}")
    window = webview.create_window(
        f"{APP_NAME} v{APP_VERSION}",
        url,
        js_api=bridge,
        width=1440,
        height=900,
        min_size=(1024, 640),
        frameless=True,
        easy_drag=False,          # 拖动只认顶部拖拽区，不让整窗都能拖
        background_color="#0b0d12",
        text_select=True,
        confirm_close=False,
    )
    bridge.attach(window)
    _log(f"[phase] create_window done tid={threading.get_ident()}")

    def on_shown():
        _log(f"[phase] shown enter tid={threading.get_ident()}")
        _set_app_identity()
        _log(f"[phase] shown identity done tid={threading.get_ident()}")
        _log(f"[phase] shown exit tid={threading.get_ident()}")

    def on_loaded():
        _log(f"[phase] loaded enter tid={threading.get_ident()}")
        # 先落「已加载」标记并宣告成功：看门狗据此停止倒计时，
        # 后续原生桥安装只做投递，不再阻塞加载路径。
        try:
            marker.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass
        _log(f"窗口已加载: {url}")
        scheduled = bridge.installNativeDrop()
        _log(f"[phase] loaded drop scheduled={scheduled} tid={threading.get_ident()} "
             f"status={bridge.dropStatus()}")
        if args.dev_url:
            payload = {
                "apiBaseUrl": svc.base_url,
                "sessionToken": svc.token,
                "appVersion": APP_VERSION,
                "buildId": BUILD_ID,
                "desktop": True,
                "frontendMode": "dev",
            }
            try:
                window.evaluate_js(
                    "window.__JIURI_BOOTSTRAP__ = " + json.dumps(payload, ensure_ascii=False) + ";")
            except Exception as exc:
                _log(f"开发模式注入启动信息失败: {exc}")
        if args.smoke_window:
            # 自动关闭必须从 loaded 之后计时：早于窗口就绪的 destroy 会被忽略，进程会一直挂着
            threading.Timer(2.5, lambda: _safe_destroy(window)).start()

    def on_closing():
        _log("窗口关闭：取消运行中任务并回收 FFmpeg 进程树")
        try:
            svc.stop()
        except Exception:
            _log("关停服务异常:\n" + traceback.format_exc())
        return True

    window.events.shown += on_shown
    window.events.loaded += on_loaded
    window.events.closing += on_closing

    if os.environ.get("JIURI_DEBUG"):
        def heartbeat():
            n = 0
            while True:
                time.sleep(3)
                n += 1
                _log(f"[心跳] 窗口进程存活 {n * 3}s")
        threading.Thread(target=heartbeat, daemon=True).start()

    _log(f"[phase] start enter tid={threading.get_ident()}")
    try:
        webview.start(debug=args.debug)
    finally:
        _log(f"[phase] start return tid={threading.get_ident()}")
    _log("窗口已退出")
    if wd_proc and wd_proc.poll() is None:
        wd_proc.terminate()


def _safe_destroy(window) -> None:
    try:
        window.destroy()
        _log("已请求关闭窗口")
    except Exception as exc:
        _log(f"关闭窗口失败: {exc}")


def _http(base: str, token: str, path: str, method: str = "GET", body=None, timeout=60):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else {}


def _http_raw(url: str, headers: dict | None = None, timeout: float = 30):
    req = urllib.request.Request(url)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def _selftest(svc: JiuriService, out_dir: str = "") -> dict:
    """打包产物自检：生成素材 → 导入 → 建混剪任务 → 等终态 → 校验成片。

    走的是真实 HTTP 接口与真实 FFmpeg，不 mock。用于 CI 与干净环境验收。
    """
    from jiuri.engine.ffmpeg import FFmpegRunner

    runner = FFmpegRunner()
    runner.require()
    work = paths.work_dir() / "selftest"
    work.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, pattern in enumerate(("testsrc", "smptebars"), start=1):
        clip = work / f"自检 素材{i}.mp4"
        runner.run(["-f", "lavfi", "-i", f"{pattern}=size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "96k", str(clip)], timeout=120)
        clips.append(clip)

    base = svc.base_url
    imported = _http(base, svc.token, "/api/v1/assets/import", "POST",
                     {"paths": [str(c) for c in clips]})
    asset_ids = [a["asset_id"] for a in imported["assets"]]
    if len(asset_ids) != 2:
        return {"ok": False, "stage": "import", "detail": imported}

    # 媒体链路：签名 URL 必须能直接给 <img>/<video> 用（不带请求头）
    first = imported["assets"][0]
    thumb_status, thumb_headers, thumb_body = _http_raw(base + first["thumbnail_url"])
    range_status, range_headers, range_body = _http_raw(
        base + first["media_url"], {"Range": "bytes=0-99"})
    media = {
        "thumbnail_status": thumb_status,
        "thumbnail_type": thumb_headers.get("content-type", ""),
        "thumbnail_bytes": len(thumb_body),
        "thumbnail_jpeg": thumb_body[:2] == b"\xff\xd8",
        "range_status": range_status,
        "range_content_range": range_headers.get("content-range", ""),
        "range_bytes": len(range_body),
    }
    if not (thumb_status == 200 and media["thumbnail_jpeg"] and
            range_status == 206 and media["range_bytes"] == 100):
        return {"ok": False, "stage": "media", "media": media}

    target_dir = out_dir or str(work / "out")
    task = _http(base, svc.token, "/api/v1/tasks", "POST", {
        "schema_version": 1,
        "client_request_id": "selftest-" + str(int(time.time())),
        "type": "mix",
        "inputs": {"asset_ids": asset_ids, "reference_asset_id": None, "shot_mapping": []},
        "options": {"golden_three_seconds": True, "shuffle_shots": False, "micro_zoom": False,
                    "width": 540, "height": 960, "fps": 30,
                    "target_duration_seconds": 4, "output_count": 1},
        "output_dir": target_dir,
    })
    task_id = task["task_id"]
    deadline = time.time() + 180
    snap = task
    while time.time() < deadline:
        snap = _http(base, svc.token, f"/api/v1/tasks/{task_id}")
        if snap["state"] in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(0.3)

    if snap["state"] != "succeeded":
        return {"ok": False, "stage": "render", "state": snap["state"],
                "error": snap.get("error"), "task_id": task_id}

    out = Path(snap["result"]["output_files"][0])
    info = FFmpegRunner().probe(out)
    ok = out.is_file() and info.is_video and (info.width, info.height) == (540, 960)
    return {
        "ok": bool(ok),
        "stage": "done",
        "task_id": task_id,
        "output": str(out),
        "duration": round(info.duration, 2),
        "resolution": f"{info.width}x{info.height}",
        "size_bytes": info.size_bytes,
        "events": snap.get("last_event_seq"),
        "media": media,
    }


def main(argv: list[str] | None = None) -> int:
    # 英文 Windows 控制台 stdout 是 cp1252，print 中文自检 JSON 会
    # UnicodeEncodeError 直接崩掉冒烟；统一 UTF-8（无控制台时 reconfigure 可能不存在）。
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    parser = argparse.ArgumentParser(prog="jiuri-desktop", description="九日AI剪辑 桌面启动器")
    parser.add_argument("--data-dir", default="", help="覆盖用户数据目录（测试/绿色版）")
    parser.add_argument("--dev-url", default="", help="开发模式：加载前端 dev server 地址")
    parser.add_argument("--smoke", action="store_true", help="无界面自检：起服务→健康检查→退出")
    parser.add_argument("--selftest", action="store_true",
                        help="无界面端到端自检：生成素材→导入→真实混剪出片→校验")
    parser.add_argument("--selftest-out", default="", help="端到端自检输出目录")
    parser.add_argument("--smoke-out", default="", help="自检结果写入该 JSON 文件（打包后的窗口版 exe 没有控制台）")
    parser.add_argument("--smoke-window", action="store_true", help="开窗 3 秒后自动关闭（冒烟）")
    parser.add_argument("--debug", action="store_true", help="打开 WebView 调试")
    parser.add_argument("--no-auth", action="store_true", help="仅开发：关闭 Bearer 校验")
    parser.add_argument("--no-legacy", action="store_true",
                        help="不启动原引擎兼容服务（仅 v2 基础引擎；用于隔离排查）")
    # 内部参数：独立看门狗进程（窗口卡死时由它杀掉整棵进程树并以非零码报告）
    parser.add_argument("--watchdog-pid", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--watchdog-timeout", type=float, default=25.0, help=argparse.SUPPRESS)
    parser.add_argument("--watchdog-marker", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.watchdog_pid:
        return _run_watchdog(args.watchdog_pid, args.watchdog_timeout, args.watchdog_marker)

    if args.data_dir:
        os.environ["JIURI_DATA_DIR"] = args.data_dir
    sanitize_no_proxy_env(os.environ)
    _set_app_identity()
    svc = JiuriService(allow_no_auth=args.no_auth)
    port = svc.start()
    _log(f"本地服务已启动: {svc.base_url} | 数据目录: {paths.user_data_dir()}")
    legacy = None
    if args.no_legacy:
        _log("已按 --no-legacy 跳过原引擎兼容服务")
    else:
        # 自检模式要拿到确定的原引擎结论，前台启动；正常窗口启动放后台线程，不拖慢首屏
        legacy = _start_legacy(Path(args.data_dir or paths.user_data_dir()),
                               background=not (args.smoke or args.selftest))
    svc.ctx.legacy = legacy
    try:
        if args.selftest:
            result = _selftest(svc, args.selftest_out)
            text = json.dumps(result, ensure_ascii=False)
            if args.smoke_out:
                Path(args.smoke_out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.smoke_out).write_text(text, encoding="utf-8")
            print(text, flush=True)
            return 0 if result.get("ok") else 3
        if args.smoke:
            health = _health(svc.base_url, svc.token)
            payload = {
                "ok": health.get("status") in ("ok", "degraded"),
                "baseUrl": svc.base_url,
                "version": health.get("app", {}).get("version"),
                "status": health.get("status"),
                "ffmpeg": health.get("engine", {}).get("ffmpeg_available"),
                # 同时回报路径：构建门禁据此判断用的是「随包 FFmpeg」还是系统 PATH，
                # 避免缺随包时被系统 ffmpeg 顶包、冒烟假绿。
                "ffmpegPath": health.get("engine", {}).get("ffmpeg"),
                "ffmpegVersion": health.get("engine", {}).get("ffmpeg_version"),
                "frontend": health.get("frontend"),
                "interrupted": svc.interrupted,
                # 原引擎结论单独一段：未就绪也必须能在冒烟里看见，而不是被漏掉
                "legacy": (legacy.health(fresh=True) if legacy is not None else
                           {"ready": False, "error": "未启用"}),
            }
            text = json.dumps(payload, ensure_ascii=False)
            if args.smoke_out:
                Path(args.smoke_out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.smoke_out).write_text(text, encoding="utf-8")
            print(text, flush=True)
            return 0
        _run_window(svc, args, legacy)
        return 0
    finally:
        if legacy is not None:
            try:
                legacy.stop()
                _log("原引擎兼容服务已收尾")
            except Exception:
                _log("原引擎兼容服务收尾异常:\n" + traceback.format_exc())
        svc.stop()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        _log("启动失败:\n" + traceback.format_exc())
        fallback_log = ""
        try:
            import tempfile
            fallback = Path(tempfile.gettempdir()) / "jiuri-desktop.log"
            fallback_log = f"\n\n备用日志: {fallback}" if fallback.is_file() else ""
        except Exception:
            pass
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                "启动遇到问题。\n\n日志：%s%s\n\n请把该文件发给维护人员。"
                % (paths.logs_dir() / "desktop.log", fallback_log),
                f"{APP_NAME} v{APP_VERSION}", 0x10)
        except Exception:
            pass
        raise SystemExit(2)
