"""smolagents runtime over the existing session tools and model gateway."""
from __future__ import annotations

import uuid
import logging
import hashlib
import json
from collections import deque


def tool_step_limit(service) -> int:
    limits = service.ctx.settings.get('limits') or {}
    value = limits.get('agent_tool_steps', 4) if isinstance(limits, dict) else 4
    return value if type(value) is int and 1 <= value <= 32 else 4


class ReadOnlyProgress:
    def __init__(self):
        self.observations = deque(maxlen=9)

    def observe(self, name, args, result, read_only):
        if not read_only or not result.get('ok'):
            self.observations.clear()
            return False
        observation = hashlib.sha256(json.dumps(
            {'tool': name, 'args': args, 'result': result.get('result')},
            ensure_ascii=False, sort_keys=True, default=str).encode('utf-8')).hexdigest()
        self.observations.append(observation)
        recent = list(self.observations)
        for period in (1, 2, 3):
            if len(recent) >= 3 * period and recent[-period:] == recent[-2 * period:-period] == recent[-3 * period:-2 * period]:
                return True
        return False


def run_agent(service, session_id: str, run_id: str, text: str, intent: dict) -> None:
    from smolagents import Model, Tool, ToolCallingAgent
    from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction

    from .agent_tool_registry import TOOLS

    feedback: list[dict] = []
    progress = ReadOnlyProgress()
    max_tool_steps = tool_step_limit(service)
    agent = None
    initial = {"tool_calls": intent.get("tool_calls") or [],
               "mode": intent.get("mode"), "options": intent.get("options") or {},
               "action": intent.get("action")}
    if intent.get("continue_without_task") and not initial["tool_calls"]:
        initial["tool_calls"] = [{"tool": "inspect_materials", "args": {"_tool": "inspect_materials"}}]

    class SessionModel(Model):
        def __init__(self):
            super().__init__(model_id="jiuri-session-gateway")
            self.prior = initial
            self.first = True
            self.stopped = False
            self.stop_reason = ''

        def generate(self, messages, **kwargs):
            policy = service._tool_policy(session_id, text, run_id)
            if agent is not None:
                for name in list(agent.tools):
                    if name != 'final_answer' and name not in policy['tools']:
                        del agent.tools[name]
                for name in policy['tools']:
                    if name not in agent.tools:
                        agent.tools[name] = SessionTool(name, TOOLS[name])
            service.append_event(session_id, run_id, 'agent_tool_policy', {
                'stage': policy['stage'], 'tools': policy['tools'],
                'tool_count': len(policy['tools']), 'total_tools': len(TOOLS)})
            if service._cancel_flags.get(session_id):
                self.stopped = True
                self.stop_reason = 'cancelled'
                intent["model_reply"] = "本轮已停止，已完成的工具结果已保存。"
            if len(feedback) >= max_tool_steps and not self.stopped:
                self.stopped = True
                self.stop_reason = 'step_limit'
                intent["model_reply"] = ""
                intent.setdefault("requires_clarification", []).append(
                    "已达到本轮 Agent 工具调用上限；当前工具结果已记录，后续操作请继续对话")
            if self.stopped:
                decision = None
            elif self.first:
                self.first = False
                decision = initial
            else:
                decision = service._followup_model_decision(
                    session_id, run_id, text, intent, feedback, self.prior)
            if service._cancel_flags.get(session_id):
                self.stopped = True
                self.stop_reason = 'cancelled'
                decision = None
                intent["model_reply"] = "本轮已停止，已完成的工具结果已保存。"
            calls = (decision or {}).get("tool_calls") or []
            if not calls:
                if not self.stop_reason:
                    self.stop_reason = 'model_finished'
                name, arguments = "final_answer", {"answer": intent.get("model_reply") or ""}
            else:
                self.prior = decision
                intent["mode"] = decision.get("mode") or intent.get("mode")
                if isinstance(decision.get("options"), dict):
                    intent["options"].update(decision["options"])
                if len(calls) > 1:
                    intent.setdefault("requires_clarification", []).append(
                        "模型一次提出了多个动作；本轮仅处理首个，后续步骤等待工具结果")
                item = calls[0]
                if not isinstance(item, dict) or item.get("tool") not in policy['tools']:
                    self.stopped = True
                    self.stop_reason = 'tool_unavailable'
                    intent["model_reply"] = ""
                    blocked_reason = None
                    if isinstance(item, dict) and item.get('tool') == 'start_render':
                        from .agent_session_service import parse_intent_rules
                        if parse_intent_rules(text).get('action') != 'render':
                            blocked_reason = (
                                "正式制作需要你在本轮明确提出；本次未创建执行确认")
                    if isinstance(item, dict) and item.get('tool') in TOOLS:
                        service.append_event(session_id, run_id, 'agent_tool_blocked', {
                            'tool': item['tool'], 'reason': next((entry['reason'] for entry in policy['unavailable']
                                if entry['tool'] == item['tool']), '先查看对应工具组并核对项目条件')})
                    intent.setdefault("requires_clarification", []).append(blocked_reason or
                        "当前阶段无法执行该工具，请查看创作能力与缺少条件")
                    name, arguments = "final_answer", {"answer": ""}
                else:
                    name, arguments = item["tool"], {"args": item.get("args") or {}}
            return ChatMessage(role="assistant", tool_calls=[ChatMessageToolCall(
                id=uuid.uuid4().hex, type="function",
                function=ChatMessageToolCallFunction(name=name, arguments=arguments))])

    model = SessionModel()

    class SessionTool(Tool):
        inputs = {"args": {"type": "object", "description": "注册表声明的工具参数"}}
        output_type = "object"

        def __init__(self, name: str, spec: dict):
            super().__init__()
            self.name = name
            self.description = spec["description"]

        def forward(self, args: dict) -> dict:
            if service._cancel_flags.get(session_id):
                model.stopped = True
                model.stop_reason = 'cancelled'
                return {"cancelled": True}
            result = service._run_model_tools(
                session_id, run_id, text, intent, [{"tool": self.name, "args": args}])
            if result is None:
                model.stopped = True
                model.stop_reason = 'tool_stopped'
                return {"stopped": True}
            feedback.append(result)
            if isinstance(result.get("result"), dict) and result["result"].get("requires_confirmation"):
                model.stopped = True
                model.stop_reason = 'confirmation_required'
            if progress.observe(self.name, args, result, TOOLS[self.name].get('read_only')) and not model.stopped:
                model.stopped = True
                model.stop_reason = 'no_progress'
                intent['model_reply'] = ''
                intent.setdefault('requires_clarification', []).append(
                    '查询操作重复循环且结果未变化，本轮已停止；请查看当前步骤或补充需要调整的内容')
            return result

    selected = service._tool_policy(session_id, text, run_id)['tools']
    agent = ToolCallingAgent(
        tools=[SessionTool(name, TOOLS[name]) for name in selected], model=model,
        max_steps=max_tool_steps + 1, max_tool_threads=1, verbosity_level=-1)
    service.append_event(session_id, run_id, "agent_runtime", {
        "framework": "smolagents", "version": "1.26.0", "max_tool_steps": max_tool_steps})
    try:
        agent.run(text)
    except Exception:
        try:
            service.append_event(session_id, run_id, 'agent_runtime_stopped', {
                'reason': 'error', 'executed_tool_steps': len(feedback), 'max_tool_steps': max_tool_steps})
        except Exception:
            logging.getLogger(__name__).warning('Unable to persist agent runtime stop event')
        raise
    service.append_event(session_id, run_id, 'agent_runtime_stopped', {
        'reason': model.stop_reason or 'framework_finished',
        'executed_tool_steps': len(feedback), 'max_tool_steps': max_tool_steps})
