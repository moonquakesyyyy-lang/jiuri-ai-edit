import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

from verify_release_alignment import Worker, http

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path, required=True)
    args = parser.parse_args()
    lab = args.lab.resolve()
    assert lab.is_relative_to(ROOT / 'artifacts')
    lab.mkdir(parents=True, exist_ok=False)
    data = lab / 'data'
    data.mkdir()
    source = ROOT / 'artifacts/r53-installed-derivation-http-final'
    source_report = json.loads((source / 'report.json').read_text(encoding='utf-8'))
    original_db = source / 'data/tasks.db'
    before_hash = hashlib.sha256(original_db.read_bytes()).hexdigest()
    with sqlite3.connect(original_db.as_uri() + '?mode=ro', uri=True) as origin, sqlite3.connect(data / 'tasks.db') as target:
        origin.backup(target)
    shutil.copy2(source / 'data/config.json', data / 'config.json')
    worker = Worker(args.exe.resolve(), data, lab / 'worker.log', 90)
    report = {'ok': False, 'checks': [], 'scope': 'installed HTTP copied lab; invalid opaque source versions'}
    try:
        ready = worker.start()
        report['build_id'] = ready['buildId']
        sid = source_report['session_id']
        parent = source_report['parent_task_id']
        prefix = ready['baseUrl'].rstrip('/') + f'/api/v1/agent/sessions/{sid}/output-derivation'
        token = ready['sessionToken']
        status, prepared = http('POST', prefix + '/prepare', token, {'parent_task_id': parent, 'output_index': 1}, 120)
        assert status == 200, prepared
        assert isinstance(prepared['source_version'], str)
        with sqlite3.connect(data / 'tasks.db') as database:
            before = database.execute('SELECT COUNT(*) FROM agent_session_plans WHERE session_id=?', (sid,)).fetchone()[0]
        for name, value in [('nan', '{"bad":NaN}'), ('infinity', '{"bad":Infinity}'),
                            ('overflow', '{"bad":1e999}'), ('deep', '[' * 2000 + '0' + ']' * 2000),
                            ('utf8_limit', '汉' * 50000)]:
            status, rejected = http('POST', prefix + '/plan', token, {'parent_task_id': parent, 'output_index': 1,
                'source_version': value, 'base_plan_revision': 3, 'replace_existing_plan': True,
                'client_request_id': 'invalid-' + name})
            assert status == 422 and rejected['detail']['code'] == 'E_OUTPUT_DERIVATION_INPUT', (name, status, rejected)
            report['checks'].append({'name': name, 'status': status})
        with sqlite3.connect(data / 'tasks.db') as database:
            assert database.execute('SELECT COUNT(*) FROM agent_session_plans WHERE session_id=?', (sid,)).fetchone()[0] == before
        assert hashlib.sha256(original_db.read_bytes()).hexdigest() == before_hash
        report.update(ok=True, source_unchanged=True, plans_unchanged=True)
    finally:
        worker.stop()
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report))


if __name__ == '__main__':
    main()
