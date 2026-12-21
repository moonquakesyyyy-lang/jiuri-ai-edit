# -*- coding: utf-8 -*-
"""模型档案与混剪音频处理接口的契约测试。

原则同 conftest：不 mock ffmpeg。音频接口必须真的产出一个能 probe 的文件，
失败必须如实回 4xx/5xx，不能返回「已完成」。
"""
from __future__ import annotations

from pathlib import Path


def test_models_list_shape(api) -> None:
    status, body, _ = api.get("/api/v1/models/list")
    assert status == 200, body
    # 测试环境不启用包内原引擎：必须是 attached=false 的明确降级，而不是抛错。
    assert body["attached"] is False
    assert body["ok"] is False
    assert body["profiles"] == []
    assert isinstance(body.get("reason"), str) and body["reason"]
    ids = [p["id"] for p in body["presets"]]
    assert "deepseek" in ids and "custom" in ids


def test_models_list_requires_token(api) -> None:
    status, body, _ = api.get("/api/v1/models/list", token="")
    assert status == 401, body


def test_models_save_rejects_blank_name(api) -> None:
    status, body, _ = api.post("/api/v1/models/save", {"name": "  "})
    assert status == 400, body


def test_models_save_rejects_bad_endpoint(api) -> None:
    status, body, _ = api.post("/api/v1/models/save",
                               {"name": "自建", "base_url": "ftp://x/y"})
    assert status == 400, body


def test_models_save_without_engine_is_explicit(api) -> None:
    status, body, _ = api.post("/api/v1/models/save",
                               {"name": "自建", "base_url": "https://api.example.com/v1"})
    assert status == 503, body


def test_audio_profiles(api) -> None:
    status, body, _ = api.get("/api/v1/remix/audio/profiles")
    assert status == 200, body
    presets = {p["id"]: p for p in body["presets"]}
    assert set(presets) == {"original", "voice_clear", "voice_priority"}
    assert presets["voice_clear"]["duck_bgm"] is True
    assert presets["voice_clear"]["duck_db"] == -12.0
    assert presets["original"]["duck_bgm"] is False


def test_audio_process_requires_inputs(api) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {"input_paths": []})
    assert status == 400, body


def test_audio_process_missing_file_is_reported_not_faked(api, tmp_path: Path) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "input_paths": [str(tmp_path / "不存在.mp4")],
    })
    assert status == 200, body
    assert body["done"] == 0 and body["ok"] is False
    assert body["failed"] and body["failed"][0]["code"] == "E_ASSET_MISSING"
    assert body["processed"] == []


def test_audio_process_normalizes_real_clip(api, media) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "input_paths": [str(media["a"])],
        "preset": "original",
        "normalize": True,
        "target_lufs": -16,
        "validate_voice": True,
    }, timeout=300)
    assert status == 200, body
    assert body["ok"] is True, body
    assert body["done"] == 1 and body["failed"] == []
    item = body["processed"][0]
    out = Path(item["output"])
    assert out.is_file() and out.stat().st_size > 1024
    assert out.parent == Path(body["output_dir"])
    # 两遍 loudnorm：处理前有测量值，处理后贴近目标（±3 LU 是合理的收敛带）
    assert item["loudness_before"] is not None
    assert item["loudness_after"] is not None
    assert abs(item["loudness_after"] - (-16)) <= 3.0
    assert item["has_video"] is True          # 视频轨保留
    assert item["duck_applied"] is False
    assert isinstance(item["silence_segments"], list)


def test_audio_process_duck_bgm(api, media) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "input_paths": [str(media["a"])],
        "normalize": False,
        "duck_bgm": True,
        "duck_level": -12,
        "bgm_path": str(media["b"]),
        "validate_voice": False,
    }, timeout=300)
    assert status == 200, body
    assert body["ok"] is True, body
    item = body["processed"][0]
    assert item["duck_applied"] is True
    assert item["duck_db"] == -12.0
    assert item["duck_mode"] == "approximate"
    assert Path(item["output"]).is_file()
    # 不压响度时不谎报测量值
    assert item["loudness_after"] is None


def test_audio_process_marks_missing_bgm_as_not_ducked(api, media) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "input_paths": [str(media["a"])],
        "normalize": False,
        "duck_bgm": True,
        "bgm_path": "",
    }, timeout=300)
    assert status == 200, body
    item = body["processed"][0]
    assert item["duck_applied"] is False and item["duck_mode"] == "off"


def test_audio_process_rejects_missing_bgm_file(api, media, tmp_path: Path) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "input_paths": [str(media["a"])],
        "duck_bgm": True,
        "bgm_path": str(tmp_path / "没有这个.mp3"),
    })
    assert status == 400, body


def test_audio_process_rejects_silent_input(api, media) -> None:
    status, body, _ = api.post("/api/v1/remix/audio/process", {
        "input_paths": [str(media["noaudio"])],
    }, timeout=300)
    assert status == 200, body
    assert body["done"] == 0
    assert body["failed"][0]["code"] == "E_ASSET_NO_AUDIO"
