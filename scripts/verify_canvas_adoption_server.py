from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ['JIURI_CANVAS_LAB']).resolve()
if not LAB.is_relative_to((ROOT / 'artifacts').resolve()) or LAB.exists():
    raise SystemExit('Use a new directory inside artifacts')
LAB.mkdir(parents=True)
network_blocks = []


def write(name, value):
    (LAB / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def local_network(event, args):
    if event in ('socket.connect', 'socket.sendto'):
        address = args[1]
        host = address[0] if isinstance(address, tuple) else str(address)
    elif event in ('socket.getaddrinfo', 'socket.gethostbyname'):
        host = args[0]
    else:
        return
    if host not in ('127.0.0.1', 'localhost', '::1', '::ffff:127.0.0.1'):
        network_blocks.append({'event': event, 'host': str(host)})
        write('network-blocks.json', network_blocks)
        raise OSError('Acceptance allows loopback network only')


os.environ.update(JIURI_DATA_DIR=str(LAB / 'data'), BCH_STORE_DIR=str(LAB / 'legacy-data'),
                  JIURI_UPDATE_DISABLE='1', BCH_AUTO_BROWSER='0', JR_NO_BROWSER='1')
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT)]
sys.addaudithook(local_network)
from desktop.proxy_env import sanitize_no_proxy_env
sanitize_no_proxy_env(os.environ)
from jiuri.server import JiuriService
from jiuri.engine.ffmpeg import FFmpegRunner
from tests.backend.conftest import make_clip
from jiuri.project_space_service import ProjectSpaceService


service = None
try:
    source = make_clip(LAB / 'materials' / '图书工作区验收.mp4', seconds=4, size='320x256')
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    service = JiuriService(data_dir=str(LAB / 'data'), token='canvas-adoption-local-only')
    service.settings.update({'output_dir': str(LAB / 'outputs'), 'theme': 'light'})
    service.start()
    sessions = service.ctx.agent_sessions
    sid = sessions.create_session('agent', material_root=str(source.parent), output_dir=str(LAB / 'outputs'))['session']['session_id']
    asset = service.assets.import_paths([str(source)])['assets'][0]
    sessions._store_manifest(sid, {'files': [asset], 'errors': [], 'normalized_root': str(source.parent)})
    sessions._add_message(sid, 'user', '检查这条图书素材，制作两秒竖屏预览。', '', 'canvas-seed')
    sessions._creation_briefs().save(sid, {'schema_version': 1, 'workflow': 'mix', 'title': '浅色创作验收',
        'objective': '核对素材镜头与预览', 'output_count': 1, 'target_duration_seconds': 2, 'aspect_ratio': '9:16'},
        0, 'canvas-brief')

    def tool(name, args, run_id='canvas-seed'):
        response = sessions.call_tool(sid, name, args, run_id=run_id, origin='ui')
        if not response.get('ok'):
            raise RuntimeError(json.dumps(response, ensure_ascii=False))
        return response['result']

    tool('propose_plan', {'mode': 'shots', 'options': {'width': 320, 'height': 568, 'fps': 15,
        'target_duration_seconds': 2, 'output_count': 1}, 'shots': [{'asset_id': asset['asset_id'],
        'source_start_seconds': 0, 'source_end_seconds': 2}], 'rationale': '本地验收素材片段'})
    preview = tool('render_preview', {'seconds': 2})
    if preview.get('requires_confirmation'):
        confirmation = preview['confirmation']
        preview = sessions.confirm(sid, confirmation['confirmation_id'], 'approve', confirmation['digest'])['result']
    task_id = preview['task_id']
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        task = service.manager.snapshot(task_id)
        if task['state'] in ('succeeded', 'failed', 'cancelled'):
            break
        time.sleep(.15)
    if task['state'] != 'succeeded':
        raise RuntimeError(json.dumps(task, ensure_ascii=False))
    sessions.recover_task_results()
    tool('inspect_video', {'asset_id': asset['asset_id'], 'max_shots': 3}, 'canvas-inspection')
    from jiuri.tasks.history import TaskHistoryService
    category_client = f'upgrade-canvas-{os.getpid()}'
    draft_content = {'schema_version': 1, 'title': '验收知识固定版本', 'synopsis': '材料引用测试', 'audience': '学生',
        'purpose': '阅读推广', 'style': '克制', 'script': '打开阅读之门。',
        'episodes': [{'episode_id': 'e1', 'order': 1, 'title': '阅读', 'content': '打开阅读之门。', 'synopsis': '开始'}],
        'characters': [{'character_id': 'c1', 'name': '学生', 'appearance': '校服', 'role': '主角', 'reference_asset_ids': []}],
        'scenes': [{'scene_id': 's1', 'name': '书房', 'description': '明亮书房', 'lighting': '自然', 'reference_asset_ids': []}],
        'shots': [{'shot_id': 'sh1', 'episode_id': 'e1', 'order': 1, 'character_ids': ['c1'], 'scene_id': 's1',
            'duration_seconds': 2, 'visual_prompt': '打开书', 'video_prompt': '镜头推进', 'dialogue': '', 'voiceover': '',
            'continuity': '', 'source_asset_ids': [asset['asset_id']]}]}
    from jiuri.skill_service import SkillService
    skills = SkillService(service.db)
    skills.save({'title': '验收剪辑技能', 'content': '围绕图书章节组织镜头。'}, None)
    listing = skills.list()
    skill = next(item for item in listing['skills'] if item['kind'] == 'text' and item['active']['title'] == '验收剪辑技能')
    skills.set_state(skill['skill_id'], {'enabled': True, 'expected_state_revision': skill['state_revision']})
    skills.pin_run(sid, 'canvas-undo')
    plan_revision = sessions.current_plan(sid)['revision']
    tool('edit_shots', {'base_plan_revision': plan_revision, 'operations': [
        {'op': 'retime', 'shot_index': 0, 'source_start_seconds': 1, 'source_end_seconds': 3}]}, 'canvas-undo')
    plan_revision = sessions.current_plan(sid)['revision']
    tool('edit_shots', {'base_plan_revision': plan_revision, 'operations': [
        {'op': 'retime', 'shot_index': 0, 'source_start_seconds': 0, 'source_end_seconds': 2}]}, 'canvas-undo')
    sessions._update(sid, last_run_id='canvas-undo')
    sessions._update(sid, last_run_id='canvas-undo')
    from fastapi.testclient import TestClient
    with TestClient(service.app) as client:
        headers = {'Authorization': 'Bearer ' + service.token}
        backup = client.post('/api/v1/upgrade/backup', headers=headers)
        if backup.status_code != 200 or not backup.json().get('verified'):
            raise RuntimeError('本地升级备份准备失败：' + backup.text)
        blocked = client.post('/api/v1/task-categories', headers=headers,
            json={'name': '升级写入门禁验证', 'client_request_id': category_client})
        error = blocked.json().get('detail') or blocked.json().get('error') or {}
        if blocked.status_code != 503 or error.get('code') != 'E_UPGRADE_PREPARING':
            raise RuntimeError('升级准备期间写入门禁未生效：' + blocked.text)
        cancelled = client.post('/api/v1/upgrade/cancel', headers=headers)
        if cancelled.status_code != 200 or not cancelled.json().get('resumed'):
            raise RuntimeError('取消升级后服务未恢复：' + cancelled.text)
        resumed = client.post('/api/v1/task-categories', headers=headers,
            json={'name': '升级写入门禁验证', 'client_request_id': category_client})
        if resumed.status_code != 200:
            raise RuntimeError('取消升级后的写入仍被阻止：' + resumed.text)
        write('upgrade-smoke.json', {'backup': backup.json(), 'blocked_status': blocked.status_code,
            'blocked_code': error['code'], 'cancelled': cancelled.json(),
            'resumed_write_status': resumed.status_code, 'paidCalls': 0})
    projects = ProjectSpaceService(service.ctx)
    projects.rename(sid, '浅色创作验收', 1)
    sessions.select_session('agent', sid, 0)
    output = task['result']['output_files'][0]
    output = output['path'] if isinstance(output, dict) else output
    FFmpegRunner().verify_video(output)
    write('server.json', {'base': service.base_url, 'token': service.token, 'sessionId': sid,
        'assetId': asset['asset_id'], 'taskId': task_id, 'source': str(source), 'sourceSha256': source_hash,
        'output': output, 'pid': os.getpid(), 'lab': str(LAB)})
    print(json.dumps({'base': service.base_url, 'lab': str(LAB)}, ensure_ascii=False), flush=True)
    while not (LAB / 'stop').exists():
        time.sleep(.3)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
finally:
    if service:
        service.stop()
    write('server-complete.json', {'stopped': True, 'networkBlocks': network_blocks, 'paidCalls': 0})
