# -*- coding: utf-8 -*-
"""本地服务：只绑 127.0.0.1，动态端口，会话令牌由启动方注入。"""
from __future__ import annotations

import os
import secrets
import socket
import threading
import time
from pathlib import Path

import uvicorn

from . import paths
from .analysis.service import AnalysisService
from .api import AppContext, create_app
from .assets import AssetStore
from .config import Settings
from .creation_generation_api import create_creation_generation_router
from .creation_canvas_run_api import create_creation_canvas_run_router
from .db import Database
from .local_ops_api import create_local_ops_router
from .tasks.manager import TaskManager
from .version import APP_VERSION


class JiuriService:
    """一个进程内的完整后端：配置、库、素材、任务控制器、HTTP 服务。"""

    def __init__(self, data_dir: str | None = None, token: str | None = None,
                 allow_no_auth: bool = False, event_buffer: int | None = None,
                 start_worker: bool = True):
        if data_dir:
            os.environ["JIURI_DATA_DIR"] = str(data_dir)
        from .upgrade_backup import acquire_runtime_lock, recover_pending_upgrade
        runtime_lock = acquire_runtime_lock(paths.user_data_dir())
        try:
            runtime_lock.__enter__()
        except BaseException:
            self._runtime_lock = None
            raise
        self._runtime_lock = runtime_lock
        try:
            legacy_root = paths.app_root() / "legacy"
            if not legacy_root.is_dir():
                legacy_root = paths.resource("legacy")
            self.recovery_result = recover_pending_upgrade(
                paths.user_data_dir(), APP_VERSION,
                legacy_root / "config.ini" if legacy_root.is_dir() else None,
                runtime_locked=True)
            paths.ensure_dirs()
            self.settings = Settings()
            self.db = Database(paths.db_path())
        except BaseException:
            self._runtime_lock.__exit__(None, None, None)
            self._runtime_lock = None
            raise
        try:
            self.assets = AssetStore(self.db, self.settings)
            buffer_size = event_buffer or int(
                (self.settings.get("limits") or {}).get("event_buffer") or 2000)
            self.manager = TaskManager(self.db, self.settings, self.assets, event_buffer=buffer_size)
            self.token = token or secrets.token_urlsafe(32)
            self.ctx = AppContext(self.settings, self.db, self.assets, self.manager,
                                  self.token, allow_no_auth=allow_no_auth)
            self.ctx.runtime_lock_held = True
            # 参考片深度拆解：独立于任务控制器的分析队列（分析产出是报告，不是成片）。
            # 这里只构造、不启动 worker —— start() 才拉起线程，构造期不产生副作用，
            # 单测里构造 JiuriService 不会多出一个后台线程。
            self.analysis = AnalysisService(self.assets, self.settings)
            self.ctx.analysis = self.analysis
            self.app = create_app(self.ctx)
            route_count = len(self.app.router.routes)
            fallback_index = next((index for index, route in enumerate(self.app.router.routes)
                                   if getattr(route, "path", None) == "/{path:path}"), route_count)
            self.app.include_router(create_creation_generation_router(self.ctx))
            self.app.include_router(create_creation_canvas_run_router(self.ctx))
            self.app.include_router(create_local_ops_router(self.ctx))
            creation_routes = self.app.router.routes[route_count:]
            del self.app.router.routes[route_count:]
            self.app.router.routes[fallback_index:fallback_index] = creation_routes
            self.server: uvicorn.Server | None = None
            self.port: int = 0
            self._thread: threading.Thread | None = None
            self._sock: socket.socket | None = None
            self._start_worker = start_worker
            self.interrupted: list[str] = []
            self._stopped = False
        except BaseException:
            try:
                if getattr(self, "db", None) is not None:
                    self.db.close()
            finally:
                if getattr(self, "ctx", None) is not None:
                    self.ctx.runtime_lock_held = False
                self._runtime_lock.__exit__(None, None, None)
                self._runtime_lock = None
            raise

    # ---------------- 生命周期 ----------------
    def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        self.interrupted = self.manager.recover_interrupted()
        plugin_executor = getattr(self.ctx, "plugin_executor", None)
        if plugin_executor is not None:
            plugin_executor.recover_unfinished_jobs()
        self.ctx.agent_sessions.recover_task_results()
        self.ctx.agent_sessions._story_generations().recover_submissions()
        self.ctx.agent_sessions._speech_generations().recover_submissions()
        if self._start_worker:
            self.manager.start()
        # 分析队列：重启时把"卡在 running"的记录标成中断失败（不自动续跑），
        # 与任务账本同一条纪律 —— 中断就是中断，不能伪装成还在跑。
        self.analysis.recover_interrupted()
        if self._start_worker:
            self.analysis.start()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
        self._sock = sock
        self.port = sock.getsockname()[1]
        # bind 之后、开始处理请求之前注入真实 origin：壳闸门只认这个可信状态，
        # 不从用户 Host 推导允许端口（否则 DNS rebinding 可以自带端口）。
        self.ctx.shell_origin = f"http://{host}:{self.port}"
        config = uvicorn.Config(self.app, log_level="warning", access_log=False,
                                lifespan="on", timeout_keep_alive=30,
                                # 窗口版 exe 没有控制台，sys.stdout 为 None；让 uvicorn 不要
                                # 安装自己的 dictConfig（它会去访问 stdout.isatty() 直接崩）
                                log_config=None)
        self.server = uvicorn.Server(config)
        self.server.install_signal_handlers = lambda: None  # 非主线程不能装信号处理
        self._thread = threading.Thread(target=self.server.run, kwargs={"sockets": [sock]},
                                        name="jiuri-http", daemon=True)
        self._thread.start()
        self._wait_ready()
        return self.port

    def _wait_ready(self, timeout: float = 20.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.server and getattr(self.server, "started", False):
                return
            time.sleep(0.05)
        raise RuntimeError("本地服务启动超时")

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self, timeout: float = 15.0) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            try:
                self.ctx.agent_sessions._semantic_reviews().shutdown()
                self.analysis.shutdown(timeout=timeout)
            finally:
                try:
                    self.manager.shutdown(timeout=timeout)
                finally:
                    plugin_executor = getattr(self.ctx, "plugin_executor", None)
                    if plugin_executor is not None:
                        plugin_executor.shutdown()
        finally:
            if self.server:
                self.server.should_exit = True
            if self._thread:
                self._thread.join(timeout=timeout)
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass
            self.db.close()
            if self._runtime_lock:
                self.ctx.runtime_lock_held = False
                self._runtime_lock.__exit__(None, None, None)
                self._runtime_lock = None

    # ---------------- 静态资源定位 ----------------
    @staticmethod
    def frontend_root() -> Path:
        return paths.frontend_dist()


def run_foreground(data_dir: str | None = None, port: int = 0, token: str | None = None,
                   allow_no_auth: bool = False) -> JiuriService:
    svc = JiuriService(data_dir=data_dir, token=token, allow_no_auth=allow_no_auth)
    svc.start(port=port)
    return svc
