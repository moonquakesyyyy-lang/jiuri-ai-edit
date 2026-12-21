"""Creation brief validation, revision and transaction contracts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.creation_brief import CreationBriefContent, CreationBriefService
from jiuri.db import Database
from jiuri.project_space_service import ProjectSpaceService


@pytest.fixture
def brief_env(tmp_path):
    db = Database(tmp_path / 'brief.sqlite')
    settings = Settings(tmp_path / 'settings.json')
    ctx = SimpleNamespace(db=db, settings=settings, assets=AssetStore(db, settings))
    sessions = AgentSessionService(ctx)
    ctx.agent_sessions = sessions
    sid = sessions.create_session('agent', output_dir=str(tmp_path / 'outputs'))['session']['session_id']
    env = SimpleNamespace(db=db, ctx=ctx, sessions=sessions, sid=sid,
                          briefs=CreationBriefService(sessions), projects=ProjectSpaceService(ctx))
    try:
        yield env
    finally:
        db.close()


def test_empty_document_is_read_only_and_has_complete_defaults(brief_env):
    env = brief_env
    before = env.db._conn.total_changes
    document = env.briefs.get(env.sid)
    assert document == {'session_id': env.sid, 'brief_id': '', 'revision': 0,
                        'content': CreationBriefContent().model_dump(), 'created_at': '', 'updated_at': ''}
    assert document['content']['workflow'] == 'mix'
    assert document['content']['output_count'] is None
    assert document['content']['target_duration_seconds'] is None
    assert env.db._conn.total_changes == before
    assert env.briefs.get(env.sid, 0) == document


def test_revisions_are_immutable_and_sessions_are_independent(brief_env, tmp_path):
    env = brief_env
    other = env.sessions.create_session('agent', output_dir=str(tmp_path))['session']['session_id']
    first = env.briefs.save(env.sid, {'objective': '绘本推广', 'product_facts': '保留原文'}, 0, 'save-first')
    second = env.briefs.save(env.sid, {'objective': '竖屏复刻', 'workflow': 'replicate'}, 1, 'save-second')
    separate = env.briefs.save(other, {'objective': '独立项目'}, 0, 'save-first')
    assert first['revision'] == 1
    assert second['revision'] == 2
    assert first['brief_id'] == second['brief_id'] != separate['brief_id']
    assert second['created_at'] == first['created_at']
    assert env.briefs.get(env.sid, 1) == first
    assert env.briefs.get(env.sid) == second
    assert env.briefs.get(other) == separate
    first['content']['product_facts'] = '前端本地改动'
    assert env.briefs.get(env.sid, 1)['content']['product_facts'] == '保留原文'
    assert env.briefs.get(env.sid, 0)['revision'] == 0


@pytest.mark.parametrize('content', [
    [], None, 'text', {'extra': 'value'}, {'schema_version': True}, {'schema_version': 1.0},
    {'schema_version': 2}, {'workflow': 'other'}, {'workflow': None}, {'title': 3},
    {'title': '字' * 121}, {'objective': '字' * 2001}, {'audience': '字' * 501},
    {'product_facts': '字' * 4001}, {'style': '字' * 1001}, {'constraints': '字' * 4001},
    {'output_count': True}, {'output_count': 1.0}, {'output_count': '1'},
    {'output_count': 0}, {'output_count': 21}, {'target_duration_seconds': True},
    {'target_duration_seconds': '30'}, {'target_duration_seconds': float('nan')},
    {'target_duration_seconds': float('inf')}, {'target_duration_seconds': float('-inf')},
    {'target_duration_seconds': 0}, {'target_duration_seconds': 900.1},
    {'aspect_ratio': '2:1'}, {'reference_asset_id': None}, {'reference_asset_id': 'a' * 129},
])
def test_invalid_content_is_rejected_atomically(brief_env, content):
    env = brief_env
    seq = env.sessions.latest_seq(env.sid)
    with pytest.raises(SessionError) as caught:
        env.briefs.save(env.sid, content, 0, 'invalid')
    assert caught.value.status == 422
    assert env.briefs.get(env.sid)['revision'] == 0
    assert env.sessions.latest_seq(env.sid) == seq


@pytest.mark.parametrize('duration,count', [(0.1, 1), (900, 20), (30, None), (None, 1)])
def test_numeric_boundaries(brief_env, duration, count):
    env = brief_env
    saved = env.briefs.save(env.sid, {'target_duration_seconds': duration, 'output_count': count}, 0, 'bounds')
    assert saved['content']['target_duration_seconds'] == duration
    assert saved['content']['output_count'] == count


@pytest.mark.parametrize('revision', [True, -1, 1.0, '1', 2**53])
def test_revision_validation(brief_env, revision):
    env = brief_env
    with pytest.raises(SessionError) as caught:
        env.briefs.get(env.sid, revision)
    assert caught.value.status == 400
    with pytest.raises(SessionError) as caught:
        env.briefs.save(env.sid, {}, revision, 'bad-revision')
    assert caught.value.status == 400


@pytest.mark.parametrize('request_id', ['', 'a b', 'a\n', 'a' * 129, None, 1])
def test_request_id_validation(brief_env, request_id):
    with pytest.raises(SessionError) as caught:
        brief_env.briefs.save(brief_env.sid, {}, 0, request_id)
    assert caught.value.status == 400


def test_unknown_session_and_revision(brief_env):
    env = brief_env
    for operation in (lambda: env.briefs.get('missing'), lambda: env.briefs.get(env.sid, 1),
                      lambda: env.briefs.save('missing', {}, 0, 'missing')):
        with pytest.raises(SessionError) as caught:
            operation()
        assert caught.value.status == 404


def test_cas_and_idempotency_survive_later_edits_and_busy_state(brief_env):
    env = brief_env
    first = env.briefs.save(env.sid, {'title': '第一版'}, 0, 'same-request')
    second = env.briefs.save(env.sid, {'title': '第二版'}, 1, 'second-request')
    with pytest.raises(SessionError) as caught:
        env.briefs.save(env.sid, {}, 0, 'stale')
    assert caught.value.code == 'E_CREATION_BRIEF_REVISION_CONFLICT'
    env.sessions._active[env.sid] = 'run-busy'
    assert env.briefs.save(env.sid, {'title': '第一版'}, 0, 'same-request') == first
    with pytest.raises(SessionError) as caught:
        env.briefs.save(env.sid, {'title': '变化参数'}, 0, 'same-request')
    assert caught.value.code == 'E_CREATION_BRIEF_IDEMPOTENCY'
    assert env.briefs.get(env.sid) == second


def test_concurrent_saves_allow_one_cas_winner(brief_env):
    env = brief_env

    def save(index):
        try:
            return env.briefs.save(env.sid, {'title': str(index)}, 0, f'concurrent-{index}')
        except SessionError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(save, [1, 2]))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert 'E_CREATION_BRIEF_REVISION_CONFLICT' in results
    assert env.briefs.get(env.sid)['revision'] == 1


@pytest.mark.parametrize('operation', ['get', 'validate_plan', 'save_plan'])
def test_db_transaction_brief_reads_do_not_acquire_session_lock(brief_env, operation):
    env = brief_env
    env.briefs.save(env.sid, {'objective': '并发锁序检查'}, 0, 'lock-order')
    started, completed = threading.Event(), threading.Event()
    failures = []

    def read_in_transaction():
        try:
            with env.db.transaction():
                started.set()
                if operation == 'get':
                    env.briefs.get(env.sid)
                elif operation == 'validate_plan':
                    env.sessions.validate_plan(env.sid, {'shots': [], 'options': {}, 'source': {}})
                else:
                    env.sessions._save_plan(env.sid, {'shots': [], 'options': {}, 'source': {}}, '', 'rules')
        except BaseException as exc:
            failures.append(exc)
        finally:
            completed.set()

    with env.sessions._lock:
        worker = threading.Thread(target=read_in_transaction, daemon=True)
        worker.start()
        reached_database = started.wait(2)
        finished_while_session_locked = completed.wait(2) if reached_database else False
    worker.join(3)
    assert reached_database
    assert finished_while_session_locked, 'DB transaction attempted to acquire session lock'
    assert not worker.is_alive()
    assert not failures


def test_event_failure_rolls_back_head_revision_and_session_timestamp(brief_env, monkeypatch):
    env = brief_env
    first = env.briefs.save(env.sid, {'objective': '原需求'}, 0, 'before')
    before = dict(env.db.query_one('SELECT * FROM agent_sessions WHERE session_id=?', (env.sid,)))
    seq = env.sessions.latest_seq(env.sid)
    original = env.sessions.append_event

    def failing_event(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('event-write-failure')

    monkeypatch.setattr(env.sessions, 'append_event', failing_event)
    with pytest.raises(RuntimeError, match='event-write-failure'):
        env.briefs.save(env.sid, {'objective': '修改需求'}, 1, 'after')
    assert env.briefs.get(env.sid) == first
    assert dict(env.db.query_one('SELECT * FROM agent_sessions WHERE session_id=?', (env.sid,))) == before
    assert env.sessions.latest_seq(env.sid) == seq
    assert env.db.query_one('SELECT COUNT(*) AS count FROM agent_session_brief_revisions')['count'] == 1
    monkeypatch.setattr(env.sessions, 'append_event', original)
    assert env.briefs.save(env.sid, {}, 1, 'after')['revision'] == 2


def test_first_save_failure_rolls_back_both_tables(brief_env, monkeypatch):
    env = brief_env

    def fail(*args, **kwargs):
        raise RuntimeError('first-event-failure')

    monkeypatch.setattr(env.sessions, 'append_event', fail)
    with pytest.raises(RuntimeError, match='first-event-failure'):
        env.briefs.save(env.sid, {}, 0, 'first-failure')
    for table in ('agent_session_brief_heads', 'agent_session_brief_revisions'):
        assert env.db.query_one(f'SELECT COUNT(*) AS count FROM {table}')['count'] == 0


def test_event_contains_only_identifiers_and_ui_returns_original_content(brief_env):
    env = brief_env
    sensitive = '私有商品事实 / local-path / key-value'
    saved = env.briefs.save(env.sid, {'product_facts': sensitive}, 0, 'private')
    assert saved['content']['product_facts'] == sensitive
    row = env.db.query_one("SELECT payload FROM agent_session_events WHERE session_id=? "
                           "AND event_type='creation_brief_updated'", (env.sid,))
    assert json.loads(row['payload']) == {'brief_id': saved['brief_id'], 'revision': 1}


def test_reference_scope_and_historical_documents(brief_env):
    env = brief_env
    with pytest.raises(SessionError) as caught:
        env.briefs.save(env.sid, {'reference_asset_id': 'other-session-asset'}, 0, 'wrong-reference')
    assert caught.value.code == 'E_CREATION_BRIEF_ASSET_SCOPE'
    env.db.execute('UPDATE agent_sessions SET asset_manifest=? WHERE session_id=?',
                   (json.dumps({'assets': [{'asset_id': 'reference-local'}]}), env.sid))
    first = env.briefs.save(env.sid, {'reference_asset_id': 'reference-local'}, 0, 'reference')
    env.db.execute('UPDATE agent_sessions SET asset_manifest=? WHERE session_id=?',
                   (json.dumps({'assets': []}), env.sid))
    second = env.briefs.save(env.sid, {}, 1, 'clear-reference')
    assert env.briefs.get(env.sid, 1) == first
    assert env.briefs.get(env.sid) == second
    assert env.briefs.save(env.sid, {'reference_asset_id': 'reference-local'}, 0, 'reference') == first


@pytest.mark.parametrize('busy_kind', [
    'archived', 'active', 'confirmation-pending', 'confirmation-submitting', 'confirmation-unknown',
    'intent-pending', 'intent-unknown', 'subtitle-unknown', 'subtitle-submitting', 'creation-pending', 'creation-unknown',
    'story-submitting', 'story-unknown', 'story-queued', 'story-running',
    'speech-submitting', 'speech-unknown', 'speech-queued', 'speech-running',
    'semantic-pending_confirmation', 'semantic-running', 'task-queued', 'task-running', 'task-cancelling',
])
def test_busy_and_archived_projects_reject_new_saves(brief_env, busy_kind):
    env = brief_env
    sid = env.sid
    stamp = '2026-11-15T12:00:00+08:00'
    if busy_kind == 'archived':
        env.db.execute('UPDATE project_space_index SET archived=1 WHERE session_id=?', (sid,))
    elif busy_kind == 'active':
        env.sessions._active[sid] = 'run-active'
    else:
        kind, state = busy_kind.split('-', 1)
        if kind == 'confirmation':
            env.db.execute('INSERT INTO agent_session_confirmations(session_id,confirmation_id,action,args,'
                           'digest,state,created_at) VALUES(?,?,?,?,?,?,?)', (sid, 'confirm', 'start_render', '{}', '', state, stamp))
        elif kind == 'intent':
            env.db.execute('INSERT INTO agent_submission_intents(session_id,client_request_id,state,created_at,updated_at) '
                           'VALUES(?,?,?,?,?)', (sid, 'submit', state, stamp, stamp))
        elif kind in ('subtitle', 'creation'):
            env.db.execute('INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) '
                           'VALUES(?,?,?,?,?)', (sid, kind + ':request', '', json.dumps({'state': state}), stamp))
        elif kind in ('story', 'speech'):
            env.db.execute(f'INSERT INTO agent_{kind}_generations(generation_id,session_id,prepare_request_id,'
                           'prepare_digest,status,record_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                           ('generation', sid, 'prepare', '', state, '{}', stamp, stamp))
        elif kind == 'semantic':
            env.db.execute('INSERT INTO agent_precut_semantic_reviews(review_id,session_id,client_request_id,'
                           'request_digest,state,record_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                           ('review', sid, 'prepare', '', state, '{}', stamp, stamp))
        else:
            env.db.execute('INSERT INTO tasks(task_id,type,state,request,created_at) VALUES(?,?,?,?,?)',
                           ('task-live', 'mix', state, '{}', stamp))
            env.db.execute('UPDATE agent_sessions SET task_binding=? WHERE session_id=?',
                           (json.dumps({'system': 'v2', 'task_id': 'task-live'}), sid))
    with pytest.raises(SessionError) as caught:
        env.briefs.save(sid, {}, 0, 'busy-save')
    assert caught.value.status == 409
    assert env.briefs.get(sid)['revision'] == 0
