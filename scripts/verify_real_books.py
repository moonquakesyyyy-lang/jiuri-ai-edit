"""Run an isolated, credential-free installed Worker on user-supplied videos."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import time
import argparse

from verify_release_alignment import Worker, http


ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / 'artifacts/real-books-20261116'
OUTPUT = Path.home() / 'Desktop/测试素材验收结果_20261116'
EXE = Path.home() / 'J2/resources/backend/jiuri-backend.exe'
FFMPEG = ROOT / 'tools/ffmpeg/ffmpeg.exe'
FFPROBE = FFMPEG.with_name('ffprobe.exe')


def save(name, value):
    (LAB / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main(cut=None, inputs=None):
    records = json.loads((inputs or LAB / 'inputs.json').read_text(encoding='utf-8-sig'))
    selections = cut['segments'] if cut else [dict(input=record['index'], start=0, end=float(record['duration'])) for record in records]
    data = LAB / 'project-data'
    data.mkdir(exist_ok=False)
    OUTPUT.mkdir(exist_ok=False)
    config = {'output_dir': str(OUTPUT), 'ffmpeg_dir': str(FFMPEG.parent)}
    for section in ('llm', 'vlm', 'tts', 'video'):
        config[section] = {'api_key': '', 'api_key2': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    (data / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    os.environ['JIURI_UPDATE_DISABLE'] = '1'
    for variable in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        os.environ[variable] = 'http://127.0.0.1:9'
    os.environ['NO_PROXY'] = '127.0.0.1,localhost'
    report = {'ok': False, 'model_calls': 0, 'paid_calls': 0,
              'evidence_kind': 'real_user_material_local_render',
              'quality_accepted_by_user': False, 'worker_sha256': checksum(EXE), 'outputs': [], 'checks': []}
    worker = Worker(EXE, data, LAB / 'worker.log', 90)
    try:
        ready = worker.start()
        report['build_id'] = ready['buildId']

        def call(method, path, body=None):
            status, result = http(method, ready['baseUrl'].rstrip('/') + '/api/v1' + path,
                                  ready['sessionToken'], body, 120)
            if status != 200:
                raise RuntimeError(f'{method} {path}: {status}: {str(result)[:800]}')
            return result

        def tool(name, args):
            result = call('POST', prefix + '/tools/' + name, {'args': args})
            if not result.get('ok'):
                raise RuntimeError(str(result))
            return result['result']

        session = call('POST', '/agent/sessions', {'workspace': 'agent',
            'material_root': str(Path(records[0]['path']).parent), 'output_dir': str(OUTPUT)})
        sid = session['session']['session_id']
        report['session_id'] = sid
        prefix = '/agent/sessions/' + sid
        total = round(sum(item['end'] - item['start'] for item in selections), 3)
        call('PUT', prefix + '/creation/brief', {'base_revision': 0, 'client_request_id': 'real-books-brief',
            'content': {'title': cut['title'] if cut else '三条图书素材·完整原声接入验收',
                        'objective': cut['objective'] if cut else '顺序串联三条完整素材，保留原画幅、原声、烧录字幕；验证本地剪辑链。',
                        'constraints': '保留原声与烧录字幕；人工核对句子边界，不生成或改写商品事实。',
                        'workflow': 'mix', 'output_count': 1, 'target_duration_seconds': total, 'aspect_ratio': '9:16'}})
        tool('inspect_materials', {})
        state = call('GET', prefix)
        assets = state['manifest']['assets']
        assert len(assets) == 3
        by_name = {asset['name']: asset for asset in assets}
        shots = []
        for selected in selections:
            record = next(item for item in records if item['index'] == selected['input'])
            asset = by_name[Path(record['path']).name]
            shots.append({'asset_id': asset['asset_id'], 'source_start_seconds': selected['start'],
                          'source_end_seconds': selected['end']})
        plan = tool('propose_plan', {'mode': 'shots', 'shots': shots,
            'options': {'width': 1080, 'height': 1920, 'fps': 30, 'output_count': 1,
                        'target_duration_seconds': total, 'golden_three_seconds': False,
                        'shuffle_shots': False, 'micro_zoom': False},
            'rationale': cut['rationale'] if cut else '人工检查抽帧后采用完整素材顺序串联；镜头表由验收脚本提供，未调用模型。'})['plan']
        save('plan.json', plan)
        assert len(plan['shots']) == len(selections)
        report['checks'].append('selected_intervals_plan')
        for kind, name, args in (
            ('preview', 'render_preview', {'plan_revision': plan['revision'], 'seconds': 10, 'explicit': False}),
            ('render', 'start_render', {'plan_revision': plan['revision']}),
        ):
            before = call('GET', '/tasks?limit=200')['total']
            prepared = tool(name, args)
            assert prepared['requires_confirmation'] is True
            assert call('GET', '/tasks?limit=200')['total'] == before
            confirmation = prepared['confirmation']
            approved = call('POST', prefix + '/confirmations/' + confirmation['confirmation_id'],
                            {'decision': 'approve', 'digest': confirmation['digest']})
            assert approved['ok']
            task_id = approved['result']['task_id']
            print(json.dumps({'stage': kind, 'task_id': task_id}), flush=True)
            deadline = time.monotonic() + 1200
            previous_stage = None
            while time.monotonic() < deadline:
                task = call('GET', '/tasks/' + task_id)
                stage = (task['state'], task.get('stage'))
                if stage != previous_stage:
                    print(json.dumps({'stage': kind, 'state': stage}), flush=True)
                    previous_stage = stage
                if task['state'] in ('succeeded', 'failed', 'cancelled'):
                    break
                time.sleep(2)
            save(kind + '-task.json', task)
            assert task['state'] == 'succeeded', task.get('error')
            raw_path = task['result']['output_files'][0]
            output = Path(raw_path['path'] if isinstance(raw_path, dict) else raw_path)
            probe = json.loads(subprocess.check_output([str(FFPROBE), '-v', 'error', '-show_streams',
                '-show_format', '-of', 'json', str(output)]))
            save(kind + '-probe.json', probe)
            video = next(stream for stream in probe['streams'] if stream['codec_type'] == 'video')
            audio = next(stream for stream in probe['streams'] if stream['codec_type'] == 'audio')
            assert (video['width'], video['height']) == (1080, 1920)
            duration = float(probe['format']['duration'])
            assert abs(duration - (10 if kind == 'preview' else total)) < 0.3
            decoded = subprocess.run([str(FFMPEG), '-nostdin', '-v', 'error', '-xerror', '-i', str(output),
                '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'], capture_output=True, timeout=600)
            (LAB / (kind + '-decode.log')).write_bytes(decoded.stderr)
            assert decoded.returncode == 0
            report['outputs'].append({'kind': kind, 'path': str(output), 'sha256': checksum(output),
                'duration': duration, 'width': video['width'], 'height': video['height'],
                'audio_codec': audio['codec_name'], 'full_decode': True, 'task_id': task_id})
            report['checks'].append(kind + '_confirmation_and_decode')
            save('report.json', report)
        report['inputs_unchanged'] = all(checksum(record['path']) == record['sha256'] for record in records)
        assert report['inputs_unchanged']
        save('session-final.json', call('GET', prefix))
        report['project_data'] = str(data)
        if cut:
            report['cut'] = cut
        report['ok'] = True
    except Exception as error:
        report['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        worker.stop()
        save('report.json', report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cut', type=Path)
    parser.add_argument('--inputs', type=Path)
    parser.add_argument('--lab', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.lab:
        LAB = args.lab.resolve()
        LAB.mkdir(parents=True, exist_ok=True)
    if args.output:
        OUTPUT = args.output.resolve()
    main(json.loads(args.cut.read_text(encoding='utf-8-sig')) if args.cut else None, args.inputs)
