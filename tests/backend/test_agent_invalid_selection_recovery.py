import json
import pytest
from conftest import Api
from jiuri.server import JiuriService


@pytest.mark.parametrize('kind', ['missing', 'wrong_workspace'])
def test_invalid_selection_requires_explicit_cas_clear(tmp_path, monkeypatch, kind):
    monkeypatch.setenv('JIURI_DATA_DIR', str(tmp_path / 'data'))
    server = JiuriService(token='secret', start_worker=False)
    server.start()
    try:
        api = Api(server.base_url, server.token)
        foreign = api.post('/api/v1/agent/sessions', {'workspace': 'mix'})[1]['session']['session_id']
        invalid = foreign if kind == 'wrong_workspace' else 'sess_00000000000000'
        server.db.execute('INSERT INTO agent_session_selection(workspace, session_id) VALUES(?, ?)', ('agent', invalid))
        status, body, _ = api.get('/api/v1/agent/selection/agent')
        assert status == 409
        assert body['detail']['code'] == 'E_SELECTED_SESSION_INVALID'
        assert json.loads(body['detail']['detail']) == {'session_id': invalid, 'revision': 0}
        newer = api.post('/api/v1/agent/sessions', {'workspace': 'agent'})[1]['session']['session_id']
        assert api.put('/api/v1/agent/selection/agent', {'session_id': newer, 'expected_revision': 0})[0] == 200
        status, body, _ = api.post('/api/v1/agent/selection/agent/clear', {'expected_revision': 0})
        assert status == 409
        assert body['detail']['code'] == 'E_SELECTION_CONFLICT'
        assert json.loads(body['detail']['detail']) == {'session_id': newer, 'revision': 1}
        assert api.get('/api/v1/agent/selection/agent')[1] == {'session_id': newer, 'revision': 1}
        server.db.execute('UPDATE agent_session_selection SET session_id=? WHERE workspace=?', (invalid, 'agent'))
        assert api.post('/api/v1/agent/selection/agent/clear', {'expected_revision': 1})[1]['revision'] == 2
        assert api.get('/api/v1/agent/selection/agent')[1] == {'session_id': '', 'revision': 2}
        assert api.get('/api/v1/agent/sessions/' + foreign)[0] == 200
    finally:
        server.stop()
