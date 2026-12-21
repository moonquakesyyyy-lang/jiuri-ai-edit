import pytest

from agent_harness import session_with_plan


def test_propose_patch_keeps_plan_unchanged(service, api, media):
    sid, plan = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    proposed = sessions.call_tool(sid, 'propose_plan_patch', dict(
        base_plan_revision=plan['revision'], options_patch={'fps': 25}))
    assert proposed['ok'], proposed
    assert proposed['result']['applied'] is False
    assert proposed['result']['diff'] == [dict(field='fps', label='帧率', before=30, after=25)]
    assert sessions.current_plan(sid) == plan
    applied = sessions.call_tool(sid, 'apply_plan_patch', dict(
        base_plan_revision=plan['revision'], options_patch=proposed['result']['options_patch']))
    assert applied['ok'] and applied['result']['plan']['options']['fps'] == 25
    assert applied['result']['plan']['revision'] == plan['revision'] + 1


def test_cancel_other_session_task_is_rejected(service, api, media, monkeypatch):
    sid, _ = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    calls = []
    monkeypatch.setattr(service.ctx.manager, 'cancel', lambda task_id: calls.append(task_id) or
        dict(state='cancelled', message='cancelled'))
    result = sessions.call_tool(sid, 'cancel_execution', {'task_id': 'task_other'})
    assert not result['ok'] and result['result']['code'] == 'E_TASK_SCOPE'
    assert calls == []
    assert not sessions._cancel_flags.get(sid)


@pytest.mark.parametrize('name', ['observe_execution', 'open_result'])
def test_other_session_task_is_not_read(service, api, media, monkeypatch, name):
    sid, _ = session_with_plan(api, media)
    calls = []
    monkeypatch.setattr(service.ctx.manager, 'snapshot', lambda task_id: calls.append(task_id))
    result = service.ctx.agent_sessions.call_tool(sid, name, {'task_id': 'task_other'})
    assert not result['ok'] and result['result']['code'] == 'E_TASK_SCOPE'
    assert calls == []


def test_cancel_own_binding_uses_task_manager(service, api, media, monkeypatch):
    import json

    sid, _ = session_with_plan(api, media)
    service.ctx.db.execute('UPDATE agent_sessions SET task_binding=? WHERE session_id=?',
        (json.dumps(dict(system='v2', task_id='task_own')), sid))
    calls = []
    monkeypatch.setattr(service.ctx.manager, 'cancel', lambda task_id: calls.append(task_id) or
        dict(state='cancelling', message='已请求取消'))
    result = service.ctx.agent_sessions.call_tool(sid, 'cancel_execution', {})
    assert result['ok'] and result['result']['state'] == 'cancelling'
    assert calls == ['task_own']
    assert service.ctx.agent_sessions._cancel_flags[sid]


def test_cancel_queued_task_through_agent_contract(service, api, media, tmp_path):
    import json
    from jiuri.validation import normalize_request
    from tests.backend.conftest import mix_request

    sid, plan = session_with_plan(api, media)
    manager = service.ctx.manager
    manager.shutdown()
    request = normalize_request(mix_request([plan['shots'][0]['asset_id']], tmp_path/'outputs',
        target_duration_seconds=2))
    task, created = manager.create(request)
    assert created and task['state'] == 'queued'
    service.ctx.db.execute('UPDATE agent_sessions SET task_binding=? WHERE session_id=?',
        (json.dumps(dict(system='v2', task_id=task['task_id'])), sid))
    status, result, _ = api.post('/api/v1/agent/sessions/%s/tools/cancel_execution' % sid,
        {'args': {'task_id': task['task_id']}})
    assert status == 200 and result['result']['state'] == 'cancelled'
    assert manager.snapshot(task['task_id'])['state'] == 'cancelled'
    assert manager.snapshot(task['task_id'])['result'] is None
