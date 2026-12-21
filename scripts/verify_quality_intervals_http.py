from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

from verify_release_alignment import Worker, http

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from jiuri.db import Database
from jiuri.tasks.store import TaskStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path, required=True)
    args = parser.parse_args()
    lab = args.lab.resolve()
    if not lab.is_relative_to(ROOT / 'artifacts'):
        raise SystemExit('Use a new artifacts lab')
    lab.mkdir(parents=True, exist_ok=False)
    data, media = lab / 'data', lab / 'media'
    data.mkdir()
    media.mkdir()
    config = {'output_dir': str(media)}
    for section in ('llm', 'vlm', 'tts', 'video'):
        config[section] = {'api_key': '', 'api_key2': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    (data / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    sample = media / 'middle-interval.mp4'
    shutil.copy2(ROOT / 'artifacts/quality-interval-middle-study-20261117/middle-interval.mp4', sample)
    inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    tasks = [('task_interval_sample', sample), *[(f"task_real_{item['index']}", Path(item['path'])) for item in inputs]]
    database = Database(data / 'tasks.db')
    try:
        store = TaskStore(database)
        for task_id, source in tasks:
            store.create({'task_id': task_id, 'client_request_id': task_id, 'type': 'mix',
                'state': 'succeeded', 'stage': 'done', 'progress': 100,
                'request': {'type': 'mix'}, 'result': {'output_files': [str(source)]},
                'output_dir': str(source.parent), 'created_at': '2026-11-17T05:00:00+08:00'})
    finally:
        database.close()
    worker = Worker(args.exe.resolve(), data, lab / 'worker.log', 90)
    report = {'ok': False, 'supplier_calls': 0, 'scope': 'registered fixture and real-input inspection', 'reports': {}}
    try:
        ready = worker.start()
        report['build_id'] = ready['buildId']
        def call(method, task_id):
            status, value = http(method, ready['baseUrl'].rstrip('/') + f'/api/v1/tasks/{task_id}/outputs/0/quality',
                                 ready['sessionToken'], timeout=360)
            assert status == 200, (status, value)
            return value
        for task_id, source in tasks:
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            result = call('POST', task_id)['report']
            assert result['decode']['ok']
            assert result['sha256'] == result['intervals']['source_sha256'] == before
            for kind in ('black', 'silence'):
                stage = result['intervals'][kind]
                assert stage['status'] == 'completed', stage
                if task_id == 'task_interval_sample':
                    assert len(stage['ranges']) == 1
                    assert abs(stage['ranges'][0]['start'] - 2) <= .1
                    assert abs(stage['ranges'][0]['end'] - 4) <= .1
                else:
                    assert stage['ranges'] == []
            assert hashlib.sha256(source.read_bytes()).hexdigest() == before
            report['reports'][task_id] = result
        worker.stop()
        worker = Worker(args.exe.resolve(), data, lab / 'worker-restart.log', 90)
        ready = worker.start()
        for task_id, source in tasks:
            saved = call('GET', task_id)
            assert saved['status'] == 'verified'
            assert saved['report'] == report['reports'][task_id]
        report.update(ok=True, persisted_after_restart=True, inputs_unchanged=True)
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        worker.stop()
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'ok': report['ok'], 'build_id': report.get('build_id'),
            'reports': len(report['reports']), 'error': report.get('error')}))


if __name__ == '__main__':
    main()
