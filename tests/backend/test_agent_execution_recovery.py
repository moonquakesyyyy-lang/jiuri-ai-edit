# -*- coding: utf-8 -*-
"""FIX-05：提交结果未知时，只能靠「查询」恢复，不能靠重提或猜测。

对应验收缺陷 P2-E：`manager.create` 抛异常后，会话把「未知」当「失败」，下次 observe 又
悄悄退回旧绑定任务，界面于是显示上一个任务的状态（看起来成功了，其实这次没提交）。
"""
from __future__ import annotations

import json
import shutil
import time
import uuid

import pytest

from agent_harness import (Recorder, ask_confirmation, intent_rows, new_session, persist_task,
                           run_concurrently, session_with_plan, task_rows, tool)
from jiuri.agent_session_service import AgentSessionService, SessionError


def _approve(service, sid: str, confirmation: dict):
    return service.ctx.agent_sessions.confirm(
        sid, confirmation["confirmation_id"], "approve", confirmation["digest"])


def _session_row(service, sid: str) -> dict:
    return dict(service.ctx.db.query_one(
        "SELECT * FROM agent_sessions WHERE session_id = ?", (sid,)))


def _bind(service, sid: str, task_id: str) -> None:
    service.ctx.db.execute("UPDATE agent_sessions SET task_binding = ? WHERE session_id = ?",
                            (json.dumps({"system": "v2", "task_id": task_id}), sid))


def _result_payloads(api, sid: str, task_id: str) -> list[dict]:
    status, body, _ = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)
    assert status == 200, body
    return [event["payload"] for event in body["events"]
            if event["type"] == "execution_result" and event["payload"]["task_id"] == task_id]


def _wait_result(api, sid: str, task_id: str) -> dict:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        payloads = _result_payloads(api, sid, task_id)
        if payloads:
            assert len(payloads) == 1, payloads
            return payloads[0]
        time.sleep(0.02)
    raise AssertionError("恢复的任务完成后没有 execution_result：%s" % task_id)


def _completed_output(service, media, tmp_path, task_id: str) -> dict:
    output = tmp_path / "成片 回写.mp4"
    shutil.copyfile(media["a"], output)
    service.ctx.manager.store.update(
        task_id, state="succeeded", stage="done", progress=1.0,
        result={"output_files": [str(output)], "output_dir": str(tmp_path)})
    return service.ctx.manager.snapshot(task_id)


def _lose_task_response(service, api, sid, kind, task_id, monkeypatch) -> list[str]:
    submitted = []

    def create_then_lose_response(request):
        submitted.append(request["client_request_id"])
        persist_task(service.ctx.manager, request, task_id=task_id)
        raise TimeoutError("响应超时（任务已落库）")

    monkeypatch.setattr(service.ctx.manager, "create", create_then_lose_response)
    if kind == "render":
        confirmation = ask_confirmation(api, sid)
        with pytest.raises(SessionError) as exc:
            _approve(service, sid, confirmation)
        assert exc.value.code == "E_EXECUTION_UNKNOWN"
    else:
        status, body, _ = tool(api, sid, "render_preview", {"seconds": 2, "explicit": True})
        assert status == 422, body
        assert body["detail"]["code"] == "E_EXECUTION_UNKNOWN"
    assert len(submitted) == 1
    return submitted


@pytest.mark.parametrize("kind", ["render", "preview"])
def test_recovered_queued_task_reports_completion_once(service, api, media, tmp_path, monkeypatch, kind):
    monkeypatch.setattr("jiuri.agent_session_service.TASK_WATCH_INTERVAL_SECONDS", 0.01)
    sid, _ = session_with_plan(api, media)
    task_id = "task_recovered_queued"
    submitted = _lose_task_response(service, api, sid, kind, task_id, monkeypatch)

    status, body, _ = tool(api, sid, "observe_execution", {})
    assert status == 200, body
    assert body["result"]["observed"] == "recovered"
    assert body["result"]["state"] == "queued"
    assert task_id in service.ctx.agent_sessions.get_session(sid)["watching_tasks"]
    completed = _completed_output(service, media, tmp_path, task_id)
    payload = _wait_result(api, sid, task_id)
    assert payload["kind"] == kind and payload["state"] == "succeeded"
    assert payload["files"][0]["path"] == completed["result"]["output_files"][0]
    assert payload["files"][0]["exists"] and payload["files"][0]["size_bytes"] > 0

    for _ in range(3):
        status, observed, _ = tool(api, sid, "observe_execution", {})
        assert status == 200 and observed["result"]["state"] == "succeeded", observed
    assert len(_result_payloads(api, sid, task_id)) == 1
    texts = api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    assert sum(payload["files"][0]["path"] in message["text"] for message in texts) == 1
    assert len(submitted) == len(task_rows(service, submitted[0])) == 1
    assert intent_rows(service, sid)[0]["state"] == "resolved"
    refreshed = AgentSessionService(service.ctx)
    assert refreshed.get_session(sid)["session"]["task_binding"]["task_id"] == task_id
    assert sum(event["type"] == "execution_result" and event["payload"]["task_id"] == task_id
               for event in refreshed.events(sid)) == 1


@pytest.mark.parametrize("kind", ["render", "preview"])
def test_recovered_terminal_task_reports_existing_output(service, api, media, tmp_path, monkeypatch, kind):
    monkeypatch.setattr("jiuri.agent_session_service.TASK_WATCH_INTERVAL_SECONDS", 0.01)
    sid, _ = session_with_plan(api, media)
    task_id = "task_recovered_terminal"
    submitted = _lose_task_response(service, api, sid, kind, task_id, monkeypatch)
    _completed_output(service, media, tmp_path, task_id)

    fresh = AgentSessionService(service.ctx)
    body = fresh.call_tool(sid, "observe_execution", {})
    assert body["ok"], body
    assert body["result"]["observed"] == "recovered"
    assert body["result"]["state"] == "succeeded"
    payload = _wait_result(api, sid, task_id)
    assert payload["kind"] == kind and payload["files"][0]["exists"]
    assert len(submitted) == len(task_rows(service, submitted[0])) == 1
    assert intent_rows(service, sid)[0]["state"] == "resolved"


@pytest.mark.parametrize("kind", ["render", "preview"])
def test_resolved_task_restarts_watching_after_service_recreation(service, api, media, tmp_path,
                                                                 monkeypatch, kind):
    monkeypatch.setattr("jiuri.agent_session_service.TASK_WATCH_MAX_SECONDS", 0)
    monkeypatch.setattr("jiuri.agent_session_service.TASK_WATCH_INTERVAL_SECONDS", 0.01)
    sid, _ = session_with_plan(api, media)
    task_id = "task_resolved_restarted"
    submitted = _lose_task_response(service, api, sid, kind, task_id, monkeypatch)
    status, body, _ = tool(api, sid, "observe_execution", {})
    assert status == 200 and body["result"]["observed"] == "recovered", body
    assert intent_rows(service, sid)[0]["state"] == "resolved"
    previous = service.ctx.agent_sessions
    deadline = time.monotonic() + 3
    while previous.watching_tasks(sid) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert previous.watching_tasks(sid) == []

    monkeypatch.setattr("jiuri.agent_session_service.TASK_WATCH_MAX_SECONDS", 60)
    fresh = AgentSessionService(service.ctx)
    body = fresh.call_tool(sid, "observe_execution", {})
    assert body["ok"] and body["result"]["observed"] == "binding", body
    _completed_output(service, media, tmp_path, task_id)
    payload = _wait_result(api, sid, task_id)
    assert payload["kind"] == kind and payload["files"][0]["exists"]
    assert len(submitted) == len(task_rows(service, submitted[0])) == 1


def test_recovery_binding_write_failure_preserves_unknown_intent(service, api, media, tmp_path,
                                                                 monkeypatch):
    monkeypatch.setattr("jiuri.agent_session_service.TASK_WATCH_INTERVAL_SECONDS", 0.01)
    sid, _ = session_with_plan(api, media)
    old_task = "task_previous_binding"
    persist_task(service.ctx.manager, {"client_request_id": "previous-binding", "type": "replicate",
                 "output_dir": str(tmp_path), "options": {}, "inputs": {"shot_mapping": []}}, old_task)
    _bind(service, sid, old_task)
    task_id = "task_recovery_binding_failure"
    submitted = _lose_task_response(service, api, sid, "render", task_id, monkeypatch)
    sessions = service.ctx.agent_sessions
    update = sessions._update

    def fail_binding(session_id, **fields):
        if "task_binding" in fields:
            raise RuntimeError("binding write failed")
        return update(session_id, **fields)

    monkeypatch.setattr(sessions, "_update", fail_binding)
    with pytest.raises(RuntimeError, match="binding write failed"):
        sessions.call_tool(sid, "observe_execution", {})
    pending = intent_rows(service, sid)
    assert len(pending) == 1 and pending[0]["state"] == "unknown", pending
    assert pending[0]["task_id"] == ""
    assert json.loads(_session_row(service, sid)["task_binding"])["task_id"] == old_task
    assert sessions.watching_tasks(sid) == []

    fresh = AgentSessionService(service.ctx)
    body = fresh.call_tool(sid, "observe_execution", {})
    assert body["ok"] and body["result"]["observed"] == "recovered", body
    assert body["result"]["task_id"] == task_id
    assert fresh.get_session(sid)["session"]["task_binding"]["task_id"] == task_id
    assert task_id in fresh.watching_tasks(sid)
    assert len(submitted) == len(task_rows(service, submitted[0])) == 1
    assert len(task_rows(service, "previous-binding")) == 1
    assert intent_rows(service, sid)[0]["state"] == "resolved"
    _completed_output(service, media, tmp_path, task_id)
    assert _wait_result(api, sid, task_id)["files"][0]["exists"]


def test_result_report_is_idempotent_across_service_instances(service, api, media, tmp_path):
    sid = new_session(api)
    task_id = "task_report_once"
    persist_task(service.ctx.manager, {"client_request_id": "report-once", "type": "replicate",
                 "output_dir": str(tmp_path), "options": {}, "inputs": {"shot_mapping": []}}, task_id)
    completed = _completed_output(service, media, tmp_path, task_id)
    sessions = service.ctx.agent_sessions
    fresh = AgentSessionService(service.ctx)
    outcomes = run_concurrently([
        lambda: sessions._report_task_result(sid, completed, "render"),
        lambda: fresh._report_task_result(sid, completed, "render"),
    ])
    assert all(outcome[0] == "ok" for outcome in outcomes), outcomes
    AgentSessionService(service.ctx)._report_task_result(sid, completed, "render")
    assert len(_result_payloads(api, sid, task_id)) == 1
    messages = api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    assert len(messages) == 1 and messages[0]["role"] == "assistant"


def test_result_report_rolls_back_event_when_message_fails(service, api, media, tmp_path, monkeypatch):
    sid = new_session(api)
    task_id = "task_report_atomic"
    persist_task(service.ctx.manager, {"client_request_id": "report-atomic", "type": "replicate",
                 "output_dir": str(tmp_path), "options": {}, "inputs": {"shot_mapping": []}}, task_id)
    completed = _completed_output(service, media, tmp_path, task_id)
    sessions = service.ctx.agent_sessions
    add_message = sessions._add_message

    def fail_message(*args, **kwargs):
        raise RuntimeError("message write failed")

    monkeypatch.setattr(sessions, "_add_message", fail_message)
    with pytest.raises(RuntimeError, match="message write failed"):
        sessions._report_task_result(sid, completed, "render")
    assert _result_payloads(api, sid, task_id) == []
    assert api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"] == []
    monkeypatch.setattr(sessions, "_add_message", add_message)
    sessions._report_task_result(sid, completed, "render")
    assert len(_result_payloads(api, sid, task_id)) == 1
    assert len(api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]) == 1


def test_persisted_task_then_timeout_recovers_by_query(service, api, media, monkeypatch):
    """任务已落库、响应丢失：observe 用请求键找回，全程只提交一次。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    submitted: list[str] = []

    def create_then_lose_response(request):
        submitted.append(request["client_request_id"])
        persist_task(service.ctx.manager, request, task_id="task_persisted_1")
        raise TimeoutError("响应超时（任务已落库）")

    monkeypatch.setattr(service.ctx.manager, "create", create_then_lose_response)

    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_EXECUTION_UNKNOWN", exc.value.code
    assert len(submitted) == 1

    status, body, _ = tool(api, sid, "observe_execution", {})
    assert status == 200, body
    result = body["result"]
    assert result["observed"] == "recovered", result
    assert result["task_id"] == "task_persisted_1"
    assert result["state"] == "queued"
    assert result["recovered"] is True
    assert result["client_request_id"] == submitted[0]

    assert len(submitted) == 1, "恢复路径不许再提交一次"
    assert len(task_rows(service, submitted[0])) == 1, "账本里只能有一条同键任务"
    intents = intent_rows(service, sid)
    assert len(intents) == 1 and intents[0]["state"] == "resolved", intents
    assert json.loads(_session_row(service, sid)["task_binding"])["task_id"] == \
        "task_persisted_1"


def test_unknown_does_not_fall_back_to_previous_binding(service, api, media, monkeypatch):
    """这次提交查不到，就必须报告未知——不能拿上一个任务冒充这次的结果。"""
    sid, _ = session_with_plan(api, media)
    persist_task(service.ctx.manager,
                 {"client_request_id": "old-key", "type": "replicate",
                  "output_dir": "", "options": {}, "inputs": {"shot_mapping": []}},
                 task_id="task_old")
    _bind(service, sid, "task_old")

    confirmation = ask_confirmation(api, sid)
    monkeypatch.setattr(service.ctx.manager, "create",
                        Recorder(error=ConnectionResetError("连接被重置")))
    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_EXECUTION_UNKNOWN"

    status, body, _ = tool(api, sid, "observe_execution", {})
    assert status == 200, body
    result = body["result"]
    assert result["observed"] == "unknown", result
    assert result["state"] == "unknown", result
    assert result["found"] is False
    assert result.get("task_id") != "task_old", "绝不能退回旧绑定"
    assert "task_id" not in result, result


def test_query_never_creates_task(service, api, media, monkeypatch):
    """恢复查询是只读的：多次 observe 不会产生新任务。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    submitted: list[str] = []

    def create_then_lose_response(request):
        submitted.append(request["client_request_id"])
        persist_task(service.ctx.manager, request, task_id="task_persisted_2")
        raise TimeoutError("响应超时")

    monkeypatch.setattr(service.ctx.manager, "create", create_then_lose_response)
    with pytest.raises(SessionError):
        _approve(service, sid, confirmation)

    def _boom(request):  # 任何一次重提都会让用例失败
        raise AssertionError("查询路径不许调用 create")

    monkeypatch.setattr(service.ctx.manager, "create", _boom)
    for _ in range(3):
        status, body, _ = tool(api, sid, "observe_execution", {})
        assert status == 200, body
    assert len(submitted) == 1
    assert len(task_rows(service, submitted[0])) == 1


def test_restart_recovers_by_request_key_without_resubmit(service, api, media, monkeypatch):
    """会话服务重启后（进程内存全丢）仍能靠库里的意图行找回任务。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)

    def create_then_lose_response(request):
        persist_task(service.ctx.manager, request, task_id="task_persisted_3")
        raise TimeoutError("响应超时（恰好在返回前崩溃）")

    monkeypatch.setattr(service.ctx.manager, "create", create_then_lose_response)
    with pytest.raises(SessionError):
        _approve(service, sid, confirmation)

    # 新实例 = 新进程里重建的会话服务（共享同一个库）
    fresh = AgentSessionService(service.ctx)
    result = fresh.call_tool(sid, "observe_execution", {})["result"]
    assert result["observed"] == "recovered", result
    assert result["task_id"] == "task_persisted_3"
    assert intent_rows(service, sid)[0]["state"] == "resolved"


def test_observe_without_pending_intent_uses_binding(service, api, media):
    """没有待恢复意图时，observe 正常按会话绑定查（正向对照，不能一律报未知）。"""
    sid, _ = session_with_plan(api, media)
    persist_task(service.ctx.manager,
                 {"client_request_id": "bound-key", "type": "replicate",
                  "output_dir": "", "options": {}, "inputs": {"shot_mapping": []}},
                 task_id="task_bound")
    _bind(service, sid, "task_bound")

    status, body, _ = tool(api, sid, "observe_execution", {})
    assert status == 200, body
    assert body["result"]["observed"] == "binding"
    assert body["result"]["task_id"] == "task_bound"


def test_same_request_key_concurrent_create_is_deduplicated(service, tmp_path):
    """同一幂等键并发提交：只产生一个任务（账本层兜底，不看会话内存）。"""
    manager = service.ctx.manager
    key = "dup-" + uuid.uuid4().hex
    request = {"schema_version": 1, "client_request_id": key, "type": "replicate",
               "inputs": {"asset_ids": [], "reference_asset_id": None, "shot_mapping": []},
               "options": {"output_count": 1}, "output_dir": str(tmp_path)}

    results = run_concurrently([
        lambda: manager.create(request),
        lambda: manager.create(request),
    ])
    for outcome in results:
        assert outcome[0] == "ok", outcome
    first, second = (outcome[1] for outcome in results)
    created_flags = sorted([bool(first[1]), bool(second[1])])
    assert created_flags == [False, True], (first[1], second[1])
    assert first[0]["task_id"] == second[0]["task_id"]
    assert len(task_rows(service, key)) == 1
