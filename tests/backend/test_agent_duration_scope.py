"""Natural language clip ranges and previews preserve the full plan duration."""
import json

import pytest

from agent_harness import Recorder, new_session, tool, wait_run
from jiuri.agent_session_service import parse_intent_rules


@pytest.mark.parametrize("text", [
    "第一镜起点改成0.5秒，终点改成2.5秒",
    "第2个镜头保留前3秒",
    "镜头区间从1秒到4秒",
    "请预览前2秒",
    "预览2秒",
    "素材有30秒，看看素材",
])
def test_clip_and_preview_seconds_are_not_output_duration(text):
    assert "target_duration_seconds" not in parse_intent_rules(text)["options"]


@pytest.mark.parametrize("text,duration", [
    ("生成2秒逐镜方案", 2),
    ("30 秒左右的竖屏视频", 30),
    ("时长20秒", 20),
    ("60sec竖屏方案", 60),
    ("第一镜保留2秒，总时长改为30秒", 30),
    ("总时长30秒，预览前2秒", 30),
    ("素材有60秒，生成20秒方案", 20),
    ("选清晰素材生成2秒方案", 2),
])
def test_output_duration_is_read_from_its_own_request(text, duration):
    assert parse_intent_rules(text)["options"]["target_duration_seconds"] == duration


@pytest.mark.parametrize("text", ["请预览前2秒", "预览2秒"])
def test_preview_with_local_rules_preserves_plan_and_requested_interval(service, api, media, monkeypatch, text):
    svc = service.ctx.agent_sessions
    monkeypatch.setattr(svc, "_intent_gateway", lambda: None)
    sid = new_session(api, material_root=str(media["a"].parent))
    assert tool(api, sid, "inspect_materials")[0] == 200
    status, proposed, _ = tool(api, sid, "propose_plan", {
        "mode": "shots", "options": {"target_duration_seconds": 20}})
    assert status == 200, proposed
    original = svc.current_plan(sid)
    recorder = Recorder()
    monkeypatch.setattr(service.ctx.manager, "create", recorder)
    status, posted, _ = api.post(f"/api/v1/agent/sessions/{sid}/messages", {"text": text})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    assert not any(event["type"] == "run_failed" for event in events)
    current = svc.current_plan(sid)
    assert current["revision"] == original["revision"]
    assert current["options"]["target_duration_seconds"] == 20
    assert len(recorder.calls) == 1
    mapping = recorder.calls[0]["inputs"]["shot_mapping"]
    assert mapping[-1]["reference_end_seconds"] == 2
    assert not any(event["type"] == "plan_diff" and event.get("run_id") == posted["run_id"] for event in events)


def test_model_retime_reply_reports_only_the_shot_edit(service, api, media, monkeypatch):
    svc = service.ctx.agent_sessions
    sid = new_session(api, material_root=str(media["a"].parent))
    assert tool(api, sid, "inspect_materials")[0] == 200
    assert tool(api, sid, "propose_plan", {"options": {"target_duration_seconds": 20}})[0] == 200
    original = svc.current_plan(sid)

    class Gateway:
        def agent_status(self):
            return {"ready": True, "configured": True}

        def request(self, path, method="POST", body=None, **kwargs):
            state = json.loads(body["system"].split("当前会话真实状态：", 1)[1])
            reply = ({"reply": "第一镜已改为0.5–2.5秒。"} if state["tool_feedback"] else {
                "tool_calls": [{"tool": "edit_shots", "args": {
                    "base_plan_revision": original["revision"], "operations": [{
                        "op": "retime", "shot_index": 0,
                        "source_start_seconds": .5, "source_end_seconds": 2.5}]}}]})
            return {"reply": json.dumps(reply, ensure_ascii=False)}

    monkeypatch.setattr(svc, "_intent_gateway", lambda: Gateway())
    status, posted, _ = api.post(f"/api/v1/agent/sessions/{sid}/messages", {
        "text": "第一镜起点改成0.5秒，终点改成2.5秒"})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    assert not any(event["type"] == "run_failed" for event in events)
    messages = api.get(f"/api/v1/agent/sessions/{sid}/messages")[1]["messages"]
    answer = [item["text"] for item in messages if item["role"] == "assistant"][-1]
    assert "目标时长" not in answer
    plan = svc.current_plan(sid)
    assert plan["options"]["target_duration_seconds"] == 20
    assert plan["shots"][0]["source_start_seconds"] == .5
    assert plan["shots"][0]["source_end_seconds"] == 2.5
