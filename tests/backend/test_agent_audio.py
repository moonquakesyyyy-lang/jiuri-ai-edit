import hashlib
import json
from types import SimpleNamespace

import pytest

from agent_harness import persist_task, session_with_plan, wait_run
from test_agent_newbie_fixes import _chat_ready


def bind_task(service, sid, task_id):
    service.ctx.db.execute('UPDATE agent_sessions SET task_binding=? WHERE session_id=?',
        (json.dumps(dict(system='v2', task_id=task_id)), sid))


def test_prepare_audio_reads_owned_outputs_without_processing(service, api, media, monkeypatch):
    sid, plan = session_with_plan(api, media)
    bind_task(service, sid, 'audio-own')
    source = media['a']
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setattr(service.ctx.manager, 'snapshot', lambda tid: dict(
        task_id=tid, state='succeeded', result=dict(output_files=[str(source)])))
    result = service.ctx.agent_sessions.call_tool(sid, 'prepare_audio_post',
        dict(task_id='audio-own', preset='voice_priority'))
    assert result['ok'], result
    assert result['result']['audio_draft']['profile']['loudness_lufs'] == -14
    assert result['result']['audio_draft']['task_id'] == 'audio-own'
    assert service.ctx.agent_sessions.current_plan(sid) == plan
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.parametrize('state,files,code', [
    ('running', [], 'E_TASK_NOT_DONE'), ('succeeded', [], 'E_OUTPUT_MISSING'),
    ('succeeded', ['missing.mp4'], 'E_OUTPUT_MISSING')])
def test_audio_rejects_unready_outputs(service, api, media, monkeypatch, state, files, code):
    sid, _ = session_with_plan(api, media)
    bind_task(service, sid, 'audio-own')
    monkeypatch.setattr(service.ctx.manager, 'snapshot', lambda tid: dict(
        state=state, result=dict(output_files=files)))
    result = service.ctx.agent_sessions.call_tool(sid, 'prepare_audio_post', {})
    assert not result['ok'] and result['result']['code'] == code


def test_audio_rejects_cross_session_task_before_read(service, api, media, monkeypatch):
    sid, _ = session_with_plan(api, media)
    monkeypatch.setattr(service.ctx.manager, 'snapshot', lambda tid: pytest.fail('unexpected read'))
    result = service.ctx.agent_sessions.call_tool(sid, 'prepare_audio_post', dict(task_id='foreign'))
    assert not result['ok'] and result['result']['code'] == 'E_TASK_SCOPE'
    invalid = service.ctx.agent_sessions.call_tool(sid, 'prepare_audio_post', dict(preset='unknown'))
    assert not invalid['ok'] and invalid['result']['code'] == 'E_AUDIO_PRESET'


@pytest.mark.parametrize('model', [False, True])
def test_audio_request_prepares_panel_in_dialogue(service, api, media, monkeypatch, model):
    sid, plan = session_with_plan(api, media)
    task_id = persist_task(service.ctx.manager, {'type': 'mix'})
    service.ctx.db.execute("UPDATE tasks SET state='succeeded' WHERE task_id=?", (task_id,))
    bind_task(service, sid, task_id)
    monkeypatch.setattr(service.ctx.manager, 'snapshot', lambda tid: dict(
        task_id=tid, state='succeeded', result=dict(output_files=[str(media['a'])])))
    if model:
        monkeypatch.setattr(service.ctx, 'legacy', SimpleNamespace(info=lambda: {}, token='t'))
        _chat_ready(monkeypatch, [json.dumps(dict(tool_calls=[dict(tool='prepare_audio_post',
            args=dict(preset='original'))])), json.dumps(dict(reply='请核对音频参数后开始处理。'))])
    else:
        monkeypatch.setattr(service.ctx, 'legacy', None)
    status, run, _ = api.post(f'/api/v1/agent/sessions/{sid}/messages', dict(text='把BGM调小一点'))
    assert status == 200
    events = wait_run(api, sid, run_id=run['run_id'])
    results = [e['payload'] for e in events if e['type'] == 'tool_result'
        and e['payload'].get('tool') == 'prepare_audio_post']
    assert len(results) == 1 and results[0]['ok'], results
    assert results[0]['result']['audio_draft']['preset'] == ('original' if model else 'voice_clear')
    replies = api.get(f'/api/v1/agent/sessions/{sid}/messages')[1]['messages']
    assert 'Agent 对话里改不了：背景音乐' not in replies[-1]['text']
    assert service.ctx.agent_sessions.current_plan(sid) == plan
