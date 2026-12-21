# -*- coding: utf-8 -*-
"""T11/T12：模型不可用/不合约时的降级必须诚实。

这里补的是「逐类标记降级与来源」，不追求让模型变好：
* 模型返回非 JSON、返回空、HTTP 429、网关未配置——四种都要给出**明确来源**；
* 不许静默当成功，也不许伪造模型能力；
* 降级后方案仍由本地规则给出，用户看到的正文说明「本轮未使用模型」。
"""
from __future__ import annotations

import pytest

from agent_harness import new_session, wait_run

PLAN_MESSAGE = "做成竖屏，时长 20 秒，不要乱序"


class _Gateway:
    """可控网关：要么抛错，要么返回指定 reply，要么声明未配置。"""

    def __init__(self, real, *, reply: str | None = None, error: BaseException | None = None,
                 configured: bool = True):
        self._real = real
        self.reply = reply
        self.error = error
        self.configured = configured
        self.calls = 0

    def agent_status(self) -> dict:
        return {"ready": True, "configured": self.configured}

    def request(self, path, method="POST", body=None, timeout=None, **kwargs):
        if "/api/ai/chat" in str(path):
            self.calls += 1
            if self.error is not None:
                raise self.error
            return {"reply": self.reply or ""}
        return self._real.request(path, method=method, body=body, timeout=timeout, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _run(service, api, media, monkeypatch, gateway) -> tuple[str, list[dict]]:
    monkeypatch.setattr(service.ctx, "legacy", gateway)
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": PLAN_MESSAGE})
    assert status == 200, posted
    return sid, wait_run(api, sid)


def _model_card(events: list[dict]) -> dict:
    cards = [event for event in events
             if event["type"] == "tool_result"
             and event["payload"].get("tool") == "parse_intent"]
    assert cards, "模型被调用了就必须留下卡片（不能悄悄消失）"
    return cards[-1]["payload"]


def _assistant_text(api, sid: str) -> str:
    messages = api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    return [item for item in messages if item["role"] == "assistant"][-1]["text"]


@pytest.mark.parametrize("reply", ["抱歉我只能聊天", "", "```json\n[1,2,3]\n```"])
def test_model_reply_without_json_degrades_with_explicit_source(service, api, media,
                                                               monkeypatch, reply):
    """模型回了非 JSON / 空 / 数组：不崩、不装成功，来源显式标成本地规则。"""
    sid, events = _run(service, api, media, monkeypatch,
                       _Gateway(service.ctx.legacy, reply=reply))
    payload = _model_card(events)
    assert payload["ok"] is False, payload
    assert payload["error"]["code"] == "E_MODEL_INTENT"
    assert payload["error"]["type"] == "ValueError", payload["error"]
    assert payload["result"]["fallback"] == "local_rules"
    text = _assistant_text(api, sid)
    assert "本轮未使用模型" in text, text


def test_model_rate_limited_degrades_with_explicit_source(service, api, media, monkeypatch):
    """429：如实记录限流，降级到本地规则，绝不重试刷接口。"""
    gateway = _Gateway(service.ctx.legacy, error=RuntimeError("HTTP 429 too many requests"))
    sid, events = _run(service, api, media, monkeypatch, gateway)
    payload = _model_card(events)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "E_MODEL_INTENT"
    assert "429" in payload["error"]["message"]
    assert gateway.calls == 1, "限流后不许自动重试"
    assert "本轮未使用模型" in _assistant_text(api, sid)


def test_unconfigured_gateway_never_calls_model(service, api, media, monkeypatch):
    """网关未配置：根本不调用模型，也不能留一张假的模型工具卡。"""
    gateway = _Gateway(service.ctx.legacy, configured=False)
    sid, events = _run(service, api, media, monkeypatch, gateway)
    assert gateway.calls == 0
    assert not [event for event in events
                if event["type"] == "tool_result"
                and event["payload"].get("tool") == "parse_intent"], \
        "没调用模型就不该有模型结果卡"
    assert "本轮未使用模型" in _assistant_text(api, sid)
