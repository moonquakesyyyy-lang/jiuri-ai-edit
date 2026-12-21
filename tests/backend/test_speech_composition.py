"""Session-scoped speech composition with real adopted fixture audio and video."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import threading

import pytest

from conftest import make_clip
from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.speech_composition import _fingerprint
from jiuri.speech_generation import SpeechGenerationService
from test_speech_generation import TtsFixture, content
from jiuri.legacy_api import LegacyGateway


@pytest.fixture
def composition(service, monkeypatch, tmp_path):
    gateway = TtsFixture()
    monkeypatch.setattr(LegacyGateway, 'request', gateway.request)
    ss = service.ctx.agent_sessions
    video = make_clip(tmp_path / '材料 空格' / '完整视频.mp4', 6, '320x240', audio=True)
    imported = service.ctx.assets.import_paths([str(video)])
    assert not imported['errors']
    asset = imported['assets'][0]
    assert 'has_video' not in service.ctx.assets.get(asset['asset_id'])
    sid = ss.create_session('agent', output_dir=str(tmp_path / '口播 输出'))['session']['session_id']
    ss._store_manifest(sid, {'files': [asset]})
    created = ss.call_tool(sid, 'prepare_speech_draft', {'content': content(), 'base_revision': 0, 'client_request_id': 'draft'})
    assert created['ok'], created
    prepared = ss.call_tool(sid, 'prepare_speech_generation', {'base_revision': 1, 'scope': 'whole_script', 'client_request_id': 'tts-prepare'})
    generation = prepared['result']['generation_draft']
    pending = ss.call_tool(sid, 'confirm_speech_generation', {'generation_id': generation['generation_id'],
        'draft_digest': generation['draft_digest'], 'cost_confirmed': True, 'client_request_id': 'tts-confirm'}, origin='ui')['result']['confirmation']
    ss.confirm(sid, pending['confirmation_id'], 'approve', pending['digest'])
    ss.call_tool(sid, 'observe_speech_generation', {'generation_id': generation['generation_id']})
    for index, segment in enumerate(('seg-a', 'seg-z')):
        adopted = ss.call_tool(sid, 'adopt_speech_generation', {'generation_id': generation['generation_id'],
            'output_index': index, 'segment_id': segment, 'base_revision': 1, 'client_request_id': 'adopt-' + str(index)}, origin='ui')
        assert adopted['ok'], adopted
    args = {'base_revision': 1, 'video_asset_id': asset['asset_id'],
        'audio_asset_ids': [item['asset_id'] for item in ss._speech_generations().assets(sid)],
        'burn_subtitles': False, 'client_request_id': 'make-mp4'}
    return ss, sid, args, video, service, gateway


def prepare(env, **patch):
    ss, sid, args, *_ = env
    result = ss.call_tool(sid, 'prepare_speech_render', {**args, **patch}, origin='ui')
    assert result['ok'], result
    return result['result']


def approve(env, pending):
    ss, sid, *_ = env
    cfm = pending['confirmation']
    return ss.confirm(sid, cfm['confirmation_id'], 'approve', cfm['digest'])


def test_real_timeline_confirm_render_refresh_and_open(composition, api):
    ss, sid, args, video, svc, gateway = composition
    before = _fingerprint(video)
    prepared = prepare(composition)
    assert prepared['requires_confirmation']
    assert prepared['confirmation']['action'] == 'speech_render'
    assert prepared['confirmation']['args']['type'] == 'speech_render'
    summary = prepared['summary']
    assert summary['voice_mode'] == 'replace' and summary['estimated_cost']['amount'] == 0
    assert summary['total_audio_duration'] == pytest.approx(4, abs=.001)
    assert summary['video_duration'] == pytest.approx(6, abs=.001)
    assert [cue['segment_id'] for cue in summary['cues']] == ['seg-a', 'seg-z']
    assert summary['cues'][0]['end'] == summary['cues'][1]['start'] == pytest.approx(2)
    assert all(item['sample_count'] == 96000 for item in summary['cues'])
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 0
    assert prepare(composition)['confirmation']['confirmation_id'] == prepared['confirmation']['confirmation_id']
    assert 'path' not in json.dumps(prepared)
    submitted = approve(composition, prepared)
    task_id = submitted['result']['task_id']
    done = api.wait(task_id, 60)
    assert done['state'] == 'succeeded', done
    assert [Path(path).suffix for path in done['result']['output_files']] == ['.mp4', '.srt']
    assert done['result']['verified'] is True
    opened = ss.call_tool(sid, 'open_result', {'task_id': task_id})
    assert opened['ok'] and len(opened['result']['files']) == 2
    restored = AgentSessionService(svc.ctx).get_session(sid)
    assert restored['speech_renders'][0]['task_id'] == task_id
    assert restored['speech_renders'][0]['task']['state'] == 'succeeded'
    assert 'request' not in restored['speech_renders'][0]['task']
    assert _fingerprint(video) == before
    assert len(gateway.requests) == 1


def test_short_video_cross_session_incomplete_and_duplicate_segments(composition, tmp_path):
    ss, sid, args, *_ = composition
    short = ss.ctx.assets.import_paths([str(make_clip(tmp_path / '短视频.mp4', 1, '320x240', audio=False))])['assets'][0]
    full = ss.ctx.assets.get(args['video_asset_id'])
    ss._store_manifest(sid, {'files': [full, short]})
    result = ss.call_tool(sid, 'prepare_speech_render', {**args, 'video_asset_id': short['asset_id']})
    assert not result['ok'] and result['result']['code'] == 'E_SPEECH_RENDER_TOO_LONG'
    other = ss.create_session('agent')['session']['session_id']
    foreign = ss.call_tool(other, 'prepare_speech_render', args)
    assert not foreign['ok'] and foreign['result']['code'] == 'E_SPEECH_RENDER_REVISION_CONFLICT'
    missing = ss.call_tool(sid, 'prepare_speech_render', {**args, 'audio_asset_ids': args['audio_asset_ids'][:1]})
    assert not missing['ok'] and missing['result']['code'] == 'E_SPEECH_RENDER_AUDIO_SCOPE'
    duplicate = ss.call_tool(sid, 'prepare_speech_render', {**args, 'audio_asset_ids': [args['audio_asset_ids'][0]] * 2})
    assert not duplicate['ok'] and duplicate['result']['code'] == 'E_SPEECH_RENDER_ARGS'
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 0


def test_unknown_observes_original_task_without_resubmission(composition, api, monkeypatch):
    ss, sid, args, _video, svc, *_ = composition
    prepared = prepare(composition)
    original, calls = svc.ctx.manager.create, []
    def lose_response(request):
        calls.append(deepcopy(request))
        original(request)
        raise TimeoutError('response lost after real TaskManager create')
    monkeypatch.setattr(svc.ctx.manager, 'create', lose_response)
    with pytest.raises(SessionError) as error:
        approve(composition, prepared)
    assert error.value.code == 'E_EXECUTION_UNKNOWN'
    recovered = ss.call_tool(sid, 'observe_speech_render', {'client_request_id': args['client_request_id']})
    assert recovered['ok'], recovered
    record = recovered['result']['speech_render']
    assert record['state'] == 'approved' and record['client_request_id'] == args['client_request_id']
    assert len(calls) == ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 1
    assert api.wait(record['task_id'], 60)['state'] == 'succeeded'
    other = ss.create_session('agent')['session']['session_id']
    rejected = ss.call_tool(other, 'observe_speech_render', {'client_request_id': args['client_request_id']})
    assert not rejected['ok'] and rejected['result']['code'] == 'E_SPEECH_RENDER_SCOPE'
    with pytest.raises(SessionError) as replay:
        approve(composition, prepared)
    assert replay.value.code == 'E_CONFIRMATION_USED'


@pytest.mark.parametrize('target', ['video', 'audio'])
def test_same_stat_hash_tampering_rejected(composition, target):
    ss, sid, args, video, *_ = composition
    prepared = prepare(composition)
    if target == 'audio':
        row = ss.db.query_one('SELECT record_json FROM agent_speech_audio_assets WHERE asset_id=?', (args['audio_asset_ids'][0],))
        video = Path(json.loads(row['record_json'])['path'])
    before = video.stat()
    payload = video.read_bytes()
    video.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
    os.utime(video, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(Exception) as error:
        approve(composition, prepared)
    assert getattr(error.value, 'code', '') in ('E_SPEECH_RENDER_INPUT_CHANGED', 'E_SPEECH_RENDER_CHANGED', 'E_SPEECH_RENDER_AUDIO_CHANGED')
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 0


def test_cas_expiry_rejection_and_idempotency(composition):
    ss, sid, args, *_ = composition
    prepared = prepare(composition)
    changed = ss.call_tool(sid, 'prepare_speech_render', {**args, 'burn_subtitles': True})
    assert not changed['ok'] and changed['result']['code'] == 'E_SPEECH_RENDER_IDEMPOTENCY'
    cfm = prepared['confirmation']
    with pytest.raises(SessionError) as mismatch:
        ss.confirm(sid, cfm['confirmation_id'], 'approve', 'wrong')
    assert mismatch.value.code == 'E_CONFIRMATION_STALE'
    body = content(); body['title'] = '修订稿'
    ss.call_tool(sid, 'update_speech_draft', {'base_revision': 1, 'content': body, 'client_request_id': 'edit'})
    with pytest.raises(SessionError) as stale:
        approve(composition, prepared)
    assert stale.value.code == 'E_SPEECH_RENDER_REVISION_CONFLICT'
    ss.db.execute("UPDATE agent_session_confirmations SET expires_at='2000-01-01T00:00:00+00:00' WHERE confirmation_id=?", (cfm['confirmation_id'],))
    with pytest.raises(SessionError) as expired:
        ss.confirm(sid, cfm['confirmation_id'], 'approve', cfm['digest'])
    assert expired.value.code in ('E_CONFIRMATION_EXPIRED', 'E_CONFIRMATION_STALE')
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 0


def interrupted(env):
    ss, _sid, _args, _video, svc, *_ = env
    svc.ctx.manager.shutdown()
    pending = prepare(env)
    submitted = approve(env, pending)
    task_id = submitted['result']['task_id']
    original = svc.ctx.manager.store.get(task_id)
    assert original['state'] == 'queued'
    assert svc.ctx.manager.recover_interrupted() == [task_id]
    return original, pending


def retry(env, task_id, client='retry-one', origin='ui'):
    ss, sid, *_ = env
    result = ss.call_tool(sid, 'retry_speech_render', {'source_task_id': task_id,
        'client_request_id': client}, origin=origin)
    assert result['ok'], result
    return result['result']


def test_interrupted_retry_confirm_new_task_original_inputs_and_two_outputs(composition, api):
    ss, sid, args, video, svc, gateway = composition
    before = _fingerprint(video)
    source, _pending = interrupted(composition)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda client: retry(composition, source['task_id'], client),
                                ['retry-panel', 'retry-result']))
    prepared = results[0]
    cid = prepared['confirmation']['confirmation_id']
    assert results[1]['confirmation']['confirmation_id'] == cid
    assert prepared['requires_confirmation'] is True
    assert prepared['source_task_id'] == source['task_id']
    assert prepared['summary']['source_task_id'] == source['task_id']
    public = prepared['confirmation']['args']
    assert public['source_task_id'] == source['task_id']
    assert public['type'] == prepared['confirmation']['action'] == 'speech_render'
    assert all(public[key] == args[key] for key in ('base_revision', 'video_asset_id', 'burn_subtitles'))
    assert public['audio_asset_ids'] == sorted(args['audio_asset_ids'])
    frozen = json.loads(ss._confirmation_row(sid, cid)['request_body'])
    assert {**frozen, 'client_request_id': source['client_request_id']} == source['request']
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 1
    assert ss.db.query_one("SELECT COUNT(*) AS n FROM agent_session_confirmations WHERE action='speech_render'")['n'] == 2
    assert retry(composition, source['task_id'], 'retry-panel')['confirmation']['confirmation_id'] == cid
    restored = AgentSessionService(svc.ctx)
    replay = restored.call_tool(sid, 'retry_speech_render', {'source_task_id': source['task_id'], 'client_request_id': 'after-restart'}, origin='model')
    assert replay['ok'] and replay['result']['confirmation']['confirmation_id'] == cid
    submitted = approve(composition, prepared)
    child_id = submitted['result']['task_id']
    assert child_id != source['task_id']
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 2
    assert retry(composition, source['task_id'], 'while-queued')['confirmation']['confirmation_id'] == cid
    svc.ctx.manager.start()
    done = api.wait(child_id, 60)
    assert done['state'] == 'succeeded', done
    assert [Path(path).suffix for path in done['result']['output_files']] == ['.mp4', '.srt']
    assert done['result']['verified'] is True
    assert all(Path(path).stat().st_size > 0 for path in done['result']['output_files'])
    assert retry(composition, source['task_id'], 'after-success')['confirmation']['confirmation_id'] == cid
    assert svc.ctx.manager.store.get(source['task_id'])['state'] == 'failed'
    assert svc.ctx.manager.store.get(source['task_id'])['error']['code'] == 'E_INTERRUPTED'
    records = AgentSessionService(svc.ctx).get_session(sid)['speech_renders']
    child = next(item for item in records if item['task_id'] == child_id)
    assert child['source_task_id'] == source['task_id'] and child['state'] == 'approved'
    assert child['task']['state'] == 'succeeded'
    assert _fingerprint(video) == before
    assert len(gateway.requests) == 1
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 2


def test_retry_rejects_foreign_ordinary_failure_and_request_key_conflicts(composition):
    ss, sid, _args, _video, svc, *_ = composition
    source, _ = interrupted(composition)
    other = ss.create_session('agent')['session']['session_id']
    with pytest.raises(SessionError) as foreign:
        ss._speech_compositions().retry(other, {'source_task_id': source['task_id'], 'client_request_id': 'foreign'})
    assert foreign.value.code == 'E_SPEECH_RENDER_RETRY_SCOPE'
    prepared = retry(composition, source['task_id'], 'fixed-client')
    child = approve(composition, prepared)['result']['task_id']
    assert svc.ctx.manager.recover_interrupted() == [child]
    with pytest.raises(SessionError) as conflict:
        ss._speech_compositions().retry(sid, {'source_task_id': child, 'client_request_id': 'fixed-client'})
    assert conflict.value.code == 'E_SPEECH_RENDER_IDEMPOTENCY' and conflict.value.status == 409
    next_retry = retry(composition, child, 'second-interruption')
    assert next_retry['confirmation']['confirmation_id'] != prepared['confirmation']['confirmation_id']
    assert next_retry['source_task_id'] == child
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 2
    svc.ctx.manager.store.update(source['task_id'], stage='rendering', error={'code': 'E_FFMPEG'})
    rejected = ss.call_tool(sid, 'retry_speech_render', {'source_task_id': source['task_id'], 'client_request_id': 'ordinary-error'})
    assert not rejected['ok'] and rejected['result']['code'] == 'E_SPEECH_RENDER_RETRY_UNAVAILABLE'


@pytest.mark.parametrize('target', ['video', 'audio', 'revision', 'output_dir', 'intent', 'confirmation', 'request'])
def test_retry_rejects_current_input_or_ledger_changes(composition, target, tmp_path):
    ss, sid, args, video, svc, *_ = composition
    source, original = interrupted(composition)
    if target in ('video', 'audio'):
        if target == 'audio':
            record = ss.db.query_one('SELECT record_json FROM agent_speech_audio_assets WHERE asset_id=?', (args['audio_asset_ids'][0],))
            video = Path(json.loads(record['record_json'])['path'])
        stat = video.stat()
        payload = video.read_bytes()
        video.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
        os.utime(video, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    elif target == 'revision':
        body = content(); body['title'] = '重试前修订'
        result = ss.call_tool(sid, 'update_speech_draft', {'base_revision': 1, 'content': body, 'client_request_id': 'retry-edit'})
        assert result['ok'], result
    elif target == 'output_dir':
        ss._update(sid, output_dir=str(tmp_path / '新输出目录'))
    elif target == 'intent':
        ss.db.execute('UPDATE agent_submission_intents SET request_digest=? WHERE task_id=?', ('changed', source['task_id']))
    elif target == 'confirmation':
        ss.db.execute('UPDATE agent_session_confirmations SET request_digest=? WHERE confirmation_id=?', ('changed', original['confirmation']['confirmation_id']))
    elif target == 'request':
        changed = deepcopy(source['request']); changed['speech']['burn_subtitles'] = True
        svc.ctx.manager.store.update(source['task_id'], request=changed)
    result = ss.call_tool(sid, 'retry_speech_render', {'source_task_id': source['task_id'], 'client_request_id': 'changed-input'})
    assert not result['ok'], result
    assert result['result']['code'] in ('E_SPEECH_RENDER_INPUT_CHANGED', 'E_SPEECH_RENDER_AUDIO_CHANGED',
        'E_SPEECH_RENDER_REVISION_CONFLICT', 'E_SPEECH_RENDER_CHANGED', 'E_SPEECH_RENDER_RETRY_SCOPE')
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 1
    assert ss.db.query_one("SELECT COUNT(*) AS n FROM agent_session_confirmations WHERE action='speech_render'")['n'] == 1


def test_retry_pending_replay_then_approve_rejects_changed_input(composition, tmp_path):
    ss, sid, _args, _video, _svc, *_ = composition
    source, _ = interrupted(composition)
    prepared = retry(composition, source['task_id'])
    ss._update(sid, output_dir=str(tmp_path / '确认前变更目录'))
    replay = retry(composition, source['task_id'], 'new-entry')
    assert replay['confirmation']['confirmation_id'] == prepared['confirmation']['confirmation_id']
    with pytest.raises(SessionError) as changed:
        approve(composition, replay)
    assert changed.value.code == 'E_SPEECH_RENDER_INPUT_CHANGED'
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 1


def test_retry_after_lost_submit_response_and_recover_interrupted(composition, monkeypatch):
    ss, sid, _args, _video, svc, *_ = composition
    manager = svc.ctx.manager
    manager.shutdown()
    prepared = prepare(composition)
    original_create = manager.create
    def lose_response(request):
        original_create(request)
        raise TimeoutError('task created before lost response and restart')
    monkeypatch.setattr(manager, 'create', lose_response)
    with pytest.raises(SessionError) as unknown:
        approve(composition, prepared)
    assert unknown.value.code == 'E_EXECUTION_UNKNOWN'
    source = manager.store.list()[0]
    assert manager.recover_interrupted() == [source['task_id']]
    restored = AgentSessionService(svc.ctx)
    restored.recover_task_results()
    result = restored.call_tool(sid, 'retry_speech_render', {'source_task_id': source['task_id'], 'client_request_id': 'unknown-retry'}, origin='ui')
    assert result['ok'], result
    monkeypatch.setattr(manager, 'create', original_create)
    confirmation = result['result']['confirmation']
    submitted = restored.confirm(sid, confirmation['confirmation_id'], 'approve', confirmation['digest'])
    assert submitted['result']['task_id'] != source['task_id']
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 2
