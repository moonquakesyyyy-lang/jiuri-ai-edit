from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time

from verify_release_alignment import Worker, http

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path, required=True)
    args = parser.parse_args()
    lab = args.lab.resolve()
    if not lab.is_relative_to(ROOT / 'artifacts'):
        raise SystemExit('Use an artifacts lab')
    lab.mkdir(parents=True, exist_ok=False)
    data = lab / 'data'
    data.mkdir()
    config = {'output_dir': str(lab / 'outputs')}
    for section in ('llm', 'vlm', 'tts', 'video'):
        config[section] = {'api_key': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    (data / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    source = Path(inputs[0]['path'])
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    worker = Worker(args.exe.resolve(), data, lab / 'worker.log', 90)
    report = {'ok': False, 'supplier_calls': 0, 'timings_ms': {}, 'checks': []}
    try:
        ready = worker.start()
        report['build_id'] = ready['buildId']
        def call(method, route, body=None):
            started = time.perf_counter()
            status, value = http(method, ready['baseUrl'].rstrip('/') + '/api/v1' + route,
                                 ready['sessionToken'], body, 180)
            if method != 'GET':
                report['timings_ms'][route.rsplit('/', 1)[-1]] = round((time.perf_counter() - started) * 1000, 2)
            assert status == 200, (status, value)
            return value
        sid = call('POST', '/agent/sessions', {'workspace': 'agent', 'material_root': str(source.parent),
            'output_dir': str(lab / 'outputs')})['session']['session_id']
        prefix = '/agent/sessions/' + sid
        def tool(name, body):
            response = call('POST', prefix + '/tools/' + name, {'args': body})
            assert response['ok'], response
            return response['result']
        scan = tool('inspect_materials', {})
        asset = next(item['asset_id'] for item in scan['assets'] if item['name'] == source.name)
        text = (ROOT / 'artifacts/real-books-optimization-20261116/input-1-transcription.srt').read_text(encoding='utf-8')
        document = tool('import_subtitle_text', {'asset_id': asset, 'text': text,
            'base_revision': 0, 'client_request_id': 'real-subtitles'})['subtitle_draft']
        detected = tool('inspect_silence_candidates', {'asset_id': asset, 'noise_db': -35,
            'min_silence': .4, 'padding_seconds': .1, 'base_revision': 0,
            'client_request_id': 'real-detect'})['precut_draft']
        candidates = detected['candidates']
        candidate = candidates[0] if candidates else None
        decided = detected
        if candidate:
            decided = tool('decide_precut_candidates', {'base_revision': detected['revision'],
                'decisions': [{'candidate_id': candidate['candidate_id'], 'decision': 'accept'}],
                'client_request_id': 'real-decision'})['precut_draft']
        mapped = tool('preview_precut_mapping', {'revision': decided['revision'], 'subtitle_revision': document['revision']})
        reviewed = [{key: cue[key] for key in ('cue_id', 'start', 'end', 'text')}
                    for cue in mapped['subtitle_review']['cues']]
        planned = tool('prepare_precut_plan', {'base_revision': decided['revision'],
            'subtitle_revision': document['revision'], 'base_plan_revision': 0,
            'replace_existing_plan': False, 'confirm_subtitle_review': True,
            'reviewed_cues': reviewed, 'client_request_id': 'real-precut-plan'})
        assert planned['ready'], planned
        report['review_scope'] = 'Mechanical preservation of mapped cue text for local technical acceptance'
        report['candidate_count'] = len(candidates)
        report['accepted_candidate'] = candidate
        report['duration_seconds'] = mapped['duration_seconds']
        prepared = tool('start_render', {'plan_revision': planned['plan']['revision']})
        confirmation = prepared['confirmation']
        approved = call('POST', prefix + '/confirmations/' + confirmation['confirmation_id'],
            {'decision': 'approve', 'digest': confirmation['digest']})
        task_id = approved['result']['task_id']
        started = time.perf_counter()
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            task = call('GET', '/tasks/' + task_id)
            if task['state'] in ('succeeded', 'failed', 'cancelled'):
                break
            time.sleep(.5)
        report['render_wait_seconds'] = round(time.perf_counter() - started, 3)
        assert task['state'] == 'succeeded', task.get('error')
        assert task['request']['type'] == 'precut_render'
        assert task['request']['precut']['source_binding']['media']['sha256'] == source_hash
        output = Path(task['result']['output_files'][0])
        decoded = subprocess.run([str(ROOT / 'tools/ffmpeg/ffmpeg.exe'), '-v', 'error', '-xerror',
            '-i', str(output), '-f', 'null', '-'], capture_output=True, timeout=180)
        assert decoded.returncode == 0, decoded.stderr
        report['checks'].append('confirmed_precut_render_full_decode_and_source_binding')
        report['output'] = {'path': str(output), 'sha256': hashlib.sha256(output.read_bytes()).hexdigest()}
        assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
        report.update(ok=True, original_unchanged=True)
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        worker.stop()
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
