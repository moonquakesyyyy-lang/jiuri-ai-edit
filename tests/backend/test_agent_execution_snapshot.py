# -*- coding: utf-8 -*-
"""FIX-04：执行负载来自「认领时刻冻结的快照」。

对应验收缺陷：`confirm()` 批准后重新读 `current_plan()` 拼请求，方案在「生成摘要」到
「真正提交」之间被改动时，执行的是没被确认过的版本（错版执行）。

本组用例的判定标准只有一条：**执行内容必须等于确认摘要覆盖的那一版内容**。
"""
from __future__ import annotations

import json
import time

import pytest

from agent_harness import (Recorder, ask_confirmation, confirmation_row, run_concurrently,
                           session_with_plan, tool)
from jiuri.agent_session_service import SessionError


def _approve(service, sid: str, confirmation: dict):
    return service.ctx.agent_sessions.confirm(
        sid, confirmation["confirmation_id"], "approve", confirmation["digest"])


def _session_row(service, sid: str) -> dict:
    return dict(service.ctx.db.query_one(
        "SELECT * FROM agent_sessions WHERE session_id = ?", (sid,)))


def test_plan_edit_before_claim_is_stale(service, api, media, monkeypatch):
    """确认之后、认领之前改了方案：旧确认失效，绝不按新版本执行。"""
    sid, plan = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    status, patched, _ = tool(api, sid, "apply_plan_patch",
                              {"base_plan_revision": plan["revision"],
                               "options_patch": {"fps": 25}})
    assert status == 200, patched
    assert patched["result"]["plan"]["revision"] == plan["revision"] + 1

    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_CONFIRMATION_STALE", exc.value.code
    assert recorder.calls == [], "过期确认不能换来提交"
    row = confirmation_row(service, sid, confirmation["confirmation_id"])
    assert row["state"] == "stale", row


def test_plan_edit_after_claim_executes_frozen_payload(service, api, media, monkeypatch):
    """认领之后再改方案：这一次执行仍然是冻结的那一版（错版执行的根因就在这里）。"""
    sid, plan = session_with_plan(api, media)
    confirmed_fps = int(plan["options"]["fps"])
    confirmation = ask_confirmation(api, sid)

    def edit_inside_submit(request):
        # 认领已经完成、快照已经落库，此刻改方案只能产生新版本
        status, body, _ = tool(api, sid, "apply_plan_patch",
                               {"base_plan_revision": plan["revision"],
                                "options_patch": {"fps": 25}})
        assert status == 200, body

    recorder = Recorder(before_create=edit_inside_submit)
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    result = _approve(service, sid, confirmation)
    assert result["state"] == "approved"

    assert len(recorder.calls) == 1
    submitted = recorder.calls[0]
    assert int(submitted["options"]["fps"]) == confirmed_fps, "执行必须用确认过的 fps"
    assert int(submitted["options"]["fps"]) != 25
    assert _session_row(service, sid)["plan_revision"] == plan["revision"] + 1, \
        "方案确实在提交过程中被改过（否则这条用例没有证明力）"

    row = confirmation_row(service, sid, confirmation["confirmation_id"])
    snapshot = json.loads(row["snapshot"])
    assert snapshot, "快照必须落库"
    assert int(snapshot["plan_revision"]) == plan["revision"]
    assert row["request_body"], "冻结的请求体必须留痕"


def test_material_rescan_before_claim_is_stale(service, api, media, monkeypatch):
    """确认之后重扫素材（清单版本变化）：旧确认失效。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    status, rescanned, _ = tool(api, sid, "inspect_materials",
                                {"root": str(media["a"].parent), "max_depth": 0})
    assert status == 200, rescanned
    assert rescanned["result"]["manifest_revision"] == 2

    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_CONFIRMATION_STALE"
    assert recorder.calls == []


def test_output_dir_change_before_claim_is_stale(service, api, media, monkeypatch, tmp_path):
    """确认之后改输出目录：旧确认失效，且执行目录必须等于确认摘要展示的目录。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    moved = tmp_path / "另一个输出目录"
    moved.mkdir()
    service.ctx.db.execute("UPDATE agent_sessions SET output_dir = ? WHERE session_id = ?",
                            (str(moved), sid))

    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_CONFIRMATION_STALE"
    assert recorder.calls == []


def test_confirmed_output_dir_is_the_executed_output_dir(service, api, media, monkeypatch,
                                                         tmp_path):
    """确认时展示的 output_dir 就是真实执行目录（不允许显示一套、执行另一套）。"""
    sid, _ = session_with_plan(api, media)
    chosen = tmp_path / "用户选的目录"
    chosen.mkdir()
    confirmation = ask_confirmation(api, sid, "start_render", {"output_dir": str(chosen)})
    assert confirmation["args"]["output_dir"] == str(chosen)

    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)
    _approve(service, sid, confirmation)

    assert recorder.calls[0]["output_dir"] == str(chosen)
    snapshot = json.loads(confirmation_row(
        service, sid, confirmation["confirmation_id"])["snapshot"])
    assert snapshot["output_dir"] == str(chosen)


def test_legacy_confirmation_without_snapshot_needs_reconfirm(service, api, media,
                                                              monkeypatch):
    """迁移前创建、没有冻结负载的确认：要求重新确认，不猜测用户批准了什么。"""
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    # 模拟迁移前的老行：updated_at 为空（迁移时 DEFAULT '' 填充）
    service.ctx.db.execute(
        "UPDATE agent_session_confirmations SET updated_at = '', snapshot = ''"
        " WHERE session_id = ? AND confirmation_id = ?",
        (sid, confirmation["confirmation_id"]))

    with pytest.raises(SessionError) as exc:
        _approve(service, sid, confirmation)
    assert exc.value.code == "E_CONFIRMATION_NEEDS_RECONFIRM", exc.value.code
    assert recorder.calls == []
    assert confirmation_row(service, sid, confirmation["confirmation_id"])["state"] == "stale"


def test_expired_confirmation_is_rejected_with_timezone_aware_compare(service, api, media,
                                                                      monkeypatch):
    """过期判定按真实时间比较，兼容老数据里 +0800 这种不带冒号的写法。"""
    sid, plan = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    past = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 120))
    assert ":" not in past[-5:], "本用例要的就是不带冒号的旧格式"
    args = confirmation["args"]
    data = _session_row(service, sid)
    digest = service.ctx.agent_sessions._digest_of(data, confirmation["action"], args, past)
    service.ctx.db.execute(
        "UPDATE agent_session_confirmations SET expires_at = ?, digest = ?"
        " WHERE session_id = ? AND confirmation_id = ?",
        (past, digest, sid, confirmation["confirmation_id"]))

    with pytest.raises(SessionError) as exc:
        service.ctx.agent_sessions.confirm(
            sid, confirmation["confirmation_id"], "approve", digest)
    assert exc.value.code == "E_CONFIRMATION_EXPIRED", exc.value.code
    assert recorder.calls == []
    assert confirmation_row(service, sid, confirmation["confirmation_id"])["state"] == "expired"


def test_concurrent_approve_after_plan_edit_still_rejects(service, api, media, monkeypatch):
    """改方案与批准并发：无论谁先，都不能出现「按未确认版本执行」。"""
    sid, plan = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)

    results = run_concurrently([
        lambda: _approve(service, sid, confirmation),
        lambda: tool(api, sid, "apply_plan_patch",
                     {"base_plan_revision": plan["revision"], "options_patch": {"fps": 25}}),
    ])

    approve = results[0]
    row = confirmation_row(service, sid, confirmation["confirmation_id"])
    if approve[0] == "ok":
        # 批准先赢：执行内容必须是批准时那一版
        assert int(recorder.calls[0]["options"]["fps"]) == int(plan["options"]["fps"])
        assert row["state"] == "approved"
    else:
        assert approve[1] == "E_CONFIRMATION_STALE", approve
        assert recorder.calls == []
        assert row["state"] == "stale"
