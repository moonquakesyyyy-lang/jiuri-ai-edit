from copy import deepcopy
import os
from pathlib import Path

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.media_fingerprint import create_source_binding
from jiuri.tasks.manager import TaskManager
from jiuri.output_derivation import (
    derive_output_plan, freeze_execution, prepare_output_derivation, validate_binding,
)
from test_creation_flow_safety import creation


def seed(creation, *, effects=False, complete=True, linked=True, owned=False):
    sessions, sid = creation.sessions, creation.sid
    output = creation.root / 'batch-output.mp4'
    output.write_bytes(b'actual parent output')
    first_output = creation.root / 'batch-first.mp4'
    first_output.write_bytes(b'first parent output')
    source = sessions.ctx.assets.require('asset-safety')
    manifest = sessions.manifest(sid)
    if not manifest.get('assets'):
        sessions._store_manifest(sid, {'files': [source]})
    shots = [
        {'asset_id': 'asset-safety', 'asset_name': 'source.mp4', 'start': 1.0, 'duration': 2.0,
         'zoom': effects, 'fade_in': .2 if effects else 0.0},
        {'asset_id': 'asset-safety', 'asset_name': 'source.mp4', 'start': 4.0, 'duration': 2.0,
         'zoom': False, 'fade_in': 0.0},
    ]
    second = deepcopy(shots)
    second[0]['start'] = 2.0
    if complete:
        result = {'output_files': [str(first_output), str(output)],
            'outputs': [{'path': str(first_output), 'plan': deepcopy(shots)},
                        {'path': str(output), 'plan': deepcopy(second)}],
            'plan_snapshot': [{'output_index': 0, 'shots': deepcopy(shots)},
                              {'output_index': 1, 'shots': deepcopy(second)}]}
    else:
        result = {'output_files': [str(output)], 'outputs': [{'path': str(output)}], 'plan_snapshot': []}
    request = {'type': 'mix', 'client_request_id': 'parent-request',
               'options': {'width': 320, 'height': 568, 'fps': 25,
                           'target_duration_seconds': 4, 'output_count': 2},
               'inputs': {'asset_ids': ['asset-safety'], 'shot_mapping': []}, 'output_dir': str(creation.root)}
    task = {'task_id': 'parent-task', 'client_request_id': 'parent-request',
        'type': 'mix', 'state': 'succeeded', 'request': request, 'result': result,
        'output_dir': request['output_dir'], 'created_at': 'stamp'}
    manager = TaskManager(sessions.db, sessions.ctx.settings, sessions.ctx.assets)
    manager.store.create(task)
    sessions.ctx.manager = manager
    if owned:
        sessions.append_event(sid, '', 'execution_result', {'task_id': 'parent-task', 'kind': 'render',
                                                            'state': 'succeeded', 'system': 'v2'})
    if linked:
        sessions.db.execute('INSERT INTO project_task_references VALUES(?,?,?,?,?)',
                            (sid, sid, 'parent-task', 'render', 'stamp'))
    return output, shots


def payload(prepared, base=0, request='derive-one', *, replace=True):
    return {'parent_task_id': 'parent-task', 'output_index': 1,
            'source_version': prepared['source_version'], 'base_plan_revision': base,
            'replace_existing_plan': replace, 'client_request_id': request}


def database_snapshot(creation):
    return {table: [dict(row) for row in creation.sessions.db.query(f'SELECT * FROM {table}')]
            for table in ('agent_sessions', 'agent_session_plans', 'agent_session_events',
                          'agent_session_idempotency')}


def changed_same_stat(path):
    before = path.stat()
    content = path.read_bytes()
    path.write_bytes(bytes(value ^ 255 for value in content))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def test_prepare_and_derive_bind_actual_output_and_options(creation):
    output, actual = seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    assert prepared['summary']['output_sha256'] == create_source_binding(output)['media']['sha256']
    result = derive_output_plan(creation.sessions, creation.sid, payload(prepared))
    plan = result['plan']
    assert [shot['source_start_seconds'] for shot in plan['shots']] == [2.0, 4.0]
    assert plan['options']['target_duration_seconds'] == 4
    assert plan['options']['output_count'] == 1
    assert plan['source']['output_derivation']['output_index'] == 1
    assert plan['source']['output_derivation']['source_version'] == prepared['source_version']
    assert plan['revision'] == 1 and result['ready']


@pytest.mark.parametrize('complete,effects,index,linked', [
    (False, False, 0, True), (True, True, 1, True), (True, False, 0, False), (True, False, 2, True),
])
def test_prepare_rejects_missing_effects_scope_and_index(creation, complete, effects, index, linked):
    seed(creation, complete=complete, effects=effects, linked=linked)
    with pytest.raises(SessionError):
        prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', index)


@pytest.mark.parametrize('state,kind', [('failed', 'mix'), ('succeeded', 'replicate')])
def test_prepare_requires_successful_mix(creation, state, kind):
    seed(creation)
    creation.sessions.ctx.manager.store.update('parent-task', state=state, type=kind)
    with pytest.raises(SessionError) as error:
        prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    assert error.value.code == 'E_OUTPUT_DERIVATION_PARENT'


def test_wrong_asset_scope_does_not_write(creation):
    sessions, sid = creation.sessions, creation.sid
    seed(creation)
    project = sessions.create_session('agent')['session']['session_id']
    before = database_snapshot(creation)
    with pytest.raises(SessionError) as error:
        prepare_output_derivation(sessions, project, 'parent-task', 1)
    assert error.value.code == 'E_OUTPUT_DERIVATION_SCOPE'
    assert database_snapshot(creation) == before


def test_duplicate_derive_replays_and_id_conflict_writes_nothing(creation):
    seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    request = payload(prepared)
    first = derive_output_plan(creation.sessions, creation.sid, request)
    before = database_snapshot(creation)
    assert derive_output_plan(creation.sessions, creation.sid, request) == first
    with pytest.raises(SessionError) as error:
        derive_output_plan(creation.sessions, creation.sid,
                           {**request, 'replace_existing_plan': False})
    assert error.value.code == 'E_OUTPUT_DERIVATION_IDEMPOTENCY'
    assert database_snapshot(creation) == before


@pytest.mark.parametrize('field', ['parent', 'source', 'output'])
def test_changed_parent_binding_rejected_without_write(creation, field):
    output, _ = seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    request = payload(prepared)
    if field == 'parent':
        creation.sessions.ctx.manager.store.update('parent-task', result={'changed': True})
    elif field == 'source':
        source = Path(creation.sessions.ctx.assets.require('asset-safety')['path'])
        changed_same_stat(source)
    else:
        changed_same_stat(output)
    before = database_snapshot(creation)
    with pytest.raises(SessionError):
        derive_output_plan(creation.sessions, creation.sid, request)
    assert database_snapshot(creation) == before


def test_source_version_digest_is_checked(creation):
    seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    prepared['source_version']['digest'] = '0' * 64
    before = database_snapshot(creation)
    with pytest.raises(SessionError):
        derive_output_plan(creation.sessions, creation.sid, payload(prepared))
    assert database_snapshot(creation) == before


def test_wrong_base_and_replace_gate_have_zero_writes(creation):
    seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    derive_output_plan(creation.sessions, creation.sid, payload(prepared))
    before = database_snapshot(creation)
    with pytest.raises(SessionError) as stale:
        derive_output_plan(creation.sessions, creation.sid, payload(prepared, base=0, request='stale'))
    assert stale.value.code == 'E_OUTPUT_DERIVATION_CAS'
    with pytest.raises(SessionError) as replace:
        derive_output_plan(creation.sessions, creation.sid,
                           payload(prepared, base=1, request='replace-no', replace=False))
    assert replace.value.code == 'E_OUTPUT_DERIVATION_REPLACE'
    assert database_snapshot(creation) == before


@pytest.mark.parametrize('mutation', ['_save_plan', 'append_event', 'receipt'])
def test_media_change_during_derive_rolls_back(creation, monkeypatch, mutation):
    source = Path(creation.sessions.ctx.assets.require('asset-safety')['path'])
    seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    target = creation.sessions if mutation != 'receipt' else None
    method = mutation if mutation != 'receipt' else None
    if mutation != 'receipt':
        original = getattr(target, method)
    else:
        original = creation.sessions.db.execute

    def changed(*args, **kwargs):
        if mutation == 'receipt':
            result = original(*args, **kwargs)
            if 'INSERT INTO agent_session_idempotency' in args[0]:
                changed_same_stat(source)
            return result
        result = original(*args, **kwargs)
        changed_same_stat(source)
        return result

    if mutation == 'receipt':
        monkeypatch.setattr(creation.sessions.db, 'execute', changed)
    else:
        monkeypatch.setattr(target, method, changed)
    before = database_snapshot(creation)
    with pytest.raises(SessionError) as error:
        derive_output_plan(creation.sessions, creation.sid, payload(prepared))
    assert error.value.code == 'E_OUTPUT_DERIVATION_STALE'
    assert database_snapshot(creation) == before


def test_validate_binding_allows_retime_and_rejects_new_source(creation):
    seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    plan = derive_output_plan(creation.sessions, creation.sid, payload(prepared))['plan']
    plan['shots'][0]['source_start_seconds'] += .1
    plan['shots'][0]['source_end_seconds'] += .1
    assert validate_binding(creation.sessions, creation.sid, plan) is None
    assert freeze_execution(creation.sessions, creation.sid, plan, ['asset-safety'])['asset-safety']['media']['sha256']
    plan['shots'][0]['asset_id'] = 'unfrozen-new-asset'
    with pytest.raises(SessionError):
        freeze_execution(creation.sessions, creation.sid, plan, ['unfrozen-new-asset'])


@pytest.mark.parametrize('owned', [False, True])
def test_prepare_is_read_only_for_owned_and_copy_reference(creation, owned):
    seed(creation, linked=not owned, owned=owned)
    before = database_snapshot(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    assert set(prepared['source_version']['protected_outputs']) == {'0', '1'}
    assert database_snapshot(creation) == before


@pytest.mark.parametrize('operation', ['derive', 'validate', 'freeze', 'replay'])
def test_every_parent_output_protected(creation, operation):
    seed(creation)
    sessions, sid = creation.sessions, creation.sid
    prepared = prepare_output_derivation(sessions, sid, 'parent-task', 1)
    request = payload(prepared)
    if operation != 'derive':
        plan = derive_output_plan(sessions, sid, request)['plan']
    changed_same_stat(creation.root / 'batch-first.mp4')
    before = database_snapshot(creation)
    with pytest.raises(SessionError) as error:
        if operation in ('derive', 'replay'):
            derive_output_plan(sessions, sid, request)
        elif operation == 'validate':
            validate_binding(sessions, sid, plan)
        else:
            freeze_execution(sessions, sid, plan, ['asset-safety'])
    assert error.value.code == 'E_OUTPUT_DERIVATION_STALE'
    assert database_snapshot(creation) == before


def test_preview_subset_returns_independent_original_bindings(creation):
    seed(creation)
    sessions, sid = creation.sessions, creation.sid
    second = creation.root / 'second-source.mp4'
    second.write_bytes(b'second source fixture')
    sessions.db.execute('INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,created_at) '
                       'VALUES(?,?,?,?,?,?,?,?,?)',
                       ('asset-second', str(second), second.name, 60, 1920, 1080, 30, 1, 'stamp'))
    sessions._store_manifest(sid, {'files': [sessions.ctx.assets.require(asset_id)
                                           for asset_id in ('asset-safety', 'asset-second')]})
    parent = sessions.ctx.manager.store.get('parent-task')
    parent['result']['outputs'][1]['plan'][1]['asset_id'] = 'asset-second'
    parent['result']['plan_snapshot'][1]['shots'][1]['asset_id'] = 'asset-second'
    sessions.ctx.manager.store.update('parent-task', result=parent['result'])
    prepared = prepare_output_derivation(sessions, sid, 'parent-task', 1)
    plan = derive_output_plan(sessions, sid, payload(prepared))['plan']
    frozen = freeze_execution(sessions, sid, plan, ['asset-safety'])
    original = plan['source']['output_derivation']['source_version']['source_assets']
    assert frozen == {'asset-safety': original['asset-safety']}
    frozen['asset-safety']['media']['sha256'] = '0' * 64
    assert original['asset-safety']['media']['sha256'] != '0' * 64
    for ids in ([], ['unknown'], ['asset-safety', 'unknown']):
        with pytest.raises(SessionError) as error:
            freeze_execution(sessions, sid, plan, ids)
        assert error.value.code == 'E_OUTPUT_DERIVATION_SOURCE'
    changed_same_stat(Path(sessions.ctx.assets.require('asset-safety')['path']))
    with pytest.raises(SessionError) as error:
        freeze_execution(sessions, sid, plan, ['asset-safety'])
    assert error.value.code == 'E_OUTPUT_DERIVATION_STALE'


def test_event_failure_rolls_back_plan_and_receipt(creation, monkeypatch):
    seed(creation)
    prepared = prepare_output_derivation(creation.sessions, creation.sid, 'parent-task', 1)
    before = database_snapshot(creation)

    def fail_event(*args, **kwargs):
        raise RuntimeError('event storage failed')

    monkeypatch.setattr(creation.sessions, 'append_event', fail_event)
    with pytest.raises(RuntimeError, match='event storage failed'):
        derive_output_plan(creation.sessions, creation.sid, payload(prepared))
    assert database_snapshot(creation) == before


def test_reordered_shots_preserve_original_proof(creation):
    seed(creation)
    sessions, sid = creation.sessions, creation.sid
    prepared = prepare_output_derivation(sessions, sid, 'parent-task', 1)
    plan = derive_output_plan(sessions, sid, payload(prepared))['plan']
    proof = deepcopy(plan['source']['output_derivation'])
    plan['shots'].reverse()
    for index, shot in enumerate(plan['shots']):
        shot.update(index=index, timeline_start_seconds=2.0 * index, timeline_end_seconds=2.0 * (index + 1))
    assert validate_binding(sessions, sid, plan) is None
    assert plan['source']['output_derivation'] == proof


@pytest.mark.parametrize('field,value', [('zoom', True), ('fade_in', .2), ('zoom_duration', 1),
                                       ('source_start_seconds', float('nan')),
                                       ('source_end_seconds', 80), ('timeline_end_seconds', 10)])
def test_invalid_edits_rejected(creation, field, value):
    seed(creation)
    sessions, sid = creation.sessions, creation.sid
    prepared = prepare_output_derivation(sessions, sid, 'parent-task', 1)
    plan = derive_output_plan(sessions, sid, payload(prepared))['plan']
    plan['shots'][0][field] = value
    with pytest.raises(SessionError):
        validate_binding(sessions, sid, plan)


def test_freeze_does_not_adopt_source_changed_after_validation(creation, monkeypatch):
    import jiuri.output_derivation as derivation

    seed(creation)
    sessions, sid = creation.sessions, creation.sid
    prepared = prepare_output_derivation(sessions, sid, 'parent-task', 1)
    plan = derive_output_plan(sessions, sid, payload(prepared))['plan']
    original = derivation._validate_binding

    def changed(*args):
        version = original(*args)
        changed_same_stat(Path(sessions.ctx.assets.require('asset-safety')['path']))
        return version

    monkeypatch.setattr(derivation, '_validate_binding', changed)
    with pytest.raises(SessionError) as error:
        freeze_execution(sessions, sid, plan, ['asset-safety'])
    assert error.value.code == 'E_OUTPUT_DERIVATION_STALE'


def test_replay_checks_guard_exit(creation, monkeypatch):
    import jiuri.output_derivation as derivation
    from contextlib import contextmanager

    seed(creation)
    sessions, sid = creation.sessions, creation.sid
    prepared = prepare_output_derivation(sessions, sid, 'parent-task', 1)
    request = payload(prepared)
    derive_output_plan(sessions, sid, request)
    original = derivation._verified_files
    calls = []

    @contextmanager
    def changed(*args):
        with original(*args):
            calls.append(True)
            yield
            if len(calls) == 2:
                changed_same_stat(creation.root / 'batch-first.mp4')

    monkeypatch.setattr(derivation, '_verified_files', changed)
    before = database_snapshot(creation)
    with pytest.raises(SessionError) as error:
        derive_output_plan(sessions, sid, request)
    assert error.value.code == 'E_OUTPUT_DERIVATION_STALE'
    assert database_snapshot(creation) == before
