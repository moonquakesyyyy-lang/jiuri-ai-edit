import json
import sqlite3
from types import SimpleNamespace

import pytest

from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database, DB_SCHEMA_VERSION
from jiuri.agent_session_service import AgentSessionService
from jiuri.tasks.manager import TaskManager
from jiuri.tasks.history import TaskHistoryService
from jiuri.engine.ffmpeg import EngineError


@pytest.fixture
def history(tmp_path):
    database = Database(tmp_path / 'history.db')
    settings = Settings(tmp_path / 'config.json')
    assets = AssetStore(database, settings)
    manager = TaskManager(database, settings, assets)
    context = SimpleNamespace(db=database, settings=settings, assets=assets, manager=manager)
    context.agent_sessions = AgentSessionService(context)
    service = TaskHistoryService(context)
    yield service
    database.close()


def seed(service, task_id, stamp='2026-11-14T01:00:00+08:00', state='succeeded'):
    service.ctx.manager.store.create({'task_id': task_id, 'client_request_id': 'req-' + task_id,
        'type': 'mix', 'state': state, 'request': {}, 'result': {'output_files': []}, 'created_at': stamp})


def project(service, title):
    session_id = service.ctx.agent_sessions.create_session('agent')['session']['session_id']
    service.db.execute('UPDATE project_space_index SET title=? WHERE session_id=?', (title, session_id))
    return session_id


def bind(service, task_id, session_id):
    service.db.execute('INSERT INTO agent_submission_intents(session_id,client_request_id,task_id,created_at,updated_at) '
                       'VALUES(?,?,?,?,?)', (session_id, task_id, task_id, '2026-11-14', '2026-11-14'))


def test_categories_survive_reopen_and_remove_returns_tasks_to_uncategorized(history):
    seed(history, 'task_old')
    created = history.create_category('  双十一 图书  ', 'category-request')
    replay = history.create_category('双十一 图书', 'category-request')
    assert replay['category_id'] == created['category_id']
    history.assign(['task_old'], created['category_id'])
    renamed = history.rename_category(created['category_id'], '寒假项目', 1)
    assert history.list(category_id=created['category_id'])['tasks'][0]['category_name'] == '寒假项目'
    with pytest.raises(EngineError):
        history.rename_category(created['category_id'], '旧窗口', 1)
    assert history.categories()['categories'][0]['task_count'] == 1
    history.remove_category(created['category_id'], renamed['revision'])
    assert history.list(category_id='__uncategorized__')['total'] == 1
    assert history.ctx.manager.snapshot('task_old')['task_id'] == 'task_old'


def test_filters_run_before_limit_and_keep_stable_order(history):
    owner = project(history, '亲子阅读')
    seed(history, 'task_target', '2026-01-01', 'failed')
    bind(history, 'task_target', owner)
    for index in range(63):
        seed(history, f'task_{index:03d}')
    assert history.list(limit=5, session_id=owner)['tasks'][0]['task_id'] == 'task_target'
    assert history.list(limit=5, query='亲子阅读')['total'] == 1
    assert history.list(limit=5, state='failed')['total'] == 1
    first = history.list(limit=5)
    second = history.list(limit=5, offset=5)
    assert first['total'] == 64 and first['has_more'] is True
    assert first['tasks'][0]['task_id'] == 'task_062'
    assert not {task['task_id'] for task in first['tasks']} & {task['task_id'] for task in second['tasks']}
    assert history.list(session_id='__unassigned__')['total'] == 63


def test_multiple_project_links_and_deleted_owner_are_resolved(history):
    source = project(history, '直播素材')
    copied = project(history, '复用素材')
    event_owner = project(history, '历史事件项目')
    binding_owner = project(history, '绑定项目')
    seed(history, 'task_shared')
    bind(history, 'task_shared', source)
    history.db.execute('INSERT INTO project_task_references VALUES(?,?,?,?,?)',
                        (copied, source, 'task_shared', 'render', '2026-11-14'))
    history.ctx.agent_sessions.append_event(event_owner, '', 'execution_result', {'task_id': 'task_shared'})
    history.db.execute('UPDATE agent_sessions SET task_binding=? WHERE session_id=?',
                        (json.dumps({'system': 'v2', 'task_id': 'task_shared'}), binding_owner))
    linked = history.list(session_id=copied)['tasks'][0]
    assert {item['title'] for item in linked['projects']} == {'直播素材', '复用素材', '历史事件项目', '绑定项目'}
    history.db.execute('DELETE FROM agent_sessions WHERE session_id=?', (source,))
    assert history.list(session_id=source)['total'] == 0
    assert history.list(session_id=copied)['total'] == 1


def test_hidden_tasks_stay_queryable_for_recovery_but_leave_lists(history):
    seed(history, 'task_hidden')
    seed(history, 'task_visible')
    history.db.execute('INSERT INTO task_history(task_id,hidden,updated_at) VALUES(?,1,?)', ('task_hidden', '2026-11-14'))
    assert history.list()['total'] == 1
    assert history.categories()['total'] == 1
    assert history.annotate([history.ctx.manager.snapshot('task_hidden')])[0]['history_hidden'] is True
    assert history.ctx.manager.find_by_client_request('req-task_hidden')['task_id'] == 'task_hidden'
    with pytest.raises(EngineError):
        history.assign(['task_visible', 'task_hidden'], '')
    assert history.db.query_one('SELECT 1 FROM task_history WHERE task_id=?', ('task_visible',)) is None


def test_literal_search_and_category_name_conflicts(history):
    seed(history, 'task_one')
    assert history.list(query='%')['total'] == 0
    assert history.list(query='_')['total'] == 1
    created = history.create_category('Project A', 'first')
    with pytest.raises(EngineError):
        history.create_category('project a', 'second')
    with pytest.raises(EngineError):
        history.create_category('changed', 'first')
    with pytest.raises(EngineError):
        history.assign(['task_one'], 'missing')
    assert history.categories()['categories'][0]['category_id'] == created['category_id']


def test_schema16_migration_is_atomic_and_preserves_tasks(tmp_path):
    path = tmp_path / 'upgrade.db'
    database = Database(path)
    database.execute("INSERT INTO tasks(task_id,type,state,request,created_at) VALUES('old','mix','succeeded','{}','old')")
    database.execute('DROP TABLE task_history')
    database.execute('DROP TABLE task_categories')
    database.execute("UPDATE schema_meta SET value='16' WHERE key='schema_version'")
    before = tuple(database.query_one("SELECT * FROM tasks WHERE task_id='old'"))
    database.execute("CREATE TRIGGER abort_upgrade BEFORE INSERT ON schema_meta "
                     f"WHEN NEW.value='{DB_SCHEMA_VERSION}' BEGIN SELECT RAISE(ABORT,'upgrade_abort'); END")
    database.close()
    with pytest.raises(sqlite3.DatabaseError, match='upgrade_abort'):
        Database(path)
    with sqlite3.connect(path) as raw:
        assert raw.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == '16'
        assert raw.execute("SELECT 1 FROM sqlite_master WHERE name='task_history'").fetchone() is None
        assert raw.execute("SELECT * FROM tasks WHERE task_id='old'").fetchone() == before
        raw.execute('DROP TRIGGER abort_upgrade')
    upgraded = Database(path)
    assert tuple(upgraded.query_one("SELECT * FROM tasks WHERE task_id='old'")) == before
    assert upgraded.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")['value'] == str(DB_SCHEMA_VERSION)
    upgraded.close()
