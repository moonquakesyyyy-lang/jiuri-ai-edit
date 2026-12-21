import json

from agent_harness import new_session, tool, wait_run
from jiuri.agent_tool_registry import TOOLS, decision_schema


def test_stage_schema_and_discovery_are_run_scoped(service, api, monkeypatch):
    sid = new_session(api)
    sessions = service.ctx.agent_sessions
    contexts = []
    decisions = [
        {'tool_calls': [{'tool': 'discover_tools', 'args': {'group': 'speech'}}]},
        {'reply': '口播工具已就绪'},
    ]

    class Gateway:
        def agent_status(self):
            return {'ready': True, 'configured': True}

        def request(self, path, method='POST', body=None, **kwargs):
            context = json.loads(body['system'].split('当前会话真实状态：', 1)[1])
            contexts.append(context)
            assert body['json_schema'] == decision_schema(context['tool_policy']['tools'])
            return {'reply': json.dumps(decisions[min(len(contexts) - 1, 1)])}

    monkeypatch.setattr(sessions, '_intent_gateway', lambda: Gateway())
    status, posted, _ = api.post(f'/api/v1/agent/sessions/{sid}/messages', {'text': '有哪些能力可用'})
    assert status == 200
    events = wait_run(api, sid, run_id=posted['run_id'])
    assert 'prepare_speech_draft' not in contexts[0]['tool_policy']['tools']
    assert 'prepare_speech_draft' in contexts[1]['tool_policy']['tools']
    assert 'prepare_speech_draft' not in sessions._tool_policy(sid, '你好', 'next')['tools']
    assert all('confirm_speech_generation' not in item['tool_policy']['tools'] for item in contexts)
    assert len(contexts[0]['available_tools']) < len(TOOLS)
    metrics = [event['payload'] for event in events if event['type'] == 'agent_turn_metrics']
    assert metrics[-1]['business_tool_calls'] == 1
    assert metrics[-1]['model_calls'] == 2
    assert metrics[-1]['model_elapsed_ms'] >= 0
    other = new_session(api)
    assert 'prepare_speech_draft' not in sessions._tool_policy(other, '', posted['run_id'])['tools']


def test_discovery_does_not_grant_execution_or_modify_plan(service, api):
    sid = new_session(api)
    status, response, _ = tool(api, sid, 'discover_tools', {'group': 'render'})
    assert status == 200
    assert response['result']['tools'] == []
    assert response['result']['unavailable']
    assert service.ctx.agent_sessions.current_plan(sid) is None
    status, response, _ = tool(api, sid, 'discover_tools', {'group': 'arbitrary_shell'})
    assert status == 422
    assert service.db.query_one('SELECT COUNT(*) AS total FROM tasks')['total'] == 0
