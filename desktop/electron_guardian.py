# -*- coding: utf-8 -*-
"""Electron 薄壳的 guardian 入口：父进程监测 + Windows Job 所有权 + JSONL 转发。

进程关系：Electron main → guardian → worker（JiuriService + LegacySupervisor）。

硬约束（方案 §5.1/§5.4）：
1. guardian 最先打开 Electron 父进程的 SYNCHRONIZE 句柄并持续等待；句柄保留到退出，
   避免父 PID 被复用后误判。
2. guardian 建 KILL_ON_JOB_CLOSE Job（句柄不可继承），worker 成功加入 Job 后才发 START。
3. Job 配置/分配失败：终止 worker、明确报错，绝不降级为无 Job 运行。
4. guardian 自己不在 Job 里：它被强杀时 OS 关闭最后一个 Job 句柄，worker/legacy/FFmpeg
   随之被内核回收。
5. stdout 只走协议；日志走 stderr 且脱敏。

本文件同时是打包入口：`jiuri-backend.exe --mode guardian|worker`。
"""
from __future__ import annotations

import argparse
import ctypes
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path

DESKTOP = Path(__file__).resolve().parent
ROOT = DESKTOP.parent
for extra in (ROOT / "backend", DESKTOP):
    if not getattr(sys, "frozen", False) and str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from electron_protocol import (  # noqa: E402
    E_AUTH, E_EOF, E_EXIT, E_INTERNAL, E_JOB, E_PROTOCOL, E_STATE, E_STOPPING,
    E_TIMEOUT, OP_INIT, OP_START, OP_STOP, OP_TIMEOUTS, PROTOCOL_VERSION,
    LineReader, LineWriter, ProtocolError, Redactor, constant_time_equals,
    decode_line, decode_request, error_response, event, log_stderr, new_secret,
    ok_response, peek_id,
)
from proxy_env import sanitize_no_proxy_env  # noqa: E402

INIT_TIMEOUT = 30.0
WORKER_INIT_TIMEOUT = 15.0
WORKER_START_TIMEOUT = 10.0
STOP_TOTAL_TIMEOUT = 20.0
JOB_TERMINATE_WAIT = 5.0
#: 有界队列：背压不能把期限监视拖死，也不能无上限吃内存。
QUEUE_MAX = 8192

SYNCHRONIZE = 0x00100000
INFINITE = 0xFFFFFFFF
KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64)]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BASIC_LIMIT),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _declare() -> None:
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                             wintypes.LPVOID, wintypes.DWORD]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.IsProcessInJob.restype = wintypes.BOOL
    _k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                    ctypes.POINTER(wintypes.BOOL)]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.TerminateJobObject.restype = wintypes.BOOL
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetCurrentProcess.restype = wintypes.HANDLE
    _k32.GetCurrentProcess.argtypes = []


_declare()


class WinJob:
    """KILL_ON_JOB_CLOSE 作业对象；句柄不可继承，guardian 独占。"""

    def __init__(self) -> None:
        handle = _k32.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW 失败")
        self.handle = handle
        self.last_error = 0
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
        ok = _k32.SetInformationJobObject(
            handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            code = ctypes.get_last_error()
            _k32.CloseHandle(handle)
            raise OSError(code, "SetInformationJobObject 失败")

    def assign(self, process_handle: int) -> bool:
        if not _k32.AssignProcessToJobObject(self.handle, wintypes.HANDLE(process_handle)):
            return False
        inside = wintypes.BOOL(0)
        if not _k32.IsProcessInJob(wintypes.HANDLE(process_handle), self.handle,
                                   ctypes.byref(inside)):
            return False
        return bool(inside.value)

    def terminate(self, exit_code: int = 1) -> bool:
        """终止 Job；返回值必须被调用方检查（方案 §3.4）。"""
        if not self.handle:
            return False
        if not _k32.TerminateJobObject(self.handle, exit_code):
            self.last_error = ctypes.get_last_error()
            return False
        self.last_error = 0
        return True

    def close(self) -> bool:
        if not self.handle:
            return True
        ok = bool(_k32.CloseHandle(self.handle))
        if not ok:
            self.last_error = ctypes.get_last_error()
        self.handle = None
        return ok


class ParentWatcher:
    """持有父进程 SYNCHRONIZE 句柄；父进程一退出就回调。"""

    def __init__(self, pid: int, on_exit) -> None:
        self.pid = int(pid)
        self._on_exit = on_exit
        self.handle = _k32.OpenProcess(SYNCHRONIZE, False, self.pid)
        if not self.handle:
            raise OSError(ctypes.get_last_error(),
                          "OpenProcess(SYNCHRONIZE) 失败：父进程 %d 不存在或无权访问"
                          % self.pid)
        self._thread = threading.Thread(target=self._wait, name="parent-watch",
                                        daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _wait(self) -> None:
        _k32.WaitForSingleObject(self.handle, INFINITE)
        try:
            self._on_exit()
        finally:
            # 不在这里关句柄：进程退出时由 OS 统一关闭，避免竞态
            pass

    def close(self) -> None:
        if self.handle:
            _k32.CloseHandle(self.handle)
            self.handle = None


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--mode", "worker"]
    return [sys.executable, str(Path(__file__).resolve()), "--mode", "worker"]


def _clean_env(data_dir: str) -> dict:
    env = dict(os.environ)
    for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PYTHONSTARTUP"):
        env.pop(name, None)
    env.pop("PYTHONWARNINGS", None)
    # NO_PROXY 里的 [::1] 会让 httpx 抛 Invalid port（连带 Agent SDK 加载失败）
    sanitize_no_proxy_env(env)
    env.update(
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        JIURI_DATA_DIR=data_dir,
        JIURI_ELECTRON_WORKER="1",
    )
    return env


class Guardian:
    def __init__(self, parent_pid: int, data_dir: str, legacy_enabled: bool,
                 writer: LineWriter, redactor: Redactor):
        self.parent_pid = parent_pid
        self.data_dir = data_dir
        self.legacy_enabled = legacy_enabled
        self.writer = writer
        self.redactor = redactor
        self.secret = ""
        self.bootstrap_secret = ""
        self.worker: subprocess.Popen | None = None
        self.job: WinJob | None = None
        self.parent: ParentWatcher | None = None
        self._worker_lines: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._main_lines: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._pending: dict[str, float] = {}
        self._pending_lock = threading.Lock()
        self._worker_exited = threading.Event()
        self._stopping = False
        self._exit_emitted = False
        self._exit_lock = threading.Lock()
        self._worker_writer: LineWriter | None = None
        self._stop_request: dict | None = None

    # ---------------- 输出 ----------------
    def _send(self, message: dict) -> None:
        try:
            self.writer.write(message)
        except ProtocolError:
            pass

    def _emit_exit(self, ok: bool, code: int = 0, error: dict | None = None) -> None:
        with self._exit_lock:
            if self._exit_emitted:
                return
            self._exit_emitted = True
        payload = {"ok": ok, "exitCode": code}
        if error:
            payload["error"] = error
        self._send(event("EXIT", **payload))

    def _log(self, message: str) -> None:
        log_stderr("guardian", message, self.redactor)

    # ---------------- 父进程 ----------------
    def _on_parent_exit(self) -> None:
        # 先终止，再尽力记录：stderr 管道可能已经背压，不能挡在 kill 前面。
        if self.job is not None:
            if not self.job.terminate(1):
                self._log("父进程已退出：TerminateJobObject 失败 err=%s"
                          % getattr(self.job, "last_error", 0))
        self._log("父进程已退出：已终止 Job")
        os._exit(0)

    # ---------------- 输入泵 ----------------
    def _put(self, target: queue.Queue, item, label: str) -> None:
        """有界入队：满了就丢并记录，绝不阻塞泵线程。"""
        try:
            target.put_nowait(item)
        except queue.Full:
            self._log("%s 队列已满（%d），丢弃一条" % (label, QUEUE_MAX))

    def _pump_main(self, reader: LineReader) -> None:
        while True:
            try:
                line = reader.read_line()
            except ProtocolError as exc:
                self._put(self._main_lines, exc, "main")
                if exc.code == E_EOF:
                    return
                continue
            self._put(self._main_lines, line, "main")
            if line is None:
                return

    def _pump_worker_stdout(self, stream) -> None:
        reader = LineReader(stream)
        while True:
            try:
                line = reader.read_line()
            except ProtocolError as exc:
                self._put(self._worker_lines, exc, "worker")
                if exc.code == E_EOF:
                    return
                continue
            self._put(self._worker_lines, line, "worker")
            if line is None:
                return

    def _pump_worker_stderr(self, stream) -> None:
        try:
            for raw in iter(stream.readline, b""):
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    self._log("worker: " + text)
        except (OSError, ValueError):
            pass

    # ---------------- 启动 ----------------
    def _spawn_worker(self) -> None:
        env = _clean_env(self.data_dir)
        flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        self.worker = subprocess.Popen(
            _worker_command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=flags,
            env=env,
            cwd=str(ROOT if not getattr(sys, "frozen", False) else Path(sys.executable).parent),
        )
        self._worker_writer = LineWriter(self.worker.stdin)
        threading.Thread(target=self._pump_worker_stdout, args=(self.worker.stdout,),
                         name="worker-stdout", daemon=True).start()
        threading.Thread(target=self._pump_worker_stderr, args=(self.worker.stderr,),
                         name="worker-stderr", daemon=True).start()
        threading.Thread(target=self._watch_worker, name="worker-watch",
                         daemon=True).start()

    def _watch_worker(self) -> None:
        assert self.worker is not None
        code = self.worker.wait()
        self._worker_exited.set()
        self._fail_pending(ProtocolError(E_EXIT, "worker 已退出", "exit=%s" % code))
        if not self._stopping:
            self._log("worker 意外退出 exit=%s" % code)
            self._terminate_job("worker-exited")
            self._emit_exit(False, code if code is not None else 1,
                            {"code": E_EXIT, "message": "worker 已退出",
                             "detail": "exit=%s" % code})

    def _assign_job(self) -> bool:
        assert self.worker is not None
        if os.environ.get("JIURI_ELECTRON_TEST_FAIL_JOB") == "1":
            # 故障注入：只用于验证「Job 分配失败即退出」，生产路径不设置该变量
            self._log("测试注入：强制 Job 分配失败")
            return False
        try:
            self.job = WinJob()
        except OSError as exc:
            self._log("创建 Job 失败: %s" % exc)
            return False
        handle = int(self.worker._handle)  # noqa: SLF001 - Windows 进程句柄
        if not self.job.assign(handle):
            self._log("worker 加入 Job 失败: %s" % ctypes.get_last_error())
            return False
        return True

    def _worker_request(self, request_id: str, op: str, args: dict,
                        timeout: float) -> dict:
        assert self._worker_writer is not None
        payload = {"protocol": PROTOCOL_VERSION, "id": request_id, "op": op,
                   "args": args, "auth": self.secret}
        self._worker_writer.write(payload)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            # 握手期间也要消费 main 管道：STOP 不能被同步等待吞掉
            self._drain_main_during_handshake()
            try:
                item = self._worker_lines.get(
                    timeout=max(0.01, min(0.2, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if isinstance(item, ProtocolError):
                raise item
            if item is None:
                raise ProtocolError(E_EXIT, "worker 在握手期间退出")
            message = decode_line(item)
            if message.get("id") == request_id:
                return message
            # 握手期间的事件先转给 main（例如 LEGACY）
            if "event" in message:
                self._send(message)
        raise ProtocolError(E_TIMEOUT, "worker 握手超时: %s" % op)

    def _drain_main_during_handshake(self) -> None:
        """握手阶段读 main 管道：STOP 立即生效，其它请求明确拒绝。"""
        while True:
            try:
                item = self._main_lines.get_nowait()
            except queue.Empty:
                return
            if item is None:
                raise ProtocolError(E_EOF, "main 管道在握手期间关闭")
            if isinstance(item, ProtocolError):
                if item.code == E_EOF:
                    raise ProtocolError(E_EOF, "main 管道读取失败")
                continue
            try:
                request = decode_request(item)
            except ProtocolError as exc:
                self._send(error_response(peek_id(item) or "unknown", exc))
                continue
            if request["op"] == OP_STOP:
                self._stop_request = request
                raise ProtocolError(E_STOPPING, "启动过程中收到 STOP")
            self._send(error_response(request["id"], ProtocolError(
                E_STATE, "正在启动，暂不接受该请求")))

    def _handshake(self, init_args: dict) -> None:
        self._spawn_worker()
        if not self._assign_job():
            self._kill_worker()
            raise ProtocolError(E_JOB, "worker 未能加入 Job，拒绝无 Job 运行")
        response = self._worker_request("g-init", OP_INIT, {
            "secret": self.secret,
            "bootstrapSecret": self.bootstrap_secret,
            "dataDir": self.data_dir,
            "shellGate": bool(init_args.get("shellGate", False)),
            "legacyEnabled": self.legacy_enabled,
        }, WORKER_INIT_TIMEOUT)
        if not response.get("ok"):
            self._kill_worker()
            err = response.get("error") or {}
            raise ProtocolError(err.get("code", E_PROTOCOL),
                                err.get("message", "worker INIT 失败"),
                                err.get("detail", ""))
        started = self._worker_request("g-start", OP_START, {}, WORKER_START_TIMEOUT)
        if not started.get("ok"):
            self._kill_worker()
            err = started.get("error") or {}
            raise ProtocolError(err.get("code", E_STATE),
                                err.get("message", "worker START 失败"),
                                err.get("detail", ""))

    def _terminate_job(self, reason: str) -> None:
        """终止 Job 并校验返回值：失败要留下明确类型与错误码。"""
        if self.job is None:
            return
        if not self.job.terminate(1):
            self._log("TerminateJobObject 失败（%s）err=%s"
                      % (reason, getattr(self.job, "last_error", 0)))

    def _kill_worker(self) -> None:
        self._terminate_job("kill-worker")
        if self.worker is not None and self.worker.poll() is None:
            try:
                self.worker.kill()
            except OSError:
                pass
            try:
                self.worker.wait(timeout=JOB_TERMINATE_WAIT)
            except subprocess.TimeoutExpired:
                pass

    # ---------------- pending ----------------
    def _fail_pending(self, exc: ProtocolError) -> None:
        with self._pending_lock:
            ids = list(self._pending)
            self._pending.clear()
        for request_id in ids:
            self._send(error_response(request_id, exc))

    def _sweep_pending(self) -> None:
        while True:
            time.sleep(0.2)
            now = time.monotonic()
            expired = []
            with self._pending_lock:
                for request_id, deadline in list(self._pending.items()):
                    if deadline <= now:
                        expired.append(request_id)
                        self._pending.pop(request_id, None)
            for request_id in expired:
                self._send(error_response(
                    request_id, ProtocolError(E_TIMEOUT, "请求超时", request_id)))

    # ---------------- 主循环 ----------------
    def run(self) -> int:
        try:
            self.parent = ParentWatcher(self.parent_pid, self._on_parent_exit)
        except OSError as exc:
            self._log(str(exc))
            self._emit_exit(False, 4, {"code": "E_PARENT", "message": str(exc),
                                       "detail": ""})
            return 4
        self.parent.start()

        reader = LineReader(sys.stdin.buffer)
        threading.Thread(target=self._pump_main, args=(reader,),
                         name="main-stdin", daemon=True).start()
        threading.Thread(target=self._sweep_pending, name="pending-sweep",
                         daemon=True).start()

        # 1) 等 INIT
        deadline = time.monotonic() + INIT_TIMEOUT
        init_request = None
        while time.monotonic() < deadline:
            try:
                item = self._main_lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if isinstance(item, ProtocolError):
                self._emit_exit(False, 2, item.as_error())
                return 2
            if item is None:
                self._log("INIT 前 stdin EOF，退出")
                return 0
            try:
                request = decode_request(item)
            except ProtocolError as exc:
                self._send(error_response("unknown", exc))
                continue
            if request["op"] != OP_INIT:
                self._send(error_response(request["id"], ProtocolError(
                    E_STATE, "首个请求必须是 INIT")))
                continue
            init_request = request
            break
        if init_request is None:
            self._emit_exit(False, 2, {"code": E_TIMEOUT, "message": "等待 INIT 超时",
                                       "detail": ""})
            return 2

        args = init_request["args"]
        secret = args.get("secret")
        if not isinstance(secret, str) or len(secret) < 16:
            self._send(error_response(init_request["id"], ProtocolError(
                E_AUTH, "INIT 缺少有效控制 secret")))
            self._emit_exit(False, 2, {"code": E_AUTH, "message": "INIT secret 无效",
                                       "detail": ""})
            return 2
        self.secret = secret
        self.bootstrap_secret = str(args.get("bootstrapSecret") or "")
        self.redactor.add(secret)
        if self.bootstrap_secret:
            self.redactor.add(self.bootstrap_secret)
        data_dir = args.get("dataDir") or self.data_dir
        if not isinstance(data_dir, str) or not data_dir:
            self._send(error_response(init_request["id"], ProtocolError(
                E_PROTOCOL, "INIT 缺少 dataDir")))
            return 2
        self.data_dir = data_dir

        try:
            self._handshake(args)
        except ProtocolError as exc:
            if exc.code == E_STOPPING and self._stop_request is not None:
                # 启动过程中收到 STOP：终止 worker，按正常停止回应，不伪造 READY
                self._kill_worker()
                self._send(ok_response(self._stop_request["id"], {"stopping": True}))
                self._emit_exit(True, 0)
                self._close()
                return 0
            self._send(error_response(init_request["id"], exc))
            self._emit_exit(False, 3, exc.as_error())
            self._close()
            return 3

        self._send(ok_response(init_request["id"], {
            "workerPid": self.worker.pid if self.worker else 0,
            "jobAssigned": True,
            "protocol": PROTOCOL_VERSION,
        }))
        threading.Thread(target=self._forward_worker_lines, name="worker-forward",
                         daemon=True).start()

        # 2) 转发
        while True:
            if self._worker_exited.is_set() and not self._stopping:
                self._close()
                return 0
            try:
                item = self._main_lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if isinstance(item, ProtocolError):
                if item.code == E_EOF:
                    self._log("main 管道读取失败: %s" % item.message)
                    self._shutdown(0)
                    return 0
                self._send(error_response("unknown", item))
                continue
            if item is None:
                self._log("stdin EOF：按停止处理")
                self._shutdown(0)
                return 0
            try:
                request = decode_request(item)
            except ProtocolError as exc:
                self._send(error_response(peek_id(item) or "unknown", exc))
                continue
            if request["op"] == OP_INIT:
                self._send(error_response(request["id"], ProtocolError(
                    E_STATE, "INIT 只能发送一次")))
                continue
            if self._stopping:
                self._send(error_response(request["id"], ProtocolError(
                    E_STOPPING, "正在停止，拒绝新请求")))
                continue
            if request["op"] == OP_STOP:
                self._stopping = True
                self._send_worker(request)
                self._await_stop()
                return 0
            self._send_worker(request)

    def _send_worker(self, request: dict) -> None:
        assert self._worker_writer is not None
        payload = {"protocol": PROTOCOL_VERSION, "id": request["id"],
                   "op": request["op"], "args": request["args"], "auth": self.secret}
        timeout = OP_TIMEOUTS.get(request["op"], 30.0)
        with self._pending_lock:
            self._pending[request["id"]] = time.monotonic() + timeout
        try:
            self._worker_writer.write(payload)
        except ProtocolError as exc:
            with self._pending_lock:
                self._pending.pop(request["id"], None)
            self._send(error_response(request["id"], exc))

    def _forward_worker_lines(self) -> None:
        """把 worker 的回应/事件转给 main，并清理 pending。"""
        while True:
            try:
                item = self._worker_lines.get(timeout=0.2)
            except queue.Empty:
                if self._worker_exited.is_set():
                    return
                continue
            if isinstance(item, ProtocolError):
                self._log("worker 管道读取失败: %s" % item.message)
                return
            if item is None:
                return
            try:
                message = decode_line(item)
            except ProtocolError as exc:
                self._log("worker 输出非法: %s" % exc.message)
                continue
            request_id = message.get("id")
            if isinstance(request_id, str) and request_id:
                with self._pending_lock:
                    self._pending.pop(request_id, None)
            self._send(message)

    def _await_stop(self) -> None:
        deadline = time.monotonic() + STOP_TOTAL_TIMEOUT
        while not self._worker_exited.is_set() and time.monotonic() < deadline:
            self._reject_one_main(0.2)
        if not self._worker_exited.is_set():
            self._log("worker 未在 %.0fs 内退出：终止 Job" % STOP_TOTAL_TIMEOUT)
            self._fail_pending(ProtocolError(E_TIMEOUT, "停止超时"))
            self._terminate_job("stop-timeout")
            self._worker_exited.wait(JOB_TERMINATE_WAIT)
        # worker 可能先于 STOP 之后到达的请求退出：短暂排空并明确拒绝
        drain_deadline = time.monotonic() + 0.6
        while time.monotonic() < drain_deadline:
            self._reject_one_main(0.05)
        self._emit_exit(True, 0)
        self._close()

    def _reject_one_main(self, timeout: float) -> None:
        try:
            item = self._main_lines.get(timeout=timeout)
        except queue.Empty:
            return
        if item is None or isinstance(item, ProtocolError):
            return
        try:
            request = decode_request(item)
        except ProtocolError as exc:
            self._send(error_response(peek_id(item) or "unknown", exc))
            return
        self._send(error_response(request["id"], ProtocolError(
            E_STOPPING, "正在停止，拒绝新请求")))

    def _shutdown(self, code: int) -> None:
        self._stopping = True
        if self._worker_writer is not None and not self._worker_exited.is_set():
            try:
                self._worker_writer.write({"protocol": PROTOCOL_VERSION, "id": "g-stop",
                                           "op": OP_STOP, "args": {},
                                           "auth": self.secret})
            except ProtocolError:
                pass
            self._worker_exited.wait(STOP_TOTAL_TIMEOUT)
        if not self._worker_exited.is_set() and self.job is not None:
            self._terminate_job("shutdown")
            self._worker_exited.wait(JOB_TERMINATE_WAIT)
        self._emit_exit(True, code)
        self._close()

    def _close(self) -> None:
        if self.job is not None:
            if not self.job.close():
                self._log("CloseHandle(Job) 失败 err=%s"
                          % getattr(self.job, "last_error", 0))
        if self.parent is not None:
            self.parent.close()
        if self.worker is not None and self.worker.poll() is None:
            try:
                self.worker.kill()
            except OSError:
                pass


def guardian_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jiuri-backend", add_help=False)
    parser.add_argument("--mode", default="guardian", choices=["guardian", "worker"])
    parser.add_argument("--parent-pid", type=int, default=0)
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--no-legacy", action="store_true")
    args, _unknown = parser.parse_known_args(argv)

    if args.mode == "worker":
        from backend_runner import worker_main
        return worker_main([])

    if not args.parent_pid:
        print("guardian 需要 --parent-pid", file=sys.stderr)
        return 2

    # stdout 专用于协议：先复制 fd1，再把 fd1 指向 stderr
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto_out = os.fdopen(proto_fd, "wb", buffering=0)
    sys.stdout = sys.stderr
    redactor = Redactor()
    writer = LineWriter(proto_out)
    data_dir = args.data_dir or os.environ.get("JIURI_DATA_DIR") or str(
        Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "JiuriAIEdit")
    guardian = Guardian(args.parent_pid, data_dir, not args.no_legacy, writer, redactor)
    code = 1
    try:
        code = guardian.run()
    except Exception:
        log_stderr("guardian", "未处理异常:\n" + traceback.format_exc(), redactor)
        try:
            writer.write(event("EXIT", ok=False, exitCode=1,
                               error={"code": E_INTERNAL, "message": "guardian 异常",
                                      "detail": ""}))
        except ProtocolError:
            pass
        code = 1
    finally:
        try:
            proto_out.flush()
        except (OSError, ValueError):
            pass
        try:
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
    # daemon 线程可能还阻塞在 stdin 读上；直接退出，避免解释器 finalize 死锁
    os._exit(code)


if __name__ == "__main__":
    raise SystemExit(guardian_main())
