# -*- coding: utf-8 -*-
"""失败与恢复路径：模型不可用、服务重启、提交超时未知态、幂等重试。

这些用例对应任务书里最容易被"看起来正常"掩盖的几项：
* T11/T12 —— 模型挂了不能假装 AI 理解过需求；
* T15 —— 提交结果未知时只登记未知态，绝不自动重提；
* T17 —— 进程重启后仍在 running 的会话必须降级为 interrupted；
* T14 —— 重复提交靠 client_request_id 去重，不产生第二个任务。
"""
from __future__ import annotations

import time

import pytest


def _wait_run(api, session_id: str, timeout: float = 90.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        events = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % session_id)[1]["events"]
        if any(e["type"] in ("run_finished", "run_failed") for e in events):
            return events
        time.sleep(0.2)
    raise AssertionError("会话运行超时：%s" % session_id)


def _session(api, **kwargs) -> dict:
    body = {"workspace": "agent"}
    body.update(kwargs)
    status, payload, _ = api.post("/api/v1/agent/sessions", body)
    assert status == 200, payload
    return payload


def _tool(api, session_id: str, tool: str, args: dict | None = None):
    return api.post("/api/v1/agent/sessions/%s/tools/%s" % (session_id, tool),
                    {"args": args or {}})


def _plan(api, sid: str, root: str) -> dict:
    status, body, _ = _tool(api, sid, "inspect_materials", {"root": root, "max_depth": 0})
    assert status == 200, body
    status, body, _ = _tool(api, sid, "propose_plan", {"mode": "shots"})
    assert status == 200, body
    return body["result"]["plan"]


class _FlakyModelGateway:
    """只让模型调用挂掉，其它 legacy 能力仍走真实实现。

    整只替换 gateway 会把素材探测也一起弄死，测出来的就不是「模型不可用」了。
    """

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


@pytest.mark.parametrize("exception", [
    TimeoutError("模型 90s 超时"),
    RuntimeError("HTTP 401 invalid api key"),
    ConnectionError("网络断开"),
])
def test_model_failure_degrades_honestly(service, api, media, monkeypatch, exception):
    gateway = _FlakyModelGateway(service.ctx.legacy, exception)
    monkeypatch.setattr(service.ctx, "legacy", gateway)

    session = _session(api, material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "做成竖屏，时长 20 秒，不要乱序"})
    assert status == 200, posted

    events = _wait_run(api, sid)
    model_cards = [e for e in events
                   if e["type"] == "tool_result"
                   and e["payload"].get("tool") == "parse_intent"]
    assert model_cards, events
    assert model_cards[-1]["payload"]["ok"] is False
    assert model_cards[-1]["payload"]["error"]["code"] == "E_MODEL_INTENT"
    assert model_cards[-1]["payload"]["result"]["fallback"] == "local_rules"
    assert gateway.calls == 1, "模型只该被调用一次，失败后不得重试"

    messages = api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    assistant = [m for m in messages if m["role"] == "assistant"][-1]["text"]
    assert "本轮未使用模型" in assistant, assistant
    assert "已在本地" not in assistant

    snapshot = api.get("/api/v1/agent/sessions/%s" % sid)[1]
    assert snapshot["plan"]["generated_by"] in ("local_rules", "rules"), snapshot["plan"]
    # 规则解析的真实结果仍然生效：不要因为模型挂了就把需求丢掉
    assert snapshot["plan"]["options"]["width"] == 1080


def test_restart_downgrades_running_session_to_interrupted(service, api):
    session = _session(api)
    sid = session["session"]["session_id"]
    service.ctx.agent_sessions.db.execute(
        "UPDATE agent_sessions SET state = 'running' WHERE session_id = ?", (sid,))
    active = service.ctx.agent_sessions._active
    if hasattr(active, "discard"):
        active.discard(sid)
    else:
        active.pop(sid, None)

    status, snapshot, _ = api.get("/api/v1/agent/sessions/%s" % sid)
    assert status == 200, snapshot
    assert snapshot["session"]["state"] == "interrupted", snapshot["session"]


def test_submit_failure_is_unknown_and_never_resubmitted(service, api, media, monkeypatch):
    session = _session(api, material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    plan = _plan(api, sid, str(media["a"].parent))

    attempts: list[str] = []

    def boom(self, request):
        attempts.append(request["client_request_id"])
        raise TimeoutError("提交超时（模拟）")

    monkeypatch.setattr(type(service.ctx.manager), "create", boom)

    status, body, _ = _tool(api, sid, "render_preview",
                            {"seconds": 5, "explicit": True, "plan_revision": plan["revision"]})
    # 工具层错误按接口约定以 422 + detail.code 返回，语义是「这次没有提交成功」
    assert status == 422, body
    assert body["detail"]["code"] == "E_EXECUTION_UNKNOWN", body
    assert len(attempts) == 1, "失败后不得自动重提；重试必须由调用方用同一幂等键发起"

    events = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"]
    unknown = [e for e in events if e["type"] == "execution_state"
               and e["payload"].get("state") == "unknown"]
    assert unknown, events
    assert unknown[-1]["payload"]["client_request_id"] == attempts[0]
    assert unknown[-1]["payload"]["error"]["type"] == "TimeoutError"


def test_repeat_preview_reuses_idempotency_key(api, media):
    session = _session(api, material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    plan = _plan(api, sid, str(media["a"].parent))

    first = _tool(api, sid, "render_preview",
                  {"seconds": 4, "explicit": True, "plan_revision": plan["revision"]})
    second = _tool(api, sid, "render_preview",
                   {"seconds": 4, "explicit": True, "plan_revision": plan["revision"]})
    assert first[0] == 200 and second[0] == 200, (first[1], second[1])
    assert first[1]["result"]["task_id"] == second[1]["result"]["task_id"]
    assert first[1]["result"]["created"] is True
    assert second[1]["result"]["created"] is False
