# -*- coding: utf-8 -*-
"""`bch_ai.normalize_endpoint` / `bch_ai.probe` 的契约测试。

对照 `docs/ai-probe-contract.md`：§4 地址规范化、§5 候选探测、§6 错误码、§9 门禁用例。
真实链路：`scripts/mock_openai_server.py` 本地假供应商（只监听 127.0.0.1，不碰外网）。
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT / "legacy" / "app" / "src", ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import bch_ai  # noqa: E402
from mock_openai_server import start_mock  # noqa: E402


# ------------------------------------------------ 夹具

@pytest.fixture(autouse=True)
def _isolate_store(monkeypatch, tmp_path):
    """隔离真实用户配置：`%APPDATA%\\批量剪辑助手\\语音参数.json` 里有真密钥与角色映射。

    全部用例只认本测试的替身；`profiles` 夹具可以再覆盖 `load_params`。
    """
    monkeypatch.setattr(bch_ai, "store_path", lambda: tmp_path / "语音参数.json")
    monkeypatch.setattr(bch_ai, "load_params", lambda: {})


@pytest.fixture()
def mock_provider():
    """按模式起多个假供应商，测试结束统一关停。"""
    servers = []

    def _start(mode: str = "ok_v1", **cfg):
        config = {"mode": mode, "quiet": True}
        config.update(cfg)
        server, port = start_mock(config)
        servers.append(server)
        return "http://127.0.0.1:%d" % port, server

    yield _start
    for server in servers:
        server.stop()


@pytest.fixture()
def empty_root_server():
    """站根 200 空体、`/v1` 正常：`E_EMPTY` 也要试下一条候选（契约 §5）。

    这条形态 mock 服务的 rules 表达不了（path_suffix 用 endswith，两条路径都会命中），
    所以这里用一个几十行的标准库小服务，仍然只监听 127.0.0.1。
    """

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            if self.path.rstrip("/").endswith("/v1/chat/completions"):
                body = json.dumps({"choices": [{"index": 0, "message": {
                    "role": "assistant", "content": "OK"}}]}).encode("utf-8")
            else:
                body = b""
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("x-request-id", "req_empty_root")
            self.end_headers()
            if body:
                self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d" % server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def profiles(monkeypatch):
    """把原引擎的档案存储替换成内存字典（不碰用户 %APPDATA%）。"""

    def _set(items: dict, roles: dict | None = None):
        state = {"ai_profiles": items}
        if roles:
            state["ai_roles"] = roles
        monkeypatch.setattr(bch_ai, "load_params", lambda: json.loads(json.dumps(state)))
        return state

    return _set


# ------------------------------------------------ §4 地址规范化

def test_normalize_v1_base_with_empty_api_path():
    """生产线活样本：存档 base 带 /v1 + api_path 为空（截图根因的正解）。

    期望：算出 `https://x.ailzd.com/v1/chat/completions`，不许再叠一层 /v1
    或 /chat/completions。
    """
    out = bch_ai.normalize_endpoint("https://x.ailzd.com/v1", "")
    assert out["error"] == ""
    assert out["base"] == "https://x.ailzd.com/v1"
    assert out["path"] == "/chat/completions"
    assert out["url"] == "https://x.ailzd.com/v1/chat/completions"
    assert out["candidates"] == ["https://x.ailzd.com/v1/chat/completions"]
    assert "/v1/v1/" not in out["url"]
    assert "/chat/completions/chat/completions" not in out["url"]


def test_normalize_root_base_adds_v1_candidate():
    out = bch_ai.normalize_endpoint("https://api.deepseek.com/")
    assert out["error"] == ""
    assert out["base"] == "https://api.deepseek.com"
    assert out["path"] == "/chat/completions"
    assert out["url"] == "https://api.deepseek.com/chat/completions"
    assert out["candidates"] == ["https://api.deepseek.com/chat/completions",
                                 "https://api.deepseek.com/v1/chat/completions"]


def test_normalize_full_endpoint_never_doubles_suffix():
    out = bch_ai.normalize_endpoint("https://x.ailzd.com/v1/chat/completions")
    assert out["url"] == "https://x.ailzd.com/v1/chat/completions"
    assert "/chat/completions/chat/completions" not in out["url"]
    # base 的 path 已以 /v1 结尾 → 不追加候选（契约 §4.7）
    assert out["candidates"] == ["https://x.ailzd.com/v1/chat/completions"]


def test_normalize_keeps_vendor_prefixes():
    dashscope = bch_ai.normalize_endpoint("https://dashscope.aliyuncs.com", "/compatible-mode/v1")
    assert dashscope["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert dashscope["candidates"] == [dashscope["url"]]

    glm = bch_ai.normalize_endpoint("https://open.bigmodel.cn/api/paas/v4")
    assert glm["url"] == "https://open.bigmodel.cn/api/paas/v4/chat/completions"
    assert glm["candidates"] == [glm["url"]]


def test_normalize_path_without_leading_slash():
    out = bch_ai.normalize_endpoint("https://a.example.com", "v1")
    assert out["path"] == "/v1/chat/completions"
    assert out["url"] == "https://a.example.com/v1/chat/completions"


def test_normalize_rejects_bad_base():
    for bad in ("ftp://a.example.com", "", "   ", "https://user:pw@a.example.com",
                "https://a.example.com?api_key=SECRET", "notaurl"):
        out = bch_ai.normalize_endpoint(bad)
        assert out["error"] == "E_BAD_URL", (bad, out)
        assert out["candidates"] == [], (bad, out)
        assert out["message"], bad


def test_normalize_candidates_are_same_origin_and_deduped():
    out = bch_ai.normalize_endpoint("http://127.0.0.1:9", "")
    assert len(out["candidates"]) == len(set(out["candidates"])) == 2
    assert all(c.startswith("http://127.0.0.1:9/") for c in out["candidates"])
    assert len(out["candidates"]) <= 3


def test_normalize_resolve_path_false_keeps_single_candidate():
    out = bch_ai.normalize_endpoint("https://api.deepseek.com", resolve_path=False)
    assert out["candidates"] == ["https://api.deepseek.com/chat/completions"]


# ------------------------------------------------ §9 门禁用例（真实请求 mock）

def test_probe_resolves_v1_when_root_is_404_html(mock_provider):
    base, server = mock_provider("ok_v1")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "mock-model",
                           "ai_key": "sk-mock-live"}, timeout=10)
    assert result["ok"] is True, result
    assert result["code"] == "ok"
    assert result["reply"] == "OK"
    assert result["http_status"] == 200
    assert result["request_url"] == base + "/v1/chat/completions"
    assert result["resolved_base_url"] == base + "/v1"
    assert result["content_type"] == "application/json"
    assert result["request_id"].startswith("req_mock_")
    assert result["attempts"][0]["http_status"] == 404
    assert result["attempts"][0]["verdict"] == "not_found"
    assert result["attempts"][-1]["url"] == base + "/v1/chat/completions"
    # 未探测的能力必须是 null，不是 false
    assert result["capabilities"] == {"chat": True, "json": None, "tools": None}
    assert server.state.paths_with_auth()  # 真带了 Authorization


def test_probe_root_path_ok_finishes_on_first_candidate(mock_provider):
    base, _ = mock_provider("ok_root")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
    assert result["ok"] and result["code"] == "ok"
    assert len(result["attempts"]) == 1
    assert result["resolved_base_url"] == base


def test_probe_full_endpoint_input_has_single_suffix(mock_provider):
    base, _ = mock_provider("ok_v1")
    result = bch_ai.probe({"ai_base_url": base + "/v1/chat/completions",
                           "ai_model": "m", "ai_key": "sk-mock"})
    assert result["ok"] is True, result
    assert result["request_url"] == base + "/v1/chat/completions"
    assert "/chat/completions/chat/completions" not in json.dumps(result)


def test_probe_html_200_is_non_json_with_content_type(mock_provider):
    base, _ = mock_provider("html_200")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
    assert result["ok"] is False
    assert result["code"] == "E_NON_JSON"
    assert "网页" in result["message"]
    assert "text/html" in result["message"]
    assert result["content_type"] == "text/html"
    assert result["http_status"] == 200
    assert result["attempts"][0]["verdict"] == "html"
    # 两条候选都是 HTML：没有「命中的规范化地址」，必须留空，
    # 否则前端会照着一个没验证过的 /v1 提示「已按 X 保存」。
    assert result["resolved_base_url"] == ""


def test_probe_failure_resolved_base_only_when_api_was_reached(mock_provider):
    """失败时 `resolved_base_url` 的两种含义（契约 §3，2026-10-27 细化）。

    * 服务回了 **API 层 JSON 错误**（401/403/404/429/5xx）→ 路径已确定，
      地址可用、凭据或权限不对 → 必须给出该地址，前端才能说「地址对，是密钥问题」；
    * 回的是 HTML / 空响应 → 什么都没确定 → 必须空串，绝不提示「已按 X 保存」。

    这条区分的由来：真实用户 `https://x.ailzd.com` 站根先返回 200 text/html
    （旧版就是在这里抛 JSONDecodeError），自动探到 `/v1` 后才拿到 401 JSON。
    如果把 401 也压成空串，用户就分不清「地址错了」还是「密钥废了」。
    """
    for mode in ("auth_401", "server_500", "notfound_404", "no_choices"):
        base, _ = mock_provider(mode)
        result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
        assert result["ok"] is False, (mode, result)
        assert result["resolved_base_url"] == base, (mode, result)
        assert result["request_url"], mode      # 最后试过的地址要留着复现
    for mode in ("html_200", "empty_200"):
        base, _ = mock_provider(mode)
        result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
        assert result["ok"] is False, (mode, result)
        assert result["resolved_base_url"] == "", (mode, result)


def test_probe_empty_root_still_tries_v1_candidate(empty_root_server):
    result = bch_ai.probe({"ai_base_url": empty_root_server, "ai_model": "m",
                           "ai_key": "sk-mock"}, timeout=10)
    assert result["ok"] is True, result
    assert [a["verdict"] for a in result["attempts"]] == ["empty", "ok"]
    assert result["resolved_base_url"] == empty_root_server + "/v1"


def test_probe_empty_200(mock_provider):
    base, _ = mock_provider("empty_200")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
    assert result["code"] == "E_EMPTY", result
    assert result["ok"] is False
    # 空体也属于「200 非 JSON」（契约 §5），两条候选都试：两个 empty 后才报 E_EMPTY
    assert [a["verdict"] for a in result["attempts"]] == ["empty", "empty"]


def test_probe_json_without_choices_is_shape(mock_provider):
    base, _ = mock_provider("no_choices")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
    assert result["code"] == "E_SHAPE", result
    assert result["ok"] is False
    assert "choices" in result["message"]
    assert len(result["attempts"]) == 1


@pytest.mark.parametrize("mode,code", [
    ("auth_401", "E_AUTH"),
    ("forbidden_403", "E_FORBIDDEN"),
    ("ratelimit_429", "E_RATE_LIMIT"),
    ("server_500", "E_SERVER"),
])
def test_probe_auth_and_server_errors_stop_immediately(mock_provider, mode, code):
    base, _ = mock_provider(mode)
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
    assert result["code"] == code, result
    assert result["ok"] is False
    # 401/403/429/5xx 不遍历候选（契约 §5），避免撞锁与无效计费
    assert len(result["attempts"]) == 1
    assert result["attempts"][0]["http_status"] in (401, 403, 429, 500)


def test_probe_all_candidates_404(mock_provider):
    base, _ = mock_provider("notfound_404")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
    assert result["code"] == "E_NOT_FOUND", result
    assert len(result["attempts"]) == 2
    assert all(a["http_status"] == 404 for a in result["attempts"])
    assert result["request_url"].endswith("/v1/chat/completions")


def test_probe_timeout(mock_provider):
    base, _ = mock_provider("slow_ok", delay=8)
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"},
                          timeout=5)
    assert result["code"] == "E_TIMEOUT", result
    assert result["ok"] is False
    assert result["latency_ms"] >= 4000


def test_probe_dns_failure_is_reported_not_swallowed(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
                 "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    result = bch_ai.probe({"ai_base_url": "http://no-such-host-for-probe.invalid",
                           "ai_model": "m", "ai_key": "sk-mock"}, timeout=5)
    assert result["ok"] is False
    assert result["code"] == "E_DNS", result
    assert result["message"]


def test_probe_without_base_or_profile_sends_nothing(mock_provider):
    base, server = mock_provider("ok_root")
    result = bch_ai.probe({}, timeout=5)
    assert result["code"] == "E_BAD_URL"
    assert result["ok"] is False
    assert server.state.snapshot() == []
    assert "没有发出任何请求" in result["message"]


def test_probe_bad_url_sends_nothing(mock_provider):
    base, server = mock_provider("ok_root")
    result = bch_ai.probe({"ai_base_url": "ftp://" + base.split("//", 1)[1],
                           "ai_model": "m", "ai_key": "sk-mock"})
    assert result["code"] == "E_BAD_URL", result
    assert server.state.snapshot() == []


def test_probe_profile_without_key_is_no_key(mock_provider, profiles):
    base, server = mock_provider("ok_root")
    profiles({"无钥档案": {"provider": "custom", "base_url": base, "model": "m", "key": ""}})
    result = bch_ai.probe({}, profile="无钥档案")
    assert result["code"] == "E_NO_KEY", result
    assert result["ok"] is False
    assert server.state.snapshot() == []


def test_probe_mask_is_not_a_key_and_profile_key_is_used(mock_provider, profiles):
    base, server = mock_provider("ok_root")
    profiles({"有钥档案": {"provider": "custom", "base_url": base,
                           "model": "mock-model", "key": "sk-stored-secret-123"}})
    result = bch_ai.probe({"ai_base_url": base, "ai_key": "***"}, profile="有钥档案")
    assert result["ok"] is True, result
    assert result["profile"] == "有钥档案"
    # 真发出去了密钥（服务端只看得到「带了 Authorization」）
    assert server.state.paths_with_auth()
    # 但返回值里绝不能出现密钥原文
    assert "sk-stored-secret-123" not in json.dumps(result)


def test_probe_attempts_are_reproducible(mock_provider):
    base, _ = mock_provider("ok_v1")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"})
    assert result["attempts"]
    for attempt in result["attempts"]:
        assert set(attempt) == {"url", "http_status", "content_type", "verdict"}
        assert isinstance(attempt["http_status"], int)
        assert isinstance(attempt["content_type"], str)
        assert attempt["verdict"]


def test_redact_url_drops_secret_query_but_keeps_the_rest():
    out = bch_ai._redact_url(
        "https://a.example.com/v1/chat/completions?api_key=SECRET&token=SECRET2"
        "&access_token=SECRET3&sig=SECRET4&trace=1&key=SECRET5")
    assert "SECRET" not in out
    assert out.endswith("?trace=1")


def test_probe_never_raises_on_garbage_override():
    """契约 §1：`probe()` 永不抛，适配层自己坏掉也要留结构化结果。"""
    result = bch_ai.probe("这不是字典")
    assert result["ok"] is False
    assert result["code"] == "E_SDK"
    assert result["message"]
    assert set(result) >= {"ok", "code", "message", "attempts", "capabilities"}


def test_probe_latency_and_fields_present(mock_provider):
    base, _ = mock_provider("ok_root")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "mock-model", "ai_key": "sk-mock"})
    expected = {"ok", "code", "message", "http_status", "request_url", "resolved_base_url",
                "content_type", "request_id", "latency_ms", "model", "profile", "reply",
                "attempts", "capabilities", "timeout_seconds"}
    assert expected <= set(result)
    assert result["model"] == "mock-model"
    assert isinstance(result["latency_ms"], int) and result["latency_ms"] >= 0
    assert result["timeout_seconds"] == 30


def test_probe_reports_clamped_timeout(mock_provider):
    """前端传 2s 会被钳到 5s，返回体必须如实回 5。"""
    base, _ = mock_provider("ok_root")
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"},
                          timeout=2)
    assert result["timeout_seconds"] == 5
    result = bch_ai.probe({"ai_base_url": base, "ai_model": "m", "ai_key": "sk-mock"},
                          timeout=999)
    assert result["timeout_seconds"] == 120
