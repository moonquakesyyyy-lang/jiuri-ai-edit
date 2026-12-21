"""Source HTTP/TaskManager lab: replace valid media after confirmation, before execution."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--ffmpeg-dir', type=Path, default=ROOT / 'tools/ffmpeg')
    parser.add_argument('--timeout', type=float, default=60)
    args = parser.parse_args()
    lab = args.lab.resolve()
    if not lab.is_relative_to((ROOT / 'artifacts').resolve()):
        parser.error('lab must be a new directory inside project artifacts')
    lab.mkdir(parents=True, exist_ok=False)
    for directory in ('data', 'materials', 'fixtures', 'outputs'):
        (lab / directory).mkdir()
    report = {'ok': False, 'mode': 'source-real-http-taskmanager-real-ffmpeg-controlled-replacement',
              'installed': False, 'supplier_calls': 0, 'checks': [], 'network_blocks': []}
    service = None

    def write(name, value):
        (lab / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def digest(filename):
        return hashlib.sha256(filename.read_bytes()).hexdigest()

    def loopback_only(event, values):
        host = None
        if event in ('socket.connect', 'socket.sendto'):
            address = values[1]
            host = address[0] if isinstance(address, tuple) else address
        elif event in ('socket.getaddrinfo', 'socket.gethostbyname'):
            host = values[0]
        if host is not None and host not in ('127.0.0.1', 'localhost', '::1'):
            report['network_blocks'].append({'event': event, 'host': str(host)})
            raise OSError('Only loopback network is permitted in this lab')

    sys.addaudithook(loopback_only)
    os.environ.update(JIURI_DATA_DIR=str(lab / 'data'), JIURI_UPDATE_DISABLE='1',
                      NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')
    config = {'output_dir': str(lab / 'outputs'), 'ffmpeg_dir': str(args.ffmpeg_dir.resolve())}
    for section in ('llm', 'vlm', 'tts', 'video'):
        config[section] = {'base_url': 'http://127.0.0.1:9', 'api_key': '', 'api_key2': '', 'model': ''}
    write('data/config.json', config)
    ffmpeg = args.ffmpeg_dir / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    ffprobe = args.ffmpeg_dir / ('ffprobe.exe' if os.name == 'nt' else 'ffprobe')

    def command(arguments):
        completed = subprocess.run([str(value) for value in arguments], capture_output=True,
                                   timeout=args.timeout, encoding='utf-8', errors='replace')
        if completed.returncode:
            raise RuntimeError(completed.stderr[-4000:])
        return completed.stdout

    def probe(filename):
        value = json.loads(command([ffprobe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', filename]))
        video = next(stream for stream in value['streams'] if stream['codec_type'] == 'video')
        return {key: video.get(key) for key in ('codec_name', 'width', 'height', 'pix_fmt', 'r_frame_rate', 'duration')}

    def decode(filename):
        command([ffmpeg, '-v', 'error', '-xerror', '-i', filename, '-f', 'null', '-'])

    try:
        media = [lab / 'fixtures/A.mp4', lab / 'fixtures/B.mp4']
        for filename, color in zip(media, ('red', 'blue')):
            command([ffmpeg, '-hide_banner', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                     f'color=c={color}:s=320x256:r=25:d=6', '-f', 'lavfi', '-i',
                     'sine=frequency=440:sample_rate=48000:duration=6', '-c:v', 'libx264',
                     '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', filename])
        target_size = max(filename.stat().st_size for filename in media) + 1024
        for filename in media:
            padding = target_size - filename.stat().st_size
            with filename.open('ab') as stream:
                stream.write(struct.pack('>I4s', padding, b'free') + bytes(padding - 8))
            decode(filename)
        assert probe(media[0]) == probe(media[1])
        assert digest(media[0]) != digest(media[1])
        report['media'] = [{'name': filename.name, 'sha256': digest(filename), 'bytes': filename.stat().st_size,
                            'probe': probe(filename), 'full_decode': True} for filename in media]
        report['checks'].append('two_distinct_equal_size_valid_mp4_same_video_spec')
        current = lab / 'materials/source.mp4'
        shutil.copyfile(media[0], current)
        sys.path.insert(0, str(ROOT / 'backend'))
        from jiuri.server import JiuriService
        service = JiuriService(data_dir=str(lab / 'data'), start_worker=False)
        port = service.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def api(method, route, payload=None):
            request = urllib.request.Request(f'http://127.0.0.1:{port}/api/v1{route}',
                data=None if payload is None else json.dumps(payload).encode('utf-8'), method=method,
                headers={'Authorization': 'Bearer ' + service.token, 'Content-Type': 'application/json'})
            try:
                with opener.open(request, timeout=args.timeout) as response:
                    value = json.load(response)
            except urllib.error.HTTPError as error:
                detail = error.read().decode('utf-8', errors='replace')
                report['http_failure'] = {'method': method, 'route': route, 'status': error.code, 'body': detail}
                raise RuntimeError(f'{route}: HTTP {error.code}: {detail}') from error
            assert value.get('ok') is not False, value
            return value

        sid = api('POST', '/agent/sessions', {'workspace': 'agent', 'material_root': str(current.parent),
                                             'output_dir': str(lab / 'outputs')})['session']['session_id']
        prefix = '/agent/sessions/' + sid
        api('POST', prefix + '/tools/inspect_materials', {'args': {}})
        state = api('GET', prefix)
        asset = next(item for item in state['manifest']['assets'] if Path(item['path']).resolve() == current)
        document = api('PUT', prefix + '/sentences/' + asset['asset_id'], {
            'text': '1\n00:00:00,500 --> 00:00:02,500\n受控来源核验\n',
            'base_revision': 0, 'client_request_id': 'queued-source-save'})
        snapshot = api('GET', prefix + '/sentences')
        planned = api('POST', prefix + '/sentences/plan', {
            'selection_version': snapshot['selection_version'], 'base_plan_revision': 0,
            'replace_existing_plan': False, 'client_request_id': 'queued-source-plan',
            'selections': [{'asset_id': asset['asset_id'], 'revision': document['revision'],
                            'cue_id': document['cues'][0]['cue_id']}]})
        write('plan.json', planned)
        prepared = api('POST', prefix + '/tools/start_render', {'args': {'plan_revision': planned['plan']['revision']}})
        confirmation = prepared['result']['confirmation']
        approved = api('POST', prefix + '/confirmations/' + confirmation['confirmation_id'],
                       {'decision': 'approve', 'digest': confirmation['digest']})
        task_id = approved['result']['task_id']
        queued = api('GET', '/tasks/' + task_id)
        assert queued['state'] == 'queued', queued
        assert service.manager._worker is None
        write('queued-task.json', queued)
        frozen_request = service.manager.store.get(task_id)['request']
        write('frozen-request.json', frozen_request)
        assert frozen_request['type'] == 'replicate'
        assert frozen_request.get('sentence_sources'), 'confirmed request must freeze sentence_sources'
        report['checks'].append('http_plan_confirmed_with_worker_paused_and_sources_frozen')
        before = current.stat()
        with current.open('r+b') as stream:
            stream.write(media[1].read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        os.utime(current, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = current.stat()
        assert after.st_size == before.st_size and after.st_mtime_ns == before.st_mtime_ns
        assert digest(current) == digest(media[1])
        decode(current)
        report['replacement'] = {'size_before': before.st_size, 'size_after': after.st_size,
                                 'mtime_before_ns': before.st_mtime_ns, 'mtime_after_ns': after.st_mtime_ns,
                                 'sha256_before': digest(media[0]), 'sha256_after': digest(current), 'full_decode': True}
        report['checks'].append('same_path_equal_size_restored_mtime_valid_replacement')
        service.manager.start()
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            task = api('GET', '/tasks/' + task_id)
            if task['state'] in ('failed', 'succeeded', 'cancelled'):
                break
            time.sleep(.1)
        write('terminal-task.json', task)
        report['terminal'] = {'task_id': task_id, 'state': task['state'], 'error': task.get('error')}
        assert task['state'] == 'failed', task
        assert task['error']['code'].startswith('E_SENTENCE_SOURCE'), task['error']
        assert not (task.get('result') or {}).get('output_files')
        assert not list((lab / 'outputs').rglob('*')), 'output directory must remain empty'
        assert not service.db.query("SELECT task_id FROM tasks WHERE state='succeeded'")
        assert not report['network_blocks']
        report['checks'].append('original_engine_rejects_queued_changed_source_zero_success_outputs')
        report['ok'] = True
    except Exception as error:
        report['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        if service is not None:
            service.stop()
        write('report.json', report)
        print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
