# -*- coding: utf-8 -*-
"""健康检查与鉴权。"""
from __future__ import annotations

import pytest


def test_window_readiness_skips_media_and_hypit_probes(api, monkeypatch):
    from jiuri import api as api_module
    from jiuri.version import APP_VERSION

    def slow_probe(*args, **kwargs):
        raise AssertionError("Window readiness must not run capability probes")

    monkeypatch.setattr(api_module, "tools_status", slow_probe)
    monkeypatch.setattr(api_module, "_hypit_capability", slow_probe)
    status, body, headers = api.get("/api/v1/ready")
    assert status == 200, body
    assert body["status"] == "ready"
    assert body["app"]["version"] == APP_VERSION
    assert headers["cache-control"] == "no-store"
    assert api.get("/api/v1/ready", token="")[0] == 401


def test_health_shape(api):
    status, body, headers = api.get("/api/v1/health")
    assert status == 200
    from jiuri.version import APP_VERSION as _V
    assert body["app"]["version"] == _V
    assert body["app"]["api_version"] == 1
    assert body["engine"]["ffmpeg_available"] is True
    assert body["engine"]["ffprobe_available"] is True
    assert body["capabilities"]["mix"]["available"] is True
    assert body["capabilities"]["replicate"]["available"] is True
    assert body["capabilities"]["agent_plan"]["available"] is True
    assert "local_rules" in body["capabilities"]["agent_plan"]["modes"]
    assert headers.get("cache-control") == "no-store"


def test_health_requires_token(api):
    status, body, _ = api.get("/api/v1/health", token="")
    assert status == 401
    assert body["error"]["code"] == "E_UNAUTHORIZED"


def test_health_rejects_wrong_token(api):
    status, body, _ = api.get("/api/v1/health", token="wrong-token")
    assert status == 401
    assert body["error"]["code"] == "E_UNAUTHORIZED"


def test_missing_ffmpeg_is_reported_not_faked(monkeypatch, tmp_path):
    """缺 FFmpeg 时健康接口必须说缺，任务必须失败，不能假装可用。"""
    from jiuri.engine import ffmpeg as ffmpeg_mod
    monkeypatch.setattr(ffmpeg_mod, "find_tools", lambda *_a, **_k: (None, None))
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    from jiuri.server import JiuriService
    from tests.backend.conftest import Api, mix_request

    svc = JiuriService(token="t")
    svc.start()
    try:
        client = Api(svc.base_url, svc.token)
        status, health, _ = client.get("/api/v1/health")
        assert status == 200
        assert health["status"] == "degraded"
        assert health["engine"]["ffmpeg_available"] is False
        assert health["capabilities"]["mix"]["available"] is False
        assert health["capabilities"]["mix"]["reason"]

        status, task, _ = client.create(mix_request(["asset_x"], tmp_path / "out"))
        assert status == 201
        snap = client.wait(task["task_id"], timeout=60)
        assert snap["state"] == "failed"
        assert snap["error"]["code"] == "E_FFMPEG_MISSING"
    finally:
        svc.stop()


def test_unknown_route_returns_404(api):
    status, body, _ = api.get("/api/v1/nope")
    assert status == 404


def test_settings_roundtrip_hides_api_key(api):
    status, body, _ = api.put("/api/v1/settings",
                              {"llm": {"api_key": "sk-secret", "model": "deepseek-chat"},
                               "theme": "light"})
    assert status == 200
    assert body["llm"]["api_key"] == ""
    assert body["llm"]["api_key_set"] is True
    assert body["theme"] == "light"
    status, body, _ = api.get("/api/v1/settings")
    assert body["llm"]["api_key_set"] is True
    assert body["llm"]["api_key"] == ""


def test_system_settings_save_while_legacy_is_starting(service, api, monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {"ready": False}))
    output = str(tmp_path / "outputs")
    status, body, _ = api.put("/api/v1/settings", {"output_dir": output, "theme": "light"})
    assert status == 200, body
    assert body["output_dir"] == output
    assert body["theme"] == "light"
    assert service.ctx.settings.output_dir() == output

