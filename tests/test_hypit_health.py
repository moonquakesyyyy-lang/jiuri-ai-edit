"""Hypit 运行环境自检（`jiuri.hypit_health`）的单测。

判据来自 2026-11-02 的对照实验：**Low 完整性级别**才是 Chrome 崩 `0x80000003` 的原因，
DACL 上的 `Everyone DENY(DeleteSubdirectoriesAndFiles)` 实测无害、只作提示。
这里把这条判据钉死，避免以后有人按任务书 0.1 的老归因把 deny 改回致命项。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuri import errors, hypit_health


def test_external_legacy_wins_over_pyinstaller_internal(tmp_path, monkeypatch):
    external = tmp_path / 'legacy'
    internal = tmp_path / '_internal' / 'legacy'
    external.mkdir()
    monkeypatch.setattr(hypit_health.paths, 'app_root', lambda: tmp_path)
    monkeypatch.setattr(hypit_health.paths, 'resource', lambda *parts: internal)
    assert hypit_health.legacy_root() == external
    external.rmdir()
    assert hypit_health.legacy_root() == internal


# ----------------------------------------------------------------- 编解码
def test_decode_sddl_file_handles_utf16_with_bom() -> None:
    raw = "文件\r\nD:AI(A;ID;FA;;;SY)S:AI(ML;OICI;NW;;;LW)".encode("utf-16")
    text = hypit_health._decode_sddl_file(raw)
    assert "D:AI" in text and "ML;OICI;NW;;;LW" in text


def test_decode_sddl_file_handles_utf8_bom() -> None:
    raw = b"\xef\xbb\xbfname\r\nD:(A;;FA;;;SY)"
    assert "D:(A;;FA;;;SY)" in hypit_health._decode_sddl_file(raw)


def test_decode_sddl_file_handles_bomless_utf16() -> None:
    # 实测：icacls /save 对「文件」写出的内容可能没有 BOM
    raw = "name\r\nD:(A;;FA;;;SY)".encode("utf-16-le")
    text = hypit_health._decode_sddl_file(raw)
    assert "D:(A;;FA;;;SY)" in text


# ----------------------------------------------------------------- 完整性解析
def _sddl_with(ml: str | None) -> str:
    return "D:(A;;FA;;;SY)" + ("" if ml is None else "S:AI(ML;OICI;NW;;;%s)" % ml)


def test_integrity_reads_low_label(monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: _sddl_with("LW"))
    info = hypit_health.integrity(Path(r"D:\x\chrome.exe"))
    assert info["name"] == "Low" and info["value"] == 0x1000 and info["source"] == "sacl"


def test_integrity_reads_medium_label(monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: _sddl_with("ME"))
    assert hypit_health.integrity(Path(r"D:\x"))["value"] == 0x2000


def test_integrity_treats_missing_label_as_medium(monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: _sddl_with(None))
    info = hypit_health.integrity(Path(r"D:\x"))
    assert info["name"] == "None" and info["source"] == "inherit" and info["value"] == 0x2000


def test_integrity_is_unknown_when_sddl_unreadable(monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: None)
    info = hypit_health.integrity(Path(r"D:\x"))
    assert info["name"] == "Unknown" and info["value"] == -1


# ----------------------------------------------------------------- 致命项判定
def test_integrity_check_flags_low_exe_as_browser_acl(monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: _sddl_with("LW"))
    result = hypit_health._check_integrity(Path(r"D:\low\chrome-headless-shell.exe"))
    assert result["ok"] is False
    assert result["code"] == errors.E_HYPIT_BROWSER_ACL
    # 修复文案必须给可操作的目标目录，不能只说「换个地方」
    assert "JiuriAIEdit" in result["fix"]
    assert "0x80000003" in result["message"]


def test_integrity_check_flags_low_ancestor(monkeypatch) -> None:
    """exe 自己没有标签、但父目录是 Low —— 实测这种情况同样必崩（继承）。"""
    calls: list[str] = []

    def selective(path):
        calls.append(str(path))
        # 只有盘根带 Low 标签，其余层级无标签
        return _sddl_with("LW") if str(path) == "D:\\" else _sddl_with(None)

    monkeypatch.setattr(hypit_health, "_sddl", selective)
    result = hypit_health._check_integrity(Path(r"D:\a\b\chrome-headless-shell.exe"))
    assert result["ok"] is False
    assert result["code"] == errors.E_HYPIT_BROWSER_ACL
    assert calls[-1] == "D:\\"  # 一路查到盘根


def test_integrity_check_passes_on_medium_chain(monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: _sddl_with(None))
    result = hypit_health._check_integrity(Path(r"D:\ok\chrome-headless-shell.exe"))
    assert result["ok"] is True


def test_integrity_check_does_not_fail_when_sddl_unreadable(monkeypatch) -> None:
    """读不到 SACL（没权限/非 Windows）不能把正常环境判成坏环境。"""
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: None)
    assert hypit_health._check_integrity(Path(r"D:\x\chrome.exe"))["ok"] is True


# ----------------------------------------------------------------- deny 只是提示
def test_deny_ace_is_advisory_not_fatal(monkeypatch) -> None:
    sddl = "D:AI(D;CI;DT;;;WD)(A;ID;FA;;;SY)" + "S:AI(ML;OICI;NW;;;ME)"
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: sddl)
    result = hypit_health._check_deny(Path(r"D:\x\chrome.exe"))
    assert result["ok"] is True                    # 不致命
    assert result["warning"] is True
    assert result["detail"]["fatal"] is False
    assert result["detail"]["broad_deny_aces"] == 1


def test_deny_count_ignores_narrow_principals(monkeypatch) -> None:
    sddl = "D:(D;;DT;;;S-1-5-21-1-2-3-500)" + "S:AI(ML;OICI;NW;;;ME)"
    monkeypatch.setattr(hypit_health, "_sddl", lambda path: sddl)
    assert hypit_health.broad_deny_count(Path(r"D:\x")) == 0


# ----------------------------------------------------------------- 开关
def _switches(**overrides) -> dict:
    base = {"execution_enabled": "true", "execution_mode": "local_only",
            "authoring_enabled": "false", "local_video_enabled": "true"}
    base.update(overrides)
    return base


def test_switches_pass_when_enabled_and_local_only() -> None:
    result = hypit_health._check_switches(_switches())
    assert result["ok"] is True
    assert result["detail"]["execution_mode"] == "local_only"


def test_switches_fail_when_disabled() -> None:
    result = hypit_health._check_switches(_switches(execution_enabled="false"))
    assert result["ok"] is False
    assert result["code"] == errors.E_HYPIT_DISABLED
    assert "execution_enabled" in result["message"]


def test_switches_fail_when_not_local_only() -> None:
    result = hypit_health._check_switches(_switches(execution_mode="cloud"))
    assert result["ok"] is False
    assert result["code"] == errors.E_HYPIT_DISABLED
    assert "local_only" in result["message"]


def test_switches_fail_when_repeated_key_commented_out() -> None:
    """`; execution_enabled = false` 这种注释行不能被当成真值。"""
    result = hypit_health._check_switches({})
    assert result["ok"] is False


# ----------------------------------------------------------------- 真实 config.ini
def test_read_ini_picks_up_shipped_switches() -> None:
    """随包 config.ini 在 Hypit 主力化后必须默认打开本地执行。"""
    ini = hypit_health._read_ini()
    assert ini.get("execution_enabled", "").lower() == "true"
    assert ini.get("execution_mode", "").lower() == "local_only"


def test_read_ini_requires_authoring_enabled_for_hypit_writes() -> None:
    """Hypit 主力化后 authoring 必须打开。

    原本的假设是「authoring 保持关闭，改稿只走 v2 前端校验」。端到端实测推翻了它：
    `POST /api/hypit/drafts/validate` 会把草稿**写进项目目录**
    （`write_draft(project_root, job_id, draft_id, bundle)`），因此受
    `[Hypit] authoring_enabled` 管；关掉它，一步出片在第一步就撞
    `E_AUTHORING_DISABLED`。要守住的是「不放开 Studio 直接改工程」，而不是关掉
    出片必需的草稿写入——两者共用这一个开关，所以这里断言它必须为真。
    """
    ini = hypit_health._read_ini()
    assert ini.get("authoring_enabled", "").lower() == "true"


# ----------------------------------------------------------------- probe 形状
@pytest.fixture()
def healthy(monkeypatch):
    """把浏览器探测整组替换成「一切正常」，只看 probe 的对外形状。"""
    monkeypatch.setattr(hypit_health, "_read_ini", lambda: _switches())
    monkeypatch.setattr(hypit_health, "_browser_exe", lambda catalog: Path(r"D:\ok\chrome.exe"))
    monkeypatch.setattr(hypit_health, "_check_runtime",
                        lambda ini, catalog: {"id": "runtime", "ok": True, "detail": {}})
    monkeypatch.setattr(hypit_health, "_check_browser",
                        lambda catalog: {"id": "browser", "ok": True, "detail": {}})
    monkeypatch.setattr(hypit_health, "_check_integrity",
                        lambda exe: {"id": "browser-integrity", "ok": True, "detail": {}})
    monkeypatch.setattr(hypit_health, "_check_deny",
                        lambda exe: {"id": "browser-deny-ace", "ok": True, "detail": {}})


def test_probe_shape_matches_frontend_contract(healthy) -> None:
    data = hypit_health.probe()
    # 前端 resolveHypitAvailability 读的字段
    assert data["ok"] is True
    assert data["enabled"] is True
    assert data["reason"]
    assert data["browser"]["ok"] is True and data["browser"]["code"] is None
    # 诊断字段
    assert data["fix"] == ""
    assert [item["id"] for item in data["checks"]] == [
        "runtime", "browser", "browser-integrity", "browser-deny-ace", "execution-switches"]


def test_probe_surfaces_browser_code_when_low(healthy, monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "_check_integrity", lambda exe: {
        "id": "browser-integrity", "ok": False, "code": errors.E_HYPIT_BROWSER_ACL,
        "message": "目录完整性级别过低", "fix": "装到 D:\\JiuriAIEdit", "detail": {}})
    data = hypit_health.probe()
    assert data["ok"] is False
    assert data["code"] == errors.E_HYPIT_BROWSER_ACL
    assert data["browser"]["ok"] is False
    assert data["browser"]["code"] == errors.E_HYPIT_BROWSER_ACL
    assert data["fix"] == "装到 D:\\JiuriAIEdit"


def test_probe_keeps_enabled_true_even_when_browser_broken(healthy, monkeypatch) -> None:
    """开关开着但浏览器坏了：enabled 仍要如实报 true，否则前端会把「装错地方」说成「没开开关」。"""
    monkeypatch.setattr(hypit_health, "_check_integrity", lambda exe: {
        "id": "browser-integrity", "ok": False, "code": errors.E_HYPIT_BROWSER_ACL,
        "message": "x", "fix": "y", "detail": {}})
    data = hypit_health.probe()
    assert data["enabled"] is True
    assert data["ok"] is False


def test_summary_is_compact_and_hides_paths(healthy) -> None:
    data = hypit_health.summary()
    assert set(data) == {"ready", "code", "message", "checks", "failed"}
    assert "D:\\" not in json.dumps(data, ensure_ascii=False)


# ----------------------------------------------------------------- 路由
def test_router_exposes_health_route() -> None:
    from jiuri import legacy_hypit

    class _Ctx:
        legacy = type("L", (), {"token": "t"})()

    router = legacy_hypit.create_hypit_router(_Ctx())
    paths = {route.path for route in router.routes}
    assert "/api/v1/hypit/health" in paths
    # 五步执行链不能因为加 health 少一条
    for action in ("preflight", "approve", "submit", "observe", "cancel", "sync-local"):
        assert "/api/v1/hypit/execution/" + action in paths
