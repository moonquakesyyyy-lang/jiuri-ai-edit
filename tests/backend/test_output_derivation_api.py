import json
import socket

from fastapi import FastAPI
from fastapi.testclient import TestClient

from jiuri.agent_session_api import create_agent_session_router
from test_creation_flow_safety import creation
from test_output_derivation import seed

CONNECT = socket.socket.connect


def test_opaque_source_version_preserves_large_file_identity_in_browser_roundtrip(creation, monkeypatch):
    def loopback_only(stream, address):
        assert address[0] in ('127.0.0.1', '::1')
        return CONNECT(stream, address)
    monkeypatch.setattr(socket.socket, 'connect', loopback_only)
    seed(creation)
    app = FastAPI()
    app.include_router(create_agent_session_router(creation.sessions.ctx))
    prefix = f'/api/v1/agent/sessions/{creation.sid}/output-derivation'
    with TestClient(app) as api:
        prepared = api.post(prefix + '/prepare', json={'parent_task_id': 'parent-task', 'output_index': 1})
        assert prepared.status_code == 200, prepared.text
        version = prepared.json()['source_version']
        assert isinstance(version, str)
        assert json.loads(version)['source_assets']['asset-safety']['media']['mtime_ns'] > 2**53
        body = {'parent_task_id': 'parent-task', 'output_index': 1, 'source_version': version,
                'base_plan_revision': 0, 'replace_existing_plan': False, 'client_request_id': 'opaque-proof'}
        saved = api.post(prefix + '/plan', json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()['plan']['revision'] == 1
        assert api.post(prefix + '/plan', json=body).json() == saved.json()
        for invalid in (json.loads(version), '{', 'x' * 131073,
                        '{"invalid":NaN}', '{"invalid":Infinity}', '{"invalid":1e999}',
                        '[' * 2000 + '0' + ']' * 2000, '汉' * 50000):
            before = creation.sessions.db._conn.total_changes
            failed = api.post(prefix + '/plan', json={**body, 'source_version': invalid})
            assert failed.status_code == 422
            assert creation.sessions.db._conn.total_changes == before
