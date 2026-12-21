from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import hashlib
import json

from jiuri.output_quality_api import create_output_quality_router
from jiuri.engine import output_quality


@pytest.fixture
def saved_quality(tmp_path):
    from jiuri.db import Database

    output = tmp_path / 'saved.mp4'
    output.write_bytes(b'local saved output')
    checksum = hashlib.sha256(output.read_bytes()).hexdigest()
    database = Database(tmp_path / 'saved.db')
    report = {'sha256': checksum, 'decode': {'ok': True}, 'scope': 'technical_only'}
    database.execute('INSERT INTO output_quality_reports VALUES(?,?,?,?,?,?)',
                     ('saved', 0, str(output.resolve()), checksum, json.dumps(report), 'stamp'))
    app = FastAPI()
    app.include_router(create_output_quality_router(SimpleNamespace(db=database,
        manager=SimpleNamespace(snapshot=lambda task_id: {'state': 'succeeded',
            'result': {'output_files': [str(output)]}}))))
    with TestClient(app) as api:
        yield SimpleNamespace(api=api, database=database, output=output, report=report,
                              route='/api/v1/tasks/saved/outputs/0/quality')
    database.close()


def client(snapshot):
    app = FastAPI()
    app.include_router(create_output_quality_router(SimpleNamespace(
        manager=SimpleNamespace(snapshot=lambda task_id: snapshot),
        db=SimpleNamespace(execute=lambda *args: None))))
    return TestClient(app)


def test_quality_uses_recorded_path_and_ignores_user_path(monkeypatch):
    seen = []
    monkeypatch.setattr(output_quality, 'inspect_output', lambda path: seen.append(str(path)) or {'scope': 'technical_only', 'sha256': 'hash'})
    with client({'state': 'succeeded', 'result': {'output_files': ['registered.mp4']}}) as api:
        response = api.post('/api/v1/tasks/t/outputs/0/quality', json={'path': 'other.mp4'})
        assert response.status_code == 200
        assert seen == ['registered.mp4']


@pytest.mark.parametrize('state,files,index,status', [
    ('running', ['x.mp4'], 0, 409), ('succeeded', [], 0, 404),
    ('succeeded', ['x.srt'], 0, 422), ('succeeded', ['x.mp4'], -1, 404),
])
def test_rejected_requests_do_not_run_inspection(monkeypatch, state, files, index, status):
    monkeypatch.setattr(output_quality, 'inspect_output', lambda path: pytest.fail('unexpected inspection'))
    with client({'state': state, 'result': {'output_files': files}}) as api:
        assert api.post(f'/api/v1/tasks/t/outputs/{index}/quality').status_code == status


def test_quality_limit_releases_after_failure(monkeypatch):
    def failed(path):
        raise ValueError('invalid')
    monkeypatch.setattr(output_quality, 'inspect_output', failed)
    with client({'state': 'succeeded', 'result': {'output_files': ['x.mp4']}}) as api:
        for count in range(4):
            assert api.post('/api/v1/tasks/t/outputs/0/quality').status_code == 422


def test_saved_report_survives_restart_and_rejects_changed_bytes(tmp_path, monkeypatch):
    import hashlib
    import os
    from jiuri.db import Database

    output = tmp_path / 'output.mp4'
    output.write_bytes(b'controlled-media')
    checksum = hashlib.sha256(output.read_bytes()).hexdigest()
    monkeypatch.setattr(output_quality, 'inspect_output', lambda path: {'sha256': checksum, 'scope': 'technical_only'})
    db_path = tmp_path / 'tasks.db'
    snapshot = {'state': 'succeeded', 'result': {'output_files': [str(output)]}}
    database = Database(db_path)
    def build():
        app = FastAPI()
        app.include_router(create_output_quality_router(SimpleNamespace(db=database,
            manager=SimpleNamespace(snapshot=lambda task_id: snapshot))))
        return TestClient(app)
    route = '/api/v1/tasks/t/outputs/0/quality'
    try:
        with build() as api:
            assert api.get(route).json()['status'] == 'not_checked'
            assert api.post(route).status_code == 200
        database.close()
        database = Database(db_path)
        with build() as api:
            assert api.get(route).json()['status'] == 'verified'
            before = output.stat()
            output.write_bytes(b'X' * before.st_size)
            os.utime(output, ns=(before.st_atime_ns, before.st_mtime_ns))
            result = api.get(route).json()
            assert result == {'status': 'stale', 'report': None}
    finally:
        database.close()


@pytest.mark.parametrize('stored', ['{bad-json', 'null', '[]', '{"sha256":"different"}'])
def test_saved_report_rejects_corrupt_or_mismatched_binding(saved_quality, stored):
    saved_quality.database.execute('UPDATE output_quality_reports SET report_json=?', (stored,))
    response = saved_quality.api.get(saved_quality.route)
    assert response.status_code == 200
    assert response.json() == {'status': 'stale', 'report': None}


def test_saved_report_missing_file_returns_stale(saved_quality):
    saved_quality.output.unlink()
    assert saved_quality.api.get(saved_quality.route).json() == {'status': 'stale', 'report': None}


def test_interval_extension_roundtrips_with_verified_report(saved_quality, monkeypatch):
    report = {**saved_quality.report, 'intervals': {'version': 1,
        'source_sha256': saved_quality.report['sha256'], 'black': {
            'status': 'completed', 'ranges': [{'start': 2.0, 'end': 4.0}]},
        'silence': {'status': 'not_applicable', 'ranges': None}}}
    monkeypatch.setattr(output_quality, 'inspect_output', lambda path: report)
    assert saved_quality.api.post(saved_quality.route).json()['report'] == report
    loaded = saved_quality.api.get(saved_quality.route).json()
    assert loaded['status'] == 'verified' and loaded['report'] == report


def test_changed_file_during_inspection_does_not_replace_saved_report(saved_quality, monkeypatch):
    def inspect(path):
        raise output_quality.EngineError('E_OUTPUT_CHANGED', '检查期间内容变化')
    before = dict(saved_quality.database.query_one('SELECT * FROM output_quality_reports'))
    monkeypatch.setattr(output_quality, 'inspect_output', inspect)
    response = saved_quality.api.post(saved_quality.route)
    assert response.status_code == 422
    assert response.json()['detail']['code'] == 'E_OUTPUT_CHANGED'
    assert dict(saved_quality.database.query_one('SELECT * FROM output_quality_reports')) == before


def test_windows_handle_creation_time_difference_is_not_a_content_change(saved_quality, monkeypatch):
    from jiuri import output_quality_api

    original = output_quality_api.os.fstat
    def windows_stat(descriptor):
        current = original(descriptor)
        return SimpleNamespace(st_dev=current.st_dev, st_ino=current.st_ino,
            st_size=current.st_size, st_mtime_ns=current.st_mtime_ns,
            st_ctime_ns=current.st_ctime_ns - 1)
    monkeypatch.setattr(output_quality_api.os, 'fstat', windows_stat)
    assert saved_quality.api.get(saved_quality.route).json()['status'] == 'verified'


def test_saved_report_timeout_releases_check_slot(saved_quality, monkeypatch):
    monkeypatch.setattr(output_quality, 'HASH_TIMEOUT_SECONDS', -1)
    for _ in range(3):
        assert saved_quality.api.get(saved_quality.route).status_code == 408
    monkeypatch.setattr(output_quality, 'HASH_TIMEOUT_SECONDS', 30)
    assert saved_quality.api.get(saved_quality.route).json()['status'] == 'verified'


def test_quality_limits_simultaneous_inspections_and_recovers(monkeypatch):
    entered = Event()
    release = Event()
    count = []
    def inspect(path):
        count.append(path)
        if len(count) == 2:
            entered.set()
        assert release.wait(5)
        return {'sha256': 'hash'}
    monkeypatch.setattr(output_quality, 'inspect_output', inspect)
    with client({'state': 'succeeded', 'result': {'output_files': ['x.mp4']}}) as api:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(api.post, '/api/v1/tasks/t/outputs/0/quality') for _ in range(2)]
            try:
                assert entered.wait(5)
                assert api.post('/api/v1/tasks/t/outputs/0/quality').status_code == 429
            finally:
                release.set()
            assert all(item.result().status_code == 200 for item in pending)
        assert api.post('/api/v1/tasks/t/outputs/0/quality').status_code == 200
