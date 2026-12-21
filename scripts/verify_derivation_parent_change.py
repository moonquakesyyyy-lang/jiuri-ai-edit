"""Real HTTP/FFmpeg negative acceptance for a queued derived output."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

from verify_output_derivation_http import Journey, ROOT, write_json, checksum


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    args = parser.parse_args()
    lab = args.lab.resolve()
    assert lab.is_relative_to(ROOT / 'artifacts')
    lab.mkdir(parents=True, exist_ok=False)
    (lab / 'data').mkdir()
    config = {'output_dir': str(lab / 'outputs'), 'legacyEnabled': False}
    for kind in ('llm', 'vlm', 'tts', 'video'):
        config[kind] = {'api_key': '', 'api_key2': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    write_json(lab / 'data/config.json', config)
    os.environ.update(JIURI_DATA_DIR=str(lab / 'data'), NO_PROXY='127.0.0.1,localhost')
    sys.path.insert(0, str(ROOT / 'backend'))
    inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    report = {'ok': False, 'scope': 'source HTTP controlled queued parent-output replacement',
              'supplier_calls': 0, 'blocked_network': [], 'checks': []}
    journey = Journey(lab, 180, report)
    try:
        journey.run(inputs)
        journey.stop()
        from jiuri.server import JiuriService
        journey.service = JiuriService(data_dir=str(lab / 'data'), start_worker=False)
        journey.service.start()
        prefix = '/agent/sessions/' + report['session_id']
        snapshot = journey.call('GET', prefix)
        plan = snapshot['plan']
        shot = plan['shots'][0]
        edited = journey.call('POST', prefix + '/tools/edit_shots', {'args': {
            'base_plan_revision': plan['revision'], 'operations': [{'op': 'retime', 'shot_index': 0,
            'source_start_seconds': shot['source_start_seconds'] + .1,
            'source_end_seconds': shot['source_end_seconds'] + .1}]}})['result']['plan']
        prepared = journey.call('POST', prefix + '/tools/start_render', {'args': {
            'plan_revision': edited['revision']}})['result']['confirmation']
        approved = journey.call('POST', prefix + '/confirmations/' + prepared['confirmation_id'],
            {'decision': 'approve', 'digest': prepared['digest']})
        task_id = approved['result']['task_id']
        task = journey.call('GET', '/tasks/' + task_id)
        assert task['state'] == 'queued' and journey.service.manager._worker is None
        assert len(task['request']['protected_outputs']) == 5
        parent = Path(next(iter(report['original_output_hashes'])))
        assert parent.resolve().is_relative_to(lab / 'outputs') and parent.stat().st_nlink == 1
        before = parent.stat()
        replacement = lab / 'replacement.mp4'
        ffmpeg = str(ROOT / 'tools/ffmpeg/ffmpeg.exe')
        subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x568:r=25:d=6',
            '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '6', '-c:v', 'libx264',
            '-preset', 'ultrafast', '-c:a', 'aac', str(replacement)], check=True, capture_output=True, timeout=60)
        padding = before.st_size - replacement.stat().st_size
        assert padding >= 8
        with replacement.open('ab') as stream:
            stream.write(struct.pack('>I4s', padding, b'free') + bytes(padding - 8))
        content = replacement.read_bytes()
        parent.write_bytes(content)
        os.utime(parent, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert parent.stat().st_size == before.st_size and parent.stat().st_mtime_ns == before.st_mtime_ns
        assert checksum(parent) != report['original_output_hashes'][str(parent)]
        subprocess.run([ffmpeg, '-v', 'error', '-xerror', '-i', str(parent), '-f', 'null', '-'],
            check=True, capture_output=True, timeout=60)
        outputs_before = {str(path) for path in (lab / 'outputs').glob('*.mp4')}
        journey.service.manager.start()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            task = journey.call('GET', '/tasks/' + task_id)
            if task['state'] in ('succeeded', 'failed', 'cancelled'):
                break
            time.sleep(.2)
        assert task['state'] == 'failed' and task['error']['code'] == 'E_SENTENCE_SOURCE_CHANGED', task
        assert not (task.get('result') or {}).get('output_files')
        assert {str(path) for path in (lab / 'outputs').glob('*.mp4')} == outputs_before
        assert checksum(parent) == hashlib.sha256(content).hexdigest()
        assert all(checksum(path) == digest for path, digest in report['original_output_hashes'].items() if path != str(parent))
        assert all(checksum(item['path']) == item['sha256'] for item in inputs)
        report.update(ok=True, negative_task_id=task_id, negative_error=task['error'],
            parent_mutation={'path': str(parent), 'size_preserved': True, 'mtime_preserved': True,
                             'replacement_decodes': True}, unaffected_outputs_unchanged=True,
            original_inputs_unchanged=True, no_new_output=True)
        write_json(lab / 'negative-task.json', task)
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        journey.stop()
        write_json(lab / 'report.json', report)
        print(json.dumps({'ok': report['ok'], 'error': report.get('error'), 'negative_error': report.get('negative_error')}))


if __name__ == '__main__':
    main()
