# -*- coding: utf-8 -*-
"""静态前端托管：正式构建优先、最小验证页兜底、bootstrap 注入、SPA 回退、路径越界防护。"""
from __future__ import annotations

from pathlib import Path

from tests.backend.conftest import Api


def _fake_dist(tmp_path, monkeypatch) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<!doctype html><html><head><title>正式前端</title></head>"
        "<body><div id=app></div><script src=\"/assets/app.js\"></script></body></html>",
        encoding="utf-8")
    (dist / "assets").mkdir()
    (dist / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    from jiuri import paths
    monkeypatch.setattr(paths, "frontend_dist", lambda: dist)
    return dist


def test_bootstrap_injected_for_dist(tmp_path, monkeypatch):
    _fake_dist(tmp_path, monkeypatch)
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    from jiuri.server import JiuriService
    svc = JiuriService(token="tok-static")
    svc.start()
    try:
        client = Api(svc.base_url, svc.token)
        status, body, headers = client.get("/")
        assert status == 200
        html = body.decode("utf-8") if isinstance(body, bytes) else body
        assert "window.__JIURI_BOOTSTRAP__" in html
        assert "tok-static" in html
        assert "apiBaseUrl: window.location.origin" in html
        assert "正式前端" in html
        assert headers["content-type"].startswith("text/html")

        status, js, _h = client.get("/assets/app.js")
        assert status == 200
        assert b"console.log" in (js if isinstance(js, bytes) else js.encode())

        # SPA 回退：未知前端路由回首页，API 未知路径仍是 404
        status, body, _h = client.get("/mix")
        assert status == 200
        assert b"__JIURI_BOOTSTRAP__" in (body if isinstance(body, bytes) else body.encode())
        status, payload, _h = client.get("/api/v1/unknown")
        assert status == 404
    finally:
        svc.stop()


def test_path_traversal_blocked(tmp_path, monkeypatch):
    _fake_dist(tmp_path, monkeypatch)
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data2"))
    from jiuri.server import JiuriService
    svc = JiuriService(token="tok-static2")
    svc.start()
    try:
        client = Api(svc.base_url, svc.token)
        status, body, _h = client.get("/..%2f..%2fconfig.json")
        assert status in (404, 400)
    finally:
        svc.stop()


def test_fallback_page_when_frontend_missing(tmp_path, monkeypatch):
    # 前端构建已合入时真实 dist 存在，这里显式模拟「dist 缺失」，验证兜底路径本身
    from jiuri import paths as paths_mod
    monkeypatch.setattr(paths_mod, "frontend_dist", lambda: tmp_path / "no-dist")
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data3"))
    from jiuri.server import JiuriService
    svc = JiuriService(token="tok-static3")
    svc.start()
    try:
        client = Api(svc.base_url, svc.token)
        status, body, _h = client.get("/")
        html = body.decode("utf-8") if isinstance(body, bytes) else body
        assert status == 200
        assert "启动链路验证页" in html
        assert '"frontendMode": "fallback"' in html or "frontendMode" in html
    finally:
        svc.stop()
