"""Isolated real-process session-selection restart evidence; no GUI claims.

Run: python tests/integration/session_restart_http_evidence.py
Creates a unique evidence/data directory, never deletes pre-existing data.
"""
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'docs/evidence/repair-round3/repair3-20261029-212000/session-restart'
run = BASE / ('run-' + uuid.uuid4().hex)
run.mkdir(parents=True, exist_ok=False)
data = run / 'data'
data.mkdir()
children = []
blocker = None
result = {'status': 'FAIL', 'data_root': str(data), 'assertions': [], 'processes': [], 'gui_tested': False}

def check(name, condition, detail=None):
    result['assertions'].append({'name': name, 'pass': bool(condition), 'detail': detail})
    if not condition:
        raise AssertionError(name + ': ' + str(detail))

def start():
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT / 'backend')
    env['JIURI_DATA_DIR'] = str(data)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    p = subprocess.Popen([sys.executable, '-u', '-m', 'jiuri', '--host', '127.0.0.1', '--port', '0', '--data-dir', str(data)], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
    children.append(p)
    record = {'pid': p.pid}
    result['processes'].append(record)
    q = queue.Queue()
    threading.Thread(target=lambda: q.put(p.stdout.readline()), daemon=True).start()
    try:
        line = q.get(timeout=30)
        info = json.loads(line)
    except Exception as exc:
        raise RuntimeError('backend bootstrap failed, pid=%s, exit=%s' % (p.pid, p.poll())) from exc
    check('bootstrap_data_root', Path(info['dataDir']).resolve() == data.resolve())
    record['port'] = int(info['baseUrl'].rsplit(':', 1)[1])
    return p, info

def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=10)
    return p.returncode

def request(info, method, path, body=None, token=None):
    raw = None if body is None else json.dumps(body).encode()
    headers = {'Authorization': 'Bearer ' + (info['token'] if token is None else token)}
    if raw is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(info['baseUrl'] + path, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())

try:
    first, a = start()
    status, created = request(a, 'POST', '/api/v1/agent/sessions', {'workspace': 'agent', 'output_dir': str(data / 'output')})
    check('create_session_http_200', status == 200, status)
    sid = created['session']['session_id']
    result['session_id'] = sid
    status, initial = request(a, 'GET', '/api/v1/agent/selection/agent')
    check('selection_initial_revision', status == 200 and initial == {'session_id': '', 'revision': 0}, initial)
    status, body = request(a, 'PUT', '/api/v1/agent/selection/agent', {'session_id': sid, 'expected_revision': initial['revision']})
    check('select_session_http_200', status == 200, status)
    status, body = request(a, 'GET', '/api/v1/agent/selection/agent')
    check('selection_before_restart', status == 200 and body.get('session_id') == sid and body.get('revision') == 1, body)
    # 过期版本必须被拒，且不能覆盖已有选择（防两个窗口互相抹掉）
    status, stale = request(a, 'PUT', '/api/v1/agent/selection/agent',
                            {'session_id': sid, 'expected_revision': 0})
    check('stale_put_rejected', status == 409 and stale['detail']['code'] == 'E_SELECTION_CONFLICT', stale)
    status, stale = request(a, 'POST', '/api/v1/agent/selection/agent/clear',
                            {'expected_revision': 0})
    check('stale_clear_rejected', status == 409 and stale['detail']['code'] == 'E_SELECTION_CONFLICT', stale)
    status, still = request(a, 'GET', '/api/v1/agent/selection/agent')
    check('stale_write_did_not_change_selection', still.get('session_id') == sid and still.get('revision') == 1, still)
    status, events_before = request(a, 'GET', '/api/v1/agent/sessions/' + sid + '/events')
    check('history_exists_before_restart', status == 200 and events_before.get('count', 0) > 0, events_before.get('count'))
    result['processes'][0]['exit_code'] = stop(first)
    check('old_process_exited', first.poll() is not None)
    old_port = result['processes'][0]['port']
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    blocker.bind(('127.0.0.1', old_port))
    blocker.listen(1)
    check('old_port_occupied_by_test', blocker.getsockname()[1] == old_port, old_port)
    second, b = start()
    check('new_pid_and_port_and_token', second.pid != first.pid and a['baseUrl'] != b['baseUrl'] and a['token'] != b['token'], {'old_pid': first.pid, 'new_pid': second.pid, 'old_port': old_port, 'new_port': result['processes'][1]['port']})
    status, body = request(b, 'GET', '/api/v1/agent/selection/agent', token=a['token'])
    check('old_token_rejected', status == 401, status)
    status, body = request(b, 'GET', '/api/v1/agent/selection/agent')
    check('selection_restored_with_new_token', status == 200 and body.get('session_id') == sid and body.get('revision') == 1, body)
    current_revision = body['revision']
    status, snapshot = request(b, 'GET', '/api/v1/agent/sessions/' + sid)
    check('session_snapshot_restored', status == 200 and snapshot.get('session', {}).get('session_id') == sid, status)
    status, body = request(b, 'POST', '/api/v1/agent/selection/agent/clear', {'expected_revision': current_revision})
    check('explicit_clear_http_200', status == 200, status)
    status, body = request(b, 'GET', '/api/v1/agent/selection/agent')
    check('selection_cleared', status == 200 and body.get('session_id') == '', body)
    status, snapshot = request(b, 'GET', '/api/v1/agent/sessions/' + sid)
    check('session_preserved_after_clear', status == 200 and snapshot.get('session', {}).get('session_id') == sid, status)
    status, events_after = request(b, 'GET', '/api/v1/agent/sessions/' + sid + '/events')
    check('history_preserved_after_clear', status == 200 and events_after == events_before, {'before_count': events_before.get('count'), 'after_count': events_after.get('count')})
    result['status'] = 'PASS'
except Exception as exc:
    result['error'] = '%s: %s' % (type(exc).__name__, exc)
finally:
    if blocker is not None:
        blocker.close()
    for i, p in enumerate(children):
        result['processes'][i]['exit_code'] = stop(p)
        if p.stdout:
            p.stdout.close()
    (run / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'evidence': str(run / 'result.json'), **result}, ensure_ascii=False, indent=2))
sys.exit(0 if result['status'] == 'PASS' else 1)
