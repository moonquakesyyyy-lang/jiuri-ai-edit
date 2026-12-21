import sqlite3
from types import SimpleNamespace

import pytest

from jiuri.db import Database
from jiuri.agent_session_service import AgentSessionService, SessionError


def service(path):
    db = Database(path)
    return AgentSessionService(SimpleNamespace(db=db, settings={}))


def test_selection_cas_aba_and_restart(tmp_path):
    path = tmp_path / 'data.sqlite'
    first = service(path)
    agent = first.create_session('agent')['session']['session_id']
    mix = first.create_session('mix')['session']['session_id']
    assert first.selected_session('agent') == {'session_id': '', 'revision': 0}
    assert first.select_session('agent', agent, 0)['revision'] == 1
    with pytest.raises(SessionError) as exc:
        first.select_session('agent', mix, 1)
    assert exc.value.code == 'E_SESSION_NOT_FOUND'
    assert first.clear_selected_session('agent', 1)['revision'] == 2
    assert first.select_session('agent', agent, 2)['revision'] == 3
    with pytest.raises(SessionError) as exc:
        first.clear_selected_session('agent', 1)
    assert exc.value.code == 'E_SELECTION_CONFLICT'
    first.db.close()
    second = service(path)
    assert second.selected_session('agent') == {'session_id': agent, 'revision': 3}
    assert second.clear_selected_session('agent', 3)['revision'] == 4
    second.db.close()
    third = service(path)
    assert third.selected_session('agent') == {'session_id': '', 'revision': 4}
    with pytest.raises(SessionError):
        third.select_session('agent', agent, 0)
    third.db.close()


def test_concurrent_empty_selection_only_one_wins(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / 'concurrent.sqlite'
    first = service(path)
    a = first.create_session('agent')['session']['session_id']
    b = first.create_session('agent')['session']['session_id']
    second = service(path)
    barrier = Barrier(2)

    def write(svc, sid):
        barrier.wait()
        try:
            return svc.select_session('agent', sid, 0)
        except SessionError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        x = pool.submit(write, first, a)
        y = pool.submit(write, second, b)
        results = [x.result(), y.result()]
    assert sum(isinstance(result, dict) for result in results) == 1
    assert results.count('E_SELECTION_CONFLICT') == 1
    assert first.selected_session('agent')['revision'] == 1
    first.db.close()
    second.db.close()


def test_old_selection_schema_migration_is_lossless(tmp_path):
    path = tmp_path / 'old.sqlite'
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE agent_session_selection(workspace TEXT PRIMARY KEY, session_id TEXT NOT NULL)')
    conn.execute('INSERT INTO agent_session_selection VALUES (?, ?)', ('agent', 'sess_00000000000000'))
    conn.commit()
    conn.close()
    svc = service(path)
    row = svc.db.query_one('SELECT session_id, revision FROM agent_session_selection WHERE workspace=?', ('agent',))
    assert tuple(row) == ('sess_00000000000000', 0)
    with pytest.raises(SessionError) as exc:
        svc.selected_session('agent')
    assert exc.value.code == 'E_SELECTED_SESSION_INVALID'
    assert svc.clear_selected_session('agent', 0) == {'session_id': '', 'revision': 1}
    svc.db.close()


def test_real_http_restart_on_new_port(tmp_path, monkeypatch):
    import socket
    from conftest import Api
    from jiuri.server import JiuriService

    monkeypatch.setenv('JIURI_DATA_DIR', str(tmp_path / 'isolated'))
    first = JiuriService(token='token-one', start_worker=False)
    first.start()
    old_port = first.port
    api = Api(first.base_url, first.token)
    try:
        assert api.get('/api/v1/agent/selection/agent', token='')[0] == 401
        status, body, _ = api.post('/api/v1/agent/sessions', {'workspace': 'agent'})
        assert status == 200
        sid = body['session']['session_id']
        assert api.put('/api/v1/agent/selection/agent', {'session_id': sid, 'expected_revision': 0})[0] == 200
    finally:
        first.stop()
    guard = socket.socket()
    guard.bind(('127.0.0.1', old_port))
    guard.listen()
    second = JiuriService(token='token-two', start_worker=False)
    try:
        second.start()
        assert second.port != old_port
        api2 = Api(second.base_url, second.token)
        assert api2.get('/api/v1/agent/selection/agent')[1] == {'session_id': sid, 'revision': 1}
        assert api2.get('/api/v1/agent/sessions/' + sid)[0] == 200
        assert api2.get('/api/v1/agent/selection/agent', token='token-one')[0] == 401
        assert api2.post('/api/v1/agent/selection/agent/clear', {'expected_revision': 1})[0] == 200
        assert api2.get('/api/v1/agent/sessions/' + sid)[0] == 200
    finally:
        second.stop()
        guard.close()
