"""Exercise retry generations through source HTTP against an isolated ledger."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
from threading import Barrier
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def stamp():
    return datetime.now(timezone.utc).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--fixture', type=Path, default=ROOT / 'artifacts/quality-interval-middle-study-20261117/middle-interval.mp4')
    args = parser.parse_args()
    lab = args.lab.resolve()
    artifacts = (ROOT / 'artifacts').resolve()
    if not lab.is_relative_to(artifacts) or lab == artifacts or lab.exists():
        raise SystemExit('Use a new lab strictly inside repository artifacts')
    fixture = args.fixture.resolve(strict=True)
    if not fixture.is_file() or fixture.suffix.lower() != '.mp4':
        raise SystemExit('A local MP4 fixture is required')
    lab.mkdir(parents=True, exist_ok=False)
    data, media = lab / 'data', lab / 'media'
    data.mkdir()
    media.mkdir()
    source = media / 'retry-source.mp4'
    report = {'ok': False, 'scope': 'source controlled ledger', 'supplier_calls': 0,
              'render_worker': False, 'started_at': stamp(), 'checks': [], 'requests': []}
    service = None
    originals = {}
    parents = {}
    prior_data = os.environ.get('JIURI_DATA_DIR')
    try:
        originals[str(fixture)] = checksum(fixture)
        shutil.copy2(fixture, source)
        originals[str(source)] = checksum(source)
        config = {'output_dir': str(lab / 'outputs')}
        for name in ('llm', 'vlm', 'tts', 'video'):
            config[name] = {'api_key': '', 'api_key2': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
        (data / 'config.json').write_text(json.dumps(config), encoding='utf-8')
        os.environ['JIURI_DATA_DIR'] = str(data)
        sys.path.insert(0, str(ROOT / 'backend'))
        from jiuri import validation
        from jiuri.engine.ffmpeg import FFmpegRunner
        from jiuri.server import JiuriService
        from jiuri.version import BUILD_ID

        evidence_files = ['backend/jiuri/api.py', 'backend/jiuri/tasks/manager.py',
                          'backend/jiuri/tasks/store.py', 'backend/jiuri/validation.py',
                          'scripts/verify_task_retry_recovery.py']
        report['source_hashes'] = {name: checksum(ROOT / name) for name in evidence_files}
        report['build_id'] = BUILD_ID
        info = FFmpegRunner().verify_video(source, min_duration=5.8)
        assert 5.8 <= info.duration <= 6.3, 'Use a six-second fixture'
        report['fixture'] = {'path': str(source), 'duration': info.duration, 'sha256': checksum(source)}

        def start():
            instance = JiuriService(data_dir=str(data), token=secrets.token_urlsafe(32), start_worker=False)
            try:
                instance.start()
                assert instance.manager._worker is None
                database_path = instance.db.query_one('PRAGMA database_list')['file']
                assert Path(database_path).resolve() == (data / 'tasks.db').resolve()
            except BaseException:
                instance.stop()
                raise
            return instance

        def count():
            return service.db.query_one('SELECT COUNT(*) AS total FROM tasks')['total']

        def post(parent_id, request_id):
            route = f'/api/v1/tasks/{parent_id}/retry'
            request = urllib.request.Request(service.base_url.rstrip('/') + route,
                data=json.dumps({'client_request_id': request_id}).encode(), method='POST',
                headers={'Authorization': 'Bearer ' + service.token, 'Content-Type': 'application/json'})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(request, timeout=30) as response:
                    status, body = response.status, json.load(response)
            except urllib.error.HTTPError as error:
                status, body = error.code, json.load(error)
            report['requests'].append({'method': 'POST', 'path': route, 'status': status,
                                       'task_id': body.get('task_id'), 'code': (body.get('detail') or {}).get('code')
                                       if isinstance(body.get('detail'), dict) else None})
            return status, body

        def seed(parent_id):
            request = validation.normalize_request({'type': 'replicate', 'schema_version': 1,
                'client_request_id': 'original-' + parent_id,
                'inputs': {'asset_ids': [asset['asset_id']], 'reference_asset_id': None, 'shot_mapping': [{
                    'shot_id': 'one', 'source_asset_id': asset['asset_id'], 'source_start_seconds': 0,
                    'source_end_seconds': 2, 'reference_start_seconds': 0, 'reference_end_seconds': 2}]},
                'options': {'width': 320, 'height': 256, 'fps': 20, 'target_duration_seconds': 2},
                'output_dir': str(lab / 'outputs' / parent_id)})
            service.manager.store.create({'task_id': parent_id, 'client_request_id': request['client_request_id'],
                'type': 'replicate', 'state': 'failed', 'stage': 'failed', 'request': request,
                'result': None, 'error': {'code': 'E_ENGINE', 'message': 'controlled parent failure'},
                'output_dir': request['output_dir'], 'created_at': stamp()})
            parents[parent_id] = deepcopy(request)
            return request

        def legacy_child(parent_id, request_id):
            request = deepcopy(parents[parent_id])
            request['client_request_id'] = 'task-retry:' + hashlib.sha256(
                json.dumps([parent_id, request_id], separators=(',', ':')).encode()).hexdigest()[:53]
            child_id = 'legacy-child-' + parent_id
            service.manager.store.create({'task_id': child_id, 'client_request_id': request['client_request_id'],
                'type': 'replicate', 'state': 'queued', 'stage': 'queued', 'request': request, 'result': None,
                'output_dir': request['output_dir'], 'created_at': stamp()})
            return child_id

        service = start()
        asset = service.assets.import_paths([str(source)])['assets'][0]
        seed('parent-concurrent')
        barrier = Barrier(2)

        def simultaneous(request_id):
            barrier.wait(timeout=10)
            return post('parent-concurrent', request_id)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(simultaneous, ('first-click', 'other-client-click')))
        assert sorted(status for status, _ in results) == [200, 201], results
        child_ids = {body['task_id'] for _, body in results}
        assert len(child_ids) == 1 and count() == 2, 'Distinct clicks created multiple child tasks'
        child_id = next(iter(child_ids))
        child_request = deepcopy(service.manager.store.get(child_id)['request'])
        report['checks'].append({'name': 'concurrent_different_ids_same_child', 'ok': True, 'child_id': child_id})

        service.stop()
        service = None
        service = start()
        child = service.manager.store.get(child_id)
        assert child['state'] == 'failed' and child['error']['code'] == 'E_INTERRUPTED', child
        assert child['request'] == child_request and service.manager._queue.empty()
        before = count()
        status, restored = post('parent-concurrent', 'after-restart-new-id')
        assert status == 200 and restored['task_id'] == child_id and count() == before, restored
        report['checks'].append({'name': 'restart_new_id_recovers_interrupted_child', 'ok': True,
                                 'child_id': child_id, 'state': restored['state']})
        status, descendant = post(child_id, 'next-generation')
        assert status == 201 and descendant['task_id'] not in ('parent-concurrent', child_id)
        assert count() == before + 1
        assert service.manager.store.get(child_id)['request'] == child_request
        report['checks'].append({'name': 'retry_child_creates_next_generation', 'ok': True,
                                 'task_id': descendant['task_id']})

        seed('parent-legacy-exact')
        legacy_id = legacy_child('parent-legacy-exact', 'original-r50-click')
        before = count()
        status, recovered = post('parent-legacy-exact', 'original-r50-click')
        assert status == 200 and recovered['task_id'] == legacy_id and count() == before, recovered
        report['checks'].append({'name': 'r50_exact_id_recovers_original_child', 'ok': True, 'child_id': legacy_id})

        seed('parent-legacy-lost')
        legacy_id = legacy_child('parent-legacy-lost', 'lost-r50-click')
        before = count()
        status, blocked = post('parent-legacy-lost', 'new-id-without-old-click')
        assert status == 409 and count() == before, blocked
        report['checks'].append({'name': 'r50_lost_id_candidate_blocks_new_child', 'ok': True,
                                 'legacy_child_id': legacy_id, 'detail': blocked.get('detail')})
        for parent_id, request in parents.items():
            assert service.manager.store.get(parent_id)['request'] == request, parent_id
        assert service.manager._worker is None
        if (lab / 'outputs').exists():
            assert not list((lab / 'outputs').rglob('*.mp4'))
        report['checks'].append({'name': 'parent_requests_unchanged_worker_disabled', 'ok': True})
        report['task_count'] = count()
        report['ledger'] = [dict(row) for row in service.db.query(
            'SELECT task_id,client_request_id,state,stage FROM tasks ORDER BY rowid')]
        report['ok'] = True
    except Exception as error:
        report['error'] = {'type': type(error).__name__, 'message': str(error)}
    finally:
        if service is not None:
            try:
                service.stop()
            except Exception as error:
                report['ok'] = False
                report['stop_error'] = type(error).__name__
        if prior_data is None:
            os.environ.pop('JIURI_DATA_DIR', None)
        else:
            os.environ['JIURI_DATA_DIR'] = prior_data
        report['media'] = []
        for filename, before in originals.items():
            unchanged = Path(filename).is_file() and checksum(filename) == before
            report['media'].append({'path': filename, 'sha256': before, 'unchanged': unchanged})
            if not unchanged:
                report['ok'] = False
        if report.get('source_hashes'):
            report['source_unchanged'] = all(checksum(ROOT / name) == value for name, value in report['source_hashes'].items())
            if not report['source_unchanged']:
                report['ok'] = False
        report['finished_at'] = stamp()
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
