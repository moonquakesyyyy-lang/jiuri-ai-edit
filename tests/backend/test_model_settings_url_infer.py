# -*- coding: utf-8 -*-
"""模型设置：按接入地址推断 provider + provider_normalized_from 的透出。

为什么要有这组：用户在「服务商」那格填自己的叫法（`my-relay`、随手打的错字），
而真正决定协议腿的是地址。以前只认白名单 provider 名，填了 Crun 地址却写了个陌生
provider 名 → 被静默降级到 OpenAI 兼容腿 → 对着 Crun 私有接口发 /audio/speech → 404。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from jiuri import api as api_mod  # noqa: E402
from jiuri import models as models_mod  # noqa: E402
from jiuri.config import Settings  # noqa: E402


def _settings(tmp_path: Path) -> Settings:
    return Settings(tmp_path / "config.json")


class _Ctx:
    """最小 AppContext 替身：只需要 settings（原引擎没起来时函数自己会早退）。"""

    def __init__(self, tmp_path: Path):
        self.settings = _settings(tmp_path)


class _FakeGateway:
    attached = True

    def __init__(self):
        self.calls = []

    def request(self, path, method="GET", body=None, timeout=30, query=None):
        self.calls.append((path, method, body))
        if method == "GET":
            return {"profiles": [], "roles": {}}
        return {"ok": True}


# ---------------- 按地址认厂 ----------------

def test_infer_provider_by_url_variants():
    """带 scheme / 裸域名 / 大小写都要能认出来，认不出就返回空串。"""
    infer = models_mod.infer_provider_by_url
    assert infer("https://api.crun.ai") == "crun"
    assert infer("https://api.crun.ai/v1") == "crun"
    assert infer("api.crun.ai") == "crun"
    assert infer("https://API.CRUN.AI") == "crun"
    # 视频域原引擎还登记了 crun.ai；配音域没有，就不能认（认了原引擎也会降级）
    assert infer("https://crun.ai", "video") == "crun"
    assert infer("https://crun.ai", "tts") == ""
    assert infer("https://my-relay.example.com/v1") == ""
    assert infer("") == ""
    assert infer("不是地址") == ""


def test_infer_provider_rejects_lookalike_hosts():
    """只认官方域名及其子域：子串命中会把别家主机认成 crun。

    反例实测过：crunch.example.com 被认成 crun 写进档案，原引擎随后又判它
    「不是官方主机」落到 openai 通用腿 —— 档案与实际协议两头对不上，「原填写」提示也丢了。
    """
    infer = models_mod.infer_provider_by_url
    for host in ("https://crunch.example.com", "https://mycrun.example.com",
                 "https://api.crun.ai.evil.com", "https://notcrun.ai", "https://[bad"):
        assert infer(host) == "", host


def test_url_infer_agrees_with_legacy_official_hosts():
    """设置层「认成 crun」的地址，原引擎必须也判官方主机、走 crun 私有协议；反之亦然。"""
    sys.path.insert(0, str(ROOT / "legacy" / "app" / "src"))
    import bch_profiles as PF

    expect_native = {"tts": "crun_tts", "video": "crun"}
    for domain in ("tts", "video"):
        for url in ("https://api.crun.ai", "api.crun.ai", "https://crun.ai", "https://x.api.crun.ai",
                    "https://crunch.example.com", "https://my-relay.example.com"):
            provider, _ = models_mod.normalize_provider(domain, "custom", url)
            stored = models_mod.normalize_base_url(url)
            native = PF._official(PF.spec(domain, "crun"), stored)
            assert (provider == "crun") == native, (domain, url)
            if provider == "crun":
                assert PF.protocol_of({"domain": domain, "provider": provider,
                                       "base_url": stored}) == expect_native[domain], (domain, url)


def test_url_provider_hosts_match_legacy_host_table():
    """设置层的官方主机表必须是原引擎 hosts 的原样子集，不能自己多认一个。"""
    sys.path.insert(0, str(ROOT / "legacy" / "app" / "src"))
    import bch_profiles as PF

    for domain, rows in models_mod.URL_PROVIDER_HOSTS.items():
        for host, provider in rows:
            assert host in PF.spec(domain, provider)["hosts"], (domain, host)


def test_bare_host_is_stored_with_scheme(tmp_path):
    """裸域名入库前补 https://：否则认得出、发不出（unknown url type）。"""
    tts, error = api_mod._apply_tts_settings(
        _Ctx(tmp_path), {"provider": "crun", "base_url": "api.crun.ai"})
    assert error == ""
    assert tts["base_url"] == "https://api.crun.ai"
    video, error = api_mod._apply_video_settings(
        _Ctx(tmp_path), {"provider": "crun", "base_url": "api.crun.ai/api/v1"})
    assert error == ""
    assert video["base_url"] == "https://api.crun.ai/api/v1"
    # 空地址保持空（= 用该家默认官方地址），不能被补成 https://
    tts, _ = api_mod._apply_tts_settings(_Ctx(tmp_path), {"provider": "crun", "base_url": ""})
    assert tts["base_url"] == ""


def test_provider_whitelist_is_single_source():
    """白名单只在 models.py 一处定义：新增协议不该再去 api.py 改字面量。"""
    assert "crun" in models_mod.TTS_PROVIDERS
    assert "crun" in models_mod.VIDEO_PROVIDERS
    assert models_mod.TTS_PROVIDERS["crun"] == "crun_tts"
    assert models_mod.VIDEO_PROVIDERS["crun"] == "crun"
    # api.py 里不该再出现裸元组白名单
    api_src = (ROOT / "backend" / "jiuri" / "api.py").read_text(encoding="utf-8")
    assert '"siliconflow", "crun")' not in api_src
    assert '"openai", "crun", "sapi")' not in api_src


def test_whitelist_values_match_legacy_protocols():
    """白名单的值必须与原引擎登记的 protocol 一致，且两边 provider 集合相同。

    以前这里写着 dashscope→wanx、crun→crun_video，原引擎实际是 dashscope / crun：
    设置层与引擎各说各话，所谓「单一事实源」并不成立。
    """
    sys.path.insert(0, str(ROOT / "legacy" / "app" / "src"))
    import bch_profiles as PF

    for domain, table in (("tts", models_mod.TTS_PROVIDERS), ("video", models_mod.VIDEO_PROVIDERS)):
        legacy = PF.DOMAINS[domain]["providers"]
        assert set(table) == set(legacy), domain
        for provider, proto in table.items():
            assert legacy[provider]["protocol"] == proto, (domain, provider)
        assert PF.DOMAINS[domain]["generic"] == (
            models_mod.TTS_GENERIC_PROVIDER if domain == "tts" else models_mod.VIDEO_GENERIC_PROVIDER)


def test_tts_crun_url_infer(tmp_path):
    """provider 名填错但地址是 Crun → 认成 crun，且不再留「被改名」的痕迹。"""
    tts, error = api_mod._apply_tts_settings(
        _Ctx(tmp_path), {"provider": "unknown_vendor", "base_url": "https://api.crun.ai/v1"})
    assert error == ""
    assert tts["provider"] == "crun"
    assert "provider_normalized_from" not in tts


def test_tts_crun_infer_lands_in_legacy_profile(tmp_path):
    """认出来的 crun 必须真写进原引擎配音档案，不能只在本地配置里好看。"""
    ctx = _Ctx(tmp_path)
    gateway = _FakeGateway()
    ctx.__dict__["_tts_gateway"] = gateway
    tts, error = api_mod._apply_tts_settings(
        ctx, {"provider": "我的crun中转", "base_url": "https://api.crun.ai",
              "model": "qwen3-tts/speech-synthesis", "voice": "Cherry", "api_key": "ak-123"})
    assert error == ""
    assert tts["provider"] == "crun"
    body = gateway.calls[-1][2]
    assert body["profiles"][0]["provider"] == "crun"


def test_tts_generic_url_normalize(tmp_path):
    """陌生地址 + 陌生 provider → 归一成 openai，并记住用户原来填的名字。"""
    tts, error = api_mod._apply_tts_settings(
        _Ctx(tmp_path), {"provider": "custom_tts_vendor",
                         "base_url": "https://my-tts-gateway.example.com/v1"})
    assert error == ""
    assert tts["provider"] == "openai"
    assert tts["provider_normalized_from"] == "custom_tts_vendor"


def test_tts_no_base_url_keeps_old_behavior(tmp_path):
    """连地址都没填时，行为与改动前一致（落到 OpenAI 兼容腿并记录原值）。"""
    tts, error = api_mod._apply_tts_settings(_Ctx(tmp_path), {"provider": "some-relay-xyz"})
    assert error == ""
    assert tts["provider"] == "openai"
    assert tts["provider_normalized_from"] == "some-relay-xyz"


def test_tts_known_provider_not_renamed(tmp_path):
    """白名单里的 provider 一律不动，也不该冒出一个空的「原填写」。"""
    tts, _ = api_mod._apply_tts_settings(
        _Ctx(tmp_path), {"provider": "crun", "base_url": "https://api.crun.ai"})
    assert tts["provider"] == "crun"
    assert "provider_normalized_from" not in tts


# ---------------- 视频域同一套规则 ----------------

def test_video_crun_url_infer(tmp_path):
    video, error = api_mod._apply_video_settings(
        _Ctx(tmp_path), {"provider": "unknown_video_vendor",
                         "base_url": "https://api.crun.ai/api/v1"})
    assert error == ""
    assert video["provider"] == "crun"
    assert "provider_normalized_from" not in video


def test_video_generic_url_normalize(tmp_path):
    video, error = api_mod._apply_video_settings(
        _Ctx(tmp_path), {"provider": "custom_video_vendor",
                         "base_url": "https://my-video-gateway.example.com/v1"})
    assert error == ""
    assert video["provider"] == "minimax"
    assert video["provider_normalized_from"] == "custom_video_vendor"


def test_video_known_provider_not_renamed(tmp_path):
    video, _ = api_mod._apply_video_settings(
        _Ctx(tmp_path), {"provider": "dashscope", "base_url": "https://dashscope.aliyuncs.com"})
    assert video["provider"] == "dashscope"
    assert "provider_normalized_from" not in video


# ---------------- 前端要看得见「你填的名字被改了」 ----------------

def test_public_exposes_provider_normalized_from(tmp_path):
    """密钥要遮，但「原填写」这格必须原样给前端 —— 否则用户看不懂自己填的哪去了。"""
    settings = _settings(tmp_path)
    settings.update({"tts": {"provider": "openai", "provider_normalized_from": "my-relay",
                             "api_key": "sk-secret-123456"}})
    public = settings.public()
    assert public["tts"]["provider_normalized_from"] == "my-relay"
    assert public["tts"]["api_key"] == ""          # 密钥照旧不出后端
    assert "secret" not in public["tts"]["api_key_masked"]


def test_public_drops_empty_provider_normalized_from(tmp_path):
    """空值不要透出：界面上会渲染成一个空的「原填写：」。"""
    settings = _settings(tmp_path)
    settings.update({"tts": {"provider": "openai", "provider_normalized_from": "   "}})
    assert "provider_normalized_from" not in settings.public()["tts"]


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
