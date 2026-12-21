# -*- coding: utf-8 -*-
"""FIX-07 / FIX-08 接缝的仓库内独立断言（第三轮补齐）。

第二轮复现（docs/evidence/repair-round2/repair2-20261029-172500/repro/SUMMARY.md 第 68-69 行）
指出两处缺口：
* FIX-07 后端：「每轮模型解析生成唯一 tool_call_id」只有临时重建探针在守，仓库测试不覆盖；
* FIX-08：只回退「落库前咽喉点」（append_event 的 _redact、_add_message 的 _redact_text）
  不会被任何既有用例抓到——上游 error_summary 与出口脱敏把它掩盖了。

本文件直接针对这两个咽喉点各写一条断言：绕开上游 error_summary，直接把含合成凭据的
内容交给咽喉点，再从**数据库原始行**读回检查。任一咽喉点去掉脱敏，对应用例必红。
"""
from __future__ import annotations

import re

from agent_harness import new_session, wait_run

SECRET = "sk-synthetic-SEAM-7c1e9b2a4d"
MODEL_TOOL_CALL_ID = re.compile(r"^tc_model_[0-9a-f]{10}$")


def _sessions(service):
    svc = getattr(service.ctx, "agent_sessions", None)
    assert svc is not None, "ctx.agent_sessions 未注册"
    return svc


# ---------------------------------------------------------------- FIX-08 咽喉点 1：事件落库
def test_append_event_redacts_before_persist(service, api):
    sid = new_session(api)
    svc = _sessions(service)
    svc.append_event(sid, "", "tool_result", {
        "tool": "seam_probe",
        "error": {"message": "upstream said: Bearer %s" % SECRET},
        "nested": [{"note": "key=%s" % SECRET}],
    })
    rows = service.ctx.db.query(
        "SELECT payload FROM agent_session_events WHERE session_id = ?", (sid,))
    raw = "\n".join(str(row["payload"]) for row in rows)
    assert "seam_probe" in raw, "探针事件未落库"
    assert SECRET not in raw, "append_event 把未脱敏凭据写进了 agent_session_events"
    # 回放出口同样不得出现
    status, body = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[:2]
    assert status == 200, body
    assert SECRET not in str(body)


# ---------------------------------------------------------------- FIX-08 咽喉点 2：消息落库
def test_add_message_redacts_before_persist(service, api):
    sid = new_session(api)
    svc = _sessions(service)
    svc._add_message(sid, "assistant", "模型报错原文：Authorization: Bearer %s" % SECRET)
    rows = service.ctx.db.query(
        "SELECT text FROM agent_session_messages WHERE session_id = ?", (sid,))
    raw = "\n".join(str(row["text"]) for row in rows)
    assert "模型报错原文" in raw, "探针消息未落库"
    assert SECRET not in raw, "_add_message 把未脱敏凭据写进了 agent_session_messages"


# ---------------------------------------------------------------- FIX-07 后端接缝
class _ModelGateway:
    """只接管模型调用，其余 legacy 能力仍走真实实现。"""

    def __init__(self, real):
        self._real = real
        self.calls = 0

    def agent_status(self) -> dict:
        return {"ready": True, "configured": True}

    def request(self, path, method="POST", body=None, timeout=None, **kwargs):
        if "/api/ai/chat" in str(path):
            self.calls += 1
            return {"reply": "{}"}
        return self._real.request(path, method=method, body=body, timeout=timeout, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_each_model_round_gets_unique_tool_call_id(service, api, media, monkeypatch):
    gateway = _ModelGateway(service.ctx.legacy)
    monkeypatch.setattr(service.ctx, "legacy", gateway)
    sid = new_session(api, material_root=str(media["a"].parent))
    for round_index in (1, 2, 3):
        status, body, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                   {"text": "第 %d 轮：做成竖屏，时长 20 秒" % round_index})
        assert status == 200, body
        wait_run(api, sid, run_id=body["run_id"])
    assert gateway.calls == 3, gateway.calls

    events = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"]
    results = [e["payload"] for e in events
               if e["type"] == "tool_result" and e["payload"].get("tool") == "parse_intent"]
    assert len(results) == 3, results
    ids = [str(card.get("tool_call_id") or "") for card in results]
    assert len(set(ids)) == 3, "多轮模型解析共用 tool_call_id：%s" % ids
    for call_id in ids:
        assert MODEL_TOOL_CALL_ID.match(call_id), call_id
    # started/result 一对一：每个 result 的 id 都有且只有一个对应的 started
    started = [str(e["payload"].get("tool_call_id") or "") for e in events
               if e["type"] == "tool_started" and e["payload"].get("tool") == "parse_intent"]
    assert sorted(started) == sorted(ids), (started, ids)
