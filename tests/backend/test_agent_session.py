# -*- coding: utf-8 -*-
"""透明对话 Agent：会话/方案/确认/真实预览 的端到端测试（真实 FFmpeg，不 mock）。

覆盖任务书 S3/S5 的关键纪律：
* 目录扫描只在根内、失败逐项保留、中文/空格路径可用；
* 参数只走白名单，方案有真实版本号，陈旧版本补丁返回冲突；
* 预览创建的是真实任务，产物是真文件；
* 开始制作必须服务端确认，确认一次只能用一次，重复提交只产生一个任务；
* 同一 client_message_id 幂等。
"""
from __future__ import annotations

import time

import pytest


def _wait_run(api, session_id: str, timeout: float = 90.0) -> list[dict]:
    """等这一轮跑完，返回全部事件。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, body, _ = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % session_id)
        assert status == 200, body
        events = body["events"]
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


def test_scan_directory_bounded_and_honest(api, media):
    session = _session(api, workspace="agent")
    sid = session["session"]["session_id"]
    root = str(media["a"].parent)
    status, body, _ = api.post("/api/v1/assets/scan",
                               {"root": root, "max_depth": 0, "max_files": 50})
    assert status == 200, body
    assert body["state"] == "partial", body          # 有一个坏素材 → 部分可用
    assert body["valid"] >= 5, body
    assert body["failed"] >= 1, body
    assert body["analysis"]["metadata_only"] is True
    assert body["analysis"]["visual_semantics"] is False
    assert any("坏素材" in (item.get("path") or "") for item in body["errors"]), body["errors"]

    # 目录不存在必须结构化失败，而不是 500 或假成功
    status, bad, _ = api.post("/api/v1/assets/scan", {"root": root + "/不存在的子目录"})
    assert status == 200, bad
    assert bad["state"] == "error" and bad["code"] == "E_SCAN_NOT_FOUND", bad

    # 通过工具读素材：清单版本 +1，素材带 asset_id
    result = _tool(api, sid, "inspect_materials", {"root": root, "max_depth": 0})
    assert result[0] == 200, result[1]
    data = result[1]["result"]
    assert data["manifest_revision"] == 1
    assert data["valid"] >= 5
    assert all(item.get("asset_id") for item in data["assets"])
    assert data["analysis"]["visual_semantics"] is False


def test_message_creates_plan_with_whitelist_options(api, media):
    session = _session(api, workspace="agent", material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "做成竖屏，时长 20 秒，不要乱序"})
    assert status == 200, posted
    events = _wait_run(api, sid)

    types = [event["type"] for event in events]
    assert "run_started" in types and "run_finished" in types, types
    assert "tool_started" in types and "tool_result" in types, types

    status, snapshot, _ = api.get("/api/v1/agent/sessions/%s" % sid)
    assert status == 200, snapshot
    plan = snapshot["plan"]
    assert plan["revision"] == 1
    assert plan["options"]["width"] == 1080 and plan["options"]["height"] == 1920
    assert plan["options"]["target_duration_seconds"] == 20
    assert plan["options"]["shuffle_shots"] is False
    assert plan["generated_by"] in ("rules", "model", "manual")
    assert plan["shots"], "方案必须有镜头"
    # 逐镜模式下不生效的开关必须被明确列出，不能假装生效
    assert plan["unsupported"], plan["unsupported"]

    status, checked, _ = _tool(api, sid, "validate_plan")
    assert status == 200, checked
    assert checked["result"]["ok"] is True, checked["result"]


def test_stale_revision_patch_conflicts(api, media):
    session = _session(api, workspace="agent", material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    assert _tool(api, sid, "propose_plan", {"mode": "shots"})[0] == 200
    status, applied, _ = _tool(api, sid, "apply_plan_patch",
                              {"base_plan_revision": 1, "options_patch": {"fps": 25}})
    assert status == 200, applied
    assert applied["result"]["plan"]["revision"] == 2
    assert applied["result"]["diff"][0]["field"] == "fps"

    # 基于旧版本再打补丁：必须冲突（不静默覆盖）
    status, stale, _ = _tool(api, sid, "apply_plan_patch",
                             {"base_plan_revision": 1, "options_patch": {"fps": 60}})
    assert status == 422, stale
    assert stale["detail"]["code"] == "E_REVISION_CONFLICT", stale

    # 白名单外的键必须被拒绝
    status, unknown, _ = _tool(api, sid, "apply_plan_patch",
                               {"base_plan_revision": 2, "options_patch": {"brightness": 1}})
    assert status == 422
    assert unknown["detail"]["code"] == "E_PATCH_UNSUPPORTED", unknown


def test_shot_edit_and_bounds(api, media, imported):
    session = _session(api, workspace="agent", material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    assert _tool(api, sid, "inspect_materials", {"max_depth": 0})[0] == 200
    assert _tool(api, sid, "propose_plan", {"mode": "shots"})[0] == 200
    status, snapshot, _ = api.get("/api/v1/agent/sessions/%s" % sid)
    plan = snapshot["plan"]
    need = (plan["shots"][0]["source_end_seconds"] - plan["shots"][0]["source_start_seconds"])
    other = [a["asset_id"] for a in snapshot["manifest"]["assets"]
             if a["asset_id"] != plan["shots"][0]["asset_id"]
             and float(a.get("duration") or 0) >= need][0]
    status, edited, _ = _tool(api, sid, "edit_shots", {
        "base_plan_revision": plan["revision"],
        "operations": [{"op": "replace", "shot_index": 0, "asset_id": other}]})
    assert status == 200, edited
    assert edited["result"]["plan"]["shots"][0]["asset_id"] == other

    # 越界起止点必须被拒
    status, bad, _ = _tool(api, sid, "edit_shots", {
        "base_plan_revision": edited["result"]["plan"]["revision"],
        "operations": [{"op": "retime", "shot_index": 0,
                        "source_start_seconds": 0, "source_end_seconds": 9999}]})
    assert status == 422
    assert bad["detail"]["code"] == "E_SHOT_BOUND", bad


def test_preview_creates_real_task(api, media):
    session = _session(api, workspace="agent", material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    assert _tool(api, sid, "propose_plan", {"mode": "shots"})[0] == 200
    status, body, _ = _tool(api, sid, "render_preview", {"seconds": 2, "explicit": True})
    assert status == 200, body
    task_id = body["result"]["task_id"]
    snapshot = api.wait(task_id, timeout=180)
    assert snapshot["state"] == "succeeded", snapshot
    outputs = snapshot["result"]["outputs"]
    assert outputs and outputs[0]["duration"] > 0.5

    status, opened, _ = _tool(api, sid, "open_result", {})
    assert status == 200, opened
    assert opened["result"]["files"][0]["exists"] is True


def test_start_render_requires_confirmation_once(api, media):
    session = _session(api, workspace="agent", material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    assert _tool(api, sid, "propose_plan", {"mode": "shots"})[0] == 200

    status, asked, _ = _tool(api, sid, "start_render", {})
    assert status == 200, asked
    confirmation = asked["result"]["confirmation"]
    assert confirmation["state"] == "pending" and confirmation["digest"]

    status, approved, _ = api.post(
        "/api/v1/agent/sessions/%s/confirmations/%s"
        % (sid, confirmation["confirmation_id"]),
        {"decision": "approve", "digest": confirmation["digest"]})
    assert status == 200, approved
    task_id = approved["result"]["task_id"]

    # 同一条确认不能重复使用
    status, again, _ = api.post(
        "/api/v1/agent/sessions/%s/confirmations/%s"
        % (sid, confirmation["confirmation_id"]),
        {"decision": "approve", "digest": confirmation["digest"]})
    assert status == 409
    assert again["detail"]["code"] == "E_CONFIRMATION_USED", again

    # 摘要不符必须被拒（防止用旧摘要放行新方案）
    status, fresh, _ = _tool(api, sid, "start_render", {})
    other_digest = fresh["result"]["confirmation"]["digest"] + "x"
    status, stale, _ = api.post(
        "/api/v1/agent/sessions/%s/confirmations/%s"
        % (sid, fresh["result"]["confirmation"]["confirmation_id"]),
        {"decision": "approve", "digest": other_digest})
    assert status == 409
    assert stale["detail"]["code"] == "E_CONFIRMATION_STALE", stale

    snapshot = api.wait(task_id, timeout=240)
    assert snapshot["state"] == "succeeded", snapshot


def test_message_idempotent(api, media):
    session = _session(api, workspace="agent", material_root=str(media["a"].parent))
    sid = session["session"]["session_id"]
    body = {"text": "生成 12 秒的方案", "client_message_id": "c-1"}
    status, first, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, body)
    assert status == 200, first
    _wait_run(api, sid)
    status, second, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, body)
    assert status == 200, second
    assert second["duplicate"] is True
    assert second["run_id"] == first["run_id"]

    status, conflict, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                   {"text": "完全不同的话", "client_message_id": "c-1"})
    assert status == 409
    assert conflict["detail"]["code"] == "E_IDEMPOTENCY_CONFLICT", conflict


def test_agent_routes_require_auth(api):
    status, body, _ = api.get("/api/v1/agent/sessions", token="")
    assert status in (401, 403), (status, body)
