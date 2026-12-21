"""Reference mapping scope, authorization, atomicity and render semantics."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.analysis import store
from jiuri.creation_flow import CreationFlowService
from jiuri.creation_reference_plan import CreationReferencePlanService
from jiuri.db import Database
from jiuri.engine.base import Ctx
from jiuri.engine.replicate import prepare, run_replicate
from jiuri.engine.ffmpeg import FFmpegRunner
from jiuri.project_copy_service import ProjectCopyService

from test_creation_brief import brief_env


@pytest.fixture
def reference(brief_env, tmp_path, monkeypatch):
    env = brief_env
    for asset_id, duration in [('reference', 4), ('source', 10)]:
        path = tmp_path / (asset_id + '.mp4')
        path.write_bytes(b'synthetic metadata fixture')
        env.db.execute('INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,video_codec,created_at) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (asset_id, str(path), path.name, duration, 256, 256, 15, 1, 'h264', 'stamp'))
    env.sessions._store_manifest(env.sid, {'files': [env.ctx.assets.get('reference'), env.ctx.assets.get('source')]})
    env.briefs.save(env.sid, {'workflow': 'replicate', 'objective': '复刻镜序和节奏',
                             'reference_asset_id': 'reference'}, 0, 'brief-reference')
    env.analysis_id = 'ana_123456789abc'
    env.snapshot = {'analysis_id': env.analysis_id, 'reference_asset_id': 'reference', 'state': 'succeeded',
                    'analysis': {'source': {'duration': 4}, 'shots': [
                        {'shot_id': 'shot-one', 'start': 0, 'end': 2},
                        {'shot_id': 'shot-two', 'start': 2, 'end': 4}]}}
    env.confirmation = {'analysis_id': env.analysis_id, 'confirmed_shot_ids': ['shot-one', 'shot-two'],
                        'adopted_shots': [
                            {'shot_id': 'shot-one', 'reference_start_seconds': 0, 'reference_end_seconds': 2},
                            {'shot_id': 'shot-two', 'reference_start_seconds': 2, 'reference_end_seconds': 4}]}
    env.ctx.analysis = SimpleNamespace(snapshot=lambda *args, **kwargs: deepcopy(env.snapshot))
    monkeypatch.setattr(store, 'read_confirmation', lambda identifier: deepcopy(env.confirmation))
    env.sessions.append_event(env.sid, '', 'tool_result', {'tool': 'analyze_reference', 'ok': True,
        'result': {'analysis': {key: value for key, value in env.snapshot.items() if key != 'analysis'}}})
    env.service = CreationReferencePlanService(env.sessions)
    env.body = {'analysis_id': env.analysis_id, 'reference_asset_id': 'reference', 'shots': [
        {'shot_id': 'shot-one', 'reference_start_seconds': 0, 'reference_end_seconds': 2,
         'source_asset_id': 'source', 'source_start_seconds': 1, 'source_end_seconds': 3},
        {'shot_id': 'shot-two', 'reference_start_seconds': 2, 'reference_end_seconds': 4,
         'source_asset_id': 'source', 'source_start_seconds': 5, 'source_end_seconds': 7}],
        'options': {'width': 256, 'height': 256, 'fps': 15, 'output_count': 1,
                    'target_duration_seconds': 15, 'golden_three_seconds': False,
                    'shuffle_shots': False, 'micro_zoom': False},
        'base_plan_revision': 0, 'brief_revision': 1, 'client_request_id': 'reference-plan-one',
        'replace_existing_plan': False}
    return env


def test_bridge_preserves_confirmed_mapping_and_existing_render_contract(reference):
    env = reference
    result = env.service.prepare(env.sid, env.body)
    assert result['ready']
    plan = result['plan']
    assert plan['mode'] == 'shots'
    assert env.service.validate_binding(env.sid, plan)
    assert plan['options']['target_duration_seconds'] == 4
    binding = plan['source']['reference_binding']
    assert binding['analysis_id'] == env.analysis_id
    assert binding['reference_asset_id'] == 'reference'
    assert binding['shots'] == env.body['shots']
    assert len(binding['confirmation_digest']) == 64
    assert plan['source']['creation_brief_binding'] == {
        'brief_id': env.briefs.get(env.sid)['brief_id'], 'revision': 1}
    assert next(step for step in CreationFlowService(env.sessions).snapshot(env.sid)['steps']
                if step['id'] == 'plan')['state'] == 'complete'
    request = env.sessions._task_request(env.sessions._row(env.sid), plan, 'render')
    assert request['type'] == 'replicate'
    assert [item['source_start_seconds'] for item in request['inputs']['shot_mapping']] == [1, 5]
    assert [item['reference_end_seconds'] for item in request['inputs']['shot_mapping']] == [2, 4]
    prepared, _ = prepare(SimpleNamespace(assets=env.ctx.assets), request)
    assert [item['duration'] for item in prepared] == [2, 2]
    preview = env.sessions._task_request(env.sessions._row(env.sid), plan, 'preview', 3)
    assert preview['inputs']['shot_mapping'][-1]['source_end_seconds'] == 6
    assert preview['inputs']['shot_mapping'][-1]['reference_end_seconds'] == 3
    assert not env.db.query('SELECT * FROM tasks')
    assert not env.db.query('SELECT * FROM agent_session_confirmations')


def test_idempotency_replays_before_busy_and_body_changes_conflict(reference):
    env = reference
    first = env.service.prepare(env.sid, env.body)
    env.sessions._active[env.sid] = 'busy'
    assert env.service.prepare(env.sid, deepcopy(env.body)) == first
    changed = deepcopy(env.body)
    changed['options']['fps'] = 30
    with pytest.raises(SessionError) as caught:
        env.service.prepare(env.sid, changed)
    assert caught.value.code == 'E_REFERENCE_PLAN_IDEMPOTENCY'
    assert len(env.db.query('SELECT * FROM agent_session_plans WHERE session_id=?', (env.sid,))) == 1


def test_explicit_replacement_and_cas(reference):
    env = reference
    env.service.prepare(env.sid, env.body)
    changed = {**env.body, 'client_request_id': 'replacement'}
    with pytest.raises(SessionError) as caught:
        env.service.prepare(env.sid, changed)
    assert caught.value.code == 'E_REFERENCE_PLAN_REVISION'
    changed['base_plan_revision'] = 1
    with pytest.raises(SessionError) as caught:
        env.service.prepare(env.sid, changed)
    assert caught.value.code == 'E_REFERENCE_PLAN_REPLACE'
    changed['replace_existing_plan'] = True
    assert env.service.prepare(env.sid, changed)['plan']['revision'] == 2


@pytest.mark.parametrize('mutation,code', [
    ('stale-brief', 'BRIEF'), ('workflow', 'BRIEF'), ('brief-reference', 'BRIEF'),
    ('analysis-reference', 'ANALYSIS'), ('analysis-running', 'ANALYSIS'),
    ('unconfirmed', 'CONFIRMATION'), ('duplicate-shot', 'CONFIRMATION'),
    ('unknown-shot', 'CONFIRMATION'), ('changed-reference-range', 'RANGE_CHANGED'),
    ('short-source', 'TIME_STRETCH_UNSUPPORTED'), ('long-source', 'TIME_STRETCH_UNSUPPORTED'),
    ('source-overflow', 'SOURCE_RANGE'), ('foreign-source', 'ASSET_SCOPE'),
    ('foreign-reference', 'ASSET_SCOPE'), ('multiple-outputs', 'OUTPUT_COUNT'),
    ('shuffle', 'OPTIONS'), ('transition', 'OPTIONS'), ('overlap', 'TIMELINE'),
])
def test_rejects_unsafe_or_unsupported_mapping_atomically(reference, mutation, code):
    env = reference
    if mutation == 'stale-brief':
        env.body['brief_revision'] = 2
    elif mutation in ('workflow', 'brief-reference'):
        content = env.briefs.get(env.sid)['content']
        content['workflow' if mutation == 'workflow' else 'reference_asset_id'] = 'mix' if mutation == 'workflow' else 'source'
        env.briefs.save(env.sid, content, 1, 'changed-brief')
        env.body['brief_revision'] = 2
    elif mutation == 'analysis-reference':
        env.snapshot['reference_asset_id'] = 'foreign'
    elif mutation == 'analysis-running':
        env.snapshot['state'] = 'running'
    elif mutation == 'unconfirmed':
        env.confirmation['confirmed_shot_ids'].pop()
        env.confirmation['adopted_shots'].pop()
    elif mutation == 'missing-shot':
        env.body['shots'].pop()
    elif mutation == 'duplicate-shot':
        env.body['shots'][1] = deepcopy(env.body['shots'][0])
    elif mutation == 'unknown-shot':
        env.body['shots'][1]['shot_id'] = 'unknown'
    elif mutation == 'changed-reference-range':
        env.body['shots'][1]['reference_end_seconds'] = 3.5
    elif mutation in ('short-source', 'long-source'):
        env.body['shots'][0]['source_end_seconds'] = 2 if mutation == 'short-source' else 4
    elif mutation == 'source-overflow':
        env.body['shots'][0].update(source_start_seconds=9, source_end_seconds=11)
    elif mutation == 'foreign-source':
        env.body['shots'][0]['source_asset_id'] = 'foreign'
    elif mutation == 'foreign-reference':
        env.sessions._store_manifest(env.sid, {'files': [env.ctx.assets.get('source')]})
    elif mutation == 'multiple-outputs':
        env.body['options']['output_count'] = 2
    elif mutation == 'shuffle':
        env.body['options']['shuffle_shots'] = True
    elif mutation == 'transition':
        env.body['options']['transition_seconds'] = 0.2
    else:
        env.confirmation['adopted_shots'][1].update(reference_start_seconds=1.5)
        env.body['shots'][1].update(reference_start_seconds=1.5, source_end_seconds=7.5)
    seq = env.sessions.latest_seq(env.sid)
    with pytest.raises(SessionError) as caught:
        env.service.prepare(env.sid, env.body)
    assert caught.value.code == 'E_REFERENCE_PLAN_' + code
    assert env.sessions.current_plan(env.sid) is None
    assert env.sessions.latest_seq(env.sid) == seq
    assert not env.db.query("SELECT * FROM agent_session_idempotency WHERE key LIKE 'reference-plan:%'")


@pytest.mark.parametrize('field,value', [('base_plan_revision', True), ('brief_revision', 1.0),
    ('replace_existing_plan', 'true'), ('client_request_id', 'a b'), ('analysis_id', '../outside')])
def test_request_schema_rejects_coercion(reference, field, value):
    reference.body[field] = value
    with pytest.raises(SessionError) as caught:
        reference.service.prepare(reference.sid, reference.body)
    assert caught.value.status == 422


@pytest.mark.parametrize('value', [True, '1', float('nan'), float('inf')])
def test_shot_numeric_values_are_strict_and_finite(reference, value):
    reference.body['shots'][0]['source_start_seconds'] = value
    with pytest.raises(SessionError) as caught:
        reference.service.prepare(reference.sid, reference.body)
    assert caught.value.status == 422


def test_cross_session_analysis_is_rejected_even_with_shared_reference(reference, tmp_path):
    env = reference
    other = env.sessions.create_session('agent', output_dir=str(tmp_path / 'other'))['session']['session_id']
    env.sessions._store_manifest(other, {'files': [env.ctx.assets.get('reference'), env.ctx.assets.get('source')]})
    env.briefs.save(other, env.briefs.get(env.sid)['content'], 0, 'other-brief')
    with pytest.raises(SessionError) as caught:
        env.service.prepare(other, env.body)
    assert caught.value.code == 'E_REFERENCE_PLAN_SCOPE'
    assert env.sessions.current_plan(other) is None


@pytest.mark.parametrize('state', ['pending', 'unknown'])
def test_unknown_creation_receipt_blocks_save_copy_delete_and_reference_plan(reference, state):
    env = reference
    env.db.execute('INSERT INTO agent_session_idempotency VALUES(?,?,?,?,?)',
                   (env.sid, 'creation:interrupted', 'digest', json.dumps({'state': state}), 'stamp'))
    operations = [lambda: env.briefs.save(env.sid, {}, 1, 'blocked-save'),
                  lambda: env.projects.delete(env.sid, 1, 'blocked-delete'),
                  lambda: env.service.prepare(env.sid, env.body)]
    copier = ProjectCopyService(env.ctx)
    operations.append(lambda: copier.copy(env.sid, {'base_revision': 1, 'source_version': copier.version(env.sid),
                                                   'client_request_id': 'blocked-copy'}))
    for operation in operations:
        with pytest.raises(SessionError) as caught:
            operation()
        assert caught.value.status == 409
    assert env.briefs.get(env.sid)['revision'] == 1
    assert env.sessions.current_plan(env.sid) is None


@pytest.mark.parametrize('kind', ['active', 'confirmation', 'intent', 'archived', 'task'])
def test_busy_gates(reference, kind):
    env = reference
    if kind == 'active':
        env.sessions._active[env.sid] = 'other-run'
    elif kind == 'archived':
        env.db.execute('UPDATE project_space_index SET archived=1 WHERE session_id=?', (env.sid,))
    elif kind == 'confirmation':
        env.db.execute('INSERT INTO agent_session_confirmations(session_id,confirmation_id,action,args,digest,state,created_at) '
                       'VALUES(?,?,?,?,?,?,?)', (env.sid, 'pending-confirm', 'start_render', '{}', '', 'pending', 'stamp'))
    elif kind == 'intent':
        env.db.execute('INSERT INTO agent_submission_intents(session_id,client_request_id,state,created_at,updated_at) '
                       'VALUES(?,?,?,?,?)', (env.sid, 'unknown-submit', 'unknown', 'stamp', 'stamp'))
    else:
        env.db.execute('INSERT INTO tasks(task_id,type,state,request,created_at) VALUES(?,?,?,?,?)',
                       ('running-task', 'replicate', 'running', '{}', 'stamp'))
        env.db.execute('UPDATE agent_sessions SET task_binding=? WHERE session_id=?',
                       (json.dumps({'system': 'v2', 'task_id': 'running-task'}), env.sid))
    with pytest.raises(SessionError) as caught:
        env.service.prepare(env.sid, env.body)
    assert caught.value.status == 409


def test_confirmed_partial_analysis_is_accepted(reference):
    reference.snapshot['state'] = 'partial'
    assert reference.service.prepare(reference.sid, reference.body)['ready']


def test_selected_confirmed_ranges_with_gaps_are_concatenated(reference):
    env = reference
    env.body['shots'] = [env.body['shots'][1]]
    env.confirmation['confirmed_shot_ids'] = ['shot-two']
    env.confirmation['adopted_shots'] = [env.confirmation['adopted_shots'][1]]
    plan = env.service.prepare(env.sid, env.body)['plan']
    assert plan['options']['target_duration_seconds'] == 2
    assert plan['shots'][0]['timeline_start_seconds'] == 0
    assert plan['shots'][0]['timeline_end_seconds'] == 2
    assert plan['source']['reference_binding']['shots'][0]['reference_start_seconds'] == 2
    request = env.sessions._task_request(env.sessions._row(env.sid), plan, 'render')
    assert request['inputs']['reference_asset_id'] == 'reference'
    assert request['inputs']['shot_mapping'][0]['shot_id'] == 'shot-two'
    assert request['inputs']['shot_mapping'][0]['reference_start_seconds'] == 2


@pytest.mark.parametrize('delta', [-0.05, 0.05])
def test_source_duration_tolerance_preserves_actual_source_timeline(reference, delta):
    env = reference
    env.body['shots'][0]['source_end_seconds'] += delta
    plan = env.service.prepare(env.sid, env.body)['plan']
    assert plan['options']['target_duration_seconds'] == pytest.approx(4 + delta)
    assert plan['shots'][1]['timeline_start_seconds'] == pytest.approx(2 + delta)
    assert plan['source']['reference_binding']['shots'] == env.body['shots']


def test_analysis_change_during_validation_aborts(reference, monkeypatch):
    env = reference
    original = env.sessions.validate_plan

    def mutate_confirmation(*args, **kwargs):
        result = original(*args, **kwargs)
        env.confirmation['confirmed_shot_ids'].pop()
        return result

    monkeypatch.setattr(env.sessions, 'validate_plan', mutate_confirmation)
    with pytest.raises(SessionError) as caught:
        env.service.prepare(env.sid, env.body)
    assert caught.value.code == 'E_REFERENCE_PLAN_ANALYSIS_CHANGED'
    assert env.sessions.current_plan(env.sid) is None


@pytest.mark.parametrize('mutation', ['shot', 'option', 'mapping', 'confirmation', 'analysis', 'brief', 'scope'])
def test_validate_binding_rejects_modified_proof_or_authority(reference, mutation):
    env = reference
    plan = env.service.prepare(env.sid, env.body)['plan']
    if mutation == 'shot':
        plan['shots'][0]['source_start_seconds'] = 0
    elif mutation == 'option':
        plan['options']['fps'] = 30
    elif mutation == 'mapping':
        plan['source']['reference_binding']['shots'][0]['shot_id'] = 'changed'
    elif mutation == 'confirmation':
        env.confirmation['confirmed_shot_ids'].pop()
    elif mutation == 'analysis':
        env.snapshot['analysis']['shots'][0]['end'] = 1
    elif mutation == 'brief':
        content = env.briefs.get(env.sid)['content']
        content['objective'] = '新的目标'
        env.briefs.save(env.sid, content, 1, 'brief-update')
    else:
        plan['source']['reference_binding']['session_id'] = 'source-session'
    with pytest.raises(SessionError):
        env.service.validate_binding(env.sid, plan)


def test_validate_binding_requires_new_session_analysis_ownership(reference, monkeypatch):
    env = reference
    plan = env.service.prepare(env.sid, env.body)['plan']
    env.db.execute("DELETE FROM agent_session_events WHERE session_id=? AND event_type='tool_result'", (env.sid,))
    with pytest.raises(SessionError) as caught:
        env.service.validate_binding(env.sid, plan)
    assert caught.value.code == 'E_REFERENCE_PLAN_SCOPE'


def test_binding_validation_inside_transaction_does_not_take_session_lock(reference):
    env = reference
    plan = env.service.prepare(env.sid, env.body)['plan']
    reached_database, completed = threading.Event(), threading.Event()
    failures = []

    def validate():
        try:
            with env.db.transaction():
                reached_database.set()
                env.service.validate_binding(env.sid, plan)
        except BaseException as exc:
            failures.append(exc)
        finally:
            completed.set()

    with env.sessions._lock:
        worker = threading.Thread(target=validate, daemon=True)
        worker.start()
        reached = reached_database.wait(2)
        finished = completed.wait(2) if reached else False
    worker.join(3)
    assert reached and finished
    assert not worker.is_alive()
    assert not failures


def test_save_event_failure_rolls_back_plan_session_and_receipt(reference, monkeypatch):
    env = reference
    original = env.sessions.append_event
    before = dict(env.db.query_one('SELECT * FROM agent_sessions WHERE session_id=?', (env.sid,)))

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('reference-event-failure')

    monkeypatch.setattr(env.sessions, 'append_event', fail)
    with pytest.raises(RuntimeError, match='reference-event-failure'):
        env.service.prepare(env.sid, env.body)
    assert env.sessions.current_plan(env.sid) is None
    assert dict(env.db.query_one('SELECT * FROM agent_sessions WHERE session_id=?', (env.sid,))) == before
    assert not env.db.query("SELECT * FROM agent_session_idempotency WHERE key LIKE 'reference-plan:%'")


@pytest.mark.parametrize('same_key', [True, False])
def test_concurrent_reference_save_is_idempotent_or_cas_conflict(reference, same_key):
    env = reference

    def save(index):
        body = deepcopy(env.body)
        if not same_key:
            body['client_request_id'] += str(index)
        try:
            return env.service.prepare(env.sid, body)
        except SessionError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(save, [1, 2]))
    if same_key:
        assert results[0] == results[1]
    else:
        assert sum(isinstance(result, dict) for result in results) == 1
        assert 'E_REFERENCE_PLAN_REVISION' in results
    assert len(env.db.query('SELECT * FROM agent_session_plans WHERE session_id=?', (env.sid,))) == 1


def test_replay_survives_restart(reference):
    env = reference
    first = env.service.prepare(env.sid, env.body)
    second_db = Database(env.db.path)
    try:
        ctx = SimpleNamespace(db=second_db, settings=env.ctx.settings)
        restarted = AgentSessionService(ctx)
        assert CreationReferencePlanService(restarted).prepare(env.sid, env.body) == first
    finally:
        second_db.close()


def test_route_returns_persisted_plan(reference):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from jiuri.agent_session_api import create_agent_session_router

    env = reference
    app = FastAPI()
    app.include_router(create_agent_session_router(env.ctx))
    with TestClient(app) as client:
        response = client.post(f'/api/v1/agent/sessions/{env.sid}/creation/reference-plan', json=env.body)
        assert response.status_code == 200, response.text
        assert response.json()['plan']['source']['reference_binding']['analysis_id'] == env.analysis_id
        assert client.post(f'/api/v1/agent/sessions/{env.sid}/creation/reference-plan', json=env.body).json() == response.json()


def test_continue_preview_confirmation_approval_submits_reference_proof(reference, monkeypatch):
    from jiuri.tasks.store import TaskStore

    env = reference
    env.service.prepare(env.sid, env.body)
    flow = CreationFlowService(env.sessions)
    current = flow.snapshot(env.sid)
    response = flow.continue_flow(env.sid, current['source_version'], 'reference-preview')
    confirmation = response['result']['result']['confirmation']
    assert response['flow']['state'] == 'waiting_confirmation'
    assert confirmation['action'] == 'render_preview'
    submitted = []
    task_store = TaskStore(env.db)

    def create(request):
        submitted.append(deepcopy(request))
        task = {'task_id': 'reference-preview-task', 'client_request_id': request['client_request_id'],
                'type': request['type'], 'state': 'queued', 'request': request, 'created_at': 'stamp'}
        task_store.create(task)
        return task, True

    env.ctx.manager = SimpleNamespace(store=task_store, create=create,
                                      find_by_client_request=task_store.get_by_client_request)
    monkeypatch.setattr(env.sessions, '_watch_task', lambda *args: None)
    result = env.sessions.confirm(env.sid, confirmation['confirmation_id'], 'approve',
                                  confirmation['digest'], origin='ui')
    assert result['state'] == 'approved'
    assert len(submitted) == 1
    request = submitted[0]
    assert request['type'] == 'replicate'
    assert request['inputs']['reference_asset_id'] == 'reference'
    assert request['inputs']['shot_mapping'] == env.body['shots']
    frozen = env.db.query_one('SELECT request_body FROM agent_session_confirmations '
                              'WHERE session_id=? AND confirmation_id=?', (env.sid, confirmation['confirmation_id']))
    assert json.loads(frozen['request_body']) == request
    assert task_store.get('reference-preview-task')['request'] == request


def test_generic_saved_plan_cannot_execute_replicate_workflow(reference):
    env = reference
    plan = env.sessions.build_plan(env.sid, 'shots', {'target_duration_seconds': 4})
    assert 'reference_binding' not in plan['source']
    assert env.sessions.validate_plan(env.sid, plan)['ok'] is False
    for kind in ('preview', 'render'):
        with pytest.raises(SessionError) as caught:
            env.sessions._task_request(env.sessions._row(env.sid), plan, kind, 3 if kind == 'preview' else None)
        assert caught.value.code == 'E_REFERENCE_PLAN_BINDING_REQUIRED'
    assert not env.db.query('SELECT * FROM tasks')


def test_manual_edit_cannot_reuse_reference_binding_for_execution(reference):
    env = reference
    plan = env.service.prepare(env.sid, env.body)['plan']
    changed = deepcopy(plan)
    changed['shots'][0]['source_start_seconds'] = 0.5
    changed['shots'][0]['source_end_seconds'] = 2.5
    changed = env.sessions._save_plan(env.sid, changed, '人工调整源区间', 'manual')
    assert env.sessions.validate_plan(env.sid, changed)['ok'] is False
    with pytest.raises(SessionError) as caught:
        env.sessions._task_request(env.sessions._row(env.sid), changed, 'render')
    assert caught.value.code == 'E_REFERENCE_PLAN_BINDING_CHANGED'


def test_real_replicate_render_retains_reference_duration(reference, tmp_path):
    from conftest import make_clip

    env = reference
    make_clip(tmp_path / 'reference.mp4', 4, '256x256', fps=15)
    make_clip(tmp_path / 'source.mp4', 8, '256x256', fps=15)
    plan = env.service.prepare(env.sid, env.body)['plan']
    request = env.sessions._task_request(env.sessions._row(env.sid), plan, 'render')
    context = Ctx(task_id='reference-real-render', runner=FFmpegRunner(), assets=env.ctx.assets,
                  emit=lambda *args: None, log=lambda *args: None, work_dir=tmp_path / 'work')
    result = run_replicate(context, request)
    assert len(result['output_files']) == 1
    info = context.runner.probe(result['output_files'][0])
    assert abs(info.duration - 4) < 0.15
    assert (info.width, info.height) == (256, 256)
