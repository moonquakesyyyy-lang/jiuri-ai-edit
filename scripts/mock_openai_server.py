#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mock_openai_server.py —— 本地 OpenAI 兼容假供应商（门禁/单测专用，仅标准库）。

用途
----
给 `docs/ai-probe-contract.md` §9 的门禁用例提供可控上游，不依赖外网、不花真钱。
覆盖：正常 /v1、根路径正常、只有 /v1 可用（根 404 HTML）、200 HTML、200 空体、
401 / 403 / 404 / 429 / 500 / 慢响应 / 合法 JSON 但缺 choices。

两种用法
--------
命令行（会打印 `MOCK_READY {"port": N}` 到 stdout，父进程据此拿端口）：

    python scripts/mock_openai_server.py --mode v1_only
    python scripts/mock_openai_server.py --mode slow --delay 8

库（pytest 里）：

    from mock_openai_server import start_mock
    server, port = start_mock({"mode": "v1_only"})
    try:
        base = f"http://127.0.0.1:{port}"
        ...
    finally:
        server.stop()
    print(server.state.requests)      # 每个请求的 path / 是否带 Authorization

要点
----
* 绑定 127.0.0.1 + 端口 0（随机空闲端口），绝不对外监听。
* 每个响应都带 `x-request-id`。
* 只记录 Authorization **是否存在**（及其长度/方案），**绝不保存密钥原文**——
  这样"密钥没泄露到别的域"的断言可以只看布尔值，日志里也不可能出现密钥。
* `GET /__mock/requests` 返回已记录请求（JSON）；`/__mock/reset` 清空记录。
* 慢响应在 handler 线程内 sleep（ThreadingHTTPServer，不阻塞其它请求）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

DEFAULT_REPLY = "OK"
DEFAULT_MODEL = "mock-model"
HTML_404 = (
    "<!doctype html><html><head><title>404 Not Found</title></head>"
    "<body><h1>404 Not Found</h1><p>nginx</p></body></html>"
)

# 契约 §9 用例 → 模式名
MODES = (
    "ok_v1",        # 1  只有 /v1/chat/completions 正常（根 404 HTML）
    "ok_root",      # 2  根路径 /chat/completions 与 /v1 都正常
    "v1_only",      # 3  = ok_v1 的显式别名（只有 /v1 可用，其余一律 404 HTML）
    "html_200",     # 4  任意路径 200 但 Content-Type: text/html
    "empty_200",    # 5  200 空体
    "auth_401",     # 6  401 invalid api key
    "forbidden_403",  # 7 403
    "notfound_404",   # 8 404 全路径
    "ratelimit_429",  # 9 429 + Retry-After
    "server_500",     # 10 500
    "slow_ok",        # 11 延迟后正常（默认 8s，超时用）
    "no_choices",     # 12 合法 JSON 但缺 choices
)

MODE_ALIASES = {
    "ok": "ok_v1", "normal": "ok_v1", "v1": "ok_v1", "ok_v1": "ok_v1",
    "root": "ok_root", "ok_root": "ok_root", "ok_both": "ok_root", "both": "ok_root",
    "v1_only": "v1_only", "only_v1": "v1_only",
    "html": "html_200", "html_200": "html_200", "non_json": "html_200",
    "ok_html": "html_200", "200_html": "html_200",
    "empty": "empty_200", "empty_200": "empty_200", "ok_empty": "empty_200",
    "no_choices": "no_choices", "shape": "no_choices", "bad_shape": "no_choices",
    "401": "auth_401", "auth": "auth_401", "auth_401": "auth_401", "unauthorized": "auth_401",
    "403": "forbidden_403", "forbidden_403": "forbidden_403", "forbidden": "forbidden_403",
    "404": "notfound_404", "notfound_404": "notfound_404", "notfound": "notfound_404",
    "429": "ratelimit_429", "ratelimit_429": "ratelimit_429", "ratelimit": "ratelimit_429",
    "500": "server_500", "server_500": "server_500", "error": "server_500", "server_error": "server_500",
    "slow": "slow_ok", "slow_ok": "slow_ok", "timeout": "slow_ok",
}


def chat_payload(model: str = DEFAULT_MODEL, reply: str = DEFAULT_REPLY) -> dict:
    """标准 chat.completion 响应体（含 choices[0].message.content）。"""
    return {
        "id": "chatcmpl-mock-" + uuid.uuid4().hex[:12],
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": reply},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10},
    }


def no_choices_payload(model: str = DEFAULT_MODEL) -> dict:
    """合法 JSON、结构不符（缺 choices）——对应 E_SHAPE。"""
    return {
        "id": "chatcmpl-mock-" + uuid.uuid4().hex[:12],
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
    }


def error_payload(message: str, err_type: str = "invalid_request_error", code: str | None = None) -> dict:
    err: dict = {"message": message, "type": err_type}
    if code:
        err["code"] = code
    return {"error": err}


def _normalize_mode(mode: str | None) -> str:
    key = (mode or "ok_v1").strip().lower()
    resolved = MODE_ALIASES.get(key)
    if resolved is None:
        raise SystemExit(
            "未知 mock 模式: %r\n可用模式: %s" % (mode, ", ".join(MODES))
        )
    return resolved


def _is_chat_path(path: str) -> bool:
    p = path.rstrip("/") or "/"
    return p == "/chat/completions" or p.endswith("/chat/completions")


def _is_v1_chat_path(path: str) -> bool:
    """含供应商前缀也算：/v1/chat/completions、/compatible-mode/v1/chat/completions。"""
    p = path.rstrip("/") or "/"
    return p.endswith("/v1/chat/completions")


class MockState:
    """记录每个到达的请求。**不保存 Authorization 原文**。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests: list[dict] = []
        self.started_at = time.time()

    def record(self, entry: dict) -> None:
        with self._lock:
            self.requests.append(entry)

    def reset(self) -> None:
        with self._lock:
            self.requests.clear()

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.requests)

    def paths_with_auth(self) -> list[str]:
        return [r["path"] for r in self.snapshot() if r.get("authorization_present")]

    def paths_without_auth(self) -> list[str]:
        return [r["path"] for r in self.snapshot() if not r.get("authorization_present")]


class _Spec:
    """一次响应的规格。"""

    __slots__ = ("status", "content_type", "body", "delay", "extra_headers")

    def __init__(self, status: int, content_type: str, body: bytes,
                 delay: float = 0.0, extra_headers: dict | None = None) -> None:
        self.status = status
        self.content_type = content_type
        self.body = body
        self.delay = delay
        self.extra_headers = extra_headers or {}

    @classmethod
    def json(cls, payload: object, status: int = 200, delay: float = 0.0,
             extra_headers: dict | None = None) -> "_Spec":
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return cls(status, "application/json", raw, delay, extra_headers)

    @classmethod
    def html(cls, html: str, status: int = 200, delay: float = 0.0) -> "_Spec":
        return cls(status, "text/html; charset=utf-8", html.encode("utf-8"), delay)

    @classmethod
    def empty(cls, status: int = 200, content_type: str = "application/json") -> "_Spec":
        return cls(status, content_type, b"", 0.0)

    @classmethod
    def raw(cls, raw: str, status: int, content_type: str) -> "_Spec":
        return cls(status, content_type, raw.encode("utf-8"), 0.0)


class MockConfig:
    """mock 的可编程配置。

    mode:        见 MODES（契约 §9 用例）
    delay:       slow_ok 模式的延迟秒数（默认 8.0），其余模式默认 0
    reply:       正常响应里 choices[0].message.content 的值
    model:       响应体 model 字段
    rules:       可选覆写列表 [{"path_suffix": "/chat/completions", "status": 200,
                 "content_type": "application/json", "body": {...}}]，先于 mode 命中
    quiet:       命令行模式下抑制每请求一行 stderr 日志
    """

    def __init__(self, config: dict | None = None) -> None:
        cfg = dict(config or {})
        self.mode = _normalize_mode(cfg.get("mode"))
        self.delay = float(cfg.get("delay", 8.0 if self.mode == "slow_ok" else 0.0))
        self.reply = str(cfg.get("reply", DEFAULT_REPLY))
        self.model = str(cfg.get("model", DEFAULT_MODEL))
        self.rules: list[dict] = list(cfg.get("rules") or [])
        self.quiet = bool(cfg.get("quiet", False))
        retry_after = cfg.get("retry_after", 7)
        self.retry_after = int(retry_after)


class MockHandler(BaseHTTPRequestHandler):
    server_version = "MockOpenAI/1.0"
    protocol_version = "HTTP/1.1"

    # ---- 基础设施 -------------------------------------------------
    @property
    def cfg(self) -> MockConfig:
        return self.server.cfg  # type: ignore[attr-defined]

    @property
    def state(self) -> MockState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:  # 静音默认 stderr 访问日志
        if not self.cfg.quiet:
            sys.stderr.write("[mock] " + (fmt % args) + "\n")

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    def _record(self, path: str, query: str, body: bytes) -> None:
        auth = self.headers.get("Authorization") or ""
        scheme = auth.split(" ", 1)[0] if auth else ""
        entry = {
            "ts": round(time.time(), 3),
            "method": self.command,
            "path": path,
            "query_keys": sorted(parse_qs(query, keep_blank_values=True).keys()),
            "authorization_present": bool(auth),
            "authorization_scheme": scheme,
            "authorization_len": len(auth),
            "content_type": self.headers.get("Content-Type") or "",
            "user_agent": self.headers.get("User-Agent") or "",
            "body_bytes": len(body),
            "request_id": getattr(self, "_rid", ""),
        }
        self.state.record(entry)

    def _send(self, spec: _Spec) -> None:
        if spec.delay > 0:
            time.sleep(spec.delay)
        rid = "req_mock_" + uuid.uuid4().hex[:16]
        self.send_response(spec.status)
        self.send_header("Content-Type", spec.content_type)
        self.send_header("Content-Length", str(len(spec.body)))
        self.send_header("x-request-id", rid)
        for key, val in spec.extra_headers.items():
            self.send_header(key, str(val))
        self.end_headers()
        if spec.body and self.command != "HEAD":
            self.wfile.write(spec.body)
        self.wfile.flush()

    # ---- 规格决策 -------------------------------------------------
    def _rule_spec(self, path: str) -> _Spec | None:
        for rule in self.cfg.rules:
            suffix = str(rule.get("path_suffix") or rule.get("path") or "")
            if suffix and not (path == suffix or path.endswith(suffix)):
                continue
            ctype = str(rule.get("content_type") or "application/json")
            status = int(rule.get("status", 200))
            body = rule.get("body")
            if body is None:
                return _Spec.empty(status, ctype)
            if isinstance(body, (dict, list)):
                return _Spec.json(body, status=status)
            return _Spec.raw(str(body), status, ctype)
        return None

    def _mode_spec(self, path: str) -> _Spec:
        mode = self.cfg.mode
        delay = self.cfg.delay
        if mode == "slow_ok":
            if _is_chat_path(path):
                return _Spec.json(chat_payload(self.cfg.model, self.cfg.reply), delay=delay)
            return _Spec.html(HTML_404, status=404, delay=delay)
        if mode in ("ok_v1", "v1_only"):
            if _is_v1_chat_path(path):
                return _Spec.json(chat_payload(self.cfg.model, self.cfg.reply))
            return _Spec.html(HTML_404, status=404)
        if mode == "ok_root":
            if _is_chat_path(path):
                return _Spec.json(chat_payload(self.cfg.model, self.cfg.reply))
            return _Spec.html(HTML_404, status=404)
        if mode == "html_200":
            return _Spec.html(
                "<!doctype html><html><body><h1>Welcome to nginx!</h1>"
                "<p>If you see this page, the web server is successfully installed.</p>"
                "</body></html>"
            )
        if mode == "empty_200":
            return _Spec.empty(200, "application/json")
        if mode == "no_choices":
            return _Spec.json(no_choices_payload(self.cfg.model))
        if mode == "auth_401":
            return _Spec.json(
                error_payload("invalid api key", "invalid_request_error", "invalid_api_key"),
                status=401,
            )
        if mode == "forbidden_403":
            return _Spec.json(
                error_payload("permission denied for this model", "permission_error", "forbidden"),
                status=403,
            )
        if mode == "notfound_404":
            return _Spec.json(
                error_payload("not found", "invalid_request_error", "not_found"), status=404
            )
        if mode == "ratelimit_429":
            return _Spec.json(
                error_payload("rate limit exceeded", "rate_limit_error", "rate_limit_exceeded"),
                status=429,
                extra_headers={"Retry-After": self.cfg.retry_after},
            )
        if mode == "server_500":
            return _Spec.json(
                error_payload("internal server error", "server_error", "internal_error"),
                status=500,
            )
        # 兜底：正常
        return _Spec.json(chat_payload(self.cfg.model, self.cfg.reply))

    # ---- HTTP 方法 ------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path = parts.path
        if path.rstrip("/") == "/__mock/requests":
            self._send(_Spec.json({"requests": self.state.snapshot()}))
            return
        if path.rstrip("/") == "/__mock/reset":
            self.state.reset()
            self._send(_Spec.json({"reset": True}))
            return
        if path.rstrip("/") in ("/__mock/health", "/health"):
            self._send(_Spec.json({"ok": True, "mode": self.cfg.mode}))
            return
        self._handle(parts)

    def do_POST(self) -> None:  # noqa: N802
        self._handle(urlsplit(self.path))

    def do_PUT(self) -> None:  # noqa: N802
        self._handle(urlsplit(self.path))

    def _handle(self, parts) -> None:
        body = self._read_body()
        self._record(parts.path, parts.query, body)
        rule = self._rule_spec(parts.path.rstrip("/") or "/")
        self._send(rule if rule is not None else self._mode_spec(parts.path.rstrip("/") or "/"))


class MockServer(ThreadingHTTPServer):
    """带 state/cfg 的 ThreadingHTTPServer。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, cfg: MockConfig) -> None:
        self.cfg = cfg
        self.state = MockState()
        super().__init__(address, MockHandler)

    # ---- 便捷属性 -------------------------------------------------
    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self.port

    # ---- 生命周期 -------------------------------------------------
    def start_async(self) -> "MockServer":
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="mock-openai", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        try:
            self.shutdown()
        except Exception:
            pass
        try:
            self.server_close()
        finally:
            thread = getattr(self, "_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(timeout=2.0)


def build_mock(config: dict | None = None, host: str = "127.0.0.1",
               port: int = 0) -> MockServer:
    """构造（未启动线程的）server。端口 0 → 随机空闲端口。"""
    cfg = config if isinstance(config, MockConfig) else MockConfig(config)
    return MockServer((host, port), cfg)


def start_mock(config: dict | None = None, host: str = "127.0.0.1",
               port: int = 0) -> tuple[MockServer, int]:
    """启动后台 mock 服务，返回 `(server, port)`。用完必须 `server.stop()`。

    记录：`server.state.requests`（含 authorization_present，无密钥原文）。
    """
    server = build_mock(config, host=host, port=port).start_async()
    return server, server.port


# ---- CLI ---------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="本地 OpenAI 兼容假供应商（门禁用）")
    ap.add_argument("--mode", default=os.environ.get("MOCK_MODE", "ok_v1"),
                    help="模式，见 MODES；默认 ok_v1（%s）" % ", ".join(MODES))
    ap.add_argument("--delay", type=float, default=None, help="slow_ok 的延迟秒数（默认 8）")
    ap.add_argument("--reply", default=os.environ.get("MOCK_REPLY", DEFAULT_REPLY))
    ap.add_argument("--model", default=os.environ.get("MOCK_MODEL", DEFAULT_MODEL))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MOCK_PORT", "0")),
                    help="0 = 随机空闲端口（默认）")
    ap.add_argument("--host", default="127.0.0.1", help="默认 127.0.0.1，不要对外监听")
    ap.add_argument("--config", default=None, help="JSON 配置文件路径（与命令行参数合并，命令行优先）")
    ap.add_argument("--record-file", default=None, help="退出时把请求记录写到该 JSON 文件")
    ap.add_argument("--quiet", action="store_true", help="不打印每请求日志")
    args = ap.parse_args(argv)

    cfg: dict = {}
    if args.config:
        cfg.update(json.loads(Path(args.config).read_text(encoding="utf-8")))
    cfg["mode"] = args.mode
    if args.delay is not None:
        cfg["delay"] = args.delay
    cfg["reply"] = args.reply
    cfg["model"] = args.model
    cfg["quiet"] = args.quiet or bool(cfg.get("quiet"))

    server = build_mock(cfg, host=args.host, port=args.port)
    server.start_async()
    print("MOCK_READY " + json.dumps({
        "port": server.port,
        "host": args.host,
        "base_url": server.url,
        "mode": server.cfg.mode,
    }, ensure_ascii=False), flush=True)

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[mock] 收到中断，退出", file=sys.stderr)
    finally:
        if args.record_file:
            Path(args.record_file).write_text(
                json.dumps({"requests": server.state.snapshot()}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
