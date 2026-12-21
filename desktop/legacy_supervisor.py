# -*- coding: utf-8 -*-
"""LegacySupervisor：把「原引擎」兼容服务作为独立子进程启动、探活、看护、收尾。

对接关系（冻结协议，v2 桌面 ↔ 原引擎）：

    启动   v2 桌面 → legacy\\runtime\\python\\python.exe legacy\\app\\src\\legacy_bootstrap.py
           --port 0 --token <随机> --data-dir <用户数据目录>/legacy
    发现   子进程在 data/legacy-service.json 写握手 + stdout 打印 `LEGACY_READY {json}`
           本类以 GET /api/compat/ready 探活（含 engine_origin/source_version/module_count）
    控制   POST /api/compat/shutdown（带 X-BCH-Token）
    收尾   优雅退出 → terminate → taskkill /T /F；同时依赖 Windows Job 继承
           （v2 桌面进程已在 KILL_ON_JOB_CLOSE 作业里，子进程随桌面一起被内核收掉）

为什么必须独立进程：旧包要求它自己那套解释器与依赖（FastAPI 0.141/uvicorn 0.53/PySide6 等），
在 PyInstaller 里直接 import 会与原解释器、Qt 和已冻结依赖冲突；旧包 launch.py 也是这个结论。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from proxy_env import sanitize_no_proxy_env


class LegacyStartError(RuntimeError):
    """旧服务没起来：message 只说结论，detail 带日志尾部，便于现场定位。"""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http_json(url: str, token: str = "", method: str = "GET", timeout: float = 5.0) -> dict:
    req = urllib.request.Request(url, method=method)
    if token:
        req.add_header("X-BCH-Token", token)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class LegacySupervisor:
    """原引擎兼容服务的生命周期管理器（失败必须可解释，不许静默降级成演示数据）。"""

    def __init__(self, data_dir: Path | str, root: Path | str | None = None,
                 ready_timeout: float = 120.0, log_dir: Path | str | None = None):
        self.data_dir = Path(data_dir)
        self._root = Path(root) if root else None
        self.ready_timeout = ready_timeout
        self.log_dir = Path(log_dir) if log_dir else self.data_dir / "logs"
        self.proc: subprocess.Popen | None = None
        self.token = ""
        self.port = 0
        self.base_url = ""
        self.engine_info: dict = {}
        self.error = ""
        self.started_at = 0.0
        self.log_path = self.log_dir / "legacy-service.log"
        self._last_health: dict = {}
        self._last_health_at = 0.0

    # ---------------- 路径与可用性 ----------------
    @staticmethod
    def resolve_root() -> Path | None:
        candidates: list[Path] = []
        allowed: list[Path] = []
        if getattr(sys, "frozen", False):
            # Frozen product: only the delivered tree may host the engine. An
            # environment variable must not point the app at another install.
            exe_dir = Path(sys.executable).resolve().parent
            candidates += [exe_dir / "legacy", exe_dir / "_internal" / "legacy"]
            meipass = getattr(sys, "_MEIPASS", "")
            if meipass:
                candidates.append(Path(meipass) / "legacy")
            allowed = [exe_dir] + ([Path(meipass)] if meipass else [])
        else:
            override = (os.environ.get("JIURI_LEGACY_DIR") or "").strip()
            if override:
                candidates.append(Path(override))
            candidates.append(Path(__file__).resolve().parents[1] / "legacy")
        for cand in candidates:
            resolved = cand.resolve()
            if allowed and not any(resolved.is_relative_to(base.resolve()) for base in allowed):
                continue
            if (resolved / "app" / "src" / "legacy_bootstrap.py").is_file():
                return resolved
        return None

    def availability(self) -> tuple[bool, str]:
        root = self._root or self.resolve_root()
        if root is None:
            return False, "未找到原引擎兼容目录（legacy/），可能是未随包分发"
        exe = root / "runtime" / "python" / "python.exe"
        if not exe.is_file():
            return False, "兼容运行时缺失：%s" % exe
        if not (root / "app" / "src" / "web_server.py").is_file():
            return False, "原引擎源码缺失：%s" % (root / "app" / "src" / "web_server.py")
        return True, ""

    @property
    def root(self) -> Path:
        root = self._root or self.resolve_root()
        if root is None:
            raise LegacyStartError("未找到原引擎兼容目录（legacy/）")
        return root

    # ---------------- 启动 ----------------
    def start(self) -> bool:
        ok, reason = self.availability()
        if not ok:
            self.error = reason
            raise LegacyStartError(reason)
        root = self.root
        exe = root / "runtime" / "python" / "python.exe"
        bootstrap = root / "app" / "src" / "legacy_bootstrap.py"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.token = os.urandom(24).hex()
        self.port = _free_port()
        self.base_url = "http://127.0.0.1:%d" % self.port

        env = dict(os.environ)
        # 原引擎里的 openai-agents/httpx 也怕 NO_PROXY 的 [::1] 写法
        sanitize_no_proxy_env(env)
        # 子进程必须用「包的」解释器和「包的」site-packages：清掉继承来的 Python 环境变量
        for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PYTHONSTARTUP"):
            env.pop(name, None)
        env.update(
            PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
            PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
            BCH_AUTO_BROWSER="0",
            BCH_STORE_DIR=str(self.data_dir),
            LEGACY_TOKEN=self.token,
            JIURI_LEGACY_PARENT=os.getpid().__str__(),
        )
        env.pop("PYTHONWARNINGS", None)
        env.pop('BCH_WHISPER_CONFIGURATION_ERROR', None)
        local_whisper = self.data_dir / 'local-whisper.json'
        if local_whisper.is_file():
            try:
                configuration = json.loads(local_whisper.read_text(encoding='utf-8-sig'))
                for field, variable in (('python', 'BCH_WHISPER_PYTHON'), ('model_dir', 'BCH_WHISPER_MODEL_DIR')):
                    configured = configuration.get(field)
                    if not isinstance(configured, str) or not Path(configured).is_absolute():
                        raise ValueError('absolute path required')
                    target = Path(configured)
                    if not (target.is_file() if field == 'python' else target.is_dir()):
                        raise ValueError('configured local runtime missing')
                    env[variable] = str(target)
            except (ValueError, OSError, AttributeError):
                env.pop('BCH_WHISPER_PYTHON', None)
                env.pop('BCH_WHISPER_MODEL_DIR', None)
                env['BCH_WHISPER_CONFIGURATION_ERROR'] = '本地字幕运行时配置无效，请检查 local-whisper.json'

        log_fh = self.log_path.open("a", encoding="utf-8")
        log_fh.write("\n===== %s 启动原引擎兼容服务 %s =====\n"
                     % (time.strftime("%Y-%m-%d %H:%M:%S"), self.base_url))
        log_fh.flush()
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | \
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            self.proc = subprocess.Popen(
                [str(exe), "-u", str(bootstrap),
                 "--port", str(self.port), "--token", self.token,
                 "--data-dir", str(self.data_dir), "--log-level", "warning"],
                cwd=str(root), env=env, stdout=log_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=creationflags,
            )
        finally:
            # 句柄交给子进程后父进程即可关闭：子进程写的是同一个文件句柄
            log_fh.close()
        self.started_at = time.time()
        self._wait_ready()
        self.error = ""
        return True

    def _log_tail(self, lines: int = 40) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])

    def _wait_ready(self) -> None:
        deadline = time.time() + self.ready_timeout
        url = self.base_url + "/api/compat/ready"
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                tail = self._log_tail()
                self.error = "原引擎服务提前退出（exit=%s）" % self.proc.returncode
                raise LegacyStartError(self.error, tail)
            try:
                health = _http_json(url, token=self.token, timeout=3.0)
                if health.get("engine_origin") == "legacy":
                    self.engine_info = health
                    self._last_health = health
                    self._last_health_at = time.time()
                    return
            except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError):
                pass
            time.sleep(0.25)
        tail = self._log_tail()
        self.error = "原引擎服务未在 %.0fs 内就绪" % self.ready_timeout
        raise LegacyStartError(self.error, tail)

    # ---------------- 查询 ----------------
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def health(self, fresh: bool = True, timeout: float = 3.0) -> dict:
        if not self.base_url:
            return {"ready": False, "error": self.error or "原引擎服务未启动"}
        if fresh and self.alive():
            try:
                data = _http_json(self.base_url + "/api/compat/health", token=self.token, timeout=timeout)
                self._last_health = data
                self._last_health_at = time.time()
            except Exception as exc:            # 失败如实反映，不返回上一次的假成功
                self._last_health = {"ready": False, "error": "健康检查失败：%r" % (exc,)}
                self._last_health_at = time.time()
        out = dict(self._last_health or {})
        out.setdefault("engine_origin", "legacy")
        out["ready"] = bool(self.alive() and self._last_health.get("engine_origin") == "legacy")
        out["base_url"] = self.base_url
        out["pid"] = self.proc.pid if self.proc else 0
        out["alive"] = self.alive()
        out["log_path"] = str(self.log_path)
        if self.error:
            out["error"] = self.error
        return out

    def info(self) -> dict:
        """给前端/桥的快照：就绪与否、地址、引擎来源、版本、模块数、失败原因。"""
        health = self._last_health if self.alive() else {}
        return {
            "ready": self.alive() and health.get("engine_origin") == "legacy",
            "engineOrigin": health.get("engine_origin", "legacy"),
            "engine": health.get("engine", ""),
            "baseUrl": self.base_url,
            "workbenchUrl": health.get("workbench_url", self.base_url),
            "sessionAuth": bool(health.get("session_auth")),
            "port": self.port,
            "pid": self.proc.pid if self.proc else 0,
            "sourceVersion": health.get("source_version", ""),
            "compatLayerVersion": health.get("compat_layer_version", ""),
            "runtimeVersion": health.get("runtime_version", ""),
            "runtimePython": health.get("runtime_python", ""),
            "moduleCount": health.get("module_count", 0),
            "moduleIds": health.get("module_ids", []),
            "sourcePath": health.get("source_path", ""),
            "dataDir": health.get("data_dir", str(self.data_dir)),
            "logPath": str(self.log_path),
            "startedAt": self.started_at,
            "error": self.error,
        }

    def inventory(self) -> dict:
        if not self.base_url:
            raise LegacyStartError(self.error or "原引擎服务未启动")
        return _http_json(self.base_url + "/api/compat/inventory", token=self.token, timeout=20.0)

    # ---------------- 收尾 ----------------
    def stop(self, timeout: float = 12.0) -> bool:
        stopped = True
        if self.proc is None:
            return True
        if self.proc.poll() is None:
            try:
                _http_json(self.base_url + "/api/compat/shutdown", token=self.token,
                           method="POST", timeout=3.0)
            except Exception:
                pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                stopped = False
            if not stopped:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=5)
                    stopped = True
                except Exception:
                    pass
            if not stopped and os.name == "nt":
                # 兜底：连 FFmpeg 子任务一起收掉
                try:
                    subprocess.call(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    stopped = True
                except Exception:
                    stopped = False
        try:
            (self.data_dir / "legacy-service.json").unlink()
        except OSError:
            pass
        return stopped
