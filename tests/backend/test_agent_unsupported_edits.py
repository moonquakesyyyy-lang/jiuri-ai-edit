# -*- coding: utf-8 -*-
"""小白验收 P2-3 / P2-6 回归。

* P2-3：做不到的修改（换配音/男声、字幕、BGM…）不能被静默忽略：回复里写明
  「这个目前在 Agent 对话里改不了」和去哪改；方案不变。模型可用 / 不可用两条路径都要。
* P2-6：同一句澄清在一次回复里只出现一次（以前回复正文带「待确认」，又另发一条同文消息）。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_harness import new_session, session_with_plan, wait_run
from jiuri.agent_session_service import detect_unsupported_edits, parse_intent_rules
from jiuri.legacy_api import LegacyGateway
from test_agent_newbie_fixes import NEWBIE_TEXT, _assistant_texts, _chat_ready

VOICE_TEXT = "把第二条的配音换成男声"
REPLICATE_NOTE = "需要在「爆款复刻」页导入参考视频做分镜映射"


def _chat_failing(monkeypatch):
    """「对话」用途已配置，但调用失败（验收现场：Base URL 返回网页）。"""
    calls = _chat_ready(monkeypatch, "{}")

    def broken(self, path, method="GET", body=None, timeout=30, query=None,
               queue_callback=None):
        calls["chat"] += 1
        raise RuntimeError("该地址返回的是网页而非 API 响应")

    monkeypatch.setattr(LegacyGateway, "request", broken)
    return calls


def _send(api, sid, text):
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, {"text": text})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    return posted["run_id"], events


def _run_texts(api, sid, run_id):
    messages = api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    return [m["text"] for m in messages if m["role"] == "assistant" and m.get("run_id") == run_id]


def _plan_events(events):
    return [e for e in events if e["type"] == "plan_proposed"]


# ---------------------------------------------------------------- 规则
@pytest.mark.parametrize("text,kind", [
    (VOICE_TEXT, "voice"),
    ("换个女声音色", "voice"),
    ("加上字幕", "text"),
    ("把 BGM 调小一点", "bgm"),
    ("加个滤镜", "color"),
    ("镜头之间加转场", "transition"),
])
def test_rules_detect_unsupported_edits(text, kind):
    assert kind in detect_unsupported_edits(text)
    assert kind in parse_intent_rules(text)["unsupported"]


@pytest.mark.parametrize("text", [NEWBIE_TEXT, "做成竖屏 20 秒", "现在进行到哪一步了？",
                                  "做好了吗？成片在哪？"])
def test_rules_do_not_flag_supported_requests(text):
    assert detect_unsupported_edits(text) == []


# ---------------------------------------------------------------- P2-3 端到端
def _assert_voice_refusal(reply: str):
    assert "这个目前在 Agent 对话里改不了" in reply, reply
    assert "配音" in reply and "没有给现成成片换配音的页面" in reply, reply
    # 不能只回一段方案摘要
    assert reply.index("改不了") < reply.index("当前方案"), reply


@pytest.mark.parametrize("path", ["model_down", "model_failed"])
def test_voice_change_without_model_is_explained(service, api, media, monkeypatch, path):
    sid, plan = session_with_plan(api, media)
    if path == "model_failed":
        monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
        calls = _chat_failing(monkeypatch)
    else:
        monkeypatch.setattr(service.ctx, "legacy", None)
        calls = None
    before = _plan_events(api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"])
    run_id, events = _send(api, sid, VOICE_TEXT)
    if calls is not None:
        assert calls["chat"] == 1
    texts = _run_texts(api, sid, run_id)
    assert len(texts) == 1, texts
    _assert_voice_refusal(texts[0])
    assert "本轮未使用模型" in texts[0]
    assert "当前方案 v%s" % plan["revision"] in texts[0], texts[0]
    assert len(_plan_events(events)) == len(before), "改不了的要求不能改动方案"


def test_voice_change_with_model_unsupported_key(service, api, media, monkeypatch):
    """模型按约定返回 unsupported=[voice]。"""
    sid, plan = session_with_plan(api, media)
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    calls = _chat_ready(monkeypatch, '{"unsupported": ["voice"], "options": {}}')
    run_id, events = _send(api, sid, VOICE_TEXT)
    assert calls["chat"] == 1
    cards = [e for e in events if e["type"] == "tool_result"
             and e["payload"].get("tool") == "parse_intent"]
    assert cards and cards[-1]["payload"]["ok"] is True
    texts = _run_texts(api, sid, run_id)
    assert len(texts) == 1, texts
    _assert_voice_refusal(texts[0])
    assert "本轮未使用模型" not in texts[0]
    assert "当前方案 v%s" % plan["revision"] in texts[0]


@pytest.mark.parametrize("reply,kind_text", [
    # 规则词表没覆盖的说法，靠模型认出来
    ('{"unsupported": ["text"]}', "字幕/文案/标题"),
    # 模型不守约定、把改不了的东西塞进 options：也要按改不了说明，而不是「不在白名单」
    ('{"options": {"voice": "male"}}', "换配音/音色"),
    ('{"options": {"bgm_level": -12}}', "可以到「批量混剪」页下方的「成片音频后处理」"),
])
def test_model_recognised_unsupported_edits(service, api, media, monkeypatch, reply, kind_text):
    sid, _plan = session_with_plan(api, media)
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    _chat_ready(monkeypatch, reply)
    run_id, _events = _send(api, sid, "第二条那里弄得好看一点")
    text = _run_texts(api, sid, run_id)[0]
    assert "这个目前在 Agent 对话里改不了" in text and kind_text in text, text
    assert "不在白名单内" not in text, text


def test_model_unknown_unsupported_kind_is_ignored(service, api, media, monkeypatch):
    sid, _plan = session_with_plan(api, media)
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    _chat_ready(monkeypatch, '{"unsupported": ["teleport"]}')
    run_id, _events = _send(api, sid, "第二条那里弄得好看一点")
    assert "改不了" not in _run_texts(api, sid, run_id)[0]


# ---------------------------------------------------------------- P2-6 澄清去重
@pytest.mark.parametrize("path", ["model_failed", "model_ok", "model_ok_repeats_note"])
def test_replicate_clarification_appears_once(service, api, media, monkeypatch, path):
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    if path == "model_failed":
        _chat_failing(monkeypatch)
    elif path == "model_ok":
        _chat_ready(monkeypatch, '{"options": {"target_duration_seconds": 30}, "wants_plan": true}')
    else:
        # 模型自己也写了同一句澄清：服务端补的那句不能再重复
        note = ("「照着参考片复刻」需要在「爆款复刻」页导入参考视频做分镜映射；"
                "这里先按你的参数出混剪方案")
        _chat_ready(monkeypatch, '{"wants_plan": true, "requires_clarification": ["%s", "%s"]}'
                    % (note, note))
    sid = new_session(api, material_root=str(media["a"].parent))
    run_id, _events = _send(api, sid, NEWBIE_TEXT)
    texts = _run_texts(api, sid, run_id)
    joined = "\n".join(texts)
    expected = 0 if path == "model_ok" else 1
    assert joined.count(REPLICATE_NOTE) == expected, texts
    reply = next(t for t in texts if t.startswith("已识别需求"))
    assert "成片数量→2" in reply, reply
    # 整个会话里（含旧接口 _assistant_texts）也只有一次
    assert "\n".join(_assistant_texts(api, sid)).count(REPLICATE_NOTE) == expected


@pytest.mark.parametrize("text", ["按这个文案的节奏出方案", "保持原片音量", "标题就用素材原来的", "字幕不要改，节奏快一点"])
def test_ambiguous_words_without_edit_intent_are_not_unsupported(text):
    assert detect_unsupported_edits(text) == [], text


@pytest.mark.parametrize("text, kind", [("把第二条的配音换成男声", "voice"), ("音量调小一点", "bgm"),
                                        ("改一下标题", "text"), ("加字幕", "text"), ("换个转场", "transition")])
def test_edit_requests_still_detected(text, kind):
    assert kind in detect_unsupported_edits(text), text
