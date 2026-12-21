from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
import sqlite3

import pytest

from jiuri import errors
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.engine.ffmpeg import EngineError
from jiuri.tasks.history import TaskHistoryService
from jiuri.tasks.manager import TaskManager


@pytest.fixture
def histories(tmp_path, monkeypatch):
    monkeypatch.setenv('JIURI_DATA_DIR', str(tmp_path / 'data'))
    databases = []

    def open_history():
        database = Database(tmp_path / 'categories.db')
        databases.append(database)
        settings = Settings(tmp_path / 'config.json')
        assets = AssetStore(database, settings)
        manager = TaskManager(database, settings, assets)
        return TaskHistoryService(SimpleNamespace(
            db=database, settings=settings, assets=assets, manager=manager))

    yield open_history
    for database in databases:
        if not database.closed:
            database.close()


def seed(history, task_id):
    history.ctx.manager.store.create({
        'task_id': task_id, 'client_request_id': 'request-' + task_id,
        'type': 'mix', 'state': 'succeeded',
        'request': {'seed': 42}, 'result': {'output_files': []},
        'created_at': '2026-11-14T01:00:00+08:00',
    })


def race(*operations):
    barrier = Barrier(len(operations))

    def invoke(operation):
        barrier.wait(timeout=5)
        try:
            return operation()
        except EngineError as error:
            return error

    with ThreadPoolExecutor(max_workers=len(operations)) as executor:
        futures = [executor.submit(invoke, operation) for operation in operations]
        return [future.result(timeout=20) for future in futures]


def snapshot(database, table):
    return [dict(row) for row in database.query(f'SELECT * FROM {table} ORDER BY rowid')]


def test_concurrent_normalized_name_create_has_one_winner(histories):
    first, second = histories(), histories()
    results = race(
        lambda: first.create_category('  Project   A ', 'create-first'),
        lambda: second.create_category('project a', 'create-second'),
    )
    successes = [result for result in results if isinstance(result, dict)]
    failures = [result for result in results if isinstance(result, EngineError)]
    assert len(successes) == len(failures) == 1
    assert failures[0].code == errors.E_CONFLICT
    rows = snapshot(first.db, 'task_categories')
    assert len(rows) == 1
    assert rows[0]['category_id'] == successes[0]['category_id']
    assert rows[0]['name_key'] == 'project a'
    assert snapshot(second.db, 'task_categories') == rows


def test_concurrent_request_replay_returns_identical_response(histories):
    first, second = histories(), histories()
    results = race(
        lambda: first.create_category('图书直播', 'same-request'),
        lambda: second.create_category('图书直播', 'same-request'),
    )
    assert all(isinstance(result, dict) for result in results), results
    rows = snapshot(first.db, 'task_categories')
    assert len(rows) == 1
    assert {result['category_id'] for result in results} == {rows[0]['category_id']}
    assert results[0] == results[1]


def test_create_replay_counts_tasks_assigned_since_creation(histories):
    history = histories()
    created = history.create_category('图书直播', 'replay-assigned')
    assert created['task_count'] == 0
    seed(history, 'task_replay_first')
    seed(history, 'task_replay_second')
    history.assign(['task_replay_first', 'task_replay_second'], created['category_id'])

    replay = history.create_category('图书直播', 'replay-assigned')

    assert replay == {**created, 'task_count': 2}
    assert history.create_category('图书直播', 'replay-assigned') == replay
    assert len(snapshot(history.db, 'task_categories')) == 1


def test_concurrent_rename_and_remove_accept_only_one_revision(histories):
    first, second = histories(), histories()
    seed(first, 'task_race')
    category = first.create_category('原分类', 'rename-remove')
    category_id = category['category_id']
    first.assign(['task_race'], category_id)
    renamed, removed = race(
        lambda: first.rename_category(category_id, '新分类', 1),
        lambda: second.remove_category(category_id, 1),
    )
    assert sum(isinstance(result, dict) for result in (renamed, removed)) == 1
    if isinstance(renamed, dict):
        assert isinstance(removed, EngineError)
        assert removed.code == errors.E_CONFLICT
        assert renamed['revision'] == 2
        row = first.db.query_one('SELECT * FROM task_categories WHERE category_id=?', (category_id,))
        assert (row['name'], row['revision']) == ('新分类', 2)
        assert first.list(category_id=category_id)['total'] == 1
    else:
        assert renamed.code == errors.E_NOT_FOUND
        assert removed['deleted'] is True
        assert snapshot(first.db, 'task_categories') == []
        assert first.list(category_id='__uncategorized__')['total'] == 1
    assert first.ctx.manager.snapshot('task_race')['state'] == 'succeeded'


def test_rename_waiting_on_delete_cannot_resurrect_category(histories):
    history = histories()
    seed(history, 'task_deleted_category')
    category = history.create_category('待删除', 'delete-before-rename')
    category_id = category['category_id']
    history.assign(['task_deleted_category'], category_id)
    started = Event()

    def rename():
        started.set()
        return history.rename_category(category_id, '已删除分类的新名称', 1)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with history.db.transaction():
            future = executor.submit(rename)
            assert started.wait(timeout=5)
            history.remove_category(category_id, 1)
        with pytest.raises(EngineError) as caught:
            future.result(timeout=20)
    assert caught.value.code == errors.E_NOT_FOUND
    assert snapshot(history.db, 'task_categories') == []
    row = history.db.query_one('SELECT * FROM task_history WHERE task_id=?', ('task_deleted_category',))
    assert row['category_id'] == ''
    assert row['revision'] == 2
    assert history.list(category_id='__uncategorized__')['total'] == 1


def test_concurrent_renames_with_same_revision_have_one_winner(histories):
    first, second = histories(), histories()
    category = first.create_category('原分类', 'rename-cas')
    category_id = category['category_id']
    results = race(
        lambda: first.rename_category(category_id, '春季图书', 1),
        lambda: second.rename_category(category_id, '秋季图书', 1),
    )
    successes = [result for result in results if isinstance(result, dict)]
    failures = [result for result in results if isinstance(result, EngineError)]
    assert len(successes) == len(failures) == 1
    assert failures[0].code == errors.E_CONFLICT
    row = first.db.query_one('SELECT * FROM task_categories WHERE category_id=?', (category_id,))
    assert row['name'] == successes[0]['name']
    assert row['revision'] == 2


def test_batch_assign_missing_task_preserves_every_existing_field(histories):
    history = histories()
    seed(history, 'task_existing')
    seed(history, 'task_unassigned')
    original = history.create_category('原分类', 'original')
    target = history.create_category('目标分类', 'target')
    history.assign(['task_existing'], original['category_id'])
    before = {table: snapshot(history.db, table) for table in ('tasks', 'task_history', 'task_categories')}
    with pytest.raises(EngineError) as caught:
        history.assign(['task_existing', 'task_unassigned', 'task_missing'], target['category_id'])
    assert caught.value.code == errors.E_CONFLICT
    assert {table: snapshot(history.db, table) for table in before} == before
    history.assign(['task_unassigned'], target['category_id'])
    assert history.list(category_id=target['category_id'])['total'] == 1


def test_batch_assign_sql_failure_rolls_back_prior_upsert(histories):
    history = histories()
    seed(history, 'task_first')
    seed(history, 'task_second')
    original = history.create_category('原分类', 'rollback-original')
    target = history.create_category('目标分类', 'rollback-target')
    history.assign(['task_first'], original['category_id'])
    before = {table: snapshot(history.db, table) for table in ('tasks', 'task_history', 'task_categories')}
    history.db.execute(
        "CREATE TRIGGER abort_second_assignment BEFORE INSERT ON task_history "
        "WHEN NEW.task_id='task_second' BEGIN SELECT RAISE(ABORT,'assignment_abort'); END")
    with pytest.raises(sqlite3.IntegrityError, match='assignment_abort'):
        history.assign(['task_first', 'task_second'], target['category_id'])
    assert {table: snapshot(history.db, table) for table in before} == before
    assert history.db.in_transaction is False
    history.db.execute('DROP TRIGGER abort_second_assignment')
    history.assign(['task_first', 'task_second'], target['category_id'])
    assert history.list(category_id=target['category_id'])['total'] == 2


def test_reopened_database_preserves_categories_assignments_and_revisions(histories):
    history = histories()
    seed(history, 'task_persisted')
    seed(history, 'task_uncategorized')
    category = history.create_category('持久分类', 'persisted-category')
    empty = history.create_category('空分类', 'empty-category')
    category_id = category['category_id']
    history.assign(['task_persisted'], category_id)
    history.rename_category(category_id, '持久分类改名', 1)
    before = {table: snapshot(history.db, table) for table in ('tasks', 'task_history', 'task_categories')}
    history.db.close()

    reopened = histories()
    assert {table: snapshot(reopened.db, table) for table in before} == before
    categories = {row['category_id']: row for row in reopened.categories()['categories']}
    assert categories[category_id]['revision'] == 2
    assert categories[category_id]['task_count'] == 1
    assert categories[empty['category_id']]['task_count'] == 0
    assigned = reopened.list(category_id=category_id)
    assert assigned['total'] == 1
    assert assigned['tasks'][0]['category_name'] == '持久分类改名'
    assert assigned['tasks'][0]['task_id'] == 'task_persisted'
    assert reopened.list(category_id='__uncategorized__')['tasks'][0]['task_id'] == 'task_uncategorized'
    with pytest.raises(EngineError) as caught:
        reopened.rename_category(category_id, '过期编辑', 1)
    assert caught.value.code == errors.E_CONFLICT
    assert reopened.rename_category(category_id, '重启后编辑', 2)['revision'] == 3
