# -*- coding: utf-8 -*-
"""FIX-08：凭据在**落库之前**脱敏，且错误仍可定位。

对应验收缺陷 P1-G：模型/提交/工具异常原文被直接写进事件与会话消息，上游返回的
Authorization / api_key 就这样进了 sqlite。

判定标准有两条，缺一不可：
1. 合成密钥不得出现在任何对外可读的地方（库、HTTP 回放、SSE、消息列表）；
2. 结构化诊断信息必须还在（错误码、异常类型、阶段、关联 ID），不许「一遮了之」。
"""
from __future__ import annotations

import json
import time

import pytest

from agent_harness import (ask_confirmation, new_session, session_with_plan, tool, wait_run)
from jiuri.agent_session_service import SessionError

#: 合成密钥（明显不可能与真实配置撞车）
SECRET_KEY = "sk-synthetic-REDACT-4f9a2c7d9e"
SECRET_TOKEN = "SYNTH-BEARER-8b1e5d3a71"
SECRET_RAW = "RAW-SECRET-6c2b9f10"


class _LeakyGateway:
    """只让模型调用挂掉，异常原文里带上游返回的凭据。"""

    def __init__(self, real, exc: BaseException):
        self._real = real
        self.exc = exc
        self.calls = 0

    def agent_status(self) -> dict:
        return {"ready": True, "configured": True}

    def request(self, path, method="POST", body=None, timeout=None, **kwargs):
        if "/api/ai/chat" in str(path):
            self.calls += 1
            raise self.exc
        return self._real.request(path, method=method, body=body, timeout=timeout, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _db_text(service, session_id: str) -> str:
    """库里跟这个会话有关的全部文本（事件、消息、确认、提交意图）。"""
    parts: list[str] = []
    for sql in (
        "SELECT payload FROM agent_session_events WHERE session_id = ?",
        "SELECT text FROM agent_session_messages WHERE session_id = ?",
        "SELECT args, digest, result, request_body, snapshot FROM agent_session_confirmations"
        " WHERE session_id = ?",
        "SELECT kind, request_digest FROM agent_submission_intents WHERE session_id = ?",
    ):
        for row in service.ctx.db.query(sql, (session_id,)):
            parts.extend(str(value) for value in tuple(row))
    return "\n".join(parts)


def _http_view(api, session_id: str) -> str:
    """HTTP 能读到的全部文本：事件回放 + 消息 + 会话快照。"""
    chunks = []
    for path in ("/events?after_seq=0", "/messages", ""):
        status, body, _ = api.get("/api/v1/agent/sessions/%s%s" % (session_id, path))
        assert status == 200, (path, body)
        chunks.append(json.dumps(body, ensure_ascii=False))
    return "\n".join(chunks)


def _sse_view(api, session_id: str, timeout: float = 20.0) -> str:
    """真实 SSE 流：回放 + 增量，直到终态事件收流。"""
    import urllib.request
    url = "%s/api/v1/agent/sessions/%s/events/stream?after_seq=0" % (api.base_url, session_id)
    request = urllib.request.Request(url)
    request.add_header("Authorization", "Bearer " + api.token)
    deadline = time.time() + timeout
    chunks: list[str] = []
    with urllib.request.urlopen(request, timeout=timeout) as response:
        while time.time() < deadline:
            line = response.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace")
            chunks.append(text)
            if "run_finished" in text:
                break
    return "".join(chunks)


def _assert_clean(text: str, where: str) -> None:
    for secret in (SECRET_KEY, SECRET_TOKEN, SECRET_RAW):
        assert secret not in text, "%s 里出现了未脱敏凭据 %s" % (where, secret)


def test_model_error_redacts_credentials_but_stays_diagnosable(service, api, media,
                                                              monkeypatch):
    """模型异常原文带凭据：落库/回放/SSE 都看不到，但错误码与异常类型还在。"""
    leaky = _LeakyGateway(service.ctx.legacy, RuntimeError(
        "HTTP 401 invalid credential: api_key=%s, Authorization: Bearer %s"
        % (SECRET_KEY, SECRET_TOKEN)))
    monkeypatch.setattr(service.ctx, "legacy", leaky)

    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "做成竖屏，时长 20 秒，不要乱序"})
    assert status == 200, posted
    wait_run(api, sid)
    assert leaky.calls == 1

    card = [event for event in api.get(
        "/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"]
        if event["type"] == "tool_result"
        and event["payload"].get("tool") == "parse_intent"][-1]
    error = card["payload"]["error"]
    assert error["code"] == "E_MODEL_INTENT"
    assert error["type"] == "RuntimeError", "异常类型是可定位信息，不能一起遮掉"
    assert error["stage"] == "parse_intent"
    assert "401" in error["message"], error["message"]
    assert card["payload"]["result"]["fallback"] == "local_rules"

    _assert_clean(json.dumps(card, ensure_ascii=False), "事件卡片")
    _assert_clean(_db_text(service, sid), "数据库")
    _assert_clean(_http_view(api, sid), "HTTP 回放")
    _assert_clean(_sse_view(api, sid), "SSE 流")


def test_submit_error_redacts_credentials(service, api, media, monkeypatch):
    """提交异常里带凭据：未知态事件保留关联 ID，密钥不外泄。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)

    def boom(request):
        raise RuntimeError("上游 500：api_key=%s token=%s" % (SECRET_KEY, SECRET_RAW))

    monkeypatch.setattr(service.ctx.manager, "create", boom)
    with pytest.raises(SessionError) as exc:
        service.ctx.agent_sessions.confirm(sid, confirmation["confirmation_id"],
                                           "approve", confirmation["digest"])
    assert exc.value.code == "E_EXECUTION_UNKNOWN"
    assert SECRET_KEY not in str(exc.value.message), exc.value.message

    events = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"]
    unknown = [event for event in events
               if event["type"] == "execution_state"
               and event["payload"].get("state") == "unknown"]
    assert unknown, events
    payload = unknown[-1]["payload"]
    assert payload["error"]["type"] == "RuntimeError"
    assert payload["error"]["code"] == "E_EXECUTION_UNKNOWN"
    assert payload["confirmation_id"] == confirmation["confirmation_id"]

    _assert_clean(json.dumps(events, ensure_ascii=False), "事件回放")
    _assert_clean(_db_text(service, sid), "数据库")
    _assert_clean(_sse_view(api, sid), "SSE 流")


def test_tool_internal_error_response_is_redacted(service, api, media, monkeypatch):
    """工具层未知异常冒到 HTTP 500：message 也要脱敏（出口不能漏）。"""
    sid = new_session(api, material_root=str(media["a"].parent))

    def boom(root, **kwargs):
        raise RuntimeError("扫描器崩溃，token=%s" % SECRET_KEY)

    monkeypatch.setattr(service.ctx.assets, "scan_directory", boom)
    status, body, _ = tool(api, sid, "inspect_materials", {"root": str(media["a"].parent)})
    assert status == 500, body
    detail = body["detail"]
    assert detail["code"] == "E_TOOL_INTERNAL"
    assert "RuntimeError" in detail["message"], "异常类型要保留"
    _assert_clean(json.dumps(body, ensure_ascii=False), "HTTP 500 响应")


def test_configured_secret_is_masked_by_exact_value(service, api, media, monkeypatch):
    """配置里的密钥即使以裸文本出现，也按完整值替换掉。"""
    service.settings.update({"llm": {"api_key": SECRET_KEY}})
    service.ctx.agent_sessions._secrets_cache = []
    service.ctx.agent_sessions._secrets_at = 0.0

    sid = new_session(api, material_root=str(media["a"].parent))

    def boom(root, **kwargs):
        raise RuntimeError("上游返回 %s 无效" % SECRET_KEY)

    monkeypatch.setattr(service.ctx.assets, "scan_directory", boom)
    status, body, _ = tool(api, sid, "inspect_materials", {"root": str(media["a"].parent)})
    assert status == 500, body
    assert "无效" in body["detail"]["message"], body["detail"]["message"]
    _assert_clean(json.dumps(body, ensure_ascii=False), "HTTP 500 响应")


def test_generic_credential_patterns_are_masked(service, api, media):
    """常见的凭据写法（key=value / Bearer / URL 参数 / Authorization 头）都要遮掉。"""
    from jiuri import redaction

    text = ("key=%s 和 Authorization: Bearer %s 以及 https://x/?token=%s "
            "还有 password=hunter2" % (SECRET_KEY, SECRET_TOKEN, SECRET_RAW))
    cleaned = redaction.redact_text(text)
    _assert_clean(cleaned, "模式脱敏结果")
    assert "hunter2" not in cleaned
    assert "Bearer" in cleaned, "模式关键词本身要留着（否则看不出是什么类型的凭据）"

    payload = redaction.redact({"api_key": SECRET_KEY, "nested": {"token": SECRET_RAW},
                                "note": text, "items": [{"secret": SECRET_RAW}]})
    assert payload["api_key"] == redaction.MASK
    assert payload["nested"]["token"] == redaction.MASK
    assert payload["items"][0]["secret"] == redaction.MASK
    assert SECRET_TOKEN not in payload["note"]
