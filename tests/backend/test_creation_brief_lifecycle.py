"""Creation brief restart, migration, copy and delete integration."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.config import Settings
from jiuri.creation_brief import CreationBriefService
from jiuri.db import DB_SCHEMA_VERSION, Database
from jiuri.project_copy_service import ProjectCopyService
from jiuri.project_space_service import ProjectSpaceService

from test_creation_brief import brief_env


def test_restart_preserves_revision_history_and_idempotency(brief_env):
    env = brief_env
    first = env.briefs.save(env.sid, {'objective': '长期需求'}, 0, 'first-save')
    second = env.briefs.save(env.sid, {'objective': '用户确认的修改'}, 1, 'second-save')
    db_path = env.db.path
    env.db.close()
    env.db = Database(db_path)
    env.ctx.db = env.db
    env.sessions = AgentSessionService(env.ctx)
    env.ctx.agent_sessions = env.sessions
    env.briefs = CreationBriefService(env.sessions)
    try:
        assert env.briefs.get(env.sid) == second
        assert env.briefs.get(env.sid, 1) == first
        assert env.briefs.save(env.sid, {'objective': '长期需求'}, 0, 'first-save') == first
    finally:
        env.db.close()


def test_schema17_migrates_without_rewriting_existing_session(tmp_path):
    path = tmp_path / 'schema17.sqlite'
    legacy = sqlite3.connect(path)
    legacy.executescript("""
        CREATE TABLE schema_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        INSERT INTO schema_meta VALUES('schema_version','17');
        CREATE TABLE agent_sessions (
            session_id TEXT PRIMARY KEY,workspace TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'idle',
            material_root TEXT NOT NULL DEFAULT '',output_dir TEXT NOT NULL DEFAULT '',
            task_binding TEXT NOT NULL DEFAULT '',plan_id TEXT NOT NULL DEFAULT '',plan_revision INTEGER NOT NULL DEFAULT 0,
            asset_manifest TEXT NOT NULL DEFAULT '',asset_manifest_revision INTEGER NOT NULL DEFAULT 0,
            operation_ref TEXT NOT NULL DEFAULT '',last_run_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        INSERT INTO agent_sessions(session_id,workspace,created_at,updated_at)
            VALUES('old-session','agent','original-created','original-updated');
        CREATE TABLE project_space_index (
            session_id TEXT PRIMARY KEY,title TEXT NOT NULL DEFAULT '',archived INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        INSERT INTO project_space_index(session_id,created_at,updated_at)
            VALUES('old-session','original-created','original-updated');
    """)
    before = legacy.execute('SELECT * FROM agent_sessions').fetchall()
    legacy.close()
    db = Database(path)
    try:
        assert [tuple(row) for row in db.query('SELECT * FROM agent_sessions')] == before
        assert db.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")['value'] == str(DB_SCHEMA_VERSION)
        ctx = SimpleNamespace(db=db, settings=Settings(tmp_path / 'settings.json'))
        ctx.agent_sessions = AgentSessionService(ctx)
        service = CreationBriefService(ctx.agent_sessions)
        assert service.get('old-session')['revision'] == 0
        saved = service.save('old-session', {'title': '迁移后的档案'}, 0, 'old-save')
        assert saved['revision'] == 1
    finally:
        db.close()


def test_project_detail_reads_brief_without_session_recovery_writes(brief_env, monkeypatch):
    env = brief_env
    saved = env.briefs.save(env.sid, {'title': '作品档案'}, 0, 'detail')

    def unexpected(*args, **kwargs):
        raise AssertionError('get_session recovery invoked')

    monkeypatch.setattr(env.sessions, 'get_session', unexpected)
    before = env.db._conn.total_changes
    detail = env.projects.detail(env.sid)
    assert detail['snapshot']['creation_brief'] == saved
    assert env.db._conn.total_changes == before


def test_schema18_migration_aborts_tables_and_version_together(tmp_path):
    path = tmp_path / 'migration-rollback.sqlite'
    db = Database(path)
    db.execute('DROP TABLE agent_session_brief_heads')
    db.execute('DROP TABLE agent_session_brief_revisions')
    db.execute("UPDATE schema_meta SET value='17' WHERE key='schema_version'")
    db.execute("CREATE TRIGGER abort_schema18 BEFORE INSERT ON schema_meta "
               f"WHEN NEW.key='schema_version' AND NEW.value='{DB_SCHEMA_VERSION}' "
               "BEGIN SELECT RAISE(ABORT,'schema18-aborted'); END")
    db.close()
    with pytest.raises(sqlite3.IntegrityError, match='schema18-aborted'):
        Database(path)
    raw = sqlite3.connect(path)
    try:
        assert raw.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == '17'
        assert not raw.execute("SELECT name FROM sqlite_master WHERE type='table' "
                               "AND name LIKE 'agent_session_brief_%'").fetchall()
        raw.execute('DROP TRIGGER abort_schema18')
        raw.commit()
    finally:
        raw.close()
    migrated = Database(path)
    try:
        assert migrated.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")['value'] == str(DB_SCHEMA_VERSION)
        assert len(migrated.query("SELECT name FROM sqlite_master WHERE type='table' "
                                  "AND name LIKE 'agent_session_brief_%'")) == 2
    finally:
        migrated.close()


def test_copy_clones_all_brief_revisions_and_plan_binding_independently(brief_env):
    env = brief_env
    first = env.briefs.save(env.sid, {'title': '原始档案'}, 0, 'source-first')
    second = env.briefs.save(env.sid, {'title': '确认档案', 'workflow': 'replicate'}, 1, 'source-second')
    plan = {'plan_id': 'plan-source', 'mode': 'mix', 'source': {
        'creation_brief_binding': {'brief_id': second['brief_id'], 'revision': 2}}}
    env.db.execute('INSERT INTO agent_session_plans(session_id,plan_revision,plan,created_at) VALUES(?,?,?,?)',
                   (env.sid, 1, json.dumps(plan), second['updated_at']))
    env.db.execute('UPDATE agent_sessions SET plan_revision=1,plan_id=? WHERE session_id=?', ('plan-source', env.sid))
    copier = ProjectCopyService(env.ctx)
    version = copier.version(env.sid)
    copied = copier.copy(env.sid, {'base_revision': 1, 'source_version': version, 'client_request_id': 'copy-brief'})
    target = copied['session_id']
    clone = copied['snapshot']['creation_brief']
    assert clone['brief_id'] != second['brief_id']
    assert clone['content'] == second['content']
    assert clone['revision'] == 2
    assert env.briefs.get(target, 1)['content'] == first['content']
    assert copied['snapshot']['plan']['source']['creation_brief_binding'] == {
        'brief_id': clone['brief_id'], 'revision': 2}
    env.briefs.save(target, {'title': '副本编辑'}, 2, 'source-first')
    assert env.briefs.get(env.sid) == second
    env.briefs.save(env.sid, {'title': '源作品编辑'}, 2, 'source-third')
    assert env.briefs.get(target)['content']['title'] == '副本编辑'
    assert copier.version(env.sid) != version
    assert not env.db.query('SELECT * FROM agent_session_confirmations WHERE session_id=?', (target,))
    assert not env.db.query('SELECT * FROM agent_submission_intents WHERE session_id=?', (target,))


def test_copy_detects_brief_changes_after_source_version(brief_env):
    env = brief_env
    copier = ProjectCopyService(env.ctx)
    version = copier.version(env.sid)
    env.briefs.save(env.sid, {'objective': '更新档案'}, 0, 'changed')
    with pytest.raises(SessionError) as caught:
        copier.copy(env.sid, {'base_revision': 1, 'source_version': version, 'client_request_id': 'stale-copy'})
    assert caught.value.status == 409


def test_copy_retains_historical_reference_after_manifest_replacement(brief_env):
    env = brief_env
    env.db.execute('UPDATE agent_sessions SET asset_manifest=? WHERE session_id=?',
                   (json.dumps({'assets': [{'asset_id': 'historical-reference'}]}), env.sid))
    first = env.briefs.save(env.sid, {'reference_asset_id': 'historical-reference'}, 0, 'with-reference')
    env.briefs.save(env.sid, {}, 1, 'clear-reference')
    env.db.execute('UPDATE agent_sessions SET asset_manifest=? WHERE session_id=?',
                   (json.dumps({'assets': []}), env.sid))
    copier = ProjectCopyService(env.ctx)
    target = copier.copy(env.sid, {'base_revision': 1, 'source_version': copier.version(env.sid),
                                  'client_request_id': 'historical-copy'})['session_id']
    assert env.briefs.get(target, 1)['content'] == first['content']
    assert env.briefs.get(target)['content']['reference_asset_id'] == ''


def test_copy_maps_generated_reference_in_brief_and_manifest(tmp_path):
    from test_project_copy import ASSETS, make_fixture

    env = make_fixture(tmp_path)
    try:
        briefs = CreationBriefService(env.sessions)
        media = env.db.query_one('SELECT record_json FROM agent_story_media_assets WHERE asset_id=?',
                                (env.story_asset,))
        record = json.loads(media['record_json'])
        source_asset = dict(env.db.query_one('SELECT * FROM assets WHERE asset_id=?', (ASSETS[0],)))
        source_asset.update(asset_id=env.story_asset, path=record['path'], name='reference.png')
        env.copier._insert('assets', source_asset)
        manifest = json.loads(env.db.query_one('SELECT asset_manifest FROM agent_sessions WHERE session_id=?',
                                              (env.source,))['asset_manifest'])
        manifest['assets'].append({'asset_id': env.story_asset, 'name': 'reference.png'})
        env.db.execute('UPDATE agent_sessions SET asset_manifest=? WHERE session_id=?',
                       (json.dumps(manifest), env.source))
        first = briefs.save(env.source, {'reference_asset_id': env.story_asset}, 0, 'mapped-first')
        briefs.save(env.source, {'reference_asset_id': ASSETS[0]}, 1, 'mapped-second')
        target = env.copier.copy(env.source, {'base_revision': env.detail['index_revision'],
            'source_version': env.copier.version(env.source), 'client_request_id': 'copy-reference'})
        target_id = target['session_id']
        mapped_media = env.db.query_one('SELECT asset_id FROM agent_story_media_assets WHERE session_id=?', (target_id,))
        assert mapped_media['asset_id'] != first['content']['reference_asset_id']
        assert briefs.get(target_id, 1)['content']['reference_asset_id'] == mapped_media['asset_id']
        assert target['snapshot']['creation_brief']['content']['reference_asset_id'] == ASSETS[0]
        manifest_ids = {item['asset_id'] for item in target['snapshot']['manifest']['assets']}
        assert mapped_media['asset_id'] in manifest_ids
        assert env.story_asset not in manifest_ids
        assert briefs.save(target_id, {'reference_asset_id': mapped_media['asset_id']}, 2,
                           'target-reference')['revision'] == 3
        next_copy = env.copier.copy(target_id, {'base_revision': target['index_revision'],
            'source_version': env.copier.version(target_id), 'client_request_id': 'copy-reference-again'})
        next_media = env.db.query_one('SELECT asset_id FROM agent_story_media_assets WHERE session_id=?',
                                     (next_copy['session_id'],))
        assert next_copy['snapshot']['creation_brief']['content']['reference_asset_id'] == next_media['asset_id']
        assert next_media['asset_id'] != mapped_media['asset_id']
        source_manifest = json.loads(env.db.query_one('SELECT asset_manifest FROM agent_sessions WHERE session_id=?',
                                                     (env.source,))['asset_manifest'])
        assert env.story_asset in {item['asset_id'] for item in source_manifest['assets']}
    finally:
        env.db.close()


def test_copy_failure_rolls_back_cloned_brief_graph(brief_env, monkeypatch):
    env = brief_env
    saved = env.briefs.save(env.sid, {'title': '复制回滚'}, 0, 'original')
    copier = ProjectCopyService(env.ctx)
    version = copier.version(env.sid)
    original = copier._insert

    def failing_insert(table, row):
        original(table, row)
        if table == 'agent_session_brief_heads':
            raise RuntimeError('brief-clone-failed')

    monkeypatch.setattr(copier, '_insert', failing_insert)
    with pytest.raises(RuntimeError, match='brief-clone-failed'):
        copier.copy(env.sid, {'base_revision': 1, 'source_version': version, 'client_request_id': 'copy-failure'})
    assert env.briefs.get(env.sid) == saved
    for table in ('agent_sessions', 'agent_session_brief_heads', 'agent_session_brief_revisions'):
        assert env.db.query_one(f'SELECT COUNT(*) AS count FROM {table}')['count'] == 1
    assert not env.db.query('SELECT * FROM project_copy_receipts')


def test_delete_clears_brief_history_and_preserves_other_projects(brief_env):
    env = brief_env
    env.briefs.save(env.sid, {'title': '源作品'}, 0, 'source')
    copier = ProjectCopyService(env.ctx)
    target = copier.copy(env.sid, {'base_revision': 1, 'source_version': copier.version(env.sid),
                                  'client_request_id': 'copy-delete'})['session_id']
    env.briefs.save(target, {'title': '保留副本'}, 1, 'target-edit')
    assert env.projects.delete(env.sid, 1, 'delete-source')['deleted']
    for table in ('agent_session_brief_heads', 'agent_session_brief_revisions'):
        assert not env.db.query(f'SELECT * FROM {table} WHERE session_id=?', (env.sid,))
    assert env.briefs.get(target)['content']['title'] == '保留副本'
    assert env.projects.delete(env.sid, 1, 'delete-source')['replay']
    with pytest.raises(SessionError) as caught:
        env.briefs.get(env.sid)
    assert caught.value.status == 404


def test_delete_failure_restores_brief_head_and_history(brief_env, monkeypatch):
    env = brief_env
    env.briefs.save(env.sid, {'title': '第一版'}, 0, 'first')
    latest = env.briefs.save(env.sid, {'title': '第二版'}, 1, 'second')
    original = env.db.execute

    def failing_delete(sql, params=()):
        cursor = original(sql, params)
        if sql == 'DELETE FROM agent_session_brief_revisions WHERE session_id=?':
            raise RuntimeError('delete-brief-failed')
        return cursor

    monkeypatch.setattr(env.db, 'execute', failing_delete)
    with pytest.raises(RuntimeError, match='delete-brief-failed'):
        env.projects.delete(env.sid, 1, 'delete-failure')
    assert env.briefs.get(env.sid) == latest
    assert env.briefs.get(env.sid, 1)['content']['title'] == '第一版'
    assert not env.db.query('SELECT * FROM project_delete_receipts')
