from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent_harness import new_session, tool, wait_run


def gateway(service, monkeypatch, decisions, before_reply=None):
    contexts = []

    class Gateway:
        def agent_status(self):
            return {"ready": True, "configured": True}

        def request(self, path, method="POST", body=None, **kwargs):
            assert body.get("json_mode") is True and body.get("json_fallback") is True
            from jiuri.agent_tool_registry import decision_schema
            context = json.loads(body['system'].split('当前会话真实状态：', 1)[1])
            assert body["json_schema"] == decision_schema(context['tool_policy']['tools'])
            assert "工具参数 JSON Schema：" in body["system"]
            assert body["json_schema"]["properties"]["tool_calls"]["items"]["anyOf"]
            contexts.append(json.loads(body["system"].split("当前会话真实状态：", 1)[1]))
            if before_reply:
                before_reply(len(contexts))
            return {"reply": json.dumps(decisions[min(len(contexts) - 1, len(decisions) - 1)])}

    monkeypatch.setattr(service.ctx.agent_sessions, "_intent_gateway", lambda: Gateway())
    return contexts


def send(api, sid, text):
    status, posted, _ = api.post(f"/api/v1/agent/sessions/{sid}/messages", {"text": text})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    current = [event for event in events if event.get("run_id") == posted["run_id"]]
    assert not any(event["type"] == "run_failed" for event in current), current
    return current


@pytest.mark.parametrize('limit,expected', [(6, 6), (4, 4), (True, 4), (0, 4), (33, 4)])
def test_framework_step_limit_is_configurable_and_observed(service, api, monkeypatch, limit, expected):
    service.ctx.settings.update({'limits': {'agent_tool_steps': limit}})
    sid = new_session(api)
    gateway(service, monkeypatch, [{'tool_calls': [{'tool': 'discover_tools', 'args': {'group': group}}]}
                                  for group in ['research', 'materials', 'plan', 'speech', 'story', 'subtitle', 'precut']])
    events = send(api, sid, '查看可用创作能力')
    stopped = [event['payload'] for event in events if event['type'] == 'agent_runtime_stopped']
    assert stopped == [{'reason': 'step_limit', 'executed_tool_steps': expected, 'max_tool_steps': expected}]


def test_identical_read_only_observations_stop_without_extra_model_calls(service, api, monkeypatch):
    service.ctx.settings.update({'limits': {'agent_tool_steps': 12}})
    sid = new_session(api)
    contexts = gateway(service, monkeypatch, [{'tool_calls': [{'tool': 'discover_tools', 'args': {}}]}])
    events = send(api, sid, '查看可用创作能力')
    stopped = [event['payload'] for event in events if event['type'] == 'agent_runtime_stopped']
    assert stopped == [{'reason': 'no_progress', 'executed_tool_steps': 3, 'max_tool_steps': 12}]
    assert len(contexts) == 3


def test_framework_completion_reason_is_explicit(service, api, monkeypatch):
    sid = new_session(api)
    gateway(service, monkeypatch, [{'tool_calls': [{'tool': 'discover_tools', 'args': {}}]}, {'reply': '已读取能力。'}])
    events = send(api, sid, '查看可用创作能力')
    stopped = [event['payload'] for event in events if event['type'] == 'agent_runtime_stopped']
    assert stopped[0]['reason'] == 'model_finished'
    assert stopped[0]['executed_tool_steps'] == 1


def test_alternating_read_cycle_stops_inside_framework(service, api, monkeypatch):
    service.ctx.settings.update({'limits': {'agent_tool_steps': 12}})
    sid = new_session(api)
    decisions = [{'tool_calls': [{'tool': 'discover_tools', 'args': {'group': group}}]}
                 for group in ['research', 'story'] * 4]
    contexts = gateway(service, monkeypatch, decisions)
    events = send(api, sid, '查看调研和故事创作能力')
    stopped = [event['payload'] for event in events if event['type'] == 'agent_runtime_stopped']
    assert stopped == [{'reason': 'no_progress', 'executed_tool_steps': 6, 'max_tool_steps': 12}]
    assert len(contexts) == 6


@pytest.mark.parametrize('event_failure', [False, True])
def test_runtime_failure_preserves_original_error(service, api, monkeypatch, event_failure):
    from smolagents import ToolCallingAgent
    from jiuri.agent_runtime import run_agent

    sid = new_session(api)
    sessions = service.ctx.agent_sessions
    recorded = []
    original = sessions.append_event

    def append(session_id, run_id, kind, payload):
        if kind == 'agent_runtime_stopped':
            recorded.append(payload)
            if event_failure:
                raise RuntimeError('event persistence unavailable')
        return original(session_id, run_id, kind, payload)

    def fail(*args, **kwargs):
        raise ValueError('original framework failure')

    monkeypatch.setattr(sessions, 'append_event', append)
    monkeypatch.setattr(ToolCallingAgent, 'run', fail)
    with pytest.raises(ValueError, match='original framework failure'):
        run_agent(sessions, sid, 'failure-probe', '查看能力', {})
    assert recorded == [{'reason': 'error', 'executed_tool_steps': 0, 'max_tool_steps': 4}]


def test_extended_runtime_still_stops_at_render_confirmation(service, api, media, monkeypatch):
    from agent_harness import session_with_plan

    service.ctx.settings.update({'limits': {'agent_tool_steps': 12}})
    sid, plan = session_with_plan(api, media)
    contexts = gateway(service, monkeypatch, [
        {'tool_calls': [{'tool': 'validate_plan', 'args': {}}]},
        {'tool_calls': [{'tool': 'start_render', 'args': {'plan_revision': plan['revision']}}]},
        {'tool_calls': [{'tool': 'start_render', 'args': {'plan_revision': plan['revision']}}]},
    ])
    events = send(api, sid, '核对当前方案，然后开始制作')
    stopped = [event['payload'] for event in events if event['type'] == 'agent_runtime_stopped']
    assert stopped[0]['reason'] == 'confirmation_required'
    assert len(contexts) == 2
    assert len(service.ctx.agent_sessions.pending_confirmations(sid)) == 1
    assert not service.ctx.manager.store.list()


def test_research_sources_feed_plan_and_survive_next_turn(service, api, media, monkeypatch):
    from ddgs.ddgs import DDGS

    calls = []

    def search(self, query, **kwargs):
        calls.append(query)
        return [{"title": "图书展示节奏", "href": "https://example.org/books", "body": "先展示问题，再翻页演示。"}]

    monkeypatch.setattr(DDGS, "text", search)
    sid = new_session(api, material_root=str(media["a"].parent))
    contexts = gateway(service, monkeypatch, [
        {"tool_calls": [{"tool": "research_web", "args": {"query": "图书短视频开头"}}]},
        {"tool_calls": [{"tool": "propose_plan", "args": {"mode": "shots"}}]},
        {"reply": "先展示问题，再翻页演示。来源：https://example.org/books"},
        {"reply": "沿用已查到的图书展示节奏。"},
    ])
    events = send(api, sid, "上网调研图书短视频节奏，然后给素材出方案")
    assert calls == ["图书短视频开头"]
    assert any(event["type"] == "agent_runtime" and event["payload"]["framework"] == "smolagents" for event in events)
    assert contexts[1]["tool_feedback"][0]["result"]["sources"][0]["url"] == "https://example.org/books"
    assert service.ctx.agent_sessions.current_plan(sid)
    send(api, sid, "沿用刚才的调研建议")
    outcomes = contexts[-1]["recent_tool_outcomes"]
    assert any(item.get("result", {}).get("sources") for item in outcomes)
    assert len(calls) == 1


def test_observe_intent_without_task_does_not_block_current_request(service, api, media, monkeypatch):
    sid = new_session(api, material_root=str(media["a"].parent))
    contexts = gateway(service, monkeypatch, [
        {"reply": "先完成这项需求，再生成剪辑方案。"},
        {"tool_calls": [{"tool": "propose_plan", "args": {
            "mode": "shots", "_tool": "propose_plan"}}]},
        {"reply": "逐镜方案已准备。"},
    ])
    events = send(api, sid, "帮我看看当前状态，再生成逐镜方案")
    assert len(contexts) == 3
    assert not any(event["type"] == "tool_started" and
                   event["payload"].get("tool") == "observe_execution" for event in events)
    assert service.ctx.agent_sessions.current_plan(sid)


def test_observe_intent_without_task_proceeds_through_framework_tools(service, api, media, monkeypatch):
    sid = new_session(api, material_root=str(media["a"].parent))
    contexts = gateway(service, monkeypatch, [
        {"action": "observe", "mode": "shots", "wants_plan": True},
        {"tool_calls": [{"tool": "propose_plan", "args": {
            "mode": "shots", "_tool": "propose_plan"}}]},
        {"reply": "逐镜方案已准备。"},
    ])
    events = send(api, sid, "帮我看看当前状态，再生成逐镜方案")
    assert len(contexts) == 3
    assert not any(event["type"] == "tool_started" and
                   event["payload"].get("tool") == "observe_execution" for event in events)
    assert service.ctx.agent_sessions.current_plan(sid)
    assert any(event["type"] == "agent_runtime" and event["payload"]["framework"] == "smolagents"
               for event in events)


def test_followup_request_places_completed_observation_after_original_task(service, api, monkeypatch):
    from ddgs.ddgs import DDGS

    monkeypatch.setattr(DDGS, "text", lambda *args, **kwargs: [
        {"title": "图书展示", "href": "https://example.org/filming", "body": "先展示封面。"}])
    bodies = []

    class Gateway:
        def agent_status(self):
            return {"ready": True, "configured": True}

        def request(self, path, method="POST", body=None, **kwargs):
            bodies.append(body)
            decision = ({"tool_calls": [{"tool": "research_web", "args": {"query": "图书展示"}}]}
                        if len(bodies) == 1 else {"reply": "已取得来源，继续处理后续要求。"})
            return {"reply": json.dumps(decision)}

    svc = service.ctx.agent_sessions
    monkeypatch.setattr(svc, "_intent_gateway", lambda: Gateway())
    sid = new_session(api)
    text = "先调研图书展示，再继续处理素材"
    send(api, sid, text)
    assert bodies[0]["prompt"] == text
    followup = bodies[1]["prompt"]
    assert text in followup
    assert "Observation:" in followup
    assert followup.index(text) < followup.index("Observation:")
    assert '"tool": "research_web"' in followup and '"ok": true' in followup
    assert "https://example.org/filming" in followup
    assert "以上为本轮已执行工具的结果" in followup


def test_research_remains_in_model_context_after_other_tool_outcomes(service, api, monkeypatch):
    from ddgs.ddgs import DDGS

    monkeypatch.setattr(DDGS, "text", lambda *args, **kwargs: [
        {"title": "图书节奏", "href": "https://example.org/book-rhythm", "body": "先展示问题，再翻页。"}])
    sid = new_session(api)
    assert tool(api, sid, "research_web", {"query": "图书节奏"})[0] == 200
    svc = service.ctx.agent_sessions
    for index in range(12):
        svc.append_event(sid, "old-" + str(index), "tool_result", {
            "tool": "validate_plan", "ok": True, "result": {"ok": True}})
        svc._add_message(sid, "assistant", "第%d轮参数已核对" % index, "", "old-" + str(index))
    contexts = gateway(service, monkeypatch, [{"reply": "沿用调研来源。"}])
    send(api, sid, "继续沿用原调研资料")
    outcomes = contexts[0]["recent_tool_outcomes"]
    assert len(outcomes) <= 8
    research = [item for item in outcomes if item.get("tool") == "research_web" and item.get("ok")]
    assert research[0]["result"]["sources"][0]["url"] == "https://example.org/book-rhythm"


def test_long_session_reads_latest_messages_events_and_successful_research(service, api):
    sid = new_session(api)
    svc = service.ctx.agent_sessions
    def research(url, ok=True):
        svc.append_event(sid, "prior", "tool_result", {"tool": "research_web", "ok": ok,
            "result": {"sources": [{"url": url, "title": "图书资料"}]}})

    with svc.db.transaction():
        research("https://example.org/old")
        for index in range(510):
            svc._add_message(sid, "assistant", "早期消息%d" % index, "", "prior")
            svc.append_event(sid, "prior", "tool_result", {
                "tool": "validate_plan", "ok": True, "result": {"index": index}})
        research("https://example.org/latest-success")
        for index in range(510):
            svc.append_event(sid, "prior", "tool_result", {
                "tool": "validate_plan", "ok": True, "result": {"index": index}})
        research("https://example.org/failed", ok=False)
        svc._add_message(sid, "user", "最新要求保留原声", "", "latest")
        svc._add_message(sid, "assistant", "最新回复已保留原声", "", "latest")
        svc.append_event(sid, "latest", "execution_result", {
            "task_id": "task_latest", "state": "succeeded", "kind": "render"})
    status, messages, _ = api.get(f"/api/v1/agent/sessions/{sid}/messages?limit=2")
    assert status == 200
    assert [item["text"] for item in messages["messages"]] == ["最新要求保留原声", "最新回复已保留原声"]
    history, state = svc._model_context(sid, "下一轮", "current")
    assert history[-1]["content"] == "最新回复已保留原声"
    assert len(history) <= 8
    outcomes = state["recent_tool_outcomes"]
    assert len(outcomes) <= 8
    assert outcomes[-1]["task_id"] == "task_latest"
    sources = [item for item in outcomes if item.get("tool") == "research_web" and item.get("ok")]
    assert sources[0]["result"]["sources"][0]["url"] == "https://example.org/latest-success"
    replay = svc.events(sid, limit=3)
    assert [item["seq"] for item in replay] == sorted(item["seq"] for item in replay)
    assert next(item for item in replay if item["type"] == "tool_result")["payload"]["result"]["sources"][0]["url"] == "https://example.org/old"


def test_reference_uses_offline_service_and_session_scope(service, api, media, monkeypatch):
    sid = new_session(api, material_root=str(media["ref"].parent))
    tool(api, sid, "inspect_materials")
    manifest = service.ctx.agent_sessions._row(sid)["asset_manifest"]
    asset_id = next(item["asset_id"] for item in manifest["assets"] if item["name"] == media["ref"].name)
    captured = []
    meta = {"analysis_id": "analysis_test", "reference_asset_id": asset_id, "state": "succeeded"}

    def create(reference_asset_id, mode, client_request_id):
        captured.append((reference_asset_id, mode, client_request_id))
        return meta

    monkeypatch.setattr(service.ctx, "analysis", SimpleNamespace(
        create=create, _public=lambda value: value, snapshot=lambda value, **kwargs: meta,
        digest=lambda value: {"summary": "两镜硬切"}))
    contexts = gateway(service, monkeypatch, [
        {"tool_calls": [{"tool": "analyze_reference", "args": {"reference_asset_id": asset_id}}]},
        {"tool_calls": [{"tool": "observe_reference", "args": {"analysis_id": "analysis_test"}}]},
        {"reply": "拆镜完成，打开逐镜复刻核对。"},
    ])
    events = send(api, sid, f"将参考片 {asset_id} 做离线拆镜后复刻")
    assert len(captured) == 1 and captured[0][1].offline_only and not captured[0][1].vlm
    results = [event["payload"] for event in events if event["type"] == "tool_result"]
    assert any(item.get("tool") == "observe_reference" and item["result"].get("reference_summary") for item in results)
    assert contexts[2]["tool_feedback"][1]["result"]["reference_summary"] == {"summary": "两镜硬切"}
    other = new_session(api)
    status, refused, _ = tool(api, other, "observe_reference", {"analysis_id": "analysis_test"})
    assert status == 422 and refused["detail"]["code"] == "E_ANALYSIS_SCOPE"
    status, refused, _ = tool(api, sid, "analyze_reference", {"reference_asset_id": "outside"})
    assert status == 422 and len(captured) == 1


@pytest.mark.parametrize("decision", [
    {"tool_calls": [{"tool": "final_answer", "args": {"answer": "done"}}]},
    {"tool_calls": [{"tool": "start_render", "args": {}}]},
])
def test_framework_cannot_bypass_execution_authorization(service, api, monkeypatch, decision):
    sid = new_session(api)
    contexts = gateway(service, monkeypatch, [decision])
    send(api, sid, "你好")
    assert len(contexts) == 1
    assert not service.ctx.agent_sessions.pending_confirmations(sid)


@pytest.mark.parametrize("action", ["render", "preview", "cancel"])
@pytest.mark.parametrize("explicit", [False, True])
def test_action_only_model_reply_uses_current_user_authorization(service, api, media, monkeypatch, tmp_path,
                                                                action, explicit):
    from agent_harness import persist_task, session_with_plan
    from conftest import mix_request
    from jiuri.validation import normalize_request

    sid, plan = session_with_plan(api, media)
    request = normalize_request(mix_request([plan["shots"][0]["asset_id"]],
                                tmp_path / "outputs", target_duration_seconds=2))
    task_id = persist_task(service.ctx.manager, request)
    service.ctx.db.execute("UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
                          (json.dumps({"system": "v2", "task_id": task_id}), sid))
    contexts = gateway(service, monkeypatch, [{"action": action, "reply": "已阅读资料。"}])
    text = {"render": "开始制作当前方案", "preview": "预览一下当前方案",
            "cancel": "取消当前任务"}[action] if explicit else "沿用刚才的调研资料，聊聊图书节奏"
    events = send(api, sid, text)
    assert len(contexts) == 1
    task = service.ctx.manager.snapshot(task_id)
    confirmations = service.ctx.agent_sessions.pending_confirmations(sid)
    if explicit and action == "cancel":
        assert task["state"] == "cancelled"
    else:
        assert task["state"] == "queued"
    if explicit and action in ("render", "preview"):
        assert len(confirmations) == 1
        assert confirmations[0]["action"] == {"render": "start_render", "preview": "render_preview"}[action]
    else:
        assert confirmations == []
    assert len(service.ctx.manager.store.list()) == 1
    if not explicit:
        assert not any(e["type"] == "tool_started" and e["payload"]["tool"] in
                       ("start_render", "render_preview", "cancel_execution") for e in events)


def test_framework_stops_after_cancellation_before_followup_tool(service, api, monkeypatch):
    service.ctx.settings.update({'limits': {'agent_tool_steps': 12}})
    sid = new_session(api)
    svc = service.ctx.agent_sessions
    calls = []
    original = svc._run_model_tools

    def record(*args, **kwargs):
        calls.append(args[4][0]["tool"])
        return original(*args, **kwargs)

    monkeypatch.setattr(svc, "_run_model_tools", record)
    contexts = gateway(service, monkeypatch, [
        {"tool_calls": [{"tool": "discover_tools", "args": {"group": "research"}}]},
        {"tool_calls": [{"tool": "research_web", "args": {"query": "books"}}]},
    ], before_reply=lambda count: svc._cancel_flags.update({sid: True}) if count == 2 else None)
    send(api, sid, "看看进度")
    assert len(contexts) == 2 and calls == ["discover_tools"]


def test_search_failure_remains_visible(service, api, monkeypatch):
    from ddgs.ddgs import DDGS

    monkeypatch.setattr(DDGS, "text", lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError()))
    sid = new_session(api)
    status, result, _ = tool(api, sid, "research_web", {"query": "books"})
    assert status == 422 and result["detail"]["code"] == "E_WEB_SEARCH"


def test_followup_timeout_keeps_research_for_next_turn(service, api, media, monkeypatch):
    from ddgs.ddgs import DDGS
    from jiuri.legacy_api import LegacyAPIError

    searches = []

    def search(self, query, **kwargs):
        searches.append(query)
        return [{"title": "图书展示", "href": "https://example.org/book-plan",
                 "body": "展示问题，再翻页说明。"}]

    monkeypatch.setattr(DDGS, "text", search)
    sid = new_session(api, material_root=str(media["a"].parent))
    contexts = gateway(service, monkeypatch, [
        {"tool_calls": [{"tool": "research_web", "args": {"query": "图书展示"}}]},
    ], before_reply=lambda count: (_ for _ in ()).throw(
        LegacyAPIError(504, "等待包内原引擎响应超时（90 秒）")) if count == 2 else None)
    events = send(api, sid, "调研图书展示方法后生成方案")
    failed = next(e["payload"] for e in events if e["type"] == "tool_result"
                  and e["payload"]["tool"] == "agent_step")
    assert not failed["ok"] and "响应超时" in failed["error"]["message"]
    assert contexts[1]["tool_feedback"][0]["result"]["sources"][0]["url"] == "https://example.org/book-plan"
    assert not service.ctx.agent_sessions.current_plan(sid)
    continued = gateway(service, monkeypatch, [
        {"tool_calls": [{"tool": "propose_plan", "args": {"mode": "shots"}}]},
        {"reply": "方案已生成，沿用来源 https://example.org/book-plan"},
    ])
    send(api, sid, "沿用刚才的调研结果继续生成方案")
    assert searches == ["图书展示"]
    assert any(o.get("result", {}).get("sources") for o in continued[0]["recent_tool_outcomes"])
    assert service.ctx.agent_sessions.current_plan(sid)
    assert not service.ctx.agent_sessions.pending_confirmations(sid)


def test_panel_reanalysis_of_owned_reference_can_feed_agent(service, api, media, monkeypatch):
    sid = new_session(api, material_root=str(media["ref"].parent))
    tool(api, sid, "inspect_materials")
    asset = service.ctx.agent_sessions._row(sid)["asset_manifest"]["assets"][0]["asset_id"]
    original = {"analysis_id": "original", "reference_asset_id": asset, "state": "partial"}
    newer = {**original, "analysis_id": "visual_new"}
    evidence = {"observed": True, "source": "vlm", "description_available": True}
    def snapshot(aid, with_result=False):
        meta = newer if aid == "visual_new" else {**newer, "reference_asset_id": "outside"}
        return {**meta, **({"analysis": {"shots": [{"shot_id": "shot_001", "description": "书页翻动",
            "visual_evidence": evidence, "confirmation_reasons": []}]}} if with_result else {})}
    monkeypatch.setattr(service.ctx, "analysis", SimpleNamespace(create=lambda *a, **kw: original,
        _public=lambda x: x, snapshot=snapshot, digest=lambda _: {"visual_coverage": {"observed_shots": 1}}))
    tool(api, sid, "analyze_reference", {"reference_asset_id": asset})
    status, result, _ = tool(api, sid, "observe_reference", {"analysis_id": "visual_new"})
    assert status == 200
    assert result["result"]["reference_shots"][0]["visual_evidence"] == evidence
    other = new_session(api, material_root=str(media["ref"].parent))
    tool(api, other, "inspect_materials")
    status, _, _ = tool(api, other, "observe_reference", {"analysis_id": "visual_new"})
    assert status == 422
    status, _, _ = tool(api, sid, "observe_reference", {"analysis_id": "different_asset"})
    assert status == 422


def test_reference_generation_draft_requires_confirmed_owned_shot(service, api, media, monkeypatch):
    from jiuri.analysis import store

    sid = new_session(api, material_root=str(media["ref"].parent))
    tool(api, sid, "inspect_materials")
    asset = service.ctx.agent_sessions._row(sid)["asset_manifest"]["assets"][0]["asset_id"]
    meta = {"analysis_id": "analysis_draft", "reference_asset_id": asset, "state": "partial"}
    confirmed = []
    full = {"source": {"duration": 4}, "shots": [{"shot_id": "shot_001", "start": 0, "end": 2,
        "description": "桌上一本书", "needs_confirmation": True}]}
    def snapshot(_id, with_result=False):
        return {**meta, **({"analysis": {**full, "confirmation": {"confirmed_shot_ids": confirmed}}}
                          if with_result else {})}
    monkeypatch.setattr(service.ctx, "analysis", SimpleNamespace(
        create=lambda *args, **kwargs: meta, _public=lambda value: value, snapshot=snapshot,
        digest=lambda value: {"summary": "书本镜头"}))
    monkeypatch.setattr(store, "read_confirmation", lambda _id: {"adopted_shots": [{
        "shot_id": "shot_001", "reference_start_seconds": .25, "reference_end_seconds": 1.75}]})
    tool(api, sid, "analyze_reference", {"reference_asset_id": asset})
    args = {"analysis_id": "analysis_draft", "shot_id": "shot_001", "prompt": "桌上书本缓慢翻页，镜头推进"}
    status, refusal, _ = tool(api, sid, "prepare_reference_shot", args)
    assert status == 422 and refusal["detail"]["code"] == "E_SHOT_UNCONFIRMED"
    confirmed.append("shot_001")
    contexts = gateway(service, monkeypatch, [
        {"tool_calls": [{"tool": "observe_reference", "args": {"analysis_id": "analysis_draft"}}]},
        {"tool_calls": [{"tool": "prepare_reference_shot", "args": args}]},
        {"reply": "本镜草稿已准备，请核对模型与单次费用。"},
    ])
    events = send(api, sid, "为已确认的书本镜头准备生成提示词")
    assert contexts[1]["tool_feedback"][0]["result"]["reference_shots"][0]["confirmed"]
    payload = next(event["payload"]["result"] for event in events
                   if event["type"] == "tool_result" and event["payload"]["tool"] == "prepare_reference_shot")
    assert payload["generation_draft"]["reference_start_seconds"] == .25
    assert payload["generation_draft"]["reference_end_seconds"] == 1.75
    assert payload["submitted"] is False and "analysis" not in payload["analysis"]
    other = new_session(api)
    status, refusal, _ = tool(api, other, "prepare_reference_shot", args)
    assert status == 422 and refusal["detail"]["code"] == "E_ANALYSIS_SCOPE"
    confirmed.clear()
    status, refusal, _ = tool(api, sid, "prepare_reference_shot", args)
    assert status == 422 and refusal["detail"]["code"] == "E_SHOT_UNCONFIRMED"
