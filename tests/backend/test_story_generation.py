"""Story video workflow against local gateway responses and decodable FFmpeg output."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from conftest import make_clip
from jiuri.agent_session_service import SessionError
from jiuri.legacy_api import LegacyGateway
from test_story_draft_service import _content


class LocalVideoGateway:
    def __init__(self, output_duration=2.0, idempotent=False):
        self.output_duration = output_duration
        self.idempotent = idempotent
        self.signature = 'sig-v1'
        self.submissions = []
        self.created_jobs = 0
        self.jobs = {}
        self.fail_next = False
        self.jpeg_output = False

    def request(self, path, method='GET', body=None, timeout=30, query=None):
        if path == '/api/image/capability':
            return {'ready': True, 'provider': 'local-fixture', 'model': 'fixture-image',
                'provider_signature': self.signature, 'protocol': 'openai',
                'sizes': ['1024x1536', '1536x1024', '1024x1024'], 'idempotent_submission': self.idempotent}
        if path == '/api/video/capability':
            return {'ready': True, 'provider': 'local-fixture', 'model': 'fixture-t2v',
                'provider_signature': self.signature, 'idempotent_submission': self.idempotent,
                'duration_min': 1, 'duration_max': 30, 'duration_values': [],
                'resolution_values': ['720p']}
        if path in ('/api/video/gen', '/api/image/jobs'):
            self.submissions.append(deepcopy(body))
            if self.idempotent and body['client_request_id'] in self.jobs:
                return {'job_id': self.jobs[body['client_request_id']]['id']}
            if self.fail_next:
                self.fail_next = False
                lose_response = True
            else:
                lose_response = False
            self.created_jobs += 1
            job_id = 'job-story-%d' % self.created_jobs
            if path == '/api/image/jobs':
                from PIL import Image
                width, height = (int(value) for value in body['size'].split('x'))
                output = Path(body['out']).with_suffix('.jpg') if self.jpeg_output else Path(body['out'])
                Image.new('RGB', (width, height), 'red').save(output)
                output_path = str(output)
            else:
                make_clip(Path(body['out']), self.output_duration, audio=False)
                output_path = body['out']
            self.jobs[body['client_request_id']] = {'id': job_id, 'status': 'done', 'outputs': [output_path],
                'module': 'image_gen' if path == '/api/image/jobs' else 'video_gen',
                'client_request_id': body['client_request_id'], 'provider_signature': body['provider_signature']}
            self.jobs[job_id] = self.jobs[body['client_request_id']]
            if lose_response:
                raise TimeoutError('fixture lost response after job creation')
            return {'job_id': job_id}
        if path.startswith('/api/jobs/'):
            return deepcopy(self.jobs[path.rsplit('/', 1)[-1]])
        raise AssertionError((path, method, body))


@pytest.fixture
def story_video(service, monkeypatch, tmp_path):
    gateway = LocalVideoGateway()
    monkeypatch.setattr(LegacyGateway, 'request', gateway.request)
    sid = service.ctx.agent_sessions.create_session('agent', output_dir=str(tmp_path / 'outputs'))['session']['session_id']
    Path(tmp_path / 'outputs').mkdir()
    content = _content(shot_count=3)
    for item in content['characters'] + content['scenes']:
        item['reference_asset_ids'] = []
    for shot in content['shots']:
        shot['duration_seconds'] = 2
        shot['source_asset_ids'] = []
    saved = service.ctx.agent_sessions.call_tool(sid, 'prepare_story_draft', {
        'content': content, 'base_revision': 0, 'client_request_id': 'story-create',
    })
    assert saved['ok'], saved['result']
    return {'sessions': service.ctx.agent_sessions, 'sid': sid, 'gateway': gateway,
        'content': saved['result']['story_draft']['content'], 'tmp_path': tmp_path}


def _prepare(env, shot='shot-1', request_id='prepare-1'):
    return env['sessions'].call_tool(env['sid'], 'prepare_story_shot_generation', {
        'base_story_revision': 1, 'shot_id': shot, 'kind': 't2v',
        'options': {'duration': 2, 'aspect': '16:9', 'resolution': '720p'},
        'client_request_id': request_id,
    }, origin='ui')


def _prepare_image(env, shot='shot-1', request_id='image-prepare', base=1):
    result = env['sessions'].call_tool(env['sid'], 'prepare_story_shot_generation', {
        'base_story_revision': base, 'shot_id': shot, 'kind': 'image',
        'reference_asset_ids': [], 'options': {'size': '1024x1536'}, 'client_request_id': request_id,
    }, origin='ui')
    assert result['ok'], result
    return result['result']['generation_draft']


def _prepare_i2v(env, asset_id, shot='shot-1', request_id='i2v-prepare', base=1):
    return env['sessions'].call_tool(env['sid'], 'prepare_story_shot_generation', {
        'base_story_revision': base, 'shot_id': shot, 'kind': 'i2v',
        'reference_asset_ids': [asset_id], 'options': {'duration': 2, 'aspect': '9:16', 'resolution': '720p'},
        'client_request_id': request_id,
    }, origin='ui')


def _confirmation(env, draft, request_id='confirm-1'):
    result = env['sessions'].call_tool(env['sid'], 'confirm_story_shot_generation', {
        'generation_id': draft['generation_id'], 'draft_digest': draft['draft_digest'],
        'cost_confirmed': True, 'client_request_id': request_id,
    }, origin='ui')
    assert result['ok'], result
    return result['result']['confirmation']


def _approve(env, confirmation):
    return env['sessions'].confirm(env['sid'], confirmation['confirmation_id'], 'approve', confirmation['digest'])


def _observe(env, generation_id):
    result = env['sessions'].call_tool(env['sid'], 'observe_story_generation', {'generation_id': generation_id}, origin='ui')
    assert result['ok'], result
    return result['result']['generation']


def _adopt(env, generation, base=1, request_id='adopt-1'):
    return env['sessions'].call_tool(env['sid'], 'adopt_story_generation', {
        'generation_id': generation['generation_id'], 'output_index': 0,
        'base_story_revision': base, 'shot_id': generation['shot_id'],
        'client_request_id': request_id,
    }, origin='ui')


def test_prepare_confirm_real_fixture_job_playback_and_adopt(service, api, story_video):
    env = story_video
    prepared = _prepare(env)
    assert prepared['ok'], prepared
    draft = prepared['result']['generation_draft']
    assert draft['estimate']['amount'] is None and draft['fee_confirmed'] is False
    assert env['gateway'].submissions == []
    confirmation = _confirmation(env, draft)
    assert confirmation['action'] == 'story_shot_generation'
    assert confirmation['args']['max_cost'] is None
    assert confirmation['payload']['fee_confirmed'] is False
    assert _approve(env, confirmation)['state'] == 'approved'
    generation = _observe(env, draft['generation_id'])
    assert generation['status'] == 'done' and generation['fee_confirmed'] is True
    assert generation['outputs'][0]['available'] is True
    assert generation['outputs'][0]['duration'] >= 2
    assert generation['outputs'][0]['media_url'].endswith('/outputs/0/media')
    status, media, headers = api.get(generation['outputs'][0]['media_url'])
    assert status == 200 and headers.get('content-type') == 'video/mp4'
    assert b'ftyp' in media[:32]
    status, _, _ = api.get(generation['outputs'][0]['media_url'], token='')
    assert status == 401
    adopted = _adopt(env, generation)
    assert adopted['ok'], adopted
    result = adopted['result']
    assert result['story_draft']['revision'] == 2
    assert result['asset']['asset_id'] in result['story_draft']['content']['shots'][0]['source_asset_ids']
    assert result['binding']['source_end_seconds'] == 2
    assert result['manifest']['revision'] == 1
    assert result['story_draft']['content']['shots'][0]['source_asset_ids'] == [result['asset']['asset_id']]
    assert len(result['manifest']['assets']) == 1
    assert result['manifest']['root'] == ''
    replay = _adopt(env, generation, base=1)
    assert replay['ok'] and replay['result'] == result


def test_adoption_can_switch_assets_a_to_b_to_a_with_revision_cas_and_idempotency(story_video):
    env = story_video
    images = []
    for number in range(2):
        draft = _prepare_image(env, request_id=f'image-{number}')
        _approve(env, _confirmation(env, draft, request_id=f'image-confirm-{number}'))
        images.append(_observe(env, draft['generation_id']))

    first = _adopt(env, images[0], base=1, request_id='image-adopt-a')
    assert first['ok'] and first['result']['story_draft']['revision'] == 1
    asset_a = first['result']['asset']['asset_id']
    second = _adopt(env, images[1], base=1, request_id='image-adopt-b')
    assert second['ok'] and second['result']['story_draft']['revision'] == 1
    asset_b = second['result']['asset']['asset_id']
    assert asset_a != asset_b
    assert second['result']['binding']['asset_id'] == asset_b
    assert _adopt(env, images[1], base=1, request_id='image-adopt-b')['result'] == second['result']

    video = _prepare(env, request_id='video-a')['result']['generation_draft']
    _approve(env, _confirmation(env, video, request_id='video-confirm-a'))
    generated = _observe(env, video['generation_id'])
    first_video = _adopt(env, generated, base=1, request_id='video-adopt-a')
    assert first_video['ok'] and first_video['result']['story_draft']['revision'] == 2
    assert first_video['result']['binding']['asset_id'] != asset_a
    revision = env['sessions']._story_drafts().get(env['sid'])['revision']
    stale = _adopt(env, images[0], base=revision - 1, request_id='image-adopt-stale')
    assert not stale['ok'] and stale['result']['code'] == 'E_STORY_GENERATION_REVISION_CONFLICT'
    switched_back = _adopt(env, images[0], base=revision, request_id='image-adopt-a-again')
    assert switched_back['ok'] and switched_back['result']['story_draft']['revision'] == revision + 1
    assert switched_back['result']['binding']['asset_id'] == asset_a
    assert switched_back['result']['manifest']['revision'] == 1
    assert len(switched_back['result']['story_media_assets']) == 2
    source_ids = switched_back['result']['story_draft']['content']['shots'][0]['source_asset_ids']
    assert asset_a in source_ids
    assert asset_b in {item['asset_id'] for item in switched_back['result']['story_media_assets']}
    assert env['sessions'].get_session(env['sid'])['story_generations'][0]['output_asset_id'] == asset_a


def test_video_adoption_can_switch_a_to_b_to_a(story_video):
    env = story_video
    generated = []
    for number in range(2):
        draft = _prepare(env, shot='shot-1', request_id=f'video-switch-{number}')['result']['generation_draft']
        _approve(env, _confirmation(env, draft, request_id=f'video-switch-confirm-{number}'))
        generated.append(_observe(env, draft['generation_id']))

    first = _adopt(env, generated[0], base=1, request_id='video-switch-adopt-a')
    assert first['ok']
    asset_a = first['result']['asset']['asset_id']
    second = _adopt(env, generated[1], base=2, request_id='video-switch-adopt-b')
    assert second['ok']
    asset_b = second['result']['asset']['asset_id']
    assert second['result']['binding']['asset_id'] == asset_b != asset_a
    assert _adopt(env, generated[1], base=2, request_id='video-switch-adopt-b')['result'] == second['result']

    switched = _adopt(env, generated[0], base=3, request_id='video-switch-adopt-a-again')
    assert switched['ok']
    assert switched['result']['binding']['asset_id'] == asset_a
    assert switched['result']['story_draft']['revision'] == 4
    source_ids = switched['result']['story_draft']['content']['shots'][0]['source_asset_ids']
    assert asset_a in source_ids and asset_b in source_ids
    assert switched['result']['manifest']['revision'] == 2
    assert len(switched['result']['manifest']['assets']) == 2
    conflict = _adopt(env, generated[1], base=3, request_id='video-switch-stale')
    assert not conflict['ok'] and conflict['result']['code'] == 'E_STORY_GENERATION_REVISION_CONFLICT'


def test_re_adoption_schema_migration_preserves_existing_adoption_and_media_rows(tmp_path):
    import sqlite3

    from jiuri.db import DB_SCHEMA_VERSION, Database

    path = tmp_path / 'story-adoption-v22.db'
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO schema_meta VALUES('schema_version','22');
        CREATE TABLE agent_story_generation_adoptions(
            session_id TEXT NOT NULL, client_request_id TEXT NOT NULL, generation_id TEXT NOT NULL,
            output_index INTEGER NOT NULL, body_digest TEXT NOT NULL, result_json TEXT NOT NULL,
            base_revision INTEGER NOT NULL, adopted_revision INTEGER NOT NULL,
            PRIMARY KEY(session_id,client_request_id), UNIQUE(session_id,generation_id,output_index));
        INSERT INTO agent_story_generation_adoptions VALUES('s1','r1','g1',0,'digest','{}',1,1);
        CREATE TABLE agent_story_media_assets(
            asset_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, story_id TEXT NOT NULL,
            shot_id TEXT NOT NULL, generation_id TEXT NOT NULL, output_index INTEGER NOT NULL,
            record_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(session_id,generation_id,output_index));
        INSERT INTO agent_story_media_assets VALUES('a1','s1','story1','shot1','g1',0,'{}','now');
        """)
    connection.commit()
    connection.close()

    migrated = Database(path)
    assert migrated.query_one("SELECT COUNT(*) AS n FROM agent_story_generation_adoptions")['n'] == 1
    assert migrated.query_one("SELECT COUNT(*) AS n FROM agent_story_media_assets")['n'] == 1
    assert migrated.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")['value'] == str(DB_SCHEMA_VERSION)
    assert migrated.query("PRAGMA index_list(agent_story_generation_adoptions)")
    migrated.close()
    reopened = Database(path)
    assert reopened.query_one("SELECT asset_id FROM agent_story_media_assets")['asset_id'] == 'a1'
    reopened.close()


def test_unknown_submission_has_no_automatic_retry_and_requires_idempotency(story_video):
    env = story_video
    draft = _prepare(env)['result']['generation_draft']
    confirmation = _confirmation(env, draft)
    env['gateway'].fail_next = True
    submitted = _approve(env, confirmation)
    assert submitted['state'] == 'unknown'
    assert submitted['result']['code'] == 'E_STORY_GENERATION_SUBMISSION_UNKNOWN'
    assert len(env['gateway'].submissions) == 1
    observed = _observe(env, draft['generation_id'])
    assert observed['status'] == 'unknown' and not observed['job_id']
    resumed = env['sessions'].call_tool(env['sid'], 'resume_story_generation', {
        'generation_id': draft['generation_id'], 'client_request_id': observed['client_request_id'],
    }, origin='ui')
    assert not resumed['ok'] and resumed['result']['code'] == 'E_STORY_GENERATION_RESUME_UNSUPPORTED'
    assert len(env['gateway'].submissions) == 1


def test_idempotent_resume_reuses_original_request_id(story_video):
    env = story_video
    env['gateway'].idempotent = True
    draft = _prepare(env)['result']['generation_draft']
    confirmation = _confirmation(env, draft)
    env['gateway'].fail_next = True
    _approve(env, confirmation)
    first_id = _observe(env, draft['generation_id'])['client_request_id']
    result = env['sessions'].call_tool(env['sid'], 'resume_story_generation', {
        'generation_id': draft['generation_id'], 'client_request_id': first_id,
    }, origin='ui')
    assert result['ok'], result
    assert len(env['gateway'].submissions) == 2
    assert env['gateway'].created_jobs == 1
    assert env['gateway'].submissions[0]['client_request_id'] == env['gateway'].submissions[1]['client_request_id']


def test_restart_recovers_submitting_then_idempotently_resumes(story_video):
    env = story_video
    env['gateway'].idempotent = True
    draft = _prepare(env)['result']['generation_draft']
    confirmation = _confirmation(env, draft)
    env['gateway'].fail_next = True
    _approve(env, confirmation)
    record = env['sessions']._story_generations().get(env['sid'], draft['generation_id'])
    record['status'] = 'submitting'
    env['sessions']._story_generations()._write(record)
    recovered = env['sessions']._story_generations().recover_submissions()
    assert recovered == [draft['generation_id']]
    resumed = env['sessions'].call_tool(env['sid'], 'resume_story_generation', {
        'generation_id': draft['generation_id'], 'client_request_id': draft['client_request_id'],
    }, origin='ui')
    assert resumed['ok'], resumed
    assert env['gateway'].created_jobs == 1
    assert _observe(env, draft['generation_id'])['job_id'] == 'job-story-1'


def test_cross_session_and_changed_story_target_are_rejected(story_video):
    env = story_video
    draft = _prepare(env)['result']['generation_draft']
    other = env['sessions'].create_session('agent')['session']['session_id']
    observed = env['sessions'].call_tool(other, 'observe_story_generation', {'generation_id': draft['generation_id']})
    assert not observed['ok'] and observed['result']['code'] == 'E_STORY_GENERATION_NOT_FOUND'
    changed = deepcopy(env['content'])
    changed['shots'][0]['video_prompt'] = '改动后的运镜'
    saved = env['sessions'].call_tool(env['sid'], 'update_story_draft', {
        'content': changed, 'base_revision': 1, 'client_request_id': 'story-edit',
    })
    assert saved['ok']
    confirmation = env['sessions'].call_tool(env['sid'], 'confirm_story_shot_generation', {
        'generation_id': draft['generation_id'], 'draft_digest': draft['draft_digest'],
        'cost_confirmed': True, 'client_request_id': 'confirm-stale',
    }, origin='ui')
    assert not confirmation['ok'] and confirmation['result']['code'] == 'E_STORY_GENERATION_REVISION_CONFLICT'


def test_http_story_generation_errors_have_stable_422_codes(service, api, story_video):
    env = story_video
    draft = _prepare(env)['result']['generation_draft']
    other_status, other = api.post(
        f"/api/v1/agent/sessions/{env['sessions'].create_session('agent')['session']['session_id']}"
        "/tools/observe_story_generation",
        {'args': {'generation_id': draft['generation_id']}},
    )[:2]
    assert other_status == 422
    assert other['detail']['code'] == 'E_STORY_GENERATION_NOT_FOUND'

    changed = deepcopy(env['content'])
    changed['shots'][0]['video_prompt'] = '改动后的运镜'
    saved = env['sessions'].call_tool(env['sid'], 'update_story_draft', {
        'content': changed, 'base_revision': 1, 'client_request_id': 'http-story-edit',
    })
    assert saved['ok']
    stale_status, stale = api.post(
        f"/api/v1/agent/sessions/{env['sid']}/tools/confirm_story_shot_generation",
        {'args': {'generation_id': draft['generation_id'], 'draft_digest': draft['draft_digest'],
                  'cost_confirmed': True, 'client_request_id': 'http-stale-confirm'}},
    )[:2]
    assert stale_status == 422
    assert stale['detail']['code'] == 'E_STORY_GENERATION_REVISION_CONFLICT'


def test_model_origin_cannot_confirm_fee_and_rejection_has_no_submission(story_video):
    env = story_video
    draft = _prepare(env)['result']['generation_draft']
    with pytest.raises(SessionError) as error:
        env['sessions'].call_tool(env['sid'], 'confirm_story_shot_generation', {
            'generation_id': draft['generation_id'], 'draft_digest': draft['draft_digest'],
            'cost_confirmed': True, 'client_request_id': 'model-confirm',
        })
    assert error.value.code == 'E_STORY_GENERATION_USER_ACTION'
    confirmation = _confirmation(env, draft)
    result = env['sessions'].confirm(env['sid'], confirmation['confirmation_id'], 'reject', confirmation['digest'])
    assert result['state'] == 'rejected'
    assert _observe(env, draft['generation_id'])['status'] == 'rejected'
    assert env['gateway'].submissions == []


def test_model_signature_change_and_confirmation_expiry_block_submit(story_video, monkeypatch):
    env = story_video
    draft = _prepare(env)['result']['generation_draft']
    confirmation = _confirmation(env, draft)
    env['gateway'].signature = 'sig-v2'
    with pytest.raises(SessionError) as error:
        _approve(env, confirmation)
    assert error.value.code == 'E_STORY_GENERATION_STALE'
    assert env['gateway'].submissions == []

    env['gateway'].signature = 'sig-v1'
    second = _prepare(env, request_id='prepare-expiry')['result']['generation_draft']
    pending = _confirmation(env, second, request_id='confirm-expiry')
    monkeypatch.setattr('jiuri.agent_session_service._is_expired', lambda value: True)
    with pytest.raises(SessionError) as error:
        env['sessions'].confirm(env['sid'], pending['confirmation_id'], 'approve', pending['digest'])
    assert error.value.code == 'E_CONFIRMATION_EXPIRED'
    assert env['gateway'].submissions == []


def test_multi_shot_adoption_and_event_failure_rollback(story_video, monkeypatch):
    env = story_video
    adopted_generations = []
    generations = []
    for number, shot in enumerate(env['content']['shots'], 1):
        draft = _prepare(env, shot['shot_id'], 'prepare-%d' % number)['result']['generation_draft']
        confirmation = _confirmation(env, draft, 'confirm-%d' % number)
        _approve(env, confirmation)
        generation = _observe(env, draft['generation_id'])
        generations.append(generation)
    for number, generation in enumerate(generations, 1):
        adopted = _adopt(env, generation, base=number, request_id='adopt-%d' % number)
        assert adopted['ok'], adopted
        adopted_generations.append(generation)
    current = env['sessions']._story_drafts().get(env['sid'])
    assert current['revision'] == 4
    assert all(generation['story_revision'] == 1 for generation in adopted_generations)
    assert len(env['sessions'].get_session(env['sid'])['story_generations']) == 3

    prepared = env['sessions'].call_tool(env['sid'], 'prepare_story_shot_generation', {
        'base_story_revision': 4, 'shot_id': 'shot-3', 'kind': 't2v',
        'options': {'duration': 2, 'aspect': '16:9', 'resolution': '720p'}, 'client_request_id': 'prepare-rollback',
    }, origin='ui')
    fourth = prepared['result']['generation_draft']
    confirmation = _confirmation(env, fourth, 'confirm-rollback')
    _approve(env, confirmation)
    generation = _observe(env, fourth['generation_id'])
    before = env['sessions'].get_session(env['sid'])
    original = env['sessions'].append_event

    def fail_adoption_event(session_id, run_id, event_type, payload=None):
        if event_type == 'story_generation_adopted':
            raise RuntimeError('fixture event write failure')
        return original(session_id, run_id, event_type, payload)

    monkeypatch.setattr(env['sessions'], 'append_event', fail_adoption_event)
    with pytest.raises(RuntimeError, match='fixture event write failure'):
        _adopt(env, generation, base=4, request_id='adopt-rollback')
    after = env['sessions'].get_session(env['sid'])
    assert after['story_draft'] == before['story_draft']
    assert after['manifest'] == before['manifest']
    assert after['session']['asset_manifest_revision'] == before['session']['asset_manifest_revision']
    assert env['sessions'].db.query_one('SELECT 1 FROM agent_story_generation_adoptions WHERE session_id=? AND client_request_id=?',
        (env['sid'], 'adopt-rollback')) is None
    assert _observe(env, fourth['generation_id'])['status'] == 'done'


def test_insufficient_output_duration_is_rejected(story_video):
    env = story_video
    env['gateway'].output_duration = 1.5
    draft = _prepare(env)['result']['generation_draft']
    confirmation = _confirmation(env, draft)
    _approve(env, confirmation)
    generation = _observe(env, draft['generation_id'])
    adopted = _adopt(env, generation)
    assert not adopted['ok'] and adopted['result']['code'] == 'E_STORY_GENERATION_DURATION'


def test_keyframe_image_adoption_then_i2v_preserves_story_and_video_assets(story_video, api):
    env = story_video
    original = env['sessions'].get_session(env['sid'])
    image = _prepare_image(env)
    assert image['stage'] == 'keyframe' and image['artifact_role'] == 'keyframe'
    assert image['options'] == {'size': '1024x1536', 'count': 1}
    confirmation = _confirmation(env, image)
    assert confirmation['type'] == 'image_generation'
    assert confirmation['args']['kind'] == 'image' and confirmation['args']['options']['count'] == 1
    _approve(env, confirmation)
    observed = _observe(env, image['generation_id'])
    assert observed['outputs'][0]['media_kind'] == 'image'
    assert (observed['outputs'][0]['width'], observed['outputs'][0]['height']) == (1024, 1536)
    status, content, headers = api.get(observed['outputs'][0]['media_url'])
    assert status == 200 and headers['content-type'] == 'image/png' and content.startswith(b'\x89PNG')
    adopted = _adopt(env, observed)['result']
    asset = adopted['asset']
    assert asset['media_kind'] == 'image' and asset['asset_role'] == 'keyframe'
    assert 'path' not in asset
    assert adopted['story_draft'] == original['story_draft']
    assert adopted['manifest'] == original['manifest']
    assert env['sessions'].db.query_one('SELECT COUNT(*) AS n FROM assets')['n'] == 0
    assert len(env['sessions'].get_session(env['sid'])['story_media_assets']) == 1
    assert adopted['generation']['outputs'][0]['imported'] is True

    draft_result = _prepare_i2v(env, asset['asset_id'])
    assert draft_result['ok'], draft_result
    i2v = draft_result['result']['generation_draft']
    assert i2v['kind'] == 'i2v' and i2v['reference_assets'][0]['fingerprint'] == asset['fingerprint']
    frozen = env['sessions']._story_generations().get(env['sid'], i2v['generation_id'])
    assert Path(frozen['request']['image']).is_file()
    _approve(env, _confirmation(env, i2v, 'i2v-confirm'))
    video = _observe(env, i2v['generation_id'])
    result = _adopt(env, video, request_id='i2v-adopt')
    assert result['ok'], result
    assert result['result']['story_draft']['revision'] == 2
    assert asset['asset_id'] not in result['result']['story_draft']['content']['shots'][0]['source_asset_ids']
    assert result['result']['asset']['asset_id'] in result['result']['story_draft']['content']['shots'][0]['source_asset_ids']


def test_jpeg_url_variant_is_playable_and_adoptable_but_wrong_path_is_rejected(story_video, api):
    env = story_video
    env['gateway'].jpeg_output = True
    image = _prepare_image(env, request_id='jpeg-image-prepare')
    _approve(env, _confirmation(env, image, 'jpeg-image-confirm'))
    observed = _observe(env, image['generation_id'])
    output = observed['outputs'][0]
    assert output['available'] is True
    assert output['media_kind'] == 'image'
    assert output['mime_type'] == 'image/jpeg'
    assert output['name'].endswith('.jpg')
    status, content, headers = api.get(output['media_url'])
    assert status == 200 and headers['content-type'] == 'image/jpeg'
    assert content.startswith(b'\xff\xd8\xff')
    adopted = _adopt(env, observed, request_id='jpeg-image-adopt')
    assert adopted['ok'], adopted
    assert adopted['result']['asset']['mime_type'] == 'image/jpeg'

    record = env['sessions']._story_generations().get(env['sid'], image['generation_id'])
    raw = env['gateway'].jobs[record['job_id']]
    wrong_path = Path(record['request']['out']).parent / 'other-stem.jpg'
    wrong_path.write_bytes(Path(record['request']['out']).with_suffix('.jpg').read_bytes())
    raw['outputs'][0] = str(wrong_path)
    with pytest.raises(SessionError) as error:
        env['sessions']._story_generations().media(env['sid'], image['generation_id'], 0)
    assert error.value.code == 'E_STORY_GENERATION_OUTPUT_SCOPE'


def test_image_unknown_recovers_original_job_and_no_extra_provider_job(story_video):
    env = story_video
    env['gateway'].idempotent = True
    image = _prepare_image(env)
    env['gateway'].fail_next = True
    submitted = _approve(env, _confirmation(env, image))
    assert submitted['state'] == 'unknown'
    observed = _observe(env, image['generation_id'])
    assert observed['status'] == 'unknown'
    resumed = env['sessions'].call_tool(env['sid'], 'resume_story_generation', {
        'generation_id': image['generation_id'], 'client_request_id': image['client_request_id'],
    }, origin='ui')
    assert resumed['ok'], resumed
    assert env['gateway'].created_jobs == 1
    assert env['gateway'].submissions[0] == env['gateway'].submissions[1]


def test_i2v_reference_scope_and_changed_fingerprint_are_rejected(story_video):
    from PIL import Image
    env = story_video
    image = _prepare_image(env)
    _approve(env, _confirmation(env, image))
    asset = _adopt(env, _observe(env, image['generation_id']))['result']['asset']
    wrong_shot = _prepare_i2v(env, asset['asset_id'], shot='shot-2', request_id='wrong-shot')
    assert not wrong_shot['ok'] and wrong_shot['result']['code'] == 'E_STORY_GENERATION_REFERENCE_SCOPE'
    current_sid = env['sid']
    env['sid'] = env['sessions'].create_session('agent')['session']['session_id']
    env['sessions'].call_tool(env['sid'], 'prepare_story_draft', {'content': env['content'],
        'base_revision': 0, 'client_request_id': 'other-story'})
    cross_session = _prepare_i2v(env, asset['asset_id'], request_id='cross-session')
    assert not cross_session['ok'] and cross_session['result']['code'] == 'E_STORY_GENERATION_REFERENCE_SCOPE'
    env['sid'] = current_sid
    prepared = _prepare_i2v(env, asset['asset_id'])['result']['generation_draft']
    confirmation = _confirmation(env, prepared, 'i2v-confirm')
    image_path = env['sessions']._story_generations().get(env['sid'], prepared['generation_id'])['request']['image']
    Image.new('RGB', (1024, 1536), 'blue').save(image_path)
    with pytest.raises(SessionError) as error:
        _approve(env, confirmation)
    assert error.value.code == 'E_STORY_GENERATION_REFERENCE_CHANGED'
    assert env['gateway'].created_jobs == 1


def test_image_invalid_output_and_image_adoption_event_rollback(story_video, monkeypatch):
    env = story_video
    image = _prepare_image(env)
    _approve(env, _confirmation(env, image))
    observed = _observe(env, image['generation_id'])
    record = env['sessions']._story_generations().get(env['sid'], image['generation_id'])
    output_path = Path(record['request']['out'])
    original_bytes = output_path.read_bytes()
    output_path.write_bytes(b'not a PNG')
    invalid = _adopt(env, observed)
    assert not invalid['ok'] and invalid['result']['code'] == 'E_STORY_GENERATION_IMAGE_INVALID'
    output_path.write_bytes(original_bytes)
    before = env['sessions'].get_session(env['sid'])
    original_event = env['sessions'].append_event

    def fail_event(session_id, run_id, event_type, payload=None):
        if event_type == 'story_generation_adopted':
            raise RuntimeError('image adoption event failure')
        return original_event(session_id, run_id, event_type, payload)

    monkeypatch.setattr(env['sessions'], 'append_event', fail_event)
    with pytest.raises(RuntimeError, match='image adoption event failure'):
        _adopt(env, observed)
    after = env['sessions'].get_session(env['sid'])
    assert after['story_draft'] == before['story_draft']
    assert after['manifest'] == before['manifest']
    assert after['story_media_assets'] == []
    assert after['story_generations'][0]['status'] == 'done'
    assert env['sessions'].db.query_one('SELECT COUNT(*) AS n FROM agent_story_generation_adoptions')['n'] == 0


def test_i2v_t2v_original_video_prepare_six_second_edit_plan(story_video, media):
    from jiuri.story_edit_plan import prepare_story_edit_plan

    env = story_video
    imported = env['sessions'].ctx.assets.import_paths([str(media['a'])])['assets'][0]
    session = env['sessions']._row(env['sid'])
    manifest = {'revision': 1, 'root': session['material_root'], 'assets': [imported], 'errors': []}
    env['sessions'].db.execute('UPDATE agent_sessions SET asset_manifest=?,asset_manifest_revision=1 WHERE session_id=?',
        (json.dumps(manifest), env['sid']))
    content = deepcopy(env['content'])
    content['shots'][2]['source_asset_ids'] = [imported['asset_id']]
    saved = env['sessions'].call_tool(env['sid'], 'update_story_draft', {
        'content': content, 'base_revision': 1, 'client_request_id': 'story-add-original-video',
    })
    assert saved['ok'], saved
    base = saved['result']['story_draft']['revision']

    image = _prepare_image(env, shot='shot-1', request_id='journey-image', base=base)
    _approve(env, _confirmation(env, image, 'journey-image-confirm'))
    image_asset = _adopt(env, _observe(env, image['generation_id']), base=base,
        request_id='journey-image-adopt')['result']['asset']
    assert env['sessions']._story_drafts().get(env['sid'])['revision'] == base

    i2v_prepared = _prepare_i2v(env, image_asset['asset_id'], shot='shot-1',
        request_id='journey-i2v', base=base)
    assert i2v_prepared['ok'], i2v_prepared
    i2v = i2v_prepared['result']['generation_draft']
    _approve(env, _confirmation(env, i2v, 'journey-i2v-confirm'))
    i2v_asset = _adopt(env, _observe(env, i2v['generation_id']), base=base,
        request_id='journey-i2v-adopt')['result']['asset']
    base += 1

    t2v_prepared = env['sessions'].call_tool(env['sid'], 'prepare_story_shot_generation', {
        'base_story_revision': base, 'shot_id': 'shot-2', 'kind': 't2v', 'reference_asset_ids': [],
        'options': {'duration': 2, 'aspect': '9:16', 'resolution': '720p'},
        'client_request_id': 'journey-t2v',
    }, origin='ui')
    assert t2v_prepared['ok'], t2v_prepared
    t2v = t2v_prepared['result']['generation_draft']
    _approve(env, _confirmation(env, t2v, 'journey-t2v-confirm'))
    t2v_asset = _adopt(env, _observe(env, t2v['generation_id']), base=base,
        request_id='journey-t2v-adopt')['result']['asset']
    base += 1

    plan = prepare_story_edit_plan(env['sessions'], env['sid'], {
        'base_story_revision': base, 'base_plan_revision': 0, 'client_request_id': 'journey-six-second-plan',
        'replace_existing_plan': False,
        'bindings': [
            {'shot_id': 'shot-1', 'asset_id': i2v_asset['asset_id'], 'source_start_seconds': 0, 'source_end_seconds': 2},
            {'shot_id': 'shot-2', 'asset_id': t2v_asset['asset_id'], 'source_start_seconds': 0, 'source_end_seconds': 2},
            {'shot_id': 'shot-3', 'asset_id': imported['asset_id'], 'source_start_seconds': 0, 'source_end_seconds': 2},
        ],
        'options': {'width': 1080, 'height': 1920, 'fps': 30},
    })
    assert plan['ready'], plan.get('requirements')
    assert plan['validation']['ok'] is True
    assert plan['plan']['options']['target_duration_seconds'] == 6
    assert [shot['asset_id'] for shot in plan['plan']['shots']] == [
        i2v_asset['asset_id'], t2v_asset['asset_id'], imported['asset_id']]
    assert image_asset['asset_id'] not in [shot['asset_id'] for shot in plan['plan']['shots']]
