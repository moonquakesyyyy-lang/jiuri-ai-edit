from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import hashlib

import pytest

from conftest import Api
from jiuri.server import JiuriService


@pytest.fixture
def retry_env(tmp_path, monkeypatch):
    monkeypatch.setenv('JIURI_DATA_DIR', str(tmp_path / 'data'))
    service = JiuriService(token='retry-route-test', start_worker=False)
    service.start()
    try:
        yield service, Api(service.base_url, service.token), tmp_path
    finally:
        service.stop()


def parent(env, task_id='parent', state='failed', kind='replicate'):
    service, _, root = env
    request = {'schema_version': 1, 'type': kind, 'client_request_id': 'original-' + task_id,
        'inputs': {'asset_ids': ['asset-test'], 'shot_mapping': [{
            'shot_id': 'shot', 'source_asset_id': 'asset-test', 'source_start_seconds': 0,
            'source_end_seconds': 1, 'reference_start_seconds': 0, 'reference_end_seconds': 1}]},
        'options': {'target_duration_seconds': 1}, 'output_dir': str(root / 'out')}
    service.manager.store.create({'task_id': task_id, 'client_request_id': request['client_request_id'],
        'type': kind, 'state': state, 'stage': state, 'request': request, 'result': None,
        'output_dir': request['output_dir'], 'created_at': 'stamp'})
    return request


def invoke(env, task_id='parent', key='click'):
    return env[1].post(f'/api/v1/tasks/{task_id}/retry', {'client_request_id': key})


@pytest.mark.parametrize('state', ['failed', 'cancelled'])
def test_plain_retry_replays_and_isolates_parents(retry_env, state):
    original = parent(retry_env, state=state)
    status, first, _ = invoke(retry_env)
    assert status == 201
    status, replay, _ = invoke(retry_env)
    assert status == 200 and replay['task_id'] == first['task_id']
    parent(retry_env, 'other')
    status, other, _ = invoke(retry_env, 'other')
    assert status == 201 and other['task_id'] != first['task_id']
    assert retry_env[0].manager.store.get('parent')['request'] == original
    assert 'sentence_sources' not in first['request']


@pytest.mark.parametrize('state', ['queued', 'running', 'succeeded', 'cancelling'])
def test_active_or_successful_task_cannot_retry(retry_env, state):
    parent(retry_env, state=state)
    assert invoke(retry_env)[0] == 409
    assert len(retry_env[0].manager.store.list()) == 1


@pytest.mark.parametrize('link', ['intent', 'deleted_session_intent', 'pending_intent_key', 'reference', 'binding', 'sentence_sources'])
def test_project_associations_require_project_confirmation(retry_env, link):
    original = parent(retry_env)
    service = retry_env[0]
    sid = service.ctx.agent_sessions.create_session('agent')['session']['session_id']
    if link in ('intent', 'deleted_session_intent', 'pending_intent_key'):
        service.db.execute('INSERT INTO agent_submission_intents(session_id,client_request_id,task_id,kind,plan_revision,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
            (sid, original['client_request_id'], '' if link == 'pending_intent_key' else 'parent', 'render', 1, 'submitted', 'stamp', 'stamp'))
        if link == 'deleted_session_intent':
            service.db.execute('DELETE FROM agent_sessions WHERE session_id=?', (sid,))
    elif link == 'reference':
        service.db.execute('INSERT INTO project_task_references VALUES(?,?,?,?,?)', (sid, sid, 'parent', 'render', 'stamp'))
    elif link == 'binding':
        service.db.execute('UPDATE agent_sessions SET task_binding=? WHERE session_id=?',
                           (json.dumps({'system': 'v2', 'task_id': 'parent'}), sid))
    else:
        service.manager.store.update('parent', request={**original, 'sentence_sources': None})
    status, body, _ = invoke(retry_env)
    assert status == 409 and body['detail']['code'] == 'E_TASK_PROJECT_RETRY_REQUIRED'
    assert len(service.manager.store.list()) == 1


@pytest.mark.parametrize('kind', ['precut_render', 'subtitle_export'])
def test_special_exports_still_require_confirmation(retry_env, kind):
    parent(retry_env, kind=kind)
    assert invoke(retry_env)[0] == 409


def test_invalid_payload_and_missing_parent(retry_env):
    parent(retry_env)
    assert invoke(retry_env, 'missing')[0] == 404
    for payload in ({}, {'client_request_id': True}, {'client_request_id': 'x', 'request': {}}, {'client_request_id': ' '}):
        assert retry_env[1].post('/api/v1/tasks/parent/retry', payload)[0] == 422
    assert len(retry_env[0].manager.store.list()) == 1


def test_seedless_mix_is_stable_and_existing_seed_preserved(retry_env):
    parent(retry_env, kind='mix')
    status, first, _ = invoke(retry_env)
    assert status == 201 and first['request']['seed']
    assert invoke(retry_env)[0] == 200
    original = parent(retry_env, 'seeded', kind='mix')
    retry_env[0].manager.store.update('seeded', request={**original, 'seed': 'fixed-seed'})
    assert invoke(retry_env, 'seeded')[1]['request']['seed'] == 'fixed-seed'


def test_existing_child_mismatch_is_conflict(retry_env):
    parent(retry_env)
    first = invoke(retry_env)[1]
    changed = deepcopy(first['request'])
    changed['output_dir'] += '-tampered'
    retry_env[0].manager.store.update(first['task_id'], request=changed)
    assert invoke(retry_env)[0] == 409
    assert len(retry_env[0].manager.store.list()) == 2


def test_concurrent_retries_create_one_child(retry_env):
    parent(retry_env)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: invoke(retry_env), range(2)))
    assert sorted(result[0] for result in results) == [200, 201]
    assert len({result[1]['task_id'] for result in results}) == 1
    assert len(retry_env[0].manager.store.list()) == 2


def legacy_child(env, parent_id='parent', request_id='old-click', child_id='legacy-child', hidden=False):
    from jiuri import validation
    service = env[0]
    original = deepcopy(service.manager.store.get(parent_id)['request'])
    key = 'task-retry:' + hashlib.sha256(json.dumps([parent_id, request_id], separators=(',', ':')).encode()).hexdigest()[:53]
    original['client_request_id'] = key
    if original['type'] == 'mix' and not original.get('seed'):
        original['seed'] = hashlib.sha256(('task-retry-seed:' + parent_id).encode()).hexdigest()
    request = validation.normalize_request(original, service.settings.get('limits') or {})
    service.manager.store.create({'task_id': child_id, 'client_request_id': key, 'type': request['type'],
        'state': 'failed', 'stage': 'failed', 'request': request, 'result': None,
        'output_dir': request['output_dir'], 'created_at': 'stamp'})
    if hidden:
        service.db.execute('INSERT INTO task_history(task_id,hidden,updated_at) VALUES(?,1,?)', (child_id, 'stamp'))
    return service.manager.store.get(child_id)


def task_count(env):
    return env[0].db.query_one('SELECT COUNT(*) AS count FROM tasks')['count']


def test_cross_window_different_ids_share_one_child(retry_env):
    parent(retry_env)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda key: invoke(retry_env, key=key), ['window-a', 'window-b']))
    assert sorted(result[0] for result in results) == [200, 201]
    assert len({result[1]['task_id'] for result in results}) == 1
    assert task_count(retry_env) == 2


@pytest.mark.parametrize('state', ['queued', 'running', 'succeeded', 'failed', 'cancelled', 'cancelling'])
def test_existing_child_any_state_replays_for_new_id(retry_env, state):
    parent(retry_env)
    first = invoke(retry_env)[1]
    retry_env[0].manager.store.update(first['task_id'], state=state)
    status, result, headers = invoke(retry_env, key='new-window')
    assert status == 200 and result['task_id'] == first['task_id']
    assert result['state'] == state and headers['idempotent-replay'] == 'true'
    assert task_count(retry_env) == 2


def test_failed_child_retry_creates_next_generation(retry_env):
    parent(retry_env)
    first = invoke(retry_env)[1]
    retry_env[0].manager.store.update(first['task_id'], state='failed')
    assert invoke(retry_env, key='another')[1]['task_id'] == first['task_id']
    status, second, _ = invoke(retry_env, task_id=first['task_id'], key='next')
    assert status == 201 and second['task_id'] != first['task_id']
    assert task_count(retry_env) == 3


def test_restart_response_loss_new_id_recovers_same_child(retry_env):
    service, _, root = retry_env
    parent(retry_env)
    first = invoke(retry_env)[1]
    service.stop()
    restarted = JiuriService(token='retry-route-test', start_worker=False)
    restarted.start()
    try:
        restored = (restarted, Api(restarted.base_url, restarted.token), root)
        status, result, _ = invoke(restored, key='after-reload')
        assert status == 200 and result['task_id'] == first['task_id']
        assert task_count(restored) == 2
    finally:
        restarted.stop()


@pytest.mark.parametrize('hidden', [False, True])
def test_legacy_exact_key_recovers_original_child(retry_env, hidden):
    parent(retry_env)
    child = legacy_child(retry_env, hidden=hidden)
    status, result, _ = invoke(retry_env, key='old-click')
    assert status == 200 and result['task_id'] == child['task_id']
    assert result['request'] == child['request']
    assert task_count(retry_env) == 2


@pytest.mark.parametrize('hidden,count', [(False, 1), (True, 1), (False, 2)])
def test_lost_legacy_id_is_ambiguous_and_never_adopted(retry_env, hidden, count):
    parent(retry_env)
    for index in range(count):
        legacy_child(retry_env, request_id=f'old-{index}', child_id=f'legacy-{index}', hidden=hidden)
    before = task_count(retry_env)
    status, result, _ = invoke(retry_env, key='lost-id')
    assert status == 409 and result['detail']['code'] == 'E_TASK_RETRY_LEGACY_AMBIGUOUS'
    assert task_count(retry_env) == before


def test_legacy_parent_is_excluded_from_own_candidates(retry_env):
    parent(retry_env)
    child = legacy_child(retry_env)
    status, result, _ = invoke(retry_env, task_id=child['task_id'], key='child-next')
    assert status == 201 and result['task_id'] != child['task_id']
    assert task_count(retry_env) == 3


@pytest.mark.parametrize('count,expected', [(200, 201), (201, 409)])
def test_legacy_scan_is_bounded_and_fails_closed(retry_env, count, expected):
    parent(retry_env)
    service = retry_env[0]
    with service.db.transaction():
        for index in range(count):
            service.manager.store.create({'task_id': f'old-{index}', 'client_request_id': f'task-retry:{index}',
                'type': 'replicate', 'state': 'failed', 'request': {'unrelated': True},
                'output_dir': 'unrelated', 'created_at': 'stamp'})
    status, result, _ = invoke(retry_env)
    assert status == expected
    if expected == 409:
        assert result['detail']['code'] == 'E_TASK_RETRY_LEGACY_LIMIT'
        assert task_count(retry_env) == count + 1


def test_legacy_exact_mismatch_is_conflict(retry_env):
    parent(retry_env)
    child = legacy_child(retry_env)
    changed = deepcopy(child['request'])
    changed['output_dir'] += '-changed'
    retry_env[0].manager.store.update(child['task_id'], request=changed)
    assert invoke(retry_env, key='old-click')[0] == 409
    assert task_count(retry_env) == 2
