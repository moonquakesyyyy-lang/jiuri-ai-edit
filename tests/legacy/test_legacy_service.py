# -*- coding: utf-8 -*-
"""原引擎兼容服务的接线测试（不是出片验收，出片见 scripts/legacy_acceptance.py）。

覆盖：包可用性 → supervisor 启动 → 握手/健康字段 → 21 模块与 handler 来源
→ 原 Web 静态资源 → 优雅退出与端口释放。

未 staging（仓库里没有 legacy/）时整体 skip：兼容运行时是构建产物，不入库。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "desktop"))

from legacy_supervisor import LegacySupervisor  # noqa: E402

import urllib.request  # noqa: E402
import json  # noqa: E402
import socket  # noqa: E402


def _http(url: str, timeout: float = 10.0, token: str = ""):
    request = urllib.request.Request(url, headers={"X-BCH-Token": token} if token else {})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


@pytest.fixture(scope="module")
def supervisor(tmp_path_factory):
    sup = LegacySupervisor(data_dir=tmp_path_factory.mktemp("legacy-data"),
                           log_dir=tmp_path_factory.mktemp("legacy-logs"),
                           ready_timeout=180.0)
    ok, reason = sup.availability()
    if not ok:
        pytest.skip("未 staging 原引擎兼容运行时：%s" % reason)
    sup.start()
    yield sup
    sup.stop()


def test_health_reports_legacy_engine(supervisor):
    code, body = _http(supervisor.base_url + "/api/compat/health", timeout=60, token=supervisor.token)
    assert code == 200
    assert body["engine_origin"] == "legacy"
    assert body["module_count"] == 21
    # 顶包检测：必须是随包运行时与随包 FFmpeg
    assert "legacy" in body["runtime_python"].lower()
    assert "legacy" in body["ffmpeg_dir"].lower()
    assert body["portable"]["package"] is True
    assert body["session_auth"] is True
    assert body["packaged_dependencies"]["hypit"]["self_contained"] is True


def test_original_api_no_longer_accepts_unsigned_reads(supervisor):
    import urllib.error
    with pytest.raises(urllib.error.HTTPError) as caught:
        _http(supervisor.base_url + "/api/modules")
    assert caught.value.code == 401


def test_inventory_handlers_come_from_legacy_modules(supervisor):
    code, body = _http(supervisor.base_url + "/api/compat/inventory", timeout=60, token=supervisor.token)
    assert code == 200
    assert body["module_count"] == 21
    origins = {m["id"]: m["handler_origin"] for m in body["modules"]}
    assert set(origins) >= {"split", "hunjian", "convert", "screenshot"}
    assert all(o.startswith("bch_") for o in origins.values()), origins
    # 高级混剪参数不得被裁剪
    assert any(m["id"] == "hunjian" and m["field_count"] >= 70 for m in body["modules"])
    # 额外 API 面
    paths = {r["path"] for r in body["routes"]}
    assert "/api/modules/{mid}/run" in paths
    assert "/api/agent/plan" in paths
    assert "/api/settings/ai" in paths
    assert "/api/skills" in paths


def test_legacy_web_workspace_is_served(supervisor):
    for path, kind in (("/", "html"), ("/static/app.js", "js")):
        with urllib.request.urlopen(supervisor.base_url + path, timeout=20) as resp:
            assert resp.status == 200
            body = resp.read()
            assert len(body) > 1000, path
            if kind == "html":
                assert b"/static/app.js" in body


def test_shutdown_releases_port():
    sup = LegacySupervisor(data_dir=ROOT / ".legacy-accept" / "data-test",
                           log_dir=ROOT / ".legacy-accept" / "logs-test")
    ok, reason = sup.availability()
    if not ok:
        pytest.skip("未 staging 原引擎兼容运行时：%s" % reason)
    sup.start()
    port = sup.port
    assert sup.stop() is True
    with pytest.raises(OSError):
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            raise OSError("端口仍可连接")
