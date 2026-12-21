# -*- coding: utf-8 -*-
"""无 GUI 后端 worker：JiuriService + LegacySupervisor 的生命周期与私有控制协议。

只被 desktop/electron_guardian.py 以 `--mode worker` 启动。约束：
1. 收到 START 之前不构造 JiuriService、不监听端口、不起 legacy/FFmpeg 子进程。
2. 不 import desktop/main.py，也不 import webview / pythonnet。
3. stdout 只写协议；所有日志走 stderr，并经过 Redactor 脱敏。
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from electron_protocol import (  # noqa: E402  (desktop/ 在 sys.path 上)
    E_AUTH, E_EOF, E_INTERNAL, E_PROTOCOL, E_START, E_STATE, E_STOPPING,
    OP_APP_INFO, OP_INIT, OP_LEGACY_HEALTH, OP_LEGACY_INFO, OP_LEGACY_INVENTORY,
    OP_LEGACY_RESTART, OP_START, OP_STOP, PROTOCOL_VERSION, STATE_FAILED,
    STATE_INITIALIZED, STATE_READY, STATE_STARTING, STATE_STOPPED, STATE_STOPPING,
    LineReader, LineWriter, ProtocolError, Redactor, RequestTracker, StateMachine,
    constant_time_equals, decode_request, error_response, event, log_stderr,
    ok_response, peek_id,
)

HANDSHAKE_TIMEOUT = 5.0
HTTP_READY_TIMEOUT = 30.0
LEGACY_READY_TIMEOUT = 90.0
STOP_LEGACY_TIMEOUT = 6.0
STOP_HTTP_TIMEOUT = 8.0

#: 会长时间占用执行线程的 op：必须在受控线程里跑，否则主循环收不到 STOP。
LONG_OPS = frozenset({OP_LEGACY_INVENTORY, OP_LEGACY_RESTART})
MAX_INFLIGHT_LONG_OPS = 8


def _legacy_disabled(reason: str = "未启用") -> dict:
    return {"state": "disabled", "ready": False, "error": reason}


class BackendRunner:
    """一个进程内的后端生命周期；所有方法都在 worker 主循环里被调用。"""

    def __init__(self, data_dir: str, bootstrap_secret: str = "", shell_gate: bool = False,
                 legacy_enabled: bool = True,
                 emit: Callable[[dict], None] | None = None,
                 redactor: Redactor | None = None):
        self.data_dir = Path(data_dir).resolve()
        self.bootstrap_secret = bootstrap_secret
        self.shell_gate = bool(shell_gate)
        self.legacy_enabled = bool(legacy_enabled)
        self._emit = emit or (lambda _msg: None)
        self.redactor = redactor or Redactor()
        self.svc = None
        self.legacy_sup = None
        self._legacy_status: dict = _legacy_disabled()
        self._legacy_lock = threading.Lock()
        self._restart_lock = threading.Lock()
        self._stopping = threading.Event()
        self._started_at = 0.0

    # ---------------- 启动 ----------------
    def start(self) -> dict:
        """START：起 HTTP（≤30s），legacy 后台起（≤90s 后明确 degraded）。"""
        if self.svc is not None:
            raise ProtocolError(E_STATE, "worker 已启动")
        self._started_at = time.time()
        os.environ["JIURI_DATA_DIR"] = str(self.data_dir)
        if self.shell_gate:
            os.environ["JIURI_SHELL_GATE"] = "1"
            os.environ["JIURI_BOOTSTRAP_SECRET"] = self.bootstrap_secret
        else:
            os.environ.pop("JIURI_SHELL_GATE", None)
            os.environ.pop("JIURI_BOOTSTRAP_SECRET", None)

        from jiuri.server import JiuriService  # 延迟到 START 之后才 import 业务

        t0 = time.monotonic()
        svc = JiuriService()
        try:
            svc.start()
        except Exception as exc:
            raise ProtocolError(E_START, "本地服务启动失败", repr(exc)) from exc
        elapsed = time.monotonic() - t0
        if elapsed > HTTP_READY_TIMEOUT:
            try:
                svc.stop(timeout=5)
            finally:
                raise ProtocolError(E_START, "本地服务启动超过 %.0fs" % HTTP_READY_TIMEOUT,
                                    "elapsed=%.1fs" % elapsed)
        self.svc = svc

        if self.legacy_enabled:
            self._legacy_status = {"state": "starting", "ready": False, "error": ""}
            threading.Thread(target=self._boot_legacy, name="legacy-boot",
                             daemon=True).start()
        else:
            self._legacy_status = _legacy_disabled("按启动参数禁用")

        return {
            "pid": os.getpid(),
            "baseUrl": svc.base_url,
            "sessionToken": svc.token,
            "appVersion": self._app_version(),
            "buildId": self._build_id(),
            "shellGate": self.shell_gate,
            "legacy": dict(self._legacy_status),
            "dataDir": str(self.data_dir),
        }

    @staticmethod
    def _app_version() -> str:
        from jiuri.version import APP_VERSION
        return APP_VERSION

    @staticmethod
    def _build_id() -> str:
        from jiuri.version import BUILD_ID
        return BUILD_ID

    # ---------------- legacy ----------------
    def _boot_legacy(self) -> None:
        from legacy_supervisor import LegacyStartError, LegacySupervisor
        from jiuri import paths

        try:
            sup = LegacySupervisor(data_dir=self.data_dir / "legacy",
                                   log_dir=paths.logs_dir(),
                                   ready_timeout=LEGACY_READY_TIMEOUT)
            ok, reason = sup.availability()
            if not ok:
                self._set_legacy({"state": "degraded", "ready": False, "error": reason})
                return
            if self.svc is not None:
                self.svc.ctx.legacy = sup
            self.legacy_sup = sup
            sup.start()
            info = sup.info()
            self._set_legacy({
                "state": "ready", "ready": True, "error": "",
                "baseUrl": info.get("baseUrl", ""), "pid": info.get("pid", 0),
                "moduleCount": info.get("moduleCount", 0),
                "sourceVersion": info.get("sourceVersion", ""),
            })
        except LegacyStartError as exc:
            self._set_legacy({"state": "degraded", "ready": False,
                              "error": str(exc), "detail": exc.detail[-2000:]})
        except Exception:
            self._set_legacy({"state": "degraded", "ready": False,
                              "error": "原引擎启动异常",
                              "detail": traceback.format_exc()[-2000:]})

    def _set_legacy(self, status: dict) -> None:
        with self._legacy_lock:
            self._legacy_status = status
        if self._stopping.is_set():
            # 停止中不再发布 legacy 状态，避免晚到的 LEGACY 事件把界面拉回「就绪」
            return
        try:
            self._emit(event("LEGACY", status=status))
        except ProtocolError:
            pass

    def legacy_status(self) -> dict:
        with self._legacy_lock:
            return dict(self._legacy_status)

    def legacy_info(self) -> dict:
        sup = self.legacy_sup
        if sup is None:
            return {"ready": False, "error": self.legacy_status().get("error", ""),
                    "state": self.legacy_status().get("state", "disabled")}
        info = sup.info()
        info["state"] = self.legacy_status().get("state", "")
        return info

    def legacy_health(self) -> dict:
        sup = self.legacy_sup
        if sup is None:
            return {"ready": False, "error": self.legacy_status().get("error", "")}
        return sup.health(fresh=True, timeout=3.0)

    def legacy_inventory(self) -> dict:
        sup = self.legacy_sup
        if sup is None:
            raise ProtocolError(E_STATE, "原引擎未启动")
        return sup.inventory()

    def legacy_restart(self) -> dict:
        if not self._restart_lock.acquire(blocking=False):
            raise ProtocolError(E_STATE, "原引擎重启已在进行中")
        try:
            if self._stopping.is_set():
                raise ProtocolError(E_STOPPING, "正在停止，拒绝重启")
            from legacy_supervisor import LegacyStartError, LegacySupervisor
            from jiuri import paths

            old = self.legacy_sup
            if old is not None:
                old.stop(timeout=STOP_LEGACY_TIMEOUT)
            self.legacy_sup = None
            if self._stopping.is_set():
                # STOP 与重启并发：已经停掉的旧实例不再重建
                raise ProtocolError(E_STOPPING, "正在停止，取消重启")
            self._set_legacy({"state": "starting", "ready": False, "error": ""})
            sup = LegacySupervisor(data_dir=self.data_dir / "legacy",
                                   log_dir=paths.logs_dir(),
                                   ready_timeout=LEGACY_READY_TIMEOUT)
            ok, reason = sup.availability()
            if not ok:
                self._set_legacy({"state": "degraded", "ready": False, "error": reason})
                return {"ready": False, "error": reason}
            if self.svc is not None:
                self.svc.ctx.legacy = sup
            self.legacy_sup = sup
            try:
                sup.start()
            except LegacyStartError as exc:
                self._set_legacy({"state": "degraded", "ready": False, "error": str(exc)})
                return {"ready": False, "error": str(exc)}
            if self._stopping.is_set():
                # 晚返回：立刻停掉刚创建的实例，不重新挂入、不发伪 READY
                sup.stop(timeout=STOP_LEGACY_TIMEOUT)
                self.legacy_sup = None
                if self.svc is not None:
                    self.svc.ctx.legacy = None
                raise ProtocolError(E_STOPPING, "重启完成时已在停止，实例已回收")
            info = sup.info()
            self._set_legacy({"state": "ready", "ready": True, "error": "",
                              "baseUrl": info.get("baseUrl", ""),
                              "pid": info.get("pid", 0),
                              "moduleCount": info.get("moduleCount", 0)})
            return info
        finally:
            self._restart_lock.release()

    # ---------------- 查询 / 停止 ----------------
    def app_info(self) -> dict:
        svc = self.svc
        if svc is None:
            raise ProtocolError(E_STATE, "worker 尚未启动")
        return {
            "pid": os.getpid(),
            "baseUrl": svc.base_url,
            "appVersion": self._app_version(),
            "buildId": self._build_id(),
            "shellGate": self.shell_gate,
            "dataDir": str(self.data_dir),
            "legacy": self.legacy_status(),
            "uptimeSeconds": round(time.time() - self._started_at, 1),
        }

    def stop(self) -> dict:
        if self._stopping.is_set():
            return {"stopping": True}
        self._stopping.set()
        result = {"stopping": True, "legacy": False, "http": False}
        sup = self.legacy_sup
        if sup is not None:
            try:
                result["legacy"] = bool(sup.stop(timeout=STOP_LEGACY_TIMEOUT))
            except Exception:
                result["legacy"] = False
                log_stderr("worker", "legacy 收尾异常:\n" + traceback.format_exc(),
                           self.redactor)
        svc = self.svc
        if svc is not None:
            try:
                svc.stop(timeout=STOP_HTTP_TIMEOUT)
                result["http"] = True
            except Exception:
                log_stderr("worker", "HTTP 收尾异常:\n" + traceback.format_exc(),
                           self.redactor)
        return result


class WorkerLoop:
    """读 stdin → 校验 → 分发；长任务在 daemon 线程里跑，STOP 始终可打断。"""

    def __init__(self, reader: LineReader, writer: LineWriter, redactor: Redactor):
        self.reader = reader
        self.writer = writer
        self.redactor = redactor
        self.state = StateMachine()
        self.runner: BackendRunner | None = None
        self.secret = ""
        self._lines: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        self._exit_code = 0
        self._start_thread: threading.Thread | None = None
        self._inflight: dict[str, threading.Thread] = {}
        self._inflight_lock = threading.Lock()
        self._closed = False

    # ---------------- 输入线程 ----------------
    def _pump(self) -> None:
        while True:
            try:
                line = self.reader.read_line()
            except ProtocolError as exc:
                self._lines.put(exc)
                if exc.code == E_EOF:
                    return
                continue
            self._lines.put(line)
            if line is None:
                return

    def _send(self, message: dict) -> None:
        if self._closed:
            return
        try:
            self.writer.write(message)
        except ProtocolError:
            self._stop_event.set()

    def _fail(self, request_id: str, exc: ProtocolError) -> None:
        self._send(error_response(request_id, exc))

    # ---------------- 主循环 ----------------
    def run(self) -> int:
        threading.Thread(target=self._pump, name="stdin-pump", daemon=True).start()
        self._deadline = time.monotonic() + HANDSHAKE_TIMEOUT
        while not self._stop_event.is_set():
            try:
                item = self._lines.get(timeout=0.1)
            except queue.Empty:
                state = self.state.state
                if state in ("NEW", STATE_INITIALIZED) and time.monotonic() >= self._deadline:
                    log_stderr("worker", "握手超时：%s 状态未收到下一步" % state,
                               self.redactor)
                    return 2
                continue
            if isinstance(item, ProtocolError):
                if item.code == E_EOF:
                    log_stderr("worker", "控制管道读取失败: %s" % item.message, self.redactor)
                    return 2
                self._fail("unknown", item)
                continue
            if item is None:
                return self._on_eof()
            self._handle_line(item)
        return self._exit_code

    def _on_eof(self) -> int:
        state = self.state.state
        if state in ("NEW", STATE_INITIALIZED, STATE_STARTING):
            # guardian 在分配 Job 前被强杀：绝不启动业务，直接退出
            log_stderr("worker", "stdin EOF（%s）：未启动业务，退出" % state, self.redactor)
            return 0
        log_stderr("worker", "stdin EOF：按停止处理", self.redactor)
        self._shutdown(graceful=True)
        return 0

    def _handle_line(self, line: bytes) -> None:
        request_id = ""
        try:
            request = decode_request(line)
            request_id = request["id"]
            self._dispatch(request)
        except ProtocolError as exc:
            if not request_id:
                request_id = peek_id(line)
            self._fail(request_id or "unknown", exc)
        except Exception as exc:  # 任何未预期异常都不能污染 stdout
            log_stderr("worker", "未处理异常:\n" + traceback.format_exc(), self.redactor)
            self._fail(request_id or "unknown",
                       ProtocolError(E_INTERNAL, "内部错误", repr(exc)))

    def _dispatch(self, request: dict) -> None:
        op = request["op"]
        request_id = request["id"]
        args = request["args"]

        if op == OP_INIT:
            self.state.check(op)
            secret = args.get("secret")
            if not isinstance(secret, str) or len(secret) < 16:
                raise ProtocolError(E_AUTH, "INIT 缺少有效控制 secret")
            self.secret = secret
            self.redactor.add(secret)
            bootstrap = args.get("bootstrapSecret") or ""
            if bootstrap:
                self.redactor.add(bootstrap)
            data_dir = args.get("dataDir") or os.environ.get("JIURI_DATA_DIR") or ""
            if not isinstance(data_dir, str) or not data_dir:
                raise ProtocolError(E_PROTOCOL, "INIT 缺少 dataDir")
            self.runner = BackendRunner(
                data_dir=data_dir,
                bootstrap_secret=bootstrap,
                shell_gate=bool(args.get("shellGate", False)),
                legacy_enabled=bool(args.get("legacyEnabled", True)),
                emit=self._send,
                redactor=self.redactor,
            )
            self.state.to(STATE_INITIALIZED)
            self._deadline = time.monotonic() + HANDSHAKE_TIMEOUT
            self._send(ok_response(request_id, {"pid": os.getpid(),
                                                "protocol": PROTOCOL_VERSION}))
            return

        # 状态优先于 secret：INIT 之前任何业务 op 都是 E_STATE，而不是 E_AUTH
        self.state.check(op)

        # INIT 之后所有请求都必须带控制 secret（guardian 注入，main 不需要知道）
        auth = request.get("auth", "")
        if not self.secret or not constant_time_equals(str(auth), self.secret):
            raise ProtocolError(E_AUTH, "控制 secret 不匹配")

        if op == OP_START:
            if self.runner is None:
                raise ProtocolError(E_STATE, "INIT 未完成")
            self.state.to(STATE_STARTING)
            self._send(ok_response(request_id, {"starting": True}))
            self._start_thread = threading.Thread(target=self._start_async,
                                                  name="backend-start", daemon=True)
            self._start_thread.start()
            return

        if op == OP_STOP:
            self.state.to(STATE_STOPPING)
            self._send(ok_response(request_id, {"stopping": True}))
            self._shutdown(graceful=True)
            return

        runner = self.runner
        if runner is None:
            raise ProtocolError(E_STATE, "worker 尚未启动")

        with self._inflight_lock:
            if request_id in self._inflight:
                raise ProtocolError(E_PROTOCOL, "重复 id: %s" % request_id)

        if op in LONG_OPS:
            self._dispatch_long(request_id, op, runner)
            return

        if op == OP_APP_INFO:
            self._send(ok_response(request_id, runner.app_info()))
        elif op == OP_LEGACY_INFO:
            self._send(ok_response(request_id, runner.legacy_info()))
        elif op == OP_LEGACY_HEALTH:
            self._send(ok_response(request_id, runner.legacy_health()))
        else:  # decode_request 已经挡掉未知 op
            raise ProtocolError(E_PROTOCOL, "未实现的 op: %s" % op)

    def _dispatch_long(self, request_id: str, op: str, runner: BackendRunner) -> None:
        """长操作进受控线程：主循环继续消费 STOP，回应按 id 关联。"""
        with self._inflight_lock:
            if len(self._inflight) >= MAX_INFLIGHT_LONG_OPS:
                raise ProtocolError(E_STATE, "并发长操作过多",
                                    "inflight=%d" % len(self._inflight))
            thread = threading.Thread(target=self._run_long, args=(request_id, op, runner),
                                      name="op-%s" % op.lower(), daemon=True)
            self._inflight[request_id] = thread
        thread.start()

    def _run_long(self, request_id: str, op: str, runner: BackendRunner) -> None:
        try:
            if op == OP_LEGACY_INVENTORY:
                result = runner.legacy_inventory()
            else:
                result = runner.legacy_restart()
            self._send(ok_response(request_id, result))
        except ProtocolError as exc:
            self._send(error_response(request_id, exc))
        except Exception as exc:  # 长操作线程里的异常同样不能污染 stdout
            log_stderr("worker", "长操作异常:\n" + traceback.format_exc(), self.redactor)
            self._send(error_response(
                request_id, ProtocolError(E_INTERNAL, "内部错误", repr(exc))))
        finally:
            with self._inflight_lock:
                self._inflight.pop(request_id, None)

    def _start_async(self) -> None:
        assert self.runner is not None
        try:
            ready = self.runner.start()
        except ProtocolError as exc:
            self.state.to(STATE_FAILED)
            self._send(event("EXIT", ok=False, error=exc.as_error()))
            self._exit_code = 3
            self._stop_event.set()
            return
        except Exception as exc:
            self.state.to(STATE_FAILED)
            log_stderr("worker", "启动异常:\n" + traceback.format_exc(), self.redactor)
            self._send(event("EXIT", ok=False,
                             error={"code": E_INTERNAL, "message": "启动异常",
                                    "detail": repr(exc)}))
            self._exit_code = 3
            self._stop_event.set()
            return
        if self._stop_event.is_set():
            self.runner.stop()
            return
        self.state.to(STATE_READY)
        self._send(event("READY", **ready))

    def _shutdown(self, graceful: bool) -> None:
        self.state.to(STATE_STOPPING)
        runner = self.runner
        if runner is not None:
            try:
                runner.stop()
            except Exception:
                log_stderr("worker", "停止异常:\n" + traceback.format_exc(), self.redactor)
        self.state.to(STATE_STOPPED)
        self._exit_code = 0 if graceful else self._exit_code
        self._closed = True
        self._stop_event.set()


def worker_main(argv: list[str] | None = None) -> int:
    """worker 进程入口：先抢走 stdout 做协议，再把 fd1 指向 stderr。"""
    del argv
    if sys.stdin is None or sys.stdout is None:
        return 2
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto_out = os.fdopen(proto_fd, "wb", buffering=0)
    sys.stdout = sys.stderr
    redactor = Redactor()
    reader = LineReader(sys.stdin.buffer)
    writer = LineWriter(proto_out)
    loop = WorkerLoop(reader, writer, redactor)
    code = 2
    try:
        code = loop.run()
    finally:
        try:
            proto_out.flush()
        except (OSError, ValueError):
            pass
        try:
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
    # stdin 泵线程可能仍阻塞；直接退出，避免解释器 finalize 死锁
    os._exit(code)
