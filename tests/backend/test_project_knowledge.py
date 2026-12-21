from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database, DB_SCHEMA_VERSION
from jiuri.project_copy_service import ProjectCopyService
from jiuri.project_knowledge import ProjectKnowledgeService, content_digest
from jiuri.project_space_service import ProjectSpaceService


NEW_TABLES = ('project_evidence_sources', 'agent_session_knowledge_heads', 'agent_session_knowledge_revisions')


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('JIURI_DATA_DIR', str(tmp_path / 'data'))
    database = Database(tmp_path / 'knowledge.db')
    settings = Settings(tmp_path / 'settings.json')
    context = SimpleNamespace(db=database, settings=settings, assets=AssetStore(database, settings))
    sessions = AgentSessionService(context)
    context.agent_sessions = sessions
    sid = sessions.create_session('agent', output_dir=str(tmp_path / 'outputs'))['session']['session_id']
    yield SimpleNamespace(db=database, ctx=context, sessions=sessions, sid=sid,
                          service=ProjectKnowledgeService(sessions), projects=ProjectSpaceService(context),
                          copier=ProjectCopyService(context))
    database.close()


def article(text='图书适合亲子共读。每日阅读十分钟。', **patch):
    return {'url': 'https://example.org/book', 'title': '阅读建议', 'text': text,
            'retrieved_at': '2026-11-15T10:00:00+08:00', **patch}


def content(source, **patch):
    return {'entries': [{'id': 'reading', 'claim': '适合亲子阅读', 'source_id': source['source_id'],
                         'quote': '适合亲子共读'}], 'notes': '', **patch}


def save_first(env):
    source = env.service.save_source(env.sid, article())
    document = env.service.save(env.sid, content(source), 0, 'first')
    return source, document


def test_empty_read_does_not_write(env):
    before = env.db._conn.total_changes
    assert env.service.list_sources(env.sid) == []
    document = env.service.get(env.sid)
    assert document['revision'] == 0 and document['content'] == {'entries': [], 'notes': ''}
    assert env.service.get(env.sid, 0) == document
    assert env.db._conn.total_changes == before


def test_source_idempotency_refresh_and_confirmed_content_stays_fixed(env):
    source, first = save_first(env)
    before = env.db._conn.total_changes
    assert env.service.save_source(env.sid, article(title='new title')) == source
    assert env.db._conn.total_changes == before
    second = env.service.save_source(env.sid, article('第二版建议阅读二十分钟。'))
    assert second['revision'] == 2 and second['source_id'] != source['source_id']
    assert env.service.save_source(env.sid, article('第二版建议阅读二十分钟。')) == second
    current = env.service.get(env.sid)
    assert current['content'] == first['content'] and current['revision'] == 1
    assert current['source_changed'] is True
    assert current['source_changes'][0]['latest_source_id'] == second['source_id']
    original = env.service.get_source(env.sid, source['source_id'])
    assert original['text'] == source['text'] and original['source_changed'] is True
    assert original['latest_source_id'] == second['source_id']
    summaries = env.service.list_sources(env.sid)
    assert len(summaries) == 2 and 'text' not in summaries[0]
    assert summaries[1]['source_changed'] is True


def test_source_rollback_a_b_a_creates_third_snapshot_and_preserves_confirmation(env):
    first_source, confirmed = save_first(env)
    second_source = env.service.save_source(env.sid, article('第二版正文。'))
    rolled_back = env.service.save_source(env.sid, article())
    assert rolled_back['revision'] == 3
    assert len({first_source['source_id'], second_source['source_id'], rolled_back['source_id']}) == 3
    assert rolled_back['content_sha256'] == first_source['content_sha256']
    assert rolled_back['source_changed'] is False
    before = env.db._conn.total_changes
    assert env.service.save_source(env.sid, article()) == rolled_back
    assert env.db._conn.total_changes == before
    old_source = env.service.get_source(env.sid, first_source['source_id'])
    assert old_source['source_changed'] is True and old_source['latest_revision'] == 3
    assert old_source['latest_content_sha256'] == old_source['content_sha256']
    document = env.service.get(env.sid)
    assert document['content'] == confirmed['content'] and document['revision'] == 1
    assert document['source_changed'] is True
    change = document['source_changes'][0]
    assert change['source_id'] == first_source['source_id']
    assert change['latest_source_id'] == rolled_back['source_id']
    assert change['content_hash'] == change['latest_content_hash']
    summaries = env.service.list_sources(env.sid)
    assert [item['revision'] for item in summaries] == [3, 2, 1]
    assert [item['source_changed'] for item in summaries] == [False, True, True]
    copied = env.copier.copy(env.sid, {'base_revision': 1, 'source_version': env.copier.version(env.sid),
                                     'client_request_id': 'copy-rollback-history'})
    target = copied['session_id']
    target_sources = env.service.list_sources(target)
    assert [item['revision'] for item in target_sources] == [3, 2, 1]
    assert target_sources[0]['content_sha256'] == target_sources[2]['content_sha256']
    assert env.service.get(target)['source_changed'] is True


def test_hashes_are_computed_from_exact_unicode_content(env):
    raw = article('  一行\n二行。  ')
    source = env.service.save_source(env.sid, raw)
    assert source['text'] == raw['text']
    assert source['content_hash'] == hashlib.sha256(raw['text'].encode()).hexdigest()
    assert source['snapshot_hash'] == content_digest({**raw, 'content_hash': source['content_hash'],
                                                     'content_sha256': source['content_sha256']})
    with pytest.raises(SessionError, match='hash'):
        env.service.save_source(env.sid, article(content_hash='0' * 64))


def test_reader_hash_alias_metadata_and_forgery(env):
    raw = article(final_url='https://example.org/final', retrieved_at='2026-11-15T11:00:00Z')
    raw['content_sha256'] = hashlib.sha256(raw['text'].encode()).hexdigest()
    saved = env.service.save_source(env.sid, raw)
    summary = env.service.list_sources(env.sid)[0]
    for public in (saved, summary):
        assert public['content_sha256'] == raw['content_sha256']
        assert public['retrieved_at'] == raw['retrieved_at']
        assert public['final_url'] == raw['final_url']
        assert public['title'] == raw['title']
        assert public['source_changed'] is False
    for patch in ({'content_sha256': 'f' * 64}, {'content_hash': 'f' * 64}):
        with pytest.raises(SessionError) as error:
            env.service.save_source(env.sid, {**raw, **patch})
        assert error.value.code == 'E_KNOWLEDGE_SOURCE_HASH'


def test_busy_blocks_knowledge_but_allows_source_capture(env):
    env.sessions._active[env.sid] = 'running-model'
    try:
        source = env.service.save_source(env.sid, article())
        with pytest.raises(SessionError) as error:
            env.service.save(env.sid, content(source), 0, 'busy-save')
        assert error.value.code == 'E_PROJECT_BUSY'
    finally:
        env.sessions._active.pop(env.sid)
    assert env.service.save(env.sid, content(source), 0, 'busy-save')['revision'] == 1


def test_reader_metadata_whitelist_text_limit_and_legacy_time_alias(env):
    raw = article('字' * 40_000)
    raw['fetched_at'] = raw.pop('retrieved_at')
    saved = env.service.save_source(env.sid, raw)
    summary = env.service.list_sources(env.sid)[0]
    assert saved['retrieved_at'] == raw['fetched_at']
    assert 'fetched_at' not in saved and 'fetched_at' not in summary
    for invalid in (article('字' * 40_001), article(headers={'Authorization': 'test-value'}),
                    article(truncated='false'), article(final_url='file:///private')):
        with pytest.raises(SessionError):
            env.service.save_source(env.sid, invalid)


def test_source_and_knowledge_update_triggers_enforce_immutability(env):
    source, first = save_first(env)
    for table, field in (('project_evidence_sources', 'article_json'),
                         ('agent_session_knowledge_revisions', 'document_json')):
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            with env.db.transaction():
                env.db.execute(f"UPDATE {table} SET {field}='{{}}' WHERE session_id=?", (env.sid,))
    assert env.service.get_source(env.sid, source['source_id']) == source
    assert env.service.get(env.sid) == first


def test_cas_and_request_idempotency(env):
    source, first = save_first(env)
    changed = content(source, notes='第二版')
    second = env.service.save(env.sid, changed, 1, 'second')
    assert env.service.save(env.sid, content(source), 0, 'first') == first
    assert second['revision'] == 2 and second['knowledge_id'] == first['knowledge_id']
    assert env.service.get(env.sid, 1) == first
    with pytest.raises(SessionError) as stale:
        env.service.save(env.sid, changed, 0, 'third')
    assert stale.value.code == 'E_KNOWLEDGE_REVISION_CONFLICT'
    with pytest.raises(SessionError) as reused:
        env.service.save(env.sid, changed, 0, 'first')
    assert reused.value.code == 'E_KNOWLEDGE_IDEMPOTENCY'


@pytest.mark.parametrize('quote', ['', '   ', '亲子共读。每日', '适合亲子 阅读', '阅读十分钟。图书'])
def test_quote_requires_exact_nonempty_contiguous_substring(env, quote):
    source = env.service.save_source(env.sid, article())
    proposed = content(source)
    proposed['entries'][0]['quote'] = quote
    if quote == '亲子共读。每日':
        assert env.service.save(env.sid, proposed, 0, 'quote')['revision'] == 1
    else:
        with pytest.raises(SessionError):
            env.service.save(env.sid, proposed, 0, 'quote')
        assert env.service.get(env.sid)['revision'] == 0


def test_cross_session_sources_are_rejected(env):
    source, unused = save_first(env)
    other = env.sessions.create_session('agent')['session']['session_id']
    with pytest.raises(SessionError) as error:
        env.service.save(other, content(source), 0, 'foreign')
    assert error.value.code == 'E_KNOWLEDGE_SOURCE_NOT_FOUND'
    with pytest.raises(SessionError):
        env.service.get_source(other, source['source_id'])


@pytest.mark.parametrize('field,limit', [('claim', 1000), ('quote', 2000), ('notes', 4000)])
def test_content_length_limits(env, field, limit):
    source = env.service.save_source(env.sid, article('字' * 2100))
    proposed = content(source)
    proposed['entries'][0]['quote'] = '字'
    target = proposed if field == 'notes' else proposed['entries'][0]
    target[field] = '字' * limit
    assert env.service.save(env.sid, proposed, 0, 'boundary')['revision'] == 1
    target[field] += '字'
    with pytest.raises(SessionError):
        env.service.save(env.sid, proposed, 1, 'too-long')


def test_entry_count_and_unique_ids(env):
    source = env.service.save_source(env.sid, article())
    entry = content(source)['entries'][0]
    proposed = {'entries': [{**entry, 'id': f'entry-{index}'} for index in range(30)], 'notes': ''}
    assert env.service.save(env.sid, proposed, 0, 'thirty')['revision'] == 1
    proposed['entries'].append({**entry, 'id': 'extra'})
    with pytest.raises(SessionError):
        env.service.save(env.sid, proposed, 1, 'thirty-one')
    with pytest.raises(SessionError):
        env.service.save(env.sid, {'entries': [entry, entry]}, 1, 'duplicate')


def test_archive_and_deleted_guards(env):
    source, first = save_first(env)
    env.projects.archive(env.sid, True, 1)
    assert env.service.get(env.sid) == first
    assert env.service.save(env.sid, content(source), 0, 'first') == first
    for operation in (lambda: env.service.save_source(env.sid, article()),
                      lambda: env.service.save(env.sid, content(source), 1, 'archived-new')):
        with pytest.raises(SessionError) as error:
            operation()
        assert error.value.code == 'E_PROJECT_ARCHIVED'
    env.projects.archive(env.sid, False, 2)
    env.projects.delete(env.sid, 3, 'delete')
    for table in NEW_TABLES:
        assert env.db.query_one(f'SELECT COUNT(*) AS total FROM {table} WHERE session_id=?', (env.sid,))['total'] == 0
    for operation in (lambda: env.service.save_source(env.sid, article()),
                      lambda: env.service.save(env.sid, content(source), 0, 'first'),
                      lambda: env.service.get(env.sid), lambda: env.service.list_sources(env.sid)):
        with pytest.raises(SessionError) as error:
            operation()
        assert error.value.code == 'E_PROJECT_DELETED'


def test_concurrent_cas_has_one_winner(env):
    source = env.service.save_source(env.sid, article())
    barrier = threading.Barrier(2)

    def write(request_id):
        barrier.wait()
        try:
            return env.service.save(env.sid, content(source), 0, request_id)['revision']
        except SessionError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ['race-a', 'race-b']))
    assert results.count(1) == 1
    assert results.count('E_KNOWLEDGE_REVISION_CONFLICT') == 1


def test_completed_save_replays_while_busy(env):
    source, first = save_first(env)
    env.sessions._active[env.sid] = 'active'
    try:
        assert env.service.save(env.sid, content(source), 0, 'first') == first
        with pytest.raises(SessionError) as error:
            env.service.save(env.sid, content(source), 1, 'new-busy')
        assert error.value.code == 'E_PROJECT_BUSY'
    finally:
        env.sessions._active.pop(env.sid)


def test_concurrent_source_save_reuses_single_snapshot(env):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda unused: env.service.save_source(env.sid, article()), range(2)))
    assert results[0] == results[1]
    assert len(env.service.list_sources(env.sid)) == 1


@pytest.mark.parametrize('operation', ['source', 'knowledge'])
def test_event_failure_rolls_back_save(env, monkeypatch, operation):
    source = env.service.save_source(env.sid, article())
    before = env.copier.version(env.sid)

    def fail(*args, **kwargs):
        raise RuntimeError('controlled event failure')

    monkeypatch.setattr(env.sessions, 'append_event', fail)
    with pytest.raises(RuntimeError):
        if operation == 'source':
            env.service.save_source(env.sid, article('变化正文'))
        else:
            env.service.save(env.sid, content(source), 0, 'rollback')
    assert env.copier.version(env.sid) == before


def test_copy_all_history_rewrites_owned_ids_and_delete_is_isolated(env):
    original_version = env.copier.version(env.sid)
    source, first = save_first(env)
    second_source = env.service.save_source(env.sid, article('新版也适合亲子共读。'))
    env.service.save(env.sid, content(second_source), 1, 'second')
    assert env.copier.version(env.sid) != original_version
    args = {'base_revision': 1, 'source_version': env.copier.version(env.sid), 'client_request_id': 'copy'}
    copied = env.copier.copy(env.sid, args)
    target = copied['session_id']
    assert env.copier.copy(env.sid, args)['session_id'] == target
    new_sources = env.service.list_sources(target)
    assert len(new_sources) == 2
    original_ids = {source['source_id'], second_source['source_id']}
    assert not original_ids & {item['source_id'] for item in new_sources}
    for revision in (1, 2):
        old_document = env.service.get(env.sid, revision)
        new_document = env.service.get(target, revision)
        assert old_document['knowledge_id'] != new_document['knowledge_id']
        entry = new_document['content']['entries'][0]
        assert entry['source_id'] not in original_ids
        assert entry['quote'] in env.service.get_source(target, entry['source_id'])['text']
        assert new_document['content_hash'] == content_digest(new_document['content'])
    env.projects.delete(target, 1, 'delete-copy')
    assert len(env.service.list_sources(env.sid)) == 2
    assert env.service.get(env.sid, 1)['content'] == first['content']


def test_source_refresh_invalidates_copy_snapshot(env):
    source, unused = save_first(env)
    args = {'base_revision': 1, 'source_version': env.copier.version(env.sid), 'client_request_id': 'stale-copy'}
    env.service.save_source(env.sid, article('变动正文'))
    with pytest.raises(SessionError) as error:
        env.copier.copy(env.sid, args)
    assert error.value.code == 'E_PROJECT_COPY_STALE'


def test_copy_rolls_back_evidence_when_knowledge_insert_fails(env, monkeypatch):
    save_first(env)
    args = {'base_revision': 1, 'source_version': env.copier.version(env.sid), 'client_request_id': 'copy-fail'}
    original = env.copier._insert

    def fail(table, row):
        if table == 'agent_session_knowledge_revisions':
            raise RuntimeError('controlled copy failure')
        return original(table, row)

    monkeypatch.setattr(env.copier, '_insert', fail)
    with pytest.raises(RuntimeError):
        env.copier.copy(env.sid, args)
    assert env.db.query_one('SELECT COUNT(*) AS total FROM project_evidence_sources')['total'] == 1
    assert env.db.query_one('SELECT COUNT(*) AS total FROM agent_sessions')['total'] == 1


def test_schema18_to19_preserves_every_existing_table_row(tmp_path):
    path = tmp_path / 'schema18.db'
    database = Database(path)
    sessions = AgentSessionService(SimpleNamespace(db=database, settings={}))
    sid = sessions.create_session('agent')['session']['session_id']
    sessions._add_message(sid, 'user', '迁移前原始消息')
    for table in NEW_TABLES:
        database.execute(f'DROP TABLE {table}')
    database.execute("UPDATE schema_meta SET value='18' WHERE key='schema_version'")
    tables = [row['name'] for row in database.query("SELECT name FROM sqlite_master WHERE type='table' AND name<>'schema_meta'")]
    original = {table: [tuple(row) for row in database.query(f'SELECT * FROM {table} ORDER BY rowid')] for table in tables}
    database.close()
    migrated = Database(path)
    try:
        assert int(migrated.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")['value']) == DB_SCHEMA_VERSION
        for table, rows in original.items():
            assert [tuple(row) for row in migrated.query(f'SELECT * FROM {table} ORDER BY rowid')] == rows
        for table in NEW_TABLES:
            assert migrated.query_one(f'SELECT COUNT(*) AS total FROM {table}')['total'] == 0
    finally:
        migrated.close()
