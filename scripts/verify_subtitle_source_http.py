from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from verify_release_alignment import Worker, http

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path, required=True)
    parser.add_argument('--model-dir', type=Path, required=True)
    parser.add_argument('--export-video', action='store_true')
    args = parser.parse_args()
    lab = args.lab.resolve()
    if not lab.is_relative_to(ROOT / 'artifacts') or not args.model_dir.is_dir():
        raise SystemExit('Use an artifacts lab and an installed local Whisper model')
    lab.mkdir(parents=True, exist_ok=False)
    data = lab / 'data'
    (data / 'legacy').mkdir(parents=True)
    config = {'output_dir': str(lab / 'outputs')}
    for section in ('llm', 'vlm', 'tts', 'video'):
        config[section] = {'api_key': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    (data / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    (data / 'legacy/local-whisper.json').write_text(json.dumps({
        'python': sys.executable, 'model_dir': str(args.model_dir.resolve())}), encoding='utf-8')
    inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    original = Path(inputs[0]['path'])
    media = lab / 'media'
    media.mkdir()
    copied = media / 'source.mp4'
    shutil.copy2(original, copied)
    original_hash = hashlib.sha256(original.read_bytes()).hexdigest()
    worker = Worker(args.exe.resolve(), data, lab / 'worker.log', 90, legacy_enabled=True)
    report = {'ok': False, 'checks': [], 'supplier_calls': 0, 'original_sha256': original_hash}
    try:
        ready = worker.start()
        report['build_id'] = ready['buildId']
        def call(method, route, body=None):
            status, value = http(method, ready['baseUrl'].rstrip('/') + '/api/v1' + route,
                                 ready['sessionToken'], body, 120)
            assert status == 200, (status, value)
            return value
        sid = call('POST', '/agent/sessions', {'workspace': 'agent', 'material_root': str(media),
            'output_dir': str(lab / 'outputs')})['session']['session_id']
        prefix = '/agent/sessions/' + sid
        scan = call('POST', prefix + '/tools/inspect_materials', {'args': {}})
        asset = scan['result']['assets'][0]['asset_id']
        body = {'asset_id': asset, 'language': 'zh', 'model_size': 'base',
                'client_request_id': 'real-source-asr', 'allow_model_download': True}
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            engine = call('GET', '/legacy/status')
            if engine.get('ready'):
                break
            time.sleep(2)
        assert engine.get('ready'), 'Local engine did not become ready'
        response = call('POST', prefix + '/tools/start_subtitle_transcription', {'args': body})
        job_id = response['result']['job_id']
        report['job_id'] = job_id
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            job = call('POST', prefix + '/tools/observe_subtitle_transcription', {'args': {'job_id': job_id}})['result']
            if job['state'] in ('succeeded', 'failed', 'cancelled', 'interrupted'):
                break
            time.sleep(2)
        assert job['state'] == 'succeeded', job
        document = call('POST', prefix + '/tools/import_subtitle_transcription', {'args': {
            'job_id': job_id, 'artifact_index': 0, 'base_revision': 0,
            'client_request_id': 'import-real-asr'}})['result']['subtitle_draft']
        assert document['source_binding']['kind'] == 'transcription'
        assert document['source_binding']['media']['sha256'] == original_hash
        imported = call('POST', prefix + '/sentences/import-subtitle', {
            'asset_id': asset, 'subtitle_revision': 1, 'base_revision': 0,
            'client_request_id': 'import-real-sentences'})
        assert imported['source_binding'] == document['source_binding']
        report['checks'].append('real_local_asr_source_bound_through_sentence_import')
        if args.export_video:
            prepared = call('POST', prefix + '/tools/export_subtitle', {'args': {
                'revision': document['revision'], 'format': 'video', 'client_request_id': 'real-source-export'}})
            confirmation = prepared['result']['confirmation']
            approved = call('POST', prefix + '/confirmations/' + confirmation['confirmation_id'],
                {'decision': 'approve', 'digest': confirmation['digest']})
            task_id = approved['result']['task_id']
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                task = call('GET', '/tasks/' + task_id)
                if task['state'] in ('succeeded', 'failed', 'cancelled'):
                    break
                time.sleep(.5)
            assert task['state'] == 'succeeded', task.get('error')
            output = Path(task['result']['output_files'][0])
            decoded = subprocess.run([str(ROOT / 'tools/ffmpeg/ffmpeg.exe'), '-v', 'error', '-xerror',
                '-i', str(output), '-f', 'null', '-'], capture_output=True, timeout=180)
            assert decoded.returncode == 0, decoded.stderr
            report['export'] = {'task_id': task_id, 'path': str(output),
                'sha256': hashlib.sha256(output.read_bytes()).hexdigest(), 'decoded': True}
            report['checks'].append('real_video_subtitle_export_confirmed_and_decoded')
        worker.stop()
        worker = Worker(args.exe.resolve(), data, lab / 'worker-restart.log', 90, legacy_enabled=True)
        ready = worker.start()
        restored = call('GET', prefix)['subtitle_draft']
        assert restored['source_binding'] == document['source_binding']
        report['checks'].append('source_binding_survives_worker_restart')
        before = copied.stat()
        with copied.open('r+b') as stream:
            stream.seek(-1, 2)
            last = stream.read(1)
            stream.seek(-1, 2)
            stream.write(bytes([last[0] ^ 255]))
        os.utime(copied, ns=(before.st_atime_ns, before.st_mtime_ns))
        status, failure = http('POST', ready['baseUrl'].rstrip('/') + '/api/v1' + prefix + '/sentences/import-subtitle',
            ready['sessionToken'], {'asset_id': asset, 'subtitle_revision': 1, 'base_revision': 1,
                'client_request_id': 'changed-copy-import'}, 120)
        assert status == 409 and failure['detail']['code'] == 'E_MEDIA_SOURCE_CHANGED', (status, failure)
        report['checks'].append('same_size_restored_mtime_copy_mutation_rejected')
        if args.export_video:
            status, failure = http('POST', ready['baseUrl'].rstrip('/') + '/api/v1' + prefix + '/tools/export_subtitle',
                ready['sessionToken'], {'args': {'revision': 1, 'format': 'video',
                    'client_request_id': 'changed-source-export'}}, 120)
            assert status == 422 and failure['detail']['code'] == 'E_MEDIA_SOURCE_CHANGED', (status, failure)
            report['checks'].append('changed_source_new_export_rejected')
        assert hashlib.sha256(original.read_bytes()).hexdigest() == original_hash
        report.update(ok=True, original_unchanged=True, cues=len(document['cues']))
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        worker.stop()
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
