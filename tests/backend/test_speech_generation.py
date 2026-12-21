"""Speech drafts and confirmed TTS audio with real FFmpeg fixture media."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.engine.ffmpeg import find_tools
from jiuri.legacy_api import LegacyAPIError, LegacyGateway


def content(linebreak='\n'):
    return {'schema_version': 1, 'title': '图书口播', 'script': '完整原稿与实际分段分别保存。',
        'character_source': '用户提供的人物说明', 'segments': [
            {'segment_id': 'seg-z', 'order': 1, 'text': f'第二段一起阅读。{linebreak}下一行。'},
            {'segment_id': 'seg-a', 'order': 0, 'text': f'第一段翻开绘本。{linebreak}下一行。'}]}


class TtsFixture:
    def __init__(self):
        self.signature = 'tts-fixture-v1'
        self.requests, self.jobs, self.keys = [], {}, {}
        self.lose_response = False

    def request(self, path, method='GET', body=None, timeout=30, query=None):
        if path == '/api/tts/capability':
            return {'ready': True, 'provider': 'local-fixture', 'model': 'fixture-speech', 'profile': 'default-tts',
                'voice': 'fixture-voice', 'protocol': 'openai', 'provider_signature': self.signature, 'idempotent_submission': True}
        if path == '/api/tts/jobs':
            assert set(body) == {'text_dir', 'out_dir', 'client_request_id', 'provider_signature'}
            self.requests.append(deepcopy(body))
            if body['client_request_id'] in self.keys:
                return {'job_id': self.keys[body['client_request_id']], 'duplicate': True}
            job = 'tts-job-' + str(len(self.jobs) + 1)
            output = Path(body['out_dir']); output.mkdir(parents=True)
            ffmpeg, _ = find_tools()
            files = []
            for index, text_file in enumerate(sorted(Path(body['text_dir']).glob('*.txt'))):
                destination = output / (text_file.stem + '.mp3')
                codec = ['-c:a', 'libmp3lame', '-f', 'mp3'] if index == 0 else ['-c:a', 'pcm_s16le', '-f', 'wav']
                subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                    'sine=frequency=440', '-t', '2', *codec, str(destination)], check=True, timeout=30,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                files.append(str(destination))
            self.jobs[job] = {'id': job, 'module': 'tts_batch', 'status': 'done', 'outputs': files[::-1],
                'client_request_id': body['client_request_id'], 'provider_signature': body['provider_signature']}
            self.keys[body['client_request_id']] = job
            if self.lose_response:
                self.lose_response = False
                raise TimeoutError('response lost after actual job creation')
            return {'job_id': job, 'duplicate': False}
        if path.startswith('/api/jobs/'):
            return deepcopy(self.jobs[path.rsplit('/', 1)[-1]])
        raise AssertionError(path)


@pytest.fixture
def speech(service, monkeypatch, tmp_path):
    gateway = TtsFixture()
    monkeypatch.setattr(LegacyGateway, 'request', gateway.request)
    ss = service.ctx.agent_sessions
    sid = ss.create_session('agent', output_dir=str(tmp_path / 'audio-outputs'))['session']['session_id']
    created = ss.call_tool(sid, 'prepare_speech_draft', {'content': content(), 'base_revision': 0, 'client_request_id': 'create'})
    assert created['ok'], created
    return ss, sid, gateway


def tool(env, name, args, origin='ui'):
    result = env[0].call_tool(env[1], name, args, origin=origin)
    return result


def prepare(env, request_id='prepare'):
    result = tool(env, 'prepare_speech_generation', {'base_revision': 1, 'scope': 'segments',
        'segment_ids': ['seg-z', 'seg-a'], 'client_request_id': request_id})
    assert result['ok'], result
    return result['result']['generation_draft']


def confirmation(env, draft):
    result = tool(env, 'confirm_speech_generation', {'generation_id': draft['generation_id'], 'draft_digest': draft['draft_digest'],
        'cost_confirmed': True, 'client_request_id': 'confirm-' + draft['generation_id']})
    assert result['ok'], result
    return result['result']['confirmation']


def approve(env, record):
    return env[0].confirm(env[1], record['confirmation_id'], 'approve', record['digest'])


def observe(env, draft):
    result = tool(env, 'observe_speech_generation', {'generation_id': draft['generation_id']})
    assert result['ok'], result
    return result['result']['generation']


def adopt(env, draft, index=0, request_id='adopt'):
    return tool(env, 'adopt_speech_generation', {'generation_id': draft['generation_id'], 'output_index': index,
        'segment_id': 'seg-a' if index == 0 else 'seg-z', 'base_revision': 1, 'client_request_id': request_id})


def test_speech_draft_strict_cas_validate_and_replay(speech):
    ss, sid, _ = speech
    result = tool(speech, 'validate_speech_draft', {'revision': 1})
    assert result['ok'], result
    duplicate = tool(speech, 'prepare_speech_draft', {'content': content(), 'base_revision': 0, 'client_request_id': 'create'})
    assert duplicate['ok'] and duplicate['result']['speech_draft']['revision'] == 1
    changed = content(); changed['title'] = '新标题'
    saved = tool(speech, 'update_speech_draft', {'content': changed, 'base_revision': 1, 'client_request_id': 'update'})
    assert saved['ok']
    stale = tool(speech, 'prepare_speech_generation', {'base_revision': 1, 'scope': 'whole_script', 'client_request_id': 'stale'})
    assert not stale['ok'] and stale['result']['code'] == 'E_SPEECH_REVISION_CONFLICT'
    for value in (True, 1.0):
        bad = content(); bad['schema_version'] = value
        checked = tool(speech, 'validate_speech_draft', {'content': bad})
        assert not checked['ok'] and checked['result']['code'] == 'E_SPEECH_SCHEMA'


@pytest.mark.parametrize('linebreak', ['\n', '\r\n'])
def test_tts_prepare_confirm_preserves_linebreaks(speech, linebreak):
    changed = content(linebreak)
    saved = tool(speech, 'update_speech_draft', {'content': changed, 'base_revision': 1,
        'client_request_id': 'linebreak-' + ('crlf' if linebreak == '\r\n' else 'lf')})
    assert saved['ok'], saved
    draft = tool(speech, 'prepare_speech_generation', {'base_revision': 2, 'scope': 'whole_script',
        'client_request_id': 'linebreak-prepare-' + ('crlf' if linebreak == '\r\n' else 'lf')})['result']['generation_draft']
    confirmation_record = confirmation(speech, draft)
    assert approve(speech, confirmation_record)['state'] == 'approved'


def test_tts_flow_reversed_outputs_real_mime_and_independent_adoption(speech, api):
    ss, sid, gateway = speech
    draft = prepare(speech)
    assert draft['segment_ids'] == ['seg-a', 'seg-z']
    assert gateway.requests == []
    record = ss._speech_generations()._get(sid, draft['generation_id'])
    assert Path(record['text_dir']).is_relative_to(Path(ss.db.path).parent / 'work')
    assert not Path(record['text_dir']).is_relative_to(Path(record['output_dir']))
    assert approve(speech, confirmation(speech, draft))['state'] == 'approved'
    result = observe(speech, draft)
    assert [x['segment_id'] for x in result['outputs']] == ['seg-a', 'seg-z']
    assert [x['mime_type'] for x in result['outputs']] == ['audio/mpeg', 'audio/wav']
    assert all(1.9 < x['duration_seconds'] < 2.2 for x in result['outputs'])
    status, payload, headers = api.get(result['outputs'][1]['media_url'])
    assert status == 200 and headers['content-type'] == 'audio/wav' and payload.startswith(b'RIFF')
    assert api.get(result['outputs'][0]['media_url'], token='')[0] == 401
    original = ss.get_session(sid)
    adopted = adopt(speech, draft)
    assert adopted['ok'], adopted
    assert adopted['result']['speech_draft']['revision'] == 1
    assert 'path' not in adopted['result']['asset']
    assert adopt(speech, draft)['result'] == adopted['result']
    assert adopt(speech, draft, 1, 'adopt-2')['ok']
    snapshot = ss.get_session(sid)
    assert snapshot['speech_draft'] == original['speech_draft']
    assert snapshot['manifest'] == original['manifest']
    assert len(snapshot['speech_audio_assets']) == 2
    assert observe(speech, draft)['status'] == 'adopted'
    assert all(x['imported'] for x in observe(speech, draft)['outputs'])
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM assets')['n'] == 0


def test_unknown_recovery_reuses_request_and_draft_cannot_resume(speech):
    ss, sid, gateway = speech
    draft = prepare(speech)
    rejected = tool(speech, 'resume_speech_generation', {'generation_id': draft['generation_id'], 'client_request_id': draft['client_request_id']})
    assert not rejected['ok'] and gateway.requests == []
    gateway.lose_response = True
    submitted = approve(speech, confirmation(speech, draft))
    assert submitted['state'] == 'unknown'
    assert observe(speech, draft)['status'] == 'unknown'
    assert len(gateway.requests) == 1
    resumed = tool(speech, 'resume_speech_generation', {'generation_id': draft['generation_id'], 'client_request_id': draft['client_request_id']})
    assert resumed['ok'], resumed
    assert len(gateway.jobs) == 1 and gateway.requests[0] == gateway.requests[1]


def test_origin_cross_session_stale_confirmation_and_signature(speech, api):
    ss, sid, gateway = speech
    draft = prepare(speech)
    with pytest.raises(SessionError) as error:
        tool(speech, 'confirm_speech_generation', {'generation_id': draft['generation_id'], 'draft_digest': draft['draft_digest'],
            'cost_confirmed': True, 'client_request_id': 'model-confirm'}, origin='model')
    assert error.value.code == 'E_SPEECH_USER_ACTION'
    other = ss.create_session('agent')['session']['session_id']
    status, rejected, _ = api.post(f'/api/v1/agent/sessions/{other}/tools/observe_speech_generation', {'args': {'generation_id': draft['generation_id']}})
    assert status == 422 and rejected['detail']['code'] == 'E_SPEECH_GENERATION_SCOPE'
    pending = confirmation(speech, draft)
    changed = content(); changed['segments'][0]['text'] = '改稿后的分段'
    assert tool(speech, 'update_speech_draft', {'content': changed, 'base_revision': 1, 'client_request_id': 'edit'})['ok']
    with pytest.raises(SessionError) as stale:
        approve(speech, pending)
    assert stale.value.code == 'E_SPEECH_REVISION_CONFLICT'
    assert gateway.requests == []


def test_audio_scope_and_adoption_rollback(speech, monkeypatch):
    ss, sid, gateway = speech
    draft = prepare(speech)
    approve(speech, confirmation(speech, draft))
    generation = observe(speech, draft)
    original_event = ss.append_event
    def fail(session_id, run_id, event_type, payload=None):
        if event_type == 'speech_generation_adopted':
            raise RuntimeError('adoption event rollback')
        return original_event(session_id, run_id, event_type, payload)
    monkeypatch.setattr(ss, 'append_event', fail)
    with pytest.raises(RuntimeError, match='adoption event rollback'):
        adopt(speech, draft)
    assert ss.get_session(sid)['speech_audio_assets'] == []
    assert ss.db.query_one('SELECT COUNT(*) AS n FROM agent_speech_generation_adoptions')['n'] == 0
    monkeypatch.setattr(ss, 'append_event', original_event)
    assert adopt(speech, draft)['ok']
    record = ss._speech_generations()._get(sid, draft['generation_id'])
    first = Path(record['output_dir']) / record['segments'][0]['filename']
    first.write_bytes(first.read_bytes() + b'changed')
    with pytest.raises(SessionError) as error:
        ss._speech_generations().media(sid, draft['generation_id'], 0)
    assert error.value.code == 'E_SPEECH_AUDIO_CHANGED'


def test_private_parent_symlink_is_rejected(speech, tmp_path):
    from jiuri.speech_generation import _file
    real = tmp_path / 'real'; real.mkdir()
    path = real / 'audio.mp3'; path.write_bytes(b'audio')
    link = tmp_path / 'linked'
    if os.name == 'nt':
        env = {**os.environ, 'JIURI_TEST_JUNCTION': str(link), 'JIURI_TEST_JUNCTION_TARGET': str(real)}
        pwsh = shutil.which('pwsh') or shutil.which('powershell') or 'pwsh'
        subprocess.run([pwsh, '-NoProfile', '-NonInteractive',
            '-Command', 'New-Item -ItemType Junction -Path $env:JIURI_TEST_JUNCTION -Target $env:JIURI_TEST_JUNCTION_TARGET | Out-Null'],
            env=env, check=True, capture_output=True, timeout=15,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    else:
        link.symlink_to(real, target_is_directory=True)
    try:
        with pytest.raises(SessionError) as error:
            _file(link / path.name)
        assert error.value.code == 'E_SPEECH_OUTPUT_SCOPE'
    finally:
        if link.is_junction():
            link.rmdir()
        elif link.is_symlink():
            link.unlink()
    assert path.read_bytes() == b'audio'


def test_confirm_signature_change_expiry_and_rejection(speech, monkeypatch):
    ss, sid, gateway = speech
    draft = prepare(speech)
    pending = confirmation(speech, draft)
    gateway.signature = 'tts-fixture-v2'
    with pytest.raises(SessionError) as changed:
        approve(speech, pending)
    assert changed.value.code == 'E_SPEECH_STALE'
    assert gateway.requests == []
    gateway.signature = 'tts-fixture-v1'
    monkeypatch.setattr('jiuri.agent_session_service._is_expired', lambda value: True)
    with pytest.raises(SessionError) as expired:
        approve(speech, pending)
    assert expired.value.code == 'E_CONFIRMATION_EXPIRED'
    monkeypatch.undo()
    monkeypatch.setattr(LegacyGateway, 'request', gateway.request)
    second = prepare(speech, 'prepare-reject')
    reject = confirmation(speech, second)
    result = ss.confirm(sid, reject['confirmation_id'], 'reject', reject['digest'])
    assert result['state'] == 'rejected'
    assert observe(speech, second)['status'] == 'rejected'
    assert gateway.requests == []


def test_text_files_frozen_and_unsafe_segment_ids_are_hashed(speech):
    ss, sid, gateway = speech
    changed = content()
    changed['segments'][0]['segment_id'] = '../segment/path'
    saved = tool(speech, 'update_speech_draft', {'content': changed, 'base_revision': 1, 'client_request_id': 'unsafe-id'})
    assert saved['ok'], saved
    result = tool(speech, 'prepare_speech_generation', {'base_revision': 2, 'scope': 'whole_script', 'client_request_id': 'safe-filename'})
    assert result['ok'], result
    draft = result['result']['generation_draft']
    record = ss._speech_generations()._get(sid, draft['generation_id'])
    text_root = Path(record['text_dir'])
    assert len(list(text_root.iterdir())) == 2
    assert all(file.parent == text_root and file.name[4] == '_' for file in text_root.iterdir())
    first = text_root / record['segments'][0]['text_filename']
    first.write_text('修改后的待合成文本', encoding='utf-8')
    result = tool(speech, 'confirm_speech_generation', {'generation_id': draft['generation_id'],
        'draft_digest': draft['draft_digest'], 'cost_confirmed': True, 'client_request_id': 'tampered-confirm'})
    assert not result['ok'] and result['result']['code'] == 'E_SPEECH_INPUT_CHANGED'
    assert gateway.requests == []


def test_restart_unknown_scope_checks_and_original_job_expiry(speech, monkeypatch):
    ss, sid, gateway = speech
    draft = prepare(speech)
    pending = confirmation(speech, draft)
    gateway.lose_response = True
    approve(speech, pending)
    record = ss._speech_generations()._get(sid, draft['generation_id'])
    record['status'] = 'submitting'
    ss._speech_generations()._write(record)
    assert ss._speech_generations().recover_submissions() == 1
    result = tool(speech, 'resume_speech_generation', {'generation_id': draft['generation_id'], 'client_request_id': draft['client_request_id']})
    assert result['ok'], result
    assert len(gateway.jobs) == 1
    job = result['result']['generation']['job_id']
    gateway.jobs[job]['provider_signature'] = 'other-job-signature'
    rejected = tool(speech, 'observe_speech_generation', {'generation_id': draft['generation_id']})
    assert not rejected['ok'] and rejected['result']['code'] == 'E_SPEECH_OUTPUT_SCOPE'
    original = gateway.request

    def expired(self, path, *args, **kwargs):
        if path.startswith('/api/jobs/'):
            raise LegacyAPIError(404, 'job missing')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(LegacyGateway, 'request', expired)
    with pytest.raises(SessionError) as error:
        ss._speech_generations().media(sid, draft['generation_id'], 0)
    assert error.value.code == 'E_SPEECH_JOB_EXPIRED' and error.value.status == 410


@pytest.mark.parametrize('index,segment', [(True, 'seg-a'), (-1, 'seg-a'), (4, 'seg-a'), (0, 'seg-z')])
def test_adoption_invalid_index_or_segment_rejected(speech, index, segment):
    draft = prepare(speech)
    approve(speech, confirmation(speech, draft))
    result = tool(speech, 'adopt_speech_generation', {'generation_id': draft['generation_id'], 'output_index': index,
        'segment_id': segment, 'base_revision': 1, 'client_request_id': 'wrong-adopt'})
    assert not result['ok']
    assert result['result']['code'] in ('E_SPEECH_OUTPUT_SCOPE', 'E_SPEECH_SEGMENT_SCOPE')


def test_wrong_output_path_and_invalid_audio_rejected(speech):
    ss, sid, gateway = speech
    draft = prepare(speech)
    approve(speech, confirmation(speech, draft))
    record = ss._speech_generations()._get(sid, draft['generation_id'])
    job = gateway.jobs[record['job_id']]
    source = Path(job['outputs'][0])
    wrong = source.parent.parent / source.name
    wrong.write_bytes(source.read_bytes())
    job['outputs'][0] = str(wrong)
    result = tool(speech, 'observe_speech_generation', {'generation_id': draft['generation_id']})
    assert not result['ok'] and result['result']['code'] == 'E_SPEECH_OUTPUT_SCOPE'
    job['outputs'][0] = str(source)
    source.write_bytes(b'invalid audio')
    result = tool(speech, 'observe_speech_generation', {'generation_id': draft['generation_id']})
    assert not result['ok'] and result['result']['code'] == 'E_SPEECH_AUDIO_INVALID'
