import copy
import importlib
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def video(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "legacy" / "app" / "src"))
    module = importlib.import_module("bch_video")
    profiles = importlib.import_module("bch_profiles")

    def unexpected(*args, **kwargs):
        pytest.fail("snapshot operation accessed mutable configuration or network")

    monkeypatch.setattr(module, "_endpoint", unexpected)
    monkeypatch.setattr(profiles, "list_profiles", unexpected)
    monkeypatch.setattr(module, "_URL_OPEN", unexpected)
    monkeypatch.setattr(module.urllib.request, "urlopen", unexpected)
    return module


@pytest.fixture
def endpoint():
    def make(kind="t2v", model="MiniMax-Hailuo-2.3", protocol="minimax", **changes):
        snapshot = {
            "base": "https://fixture.example/v1", "key": "fixture-private-key",
            "minimax": protocol == "minimax", "official": True,
            "pid": protocol, "host": "fixture.example", "proto": protocol,
            "profile": "frozen-profile", "kind": kind,
            "provider": "frozen-provider", "model": model,
        }
        snapshot.update(changes)
        return snapshot

    return make


@pytest.mark.parametrize("kind,model", [
    ("t2v", "T2V-01"), ("i2v", "I2V-01"), ("r2v", "S2V-01"),
])
def test_snapshot_uses_each_kind_and_keeps_input(video, endpoint, kind, model):
    snapshot = endpoint(kind, model)
    original = copy.deepcopy(snapshot)
    result = video.capability(kind=kind, endpoint_snapshot=snapshot)
    assert result["ready"] is True
    assert result["model"] == model
    assert result["endpoint"] == snapshot["base"]
    assert result["profile"] == snapshot["profile"]
    assert result["provider"] == snapshot["provider"]
    assert result["roles"] == {kind: {"profile": "frozen-profile", "provider": "minimax"}}
    assert result["profiles"] == ["frozen-profile"]
    assert result["provider_signature"] == video.provider_signature(kind, snapshot, model)
    assert "key" not in result
    assert snapshot["key"] not in json.dumps(result)
    assert snapshot == original


@pytest.mark.parametrize("kind", ["t2v", "i2v", "r2v"])
def test_snapshot_kind_supplies_default_model(video, endpoint, kind):
    snapshot = endpoint(kind, model="")
    result = video.capability(endpoint_snapshot=snapshot)
    assert result["model"] == video.MODELS[kind][0]
    assert result["provider_signature"] == video.provider_signature(kind, snapshot)
    assert list(result["roles"]) == [kind]


@pytest.mark.parametrize("kind,model", [
    ("t2v", "T2V-01"), ("i2v", "I2V-01"), ("r2v", "S2V-01"),
])
def test_explicit_kind_controls_default_and_signature(video, endpoint, kind, model):
    snapshot = endpoint("i2v", model="")
    result = video.capability(kind=kind, model=model, endpoint_snapshot=snapshot)
    assert result["model"] == model
    assert result["provider_signature"] == video.provider_signature(kind, snapshot, model)
    assert list(result["roles"]) == [kind]


@pytest.mark.parametrize("kind", ["t2v", "i2v", "r2v"])
@pytest.mark.parametrize("configured_model", ["configured-model", ""])
def test_override_supplies_custom_model(video, endpoint, kind, configured_model):
    snapshot = endpoint(kind, configured_model, official=False, minimax=False)
    result = video.capability(kind=kind, model="  request-model  ", endpoint_snapshot=snapshot)
    assert result["ready"] is True
    assert result["model"] == "request-model"
    assert result["provider_signature"] == video.provider_signature(kind, snapshot, "request-model")
    assert snapshot["model"] == configured_model


@pytest.mark.parametrize("kind", ["t2v", "i2v", "r2v"])
@pytest.mark.parametrize("protocol", ["minimax", "minimax_v2", "dashscope", "siliconflow", "crun"])
def test_snapshot_without_key_keeps_unready_contract(video, endpoint, kind, protocol):
    snapshot = endpoint(kind, "fixture-model", protocol, key="")
    result = video.capability(kind=kind, model="override-model", endpoint_snapshot=snapshot)
    assert result["ready"] is False
    assert result["auth"] is False
    assert result["model"] == ""
    assert result["provider_signature"] == ""
    assert result["resolution_values"] == []
    assert result["default_resolution"] == ""
    assert result["resolution_error"] == ""
    assert "没有密钥" in result["reason"]
    assert "key" not in result


def test_custom_snapshot_without_key_is_ready(video, endpoint):
    snapshot = endpoint(model="local-model", official=False, minimax=False, key="")
    result = video.capability(endpoint_snapshot=snapshot)
    assert result["ready"] is True
    assert result["auth"] is False
    assert result["model"] == "local-model"


@pytest.mark.parametrize("kind", ["t2v", "i2v", "r2v"])
def test_missing_custom_model_is_unready(video, endpoint, kind):
    snapshot = endpoint(kind, model="", official=False, minimax=False)
    result = video.capability(kind=kind, model=" ", endpoint_snapshot=snapshot)
    assert result["ready"] is False
    assert result["model"] == ""
    assert "需要模型名" in result["reason"]


@pytest.mark.parametrize("kind,model,protocol,resolution,values,default,constraints", [
    ("t2v", "T2V-01", "minimax", "720P", ["720P"], "720P", {"duration_values": [6]}),
    ("i2v", "MiniMax-Hailuo-02", "minimax", "512p", ["512P", "768P", "1080P"],
     "768P", {"duration_values": [6, 10]}),
    ("i2v", "MiniMax-Hailuo-02", "minimax", "1080p", ["512P", "768P", "1080P"],
     "768P", {"duration_values": [6]}),
    ("r2v", "S2V-01", "minimax", "", [], "", {"duration_values": [6, 10]}),
    ("t2v", "MiniMax-H3", "minimax_v2", "2K", ["768P", "2K"], "768P",
     {"duration_min": 4, "duration_max": 15}),
    ("i2v", "MiniMax-H3-Lite", "minimax_v2", "720P", ["480P", "768P"], "768P",
     {"duration_min": 4, "duration_max": 15}),
    ("r2v", "MiniMax-H3-Max", "minimax_v2", "480P", ["480P", "768P"], "768P",
     {"duration_min": 5, "duration_max": 15}),
])
def test_override_resolution_and_duration_share_snapshot(
        video, endpoint, kind, model, protocol, resolution, values, default, constraints):
    snapshot = endpoint(kind, "other-configured-model", protocol)
    result = video.capability(kind=kind, model=model, resolution=resolution, endpoint_snapshot=snapshot)
    checked = video.duration_constraints(kind, model, resolution, endpoint_snapshot=snapshot)
    assert result["model"] == model
    assert result["resolution_values"] == values
    assert result["default_resolution"] == default
    assert result["resolution_error"] == ""
    assert {field: result[field] for field in checked} == checked
    assert {field: checked[field] for field in constraints} == constraints


@pytest.mark.parametrize("protocol,model,resolution", [
    ("minimax", "MiniMax-Hailuo-02", "480P"),
    ("minimax_v2", "MiniMax-H3", "480P"),
    ("minimax_v2", "MiniMax-H3-Lite", "2K"),
])
def test_invalid_resolution_matches_generation_check(video, endpoint, protocol, model, resolution):
    snapshot = endpoint("i2v", "other-configured-model", protocol)
    result = video.capability(kind="i2v", model=model, resolution=resolution, endpoint_snapshot=snapshot)
    with pytest.raises(video.VideoError) as error:
        video.duration_constraints("i2v", model, resolution, endpoint_snapshot=snapshot)
    assert result["resolution_error"] == str(error.value)


@pytest.mark.parametrize("protocol,model,resolution,duration", [
    ("minimax", "MiniMax-Hailuo-2.3", "1080P", 10),
    ("minimax", "T2V-01", "720P", 10),
    ("minimax_v2", "MiniMax-H3-Max", "768P", 4),
    ("minimax_v2", "MiniMax-H3", "2K", 16),
])
def test_generation_rejects_duration_from_selected_model(
        video, endpoint, monkeypatch, tmp_path, protocol, model, resolution, duration):
    snapshot = endpoint("t2v", "other-configured-model", protocol)
    result = video.capability(kind="t2v", model=model, resolution=resolution, endpoint_snapshot=snapshot)
    checked = video.duration_constraints("t2v", model, resolution, endpoint_snapshot=snapshot)
    if "duration_values" in checked:
        assert duration not in result["duration_values"]
    else:
        assert duration < result["duration_min"] or duration > result["duration_max"]

    def unexpected_submit(*args, **kwargs):
        pytest.fail("invalid duration reached submission")

    monkeypatch.setattr(video, "_submit", unexpected_submit)
    with pytest.raises(video.VideoError):
        video.gen_video("t2v", "fixture prompt", str(tmp_path / "fixture.mp4"),
                        model=model, resolution=resolution, duration=duration,
                        log=lambda *args: None, endpoint_snapshot=snapshot)


@pytest.mark.parametrize("kind", ["t2v", "i2v", "r2v"])
def test_generation_receives_same_endpoint_and_override(video, endpoint, monkeypatch, tmp_path, kind):
    snapshot = endpoint(kind, "configured-model", official=False, minimax=False)
    result = video.capability(kind=kind, model="request-model", endpoint_snapshot=snapshot)
    captured = []

    def submit(body, log, submitted_kind, submitted_endpoint):
        captured.append((copy.deepcopy(body), submitted_kind, dict(submitted_endpoint)))
        return "fixture-task"

    monkeypatch.setattr(video, "_submit", submit)
    monkeypatch.setattr(video, "_wait", lambda *args, **kwargs: ("fixture-file", {}))
    monkeypatch.setattr(video, "_download_link", lambda *args, **kwargs: "fixture-download")
    monkeypatch.setattr(video, "_save", lambda url, dst, log, **kwargs: dst)
    output = str(tmp_path / "fixture.mp4")
    path, metadata = video.gen_video(
        kind, "fixture prompt", output, image="https://fixture.example/first.png",
        ref_image="https://fixture.example/ref.png", model=result["model"], duration=10,
        resolution="custom-tier", log=lambda *args: None, endpoint_snapshot=snapshot)
    body, submitted_kind, submitted_endpoint = captured[0]
    assert submitted_kind == kind
    assert submitted_endpoint == snapshot
    assert body["model"] == result["model"]
    assert body["resolution"] == "custom-tier"
    assert body["duration"] == 10
    assert metadata["endpoint"] == result["endpoint"]
    assert metadata["model"] == result["model"]
    assert path == output


@pytest.mark.parametrize("kind", [None, "t2v", "i2v", "r2v"])
def test_old_positional_call_keeps_roles(video, endpoint, monkeypatch, kind):
    profiles = importlib.import_module("bch_profiles")
    seen = []
    monkeypatch.setattr(video, "_endpoint", lambda requested: seen.append(requested) or endpoint())
    monkeypatch.setattr(profiles, "list_profiles", lambda domain: (
        {"old-profile": {"provider": "minimax"}}, {"t2v": "old-profile", "i2v": "old-profile"}))
    result = video.capability(lambda *args: None, kind, "768P")
    assert seen == [kind]
    assert result["ready"] is True
    assert result["profiles"] == ["old-profile"]
    assert result["roles"]["i2v"] == {"profile": "old-profile", "provider": "minimax"}


def test_unknown_kind_is_rejected(video, endpoint):
    with pytest.raises(video.VideoError, match="未知视频生成类型"):
        video.capability(kind="unknown", endpoint_snapshot=endpoint())
