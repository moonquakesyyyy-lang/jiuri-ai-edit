# -*- coding: utf-8 -*-
"""视频生成大模型（出片）的设置层与协议层（缺陷 #176）。

盯四件事：
1. 密钥只回掩码，明文不出后端（和 vlm/tts 同一条规矩）；
2. 视频配置写进的是原引擎的 `video` 域档案，三条角色（t2v/i2v/r2v）各一条；
3. crun 的协议形状（CreateTask/TaskInfo/x-api-key）不走错——协议层由
   `tests/legacy/test_crun_video_protocol.py` 的离线桩逐字量，这里只盯设置层；
4. 「看图」和「出片」是两个独立配置：改 video 不该动到 vlm，反之亦然。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from jiuri.config import DEFAULTS, Settings, _mask  # noqa: E402


def _settings(tmp_path: Path) -> Settings:
    return Settings(tmp_path / "config.json")


# ---------------- 默认值与掩码 ----------------

def test_video_section_exists_with_crun_default(tmp_path):
    conf = _settings(tmp_path).get("video")
    assert isinstance(conf, dict), "缺少 video 段：界面没有可写的地方"
    # Crun 是当前唯一「本地图能自动上传图床」的一家，做默认值最省事
    assert conf["provider"] == "crun"
    assert conf["timeout_seconds"] >= 60, "出片比图片慢得多，超时不能太短"


def test_public_blanks_video_key_but_keeps_mask(tmp_path):
    settings = _settings(tmp_path)
    settings.update({"video": {"provider": "crun", "base_url": "https://api.crun.ai",
                               "api_key": "ak_verysecret12345678", "model": "bytedance/seedance2-5-t2v"}})
    public = settings.public()
    assert public["video"]["api_key"] == "", "明文绝不能回给前端"
    assert public["video"]["api_key_set"] is True
    assert "verysecret" not in public["video"]["api_key_masked"]
    assert public["video"]["api_key_masked"].endswith("5678")


def test_public_video_unset_is_explicit(tmp_path):
    public = _settings(tmp_path).public()
    assert public["video"]["api_key_set"] is False
    assert public["video"]["api_key_masked"] == ""


def test_video_and_vlm_are_independent(tmp_path):
    """改 video 不许污染 vlm —— 两者是「看图」和「出片」两件事。"""
    settings = _settings(tmp_path)
    settings.update({"vlm": {"base_url": "https://v.example/v1", "api_key": "vk-11112222",
                             "model": "gpt-4o"}})
    settings.update({"video": {"api_key": "ak-33334444", "provider": "crun"}})
    public = settings.public()
    assert public["vlm"]["api_key_masked"].endswith("2222")
    assert public["video"]["api_key_masked"].endswith("4444")
    # 视觉模型的环境变量翻译不该被 video 影响
    assert settings.vlm_env()["REA_VLM_API_KEY"] == "vk-11112222"


# ---------------- 写进原引擎的视频档案 ----------------

class _Ctx:
    def __init__(self, tmp_path):
        self.settings = _settings(tmp_path)


def _fake_gateway(calls, attached=True, raises=None):
    class FakeGateway:
        pass

    gw = FakeGateway()
    gw.attached = attached

    def request(self, path, method="GET", body=None, timeout=30, query=None):
        if raises is not None:
            raise raises
        calls.append({"path": path, "method": method, "body": body})
        if method == "GET":
            return {"profiles": [], "roles": {}}
        return {"ok": True}
    gw.request = request.__get__(gw)
    return gw


def test_apply_video_settings_writes_three_role_profiles(tmp_path):
    from jiuri import api as api_mod

    calls: list[dict] = []
    ctx = _Ctx(tmp_path)
    ctx.__dict__["_tts_gateway"] = _fake_gateway(calls)
    video, error = api_mod._apply_video_settings(ctx, {
        "provider": "crun",
        "base_url": "https://api.crun.ai",
        "t2v_model": "bytedance/seedance2-5-t2v",
        "i2v_model": "bytedance/seedance2-5-i2v",
        "r2v_model": "bytedance/seedance2-5-r2v",
        "api_key": "ak-new",
    })
    assert error == ""
    assert video["provider"] == "crun"
    body = calls[-1]["body"]
    assert calls[-1]["path"] == "/api/settings/profiles" and calls[-1]["method"] == "PUT"
    assert body["domain"] == "video", "必须写进 video 域，写进 tts 域等于白配"
    assert len(body["profiles"]) == 3, "三条角色要各一条档案"
    by_role = {p["name"]: p for p in body["profiles"]}
    assert set(body["roles"]) == {"t2v", "i2v", "r2v"}
    for role in ("t2v", "i2v", "r2v"):
        name = body["roles"][role]
        assert name in by_role
        assert by_role[name]["model"] == "bytedance/seedance2-5-%s" % role
        assert by_role[name]["key"] == "ak-new"
        assert by_role[name]["base_url"] == "https://api.crun.ai"
        assert by_role[name]["provider"] == "crun"


def test_apply_video_settings_falls_back_to_common_model(tmp_path):
    """只填一个通用模型名时，三条角色都用它（i2v/r2v 留空是常见配置）。"""
    from jiuri import api as api_mod

    calls: list[dict] = []
    ctx = _Ctx(tmp_path)
    ctx.__dict__["_tts_gateway"] = _fake_gateway(calls)
    api_mod._apply_video_settings(ctx, {"provider": "minimax",
                                        "base_url": "https://api.minimax.chat/v1",
                                        "model": "MiniMax-Hailuo-02"})
    for p in calls[-1]["body"]["profiles"]:
        assert p["model"] == "MiniMax-Hailuo-02"


def test_apply_video_settings_keeps_old_key_when_blank(tmp_path):
    from jiuri import api as api_mod

    calls: list[dict] = []
    ctx = _Ctx(tmp_path)
    ctx.__dict__["_tts_gateway"] = _fake_gateway(calls)
    api_mod._apply_video_settings(ctx, {"provider": "crun", "t2v_model": "bytedance/x-t2v"})
    # 没填新密钥时送 `***`，原引擎据此保留已存真值
    for p in calls[-1]["body"]["profiles"]:
        assert p["key"] == "***"


def test_apply_video_settings_normalizes_unknown_provider(tmp_path):
    """协议不写死：不认识的协议名按本域通用腿（MiniMax 三段式）处理，不把用户挡在门外。"""
    from jiuri import api as api_mod

    ctx = _Ctx(tmp_path)
    video, error = api_mod._apply_video_settings(ctx, {"provider": "some-relay-xyz"})
    assert error == ""
    assert video["provider"] == "minimax"
    assert video["provider_normalized_from"] == "some-relay-xyz"


def test_apply_video_settings_clamps_duration_and_timeout(tmp_path):
    from jiuri import api as api_mod

    calls: list[dict] = []
    ctx = _Ctx(tmp_path)
    ctx.__dict__["_tts_gateway"] = _fake_gateway(calls)
    video, error = api_mod._apply_video_settings(
        ctx, {"default_duration": 999, "timeout_seconds": 5})
    assert error == ""
    assert video["default_duration"] == 60      # 上限
    assert video["timeout_seconds"] == 30       # 下限


def test_apply_video_settings_rejects_bad_number(tmp_path):
    from jiuri import api as api_mod

    ctx = _Ctx(tmp_path)
    _, error = api_mod._apply_video_settings(ctx, {"timeout_seconds": "很久"})
    assert "必须是整数" in error


def test_apply_video_settings_without_legacy_engine_does_not_lie(tmp_path):
    from jiuri import api as api_mod

    ctx = _Ctx(tmp_path)
    ctx.__dict__["_tts_gateway"] = _fake_gateway([], attached=False)
    video, error = api_mod._apply_video_settings(ctx, {"provider": "crun", "api_key": "ak-123"})
    # 原引擎没起来时只存本地，不谎称"已生效"
    assert error == ""
    assert video["api_key"] == "ak-123"
    assert "profiles" not in video


def test_apply_video_settings_reports_legacy_write_failure(tmp_path):
    from jiuri import api as api_mod

    real = getattr(api_mod, "LegacyAPIError", None)
    if real is None:  # pragma: no cover
        pytest.skip("api 模块没有 LegacyAPIError")
    # 真实签名是 (status, message, ...)，用真类型造一次，确保 except 分支接得住
    err = real(500, "原引擎拒绝")

    ctx = _Ctx(tmp_path)
    ctx.__dict__["_tts_gateway"] = _fake_gateway([], raises=err)
    _, error = api_mod._apply_video_settings(ctx, {"provider": "crun"})
    assert "视频档案写入原引擎失败" in error
    assert "原引擎拒绝" in error


# ---------------- 引擎启动窗口：瞬态 503 必须重试，不能吃掉用户输入 ----------------

def test_write_legacy_profiles_retries_while_engine_booting(tmp_path):
    """装机实测：原引擎启动后约 9 秒才就绪，这期间写入回 503「尚未就绪」。

    老大重启软件后立刻开设置页保存，就会撞上这个窗口。瞬态必须重试到成功，
    否则输入白填、还弹一个吓人的错误。
    """
    from jiuri import api as api_mod

    LegacyAPIError = api_mod.LegacyAPIError
    attempts = {"n": 0}

    class BootingGateway:
        attached = True

        def request(self, path, method="GET", body=None, timeout=30, query=None):
            attempts["n"] += 1
            if attempts["n"] < 4:
                raise LegacyAPIError(503, "包内原引擎尚未就绪")
            if method == "GET":
                return {"profiles": [], "roles": {}}
            return {"ok": True}

    api_mod._write_legacy_profiles(BootingGateway(), {"domain": "video"}, wait_seconds=10)
    assert attempts["n"] == 5, "三次 503 后成功读取并写入（GET+PUT）"


def test_write_legacy_profiles_does_not_retry_real_rejection(tmp_path):
    """原引擎明确拒绝（非「尚未就绪」）时立刻抛，不重试、不掩盖真问题。"""
    from jiuri import api as api_mod

    LegacyAPIError = api_mod.LegacyAPIError
    attempts = {"n": 0}

    class RejectingGateway:
        attached = True

        def request(self, path, method="GET", body=None, timeout=30, query=None):
            attempts["n"] += 1
            raise LegacyAPIError(422, "档案名非法")

    with pytest.raises(LegacyAPIError):
        api_mod._write_legacy_profiles(RejectingGateway(), {"domain": "video"}, wait_seconds=10)
    assert attempts["n"] == 1, "非瞬态错误不许重试"


def test_write_legacy_profiles_gives_up_after_budget(tmp_path):
    """一直不就绪时要有上限地放弃，不能把请求永远挂住。"""
    from jiuri import api as api_mod

    LegacyAPIError = api_mod.LegacyAPIError
    attempts = {"n": 0}

    class NeverReadyGateway:
        attached = True

        def request(self, path, method="GET", body=None, timeout=30, query=None):
            attempts["n"] += 1
            raise LegacyAPIError(503, "包内原引擎尚未就绪")

    started = time.monotonic()
    with pytest.raises(LegacyAPIError):
        api_mod._write_legacy_profiles(NeverReadyGateway(), {"domain": "video"}, wait_seconds=1.2)
    assert attempts["n"] >= 2
    assert time.monotonic() - started < 6, "等待预算要生效，不能无限重试"


# ---------------- 服务商显示名：原引擎把它放在 `provider` 里 ----------------

def test_probe_provider_name_falls_back_to_legacy_provider_field(tmp_path):
    """原引擎 `/settings/profiles/test` 回的是 `provider`，不是 `provider_name`。

    只认 `provider_name` 的话界面那一栏永远是空的（装机实测确实如此）。
    """
    from jiuri import api as api_mod

    raw = {"ok": True, "profile": "九日视频（模型设置）-t2v",
           "provider": "Crun 聚合（Seedance/Kling/Veo 等）",
           "protocol": "crun", "endpoint": "https://api.crun.ai",
           "model": "bytedance/seedance2-5-t2v", "note": "档案解析通过。"}
    out = api_mod._profile_probe_result(raw, "回退名", "t2v")
    assert out["provider_name"], "服务商名不能是空的"
    assert "Crun" in out["provider_name"]
    assert out["protocol"] == "crun"
    assert out["role"] == "t2v"
    assert out["ok"] is True


def test_probe_result_prefers_explicit_provider_name_and_falls_back_profile():
    """`provider_name` 存在时优先用它；档案名缺失时用调用方给的兜底名。"""
    from jiuri import api as api_mod

    raw = {"ok": False, "error": "档案不存在",
           "provider_name": "MiniMax", "provider": "别用这个"}
    out = api_mod._profile_probe_result(raw, "兜底档案", "i2v")
    assert out["provider_name"] == "MiniMax"
    assert out["profile"] == "兜底档案"
    assert out["ok"] is False
    assert out["error_message"] == "档案不存在"
