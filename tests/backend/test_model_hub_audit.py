from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

from jiuri import model_hub as hub
from jiuri.config import Settings

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"))


def payload(protocol="openai", models=None, assignments=None, **fields):
    return {"providers": [{"id": "relay", "name": "陌生中转", "protocol": protocol,
                           "base_url": "https://unseen.example/proxy/v1", "models": models or [],
                           **fields}], "assignments": assignments or {}}


@pytest.fixture(autouse=True)
def block_supplier_requests(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("专项审计禁止真实供应商请求")

    monkeypatch.setattr(hub.urllib.request.OpenerDirector, "open", blocked)


@pytest.mark.parametrize("protocol", ["sapi", "ali_nls", "tc3"])
def test_modelless_tts_roundtrips_and_resolves(protocol, tmp_path, monkeypatch):
    import bch_profiles as profiles

    incoming = payload(protocol, assignments={"tts": {"provider": "relay", "model": "", "voice": "fixture"}},
                       api_key="dummy-primary", api_key2="dummy-secondary")
    if protocol == "sapi":
        incoming["providers"][0]["base_url"] = ""
    settings = Settings(tmp_path / "config.json")
    current = hub.merge({}, incoming)
    for iteration in range(2):
        settings.update({"model_hub": current})
        current = hub.merge(hub.load(settings), hub.public(hub.load(settings)))
        plan = hub.projection(current)
        body = plan["legacy_tts"]
        monkeypatch.setattr(profiles, "list_profiles", lambda domain: ({}, {}))
        stored, roles = profiles.merge_keys("tts", body["profiles"], body["delete"], body["roles"])
        monkeypatch.setattr(profiles, "list_profiles", lambda domain: (stored, roles))
        resolved = profiles.resolve("tts", role="default")
        assert profiles.protocol_of(resolved) == protocol
        assert resolved["model"] == plan["local"]["tts"]["model"] == ""


@pytest.mark.parametrize("list_protocol", ["grpc", "sapi", "ali_nls", "tc3"])
def test_save_rejects_unimplemented_list_protocol(list_protocol):
    with pytest.raises(hub.HubError, match="列表"):
        hub.merge({}, payload(list_protocol=list_protocol, list_models=True))


@pytest.mark.parametrize("field", ["api_key", "api_key2"])
def test_replacement_key_takes_precedence_over_clear(field):
    current = hub.merge({}, payload(**{field: "dummy-original"}))
    incoming = payload(**{field: "dummy-replacement", "clear_" + field: True})
    updated = hub.merge(current, incoming)
    assert updated["providers"][0][field] == "dummy-replacement"
    incoming["providers"][0][field] = ""
    assert hub.merge(updated, incoming)["providers"][0][field] == ""


@pytest.mark.parametrize("base", [
    "https://", "https:///v1", "https://relay.example:bad/v1", "https://relay.example:70000/v1",
    "https://[bad/v1", "https://user:pass@relay.example/v1", "https://relay.example/v1?token=dummy",
    "https://relay.example/v1#fragment", "https://relay.example/a b", "https://relay.example/\npath",
    "https://relay.example\\@other.example/v1",
    "https://relay.example/proxy/api/v1/client/job/CreateTask",
    "https://relay.example/proxy/api/v1/client/job/TaskInfo/",
    "https://relay.example/v1/chat/completions", "https://relay.example/v1/audio/speech",
    "https://relay.example/v1/images/generations",
])
def test_save_and_fetch_reject_invalid_or_operation_base(base):
    with pytest.raises(hub.HubError, match="地址"):
        hub.merge({}, payload(base_url=base))
    result = hub.fetch_models(base, "dummy-key", "openai", "audit")
    assert result["error"] and "地址" in result["error"]


def test_valid_forwarding_prefix_is_preserved():
    incoming = payload(base_url="unseen.example:8443/forward/vendor/v1/")
    provider = hub.merge({}, incoming)["providers"][0]
    assert provider["base_url"].rstrip("/") == "https://unseen.example:8443/forward/vendor/v1"


@pytest.mark.parametrize("protocol", ["missing", "sapi", "tc3", "ali_nls"])
def test_fetch_rejects_unknown_or_unimplemented_list_format(protocol):
    result = hub.fetch_models("https://relay.example", "dummy", protocol, "audit", list_models=True)
    assert result["error"] and "列表" in result["error"]


def test_openai_list_keeps_video_classification_and_deduplicates(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"data": [{"id": name} for name in
                ("seedance-t2v", "seedance-t2v", "seedance-i2v", "kling-r2v", "gpt-image-1", "tts-1")]}).encode()

    monkeypatch.setattr(hub.urllib.request.OpenerDirector, "open", lambda *args, **kwargs: Response())
    result = hub.fetch_models("https://unseen.example/proxy/v1", "dummy", "openai", "audit")
    assert result["error"] is None
    assert {model["id"]: model["kinds"] for model in result["models"]} == {
        "seedance-t2v": ["video_t2v"], "seedance-i2v": ["video_i2v"], "kling-r2v": ["video_r2v"],
        "gpt-image-1": ["image"], "tts-1": ["tts"],
    }
    assert len(result["models"]) == 5


def test_disabled_list_survives_public_reload_and_omitted_fields():
    current = hub.merge({}, payload("crun", list_protocol="openai", list_models=False))
    incoming = copy.deepcopy(current)
    incoming["providers"][0].pop("list_models")
    incoming["providers"][0].pop("list_protocol")
    updated = hub.public(hub.merge(current, incoming))["providers"][0]
    assert updated["list_models"] is False
    assert updated["list_protocol"] == "openai"
    assert hub.public(hub.merge({}, payload("crun")))["providers"][0]["list_models"] is False


@pytest.mark.parametrize("patch", [
    {"providers": "bad"}, {"providers": {}}, {"assignments": []},
])
def test_malformed_payload_is_a_validation_error(patch):
    with pytest.raises(hub.HubError):
        hub.merge({}, {**payload(), **patch})


@pytest.mark.parametrize("field,value", [
    ("list_models", "false"), ("clear_api_key", "false"), ("models", "model"),
    ("models", [{"id": "a", "kinds": "chat"}]),
    ("models", [{"id": "a", "kinds": ["embedding"]}]),
    ("models", [{"id": "a", "protocol": "openai"}, {"id": "a", "protocol": "crun"}]),
])
def test_malformed_provider_is_a_validation_error(field, value):
    with pytest.raises(hub.HubError):
        hub.merge({}, payload(**{field: value}))


def test_network_model_cannot_use_empty_sapi_endpoint():
    with pytest.raises(hub.HubError, match="地址"):
        hub.merge({}, payload("sapi", base_url="", models=[
            {"id": "private-chat", "protocol": "openai", "kinds": ["chat"]}]))


def test_minimax_v2_legacy_migration_retains_model_and_protocol(tmp_path):
    settings = Settings(tmp_path / "config.json")
    settings.update({"video": {"provider": "minimax_v2", "base_url": "https://unseen.example",
                               "api_key": "dummy-video", "t2v_model": "MiniMax-H3"}})
    current = hub.merge(hub.load(settings), hub.public(hub.load(settings)))
    plan = hub.projection(current)
    assert plan["local"]["video"]["protocol"] == "minimax_v2"
    assert plan["local"]["video"]["model"] == "MiniMax-H3"
    assert plan["legacy_video"]["profiles"][0]["protocol"] == "minimax_v2"


@pytest.mark.parametrize("spec", hub.PROTOCOLS, ids=lambda spec: spec["id"])
def test_each_protocol_projects_every_supported_use_on_unknown_relay(spec):
    import bch_profiles as profiles

    for use in spec["uses"]:
        model_id = "private-model" if hub.protocol_needs_model(spec["id"]) else ""
        current = hub.merge({}, payload(spec["id"], models=[
            {"id": model_id, "kinds": [use]}] if model_id else [],
            assignments={use: {"provider": "relay", "model": model_id}}, api_key="dummy-key",
            api_key2="dummy-secondary"))
        plan = hub.projection(current)
        if use == "tts" or use.startswith("video_"):
            domain = "tts" if use == "tts" else "video"
            selected = plan["legacy_" + domain]["profiles"][0 if domain == "tts" else
                list(hub.VIDEO_ROLE_OF).index(use)]
            assert (selected["provider"], selected["protocol"]) == spec["legacy"][domain]
            assert profiles.protocol_of({"domain": domain, **selected}) == selected["protocol"]
        else:
            section = {"chat": "llm", "vision": "vlm", "image": "image"}[use]
            assert plan["local"][section]["model"] == model_id
