# -*- coding: utf-8 -*-
"""P3：Electron 薄壳闸门（Host / Origin / 顶层文档凭据 / CSP nonce）。

用真实 JiuriService + 原始 http.client，避免测试客户端偷偷改写 Host。
"""
from __future__ import annotations

import http.client
import re

import pytest

SECRET = "b" * 64


def _get(port: int, path: str, headers: dict | None = None, host: str | None = None,
         method: str = "GET"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", host or f"127.0.0.1:{port}")
    for key, value in (headers or {}).items():
        conn.putheader(key, value)
    conn.endheaders()
    response = conn.getresponse()
    body = response.read()
    result = (response.status, {k.lower(): v for k, v in response.getheaders()}, body)
    conn.close()
    return result


@pytest.fixture()
def gated(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("JIURI_SHELL_GATE", "1")
    monkeypatch.setenv("JIURI_BOOTSTRAP_SECRET", SECRET)
    from jiuri.server import JiuriService
    svc = JiuriService(token="test-token")
    svc.start()
    yield svc
    svc.stop()


def _port(svc) -> int:
    return int(svc.base_url.rsplit(":", 1)[1])


def test_document_without_bootstrap_header_is_rejected(gated):
    status, headers, body = _get(_port(gated), "/")
    assert status == 403
    assert b"E_UNAUTHORIZED" in body
    assert "content-security-policy" not in headers


def test_document_with_wrong_bootstrap_header_is_rejected(gated):
    status, _headers, body = _get(_port(gated), "/", {"X-Jiuri-Bootstrap": "wrong"})
    assert status == 403
    assert b"E_UNAUTHORIZED" in body


def test_document_with_bootstrap_header_gets_csp_nonce(gated):
    status, headers, body = _get(_port(gated), "/", {"X-Jiuri-Bootstrap": SECRET})
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    csp = headers["content-security-policy"]
    match = re.search(r"'nonce-([A-Za-z0-9_-]+)'", csp)
    assert match, csp
    nonce = match.group(1)
    assert f'nonce="{nonce}"' in body.decode("utf-8")
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp


def test_nonce_is_per_response(gated):
    _s1, h1, _b1 = _get(_port(gated), "/", {"X-Jiuri-Bootstrap": SECRET})
    _s2, h2, _b2 = _get(_port(gated), "/", {"X-Jiuri-Bootstrap": SECRET})
    n1 = re.search(r"'nonce-([A-Za-z0-9_-]+)'", h1["content-security-policy"]).group(1)
    n2 = re.search(r"'nonce-([A-Za-z0-9_-]+)'", h2["content-security-policy"]).group(1)
    assert n1 != n2


def test_host_must_be_loopback(gated):
    port = _port(gated)
    status, _headers, body = _get(port, "/", {"X-Jiuri-Bootstrap": SECRET},
                                  host=f"evil.example:{port}")
    assert status == 403
    assert b"Host" in body


def test_origin_must_match(gated):
    port = _port(gated)
    status, _headers, _body = _get(port, "/", {
        "X-Jiuri-Bootstrap": SECRET, "Origin": "http://evil.example"})
    assert status == 403
    status_ok, _headers_ok, _body_ok = _get(port, "/", {
        "X-Jiuri-Bootstrap": SECRET, "Origin": f"http://127.0.0.1:{port}"})
    assert status_ok == 200


def test_api_uses_bearer_not_bootstrap_header(gated):
    port = _port(gated)
    status, _headers, _body = _get(port, "/api/v1/health")
    assert status == 401
    status_ok, _headers_ok, body_ok = _get(
        port, "/api/v1/health", {"Authorization": "Bearer test-token"})
    assert status_ok == 200
    assert b'"status"' in body_ok


def test_real_static_assets_are_not_gated(gated):
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    index = (root / "frontend" / "dist" / "index.html").read_text(encoding="utf-8")
    match = re.search(r'src="\./(assets/[^"]+\.js)"', index)
    if not match:
        pytest.skip("前端构建产物缺少入口脚本")
    status, headers, _body = _get(_port(gated), "/" + match.group(1))
    assert status == 200
    assert "javascript" in headers.get("content-type", "")


def test_missing_asset_falls_back_to_gated_html(gated):
    # 不存在的静态路径会走 SPA 回退返回 HTML（含 sessionToken），必须被闸门拦住
    status, _headers, _body = _get(_port(gated), "/assets/does-not-exist.js")
    assert status == 403


def test_spa_fallback_is_gated(gated):
    port = _port(gated)
    status, _headers, _body = _get(port, "/workbench")
    assert status == 403
    status_ok, headers_ok, body_ok = _get(port, "/workbench", {"X-Jiuri-Bootstrap": SECRET})
    assert status_ok == 200
    assert "content-security-policy" in headers_ok
    assert b"__JIURI_BOOTSTRAP__" in body_ok


def test_without_shell_gate_behaviour_is_unchanged(service):
    port = int(service.base_url.rsplit(":", 1)[1])
    status, headers, body = _get(port, "/")
    assert status == 200
    assert "content-security-policy" not in headers
    assert b"__JIURI_BOOTSTRAP__" in body


# ---------------------------------------------------------------- R3 精确 origin
def test_localhost_alias_host_is_rejected(gated):
    """localhost 别名不是本服务的真实 origin，必须拦。"""
    port = _port(gated)
    status, _headers, body = _get(port, "/", {"X-Jiuri-Bootstrap": SECRET},
                                  host=f"localhost:{port}")
    assert status == 403
    assert b"Host" in body


def test_wrong_port_host_is_rejected(gated):
    """Host 自带另一个端口不能换来放行（上一版就是按请求端口拼允许集合）。"""
    port = _port(gated)
    status, _headers, body = _get(port, "/", {"X-Jiuri-Bootstrap": SECRET},
                                  host=f"127.0.0.1:{port + 1}")
    assert status == 403
    assert b"Host" in body


def test_localhost_origin_is_rejected(gated):
    port = _port(gated)
    status, _headers, _body = _get(port, "/", {
        "X-Jiuri-Bootstrap": SECRET, "Origin": f"http://localhost:{port}"})
    assert status == 403


def test_null_origin_is_rejected(gated):
    port = _port(gated)
    status, _headers, _body = _get(port, "/", {
        "X-Jiuri-Bootstrap": SECRET, "Origin": "null"})
    assert status == 403


def test_options_with_foreign_origin_is_rejected(gated):
    port = _port(gated)
    status, _headers, _body = _get(port, "/api/v1/health", {
        "Origin": "http://evil.example",
        "Access-Control-Request-Method": "GET"}, method="OPTIONS")
    assert status == 403


def test_options_with_exact_origin_passes_gate(gated):
    port = _port(gated)
    status, _headers, _body = _get(port, "/api/v1/health", {
        "Origin": f"http://127.0.0.1:{port}",
        "Access-Control-Request-Method": "GET"}, method="OPTIONS")
    assert status != 403


def test_csp_frame_src_has_no_wildcard_port(gated):
    port = _port(gated)
    status, headers, _body = _get(port, "/", {"X-Jiuri-Bootstrap": SECRET})
    assert status == 200
    csp = headers["content-security-policy"]
    assert "frame-src 'self'" in csp
    assert "127.0.0.1:*" not in csp
    assert "localhost" not in csp


def test_csp_frame_src_uses_exact_legacy_origin(gated):
    """旧引擎就绪后，frame-src 只加它那一个精确 origin。"""
    port = _port(gated)

    class _FakeSupervisor:
        def __init__(self, base_url: str) -> None:
            self._base_url = base_url

        def info(self) -> dict:
            return {"baseUrl": self._base_url, "pid": 1, "moduleCount": 21}

    gated.ctx.legacy = _FakeSupervisor("http://127.0.0.1:45678")
    status, headers, body = _get(port, "/", {"X-Jiuri-Bootstrap": SECRET})
    assert status == 200
    csp = headers["content-security-policy"]
    assert "frame-src 'self' http://127.0.0.1:45678;" in csp
    assert b'"frameOrigins": ["http://127.0.0.1:45678"]' in body

    # 非 loopback / 非 http / 无端口的地址一律不进 CSP
    for bad in ("http://localhost:45678", "https://127.0.0.1:45678",
                "http://127.0.0.1", "http://evil.example:45678"):
        gated.ctx.legacy = _FakeSupervisor(bad)
        status_bad, headers_bad, _body_bad = _get(port, "/", {"X-Jiuri-Bootstrap": SECRET})
        assert status_bad == 200
        assert "frame-src 'self';" in headers_bad["content-security-policy"], bad


def test_bootstrap_frame_origins_empty_without_legacy(gated):
    port = _port(gated)
    status, _headers, body = _get(port, "/", {"X-Jiuri-Bootstrap": SECRET})
    assert status == 200
    assert b'"frameOrigins": []' in body
