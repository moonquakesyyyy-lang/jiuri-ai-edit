"""Run the shared audio panel against the source backend and real FFmpeg."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ['JIURI_VERIFY_LAB']).resolve()
assert not LAB.exists(), 'Use a new evidence directory'
LAB.mkdir(parents=True)
sys.path.insert(0, str(ROOT / 'backend'))
from jiuri.server import JiuriService
from jiuri.engine.ffmpeg import FFmpegRunner, find_tools


class LocalModel:
    def agent_status(self):
        return {'ready': True, 'configured': True}

    def request(self, path, method='GET', body=None, **kwargs):
        assert path == '/api/ai/chat'
        state = json.loads(body['system'].split('当前会话真实状态：', 1)[1])
        if state.get('tool_feedback'):
            reply = {'reply': '已准备原声保留预设，请核对参数后开始处理。'}
        else:
            reply = {'tool_calls': [{'tool': 'prepare_audio_post', 'args': {'preset': 'original'}}]}
        return {'reply': json.dumps(reply, ensure_ascii=False)}


service = JiuriService(data_dir=str(LAB / 'data'), token='local-audio-verification')
service.ctx.agent_sessions._intent_gateway = lambda: LocalModel()
report = {'ok': False, 'paidCalls': 0}
try:
    service.start()
    sessions = service.ctx.agent_sessions
    sid = sessions.create_session('agent', str(ROOT / '.pytest-media/素材 测试'))['session']['session_id']
    sessions.select_session('agent', sid, 0)
    inspected = sessions.call_tool(sid, 'inspect_materials', {})
    assert inspected['ok'], inspected
    asset = next(item for item in sessions._row(sid)['asset_manifest']['assets']
                 if item['name'] == '视频 一.mp4')
    proposed = sessions.call_tool(sid, 'propose_plan', {'mode': 'strategy', 'options': {
        'target_duration_seconds': 3, 'output_count': 1, 'width': 320, 'height': 256,
        'fps': 15, 'golden_three_seconds': False, 'shuffle_shots': False, 'micro_zoom': False},
        'shots': [{'asset_id': asset['asset_id'], 'source_start_seconds': 0, 'source_end_seconds': 3}]})
    assert proposed['ok'], proposed
    service.settings.update({'output_dir': str(LAB / 'outputs')})
    sessions._update(sid, output_dir=str(LAB / 'outputs'))
    config = {'base': service.base_url, 'sessionId': sid, 'browser': str(ROOT /
        'legacy/vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe')}
    (LAB / 'server.json').write_text(json.dumps(config), encoding='utf-8')
    subprocess.run(['node', str(ROOT / 'scripts/verify_agent_audio.cjs')], cwd=ROOT,
        env=os.environ.copy(), check=True, timeout=180)
    ui = json.loads((LAB / 'audio-ui.json').read_text(encoding='utf-8'))
    assert ui['ok'] and ui['response']['done'] == 1 and not ui['response']['failed'], ui
    runner = FFmpegRunner()
    ffmpeg, _ = find_tools()
    report['videos'] = []
    for item in ui['response']['processed']:
        output = Path(item['output'])
        source = Path(item['input'])
        assert output != source and output.is_file()
        assert hashlib.sha256(source.read_bytes()).hexdigest() == ui['sourceHashes'][str(source)]
        subprocess.run([ffmpeg, '-v', 'error', '-i', str(output), '-f', 'null', '-'],
            check=True, timeout=60, capture_output=True)
        probe = runner.probe(output)
        report['videos'].append({'path': str(output), 'duration': probe.duration,
            'loudness': item['loudness_after'], 'target': item['loudness_target'],
            'loudnessOk': item['loudness_ok'], 'sourcePreserved': True, 'fullyDecoded': True})
        assert item['loudness_ok'] is True, item
    report['ok'] = True
finally:
    port = service.port
    service.stop()
    with socket.socket() as check:
        report['portReleased'] = check.connect_ex(('127.0.0.1', port)) != 0
    (LAB / 'artifacts-verified.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(report, ensure_ascii=False))
