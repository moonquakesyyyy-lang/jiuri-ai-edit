# -*- coding: utf-8 -*-
"""Electron 薄壳私有控制协议（main ↔ guardian ↔ worker）。

传输：UTF-8 单行 JSON，每行最大 64 KiB。stdout 只走协议，日志一律 stderr。

消息形状：
    请求  {"protocol":1,"id":"<str>","op":"<OP>","args":{...}}
    回应  {"protocol":1,"id":"<str>","ok":true,"result":{...}}
          {"protocol":1,"id":"<str>","ok":false,"error":{"code","message","detail"}}
    事件  {"protocol":1,"event":"READY"|"LEGACY"|"EXIT","...":...}

本模块只做类型/长度/状态机/并发 id 映射，不碰 HTTP、不碰业务。
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import threading
import time
from typing import Any, BinaryIO

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 64 * 1024
MAX_ID_CHARS = 128

# 错误码（回应里的 error.code，也是日志里的稳定标记）
E_PROTOCOL = "E_PROTOCOL"
E_AUTH = "E_AUTH"
E_STATE = "E_STATE"
E_UNKNOWN_OP = "E_UNKNOWN_OP"
E_TIMEOUT = "E_TIMEOUT"
E_INTERNAL = "E_INTERNAL"
E_JOB = "E_JOB"
E_START = "E_START"
E_STOPPING = "E_STOPPING"
E_PARENT = "E_PARENT"
E_EOF = "E_EOF"
E_EXIT = "E_EXIT"

# 握手专用 INIT 不属于握手后的业务 op（方案 §9 消歧）
OP_INIT = "INIT"
OP_START = "START"
OP_APP_INFO = "APP_INFO"
OP_LEGACY_INFO = "LEGACY_INFO"
OP_LEGACY_HEALTH = "LEGACY_HEALTH"
OP_LEGACY_INVENTORY = "LEGACY_INVENTORY"
OP_LEGACY_RESTART = "LEGACY_RESTART"
OP_STOP = "STOP"

OPS = frozenset({
    OP_INIT, OP_START, OP_APP_INFO, OP_LEGACY_INFO, OP_LEGACY_HEALTH,
    OP_LEGACY_INVENTORY, OP_LEGACY_RESTART, OP_STOP,
})

# 方法级超时（秒）：HEALTH/INFO 5s；INVENTORY/RESTART 95s；STOP 20s
OP_TIMEOUTS = {
    OP_INIT: 30.0,
    OP_START: 35.0,
    OP_APP_INFO: 5.0,
    OP_LEGACY_INFO: 5.0,
    OP_LEGACY_HEALTH: 5.0,
    OP_LEGACY_INVENTORY: 95.0,
    OP_LEGACY_RESTART: 95.0,
    OP_STOP: 20.0,
}

# 状态机：NEW → INITIALIZED → STARTING → READY → STOPPING → STOPPED/FAILED
STATE_NEW = "NEW"
STATE_INITIALIZED = "INITIALIZED"
STATE_STARTING = "STARTING"
STATE_READY = "READY"
STATE_STOPPING = "STOPPING"
STATE_STOPPED = "STOPPED"
STATE_FAILED = "FAILED"

_ALLOWED: dict[str, frozenset[str]] = {
    STATE_NEW: frozenset({OP_INIT}),
    STATE_INITIALIZED: frozenset({OP_START, OP_STOP}),
    STATE_STARTING: frozenset({OP_STOP}),
    STATE_READY: frozenset({OP_APP_INFO, OP_LEGACY_INFO, OP_LEGACY_HEALTH,
                            OP_LEGACY_INVENTORY, OP_LEGACY_RESTART, OP_STOP}),
    STATE_STOPPING: frozenset(),
    STATE_STOPPED: frozenset(),
    STATE_FAILED: frozenset(),
}

SENSITIVE_KEYS = frozenset({
    "secret", "controlsecret", "bootstrapsecret", "sessiontoken", "token",
    "authorization", "api_key", "apikey", "password",
})


class ProtocolError(Exception):
    """协议层错误：code 稳定可断言，message 可给用户看，detail 只进日志。"""

    def __init__(self, code: str, message: str, detail: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def as_error(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


def error_response(request_id: str, exc: ProtocolError) -> dict:
    return {"protocol": PROTOCOL_VERSION, "id": request_id, "ok": False,
            "error": exc.as_error()}


def ok_response(request_id: str, result: Any = None) -> dict:
    return {"protocol": PROTOCOL_VERSION, "id": request_id, "ok": True,
            "result": result if result is not None else {}}


def event(name: str, **fields: Any) -> dict:
    payload = {"protocol": PROTOCOL_VERSION, "event": name}
    payload.update(fields)
    return payload


def encode(message: dict) -> bytes:
    """序列化成一行；超过 64 KiB 直接拒绝，避免对端读半个 JSON。"""
    try:
        raw = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError(E_PROTOCOL, "消息无法序列化", repr(exc)) from exc
    if len(raw) > MAX_LINE_BYTES:
        raise ProtocolError(E_PROTOCOL, "消息超过 %d 字节上限" % MAX_LINE_BYTES,
                            "actual=%d" % len(raw))
    return raw + b"\n"


def _require_str(value: Any, name: str, limit: int = 4096) -> str:
    if not isinstance(value, str) or not value:
        raise ProtocolError(E_PROTOCOL, "%s 必须是非空字符串" % name)
    if len(value) > limit:
        raise ProtocolError(E_PROTOCOL, "%s 超长" % name, "len=%d" % len(value))
    return value


def decode_request(line: bytes) -> dict:
    """解析一行请求；任何结构问题都抛 ProtocolError（带稳定 code）。"""
    if len(line) > MAX_LINE_BYTES:
        raise ProtocolError(E_PROTOCOL, "请求行超过 %d 字节" % MAX_LINE_BYTES,
                            "actual=%d" % len(line))
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProtocolError(E_PROTOCOL, "请求不是合法 UTF-8", repr(exc)) from exc
    try:
        message = json.loads(text)
    except ValueError as exc:
        raise ProtocolError(E_PROTOCOL, "请求不是合法 JSON", repr(exc)) from exc
    if not isinstance(message, dict):
        raise ProtocolError(E_PROTOCOL, "请求必须是 JSON 对象")
    if message.get("protocol") != PROTOCOL_VERSION:
        raise ProtocolError(E_PROTOCOL, "protocol 版本不匹配",
                            "got=%r" % (message.get("protocol"),))
    request_id = _require_str(message.get("id"), "id", MAX_ID_CHARS)
    op = _require_str(message.get("op"), "op", 64)
    if op not in OPS:
        raise ProtocolError(E_UNKNOWN_OP, "未知 op: %s" % op)
    args = message.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ProtocolError(E_PROTOCOL, "args 必须是 JSON 对象")
    auth = message.get("auth", "")
    if auth is None:
        auth = ""
    if not isinstance(auth, str) or len(auth) > 512:
        raise ProtocolError(E_PROTOCOL, "auth 必须是字符串")
    return {"protocol": PROTOCOL_VERSION, "id": request_id, "op": op,
            "args": args, "auth": auth}


def decode_line(line: bytes) -> dict:
    """解析任意一行（请求/回应/事件），只做通用结构校验。"""
    if len(line) > MAX_LINE_BYTES:
        raise ProtocolError(E_PROTOCOL, "行超过 %d 字节" % MAX_LINE_BYTES)
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError(E_PROTOCOL, "行不是合法 UTF-8 JSON", repr(exc)) from exc
    if not isinstance(message, dict):
        raise ProtocolError(E_PROTOCOL, "行必须是 JSON 对象")
    if message.get("protocol") != PROTOCOL_VERSION:
        raise ProtocolError(E_PROTOCOL, "protocol 版本不匹配")
    return message


def _peek_id(line: bytes) -> str:
    """破损/非法请求也尽量回一个 id，方便对端清理 pending。"""
    try:
        obj = json.loads(line.decode("utf-8", "replace"))
    except (UnicodeDecodeError, ValueError):
        return ""
    if isinstance(obj, dict) and isinstance(obj.get("id"), str):
        return obj["id"][:MAX_ID_CHARS]
    return ""


def peek_id(line: bytes) -> str:
    return _peek_id(line)


class StateMachine:
    """每个进程一份：只允许合同里的状态迁移，越级一律 E_STATE。"""

    def __init__(self) -> None:
        self._state = STATE_NEW
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def check(self, op: str) -> None:
        with self._lock:
            state = self._state
        if op not in _ALLOWED.get(state, frozenset()):
            raise ProtocolError(E_STATE, "当前状态 %s 不接受 %s" % (state, op),
                                "state=%s op=%s" % (state, op))

    def to(self, state: str) -> None:
        with self._lock:
            self._state = state

    def transition(self, expected: str, state: str) -> None:
        with self._lock:
            if self._state != expected:
                raise ProtocolError(E_STATE, "状态迁移失败：期望 %s 实际 %s"
                                    % (expected, self._state))
            self._state = state


def constant_time_equals(left: str, right: str) -> bool:
    """常量时间比较；长度不同也走 compare_digest，避免早退泄露长度。"""
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return secrets.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
    except (TypeError, ValueError):
        return False


def new_secret(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def new_request_id(prefix: str = "r") -> str:
    return "%s-%s" % (prefix, secrets.token_hex(8))


class LineReader:
    """按行读取，硬上限 64 KiB；EOF 返回 None，超长抛 E_PROTOCOL。"""

    def __init__(self, stream: BinaryIO, max_bytes: int = MAX_LINE_BYTES):
        self.stream = stream
        self.max_bytes = max_bytes

    def read_line(self) -> bytes | None:
        try:
            line = self.stream.readline(self.max_bytes + 2)
        except (OSError, ValueError) as exc:
            raise ProtocolError(E_EOF, "读取控制管道失败", repr(exc)) from exc
        if not line:
            return None
        if not line.endswith(b"\n"):
            if len(line) > self.max_bytes:
                # 把这一行剩余部分排空（有界），否则下一行会从半个 JSON 开始
                drained = 0
                while drained < 1024 * 1024:
                    chunk = self.stream.readline(self.max_bytes + 2)
                    if not chunk:
                        break
                    drained += len(chunk)
                    if chunk.endswith(b"\n"):
                        break
                raise ProtocolError(E_PROTOCOL, "控制行超过 %d 字节" % self.max_bytes,
                                    "actual>=%d" % len(line))
            # 对端关闭前留下半行：当作破损 JSON 交给上层报错
            return line
        return line[:-1] if line.endswith(b"\r\n") else line[:-1]


class LineWriter:
    """线程安全写一行并 flush；管道断开转成 ProtocolError。"""

    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self._lock = threading.Lock()

    def write(self, message: dict) -> None:
        self.write_raw(encode(message))

    def write_raw(self, data: bytes) -> None:
        with self._lock:
            try:
                self.stream.write(data)
                self.stream.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise ProtocolError(E_EOF, "控制管道已关闭", repr(exc)) from exc


class RequestTracker:
    """并发 id 映射：晚到回应不得匹配下一请求。"""

    def __init__(self) -> None:
        self._pending: dict[str, queue.Queue] = {}
        self._lock = threading.Lock()

    def register(self, request_id: str) -> queue.Queue:
        box: queue.Queue = queue.Queue(maxsize=1)
        with self._lock:
            if request_id in self._pending:
                raise ProtocolError(E_PROTOCOL, "重复 id: %s" % request_id)
            self._pending[request_id] = box
        return box

    def deliver(self, message: dict) -> bool:
        request_id = message.get("id")
        if not isinstance(request_id, str):
            return False
        with self._lock:
            box = self._pending.pop(request_id, None)
        if box is None:
            return False
        try:
            box.put_nowait(message)
        except queue.Full:
            return False
        return True

    def discard(self, request_id: str) -> None:
        with self._lock:
            self._pending.pop(request_id, None)

    def fail_all(self, exc: ProtocolError) -> list[str]:
        with self._lock:
            ids = list(self._pending)
            boxes = [self._pending.pop(i) for i in ids]
        for box in boxes:
            try:
                box.put_nowait({"protocol": PROTOCOL_VERSION, "id": "", "ok": False,
                                "error": exc.as_error()})
            except queue.Full:
                pass
        return ids

    def wait(self, request_id: str, box: queue.Queue, timeout: float) -> dict:
        try:
            message = box.get(timeout=timeout)
        except queue.Empty:
            self.discard(request_id)
            raise ProtocolError(E_TIMEOUT, "请求超时: %s" % request_id,
                                "timeout=%.1fs" % timeout)
        if message.get("id") == "":
            raise ProtocolError(message["error"]["code"], message["error"]["message"],
                                message["error"].get("detail", ""))
        return message


class Redactor:
    """把已登记的敏感串从日志里替换掉；宁可多替换，不漏。"""

    MASK = "***"

    def __init__(self) -> None:
        self._secrets: list[str] = []
        self._lock = threading.Lock()

    def add(self, value: str) -> None:
        if not value or len(value) < 6:
            return
        with self._lock:
            if value not in self._secrets:
                self._secrets.append(value)
                self._secrets.sort(key=len, reverse=True)

    def text(self, value: str) -> str:
        out = value
        with self._lock:
            secrets_copy = list(self._secrets)
        for secret in secrets_copy:
            out = out.replace(secret, self.MASK)
        return out

    def obj(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {k: (self.MASK if str(k).lower() in SENSITIVE_KEYS else self.obj(v))
                    for k, v in value.items()}
        if isinstance(value, list):
            return [self.obj(v) for v in value]
        if isinstance(value, str):
            return self.text(value)
        return value


def log_stderr(prefix: str, message: str, redactor: Redactor | None = None) -> None:
    """日志只写 stderr；stdout 留给协议。"""
    text = redactor.text(message) if redactor else message
    try:
        sys_stderr = os.fdopen(os.dup(2), "w", encoding="utf-8", buffering=1)
        sys_stderr.write("[%s] %s\n" % (prefix, text))
        sys_stderr.close()
    except OSError:
        pass


def now() -> float:
    return time.monotonic()
