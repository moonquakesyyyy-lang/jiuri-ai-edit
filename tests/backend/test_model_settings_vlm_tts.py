# -*- coding: utf-8 -*-
"""模型设置里新增的两块：视频大模型（VLM）与配音大模型（TTS）。

盯三件事：
1. 密钥只回掩码，明文不出后端；
2. 视觉模型配置真的变成分析器子进程的 REA_VLM_*（否则"界面上配了、分析时没用"）；
3. 配音配置写进的是原引擎的配音档案，而不是另存一份没人用的本地配置。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from jiuri.config import DEFAULTS, Settings, _mask  # noqa: E402


def _settings(tmp_path: Path) -> Settings:
    return Settings(tmp_path / "config.json")


# ---------------- 密钥掩码 ----------------

def test_mask_never_leaks_short_or_long_keys():
    assert _mask("") == ""
    assert _mask("short") == "*****"
    # 长密钥：头 4 + 尾 4，中间打星，原文不出现在掩码里
    masked = _mask("sk-abcdefghijklmnop")
    assert masked.startswith("sk-a") and masked.endswith("mnop")
    assert "efghijkl" not in masked


def test_public_blanks_both_new_sections(tmp_path):
    settings = _settings(tmp_path)
    settings.update({"vlm": {"base_url": "https://v.example/v1", "api_key": "vk-secret-123456",
                             "model": "gpt-4o"},
                     "tts": {"provider": "bailian", "api_key": "tk-secret-123456",
                             "api_key2": "group-abcdefgh"}})
    public = settings.public()
    # 明文绝不出后端
    assert public["vlm"]["api_key"] == ""
    assert public["tts"]["api_key"] == ""
    assert public["tts"]["api_key2"] == ""
    # 但界面要能知道"配了没配"以及掩码
    assert public["vlm"]["api_key_set"] is True
    assert public["tts"]["api_key_set"] is True
    assert public["tts"]["api_key2_set"] is True
    assert "secret" not in public["vlm"]["api_key_masked"]
    assert public["vlm"]["api_key_masked"].endswith("3456")


def test_public_keeps_plaintext_out_even_when_unset(tmp_path):
    public = _settings(tmp_path).public()
    assert public["vlm"]["api_key_set"] is False
    assert public["tts"]["api_key2_set"] is False


# ---------------- 视觉模型 → 分析器环境变量 ----------------

def test_vlm_env_empty_until_complete(tmp_path):
    settings = _settings(tmp_path)
    assert settings.vlm_env() == {}
    # 只填两项不算配好：缺模型名就没有意义，不半配
    settings.update({"vlm": {"base_url": "https://v.example/v1", "api_key": "k-123456789"}})
    assert settings.vlm_env() == {}


def test_vlm_env_translates_to_upstream_names(tmp_path):
    settings = _settings(tmp_path)
    settings.update({"vlm": {"base_url": "https://api.example.com/v1/", "api_key": "k-123456789",
                             "model": "gpt-4o", "media": "frames", "timeout_seconds": 240}})
    env = settings.vlm_env()
    assert env == {
        "REA_VLM_BASE_URL": "https://api.example.com/v1",   # 尾斜杠要去掉，上游自己拼 /chat/completions
        "REA_VLM_API_KEY": "k-123456789",
        "REA_VLM_MODEL": "gpt-4o",
        "REA_VLM_MEDIA": "frames",
        "REA_VLM_TIMEOUT": "240",
    }


def test_vlm_env_ignores_bogus_media_and_tiny_timeout(tmp_path):
    settings = _settings(tmp_path)
    settings.update({"vlm": {"base_url": "https://e/v1", "api_key": "k-123456789",
                             "model": "m", "media": "garbage", "timeout_seconds": 1}})
    env = settings.vlm_env()
    assert "REA_VLM_MEDIA" not in env        # 非法取值不猜，交回上游默认
    assert "REA_VLM_TIMEOUT" not in env      # 1 秒必然超时，不写进去


def test_defaults_have_the_new_sections():
    assert "vlm" in DEFAULTS and "tts" in DEFAULTS
    assert DEFAULTS["vlm"]["api_key"] == ""
    assert DEFAULTS["tts"]["provider"] == "openai"


# ---------------- 分析服务把配置灌进子进程 ----------------

def test_analysis_service_injects_vlm_env(monkeypatch, tmp_path):
    from jiuri.analysis import runner as runner_mod
    from jiuri.analysis import service as service_mod

    settings = _settings(tmp_path)
    settings.update({"vlm": {"base_url": "https://api.example.com/v1",
                             "api_key": "k-123456789", "model": "gpt-4o"}})

    fake = runner_mod.RunnerConfig(
        python=str(tmp_path / "python.exe"),
        source_root=tmp_path,
        env_extra={},
    )
    monkeypatch.setattr(runner_mod, "resolve_config", lambda **kw: fake)
    service = service_mod.AnalysisService(assets=None, settings=settings)
    config = service.configured()
    assert config is not None
    assert config.env_extra["REA_VLM_MODEL"] == "gpt-4o"
    # 真的进到子进程环境里（env() 才是一锤定音的那一层）
    env = config.env()
    assert env["REA_VLM_BASE_URL"] == "https://api.example.com/v1"


def test_analysis_service_keeps_existing_env_extra(monkeypatch, tmp_path):
    from jiuri.analysis import runner as runner_mod
    from jiuri.analysis import service as service_mod

    settings = _settings(tmp_path)
    settings.update({"vlm": {"base_url": "https://e/v1", "api_key": "k-123456789", "model": "m"}})
    fake = runner_mod.RunnerConfig(
        python=str(tmp_path / "python.exe"), source_root=tmp_path,
        env_extra={"JIURI_KEEP": "1"},
    )
    monkeypatch.setattr(runner_mod, "resolve_config", lambda **kw: fake)
    config = service_mod.AnalysisService(assets=None, settings=settings).configured()
    assert config.env_extra["JIURI_KEEP"] == "1"
    assert config.env_extra["REA_VLM_MODEL"] == "m"


# ---------------- 配音 → 原引擎档案 ----------------

def test_apply_tts_settings_writes_legacy_profile(tmp_path):
    from jiuri import api as api_mod

    calls: list[tuple] = []

    class FakeGateway:
        attached = True

        def request(self, path, method="GET", body=None, timeout=30, query=None):
            calls.append((path, method, body))
            if method == "GET":
                return {"profiles": [], "roles": {}}
            return {"ok": True}

    class Ctx:
        def __init__(self):
            self.settings = _settings(tmp_path)

    ctx = Ctx()
    ctx.__dict__["_tts_gateway"] = FakeGateway()
    tts, error = api_mod._apply_tts_settings(
        ctx, {"provider": "bailian", "base_url": "https://dashscope.aliyuncs.com",
              "model": "qwen3-tts-flash", "voice": "Cherry", "api_key": "sk-new"})
    assert error == ""
    assert tts["provider"] == "bailian"
    assert tts["api_key"] == "sk-new"
    path, method, body = calls[-1]
    assert path == "/api/settings/profiles" and method == "PUT"
    assert body["domain"] == "tts"
    profile = body["profiles"][0]
    assert profile["name"] == api_mod.TTS_PROFILE_NAME
    assert profile["key"] == "sk-new"
    # 角色默认指向这条档案，出片时才真的用它
    assert body["roles"] == {"default": api_mod.TTS_PROFILE_NAME}


def test_apply_tts_settings_keeps_old_key_when_blank(tmp_path):
    from jiuri import api as api_mod

    calls: list[dict] = []

    class FakeGateway:
        attached = True

        def request(self, path, method="GET", body=None, timeout=30, query=None):
            calls.append(body)
            if method == "GET":
                return {"profiles": [], "roles": {}}
            return {"ok": True}

    class Ctx:
        def __init__(self):
            self.settings = _settings(tmp_path)

    ctx = Ctx()
    ctx.__dict__["_tts_gateway"] = FakeGateway()
    api_mod._apply_tts_settings(ctx, {"provider": "openai", "voice": "nova"})
    # 用户没填新密钥时送 `***`，原引擎据此保留已存的真值（不能洗掉）
    assert calls[-1]["profiles"][0]["key"] == "***"
    assert calls[-1]["profiles"][0]["key2"] == "***"


def test_apply_tts_settings_normalizes_unknown_provider(tmp_path):
    """协议不写死：不认识的协议名按通用腿（OpenAI 兼容 /audio/speech）处理，不报错拦人。"""
    from jiuri import api as api_mod

    class Ctx:
        def __init__(self):
            self.settings = _settings(tmp_path)

    tts, error = api_mod._apply_tts_settings(Ctx(), {"provider": "some-relay-xyz"})
    assert error == ""
    assert tts["provider"] == "openai"
    assert tts["provider_normalized_from"] == "some-relay-xyz"


def test_apply_tts_settings_accepts_crun_qwen3_tts(tmp_path):
    """Crun 聚合站也有配音（Qwen3-TTS），它走自家 CreateTask 协议，不是 OpenAI 兼容。"""
    from jiuri import api as api_mod

    calls = []

    class FakeGateway:
        attached = True

        def request(self, path, method="GET", body=None, timeout=30, query=None):
            calls.append(body)
            if method == "GET":
                return {"profiles": [], "roles": {}}
            return {"ok": True}

    class Ctx:
        def __init__(self):
            self.settings = _settings(tmp_path)

    ctx = Ctx()
    ctx.__dict__["_tts_gateway"] = FakeGateway()
    tts, error = api_mod._apply_tts_settings(
        ctx,
        {"provider": "crun", "base_url": "https://api.crun.ai",
         "model": "qwen3-tts/speech-synthesis", "voice": "Cherry", "api_key": "ak-123456789"},
    )
    assert error == ""
    assert tts["provider"] == "crun"
    assert tts["model"] == "qwen3-tts/speech-synthesis"
    assert tts["voice"] == "Cherry"
    # 落进原引擎配音档案的 provider 名必须是 crun（bch_profiles 里才有对应协议腿）
    assert calls[-1]["profiles"][0]["provider"] == "crun"
    assert calls[-1]["profiles"][0]["model"] == "qwen3-tts/speech-synthesis"


def test_apply_tts_settings_without_legacy_engine_does_not_raise(tmp_path):
    from jiuri import api as api_mod

    class DetachedGateway:
        attached = False

    class Ctx:
        def __init__(self):
            self.settings = _settings(tmp_path)

    ctx = Ctx()
    ctx.__dict__["_tts_gateway"] = DetachedGateway()
    tts, error = api_mod._apply_tts_settings(ctx, {"provider": "openai", "api_key": "k-123456789"})
    # 原引擎没起来时只存本地，不谎称写进去了
    assert error == ""
    assert tts["api_key"] == "k-123456789"
    assert "profile" not in tts
