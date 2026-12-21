from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import time

from verify_release_alignment import Worker, http

ROOT = Path(__file__).resolve().parents[1]


def checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path, required=True)
    args = parser.parse_args()
    lab = args.lab.resolve()
    if not lab.is_relative_to(ROOT / 'artifacts'):
        raise SystemExit('Use a new artifacts lab')
    lab.mkdir(parents=True, exist_ok=False)
    data = lab / 'data'
    data.mkdir()
    config = {'output_dir': str(lab / 'outputs')}
    for kind in ('llm', 'vlm', 'tts', 'video'):
        config[kind] = {'api_key': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    (data / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    worker = Worker(args.exe.resolve(), data, lab / 'worker.log', 90)
    report = {'ok': False, 'scope': 'installed engine feasibility; manually translated output snapshot',
              'product_derivation_available': False, 'supplier_calls': 0, 'checks': []}
    try:
        ready = worker.start()
        report['build_id'] = ready['buildId']
        def call(method, route, body=None):
            status, value = http(method, ready['baseUrl'].rstrip('/') + '/api/v1' + route,
                                 ready['sessionToken'], body, 120)
            assert status in (200, 201), (route, status, value)
            return value
        def wait(task_id):
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                task = call('GET', '/tasks/' + task_id)
                if task['state'] in ('succeeded', 'failed', 'cancelled'):
                    assert task['state'] == 'succeeded', task.get('error')
                    return task
                time.sleep(.3)
            raise AssertionError('Render timeout')
        sid = call('POST', '/agent/sessions', {'workspace': 'agent',
            'material_root': str(Path(inputs[0]['path']).parent)})['session']['session_id']
        scanned = call('POST', f'/agent/sessions/{sid}/tools/inspect_materials', {'args': {}})
        assets = {item['name']: item['asset_id'] for item in scanned['result']['assets']}
        identifiers = [assets[Path(item['path']).name] for item in inputs]
        mapping = [{'shot_id': f'shot_{index}', 'source_asset_id': asset_id,
            'source_start_seconds': index * 4, 'source_end_seconds': index * 4 + 2,
            'reference_start_seconds': index * 2, 'reference_end_seconds': index * 2 + 2}
            for index, asset_id in enumerate(identifiers)]
        options = {'width': 320, 'height': 568, 'fps': 25, 'target_duration_seconds': 6,
                   'output_count': 5, 'golden_three_seconds': False, 'micro_zoom': False, 'shuffle_shots': True}
        request = {'schema_version': 1, 'client_request_id': 'batch-feasibility', 'type': 'mix',
            'inputs': {'asset_ids': identifiers, 'shot_mapping': mapping}, 'options': options,
            'seed': 'output-derivation-feasibility', 'output_dir': str(lab / 'outputs')}
        batch = wait(call('POST', '/tasks', request)['task_id'])
        result = batch['result']
        assert len(result['outputs']) == len(result['output_files']) == len(result['plan_snapshot']) == 5
        original_hashes = {path: checksum(path) for path in result['output_files']}
        for index, output in enumerate(result['outputs']):
            snapshot = result['plan_snapshot'][index]
            assert snapshot['output_index'] == index
            assert output['path'] == result['output_files'][index]
            assert output['plan'] == snapshot['shots']
            assert all(not shot.get('zoom') and not shot.get('fade_in') for shot in output['plan'])
        selected = deepcopy(result['outputs'][1]['plan'])
        assert selected != result['outputs'][0]['plan']
        report['checks'].append('five_output_snapshots_match_actual_output_records')
        derived_mapping = []
        timeline = 0.0
        for index, shot in enumerate(selected):
            start = shot['start'] + (.2 if index == 0 else 0)
            derived_mapping.append({'shot_id': f'derived_{index}', 'source_asset_id': shot['asset_id'],
                'source_start_seconds': start, 'source_end_seconds': start + shot['duration'],
                'reference_start_seconds': timeline, 'reference_end_seconds': timeline + shot['duration']})
            timeline += shot['duration']
        derived_request = {'schema_version': 1, 'client_request_id': 'single-derived-feasibility', 'type': 'replicate',
            'inputs': {'asset_ids': list(dict.fromkeys(shot['asset_id'] for shot in selected)),
                       'shot_mapping': derived_mapping},
            'options': {**options, 'output_count': 1, 'shuffle_shots': False}, 'output_dir': str(lab / 'derived')}
        unchanged_request = deepcopy(derived_request)
        unchanged_request['client_request_id'] = 'unchanged-output-snapshot'
        for mapping_shot, original_shot in zip(unchanged_request['inputs']['shot_mapping'], selected):
            mapping_shot['source_start_seconds'] = original_shot['start']
            mapping_shot['source_end_seconds'] = original_shot['start'] + original_shot['duration']
        unchanged = wait(call('POST', '/tasks', unchanged_request)['task_id'])
        ffmpeg = str(ROOT / 'tools/ffmpeg/ffmpeg.exe')
        def decoded_signature(filename, audio=False):
            filters = ['-map', '0:a:0', '-vn', '-acodec', 'pcm_s16le', '-f', 's16le', '-'] if audio else [
                '-map', '0:v:0', '-an', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', '-']
            result = subprocess.run([ffmpeg, '-v', 'error', '-i', filename, *filters],
                capture_output=True, timeout=60)
            assert result.returncode == 0, result.stderr
            return {'bytes': len(result.stdout), 'sha256': hashlib.sha256(result.stdout).hexdigest()}
        parent_file = result['output_files'][1]
        unchanged_file = unchanged['result']['output_files'][0]
        comparisons = {}
        for kind in ('video', 'audio'):
            parent_signature = decoded_signature(parent_file, kind == 'audio')
            new_signature = decoded_signature(unchanged_file, kind == 'audio')
            comparisons[kind] = {'parent': parent_signature, 'derived': new_signature,
                                 'identical': parent_signature == new_signature}
            assert parent_signature == new_signature, comparisons[kind]
        report['zero_edit_decoded_comparison'] = comparisons
        report['checks'].append('zero_edit_video_frames_and_pcm_audio_identical')
        derived = wait(call('POST', '/tasks', derived_request)['task_id'])
        assert len(derived['result']['output_files']) == 1
        assert all(checksum(path) == digest for path, digest in original_hashes.items())
        assert all(checksum(item['path']) == item['sha256'] for item in inputs)
        for path in [*original_hashes, unchanged_file, *derived['result']['output_files']]:
            checked = subprocess.run([str(ROOT / 'tools/ffmpeg/ffmpeg.exe'), '-v', 'error', '-xerror',
                '-i', path, '-f', 'null', '-'], capture_output=True, timeout=60)
            assert checked.returncode == 0, checked.stderr
        (lab / 'batch-task.json').write_text(json.dumps(batch, ensure_ascii=False, indent=2), encoding='utf-8')
        (lab / 'derived-task.json').write_text(json.dumps(derived, ensure_ascii=False, indent=2), encoding='utf-8')
        report.update(ok=True, parent_task_id=batch['task_id'], derived_task_id=derived['task_id'],
                      original_output_hashes=original_hashes, derived=derived['result']['output_files'],
                      inputs_unchanged=True)
        report['checks'] += ['second_actual_snapshot_used', 'single_new_output_original_five_unchanged',
                             'seven_outputs_full_decode']
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        worker.stop()
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
