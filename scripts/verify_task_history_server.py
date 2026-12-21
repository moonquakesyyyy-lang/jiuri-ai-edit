from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ['JIURI_TASK_HISTORY_LAB']).resolve()
if not LAB.is_relative_to(ROOT / 'artifacts') or LAB.exists():
    raise SystemExit('Use a new lab directory under artifacts')
LAB.mkdir(parents=True)
os.environ.update(JIURI_DATA_DIR=str(LAB / 'data'), JIURI_UPDATE_DISABLE='1', BCH_AUTO_BROWSER='0')
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT)]


def loopback_only(event, args):
    address = args[1] if event in ('socket.connect', 'socket.sendto') and len(args) > 1 else None
    host = address[0] if isinstance(address, tuple) else None
    if event in ('socket.getaddrinfo', 'socket.gethostbyname') and args:
        host = args[0]
    if host and str(host) not in ('localhost', '::1') and not str(host).startswith('127.'):
        raise OSError('Only loopback is allowed for the task history lab')


sys.addaudithook(loopback_only)
from jiuri.server import JiuriService
from jiuri.project_space_service import ProjectSpaceService

service = JiuriService(data_dir=str(LAB / 'data'), token='task-history-fixture', start_worker=False)
try:
    sessions = service.ctx.agent_sessions
    projects = ProjectSpaceService(service.ctx)
    project_ids = []
    for title in ('双十一绘本项目', '寒假教辅项目'):
        session_id = sessions.create_session('agent')['session']['session_id']
        projects.rename(session_id, title, 1)
        project_ids.append(session_id)
    for index in range(57):
        task_id = f'task_history_{index:03d}'
        service.ctx.manager.store.create({'task_id': task_id, 'client_request_id': 'fixture-' + task_id,
            'type': 'mix', 'state': 'succeeded', 'stage': 'done', 'progress': 100,
            'request': {}, 'result': {'output_files': []}, 'created_at': f'2026-11-14T02:{index:02d}:00+08:00'})
        if index % 3:
            sessions.append_event(project_ids[index % 2], '', 'execution_result', {'task_id': task_id, 'kind': 'render'})
    service.start()
    config = {'base': service.base_url, 'token': service.token, 'projects': project_ids,
              'stop_file': str(LAB / 'stop'), 'pid': os.getpid()}
    (LAB / 'server.json').write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'base': service.base_url, 'tasks': 57}), flush=True)
    while not (LAB / 'stop').exists():
        time.sleep(.3)
finally:
    service.stop()
    (LAB / 'stopped.json').write_text(json.dumps({'stopped': True}), encoding='utf-8')
