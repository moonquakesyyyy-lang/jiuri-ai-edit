# -*- coding: utf-8 -*-
"""模型配置中心：用户自建服务商 + 显式协议 + 用途分配（零网络）。

盯的是老大定的两条规矩：
  1. 协议由用户显式选，任何地址都能配任何已实现的协议，程序不按主机名改协议；
  2. 保存后真正写进现有链路（原引擎档案带显式 protocol），不是「界面上配了、出片时没用」。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "legacy" / "app" / "src"))

from jiuri import api as api_mod  # noqa: E402
from jiuri import model_hub as hub_mod  # noqa: E402
from jiuri.config import Settings  # noqa: E402
from jiuri.engine.ffmpeg import EngineError  # noqa: E402
from jiuri.legacy_api import LegacyAPIError  # noqa: E402


class _Ctx:
    def __init__(self, tmp_path: Path):
        self.settings = Settings(tmp_path / "config.json")


class _Gateway:
    def __init__(self, attached=True, fail_on=None):
        self.attached = attached
        self.fail_on = fail_on
        self.profile_writes: list[dict] = []
        self.chat_writes: list[dict] = []
        self.image_writes: list[dict] = []

    def request(self, path, method="GET", body=None, timeout=30, query=None):
        if method == "GET" and path == "/api/settings/profiles":
            return {"profiles": [], "roles": {}}
        if self.fail_on and body and body.get("domain") == self.fail_on:
            raise LegacyAPIError(400, "未知协议: x")
        self.profile_writes.append(body)
        return {"ok": True}

    def save_model(self, incoming):
        self.chat_writes.append(dict(incoming))

    def save_image_model(self, incoming):
        self.image_writes.append(dict(incoming))


def _relay_payload(**over):
    """典型场景：一个中转站同时转发 OpenAI 对话与 Crun 任务式出片/配音。"""
    payload = {
        "providers": [
            {"id": "my-relay", "name": "我的中转", "base_url": "https://relay.example.com/v1",
             "protocol": "openai", "api_key": "sk-relay-123456789",
             "models": [{"id": "gpt-4o", "kinds": ["chat", "vision"]}]},
            {"id": "relay-crun", "name": "中转·Crun", "base_url": "relay.example.com",
             "protocol": "crun", "api_key": "ak_relay_987654321",
             "models": [{"id": "qwen3-tts/speech-synthesis", "kinds": ["tts"]},
                        {"id": "bytedance/seedance2-5-t2v", "kinds": ["video_t2v"]}]},
        ],
        "assignments": {
            "chat": {"provider": "my-relay", "model": "gpt-4o"},
            "vision": {"provider": "my-relay", "model": "gpt-4o"},
            "tts": {"provider": "relay-crun", "model": "qwen3-tts/speech-synthesis", "voice": "Cherry"},
            "video_t2v": {"provider": "relay-crun", "model": "bytedance/seedance2-5-t2v"},
        },
    }
    payload.update(over)
    return payload


# ---------------- 协议表对表原引擎 ----------------

def test_protocol_table_maps_onto_real_legacy_protocols():
    """每条协议投到原引擎的 (provider, protocol) 都必须是原引擎真登记的那一对。"""
    import bch_profiles as PF

    for spec in hub_mod.PROTOCOLS:
        for domain, (provider, protocol) in spec["legacy"].items():
            assert provider in PF.DOMAINS[domain]["providers"], (spec["id"], domain)
            assert PF.DOMAINS[domain]["providers"][provider]["protocol"] == protocol, (spec["id"], domain)
        for use in spec["uses"]:
            domain = "video" if use.startswith("video_") else use
            if domain in ("tts", "video"):
                assert domain in spec["legacy"], (spec["id"], use)


# ---------------- merge：校验与密钥保留 ----------------

def test_merge_accepts_any_host_with_any_protocol():
    hub = hub_mod.merge({"providers": []}, _relay_payload())
    crun = next(p for p in hub["providers"] if p["id"] == "relay-crun")
    assert crun["protocol"] == "crun"                       # 陌生地址也不被改协议
    assert crun["base_url"] == "https://relay.example.com"  # 裸域名补协议


@pytest.mark.parametrize("bad, msg", [
    ({"id": "My Relay"}, "不合法"),
    ({"protocol": "grpc"}, "不认识"),
    ({"base_url": ""}, "要填 API 地址"),
    ({"base_url": "ftp://x"}, "http"),
])
def test_merge_rejects_bad_provider(bad, msg):
    payload = _relay_payload()
    payload["providers"][0].update(bad)
    with pytest.raises(hub_mod.HubError, match=msg):
        hub_mod.merge({"providers": []}, payload)


def test_merge_rejects_use_the_protocol_cannot_serve():
    """OpenAI 兼容协议没有出片腿：分配给文生视频要当场拦下，别等出片 404。"""
    payload = _relay_payload()
    payload["assignments"]["video_t2v"] = {"provider": "my-relay", "model": "gpt-4o"}
    with pytest.raises(hub_mod.HubError, match="不支持这个用途"):
        hub_mod.merge({"providers": []}, payload)


def test_image_models_are_classified_as_image_only():
    assert hub_mod.guess_kinds("gpt-image-1", "openai") == ["image"]
    assert hub_mod.guess_kinds("dall-e-3", "openai") == ["image"]
    assert hub_mod.guess_kinds("gpt-4o", "openai") == ["chat", "vision"]


def test_merge_rejects_dangling_and_modelless_assignment():
    payload = _relay_payload()
    payload["assignments"]["chat"] = {"provider": "ghost", "model": "x"}
    with pytest.raises(hub_mod.HubError, match="不存在"):
        hub_mod.merge({"providers": []}, payload)
    payload = _relay_payload()
    payload["assignments"]["chat"] = {"provider": "my-relay", "model": ""}
    with pytest.raises(hub_mod.HubError, match="还要选一个模型"):
        hub_mod.merge({"providers": []}, payload)


def test_merge_keeps_saved_key_when_blank_and_clears_on_request():
    first = hub_mod.merge({"providers": []}, _relay_payload())
    again = _relay_payload()
    again["providers"][0]["api_key"] = ""
    second = hub_mod.merge(first, again)
    assert second["providers"][0]["api_key"] == "sk-relay-123456789"
    again["providers"][0]["clear_api_key"] = True
    third = hub_mod.merge(second, again)
    assert third["providers"][0]["api_key"] == ""


def test_catalog_model_with_no_usable_kinds_cannot_be_assigned():
    payload = _relay_payload()
    payload["providers"][0]["models"] = [{"id": "text-embedding-3-large", "kinds": []}]
    payload["assignments"] = {"chat": {"provider": "my-relay", "model": "text-embedding-3-large"}}
    with pytest.raises(hub_mod.HubError, match="不支持这个用途"):
        hub_mod.merge({}, payload)


def test_manual_unknown_model_can_be_assigned_with_explicit_protocol():
    payload = _relay_payload()
    payload["assignments"]["chat"]["model"] = "private-manual-chat"
    plan = hub_mod.projection(hub_mod.merge({}, payload))
    assert plan["local"]["llm"]["model"] == "private-manual-chat"


def test_public_never_leaks_plaintext_keys():
    hub = hub_mod.merge({"providers": []}, _relay_payload())
    text = json.dumps(hub_mod.public(hub), ensure_ascii=False)
    assert "sk-relay-123456789" not in text and "ak_relay_987654321" not in text
    assert hub_mod.public(hub)["providers"][0]["api_key_set"] is True


def test_settings_public_drops_model_hub(tmp_path):
    """通用 /settings 接口不许把服务商明文密钥带出去。"""
    s = Settings(tmp_path / "c.json")
    s.update({"model_hub": hub_mod.merge({"providers": []}, _relay_payload())})
    assert "model_hub" not in s.public()
    assert "sk-relay-123456789" not in json.dumps(s.public(), ensure_ascii=False)


# ---------------- 投影：真写进现有链路 ----------------

def test_projection_writes_explicit_protocol_into_legacy_profiles():
    plan = hub_mod.projection(hub_mod.merge({"providers": []}, _relay_payload()))
    tts = plan["legacy_tts"]["profiles"][0]
    assert (tts["provider"], tts["protocol"]) == ("crun", "crun_tts")
    assert tts["base_url"] == "https://relay.example.com"
    assert tts["key"] == "ak_relay_987654321" and tts["voice"] == "Cherry"
    video = plan["legacy_video"]
    assert [p["protocol"] for p in video["profiles"]] == ["crun", "crun", "crun"]
    assert video["roles"] == {r: "%s-%s" % (hub_mod.VIDEO_PROFILE_NAME, r) for r in ("t2v", "i2v", "r2v")}
    assert [p["key"] for p in video["profiles"][1:]] == ["", ""]
    assert plan["local"]["llm"]["base_url"] == "https://relay.example.com/v1"
    assert plan["local"]["vlm"]["model"] == "gpt-4o"


def test_image_projection_isolated_and_empty_assignment_disables_role():
    payload = _relay_payload()
    payload["providers"].append({"id": "image-relay", "name": "Image Relay",
        "base_url": "https://images.example/v1", "protocol": "openai", "api_key": "sk-image-123456",
        "models": [{"id": "gpt-image-1", "kinds": ["image"]}]})
    payload["assignments"]["image"] = {"provider": "image-relay", "model": "gpt-image-1"}
    plan = hub_mod.projection(hub_mod.merge({"providers": []}, payload))
    profile = plan["legacy_image"]["profile"]
    assert profile["name"] == hub_mod.IMAGE_PROFILE_NAME
    assert profile["base_url"] == "https://images.example/v1"
    assert profile["image_model"] == "gpt-image-1"
    assert profile["key"] == "sk-image-123456"
    assert plan["legacy_image"]["delete"] == []
    assert plan["legacy_chat"]["base_url"] == "https://relay.example.com/v1"

    payload["assignments"]["image"] = {"provider": "", "model": ""}
    disabled = hub_mod.projection(hub_mod.merge({"providers": []}, payload))["legacy_image"]
    assert disabled["profile"]["base_url"] == ""
    assert disabled["profile"]["image_model"] == ""
    assert disabled["delete"] == [hub_mod.IMAGE_PROFILE_NAME]


def test_load_migrates_legacy_image_role_without_persisting_or_leaking_key(tmp_path):
    ctx = _Ctx(tmp_path)
    legacy = {
        "name": "共享对话档案",
        "effective_base_url": "https://relay.example.com/v1",
        "image_model": "gpt-image-1",
        "has_key": True,
    }
    hub = hub_mod.load(ctx.settings, legacy)
    assert hub["assignments"]["image"]["model"] == "gpt-image-1"
    provider = next(p for p in hub["providers"] if p["id"].startswith("image"))
    assert provider["key"] if "key" in provider else not provider.get("api_key")
    assert provider["key_in_engine"] is True
    public = hub_mod.public(hub)
    public_text = json.dumps(public, ensure_ascii=False)
    assert "共享对话档案" not in public_text
    assert "untouched-secret" not in public_text
    assert ctx.settings.get("model_hub") is None


def test_explicit_empty_image_assignment_blocks_legacy_migration(tmp_path):
    ctx = _Ctx(tmp_path)
    ctx.settings.update({"model_hub": {"providers": [], "assignments": {
        "image": {"provider": "", "model": ""}}}})
    hub = hub_mod.load(ctx.settings, {"name": "旧档案", "effective_base_url": "https://x/v1",
                                      "image_model": "gpt-image-1", "has_key": True})
    assert hub["assignments"]["image"] == {"provider": "", "model": ""}
    assert hub["providers"] == []


def test_projected_profile_really_resolves_to_chosen_protocol():
    """端到端（原引擎函数级）：中转地址 + 显式 crun_tts，原引擎必须走 crun_tts，不能降级 openai。"""
    import bch_profiles as PF

    plan = hub_mod.projection(hub_mod.merge({"providers": []}, _relay_payload()))
    prof = plan["legacy_tts"]["profiles"][0]
    cfg = {"domain": "tts", "provider": prof["provider"], "protocol": prof["protocol"],
           "base_url": prof["base_url"]}
    assert PF.protocol_of(cfg) == "crun_tts"


def test_projected_minimax_v2_profile_keeps_protocol_for_relay():
    """V2 是靠协议显式路由的：写进原引擎档案时必须带上 minimax_v2，中转地址才不会退回 V1。"""
    import bch_profiles as PF

    hub = hub_mod.merge({"providers": []}, {
        "providers": [{"id": "mmv2", "name": "MiniMax V2", "base_url": "https://relay.example.com",
                       "protocol": "minimax_v2", "api_key": "sk-mm-123456",
                       "models": [{"id": "MiniMax-H3",
                                   "kinds": ["video_t2v", "video_i2v", "video_r2v"]}]}],
        "assignments": {"video_t2v": {"provider": "mmv2", "model": "MiniMax-H3"}},
    })
    video = hub_mod.projection(hub)["legacy_video"]
    t2v = video["profiles"][0]
    assert (t2v["provider"], t2v["protocol"]) == ("minimax_v2", "minimax_v2")
    assert t2v["base_url"] == "https://relay.example.com"
    assert t2v["key"] == "sk-mm-123456"
    cfg = {"domain": "video", "provider": t2v["provider"],
           "protocol": t2v["protocol"], "base_url": t2v["base_url"]}
    assert PF.protocol_of(cfg) == "minimax_v2"
    assert not PF._official(PF.spec("video", "minimax_v2"), t2v["base_url"]), \
        "中转地址不该被认成官方端点"


def test_apply_model_hub_writes_engine_then_local(tmp_path):
    ctx, gw = _Ctx(tmp_path), _Gateway()
    hub = hub_mod.merge({"providers": []}, _relay_payload())
    result = api_mod._apply_model_hub(ctx, gw, hub)
    assert result == {"attached": True, "written": ["chat", "image", "tts", "video"]}
    assert gw.image_writes[0]["roles"] == {"image": hub_mod.IMAGE_PROFILE_NAME}
    assert gw.image_writes[0]["delete"] == [hub_mod.IMAGE_PROFILE_NAME]
    assert [w["domain"] for w in gw.profile_writes] == ["tts", "video"]
    assert gw.chat_writes[0]["base_url"] == "https://relay.example.com/v1"
    assert ctx.settings.get("tts")["provider"] == "crun"
    assert ctx.settings.get("model_hub")["assignments"]["tts"]["voice"] == "Cherry"


def test_apply_model_hub_waits_for_chat_engine_before_persisting(tmp_path, monkeypatch):
    ctx, gw = _Ctx(tmp_path), _Gateway()
    attempts = []

    def save(incoming):
        attempts.append(dict(incoming))
        assert ctx.settings.get("model_hub") is None
        if len(attempts) < 3:
            raise LegacyAPIError(503, "包内原引擎尚未就绪")

    monkeypatch.setattr(gw, "save_model", save)
    monkeypatch.setattr(api_mod.time, "sleep", lambda _: None)
    result = api_mod._apply_model_hub(ctx, gw, hub_mod.merge({"providers": []}, _relay_payload()))
    assert len(attempts) == 3
    assert result["written"] == ["chat", "image", "tts", "video"]
    assert ctx.settings.get("model_hub")["assignments"]["chat"]["provider"] == "my-relay"


def test_chat_write_rejection_is_not_retried_or_persisted(tmp_path, monkeypatch):
    ctx, gw = _Ctx(tmp_path), _Gateway()
    attempts = []

    def save(incoming):
        attempts.append(incoming)
        raise LegacyAPIError(400, "对话配置无效")

    monkeypatch.setattr(gw, "save_model", save)
    with pytest.raises(EngineError, match="对话配置无效"):
        api_mod._apply_model_hub(ctx, gw, hub_mod.merge({"providers": []}, _relay_payload()))
    assert len(attempts) == 1
    assert ctx.settings.get("model_hub") is None


def test_model_hub_save_waits_for_80_second_engine_startup(tmp_path, monkeypatch):
    ctx, gw = _Ctx(tmp_path), _Gateway()
    clock = {"seconds": 0.0}

    def sleep(seconds):
        clock["seconds"] += seconds

    def save(incoming):
        assert ctx.settings.get("model_hub") is None
        if clock["seconds"] < 80:
            raise LegacyAPIError(503, "包内原引擎尚未就绪")
        gw.chat_writes.append(dict(incoming))

    monkeypatch.setattr(api_mod.time, "monotonic", lambda: clock["seconds"])
    monkeypatch.setattr(api_mod.time, "sleep", sleep)
    monkeypatch.setattr(gw, "save_model", save)
    result = api_mod._apply_model_hub(ctx, gw, hub_mod.merge({"providers": []}, _relay_payload()))
    assert 80 <= clock["seconds"] <= 90
    assert len(gw.chat_writes) == 1
    assert result["written"] == ["chat", "image", "tts", "video"]
    assert ctx.settings.get("model_hub")["assignments"]["chat"]["provider"] == "my-relay"


def test_engine_wait_stops_at_deadline(monkeypatch):
    clock = {"seconds": 0.0}

    def sleep(seconds):
        clock["seconds"] += seconds

    def write():
        raise LegacyAPIError(503, "包内原引擎尚未就绪")

    monkeypatch.setattr(api_mod.time, "monotonic", lambda: clock["seconds"])
    monkeypatch.setattr(api_mod.time, "sleep", sleep)
    with pytest.raises(LegacyAPIError, match="尚未就绪"):
        api_mod._retry_legacy_ready(write, wait_seconds=1.2)
    assert clock["seconds"] == pytest.approx(1.2)


def test_apply_model_hub_does_not_persist_when_engine_rejects(tmp_path):
    ctx, gw = _Ctx(tmp_path), _Gateway(fail_on="video")
    hub = hub_mod.merge({"providers": []}, _relay_payload())
    with pytest.raises(EngineError, match="写入原引擎失败"):
        api_mod._apply_model_hub(ctx, gw, hub)
    assert ctx.settings.get("model_hub") is None   # 没生效就不报已保存


def test_apply_model_hub_without_engine_saves_locally_and_says_so(tmp_path):
    ctx, gw = _Ctx(tmp_path), _Gateway(attached=False)
    result = api_mod._apply_model_hub(ctx, gw, hub_mod.merge({"providers": []}, _relay_payload()))
    assert result["attached"] is False and gw.profile_writes == []
    assert ctx.settings.get("model_hub")["providers"][0]["id"] == "my-relay"


# ---------------- 旧配置迁移 ----------------

def test_legacy_four_cards_migrate_into_providers(tmp_path):
    s = Settings(tmp_path / "c.json")
    s.update({
        "llm": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": ""},
        "vlm": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-2.1-pro",
                "api_key": "vk-123456789"},
        "tts": {"provider": "crun", "base_url": "https://api.crun.ai", "model": "qwen3-tts/speech-synthesis",
                "voice": "Serena", "api_key": "ak_tts_123456789"},
        "video": {"provider": "crun", "base_url": "https://api.crun.ai", "api_key": "ak_tts_123456789",
                  "t2v_model": "bytedance/seedance2-5-t2v", "i2v_model": "bytedance/seedance2-5-i2v"},
    })
    hub = hub_mod.load(s)
    assert hub["migrated"] is True
    protocols = sorted(p["protocol"] for p in hub["providers"])
    assert protocols == ["crun", "openai", "openai"]          # 同地址同密钥的 Crun 合成一家
    a = hub["assignments"]
    assert a["tts"]["voice"] == "Serena"
    assert a["video_i2v"]["model"] == "bytedance/seedance2-5-i2v"
    chat = next(p for p in hub["providers"] if p["id"] == a["chat"]["provider"])
    assert chat["key_in_engine"] is True                      # 密钥只在原引擎里：投影用 *** 保留
    hub_mod.merge(hub, {**hub_mod.public(hub), "providers": [
        {**p, "api_key": ""} for p in hub_mod.public(hub)["providers"]]})


def test_migrated_engine_key_is_kept_not_wiped():
    hub = {"providers": [{"id": "chat", "name": "对话", "base_url": "https://api.deepseek.com/v1",
                          "protocol": "openai", "api_key": "", "api_key2": "", "key_in_engine": True,
                          "models": [{"id": "deepseek-chat", "kinds": ["chat"]}]},
                         {"id": "tts", "name": "配音", "base_url": "https://api.crun.ai", "protocol": "crun",
                          "api_key": "", "api_key2": "", "key_in_engine": True,
                          "models": [{"id": "qwen3-tts/speech-synthesis", "kinds": ["tts"]}]}],
           "assignments": {"chat": {"provider": "chat", "model": "deepseek-chat"},
                           "tts": {"provider": "tts", "model": "qwen3-tts/speech-synthesis", "voice": ""}}}
    plan = hub_mod.projection(hub)
    assert "api_key" not in plan["legacy_chat"]                # save_model 没 api_key = 保留
    assert plan["legacy_tts"]["profiles"][0]["key"] == "***"   # 原引擎 merge_keys: *** = 保留


# ---------------- 模型列表 ----------------

def test_fetch_models_private_protocol_returns_presets_without_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("私有协议不该发请求")
    monkeypatch.setattr(hub_mod.urllib.request.OpenerDirector, "open", boom)
    out = hub_mod.fetch_models("https://relay.example.com", "k", "crun", "ua")
    assert out["models"] == [] and any(p["id"] == "qwen3-tts/speech-synthesis" for p in out["presets"])


def test_model_protocol_overrides_provider_and_projection(monkeypatch):
    """一家中转站同时转发 OpenAI 与 Crun 时，协议按模型走，不把整家焊死。"""
    payload = _relay_payload()
    payload["providers"][0]["models"] = [
        {"id": "gpt-4o", "kinds": ["chat", "vision"], "protocol": "openai"},
        {"id": "bytedance/seedance2-5-t2v", "kinds": ["video_t2v"], "protocol": "crun"},
        {"id": "qwen3-tts/speech-synthesis", "kinds": ["tts"], "protocol": "crun"},
    ]
    payload["assignments"].update({
        "video_t2v": {"provider": "my-relay", "model": "bytedance/seedance2-5-t2v"},
        "tts": {"provider": "my-relay", "model": "qwen3-tts/speech-synthesis", "voice": "Cherry"},
    })
    hub = hub_mod.merge({"providers": []}, payload)
    plan = hub_mod.projection(hub)
    video = next(p for p in plan["legacy_video"]["profiles"] if p["name"].endswith("-t2v"))
    assert video["provider"] == "crun" and video["protocol"] == "crun"
    assert plan["legacy_tts"]["profiles"][0]["protocol"] == "crun_tts"
    assert plan["local"]["llm"]["base_url"] == "https://relay.example.com/v1"


def test_model_protocol_must_support_its_use():
    payload = _relay_payload()
    payload["providers"][1]["models"][1] = {
        "id": "bytedance/seedance2-5-t2v", "kinds": ["video_t2v"], "protocol": "openai"}
    with pytest.raises(hub_mod.HubError, match="不支持"):
        hub_mod.merge({"providers": []}, payload)


def test_fetch_models_optional_list_uses_crun_header(monkeypatch):
    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return b'{"data":[{"id":"bytedance/seedance2-5-t2v"}]}'

    seen = {}
    def fake(req, timeout=0):
        seen.update(url=req.full_url, key=req.get_header("X-api-key"),
                    auth=req.headers.get("Authorization"))
        return _Resp()

    monkeypatch.setattr(hub_mod.urllib.request.OpenerDirector, "open",
                        lambda self, req, timeout: fake(req, timeout))
    out = hub_mod.fetch_models("https://relay.example.com", "ak_test", "crun", "ua", list_models=True)
    assert seen == {"url": "https://relay.example.com/models", "key": "ak_test", "auth": None}
    assert out["models"] == [{"id": "bytedance/seedance2-5-t2v",
                              "kinds": ["video_t2v"], "protocol": "crun"}]


def test_public_presets_keep_deprecation_metadata():
    """界面靠 presets 里的 deprecated 画停用标签：公开接口要原样带出，且不能污染预设本体。"""
    out = hub_mod.public({"providers": []})
    openai = {m["id"]: m for m in out["presets"]["openai"]}
    assert openai["gpt-6-luna"]["kinds"] == ["chat", "vision"]
    assert openai["gpt-6.1-terra"]["kinds"] == ["chat", "vision"]
    assert openai["gpt-6.1-sol"]["kinds"] == ["chat", "vision"]
    assert openai["gpt-4o"]["deprecated"]["until"] == "2027-01-14"
    assert openai["tts-1"]["deprecated"]["until"] == "2027-01-06"
    crun = {m["id"]: m for m in out["presets"]["crun"]}
    assert crun["bytedance/seedance2-0-fast-t2v"]["kinds"] == ["video_t2v"]
    assert crun["bytedance/seedance2-0-fast-i2v"]["kinds"] == ["video_i2v"]
    # veo 3.1 fast / lite 六条腿的用途分类（r79）
    for mid, kinds in {
        "google/veo3-1-fast-t2v": ["video_t2v"],
        "google/veo3-1-fast-i2v": ["video_i2v"],
        "google/veo3-1-fast-r2v": ["video_r2v"],
        "google/veo3-1-lite-t2v": ["video_t2v"],
        "google/veo3-1-lite-i2v": ["video_i2v"],
        "google/veo3-1-lite-r2v": ["video_r2v"],
    }.items():
        assert crun[mid]["kinds"] == kinds
    # Gemini Omni 家族的用途分类（r80）：基础版只有文生 / 参考生，Flash 1.1 三条腿全挂
    for mid, kinds in {
        "google/gemini-omni": ["video_t2v", "video_r2v"],
        "google/gemini-omni-flash-1-1":
            ["video_t2v", "video_i2v", "video_r2v"],
    }.items():
        assert crun[mid]["kinds"] == kinds
    # Vidu Q4 Preview（r81）：图生 / 参考生各一条腿，没有文生
    assert crun["vidu/q4-preview-i2v"]["kinds"] == ["video_i2v"]
    assert crun["vidu/q4-preview-r2v"]["kinds"] == ["video_r2v"]
    assert crun["bytedance/seedance2-0-fast-r2v"]["kinds"] == ["video_r2v"]
    assert crun["bytedance/seedance2-0-mini-t2v"]["kinds"] == ["video_t2v"]
    assert crun["bytedance/seedance2-0-mini-i2v"]["kinds"] == ["video_i2v"]
    assert crun["bytedance/seedance2-0-mini-r2v"]["kinds"] == ["video_r2v"]
    # Seedance 1.5 Pro / 1.0 Lite（r82）：文生 / 图生各一条腿；
    # 1.0 Lite 的 r2v 页面字段说明与图生相同，语义存疑，不注册参考生。
    assert crun["bytedance/seedance1-5-pro-t2v"]["kinds"] == ["video_t2v"]
    assert crun["bytedance/seedance1-5-pro-i2v"]["kinds"] == ["video_i2v"]
    assert crun["bytedance/seedance1-0-lite-t2v"]["kinds"] == ["video_t2v"]
    assert crun["bytedance/seedance1-0-lite-i2v"]["kinds"] == ["video_i2v"]
    assert "bytedance/seedance1-0-lite-r2v" not in crun
    # Seedance 1.0 Pro / Pro Fast（r83）：文生 / 图生各一条腿，没有参考生。
    assert crun["bytedance/seedance1-0-pro-t2v"]["kinds"] == ["video_t2v"]
    assert crun["bytedance/seedance1-0-pro-i2v"]["kinds"] == ["video_i2v"]
    assert crun["bytedance/seedance1-0-pro-fast-t2v"]["kinds"] == ["video_t2v"]
    assert crun["bytedance/seedance1-0-pro-fast-i2v"]["kinds"] == ["video_i2v"]
    assert "bytedance/seedance1-0-pro-r2v" not in crun
    assert "bytedance/seedance1-0-pro-fast-r2v" not in crun
    # PixVerse v6-max / Agnes Video 2.5（r84）：PixVerse 文生 / 图生两条腿，
    # Agnes 文生 / 图生 / 参考生三条腿。
    assert crun["pixverse/v6-max-t2v"]["kinds"] == ["video_t2v"]
    assert crun["pixverse/v6-max-i2v"]["kinds"] == ["video_i2v"]
    assert crun["agnes/video-2-5-t2v"]["kinds"] == ["video_t2v"]
    assert crun["agnes/video-2-5-i2v"]["kinds"] == ["video_i2v"]
    assert crun["agnes/video-2-5-r2v"]["kinds"] == ["video_r2v"]
    # PixVerse v6 / 万相 3.0 Prime（r85）：两家都是文生 / 图生 / 参考生三条腿。
    assert crun["pixverse/v6-t2v"]["kinds"] == ["video_t2v"]
    assert crun["pixverse/v6-i2v"]["kinds"] == ["video_i2v"]
    assert crun["pixverse/v6-r2v"]["kinds"] == ["video_r2v"]
    assert crun["wan/3-0-prime-t2v"]["kinds"] == ["video_t2v"]
    assert crun["wan/3-0-prime-i2v"]["kinds"] == ["video_i2v"]
    assert crun["wan/3-0-prime-r2v"]["kinds"] == ["video_r2v"]
    assert crun["kling/o1-t2v"]["kinds"] == ["video_t2v"]
    assert crun["kling/o1-i2v"]["kinds"] == ["video_i2v"]
    assert crun["kling/o1-r2v"]["kinds"] == ["video_r2v"]
    assert crun["kling/v3-omni-t2v"]["kinds"] == ["video_t2v"]
    assert crun["kling/v3-omni-r2v"]["kinds"] == ["video_r2v"]
    assert crun["openai/sora2"]["kinds"] == ["video_t2v", "video_i2v"]
    assert crun["openai/sora2-pro"]["kinds"] == ["video_t2v", "video_i2v"]
    assert crun["kling/v4-f2v"]["kinds"] == ["video_i2v"]
    assert crun["kling/v4-r2v"]["kinds"] == ["video_r2v"]
    # Grok Imagine 只有文生与图生两条腿，没有参考生
    assert crun["grok-imagine/t2v"]["kinds"] == ["video_t2v"]
    assert crun["grok-imagine/i2v"]["kinds"] == ["video_i2v"]
    # Grok Imagine 1.5 预览两档都只做图生
    assert crun["grok-imagine-video-1.5-preview"]["kinds"] == ["video_i2v"]
    assert crun["grok-imagine-video-1.5-preview-official"]["kinds"] == ["video_i2v"]
    minimax = {m["id"]: m for m in out["presets"]["minimax"]}
    assert minimax["speech-2.8-hd"]["kinds"] == ["tts"]
    assert minimax["speech-2.8-turbo"]["kinds"] == ["tts"]
    assert minimax["MiniMax-Hailuo-2.3-Fast"]["kinds"] == ["video_i2v"]
    # H3 只有 V2 接口：V1 目录不许再挂它，否则用户选了会在发单前被引擎拒掉
    assert "MiniMax-H3" not in minimax
    dash = {m["id"]: m for m in out["presets"]["dashscope"]}
    # 万相 3.0 全能参考：一个模型同时承担文 / 图 / 参考生三种用途
    for mid in ("wan3.0-video", "wan3.0-video-prime"):
        assert dash[mid]["kinds"] == ["video_t2v", "video_i2v", "video_r2v"], mid
    assert dash["happyhorse-1.1-t2v"]["kinds"] == ["video_t2v"]
    assert dash["happyhorse-1.1-i2v"]["kinds"] == ["video_i2v"]
    assert dash["happyhorse-1.1-r2v"]["kinds"] == ["video_r2v"]
    # 百炼的可灵 Kling v3：turbo / v3 只有文与图生，omni 才有参考生
    assert dash["kling/kling-v3-turbo-video-generation"]["kinds"] == ["video_t2v", "video_i2v"]
    assert dash["kling/kling-v3-video-generation"]["kinds"] == ["video_t2v", "video_i2v"]
    assert dash["kling/kling-v3-omni-video-generation"]["kinds"] == [
        "video_t2v", "video_i2v", "video_r2v"]
    # 百炼托管的 MiniMax H3：官方图片只收公网 http(s)，三用都在（本地图发单前拦下）。
    assert dash["MiniMax/MiniMax-H3"]["kinds"] == [
        "video_t2v", "video_i2v", "video_r2v"]
    # 百炼托管的 Vidu 文生三档：图片同样只收公网地址。
    for mid in ("vidu/viduq3-pro_text2video", "vidu/viduq3-turbo_text2video",
                "vidu/viduq2_text2video"):
        assert dash[mid]["kinds"] == ["video_t2v"], mid
    # Vidu 图生六档 / 参考生七档：公网图地址可用。
    for mid in ("vidu/viduq3-pro-fast_img2video", "vidu/viduq3-pro_img2video",
                "vidu/viduq3-turbo_img2video", "vidu/viduq2-pro-fast_img2video",
                "vidu/viduq2-pro_img2video", "vidu/viduq2-turbo_img2video"):
        assert dash[mid]["kinds"] == ["video_i2v"], mid
    for mid in ("vidu/viduq3-ad_reference2video", "vidu/viduq3-drama_reference2video",
                "vidu/viduq3-mix_reference2video", "vidu/viduq3_reference2video",
                "vidu/viduq3-turbo_reference2video", "vidu/viduq2-pro_reference2video",
                "vidu/viduq2_reference2video"):
        assert dash[mid]["kinds"] == ["video_r2v"], mid
    assert dash["wan2.7-i2v"]["kinds"] == ["video_i2v"]
    assert dash["wan2.7-r2v"]["kinds"] == ["video_r2v"]
    # 2.6 / 2.5 文生用 size 像素（引擎按型号换形状），目录里可以选了
    assert dash["wan2.6-t2v"]["kinds"] == ["video_t2v"]
    assert dash["wan2.5-t2v-preview"]["kinds"] == ["video_t2v"]
    assert dash["wan2.6-i2v"]["kinds"] == ["video_i2v"]
    assert dash["wan2.6-r2v-flash"]["kinds"] == ["video_r2v"]
    mm2 = {m["id"]: m for m in out["presets"]["minimax_v2"]}
    for mid in ("MiniMax-H3", "MiniMax-H3-Highspeed", "MiniMax-H3-Lite", "MiniMax-H3-Max"):
        assert set(mm2[mid]["kinds"]) == {"video_t2v", "video_i2v", "video_r2v"}, mid
    mm2_proto = {p["id"]: p for p in out["protocols"]}["minimax_v2"]
    assert mm2_proto["uses"] == ["video_t2v", "video_i2v", "video_r2v"]
    assert mm2_proto["list_models"] is False
    assert mm2_proto["base_example"] == "https://api.minimax.cn"
    assert "legacy" not in mm2_proto, "公开接口不该带出内部投递映射"
    sf = {m["id"]: m for m in out["presets"]["siliconflow"]}
    assert sf["MiniMaxAI/MiniMax-H3"]["kinds"] == ["video_t2v", "video_i2v"]
    assert sf["Wan-AI/Wan2.2-T2V-A14B"]["deprecated"]["until"] == "2026-11-10"
    # 2026-11-03 公告点名文生与图生两支同日下线；图生这一档以前漏标
    assert sf["Wan-AI/Wan2.2-I2V-A14B"]["kinds"] == ["video_i2v"]
    assert sf["Wan-AI/Wan2.2-I2V-A14B"]["deprecated"]["until"] == "2026-11-10"
    sf_proto = {p["id"]: p for p in out["protocols"]}["siliconflow"]
    assert sf_proto["uses"] == ["video_t2v", "video_i2v"]
    assert sf_proto["list_models"] is True
    assert sf_proto["list_models_query"] == "type=video"
    out["presets"]["openai"][0]["kinds"].append("bogus")
    assert "bogus" not in hub_mod.MODEL_PRESETS["openai"][0]["kinds"]


def test_fetch_models_openai_guesses_kinds(monkeypatch):
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"data": [{"id": i} for i in (
                "gpt-4o", "deepseek-chat", "tts-1", "text-embedding-3-large", "gpt-4o-audio-preview")]}).encode()

    seen = {}

    def fake(req, timeout=0):
        seen["url"], seen["auth"] = req.full_url, req.headers.get("Authorization")
        return _Resp()

    monkeypatch.setattr(hub_mod.urllib.request.OpenerDirector, "open", lambda self, req, timeout: fake(req, timeout))
    out = hub_mod.fetch_models("relay.example.com/v1/", "sk-1", "openai", "ua")
    assert seen == {"url": "https://relay.example.com/v1/models", "auth": "Bearer sk-1"}
    kinds = {m["id"]: m["kinds"] for m in out["models"]}
    assert kinds["gpt-4o"] == ["chat", "vision"]
    assert kinds["deepseek-chat"] == ["chat"]
    assert kinds["tts-1"] == ["tts"]
    assert kinds["text-embedding-3-large"] == []
    assert "tts" not in kinds["gpt-4o-audio-preview"]


def test_guess_kinds_2026_image_models_are_not_chat():
    """图片模型走 images 接口：带家族名的（qwen-image / doubao-seedream）不拦就会被推成对话模型。"""
    for mid in ("gpt-image-2", "qwen-image-3", "doubao-seedream-5-0", "flux-2-pro",
                "nano-banana-pro", "imagen-4.0", "gemini-3-pro-image-preview"):
        assert hub_mod.guess_kinds(mid, "openai") == ["image"], mid
    # 万相图片文生图不能被当成视频（原先 `wan\d?` 没有词边界，wanx 撞上了 wan）
    assert hub_mod.guess_kinds("wanx2.1-t2i-turbo", "dashscope") == []


def test_guess_kinds_2026_video_families():
    for mid in ("ltx-video-0.9", "cogvideox-5b", "hunyuan-video", "pika-2.0", "wanx2.1-t2v-turbo"):
        assert "video_t2v" in hub_mod.guess_kinds(mid, "crun"), mid
    # 混元对话模型不能因为 hunyuan 被当成出片
    assert hub_mod.guess_kinds("hunyuan-lite", "crun") == []
    # 硅基流动 / MiniMax 现役视频档 H3（名字里没有 t2v/i2v 后缀），归到文/图生；
    # 同厂的 M2.7 是对话档，不能被 H 系规则带进来。
    assert hub_mod.guess_kinds("MiniMaxAI/MiniMax-H3", "siliconflow") == \
        ["video_t2v", "video_i2v"]
    assert hub_mod.guess_kinds("MiniMax-H3", "minimax") == ["video_t2v", "video_i2v"]
    assert hub_mod.guess_kinds("MiniMax-M2.7", "minimax") == []


def test_fetch_models_siliconflow_asks_for_video_type_and_filters(monkeypatch):
    """硅基流动的 /models 支持 ?type=video（2026-11-08 核对官方文档）。

    两个判据：请求地址带上过滤参数；就算服务端忽略参数把全量清单倒回来，
    也只把本协议用得上的视频模型交给界面，对话/向量模型不许写进视频目录。
    """

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"data": [{"id": i} for i in (
                "MiniMaxAI/MiniMax-H3",
                "Wan-AI/Wan2.2-T2V-A14B",
                "deepseek-ai/DeepSeek-V4-Flash",
                "Qwen/Qwen3-8B",
                "Qwen/Qwen3-Embedding-8B",
            )]}).encode()

    seen = {}

    def fake(req, timeout=0):
        seen["url"], seen["auth"] = req.full_url, req.headers.get("Authorization")
        return _Resp()

    monkeypatch.setattr(hub_mod.urllib.request.OpenerDirector, "open",
                        lambda self, req, timeout: fake(req, timeout))
    out = hub_mod.fetch_models("https://api.siliconflow.cn/v1", "sk-sf", "siliconflow", "ua")
    assert seen == {"url": "https://api.siliconflow.cn/v1/models?type=video",
                    "auth": "Bearer sk-sf"}
    assert {m["id"]: m["kinds"] for m in out["models"]} == {
        "MiniMaxAI/MiniMax-H3": ["video_t2v", "video_i2v"],
        "Wan-AI/Wan2.2-T2V-A14B": ["video_t2v"],
    }
    assert out["error"] is None
    assert any(p["id"] == "MiniMaxAI/MiniMax-H3" for p in out["presets"])


def test_rename_keeps_keys_but_endpoint_change_does_not():
    first = hub_mod.merge({}, _relay_payload())
    payload = hub_mod.public(first)
    p = payload["providers"][0]
    p.update(id="renamed", original_id="my-relay")
    for a in payload["assignments"].values():
        if a["provider"] == "my-relay":
            a["provider"] = "renamed"
    renamed = hub_mod.merge(first, payload)
    assert renamed["providers"][0]["api_key"] == first["providers"][0]["api_key"]
    p["base_url"] = "https://other.example.com/v1"
    changed = hub_mod.merge(first, payload)
    assert changed["providers"][0]["api_key"] == ""
    assert changed["providers"][0]["key_in_engine"] is False


@pytest.fixture
def hub_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from jiuri.server import JiuriService

    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("JIURI_SHELL_GATE", raising=False)
    svc = JiuriService(data_dir=str(tmp_path), allow_no_auth=True, start_worker=False)
    svc.settings.update({"model_hub": hub_mod.merge({}, _relay_payload())})
    calls = []

    def fetch(base, key, protocol, user_agent, list_models=None):
        calls.append((base, key, protocol, list_models))
        return {"models": [], "presets": [], "error": None}

    monkeypatch.setattr(hub_mod, "fetch_models", fetch)
    try:
        with TestClient(svc.app) as client:
            yield client, calls
    finally:
        svc.stop()


@pytest.mark.parametrize("change", [
    {}, {"base_url": "relay.example.com/v1/"},
    {"base_url": "https://other.example.com/v1"}, {"protocol": "crun"},
    {"clear_api_key": True},
    {"base_url": "https://other.example.com/v1", "api_key": "dummy-new-key"},
])
def test_fetch_saved_credentials_are_bound_to_endpoint(hub_client, change):
    client, calls = hub_client
    body = {"provider_id": "my-relay", "base_url": "https://relay.example.com/v1", "protocol": "openai", **change}
    response = client.post("/api/v1/settings/models/fetch", json=body)
    changed = change.get("base_url") == "https://other.example.com/v1"
    if changed and not change.get("api_key"):
        assert response.status_code == 422
        assert calls == []
    else:
        assert response.status_code == 200, response.text
        expected = "" if change.get("clear_api_key") else change.get("api_key", "sk-relay-123456789")
        assert calls[0][1] == expected


def test_fetch_replacement_key_wins_over_clear(hub_client):
    client, calls = hub_client
    response = client.post('/api/v1/settings/models/fetch', json={
        'provider_id': 'my-relay', 'base_url': 'https://relay.example.com/v1',
        'protocol': 'openai', 'clear_api_key': True, 'api_key': 'dummy-replacement'})
    assert response.status_code == 200
    assert calls[0][1] == 'dummy-replacement'


def test_image_profile_retries_startup_only(monkeypatch):
    class Gateway:
        attached = True
        attempts = 0

        def request(self, path):
            self.attempts += 1
            if self.attempts == 1:
                raise LegacyAPIError(503, '包内原引擎尚未就绪')
            return {'roles': {'image': 'image'}, 'profiles': [{'name': 'image', 'base_url': 'https://fixture.example/v1'}]}

    monkeypatch.setattr(api_mod.time, 'sleep', lambda seconds: None)
    gateway = Gateway()
    assert api_mod._legacy_image_profile(gateway)['name'] == 'image'
    assert gateway.attempts == 2


def test_image_profile_still_warming_returns_retryable_status(monkeypatch):
    class ColdGateway:
        attached = True

        def request(self, path):
            raise LegacyAPIError(503, '包内原引擎尚未就绪')

    monkeypatch.setattr(api_mod, '_retry_legacy_ready', lambda read, wait_seconds: read())
    with pytest.raises(LegacyAPIError) as error:
        api_mod._legacy_image_profile(ColdGateway())
    assert error.value.status == 503


def test_fetch_new_anonymous_provider_never_borrows_saved_key(hub_client):
    client, calls = hub_client
    response = client.post("/api/v1/settings/models/fetch", json={
        "provider_id": "public-models", "base_url": "https://public.example.com/v1", "protocol": "openai"})
    assert response.status_code == 200, response.text
    assert calls[0][:3] == ("https://public.example.com/v1", "", "openai")


def test_model_list_redirect_does_not_forward_credentials(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/models":
                self.send_response(302)
                self.send_header("Location", "http://localhost:%s/other" % self.server.server_port)
                self.end_headers()
            else:
                received.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"unexpected"}]}')

        def log_message(self, *args):
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = hub_mod.fetch_models("http://127.0.0.1:%s" % server.server_port,
                                      "dummy-redirect-key", "openai", "test", timeout=3)
        assert received == []
        assert result["error"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
