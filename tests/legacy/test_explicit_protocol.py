#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""显式「接口协议」字段的离线单测（零网络零花费）。

规则：档案带了合法的 protocol 字段 → 按用户选的协议走，地址是不是官方主机都不改；
没带 → 沿用「官方主机说原生协议、陌生主机落本域通用腿」的老规则。
私有协议腿（百炼 / MiniMax / 阿里 NLS）还要把请求真的发到档案地址，而不是写死的官方常量。
档案全部塞进内存（打桩 list_profiles），不读写 BCH_STORE_DIR。
"""
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"
sys.path.insert(0, str(SRC))

import bch_cloud as C      # noqa: E402
import bch_profiles as PF  # noqa: E402
import bch_video as BV     # noqa: E402

RELAY = "https://my-relay.example.com"


class _Stop(Exception):
    """在第一次 HTTP 调用处截断。"""


# ---------------- protocol_of ----------------

def test_domain_protocols_lists_provider_protocols():
    assert PF.domain_protocols("tts") == {"ali_nls", "bailian", "tc3", "minimax",
                                          "openai", "crun_tts", "sapi"}
    assert PF.domain_protocols("video") == {"minimax", "minimax_v2", "dashscope",
                                             "siliconflow", "crun"}
    assert PF.domain_protocols("asr") == {"ali_asr", "tc_asr"}
    assert PF.domain_protocols("stock") == {"pexels", "pixabay"}
    assert PF.domain_protocols("nope") == set()


def test_explicit_crun_tts_on_relay_is_kept():
    cfg = {"domain": "tts", "provider": "crun", "base_url": RELAY + "/v1",
           "protocol": "crun_tts"}
    assert PF.protocol_of(cfg) == "crun_tts"


def test_explicit_openai_on_crun_host_is_kept():
    cfg = {"domain": "tts", "provider": "crun", "base_url": "https://api.crun.ai",
           "protocol": "openai"}
    assert PF.protocol_of(cfg) == "openai"


def test_no_explicit_protocol_still_degrades():
    cfg = {"domain": "tts", "provider": "crun", "base_url": RELAY + "/v1", "protocol": ""}
    assert PF.protocol_of(cfg) == "openai"


def test_unknown_explicit_protocol_falls_back_to_old_rule():
    cfg = {"domain": "tts", "provider": "crun", "base_url": RELAY, "protocol": "bogus"}
    assert PF.protocol_of(cfg) == "openai"


def test_asr_explicit_protocol_on_unknown_host_does_not_raise():
    cfg = {"domain": "asr", "provider": "tencent", "base_url": RELAY, "protocol": "tc_asr"}
    assert PF.protocol_of(cfg) == "tc_asr"
    with pytest.raises(RuntimeError):
        PF.protocol_of({"domain": "asr", "provider": "tencent", "base_url": RELAY})


# ---------------- _norm / merge_keys / public ----------------

def _mem_profiles(monkeypatch, domain, profs, roles=None):
    real = PF.list_profiles

    def fake(d):
        if d == domain:
            return dict(profs), dict(roles or {})
        return real(d)
    monkeypatch.setattr(PF, "list_profiles", fake)


def test_norm_carries_protocol():
    assert PF._norm("tts", "a", {"provider": "crun", "protocol": "crun_tts"})["protocol"] == "crun_tts"
    assert PF._norm("tts", "a", {"provider": "crun"})["protocol"] == ""


def test_merge_keys_rejects_unknown_protocol(monkeypatch):
    _mem_profiles(monkeypatch, "tts", {"默认": {"provider": "openai", "key": "k"}})
    with pytest.raises(RuntimeError, match="未知协议"):
        PF.merge_keys("tts", [{"name": "a", "provider": "crun", "key": "k",
                               "protocol": "crun"}], [])   # crun 是视频协议，不是配音协议


def test_merge_keys_keeps_valid_protocol_and_omits_when_absent(monkeypatch):
    _mem_profiles(monkeypatch, "tts", {"默认": {"provider": "openai", "key": "k"}})
    out, _ = PF.merge_keys("tts", [
        {"name": "a", "provider": "crun", "base_url": RELAY, "key": "k", "protocol": "crun_tts"},
        {"name": "b", "provider": "openai", "key": "k"}], [])
    assert out["a"]["protocol"] == "crun_tts"
    assert "protocol" not in out["b"]


def test_public_exposes_protocol(monkeypatch):
    _mem_profiles(monkeypatch, "tts", {
        "a": {"provider": "crun", "base_url": RELAY, "key": "k", "protocol": "crun_tts"},
        "b": {"provider": "openai", "key": "k"}}, {"default": "a"})
    rows = {r["name"]: r for r in PF.public("tts")["profiles"]}
    assert rows["a"]["protocol"] == "crun_tts"
    assert rows["b"]["protocol"] == ""


# ---------------- bch_video._endpoint ----------------

def _video_profile(monkeypatch, prof):
    _mem_profiles(monkeypatch, "video", {"桩档案": prof},
                  {"t2v": "桩档案", "i2v": "桩档案", "r2v": "桩档案"})


def test_video_endpoint_explicit_crun_on_relay(monkeypatch):
    _video_profile(monkeypatch, {"provider": "crun", "base_url": RELAY, "key": "ak",
                                 "model": "bytedance/seedance2-5-t2v", "protocol": "crun"})
    ep = BV._endpoint("t2v")
    assert ep["proto"] == "crun"
    assert ep["official"] is False
    assert ep["minimax"] is False
    assert ep["provider"] == "my-relay.example.com"


def test_video_endpoint_without_protocol_still_generic(monkeypatch):
    _video_profile(monkeypatch, {"provider": "crun", "base_url": RELAY, "key": "ak"})
    assert BV._endpoint("t2v")["proto"] == "minimax"


def test_video_endpoint_invalid_protocol_ignored(monkeypatch):
    _video_profile(monkeypatch, {"provider": "crun", "base_url": RELAY, "key": "ak",
                                 "protocol": "crun_tts"})
    assert BV._endpoint("t2v")["proto"] == "minimax"


# ---------------- 私有协议腿的请求地址 ----------------

def _capture_urlopen(monkeypatch, seen):
    def fake(req, *a, **kw):
        seen.append(req.full_url if hasattr(req, "full_url") else str(req))
        raise _Stop()
    monkeypatch.setattr(C.urllib.request, "urlopen", fake)


def _qwen_url(monkeypatch, tmp_path, **kw):
    seen = []
    _capture_urlopen(monkeypatch, seen)
    with pytest.raises(_Stop):
        C.qwen_tts("sk", "你好", str(tmp_path / "a.mp3"), log=lambda *_: None, **kw)
    return seen[0]


@pytest.mark.parametrize("base", [RELAY, RELAY + "/", RELAY + "/api/v1", "my-relay.example.com"])
def test_qwen_tts_relay_url(monkeypatch, tmp_path, base):
    assert _qwen_url(monkeypatch, tmp_path, base_url=base) == (
        RELAY + "/api/v1/services/aigc/multimodal-generation/generation")


def test_qwen_tts_default_url_matches_constant(monkeypatch, tmp_path):
    default = PF._norm("tts", "x", {"provider": "bailian"})["base_url"]
    assert _qwen_url(monkeypatch, tmp_path, base_url=default) == C.QWEN_TTS
    assert _qwen_url(monkeypatch, tmp_path) == C.QWEN_TTS


def _http_capture(monkeypatch, seen, replies=()):
    replies = list(replies)

    def fake(url, payload=None, headers=None, method=None, timeout=120):
        seen.append(url)
        if replies:
            return replies.pop(0)
        raise _Stop()
    monkeypatch.setattr(C, "_http_json", fake)


def _minimax_url(monkeypatch, tmp_path, **kw):
    seen = []
    _http_capture(monkeypatch, seen)
    with pytest.raises(_Stop):
        C.minimax_tts("k", "", "你好", str(tmp_path / "a.mp3"), log=lambda *_: None, **kw)
    return seen[0]


@pytest.mark.parametrize("base", [RELAY, RELAY + "/v1", RELAY + "/v1/"])
def test_minimax_tts_relay_url(monkeypatch, tmp_path, base):
    assert _minimax_url(monkeypatch, tmp_path, base_url=base) == RELAY + "/v1/t2a_v2"


def test_minimax_tts_default_url_matches_constant(monkeypatch, tmp_path):
    default = PF._norm("tts", "x", {"provider": "minimax"})["base_url"]
    assert _minimax_url(monkeypatch, tmp_path, base_url=default) == C.MINIMAX_TTS
    assert _minimax_url(monkeypatch, tmp_path) == C.MINIMAX_TTS


def _ali_urls(monkeypatch, tmp_path, **kw):
    seen = []
    _http_capture(monkeypatch, seen, replies=[{"data": {"task_id": "T1"}}])
    monkeypatch.setattr(C.time, "sleep", lambda *_: None)
    with pytest.raises(_Stop):
        C.ali_tts("tok", "app", "你好", str(tmp_path / "a.mp3"), log=lambda *_: None, **kw)
    return seen


@pytest.mark.parametrize("base", [RELAY, RELAY + "/", RELAY + "/rest/v1/tts/async"])
def test_ali_tts_relay_url(monkeypatch, tmp_path, base):
    submit, poll = _ali_urls(monkeypatch, tmp_path, base_url=base)
    assert submit == RELAY + "/rest/v1/tts/async"
    assert poll.startswith(RELAY + "/rest/v1/tts/async?appkey=app&token=tok&task_id=T1")


def test_ali_tts_default_url_matches_constant(monkeypatch, tmp_path):
    default = PF._norm("tts", "x", {"provider": "ali"})["base_url"]
    for kw in ({"base_url": default}, {}):
        submit, poll = _ali_urls(monkeypatch, tmp_path, **kw)
        assert submit == C.ALI_TTS_ASYNC
        assert poll == C.ALI_TTS_ASYNC + "?appkey=app&token=tok&task_id=T1"


# ---------------- run_tts_batch 把档案地址传给私有腿 ----------------

@pytest.mark.parametrize("prov,proto,fn", [("bailian", "bailian", "qwen_tts"),
                                           ("minimax", "minimax", "minimax_tts"),
                                           ("ali", "ali_nls", "ali_tts")])
def test_run_tts_batch_passes_base_url(monkeypatch, tmp_path, prov, proto, fn):
    cfg = {"domain": "tts", "profile": "中转", "provider": prov, "provider_name": prov,
           "base_url": RELAY, "key": "k", "key2": "g", "model": "", "voice": "",
           "protocol": proto}
    monkeypatch.setattr(PF, "resolve", lambda *a, **kw: dict(cfg))
    # 零网络兜底：协议分派一旦回退到别的腿（比如 openai_tts），也不许真发请求出去
    def no_network(*a, **kw):
        raise AssertionError("测试不许外发网络请求")
    monkeypatch.setattr(C.urllib.request, "urlopen", no_network)
    monkeypatch.setattr(C, "_http_json", no_network)
    for other in ("openai_tts", "crun_tts", "tc_tts", "sapi_tts", "qwen_tts", "minimax_tts", "ali_tts"):
        if other != fn:
            monkeypatch.setattr(C, other, lambda *a, _n=other, **kw: (_ for _ in ()).throw(
                AssertionError("协议分派走错了腿：%s" % _n)))
    seen = {}

    def boom(*a, **kw):
        seen.update(kw)
        raise _Stop()
    monkeypatch.setattr(C, fn, boom)
    logs = []
    with pytest.raises(_Stop):
        C.run_tts_batch("中转", [("第1条", "你好")], tmp_path, log=logs.append)
    assert seen.get("base_url") == RELAY
    assert "[警告]" not in "\n".join(logs)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
