import json

from agent_harness import new_session, wait_run
from jiuri.legacy_api import LegacyGateway


def test_hypit_dialogue_reads_requested_task_and_gate(service, api, monkeypatch):
    sid = new_session(api)
    calls = []

    class Model:
        def agent_status(self):
            return {'ready': True, 'configured': True}

        def request(self, path, method, body, **kwargs):
            state = json.loads(body['system'].split('当前会话真实状态：', 1)[1])
            reply = {'reply': '请核对工程执行状态。'} if state['tool_feedback'] else {
                'tool_calls': [{'tool': 'prepare_hypit_project', 'args': {'task_id': 'legacy-123'}}]}
            return {'reply': json.dumps(reply)}

    def read(self, path, method='GET', query=None, **kwargs):
        calls.append((path, method, query))
        if path == '/api/agent/tasks/legacy-123':
            return {'task_id': 'legacy-123'}
        assert path == '/api/hypit/execution/status'
        return {'enabled': False, 'reason': 'execution_disabled'}

    monkeypatch.setattr(service.ctx.agent_sessions, '_intent_gateway', lambda: Model())
    monkeypatch.setattr(LegacyGateway, 'request', read)
    prefix = f'/api/v1/agent/sessions/{sid}'
    for text, allowed in [('打开另一个工程', False), ('打开 Hypit 工程 legacy-123', True)]:
        status, posted, _ = api.post(prefix + '/messages', {'text': text})
        assert status == 200
        events = wait_run(api, sid, run_id=posted['run_id'])
        result = next(e['payload'] for e in events if e['run_id'] == posted['run_id']
                      and e['type'] == 'tool_result' and e['payload']['tool'] == 'prepare_hypit_project')
        assert result['ok'] is allowed
        if allowed:
            assert result['result'] == {'hypit_draft': {'task_id': 'legacy-123'},
                'enabled': False, 'reason': 'execution_disabled'}
        else:
            assert result['result']['code'] == 'E_TASK_SCOPE' and not calls
    assert calls == [('/api/agent/tasks/legacy-123', 'GET', None),
                     ('/api/hypit/execution/status', 'GET', {'task_id': 'legacy-123'})]
