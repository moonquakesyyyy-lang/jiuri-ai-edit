# -*- coding: utf-8 -*-
"""FIX-03：确认认领的原子性与状态机（重复确认只产生一份副作用）。

对应验收缺陷 P1-C：`confirm()` 原来是「先读状态、再写状态」，两次并发确认都能读到
pending 并各自创建任务。现在要求：认领是一条带条件的 UPDATE + 受影响行数校验，
并且「认领成功」与「副作用只发生一次」必须同时成立。
"""
from __future__ import annotations

import pytest

from agent_harness import (Recorder, ask_confirmation, confirmation_row, intent_rows,
                           run_concurrently, session_with_plan)
from jiuri.agent_session_service import SessionError


def _approve(service, sid: str, confirmation: dict):
    return service.ctx.agent_sessions.confirm(
        sid, confirmation["confirmation_id"], "approve", confirmation["digest"])


def test_double_approve_creates_exactly_one_task(service, api, media, monkeypatch):
    """两次并发 approve：一次成功、一次被拒，任务只建一个。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)

    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    results = run_concurrently([
        lambda: _approve(service, sid, confirmation),
        lambda: _approve(service, sid, confirmation),
    ])

    ok = [item for item in results if item[0] == "ok"]
    failed = [item for item in results if item[0] == "error"]
    assert len(ok) == 1, results
    assert len(failed) == 1, results
    assert failed[0][1] in ("E_CONFIRMATION_USED", "E_CONFIRMATION_IN_FLIGHT"), results
    assert len(recorder.calls) == 1, "确认只能换来一次提交"

    row = confirmation_row(service, sid, confirmation["confirmation_id"])
    assert row["state"] == "approved", row
    assert row["client_request_id"] == recorder.calls[0]["client_request_id"]
    assert row["request_digest"], "认领时必须冻结请求摘要"
    assert row["snapshot"], "认领时必须冻结执行快照"


def test_approve_and_reject_never_both_take_effect(service, api, media, monkeypatch):
    """approve / reject 并发：要么建了任务且状态 approved，要么没建任务且 rejected。"""
    for order in (("approve", "reject"), ("reject", "approve")):
        sid, _ = session_with_plan(api, media)
        confirmation = ask_confirmation(api, sid)
        recorder = Recorder()
        monkeypatch.setattr(service.ctx.manager, "create", recorder)

        def confirm_as(decision: str):
            return service.ctx.agent_sessions.confirm(
                sid, confirmation["confirmation_id"], decision, confirmation["digest"])

        results = run_concurrently([
            (lambda d=order[0]: confirm_as(d)),
            (lambda d=order[1]: confirm_as(d)),
        ])
        assert len([item for item in results if item[0] == "ok"]) == 1, results

        row = confirmation_row(service, sid, confirmation["confirmation_id"])
        if row["state"] == "approved":
            assert len(recorder.calls) == 1, "批准就必须恰好提交一次"
        else:
            assert row["state"] == "rejected", row
            assert recorder.calls == [], "拒绝绝不能产生任务"


def test_claim_after_crash_does_not_reexecute(service, api, media, monkeypatch):
    """认领成功但提交异常（模拟进程在认领后崩溃）：不回到 pending，也不重跑副作用。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)

    recorder = Recorder(error=TimeoutError("提交超时（模拟认领后崩溃）"))
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    with pytest.raises(SessionError) as first:
        _approve(service, sid, confirmation)
    assert first.value.code == "E_EXECUTION_UNKNOWN", first.value.code

    row = confirmation_row(service, sid, confirmation["confirmation_id"])
    assert row["state"] == "submitting", "认领状态必须留住，不能退回 pending"
    assert row["snapshot"], "崩在提交阶段也要留下冻结快照"
    assert row["client_request_id"], "崩在提交阶段也要留下幂等键"

    intents = intent_rows(service, sid)
    assert len(intents) == 1, intents
    assert intents[0]["state"] == "unknown"
    assert intents[0]["client_request_id"] == row["client_request_id"]

    with pytest.raises(SessionError) as again:
        _approve(service, sid, confirmation)
    assert again.value.code in ("E_CONFIRMATION_IN_FLIGHT", "E_CONFIRMATION_USED"), \
        again.value.code
    assert len(recorder.calls) == 1, "重复确认不能带来第二次提交"


def test_repeat_approve_on_consumed_confirmation_is_rejected(service, api, media, monkeypatch):
    """已消费的确认再批准：409 E_CONFIRMATION_USED（既有契约不许回退）。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    first = _approve(service, sid, confirmation)
    assert first["state"] == "approved"

    with pytest.raises(SessionError) as second:
        _approve(service, sid, confirmation)
    assert second.value.code == "E_CONFIRMATION_USED"
    assert len(recorder.calls) == 1


def test_wrong_digest_keeps_confirmation_pending(service, api, media, monkeypatch):
    """客户端带来的摘要不符：拒绝执行，但不替用户作废这条确认。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    with pytest.raises(SessionError) as exc:
        service.ctx.agent_sessions.confirm(
            sid, confirmation["confirmation_id"], "approve", "0" * 64)
    assert exc.value.code == "E_CONFIRMATION_STALE"
    assert recorder.calls == []
    assert confirmation_row(service, sid, confirmation["confirmation_id"])["state"] == "pending"
