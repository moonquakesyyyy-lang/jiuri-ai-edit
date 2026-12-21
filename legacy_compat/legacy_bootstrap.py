#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""legacy_bootstrap.py —— 九日AI剪辑「原引擎」兼容服务入口（v2 接入层）

定位：**这不是一个新的剪辑后端**。本文件只做三件事——
  1. 按旧包启动器的真实要求准备运行环境（PythonHOME/PYTHONPATH 清理、包根工作目录、
     BCH_* 变量、FFmpeg 目录、包内 TEMP），参数取自旧包 launch.py，去掉 Qt/桌面窗口部分；
  2. `import web_server` —— 直接加载原 FastAPI 应用（原 bch_core / bch_pipelines /
     bch_agent / bch_hypit_* 全链路），一行算法都不重写；
  3. 在原 app 上追加 `/api/compat/*` 只读诊断路由（健康、能力清单、优雅退出），
     让 v2 桌面启动器能发现它、核对它、收尾它。

启动方（v2 桌面 LegacySupervisor）通过 `--port/--token/--data-dir` 注入连接信息；
本进程把真实监听地址写进 data/legacy-service.json 并打印一行 `LEGACY_READY {...}`。

独立排查用（不经过 v2 桌面）：
    legacy\\runtime\\python\\python.exe legacy\\app\\src\\legacy_bootstrap.py --port 8611
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import secrets
import os
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent          # <包根>/app/src
PKG_ROOT = SRC_DIR.parent.parent                   # <包根>

#: 兼容层自身版本（与旧源码/旧包版本分开记录，避免把接入层当引擎版本）
COMPAT_LAYER_VERSION = "1.1.0"
ENGINE_ORIGIN = "legacy"


def _prepare_env(data_dir: Path, token: str) -> None:
    """复刻旧包 launch.py 的环境初始化（去掉 Qt/桌面窗口，保留全部后端与依赖开关）。

    关键差别：旧包把这套变量写在 launch.py 里，我们这个兼容服务是它的等价物，
    因此 **Hypit（Node 侧）与 Kino（独立解释器）的路径也必须在这里按包根注入**，
    否则它们只会去猜本机旧安装 —— 那是被明令禁止的依赖方式。
    """
    # 1) 先把当前解释器可能继承来的污染清掉：包里解释了「不能假定复制文件就能 import」
    for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PYTHONSTARTUP"):
        os.environ.pop(name, None)

    # 2) 包内私有子目录：数据 / 临时 / 应用数据 / Hypit 状态（整包可搬走）
    hypit_state = data_dir / "hypit-state"
    appdata_local = data_dir / "appdata" / "local"
    appdata_roaming = data_dir / "appdata" / "roaming"
    tmp = data_dir / "tmp"
    for d in (hypit_state, appdata_local, appdata_roaming, tmp):
        d.mkdir(parents=True, exist_ok=True)

    kino_python = PKG_ROOT / "runtime" / "kino" / "python.exe"
    hypit_root = PKG_ROOT / "vendor" / "hypit"

    os.environ.update(
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        PYTHONDONTWRITEBYTECODE="1",   # 不往随包 runtime 里落 .pyc
        PYTHONNOUSERSITE="1",          # 不读用户 site-packages，保证用的是随包依赖
        BCH_REAL_BACKEND="1",          # 旧包语义：真实后端（不是模拟）
        BCH_AUTO_BROWSER="0",          # 兼容服务由 v2 窗口承载，绝不再自己开浏览器
        BCH_STORE_DIR=str(data_dir),   # 密钥 / 字体预设 / Agent plan / whisper 模型都在这里
        BCH_DESKTOP_STATE=str(data_dir),
        # Hypit：状态目录 + 运行时根（Node 侧引擎，随包 vendor\hypit）
        HYPIT_STATE_HOME=str(hypit_state),
        HYPIT_HOME=str(hypit_root),
        # Kino：混剪壳 KinoHarness 用独立解释器（随包 runtime\kino）
        BCH_KINO_SHELL="1",
        BCH_KINO_PYTHON=str(kino_python),
        # 临时/应用数据全部落在包内，不污染用户目录
        TMP=str(tmp),
        TEMP=str(tmp),
        APPDATA=str(appdata_roaming),
        LOCALAPPDATA=str(appdata_local),
    )

    # 3) FFmpeg：bch_core.find_tool 第一优先级就是 BCH_FFMPEG_DIR
    ffmpeg = PKG_ROOT / "tools" / "ffmpeg"
    if ffmpeg.is_dir():
        os.environ["BCH_FFMPEG_DIR"] = str(ffmpeg)
        os.environ["PATH"] = str(ffmpeg) + os.pathsep + os.environ.get("PATH", "")

    # 4) Node：Hypit CLI 自己是 node 脚本；把它随包的 node 放最前面，
    #    这样既不依赖本机 Node，也不会被用户装的旧版本影响。
    node_dir = hypit_root / "node"
    if (node_dir / "node.exe").is_file():
        os.environ["PATH"] = str(node_dir) + os.pathsep + os.environ.get("PATH", "")
        os.environ["HYPIT_NODE"] = str(node_dir / "node.exe")

    # 5) 本机令牌（旧 bch_access 开关；默认关闭＝与旧 Web UI 行为一致，见 docs/legacy-inventory.md）
    os.environ.setdefault("LEGACY_TOKEN", token)

    # 6) 工作目录与 import 路径：旧代码大量用相对包根/相对 src 的路径
    os.chdir(PKG_ROOT)
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))


def _prepare_user_config(data_dir: Path) -> Path:
    """Keep mutable Hypit/project settings out of the installed program tree.

    Executable/catalog paths are rebound to THIS package at every launch. User
    project settings and flags survive; package-relative paths never select an
    old machine's Node, CLI, or browser candidate.
    """
    import configparser
    import bch_portable

    cfg = configparser.ConfigParser()
    cfg.read(str(PKG_ROOT / "config.ini"), encoding="utf-8")
    user_config = data_dir / "engine-config.ini"
    if user_config.is_file():
        cfg.read(str(user_config), encoding="utf-8")
    if not cfg.has_section("Hypit"):
        cfg.add_section("Hypit")
    # 受管 Hypit 工程目录：原引擎的 hypit_read_settings() 要求 [Hypit] 同时具备
    # node / cli / project 三个非空键，缺一个就整体返回 {}，上层据此判定
    # 「未配置」并关掉 Hypit 全部能力。随包运行时 node/cli 都在包里，只有 project
    # 从来没被写过——于是打包版 Hypit 永远显示未配置，症状和「运行时缺失」一模一样。
    # 这里给一个数据目录下的默认工程目录，用户仍可在原引擎设置页改走自己的工程。
    hypit_project = (data_dir / "hypit-projects" / "default").resolve()
    hypit_project.mkdir(parents=True, exist_ok=True)
    for key, value in {
        "node": PKG_ROOT / "vendor/hypit/node/node.exe",
        "cli": PKG_ROOT / "vendor/hypit/bin/hypit.mjs",
        "candidate_catalog": PKG_ROOT / "vendor/hypit/catalog.json",
    }.items():
        cfg.set("Hypit", key, str(value.resolve()))
    # 可信供给会创建并授权一个受管绝对路径；重启时不可把它改回 default，
    # 否则 project 与 execution_runtime/工具清单分属不同项目。
    current_project = cfg.get("Hypit", "project", fallback="").strip()
    if not current_project or not Path(current_project).is_absolute():
        cfg.set("Hypit", "project", str(hypit_project))
    if not cfg.has_section("服务"):
        cfg.add_section("服务")
    cfg.set("服务", "本机令牌", "1")
    if not cfg.has_section("路径"):
        cfg.add_section("路径")
    for key, sub in (("素材根", "materials"), ("输出", "outputs"), ("数据", ".")):
        # Relative shipped defaults belonged to the old writable install tree.
        # User-selected absolute paths are retained; new defaults are per-user.
        current = cfg.get("路径", key, fallback="")
        if not current or not Path(current).is_absolute():
            target = (data_dir / sub).resolve()
            target.mkdir(parents=True, exist_ok=True)
            cfg.set("路径", key, str(target))
    temp = user_config.with_suffix(".ini.tmp")
    with temp.open("w", encoding="utf-8") as stream:
        cfg.write(stream)
    os.replace(temp, user_config)
    bch_portable.CONFIG_PATH = user_config
    bch_portable._INI = cfg
    return user_config


def install_session_auth(app, token: str, port: int, web_dir: Path | None = None) -> str:
    """Make the original bare-fetch UI work without disabling API authentication.

    The launcher gets a derived UI ticket, never the control token. Exchanging it
    creates an HttpOnly, per-port cookie. Cookie-authenticated writes must come
    from this exact origin; header-authenticated supervisor calls stay supported.
    """
    from fastapi import Request
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

    origin = "http://127.0.0.1:%d" % port
    cookie_name = "jiuri_legacy_%d" % port
    derive = lambda purpose: hmac.new(token.encode(), purpose.encode(), hashlib.sha256).hexdigest()
    ticket = derive("workbench-launch")
    cookie_value = derive("workbench-cookie")

    @app.middleware("http")
    async def session_gate(request: Request, call_next):
        path = request.url.path

        async def drain_body():
            # Windows 上如果服务端带着未读请求体直接关连接，客户端拿到的是
            # ConnectionAbortedError(WinError 10053) 而不是我们写的 401/403。
            # 先把请求体读完（Starlette 会缓存给下游），拒绝响应才能稳定送达。
            try:
                await request.body()
            except Exception:
                pass

        if path == "/api/compat/session":
            candidate = request.query_params.get("ticket", "")
            if request.method != "GET" or not hmac.compare_digest(candidate, ticket):
                await drain_body()
                return JSONResponse({"detail": "工作台会话凭据无效"}, status_code=401)
            response = RedirectResponse("/", status_code=303,
                                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            response.set_cookie(cookie_name, cookie_value, httponly=True, samesite="strict", path="/")
            return response
        if path.startswith("/api/"):
            header = request.headers.get("X-BCH-Token", "")
            header_ok = bool(header) and hmac.compare_digest(header, token)
            candidate = request.cookies.get(cookie_name, "")
            cookie_ok = bool(candidate) and hmac.compare_digest(candidate, cookie_value)
            if not header_ok and not cookie_ok:
                await drain_body()
                return JSONResponse({"detail": "缺少原引擎会话凭据"}, status_code=401)
            if cookie_ok and not header_ok:
                if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin") != origin:
                    await drain_body()
                    return JSONResponse({"detail": "原引擎请求来源不匹配"}, status_code=403)
                # Original Hypit routes explicitly check this header regardless of
                # the global old switch. Translate our verified cookie once.
                request.scope["headers"] = [(k, v) for k, v in request.scope["headers"]
                                             if k.lower() != b"x-bch-token"] + [(b"x-bch-token", token.encode())]
        if path == "/" and request.method == "GET" and web_dir is not None:
            index = web_dir / "index.html"
            if index.is_file():
                # The original UI navigates via switchTab('mod:id'), not hashes.
                # Add a tiny integration hook without replacing its forms/handlers.
                hook = """<script>(function(){
function selectOriginalModule(){
 if(typeof switchTab!=='function'||typeof S==='undefined'||!S.modules.length)return false;
 const id=location.hash.slice(1).replace(/^mod:/,'');
 if(id&&S.modules.some(m=>m.id===id))switchTab('mod:'+id);
 return true;
}
let attempts=0;const timer=setInterval(()=>{if(selectOriginalModule()||++attempts>=300)clearInterval(timer)},100);
addEventListener('hashchange',selectOriginalModule);
})();</script>"""
                html = index.read_text(encoding="utf-8")
                return HTMLResponse(html.replace("</body>", hook + "</body>"),
                                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        response = await call_next(request)
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    return origin + "/api/compat/session?ticket=" + ticket


def _free_socket(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))     # port=0 → 由内核分配真实端口
    sock.listen(128)
    return sock


def _install_nvenc_warmup(W):
    """后台提前跑 NVENC 实测，并让实测期间的 health 不阻塞、不误报。

    原 `_nvenc_probe()` 先置 `checked=True` 再同步跑一次 ffmpeg 硬编（冷态实测 13s）。
    兼容层的就绪探活就是第一次 health，于是整个原引擎晚十几秒才算就绪；而并发调用又会
    拿到「checked=True, available=False」的假结论。

    做法：启动时在后台线程跑原函数；把模块里的 `_nvenc_probe` **一次性**换成包装——
    实测还在跑就回「检测中」（checked=False），跑完后直接返回原函数结果（与原行为逐字一致）。
    只装一次、不再还原，没有并发换回的竞态。返回后台线程（测试用）。
    """
    original = getattr(W, "_nvenc_probe", None)
    if not callable(original):
        return None
    done = threading.Event()

    def warm():
        try:
            original()
        except Exception:      # noqa: BLE001 - 后台预热失败不刷日志；下一次 health 会走原函数如实报
            pass
        finally:
            done.set()

    def probe():
        if not done.is_set():
            return {"checked": False, "available": False, "reason": "NVENC 检测中"}
        return original()

    W._nvenc_probe = probe
    thread = threading.Thread(target=warm, name="nvenc-warmup", daemon=True)
    thread.start()
    return thread


def _install_agents_sdk_warmup(W):
    """后台预加载 openai-agents SDK（实测 1.5s）。

    原 `bch_agent_runtime.runtime_status()` 在开关打开时同步 `import agents`，而它就在
    第一次 health 里——又是就绪探活那一次。预加载完成前，health 的 agent_runtime 一格
    如实报「加载中」（不是失败、不是成功）；加载完成后与原函数逐字一致。
    """
    rt = getattr(W, "bch_agent_runtime", None)
    original = getattr(rt, "runtime_status", None)
    sdk = getattr(rt, "_sdk", None)
    if not (callable(original) and callable(sdk)):
        return None
    done = threading.Event()

    def warm():
        try:
            if rt.enabled():
                sdk()
        except Exception:      # noqa: BLE001 - 失败原因 _sdk 自己记在 _SDK["error"]
            pass
        finally:
            done.set()

    def status():
        if not done.is_set():
            return {"enabled": True, "sdk_available": None, "sdk_version": "",
                    "tracing_disabled": None, "error": "", "loading": True}
        return original()

    rt.runtime_status = status
    thread = threading.Thread(target=warm, name="agents-sdk-warmup", daemon=True)
    thread.start()
    return thread


def _register_compat_routes(app, W, runtime_info: dict, state: dict) -> None:
    """在原 app 上追加只读诊断路由；不覆盖、不改写任何原路由。"""
    from fastapi import Header, HTTPException

    def _require_token(token: str | None) -> None:
        want = (os.environ.get("LEGACY_TOKEN") or "").strip()
        if want and (token or "").strip() != want:
            raise HTTPException(status_code=403, detail="本机令牌无效")

    @app.get("/api/compat/ready")
    async def compat_ready() -> dict:
        return {**runtime_info, "status": "ready",
                "service": dict(state.get("service") or {}), "pid": os.getpid()}

    @app.get("/api/compat/health")
    def compat_health(x_bch_token: str | None = Header(default=None)) -> dict:
        base: dict = {}
        err = ""
        try:
            base = W.health() or {}          # 原 health：ffmpeg/nvenc/agent_runtime 等真实探测
        except Exception as exc:              # 探测失败要显示出来，不吞
            err = repr(exc)
        out = dict(runtime_info)
        out.update(
            status="ok" if not err else "degraded",
            legacy_health=base,
            legacy_health_error=err,
            service=dict(state.get("service") or {}),
            pid=os.getpid(),
        )
        return out

    @app.get("/api/compat/inventory")
    def compat_inventory() -> dict:
        """能力基线：21 模块 + 真实 handler 来源 + 全部 /api 路由 + 依赖探针。"""
        return _build_inventory(W, runtime_info)

    @app.post("/api/compat/shutdown")
    def compat_shutdown(x_bch_token: str | None = Header(default=None)) -> dict:
        _require_token(x_bch_token)
        state["shutdown_at"] = time.time()

        def _stop():
            time.sleep(0.2)
            state["server"].should_exit = True

        threading.Thread(target=_stop, daemon=True).start()
        return {"ok": True}


def _build_inventory(W, runtime_info: dict) -> dict:
    """静态+动态盘点：模块、handler 真实来源、路由、可选依赖、桌面独有能力。"""
    import importlib.util

    modules = []
    for mid, h in W.WM.HANDLERS.items():
        fn = h.get("fn")
        schema = h.get("schema") or {}
        groups = schema.get("groups") or []
        fields = [f for g in groups for f in (g.get("fields") or [])]
        modules.append({
            "id": mid,
            "title": schema.get("title") or h.get("title") or mid,
            "label": schema.get("label") or "",
            "cat": schema.get("cat") or "",
            "field_count": len(fields),
            "group_count": len(groups),
            # handler_origin：证明点击后真的落到原 bch_* 代码，不是新写的等价实现
            "handler_origin": ("%s.%s" % (getattr(fn, "__module__", "?"),
                                          getattr(fn, "__name__", "?"))) if fn else "",
            "handler_is_legacy_module": bool(
                getattr(fn, "__module__", "").startswith("bch_")),
        })

    routes = []
    for r in getattr(W.app, "routes", []):
        path = getattr(r, "path", "")
        if not path.startswith("/api/"):
            continue
        methods = sorted(m for m in (getattr(r, "methods", None) or []) if m != "HEAD")
        routes.append({"path": path, "methods": methods})

    probes = {}
    for name, mod in (
        ("ai", "bch_ai"), ("agent", "bch_agent"), ("agent_runtime", "bch_agent_runtime"),
        ("profiles", "bch_profiles"), ("skills", "bch_skill"), ("stock", "bch_stock"),
        ("image", "bch_image"), ("video", "bch_video"), ("analyze", "bch_analyze"),
        ("whisper", "bch_whisper"), ("orchestrator", "bch_orchestrator"),
        ("hypit_api", "bch_hypit_api"), ("hypit_execution", "bch_hypit_execution_api"),
        ("hypit_replicate", "bch_hypit_replicate"),
        ("hypit_settings", "bch_hypit_settings_api"), ("hypit_content", "bch_hypit_content_api"),
        ("remix_jobs", "bch_remix_jobs"), ("kinocut", "bch_kinocut_adapter"),
        ("jianying_export", "bch_jianying_export"), ("material_catalog", "bch_material_catalog"),
        ("license", "bch_license"), ("v2_planner", "bch_v2_planner"),
    ):
        try:
            probes[name] = bool(importlib.util.find_spec(mod))
        except (ImportError, ValueError):
            probes[name] = False

    return {
        **runtime_info,
        "module_count": len(modules),
        "modules": modules,
        "route_count": len(routes),
        "routes": routes,
        "engine_modules_present": probes,
    }


def _run_probe(exe: Path, args: list[str], timeout: float = 25.0) -> tuple[int, str]:
    """跑一个随包二进制做版本探测（无窗口、超时即失败，绝不挂住服务启动）。"""
    import subprocess
    try:
        proc = subprocess.run(
            [str(exe), *args], capture_output=True, timeout=timeout,
            creationflags=0x08000000 if os.name == "nt" else 0,  # CREATE_NO_WINDOW
        )
        text = (proc.stdout or b"").decode("utf-8", "ignore").strip() \
            or (proc.stderr or b"").decode("utf-8", "ignore").strip()
        return proc.returncode, (text.splitlines() or [""])[-1][:200]
    except Exception as exc:                       # 缺文件 / 权限 / 超时都如实回报
        return -1, "%s: %s" % (type(exc).__name__, exc)


def _dependency_probes() -> dict:
    """随包依赖的真实可用性：Node / Hypit CLI / Kino 解释器与包 / Hypit 配置。

    这一层是「包内自足」的证据：全部路径都从 PKG_ROOT 派生，**不查本机安装、
    不读旧工程目录、没有硬编码绝对路径**。任何一项失败都原样暴露给前端。
    """
    hypit_root = PKG_ROOT / "vendor" / "hypit"
    node = hypit_root / "node" / "node.exe"
    cli = hypit_root / "bin" / "hypit.mjs"
    catalog = hypit_root / "catalog.json"
    kino_py = PKG_ROOT / "runtime" / "kino" / "python.exe"
    browser = hypit_root / "browser" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"
    # 四个探测互不依赖，全是「起一个子进程问版本」：以前串行，冷启动实测 5.4s（Kino 一项 4s）。
    # 并行后总耗时 ≈ 最慢那一项。结果与串行逐项一致（同一个 _run_probe）。
    from concurrent.futures import ThreadPoolExecutor
    jobs = {
        "browser": (browser, ["--version"], browser.is_file()),
        "node": (node, ["--version"], node.is_file()),
        "cli": (node, [str(cli), "--version"], node.is_file() and cli.is_file()),
        "kino": (kino_py, ["-X", "utf8", "-c",
                           "import kinocut, kinocut_sound; "
                           "print(getattr(kinocut, '__version__', 'unknown'))"], kino_py.is_file()),
    }
    with ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="dep-probe") as pool:
        futures = {name: pool.submit(_run_probe, exe, argv) if present else None
                   for name, (exe, argv, present) in jobs.items()}
        results = {name: (fut.result() if fut is not None else (-1, "missing"))
                   for name, fut in futures.items()}
    browser_rc, browser_ver = results["browser"]
    catalog_paths_packaged = False
    try:
        document = json.loads(catalog.read_text(encoding="utf-8"))
        entries = []
        for candidate in document.get("candidates") or []:
            entries.extend(candidate.get(key) for key in ("node", "cli", "ffmpeg", "ffprobe"))
            entries.extend((candidate.get("chrome") or {}).get(key) for key in ("shim", "real"))
            entries.extend(candidate.get(key) for key in ("demo", "license") if candidate.get(key))
        catalog_paths_packaged = bool(entries) and all(
            isinstance(entry, dict) and
            (PKG_ROOT / entry["path"]).resolve().is_relative_to(PKG_ROOT.resolve()) and
            (PKG_ROOT / entry["path"]).is_file() for entry in entries)
    except (OSError, ValueError, KeyError, TypeError):
        pass

    node_rc, node_ver = results["node"]
    cli_rc, cli_out = results["cli"]
    kino_rc, kino_out = results["kino"]

    hypit_settings: dict = {}
    hypit_reason = "not_probed"
    try:
        import bch_hypit_tools as _ht
        cfg = None
        try:
            cfg = _ht._default_config_path()      # 原实现：包根 config.ini
        except Exception:
            cfg = PKG_ROOT / "config.ini"
        hypit_settings = _ht.hypit_read_settings(cfg) or {}
        if hypit_settings:
            hypit_reason = "configured"
        else:
            hypit_reason = "unconfigured"          # 与旧服务一致：未显式保存就视为未配置
    except Exception as exc:
        hypit_reason = "probe_error: %s" % type(exc).__name__

    return {
        "hypit": {
            "root": str(hypit_root),
            "packaged": hypit_root.is_dir(),
            "node": {"path": str(node), "present": node.is_file(),
                     "ok": node_rc == 0, "version": node_ver},
            "cli": {"path": str(cli), "present": cli.is_file(),
                    "ok": cli_rc == 0, "detail": cli_out},
            "catalog": {"path": str(catalog), "present": catalog.is_file(),
                        "paths_packaged": catalog_paths_packaged},
            "browser": {"path": str(browser), "present": browser.is_file(),
                        "ok": browser_rc == 0, "version": browser_ver},
            "self_contained": (node_rc == 0 and cli_rc == 0 and browser_rc == 0 and catalog_paths_packaged),
            "settings_state": hypit_reason,
            "settings": {k: hypit_settings.get(k, "") for k in ("node", "cli", "project", "runtime")}
            if hypit_settings else {},
            "state_home": os.environ.get("HYPIT_STATE_HOME", ""),
        },
        "kino": {
            "python": str(kino_py),
            "present": kino_py.is_file(),
            "ok": kino_rc == 0,
            "version": kino_out,
            "shell_enabled": os.environ.get("BCH_KINO_SHELL") == "1",
        },
    }


def _write_handshake(data_dir: Path, payload: dict) -> Path:
    path = data_dir / "legacy-service.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="legacy_bootstrap", description="九日AI剪辑 原引擎兼容服务")
    ap.add_argument("--port", type=int, default=0, help="0 = 由内核分配（推荐）")
    ap.add_argument("--token", default="", help="v2 桌面注入的本机控制令牌")
    ap.add_argument("--data-dir", default="", help="兼容数据目录（默认 <包根>/data）")
    ap.add_argument("--log-level", default="warning")
    ap.add_argument("--print-inventory", action="store_true", help="打印能力清单 JSON 后退出")
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser() if args.data_dir else (PKG_ROOT / "data")
    data_dir.mkdir(parents=True, exist_ok=True)
    token = args.token or os.environ.get("LEGACY_TOKEN", "") or secrets.token_urlsafe(32)

    _prepare_env(data_dir, token)
    _prepare_user_config(data_dir)
    import uvicorn  # noqa: E402

    # ---- 原引擎：直接 import，不复制、不重写 ----
    import bch_proc_job            # noqa: E402  (原模块) 父进程交来作业句柄时自行挂入
    try:
        bch_proc_job.attach_self()
    except Exception:
        pass
    import web_server as W         # noqa: E402
    # NVENC 实测放后台（冷态实测 13s），不再把原引擎的就绪拖后十几秒。
    _install_nvenc_warmup(W)
    # 同理：Agents SDK 的 import（1.5s）也不该挡在就绪探活前面。
    _install_agents_sdk_warmup(W)
    # All registered original Hypit states hold this same LocalToken instance.
    # Rotate its in-memory value with the supervisor rather than exposing the
    # unrelated persistent credential or changing original engine algorithms.
    access = getattr(W, "_ACCESS_TOKEN", None)
    if access is not None:
        with access._lock:
            access._value = token

    py_ver = "%d.%d.%d" % sys.version_info[:3]
    runtime_info = {
        "engine_origin": ENGINE_ORIGIN,
        "engine": "九日AI剪辑 原引擎（bch_core/bch_pipelines 全链路）",
        "compat_layer_version": COMPAT_LAYER_VERSION,
        "source_version": getattr(W, "APP_VERSION", "unknown"),
        "package_root": str(PKG_ROOT),
        "source_path": str(SRC_DIR),
        "web_static_dir": str(getattr(W, "WEB_DIR", "")),
        "runtime_python": sys.executable,
        "runtime_version": py_ver,
        "data_dir": str(data_dir),
        "material_root": str(getattr(W, "MATERIAL_ROOT", "")),
        "output_root": str(getattr(W, "OUTPUT_ROOT", "")),
        "module_count": len(W.WM.HANDLERS),
        "module_ids": list(W.WM.HANDLERS.keys()),
        "ffmpeg_dir": os.environ.get("BCH_FFMPEG_DIR", ""),
        "portable": W.bch_portable.as_dict(),
        # 随包依赖（Node/Hypit/Kino）真实探测结果：证明包内自足、不查本机旧安装
        "packaged_dependencies": _dependency_probes(),
        "job_isolation": "kill_on_job_close（跟随 v2 桌面进程）",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "pid": os.getpid(),
    }

    if args.print_inventory:
        print(json.dumps(_build_inventory(W, runtime_info), ensure_ascii=False, indent=2))
        return 0

    sock = _free_socket(args.port)
    port = sock.getsockname()[1]
    base_url = "http://127.0.0.1:%d" % port
    state: dict = {"service": {}, "server": None}
    _register_compat_routes(W.app, W, runtime_info, state)
    workbench_url = install_session_auth(W.app, token, port, getattr(W, "WEB_DIR", None))
    runtime_info["workbench_url"] = workbench_url
    runtime_info["session_auth"] = True

    config = uvicorn.Config(
        W.app, log_level=args.log_level, access_log=False,
        log_config=None,            # 窗口版没有控制台，别让 uvicorn 去碰 stdout.isatty()
        lifespan="on", timeout_keep_alive=30,
    )
    server = uvicorn.Server(config)
    # 非主线程/被父进程管理时不装信号处理，退出由 /api/compat/shutdown 与 Job 对象负责
    server.install_signal_handlers = lambda: None
    state["server"] = server
    state["service"] = {"base_url": base_url, "port": port}

    payload = {
        "status": "listening",
        "base_url": base_url,
        "port": port,
        "pid": os.getpid(),
        "session_auth": True,
        **{k: runtime_info[k] for k in (
            "engine_origin", "compat_layer_version", "source_version", "package_root",
            "source_path", "runtime_python", "runtime_version", "module_count",
            "material_root", "output_root", "data_dir", "started_at")},
    }
    handshake = _write_handshake(data_dir, payload)
    print("LEGACY_READY " + json.dumps(payload, ensure_ascii=False), flush=True)
    print("[兼容服务] %s 版本 %s | %d 模块 | 握手文件 %s"
          % (base_url, runtime_info["source_version"], runtime_info["module_count"], handshake),
          flush=True)

    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        try:
            sock.close()
        except OSError:
            pass
        try:
            handshake.unlink()
        except OSError:
            pass
        print("[兼容服务] 已退出", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
