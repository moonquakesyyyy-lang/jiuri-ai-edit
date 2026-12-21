from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from verify_release_alignment import Worker, http

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from jiuri.db import Database


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--exe', required=True)
    parser.add_argument('--lab', required=True)
    args = parser.parse_args()
    lab, executable = Path(args.lab).resolve(), Path(args.exe).resolve()
    if not lab.is_relative_to(ROOT / 'artifacts') or lab.exists():
        raise SystemExit('Use a new lab under artifacts')
    lab.mkdir(parents=True)
    data_dir = lab / 'data'
    data_dir.mkdir()
    output_dir = lab / 'outputs'
    output_dir.mkdir()
    output = output_dir / 'generated-fixture.mp4'
    output.write_bytes(b'controlled task output for cleanup verification')
    database = Database(data_dir / 'tasks.db')
    database.execute('INSERT INTO tasks(task_id,client_request_id,type,state,request,result,output_dir,created_at) '
                     'VALUES(?,?,?,?,?,?,?,?)', ('task_history_package', 'history-package-request', 'mix', 'succeeded', '{}',
                     json.dumps({'output_files': [str(output)]}), str(output_dir), '2026-11-14T01:00:00+08:00'))
    database.execute('DROP TABLE task_history')
    database.execute('DROP TABLE task_categories')
    database.execute("UPDATE schema_meta SET value='16' WHERE key='schema_version'")
    before = tuple(database.query_one("SELECT * FROM tasks WHERE task_id='task_history_package'"))
    database.close()
    worker = Worker(executable, data_dir, lab / 'worker.log', 60)
    report = {'ok': False, 'checks': [], 'executable_sha256': hashlib.sha256(executable.read_bytes()).hexdigest()}

    def checked(name, condition):
        report['checks'].append({'name': name, 'ok': bool(condition)})
        if not condition:
            raise AssertionError(name)

    try:
        ready = worker.start()
        base, token = ready['baseUrl'], ready['sessionToken']

        def call(method, endpoint, body=None):
            status, result = http(method, base + '/api/v1' + endpoint, token, body)
            if status != 200:
                raise AssertionError(f'{method} {endpoint}: {status}')
            return result

        category = call('POST', '/task-categories', {'name': '安装版分类验证', 'client_request_id': 'worker-create'})
        checked('category_creation', bool(category['category_id']))
        call('PUT', '/tasks/category', {'task_ids': ['task_history_package'], 'category_id': category['category_id']})
        listing = call('GET', '/tasks?category_id=' + category['category_id'])
        checked('category_filter', listing['total'] == 1 and listing['tasks'][0]['category_name'] == category['name'])
        result = call('DELETE', '/tasks/task_history_package?remove_outputs=true')
        checked('output_cleanup', result['removed_files'] == [str(output)] and not output.exists())
        checked('record_hidden', call('GET', '/tasks')['total'] == 0)
        checked('execution_ledger_kept', call('GET', '/tasks/task_history_package')['history_hidden'] is True)
        checked('deletion_replay', call('DELETE', '/tasks/task_history_package?remove_outputs=true') == result)
        worker.stop()
        worker = Worker(executable, data_dir, lab / 'restarted-worker.log', 60)
        ready = worker.start()
        base, token = ready['baseUrl'], ready['sessionToken']
        checked('restart_categories', call('GET', '/task-categories')['categories'][0]['category_id'] == category['category_id'])
        checked('restart_hidden_record', call('GET', '/tasks')['total'] == 0)
        checked('restart_replay', call('DELETE', '/tasks/task_history_package?remove_outputs=true') == result)
        worker.stop()
        with sqlite3.connect(data_dir / 'tasks.db') as connection:
            checked('schema_16_to_17', connection.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == '17')
            checked('original_task_row_preserved', connection.execute("SELECT * FROM tasks WHERE task_id='task_history_package'").fetchone() == before)
        report['ok'] = True
    finally:
        worker.stop()
        (lab / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'ok': report['ok'], 'checks': len(report['checks'])}))


if __name__ == '__main__':
    main()
