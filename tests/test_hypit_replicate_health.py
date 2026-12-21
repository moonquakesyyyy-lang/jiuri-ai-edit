"""`hypit_replicate` 的对外接线：health 能力项 + TaskManager 适配器注入。

两块都属于「接线」，逻辑很薄但接错就是线上空白：
- `/api/v1/health` 的 `capabilities.hypit_replicate` 复用 `hypit_health.summary()`
  （Lead 的 P1 自检，不重复探测），且任何自检异常都不得把 health 打成 500；
- `TaskManager` 必须在 `create_app` 里拿到同一份网关，否则适配器永远没有 HTTP 出口。
"""
from __future__ import annotations

import pytest

from jiuri import api, errors, hypit_health
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.engine import hypit as hypit_engine
from jiuri.tasks.manager import TaskManager


def _patch_summary(monkeypatch, value) -> dict:
    def fake_summary():
        if isinstance(value, BaseException):
            raise value
        return value

    monkeypatch.setattr(hypit_health, "summary", fake_summary)
    return api._hypit_capability()


# ---------------------------------------------------------------- health 能力项
def test_capability_available_when_selfcheck_ready(monkeypatch) -> None:
    capability = _patch_summary(monkeypatch, {
        "ready": True, "code": None, "message": "Hypit 本地渲染环境就绪",
        "checks": 5, "failed": []})
    assert capability["available"] is True
    assert capability["reason"] == ""
    assert capability["failed"] == []


def test_capability_reports_failed_checks(monkeypatch) -> None:
    capability = _patch_summary(monkeypatch, {
        "ready": False, "code": errors.E_HYPIT_BROWSER_ACL,
        "message": "Chrome 所在的目录被标记为「Low 完整性级别」",
        "checks": 5, "failed": ["browser-integrity"]})
    assert capability["available"] is False
    assert "完整性级别" in capability["reason"]
    assert capability["code"] == errors.E_HYPIT_BROWSER_ACL
    assert capability["failed"] == ["browser-integrity"]


def test_capability_degrades_when_selfcheck_raises(monkeypatch) -> None:
    capability = _patch_summary(monkeypatch, RuntimeError("icacls 挂了"))
    assert capability["available"] is False
    assert "icacls 挂了" in capability["reason"]


def test_capability_degrades_on_non_dict_reply(monkeypatch) -> None:
    capability = _patch_summary(monkeypatch, ["not", "a", "dict"])
    assert capability["available"] is False
    assert capability["reason"]


def test_capability_tolerates_missing_message(monkeypatch) -> None:
    capability = _patch_summary(monkeypatch, {"ready": False})
    assert capability["available"] is False
    assert capability["reason"]


# ---------------------------------------------------------------- TaskManager
@pytest.fixture()
def manager(tmp_path):
    db = Database(tmp_path / "tasks.db")
    settings = Settings(tmp_path / "config.json")
    store = AssetStore(db, settings)
    instance = TaskManager(db, settings, store, event_buffer=16)
    yield instance
    db.close()


def test_manager_registers_hypit_adapter(manager) -> None:
    assert "hypit_replicate" in manager._adapters
    assert "mix" in manager._adapters and "replicate" in manager._adapters


def test_manager_forwards_attached_gateway_and_settings(manager, monkeypatch) -> None:
    seen: dict = {}

    def fake_run(ctx, request, settings_arg=None, gateway=None):
        seen.update(ctx=ctx, request=request, settings=settings_arg, gateway=gateway)
        return {"output_files": []}

    monkeypatch.setattr(hypit_engine, "run_hypit_replicate", fake_run)
    gateway = object()
    manager.attach_gateway(gateway)
    result = manager._adapters["hypit_replicate"]("ctx-placeholder",
                                                  {"type": "hypit_replicate"})
    assert result == {"output_files": []}
    assert seen["gateway"] is gateway
    assert seen["settings"] is manager.settings
    assert seen["ctx"] == "ctx-placeholder"


def test_manager_accepts_gateway_in_constructor(tmp_path) -> None:
    db = Database(tmp_path / "tasks2.db")
    settings = Settings(tmp_path / "config2.json")
    store = AssetStore(db, settings)
    gateway = object()
    instance = TaskManager(db, settings, store, event_buffer=16, gateway=gateway)
    assert instance._gateway is gateway
    db.close()


def test_hypit_error_codes_have_chinese_messages() -> None:
    for code in (errors.E_HYPIT_RUNTIME_MISSING, errors.E_HYPIT_BROWSER_ACL,
                 errors.E_HYPIT_DISABLED, errors.E_HYPIT_DRAFT_INVALID,
                 errors.E_HYPIT_PREFLIGHT, errors.E_HYPIT_SUBMIT,
                 errors.E_HYPIT_OBSERVE, errors.E_HYPIT_SYNC,
                 errors.E_HYPIT_ARTIFACT):
        assert code in errors.MESSAGES
        assert "Hypit" in errors.MESSAGES[code]
