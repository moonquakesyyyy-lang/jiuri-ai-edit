# -*- coding: utf-8 -*-
"""小白验收 P1-3 / P1-4 / P1-5 回归。

* P1-3：生产里 ctx.legacy 是进程管理器（只有 info/token），意图解析必须包成网关再查
  「对话」用途；条数「混剪出 2 条」要认；没用模型时写明原因；回复在动作之后拼。
* P1-4：Agent 出片结束后对话里有结果消息（成功写路径，失败写原因）。
* P1-5：Agent 会话默认输出目录跟设置页同一个设置项。
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from agent_harness import Recorder, ask_confirmation, new_session, session_with_plan, tool, wait_run
from jiuri.agent_session_service import _parse_count, parse_intent_rules
from jiuri.legacy_api import LegacyGateway

NEWBIE_TEXT = "我桌面上素材成片文件夹里有一条视频，帮我照着它的节奏复刻一条，然后再混剪出 2 条 30 秒左右的竖屏带货视频"


# ---------------------------------------------------------------- 条数解析
@pytest.mark.parametrize("text,count", [
    (NEWBIE_TEXT, 2),
    ("做两条竖屏", 2),
    ("生成3个", 3),
    ("要 5 版", 5),
    ("出 2 条成片", 2),
    ("2 条 20 秒的视频", 2),
])
def test_parse_count_recognises_common_phrasing(text, count):
    assert _parse_count(text) == count


@pytest.mark.parametrize("text", ["把第二条的配音换成男声", "时长 30 秒", "1080 个像素", "做好了吗"])
def test_parse_count_ignores_non_counts(text):
    assert _parse_count(text) is None


def test_newbie_sentence_rules_parse_all_parameters():
    options = parse_intent_rules(NEWBIE_TEXT)["options"]
    assert options["output_count"] == 2
    assert options["target_duration_seconds"] == 30.0
    assert (options["width"], options["height"]) == (1080, 1920)


# ---------------------------------------------------------------- 网关解析
def test_intent_gateway_wraps_production_supervisor(service):
    """生产形状：只有 info/token 的管理器 → 必须包成 LegacyGateway，不能直接调 agent_status。"""
    sessions = service.ctx.agent_sessions if hasattr(service.ctx, "agent_sessions") else None
    svc = sessions or _session_service(service)
    original = service.ctx.legacy
    try:
        service.ctx.legacy = SimpleNamespace(info=lambda: {"ready": False, "error": "启动中"},
                                             token="t")
        gateway = svc._intent_gateway()
        assert isinstance(gateway, LegacyGateway)
        status = svc._intent_model_status(gateway)
        assert status["configured"] is False and status["reason"]
    finally:
        service.ctx.legacy = original


def _session_service(service):
    from jiuri.agent_session_service import AgentSessionService
    return AgentSessionService(service.ctx)


def _chat_ready(monkeypatch, reply, roles: dict | None = None, has_key: bool = True):
    """把 LegacyGateway 的上游调用换成可控结果，走的是生产那条包装路径。

    ``reply`` 可以是单个回复，也可以是一串回复：按顺序用于同一轮里的多次模型调用
    （工具执行后模型还要再决策一次），序列用完后重复最后一条。
    """
    calls = {"chat": 0, "bodies": []}
    queue = list(reply) if isinstance(reply, (list, tuple)) else [reply]
    monkeypatch.setattr(LegacyGateway, "info", lambda self: {"ready": True,
                                                             "baseUrl": "http://127.0.0.1:9"})
    settings = {"profiles": [{"name": "dsh", "has_key": has_key, "model": "m"}],
                "roles": roles if roles is not None else {"chat": "dsh"}}
    monkeypatch.setattr(LegacyGateway, "model_settings", lambda self: (settings, "dsh"))

    def fake_request(self, path, method="GET", body=None, timeout=30, query=None,
                     queue_callback=None):
        if path == "/api/ai/chat":
            calls["chat"] += 1
            calls["bodies"].append(dict(body or {}))
            item = queue.pop(0) if len(queue) > 1 else queue[0]
            return {"ok": True, **item} if isinstance(item, dict) else {"ok": True, "reply": item}
        raise AssertionError("unexpected legacy call %s" % path)

    monkeypatch.setattr(LegacyGateway, "request", fake_request)
    return calls


def _assistant_texts(api, sid):
    messages = api.get("/api/v1/agent/sessions/%s/messages" % sid)[1]["messages"]
    return [m["text"] for m in messages if m["role"] == "assistant"]


def test_model_tool_loop_builds_validated_model_plan_and_sends_history(service, api, media, monkeypatch):
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    sid = new_session(api, material_root=str(media["a"].parent))
    status, scan, _ = tool(api, sid, "inspect_materials",
                           {"root": str(media["a"].parent), "max_depth": 0})
    assert status == 200, scan
    asset = scan["result"]["assets"][0]
    model_reply = json.dumps({
        "reply": "我会按这段素材的前 3 秒安排第一镜。",
        "tool_calls": [{"tool": "propose_plan", "args": {
            "mode": "shots", "options": {"target_duration_seconds": 3},
            "shots": [{"asset_id": asset["asset_id"], "source_start_seconds": 0,
                       "source_end_seconds": 3}],
            "rationale": "选择当前清单中时长足够的素材片段。"}}],
    }, ensure_ascii=False)
    # 第一次是工具决策；工具真实返回后模型再做一次决策，这次不再需要工具。
    calls = _chat_ready(monkeypatch, [model_reply, '{"reply":"方案已生成：1 镜，共 3 秒。"}'])
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "请按现有素材做一个 3 秒逐镜方案"})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    snapshot = api.get("/api/v1/agent/sessions/%s" % sid)[1]
    plan = snapshot["plan"]
    assert plan["revision"] == 1, plan
    assert plan["generated_by"] == "model", plan
    assert plan["source"]["generated_by"] == "model", plan
    assert plan["shots"][0]["asset_id"] == asset["asset_id"]
    assert plan["shots"][0]["source_end_seconds"] == 3
    assert plan["rationale"] == "选择当前清单中时长足够的素材片段。"
    assert any(event["type"] == "tool_result" and event["payload"].get("tool") == "propose_plan"
               and event["payload"]["ok"] for event in events)
    assert calls["chat"] == 2, "工具执行后必须让模型基于真实结果再决策一次"
    assert "\"asset_id\": \"%s\"" % asset["asset_id"] in calls["bodies"][0]["system"]
    assert str(media["a"].parent) not in calls["bodies"][0]["system"]
    assert calls["bodies"][0]["messages"] == []
    # 第二次模型输入带回去的是工具的真实结果，而不是模型自己预排的后续动作。
    second_system = calls["bodies"][1]["system"]
    assert "tool_feedback" in second_system
    assert "\"tool\": \"propose_plan\"" in second_system
    assert str(media["a"].parent) not in second_system
    assert "方案已生成" in " ".join(_assistant_texts(api, sid))

    # 下一轮模型输入包含前面所有用户与助手消息，形成真正的多轮上下文。
    third = _chat_ready(monkeypatch, '{"reply":"第一镜来自素材清单。"}')
    status, posted2, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                  {"text": "第一镜选的是哪条素材？"})
    assert status == 200, posted2
    wait_run(api, sid, run_id=posted2["run_id"])
    messages = third["bodies"][0]["messages"]
    # 本轮用户消息由 prompt 传，历史里是本会话已落库的上一条用户话和助手回复。
    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert "3 秒逐镜方案" in messages[0]["content"]
    assert "当前方案 v1" in messages[1]["content"]


def test_model_agent_loop_chains_tool_result_into_next_decision(service, api, media, monkeypatch):
    """真正的 Agent 循环：先调工具，看到真实结果后再决定下一步，而不是一次预排。"""
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    sid = new_session(api, material_root=str(media["a"].parent))
    status, scan, _ = tool(api, sid, "inspect_materials",
                           {"root": str(media["a"].parent), "max_depth": 0})
    assert status == 200, scan
    asset = scan["result"]["assets"][0]
    calls = _chat_ready(monkeypatch, [
        '{"reply":"先读一遍素材清单。","tool_calls":[{"tool":"inspect_materials","args":{}}]}',
        json.dumps({"reply": "清单已读到，按第一条素材出 3 秒方案。", "tool_calls": [
            {"tool": "propose_plan", "args": {
                "mode": "shots", "options": {"target_duration_seconds": 3},
                "shots": [{"asset_id": asset["asset_id"], "source_start_seconds": 0,
                           "source_end_seconds": 3}]}}]}, ensure_ascii=False),
        '{"reply":"方案已按清单生成。"}',
    ])
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "看一下素材，然后给我出个方案"})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    plan = api.get("/api/v1/agent/sessions/%s" % sid)[1]["plan"]
    assert plan["generated_by"] == "model"
    assert plan["shots"][0]["asset_id"] == asset["asset_id"]
    assert calls["chat"] == 3, "每一步工具执行后都应让模型基于结果继续决策"
    assert "tool_feedback" in calls["bodies"][1]["system"]
    assert "tool_feedback" in calls["bodies"][2]["system"]
    assert "方案已按清单生成" in " ".join(_assistant_texts(api, sid))


def test_invalid_model_shots_never_become_a_model_plan(service, api, media, monkeypatch):
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    sid = new_session(api, material_root=str(media["a"].parent))
    status, scan, _ = tool(api, sid, "inspect_materials",
                           {"root": str(media["a"].parent), "max_depth": 0})
    assert status == 200, scan
    calls = _chat_ready(monkeypatch, [
        json.dumps({"reply": "我编一条素材。", "tool_calls": [
            {"tool": "propose_plan", "args": {"mode": "shots", "shots": [
                {"asset_id": "asset_not_in_manifest", "source_start_seconds": 0,
                 "source_end_seconds": 3}]}}]}, ensure_ascii=False),
        '{"reply":"这条素材不存在，需要你确认用哪一条。"}',
    ])
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "用第一条素材做 3 秒方案"})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    assert api.get("/api/v1/agent/sessions/%s" % sid)[1]["plan"] is None
    assert calls["chat"] == 2
    assert "E_MODEL_PLAN" in calls["bodies"][1]["system"]
    assert "不存在" in " ".join(_assistant_texts(api, sid))


def test_model_context_scrubs_absolute_paths(service, api, media, monkeypatch):
    """发给模型的对话历史和工具结果里不能出现本机绝对路径。"""
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    sid = new_session(api, material_root=str(media["a"].parent))
    svc = _session_service(service)
    svc._add_message(sid, "assistant", "输出目录：%s\\out\\成片.mp4" % media["a"].parent, "", "")
    history, state = svc._model_context(sid, "继续", "run_test")
    blob = json.dumps(history, ensure_ascii=False) + json.dumps(state, ensure_ascii=False)
    assert "[本地路径]" in history[-1]["content"], history
    assert str(media["a"].parent) not in blob
    feedback = svc._safe_model_tool_feedback(
        "open_result", {"ok": True, "result": {"path": "%s\\out\\成片.mp4" % media["a"].parent,
                                               "note": "文件在 %s 下" % media["a"].parent}})
    assert str(media["a"].parent) not in json.dumps(feedback, ensure_ascii=False)


def test_model_cannot_bypass_render_confirmation(service, api, media, monkeypatch):
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    reply = json.dumps({"reply": "我现在开始制作。", "tool_calls": [
        {"tool": "start_render", "args": {}}]}, ensure_ascii=False)
    _chat_ready(monkeypatch, reply)
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "先给我看一下方案"})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    assert not [event for event in events if event["type"] == "confirmation_required"]
    assert not [event for event in events if event["type"] == "tool_started"
                and event["payload"].get("tool") == "start_render"]
    assert "本轮明确提出" in " ".join(_assistant_texts(api, sid))


def test_empty_model_content_preserves_truncation_metadata(service, api, media, monkeypatch):
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    _chat_ready(monkeypatch, {"reply": "", "finish_reason": "length",
                              "has_reasoning_content": True,
                              "usage": {"completion_tokens": 4096}})
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "做成 20 秒竖屏"})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    model_card = next(event["payload"] for event in events
                      if event["type"] == "tool_result"
                      and event["payload"].get("tool") == "parse_intent")
    assert model_card["result"]["response"]["finish_reason"] == "length"
    assert model_card["result"]["response"]["has_reasoning_content"] is True
    assert "输出被截断" in model_card["error"]["message"]
    assert "本轮未使用模型" in " ".join(_assistant_texts(api, sid))


def test_production_shaped_legacy_uses_chat_model(service, api, media, monkeypatch):
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    calls = _chat_ready(monkeypatch, '{"options": {"target_duration_seconds": 30}, "wants_plan": true}')
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, {"text": NEWBIE_TEXT})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    assert calls["chat"] == 1, "已配置「对话」用途时必须调模型"
    cards = [e for e in events if e["type"] == "tool_result"
             and e["payload"].get("tool") == "parse_intent"]
    assert cards and cards[-1]["payload"]["ok"] is True
    reply = next(t for t in _assistant_texts(api, sid) if t.startswith("已识别需求"))
    assert "本轮未使用模型" not in reply
    # 模型漏掉的「2 条」由规则补上；回复在方案生成之后拼，不能写「还没有方案」
    assert "成片数量" in reply and "2" in reply, reply
    assert "还没有方案" not in reply and "当前方案 v1" in reply, reply
    assert "需要在「爆款复刻」页" not in "".join(_assistant_texts(api, sid))


def test_intent_call_leaves_room_for_reasoning_models(service, api, media, monkeypatch):
    """推理型模型 700 token 全用在思考上、正文 0 字：额度要够，空内容要说清原因。"""
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    _chat_ready(monkeypatch, "")
    seen = {}
    original = LegacyGateway.request

    def spy(self, path, method="GET", body=None, timeout=30, query=None,
            queue_callback=None):
        if path == "/api/ai/chat":
            seen["max_tokens"] = (body or {}).get("max_tokens")
        return original(self, path, method, body, timeout, query)

    monkeypatch.setattr(LegacyGateway, "request", spy)
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, {"text": "做成竖屏 20 秒"})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    assert seen["max_tokens"] >= 4096
    reply = next(t for t in _assistant_texts(api, sid) if t.startswith("已识别需求"))
    assert "空内容" in reply and "推理型模型" in reply, reply


def test_user_stated_count_beats_model_sum(service, api, media, monkeypatch):
    """真实模型把「复刻一条 + 混剪 2 条」加成 3：条数以原句明说的 2 为准。"""
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    _chat_ready(monkeypatch, '{"options": {"output_count": 3, "target_duration_seconds": 30}}')
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, {"text": NEWBIE_TEXT})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    reply = next(t for t in _assistant_texts(api, sid) if t.startswith("已识别需求"))
    assert "成片数量→2" in reply and "成片数量→3" not in reply, reply
    plan = api.get("/api/v1/agent/sessions/%s" % sid)[1]["plan"]
    assert plan["options"]["output_count"] == 2


def test_unconfigured_chat_role_states_reason(service, api, media, monkeypatch):
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    calls = _chat_ready(monkeypatch, "{}", roles={})
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "做成竖屏 20 秒"})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    assert calls["chat"] == 0
    reply = next(t for t in _assistant_texts(api, sid) if t.startswith("已识别需求"))
    assert "本轮未使用模型" in reply and "原因：" in reply and "对话" in reply, reply


def test_next_message_right_after_run_finished_is_not_busy(service, api, media):
    """客户端一看到 run_finished 就发下一句，不能撞 E_SESSION_BUSY。"""
    sid = new_session(api, material_root=str(media["a"].parent))
    run_ids = []
    for text in ("做成竖屏 20 秒", "现在进行到哪一步了？", "做好了吗？成片在哪？"):
        status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, {"text": text})
        assert status == 200, posted
        run_ids.append(posted["run_id"])
        wait_run(api, sid, run_id=posted["run_id"])
    # 事件顺序：下一轮的 run_started 必须排在上一轮终态事件之后
    events = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"]
    seq = {(e["run_id"], e["type"]): e["seq"] for e in events}
    for prev, nxt in zip(run_ids, run_ids[1:]):
        terminal = seq.get((prev, "run_finished")) or seq.get((prev, "run_failed"))
        assert terminal and seq[(nxt, "run_started")] > terminal, (prev, nxt, seq)


# ---------------------------------------------------------------- P1-4 结果消息
def _wait_result(api, sid, timeout=180.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        events = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"]
        hits = [e for e in events if e["type"] == "execution_result"]
        if hits:
            return hits[-1]["payload"]
        time.sleep(0.3)
    raise AssertionError("出片结束后没有 execution_result 事件")


def test_render_result_message_lists_outputs(service, api, media, tmp_path):
    sid, _plan = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid, "start_render")
    status, approved, _ = api.post(
        "/api/v1/agent/sessions/%s/confirmations/%s" % (sid, confirmation["confirmation_id"]),
        {"decision": "approve", "digest": confirmation["digest"]})
    assert status == 200, approved
    payload = _wait_result(api, sid)
    assert payload["task_id"] == approved["result"]["task_id"]
    assert payload["state"] == "succeeded", payload
    assert payload["files"] and all(f["exists"] for f in payload["files"])
    assert payload["output_dir"]
    texts = _assistant_texts(api, sid)
    assert any(t.startswith("已完成") and payload["files"][0]["path"] in t for t in texts), texts


def test_failed_task_result_message_states_reason(service, api, media):
    svc = _session_service(service)
    sid = new_session(api, material_root=str(media["a"].parent))
    svc._report_task_result(sid, {"task_id": "task_x", "state": "failed",
                                  "error": {"code": "E_FFMPEG", "message": "编码失败",
                                            "detail": "exit 1"}}, "render")
    texts = _assistant_texts(api, sid)
    assert any("成片任务失败：编码失败" in t and "task_x" in t for t in texts), texts
    events = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % sid)[1]["events"]
    result = [e for e in events if e["type"] == "execution_result"][-1]["payload"]
    assert result["state"] == "failed" and result["error"]["code"] == "E_FFMPEG"


# ---------------------------------------------------------------- P1-7 / P1-8 结果实时到达
def _sse_until(api, sid: str, after_seq: int, needle: str, timeout: float = 120.0) -> str:
    """空闲会话上开真实 SSE，读到 needle 为止；流提前关闭就返回已读内容。"""
    import urllib.request
    url = "%s/api/v1/agent/sessions/%s/events/stream?after_seq=%d" % (api.base_url, sid, after_seq)
    request = urllib.request.Request(url)
    request.add_header("Authorization", "Bearer " + api.token)
    chunks: list[str] = []
    deadline = time.time() + timeout
    with urllib.request.urlopen(request, timeout=timeout) as response:
        while time.time() < deadline:
            line = response.readline()
            if not line:
                break  # 服务端收流
            text = line.decode("utf-8", "replace")
            chunks.append(text)
            if needle in text:
                break
    return "".join(chunks)


@pytest.mark.parametrize("kind", ["render", "preview"])
def test_idle_stream_stays_open_until_task_result(service, api, media, kind):
    """P1-7/P1-8：轮次已结束（会话空闲）时任务还在跑，事件流不能收，结果要直接推到客户端。"""
    sid, _plan = session_with_plan(api, media)
    if kind == "render":
        confirmation = ask_confirmation(api, sid, "start_render")
        status, body, _ = api.post(
            "/api/v1/agent/sessions/%s/confirmations/%s" % (sid, confirmation["confirmation_id"]),
            {"decision": "approve", "digest": confirmation["digest"]})
    else:
        status, body, _ = tool(api, sid, "render_preview", {"seconds": 2, "explicit": True})
    assert status == 200, body
    snap = api.get("/api/v1/agent/sessions/%s" % sid)[1]
    assert snap["session"]["state"] != "running"
    after = int(snap["events_seq"])
    text = _sse_until(api, sid, after, "execution_result")
    assert "execution_result" in text, "空闲时事件流提前收了，结果没推到：%s" % text[-500:]
    # 结果报完后等待集合清空，快照里看得到；之后事件流会正常收
    deadline = time.time() + 10
    while time.time() < deadline:
        snap = api.get("/api/v1/agent/sessions/%s" % sid)[1]
        if not snap["watching_tasks"]:
            break
        time.sleep(0.2)
    assert snap["watching_tasks"] == []
    started = time.time()
    _sse_until(api, sid, int(snap["events_seq"]), "never-appears", timeout=15)
    assert time.time() - started < 10, "没有在等的任务时空闲事件流应该很快收掉"


# ---------------------------------------------------------------- P1-5 输出目录
def test_session_default_output_dir_follows_settings(service, api, tmp_path):
    target = tmp_path / "统一输出"
    service.ctx.settings.update({"output_dir": str(target)})
    sid = new_session(api)
    session = api.get("/api/v1/agent/sessions/%s" % sid)[1]["session"]
    assert session["output_dir"] == str(target)
    assert api.get("/api/v1/settings")[1]["output_dir"] == str(target)


def test_existing_default_session_uses_updated_system_output(service, api, media, monkeypatch, tmp_path):
    sid, _ = session_with_plan(api, media)
    target = tmp_path / "新输出目录"
    status, saved, _ = api.put("/api/v1/settings", {"output_dir": str(target)})
    assert status == 200, saved
    session = api.get("/api/v1/agent/sessions/%s" % sid)[1]
    assert session["session"]["output_dir"] == str(target)
    assert session["workspace_context"]["output_dir"] == str(target)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)
    status, body, _ = tool(api, sid, "render_preview", {"seconds": 2, "explicit": True})
    assert status == 200, body
    assert recorder.calls[0]["output_dir"] == str(target)
    confirmation = ask_confirmation(api, sid)
    assert confirmation["args"]["output_dir"] == str(target)


def test_explicit_session_output_survives_system_setting_change(service, api, tmp_path):
    target = tmp_path / "固定项目输出"
    service.ctx.settings.update({"output_dir": str(target)})
    sid = new_session(api, output_dir=str(target))
    status, saved, _ = api.put("/api/v1/settings", {"output_dir": str(tmp_path / "其他输出")})
    assert status == 200, saved
    session = api.get("/api/v1/agent/sessions/%s" % sid)[1]["session"]
    assert session["output_dir"] == str(target)


def test_system_output_change_invalidates_pending_render(service, api, media, monkeypatch, tmp_path):
    sid, _ = session_with_plan(api, media)
    confirmation = ask_confirmation(api, sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)
    status, saved, _ = api.put("/api/v1/settings", {"output_dir": str(tmp_path / "更改后")})
    assert status == 200, saved
    status, body, _ = api.post(
        "/api/v1/agent/sessions/%s/confirmations/%s" % (sid, confirmation["confirmation_id"]),
        {"decision": "approve", "digest": confirmation["digest"]})
    assert status == 409, body
    assert body["detail"]["code"] == "E_CONFIRMATION_STALE"
    assert recorder.calls == []


def test_count_change_sentence_keeps_model_value(service, api, media, monkeypatch):
    """「从 2 条改为 3 条」规则只认到 2，不能拿它覆盖模型给的 3。"""
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    _chat_ready(monkeypatch, '{"options": {"output_count": 3}, "wants_plan": true}')
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "把成片数量从 2 条改为 3 条"})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    reply = next(t for t in _assistant_texts(api, sid) if t.startswith("已识别需求"))
    assert "成片数量→3" in reply, reply


def test_source_clip_count_does_not_override_model(service, api, media, monkeypatch):
    """「文件夹里有3条素材，混剪成 2 个」：3 是素材条数，不能顶掉模型给的 2。"""
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    _chat_ready(monkeypatch, '{"options": {"output_count": 2}, "wants_plan": true}')
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid,
                                 {"text": "文件夹里有3条素材，混剪成 2 个"})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    reply = next(t for t in _assistant_texts(api, sid) if t.startswith("已识别需求"))
    assert "成片数量→2" in reply and "成片数量→3" not in reply, reply


def test_model_questions_capped_service_notes_kept(service, api, media, monkeypatch):
    """模型追问最多3条，同一句追问只展示一次。"""
    monkeypatch.setattr(service.ctx, "legacy", SimpleNamespace(info=lambda: {}, token="t"))
    questions = ["问题%d？" % i for i in range(1, 7)] + ["问题1？"]
    _chat_ready(monkeypatch, json.dumps({"options": {}, "requires_clarification": questions},
                                        ensure_ascii=False))
    sid = new_session(api, material_root=str(media["a"].parent))
    status, posted, _ = api.post("/api/v1/agent/sessions/%s/messages" % sid, {"text": NEWBIE_TEXT})
    assert status == 200, posted
    wait_run(api, sid, run_id=posted["run_id"])
    reply = next(t for t in _assistant_texts(api, sid) if t.startswith("已识别需求"))
    assert "问题3？" in reply and "问题4？" not in reply, reply
    assert reply.count("问题1？") == 1, reply
    assert "需要在「爆款复刻」页" not in reply, reply
