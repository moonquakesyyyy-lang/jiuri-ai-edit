# -*- coding: utf-8 -*-
"""打包前排查：老用户「打开新模型页、什么都不改、点保存」必须零损失。

这是升级后每个老用户都会走的第一步：旧四卡片配置被迁移成服务商 + 用途，界面原样回传，
后端合并后投影回本地设置与原引擎档案。任何一个密钥被洗掉、一个模型名被清空，
就是升级即故障。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "legacy" / "app" / "src"))

from jiuri import api as api_mod  # noqa: E402
from jiuri import model_hub as H  # noqa: E402
from jiuri.config import Settings  # noqa: E402


class _Gateway:
    attached = True

    def __init__(self, legacy_profiles=None):
        self.writes, self.chat = [], []
        self.legacy_profiles = legacy_profiles or {}

    def request(self, path, method="GET", body=None, timeout=30, query=None):
        if method == "GET" and path == "/api/settings/profiles":
            return self.legacy_profiles.get((query or {}).get("domain"), {"profiles": [], "roles": {}})
        self.writes.append(body)
        return {"ok": True}

    def save_model(self, incoming):
        self.chat.append(dict(incoming))

    def save_image_model(self, incoming):
        self.writes.append({"domain": "image", **incoming})


class _StatefulImageGateway(_Gateway):
    def __init__(self):
        super().__init__()
        shared = {"name": "story-image-fixture", "provider": "custom",
                  "base_url": "https://shared.example/v1", "effective_base_url": "https://shared.example/v1",
                  "api_path": "/chat/completions", "model": "chat-old", "image_model": "gpt-image-1",
                  "key": "shared-image-secret"}
        self.profiles = {shared["name"]: dict(shared)}
        self.roles = {role: shared["name"] for role in
                      ("copy", "titles", "storyboard", "chat", "image", "analyze", "hunjian")}

    def request(self, path, method="GET", body=None, timeout=30, query=None):
        if path == "/api/settings/ai":
            profiles = []
            for profile in self.profiles.values():
                item = {key: value for key, value in profile.items() if key not in ("key", "effective_base_url")}
                item["effective_base_url"] = profile.get("effective_base_url") or profile.get("base_url") or ""
                item["has_key"] = bool(profile.get("key"))
                profiles.append(item)
            return {"profiles": profiles, "roles": dict(self.roles)}
        return super().request(path, method, body, timeout, query)

    def save_model(self, incoming):
        self.chat.append(dict(incoming))
        name = self.roles.get("storyboard") or self.roles.get("chat")
        if incoming.get("clear_api_key") and not incoming.get("base_url") and not incoming.get("model"):
            self.profiles.setdefault("chat-disabled", {"name": "chat-disabled", "provider": "custom",
                "base_url": "", "model": "", "image_model": "", "key": ""})
            self.roles = {role: "chat-disabled" for role in self.roles}
            return
        profile = self.profiles.setdefault(name, {"name": name, "provider": "custom", "key": ""})
        profile.update(base_url=incoming.get("base_url", profile.get("base_url", "")),
                       model=incoming.get("model", profile.get("model", "")))
        if incoming.get("clear_api_key"):
            profile["key"] = ""
        elif incoming.get("api_key"):
            profile["key"] = incoming["api_key"]

    def save_image_model(self, incoming):
        self.writes.append({"domain": "image", **copy.deepcopy(incoming)})
        source_profiles = copy.deepcopy(self.profiles)
        deleted = set(incoming.get("delete") or [])
        kept = {name: value for name, value in self.profiles.items()
                if name not in deleted and name not in {p.get("name") for p in incoming.get("profiles") or []}}
        for raw in incoming.get("profiles") or []:
            profile = dict(raw)
            source_name = profile.pop("key_source_profile", "")
            source = source_profiles.get(source_name) if source_name else None
            if profile.get("key") == "***":
                same_source = source and (source.get("effective_base_url") or source.get("base_url", "")).rstrip("/") == profile.get("base_url", "").rstrip("/")
                old_target = source_profiles.get(profile["name"])
                profile["key"] = (source.get("key", "") if same_source else
                                   old_target.get("key", "") if old_target else "")
            kept[profile["name"]] = profile
        self.profiles = kept
        self.roles.update(incoming.get("roles") or {})


def _stateful_image_hub(ctx, gateway):
    legacy = api_mod._legacy_image_profile(gateway)
    loaded = H.load(ctx.settings, legacy)
    return H.merge(loaded, _ui_roundtrip(H.public(loaded)))


class _Ctx:
    def __init__(self, tmp):
        self.settings = Settings(tmp / "config.json")


def _ui_roundtrip(hub_public: dict) -> dict:
    """模拟前端：密钥输入框为空（只显示掩码），其余原样回传。"""
    return {"providers": [{"id": p["id"], "name": p["name"], "base_url": p["base_url"],
                           "protocol": p["protocol"], "models": p["models"]}
                          for p in hub_public["providers"]],
            "assignments": hub_public["assignments"]}


def _legacy_user(tmp_path, **sections):
    ctx = _Ctx(tmp_path)
    base = {
        # 对话密钥只在原引擎档案里（v2 本地 llm.api_key 一直是空的）
        "llm": {"base_url": "https://cn.aiapi.bot/v1", "model": "deepseek-v4.1-flash", "api_key": ""},
        "vlm": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-2.1-pro",
                "api_key": "vk-local-123456789"},
        "tts": {"provider": "ali", "base_url": "https://nls-gateway-cn-shanghai.aliyuncs.com",
                "model": "", "voice": "xiaoyun", "api_key": "", "api_key2": ""},
        "video": {"provider": "crun", "base_url": "https://api.crun.ai", "api_key": "",
                  "t2v_model": "bytedance/seedance2-5-t2v", "i2v_model": "bytedance/seedance2-5-i2v",
                  "r2v_model": ""},
    }
    base.update(sections)
    ctx.settings.update(base)
    return ctx


def _save_untouched(ctx):
    gw = _Gateway()
    hub = H.load(ctx.settings)
    merged = H.merge(hub, _ui_roundtrip(H.public(hub)))
    api_mod._apply_model_hub(ctx, gw, merged)
    return gw


def test_stateful_shared_image_split_survives_repeat_and_chat_rewrite(tmp_path):
    ctx = _Ctx(tmp_path)
    gw = _StatefulImageGateway()
    hub = _stateful_image_hub(ctx, gw)
    api_mod._apply_model_hub(ctx, gw, hub)
    assert gw.roles["image"] == H.IMAGE_PROFILE_NAME
    assert gw.profiles[H.IMAGE_PROFILE_NAME]["key"] == "shared-image-secret"
    gw.roles["chat"] = H.IMAGE_PROFILE_NAME
    second = H.merge(hub, _ui_roundtrip(H.public(hub)))
    api_mod._apply_model_hub(ctx, gw, second)
    assert gw.roles["image"] == H.IMAGE_PROFILE_NAME
    assert gw.profiles[H.IMAGE_PROFILE_NAME]["key"] == "shared-image-secret"


def test_stateful_explicit_image_disable_does_not_restore_old_source(tmp_path):
    ctx = _Ctx(tmp_path)
    gw = _StatefulImageGateway()
    hub = _stateful_image_hub(ctx, gw)
    api_mod._apply_model_hub(ctx, gw, hub)
    disabled = H.merge(hub, {"providers": [], "assignments": {"image": {"provider": "", "model": ""}}})
    api_mod._apply_model_hub(ctx, gw, disabled)
    assert gw.roles["image"] == H.IMAGE_PROFILE_NAME
    assert gw.profiles[H.IMAGE_PROFILE_NAME].get("key", "") == ""


def test_untouched_save_keeps_every_engine_side_secret(tmp_path):
    ctx = _legacy_user(tmp_path)
    gw = _save_untouched(ctx)
    # 对话：不带 api_key = 原引擎 save_model 保留旧密钥
    assert gw.chat and "api_key" not in gw.chat[0] and "clear_api_key" not in gw.chat[0]
    tts = next(w for w in gw.writes if w["domain"] == "tts")["profiles"][0]
    assert tts["key"] == "***" and tts["key2"] == "***", "配音两条凭据都只在引擎里，必须用 *** 保留"
    for prof in next(w for w in gw.writes if w["domain"] == "video")["profiles"]:
        assert prof["key"] == ("" if prof["name"].endswith("-r2v") else "***")


def test_untouched_save_keeps_models_voice_and_local_vision_key(tmp_path):
    ctx = _legacy_user(tmp_path)
    _save_untouched(ctx)
    s = ctx.settings
    assert s.get("llm")["model"] == "deepseek-v4.1-flash"
    assert s.get("vlm")["model"] == "doubao-seed-2.1-pro"
    assert s.get("vlm")["api_key"] == "vk-local-123456789"
    assert s.get("tts")["voice"] == "xiaoyun"
    assert s.get("video")["t2v_model"] == "bytedance/seedance2-5-t2v"
    assert s.get("video")["i2v_model"] == "bytedance/seedance2-5-i2v"


def test_second_untouched_save_is_still_lossless(tmp_path):
    """保存两次（第二次走已持久化的 model_hub，不再走迁移）。"""
    ctx = _legacy_user(tmp_path)
    _save_untouched(ctx)
    gw = _save_untouched(ctx)
    tts = next(w for w in gw.writes if w["domain"] == "tts")["profiles"][0]
    assert tts["key"] == "***" and tts["key2"] == "***"
    assert ctx.settings.get("vlm")["api_key"] == "vk-local-123456789"


def test_user_without_vision_does_not_get_vision_wiped_into_garbage(tmp_path):
    ctx = _legacy_user(tmp_path, vlm={"base_url": "", "model": "", "api_key": ""})
    _save_untouched(ctx)
    assert ctx.settings.get("vlm")["base_url"] == ""
    assert ctx.settings.get("vlm")["api_key"] == ""


def _tts_engine_roundtrip(ctx, monkeypatch, edits):
    import bch_profiles as PF

    current = H.load(ctx.settings)
    incoming = _ui_roundtrip(H.public(current))
    pid = current["assignments"]["tts"]["provider"]
    provider = next(p for p in incoming["providers"] if p["id"] == pid)
    provider.update(edits)
    merged = H.merge(current, incoming)
    plan = H.projection(merged)["legacy_tts"]
    original = {H.TTS_PROFILE_NAME: {"provider": "ali", "key": "dummy-engine-primary",
                                   "key2": "dummy-engine-secondary", "base_url": provider["base_url"]}}
    monkeypatch.setattr(PF, "list_profiles", lambda domain: (original, {"default": H.TTS_PROFILE_NAME}))
    profiles, _ = PF.merge_keys("tts", plan["profiles"], plan["delete"], plan["roles"])
    ctx.settings.update({"model_hub": merged})
    return profiles[H.TTS_PROFILE_NAME]


def test_replace_primary_keeps_engine_only_secondary(tmp_path, monkeypatch):
    ctx = _legacy_user(tmp_path)
    result = _tts_engine_roundtrip(ctx, monkeypatch, {"api_key": "dummy-new-primary"})
    assert result["key"] == "dummy-new-primary"
    assert result["key2"] == "dummy-engine-secondary"


def test_clear_secondary_keeps_primary_and_stays_cleared(tmp_path, monkeypatch):
    ctx = _legacy_user(tmp_path)
    result = _tts_engine_roundtrip(ctx, monkeypatch, {"clear_api_key2": True})
    assert result["key"] == "dummy-engine-primary"
    assert result["key2"] == ""
    again = _tts_engine_roundtrip(ctx, monkeypatch, {})
    assert again["key2"] == ""


def test_clear_primary_does_not_destroy_secondary(tmp_path, monkeypatch):
    ctx = _legacy_user(tmp_path)
    result = _tts_engine_roundtrip(ctx, monkeypatch, {"clear_api_key": True})
    assert result["key"] == ""
    assert result["key2"] == "dummy-engine-secondary"


def test_changed_endpoint_clears_both_engine_credentials(tmp_path, monkeypatch):
    ctx = _legacy_user(tmp_path)
    result = _tts_engine_roundtrip(ctx, monkeypatch, {"base_url": "https://new.example.com"})
    assert result["key"] == result["key2"] == ""


def test_clear_then_replace_both_tts_credentials_survives_engine_roundtrip(tmp_path, monkeypatch):
    ctx = _legacy_user(tmp_path)
    result = _tts_engine_roundtrip(ctx, monkeypatch, {
        "clear_api_key": True, "api_key": "dummy-new-primary",
        "clear_api_key2": True, "api_key2": "dummy-new-secondary",
    })
    assert result["key"] == "dummy-new-primary"
    assert result["key2"] == "dummy-new-secondary"
    current = H.load(ctx.settings)
    again = H.merge(current, _ui_roundtrip(H.public(current)))
    profile = H.projection(again)["legacy_tts"]["profiles"][0]
    assert profile["key"] == result["key"]
    assert profile["key2"] == result["key2"]


def test_cleared_video_key_cannot_restore_engine_key(tmp_path, monkeypatch):
    import bch_profiles as profiles

    ctx = _legacy_user(tmp_path)
    current = H.load(ctx.settings)
    incoming = _ui_roundtrip(H.public(current))
    provider_id = current["assignments"]["video_t2v"]["provider"]
    next(provider for provider in incoming["providers"] if provider["id"] == provider_id)["clear_api_key"] = True
    plan = H.projection(H.merge(current, incoming))["legacy_video"]
    old = {profile["name"]: {**profile, "key": "dummy-stale-engine-key"} for profile in plan["profiles"]}
    monkeypatch.setattr(profiles, "list_profiles", lambda domain: (old, plan["roles"]))
    stored, roles = profiles.merge_keys("video", plan["profiles"], plan["delete"], plan["roles"])
    assert stored[roles["t2v"]]["key"] == ""


def test_unassigned_uses_clear_local_and_engine_configuration(tmp_path, monkeypatch):
    import pytest
    import bch_profiles as PF

    ctx = _legacy_user(tmp_path)
    incoming = _ui_roundtrip(H.public(H.load(ctx.settings)))
    incoming["assignments"] = {}
    hub = H.merge(H.load(ctx.settings), incoming)
    gw = _Gateway()
    api_mod._apply_model_hub(ctx, gw, hub)
    for section in ("llm", "vlm", "tts", "video"):
        assert not ctx.settings.get(section).get("api_key")
        assert not ctx.settings.get(section).get("base_url")
        assert not ctx.settings.get(section).get("model")
    assert gw.chat == [{"base_url": "", "model": "", "clear_api_key": True}]
    assert {w["domain"] for w in gw.writes} == {"image", "tts", "video"}
    for body in gw.writes:
        if body["domain"] == "image":
            assert body["roles"] == {"image": H.IMAGE_PROFILE_NAME}
            continue
        with monkeypatch.context() as patch:
            patch.setattr(PF, "list_profiles", lambda domain: ({}, {}))
            profiles, roles = PF.merge_keys(body["domain"], body["profiles"], body["delete"], body["roles"])
            patch.setattr(PF, "list_profiles", lambda domain: (profiles, roles))
            for role in roles:
                with pytest.raises(RuntimeError, match="密钥"):
                    PF.resolve(body["domain"], role=role)


def test_unassigned_video_role_does_not_fall_back_to_paid_role(tmp_path, monkeypatch):
    import pytest
    import bch_profiles as PF

    ctx = _legacy_user(tmp_path)
    hub = H.load(ctx.settings)
    pid = hub["assignments"]["video_t2v"]["provider"]
    next(p for p in hub["providers"] if p["id"] == pid).update(api_key="dummy-video", key_in_engine=False)
    hub["assignments"]["video_i2v"] = {"provider": "", "model": ""}
    plan = H.projection(hub)
    body = plan["legacy_video"]
    monkeypatch.setattr(PF, "list_profiles", lambda domain: ({}, {}))
    profiles, roles = PF.merge_keys("video", body["profiles"], body["delete"], body["roles"])
    monkeypatch.setattr(PF, "list_profiles", lambda domain: (profiles, roles))
    assert PF.resolve("video", role="t2v")["key"] == "dummy-video"
    with pytest.raises(RuntimeError, match="密钥"):
        PF.resolve("video", role="i2v")
    assert plan["local"]["video"]["i2v_model"] == ""


def test_engine_sentinel_is_not_kept_after_endpoint_switch(tmp_path, monkeypatch):
    import pytest
    import bch_profiles as PF

    old = {"九日配音（模型设置）": {"provider": "openai", "base_url": "https://a.example.com",
                                 "protocol": "openai", "key": "dummy-a", "key2": "dummy-a2"}}
    monkeypatch.setattr(PF, "list_profiles", lambda domain: (old, {"default": "九日配音（模型设置）"}))
    incoming = {"name": "九日配音（模型设置）", "provider": "openai", "protocol": "openai",
                "base_url": "https://b.example.com", "model": "", "voice": "",
                "key": "***", "key2": "***"}
    with pytest.raises(RuntimeError, match="密钥"):
        profiles, roles = PF.merge_keys("tts", [incoming], [], {"default": incoming["name"]})
        monkeypatch.setattr(PF, "list_profiles", lambda domain: (profiles, roles))
        PF.resolve("tts", role="default")


def test_apply_preserves_unrelated_legacy_profiles(tmp_path):
    existing = {"profiles": [{"name": "自建档案", "provider": "crun", "base_url": "https://keep.example.com",
                              "model": "user-tts", "voice": "Serena", "protocol": "crun_tts",
                              "key": "du***key", "has_key": True, "key2": "", "has_key2": False}],
                "roles": {"default": "自建档案", "other": "自建档案"}}
    ctx, gw = _Ctx(tmp_path), _Gateway({"tts": existing, "video": existing})
    api_mod._apply_model_hub(ctx, gw, H.merge(H.load(ctx.settings), _ui_roundtrip(H.public(H.load(ctx.settings)))))
    tts = next(w for w in gw.writes if w["domain"] == "tts")
    kept = next(p for p in tts["profiles"] if p["name"] == "自建档案")
    assert kept["key"] == "***" and kept["model"] == "user-tts"
    assert tts["roles"]["other"] == "自建档案"


def test_migration_marks_engine_secondary_independently(tmp_path):
    ctx = _legacy_user(tmp_path, tts={"provider": "minimax", "base_url": "https://api.minimax.chat/v1",
                                      "model": "speech-02-hd", "voice": "female", "api_key": "dummy-local-primary",
                                      "api_key2": ""})
    hub = H.load(ctx.settings)
    plan = H.projection(hub)
    tts = plan["legacy_tts"]["profiles"][0]
    assert tts["key"] == "dummy-local-primary"
    assert tts["key2"] == "***" and tts["clear_key2"] is False


def test_disabling_chat_points_every_role_to_empty_profile():
    from jiuri.legacy_api import LegacyGateway

    class _Ctx:
        pass

    ctx = _Ctx()
    gw = LegacyGateway(ctx)
    raw = {"profiles": [{"name": "A", "provider": "custom", "base_url": "https://a"},
                        {"name": "B", "provider": "custom", "base_url": "https://b"}],
           "roles": {"storyboard": "A", "chat": "B", "copy": "B", "titles": "A",
                     "image": "B", "analyze": "A", "hunjian": "B"}}
    sent = {}
    gw.request = lambda path, method="GET", body=None, timeout=30, query=None: raw if method == "GET" else sent.update(body) or {"ok": True}
    gw.save_model({"base_url": "", "model": "", "clear_api_key": True})
    assert set(sent["roles"].values()) == {"九日桌面默认（已停用）"}
    disabled = next(p for p in sent["profiles"] if p["name"] == "九日桌面默认（已停用）")
    assert disabled["key"] == ""
    assert {p["name"] for p in sent["profiles"]} >= {"A", "B"}


def _save_model_gateway(raw):
    from jiuri.legacy_api import LegacyGateway

    gw = LegacyGateway(type("Ctx", (), {})())
    sent = {}
    gw.request = lambda path, method="GET", body=None, timeout=30, query=None: raw if method == "GET" else sent.update(body) or {"ok": True}
    return gw, sent


def test_reenabling_chat_restores_normal_profile_and_roles():
    raw = {"profiles": [{"name": "九日桌面默认", "provider": "custom",
                         "base_url": "https://old.example/v1", "model": "old", "key": "***"},
                        {"name": "九日桌面默认（已停用）", "provider": "custom",
                         "base_url": "", "model": "", "key": ""}],
           "roles": {k: "九日桌面默认（已停用）" for k in
                     ("storyboard", "chat", "copy", "titles", "image", "analyze", "hunjian")}}
    gw, sent = _save_model_gateway(raw)
    gw.save_model({"base_url": "https://new.example/v1", "model": "new-model"})
    assert set(sent["roles"].values()) == {"九日桌面默认"}
    assert [p["name"] for p in sent["profiles"]].count("九日桌面默认") == 1
    assert not any(p["name"] == "九日桌面默认（已停用）" for p in sent["profiles"])
    assert sent["delete"] == ["九日桌面默认（已停用）"]
    active = next(p for p in sent["profiles"] if p["name"] == "九日桌面默认")
    assert active["base_url"] == "https://new.example/v1" and active["model"] == "new-model"


def test_reenabling_chat_without_old_profile_renames_placeholder():
    raw = {"profiles": [{"name": "九日桌面默认（已停用）", "provider": "custom",
                         "base_url": "", "model": "", "key": ""}],
           "roles": {"storyboard": "九日桌面默认（已停用）", "chat": "九日桌面默认（已停用）"}}
    gw, sent = _save_model_gateway(raw)
    gw.save_model({"base_url": "https://new.example/v1", "model": "new-model"})
    assert [p["name"] for p in sent["profiles"]] == ["九日桌面默认"]
    assert sent["profiles"][0]["model"] == "new-model"
    assert set(sent["roles"].values()) == {"九日桌面默认"}
    assert sent["delete"] == []


def test_migration_never_merges_different_or_unknown_credentials(tmp_path):
    ctx = _legacy_user(tmp_path,
        llm={"base_url": "https://same.example.com/v1", "model": "chat", "api_key": "dummy-local"},
        tts={"provider": "openai", "base_url": "https://same.example.com/v1", "model": "tts", "api_key": ""})
    hub = H.load(ctx.settings)
    assert hub["assignments"]["chat"]["provider"] != hub["assignments"]["tts"]["provider"]
