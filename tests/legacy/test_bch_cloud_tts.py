#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bch_cloud.py 的 Crun TTS 协议单测（离线，零网络零花费）。

盯三件事：
1. 音频地址按「已知字段优先级 > 递归碰撞兜底」取，不能因为遍历顺序先撞到无关 URL；
2. 轮询的状态字段名容错（status / state / Status / State）——只认一个的话，字段名
   一变就表现为「一直 running 到超时」，比直接报错更难查；
3. 请求体里不再带 `language_type`（Crun 文档没这一格），且鉴权头是 `x-api-key`。
"""
import json
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"
sys.path.insert(0, str(SRC))

import bch_cloud as C  # noqa: E402


# ---------------- 音频地址：优先级 ----------------

def test_audio_url_priority_1_top_level():
    """优先级 1：顶层 audio_url 赢过递归能撞到的一切。"""
    result = {"audio_url": "https://cdn.example.com/audio.mp3",
              "data": {"file": "https://other.com/b.wav"}}
    assert C._crun_tts_audio_url(result) == "https://cdn.example.com/audio.mp3"


def test_audio_url_priority_2_output_url():
    """优先级 2：output.url。"""
    result = {"output": {"url": "https://cdn.example.com/output.wav"},
              "data": {"file": "https://other.com/c.m4a"}}
    assert C._crun_tts_audio_url(result) == "https://cdn.example.com/output.wav"


def test_audio_url_priority_3_data_file_url():
    """优先级 3：data.file_url。"""
    result = {"data": {"file_url": "https://cdn.example.com/data.aac"}}
    assert C._crun_tts_audio_url(result) == "https://cdn.example.com/data.aac"


def test_audio_url_priority_4_recursive_fallback():
    """优先级 4：三种已知形状都不中时，递归兜底仍然能找到（容错未知结构）。"""
    result = {"nested": {"deep": {"audio_link": "https://cdn.example.com/deep.ogg"}}}
    assert C._crun_tts_audio_url(result) == "https://cdn.example.com/deep.ogg"


def test_audio_url_bad_top_level_falls_through():
    """顶层 audio_url 存在但不是 http(s) 地址时，必须继续往下一优先级找，不能返回垃圾。"""
    result = {"audio_url": "not-a-url", "output": {"url": "https://cdn.example.com/ok.wav"}}
    assert C._crun_tts_audio_url(result) == "https://cdn.example.com/ok.wav"


def test_audio_url_empty_when_nothing_audio_like():
    result = {"status": "success", "code": 200, "message": "done"}
    assert C._crun_tts_audio_url(result) == ""


@pytest.mark.parametrize("bad", [None, "", "x", 123, [], [{"audio_url": "https://a/b.mp3"}]])
def test_audio_url_non_dict_input_is_safe(bad):
    """任务结果不是 dict 时返回空串，不抛异常（上游据此给「找不到音频地址」的错）。"""
    assert C._crun_tts_audio_url(bad) == ""


# ---------------- 请求体 / 鉴权头 ----------------

class _Stop(Exception):
    """在第一次 HTTP 调用处截断，避免真发请求。"""


def test_crun_tts_request_body_shape(monkeypatch):
    """请求体只有 model + input{text,voice}，不带 language_type；鉴权用 x-api-key。"""
    seen = {}

    def fake_http(url, payload=None, headers=None, method=None, timeout=120):
        seen.update(url=url, payload=payload, headers=headers)
        raise _Stop()

    monkeypatch.setattr(C, "_http_json", fake_http)
    with pytest.raises(_Stop):
        C.crun_tts("https://api.crun.ai", "ak_test", "你好", "out.mp3", log=lambda *_: None)

    assert seen["url"] == "https://api.crun.ai/api/v1/client/job/CreateTask"
    assert seen["payload"] == {"model": "qwen3-tts/speech-synthesis",
                               "input": {"text": "你好", "voice": "Cherry"}}
    assert "language_type" not in json.dumps(seen["payload"], ensure_ascii=False)
    assert seen["headers"] == {"x-api-key": "ak_test"}


def test_crun_tts_base_url_tolerance():
    """用户把 /api/v1 一起填进地址时，不能拼成 .../api/v1/api/v1/..."""
    for filled in ("https://api.crun.ai", "https://api.crun.ai/",
                   "https://api.crun.ai/api/v1", "https://api.crun.ai/api/v1/"):
        assert C._crun_tts_base(filled) == "https://api.crun.ai"
    # 裸域名（老配置里存过）也要补成能发请求的形状，不能落成 unknown url type
    for filled in ("api.crun.ai", "api.crun.ai/api/v1"):
        assert C._crun_tts_base(filled) == "https://api.crun.ai"


# ---------------- 轮询：状态字段名容错 ----------------

def _stub_poll(monkeypatch, responses):
    """把 _http_json 换成按序回包的桩，并掐掉 sleep 与真下载。"""
    queue = list(responses)
    calls = []

    def fake_http(url, payload=None, headers=None, method=None, timeout=120):
        calls.append(url)
        if not queue:
            raise AssertionError("桩里没有更多回包了：" + url)
        return queue.pop(0)

    monkeypatch.setattr(C, "_http_json", fake_http)
    monkeypatch.setattr(C.time, "sleep", lambda *_: None)
    monkeypatch.setattr(C, "_crun_tts_to_mp3",
                        lambda raw, out_mp3, **kw: Path(str(out_mp3)).write_bytes(b"ID3" + raw))

    class _Resp:
        def read(self):
            return b"\x00" * 2048

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(C.urllib.request, "urlopen", lambda *a, **kw: _Resp())
    return calls


@pytest.mark.parametrize("status_key", ["status", "state", "Status", "State"])
def test_polling_accepts_alternate_status_field_names(monkeypatch, tmp_path, status_key):
    """四种状态字段名都要认；认不出就等于一直 running 到超时。"""
    _stub_poll(monkeypatch, [
        {"code": 200, "data": {"task_id": "tts_1"}},
        {"code": 200, "data": {status_key: "running"}},
        {"code": 200, "data": {status_key: "success",
                               "result": {"audio_url": "https://cdn.example.com/a.mp3"}}},
    ])
    out = tmp_path / "a.mp3"
    assert C.crun_tts("https://api.crun.ai", "ak", "你好", str(out),
                      log=lambda *_: None) == str(out)
    assert out.is_file() and out.stat().st_size > 0


def test_polling_raises_on_failed_status(monkeypatch, tmp_path):
    """失败态要立刻抛，不能等到超时。"""
    _stub_poll(monkeypatch, [
        {"code": 200, "data": {"task_id": "tts_2"}},
        {"code": 200, "data": {"state": "failed", "message": "voice not found"}},
    ])
    with pytest.raises(RuntimeError) as exc:
        C.crun_tts("https://api.crun.ai", "ak", "你好", str(tmp_path / "b.mp3"),
                   log=lambda *_: None)
    assert "voice not found" in str(exc.value)


def test_polling_raises_when_audio_url_missing(monkeypatch, tmp_path):
    """成功态但结果里没有音频地址 → 明确报错，别落一个空文件。"""
    _stub_poll(monkeypatch, [
        {"code": 200, "data": {"task_id": "tts_3"}},
        {"code": 200, "data": {"status": "success", "result": {"foo": "bar"}}},
    ])
    with pytest.raises(RuntimeError) as exc:
        C.crun_tts("https://api.crun.ai", "ak", "你好", str(tmp_path / "c.mp3"),
                   log=lambda *_: None)
    assert "找不到音频地址" in str(exc.value)


# ---------------- 静默降级：必须出声 ----------------

def test_silent_degradation_is_logged(monkeypatch, tmp_path):
    """档案填的是 MiniMax，地址却不是官方主机 → 走通用腿前必须在日志里说清楚。

    否则用户只看到 404，日志里却写着「协议 openai」，等于让他自己去猜哪一步被换了。
    """
    import bch_profiles as PF

    logs = []
    cfg = {"domain": "tts", "profile": "我的中转", "provider": "minimax",
           "provider_name": "MiniMax", "base_url": "https://my-relay.example.com/v1",
           "key": "k", "key2": "", "model": "", "voice": ""}
    monkeypatch.setattr(PF, "resolve", lambda *a, **kw: dict(cfg))

    def boom(*a, **kw):
        raise _Stop()

    # 降级后真正被调用的是 OpenAI 兼容腿 —— 在这一步截断，绝不发真请求
    monkeypatch.setattr(C, "openai_tts", boom)
    with pytest.raises(_Stop):
        C.run_tts_batch("我的中转", [("第1条", "你好")], tmp_path, log=logs.append)

    joined = "\n".join(logs)
    assert "[警告]" in joined
    assert "不是该家官方主机" in joined
    assert "openai" in joined


def test_no_degradation_warning_on_official_host(monkeypatch, tmp_path):
    """地址是官方主机时不该误报降级。"""
    import bch_profiles as PF

    logs = []
    cfg = {"domain": "tts", "profile": "MiniMax 官方", "provider": "minimax",
           "provider_name": "MiniMax", "base_url": "https://api.minimax.chat/v1",
           "key": "k", "key2": "g", "model": "", "voice": ""}
    monkeypatch.setattr(PF, "resolve", lambda *a, **kw: dict(cfg))

    def boom(*a, **kw):
        raise _Stop()

    monkeypatch.setattr(C, "minimax_tts", boom)
    with pytest.raises(_Stop):
        C.run_tts_batch("MiniMax 官方", [("第1条", "你好")], tmp_path, log=logs.append)
    assert "[警告]" not in "\n".join(logs)


# ---------------- 档案解析：界面「测试」按钮走的同一条链 ----------------

def test_crun_tts_profile_resolves_to_crun_tts_protocol():
    """crun 配音档案必须解析成 crun_tts。

    这条盯的是「界面上配了、渲染时没用」那类假设置：bch_profiles 里少登记一条
    crun 配音，protocol_of 就会把 api.crun.ai 当陌生主机落到 OpenAI 兼容腿，
    界面照样显示 ok，实际对着 Crun 私有接口发 /audio/speech —— 只有出片时才炸。
    """
    import bch_profiles as PF

    cfg = {"domain": "tts", "provider": "crun", "base_url": "https://api.crun.ai", "key": "ak"}
    assert PF.protocol_of(cfg) == "crun_tts"
    # 官方默认地址（不填 base_url）也要认
    assert PF.protocol_of({"domain": "tts", "provider": "crun", "base_url": ""}) == "crun_tts"
    # 旧方案里存的中文/英文服务商名要能落到同一条档案
    assert PF._LEGACY_ALIAS["tts"]["Qwen3-TTS"] == "crun"
    assert PF._LEGACY_ALIAS["tts"]["crun"] == "crun"
    # 配音域和视频域是两套协议，别串味
    assert PF.spec("tts", "crun")["protocol"] == "crun_tts"
    assert PF.spec("video", "crun")["protocol"] == "crun"


def test_non_official_crun_host_still_degrades():
    """地址不是官方主机时仍按通用腿走（不猜第三家的私有协议）——这是既有设计，不能被我改坏。"""
    import bch_profiles as PF

    cfg = {"domain": "tts", "provider": "crun", "base_url": "https://my-relay.example.com/v1",
           "key": "ak"}
    assert PF.protocol_of(cfg) == "openai"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
