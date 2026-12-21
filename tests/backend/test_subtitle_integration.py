"""字幕 API、会话修订、确认与真实 TaskManager 导出集成。"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from agent_harness import new_session, tool, wait_run
from jiuri.engine.ffmpeg import FFmpegRunner
from jiuri.subtitle_document import parse_srt

SRT_TEXT = '1\n00:00:00,200 --> 00:00:01,000\n一起读一页\n\n2\n00:00:01,200 --> 00:00:02,000\n阅读从今天开始。\n'


@pytest.fixture
def env(service, api, media):
    asset = api.import_assets([str(media['a'])])['assets'][0]
    sid = new_session(api)
    service.ctx.agent_sessions._store_manifest(sid, {'files': [asset]})
    args = {'asset_id': asset['asset_id'], 'text': SRT_TEXT, 'base_revision': 0,
            'client_request_id': 'import-srt'}
    status, imported, _ = tool(api, sid, 'import_subtitle_text', args)
    assert status == 200, imported
    return {'service': service, 'api': api, 'sid': sid, 'asset': asset,
            'draft': imported['result']['subtitle_draft'], 'import_args': args}


def prepare(env, format_name='srt', client_id='prepare-srt', revision=1):
    status, body, _ = tool(env['api'], env['sid'], 'export_subtitle',
                           {'revision': revision, 'format': format_name, 'client_request_id': client_id})
    assert status == 200, body
    return body['result']


def approve(env, confirmation):
    return env['api'].post(f"/api/v1/agent/sessions/{env['sid']}/confirmations/{confirmation['confirmation_id']}",
                           {'decision': 'approve', 'digest': confirmation['digest']})


def task_count(env):
    return env['service'].ctx.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n']


def test_import_snapshot_save_history_replay_and_conflict(env):
    api, sid = env['api'], env['sid']
    status, snapshot, _ = api.get(f'/api/v1/agent/sessions/{sid}')
    assert status == 200 and snapshot['subtitle_draft'] == env['draft']
    assert [cue['start'] for cue in env['draft']['cues']] == [.2, 1.2]
    cues = deepcopy(env['draft']['cues'])
    cues[0]['text'] = '一起读完这一页'
    save_args = {'asset_id': env['asset']['asset_id'], 'cues': cues, 'base_revision': 1, 'client_request_id': 'save-second'}
    status, second, _ = tool(api, sid, 'save_subtitle_draft', save_args)
    assert status == 200 and second['result']['subtitle_draft']['revision'] == 2
    status, replay, _ = tool(api, sid, 'save_subtitle_draft', save_args)
    assert status == 200 and replay['result']['subtitle_draft'] == second['result']['subtitle_draft']
    status, old, _ = tool(api, sid, 'get_subtitle_draft', {'revision': 1})
    assert status == 200 and old['result']['subtitle_draft'] == env['draft']
    status, stale, _ = tool(api, sid, 'save_subtitle_draft', {**save_args, 'client_request_id': 'stale'})
    assert status == 422 and stale['detail']['code'] == 'E_SUBTITLE_REVISION_CONFLICT'
    status, first_replay, _ = tool(api, sid, 'import_subtitle_text', env['import_args'])
    assert status == 200 and first_replay['result']['subtitle_draft']['revision'] == 1
    assert task_count(env) == 0


def test_other_session_cannot_read_or_import_unlisted_source(env):
    other = new_session(env['api'])
    status, empty, _ = tool(env['api'], other, 'get_subtitle_draft', {})
    assert status == 200 and empty['result']['subtitle_draft'] is None
    status, old, _ = tool(env['api'], other, 'get_subtitle_draft', {'revision': 1})
    assert status == 422 and old['detail']['code'] == 'E_SUBTITLE_NOT_FOUND'
    status, scope, _ = tool(env['api'], other, 'import_subtitle_text', env['import_args'])
    assert status == 422 and scope['detail']['code'] == 'E_SUBTITLE_ASSET'
    assert task_count(env) == 0


def test_srt_prepare_then_confirm_runs_real_task_once(env):
    prepared = prepare(env)
    assert prepared['requires_confirmation'] is True
    assert task_count(env) == 0
    repeated = prepare(env)
    assert repeated['confirmation']['confirmation_id'] == prepared['confirmation']['confirmation_id']
    status, accepted, _ = approve(env, prepared['confirmation'])
    assert status == 200, accepted
    task_id = accepted['result']['task_id']
    snapshot = env['api'].wait(task_id, timeout=15)
    assert snapshot['state'] == 'succeeded', snapshot
    output = Path(snapshot['result']['output_files'][0])
    assert output.suffix == '.srt'
    assert [cue['text'] for cue in parse_srt(output.read_text(encoding='utf-8'), env['asset']['duration'])] == ['一起读一页', '阅读从今天开始。']
    status, double, _ = approve(env, prepared['confirmation'])
    assert status == 409 and double['detail']['code'] == 'E_CONFIRMATION_USED'
    assert task_count(env) == 1


def test_video_prepare_confirm_burn_decode_and_original_hash_preserved(env):
    source = Path(env['asset']['path'])
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    prepared = prepare(env, 'video', 'prepare-video')
    assert prepared['summary']['format'] == 'video' and task_count(env) == 0
    status, accepted, _ = approve(env, prepared['confirmation'])
    assert status == 200, accepted
    snapshot = env['api'].wait(accepted['result']['task_id'], timeout=20)
    assert snapshot['state'] == 'succeeded', snapshot
    output = snapshot['result']['output_files'][0]
    runner = FFmpegRunner()
    info = runner.verify_video(output)
    assert (info.width, info.height) == (env['asset']['width'], env['asset']['height'])
    runner.run(['-v', 'error', '-i', output, '-f', 'null', '-'], timeout=15)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert task_count(env) == 1


def test_document_revision_change_invalidates_prepared_confirmation(env):
    prepared = prepare(env)
    status, saved, _ = tool(env['api'], env['sid'], 'save_subtitle_draft',
                            {'asset_id': env['asset']['asset_id'], 'cues': env['draft']['cues'],
                             'base_revision': 1, 'client_request_id': 'advance-revision'})
    assert status == 200 and saved['result']['subtitle_draft']['revision'] == 2
    status, stale, _ = approve(env, prepared['confirmation'])
    assert status == 409 and stale['detail']['code'] == 'E_SUBTITLE_EXPORT_STALE', stale
    assert task_count(env) == 0


def test_model_cannot_authorize_transcription_or_model_download(env, monkeypatch):
    sessions = env['service'].ctx.agent_sessions
    submit_calls = []

    def forbidden_submit(*args, **kwargs):
        submit_calls.append((args, kwargs))
        raise AssertionError('模型不能启动本地下载或识别')

    monkeypatch.setattr(sessions, '_subtitle_transcriptions', lambda: type('Blocked', (), {
        'latest': lambda self, sid: None, 'pending': lambda self, sid: None, 'submit': forbidden_submit})())

    class Gateway:
        def agent_status(self):
            return {'ready': True, 'configured': True}

        def request(self, path, method='POST', body=None, **kwargs):
            return {'reply': json.dumps({'tool_calls': [{'tool': 'start_subtitle_transcription', 'args': {
                'asset_id': env['asset']['asset_id'], 'language': 'zh', 'model_size': 'base',
                'allow_model_download': True, 'client_request_id': 'model-asr', '_tool': 'start_subtitle_transcription'}}]})}

    monkeypatch.setattr(sessions, '_intent_gateway', lambda: Gateway())
    status, posted, _ = env['api'].post(f"/api/v1/agent/sessions/{env['sid']}/messages",
                                       {'text': '识别这段字幕', 'client_message_id': 'model-transcription'})
    assert status == 200
    events = wait_run(env['api'], env['sid'], timeout=10, run_id=posted['run_id'])
    assert not submit_calls
    assert not any(event['type'] == 'tool_started' and event['payload'].get('tool') == 'start_subtitle_transcription'
                   for event in events)
    assert task_count(env) == 0


def test_public_task_endpoint_requires_subtitle_confirmation_without_creating_records(env):
    before_tasks = task_count(env)
    db = env['service'].ctx.db
    before_confirmations = db.query_one('SELECT COUNT(*) AS n FROM agent_session_confirmations')['n']
    status, rejected, _ = env['api'].post('/api/v1/tasks', {
        'type': 'subtitle_export', 'client_request_id': 'bypass-attempt',
        'inputs': {'asset_ids': [env['asset']['asset_id']]},
        'subtitle': {'format': 'srt', 'document': env['draft']},
    })
    assert status == 409, rejected
    error = rejected.get('error') or rejected.get('detail') or rejected
    assert error['code'] == 'E_SUBTITLE_CONFIRMATION_REQUIRED'
    assert task_count(env) == before_tasks
    assert db.query_one('SELECT COUNT(*) AS n FROM agent_session_confirmations')['n'] == before_confirmations
