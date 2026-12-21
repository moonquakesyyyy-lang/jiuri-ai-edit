"""Exercise sentence selection using the supplied books and installed Worker."""
import argparse
import hashlib
import json
from pathlib import Path
import os
import time
import subprocess

from verify_release_alignment import Worker, http

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--import-saved', action='store_true')
    parser.add_argument('--quality', action='store_true')
    parser.add_argument('--reject-invalid-edit', action='store_true')
    args = parser.parse_args()
    lab = args.lab.resolve()
    lab.mkdir(parents=True, exist_ok=False)
    data = lab / 'data'
    data.mkdir()
    args.output.mkdir(parents=True, exist_ok=True)
    inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    source = ROOT / 'artifacts/real-books-optimization-20261116'
    config = {'output_dir': str(args.output.resolve())}
    for section in ('llm', 'vlm', 'tts', 'video'):
        config[section] = {'api_key': '', 'api_key2': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    (data / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    os.environ['NO_PROXY'] = '127.0.0.1,localhost'
    worker = Worker(args.exe.resolve(), data, lab / 'worker.log', 90)
    report = {'ok': False, 'supplier_calls': 0, 'checks': [], 'artifacts': []}
    def write(name, value):
        (lab / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        ready = worker.start()
        report['build_id'] = ready['buildId']
        def call(method, route, body=None, expected=200):
            status, value = http(method, ready['baseUrl'].rstrip('/') + '/api/v1' + route,
                                 ready['sessionToken'], body, 120)
            assert status == expected, (status, value)
            return value
        sid = call('POST', '/agent/sessions', {'workspace': 'agent', 'material_root': str(Path(inputs[0]['path']).parent),
                    'output_dir': str(args.output.resolve())})['session']['session_id']
        report['session_id'] = sid
        prefix = '/agent/sessions/' + sid
        call('PUT', prefix + '/creation/brief', {'content': {'title': '三素材按句剪辑验收', 'objective': '用户选句顺序组装预览，保留原声与原字幕'},
             'base_revision': 0, 'client_request_id': 'brief'})
        scan = call('POST', prefix + '/tools/inspect_materials', {'args': {}})
        assert scan['ok']
        assets = {item['name']: item['asset_id'] for item in scan['result']['assets']}
        documents = []
        for item in inputs:
            asset = assets[Path(item['path']).name]
            text = (source / f"input-{item['index']}-transcription.srt").read_text(encoding='utf-8')
            if args.import_saved and item['index'] == inputs[0]['index']:
                imported = call('POST', prefix + '/tools/import_subtitle_text', {'args': {
                    'asset_id': asset, 'text': text, 'base_revision': 0, 'client_request_id': 'source-subtitle'}})
                assert imported['ok']
                body = {'asset_id': asset, 'subtitle_revision': imported['result']['subtitle_draft']['revision'],
                        'base_revision': 0, 'client_request_id': 'import-saved-subtitle'}
                doc = call('POST', prefix + '/sentences/import-subtitle', body)
                assert call('POST', prefix + '/sentences/import-subtitle', body) == doc
                binding = doc['source_binding']
                assert binding == imported['result']['subtitle_draft']['source_binding']
                assert binding['media']['sha256'] == item['sha256']
                assert doc['origin']['revision'] == body['subtitle_revision']
                report['checks'].append('saved_subtitle_import_and_replay')
                report['checks'].append('subtitle_source_fingerprint_preserved')
            else:
                doc = call('PUT', prefix + '/sentences/' + asset, {'text': text, 'base_revision': 0, 'client_request_id': 'import-' + str(item['index'])})
            documents.append(doc)
        report['checks'].append('three_subtitle_documents_saved')
        snapshot = call('GET', prefix + '/sentences')
        selections = []
        for doc, desired in [(documents[0], 0), (documents[1], 20), (documents[2], 41.8), (documents[0], 47.18)]:
            cue = min(doc['cues'], key=lambda item: abs(item['start'] - desired))
            selections.append({'asset_id': doc['asset_id'], 'revision': doc['revision'], 'cue_id': cue['cue_id']})
        payload = {'selection_version': snapshot['selection_version'], 'base_plan_revision': 0,
                   'client_request_id': 'sentence-plan', 'replace_existing_plan': False, 'selections': selections}
        planned = call('POST', prefix + '/sentences/plan', payload)
        plan = planned['plan']
        assert plan['generated_by'] == 'manual' and len(plan['shots']) == 4
        assert call('POST', prefix + '/sentences/plan', payload)['plan']['revision'] == plan['revision']
        write('plan.json', plan)
        report['checks'].append('manual_order_and_idempotency')
        if args.reject_invalid_edit:
            original = call('GET', prefix)['plan']
            first = plan['shots'][0]
            status, rejected = http('POST', ready['baseUrl'].rstrip('/') + '/api/v1' + prefix + '/tools/edit_shots',
                ready['sessionToken'], {'args': {'base_plan_revision': plan['revision'], 'operations': [{
                    'op': 'retime', 'shot_index': 0, 'source_start_seconds': first['source_start_seconds'] + .1,
                    'source_end_seconds': first['source_end_seconds']}]}}, 120)
            assert status in (409, 422), (status, rejected)
            assert rejected['detail']['code'] in ('E_SENTENCE_STALE', 'E_PLAN_INVALID', 'E_PLAN_BINDING_EDIT'), rejected
            assert call('GET', prefix)['plan'] == original
            report['checks'].append('invalid_sentence_shot_edit_preserves_current_plan')
        for label, tool, fields in [('preview', 'render_preview', {'seconds': 10, 'explicit': False}), ('render', 'start_render', {})]:
            before = call('GET', '/tasks?limit=100')['total']
            prepared = call('POST', prefix + '/tools/' + tool, {'args': {'plan_revision': plan['revision'], **fields}})
            assert prepared['ok'] and prepared['result']['requires_confirmation']
            assert call('GET', '/tasks?limit=100')['total'] == before
            confirmation = prepared['result']['confirmation']
            approved = call('POST', prefix + '/confirmations/' + confirmation['confirmation_id'],
                 {'decision': 'approve', 'digest': confirmation['digest']})
            assert approved['ok']
            task_id = approved['result']['task_id']
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                task = call('GET', '/tasks/' + task_id)
                if task['state'] in ('succeeded', 'failed', 'cancelled'):
                    break
                time.sleep(.5)
            write(label + '-task.json', task)
            assert task['state'] == 'succeeded', task.get('error')
            sources = task['request']['sentence_sources']['sources']
            used = {shot['source_asset_id'] for shot in task['request']['inputs']['shot_mapping']}
            assert set(sources) == used
            expected_hashes = {assets[Path(item['path']).name]: item['sha256'] for item in inputs}
            assert all(binding['media']['sha256'] == expected_hashes[asset_id]
                       for asset_id, binding in sources.items())
            output = Path(task['result']['output_files'][0])
            decoded = subprocess.run([str(ROOT / 'tools/ffmpeg/ffmpeg.exe'), '-v', 'error', '-xerror', '-i', str(output),
                                      '-f', 'null', '-'], capture_output=True, timeout=180)
            assert decoded.returncode == 0, decoded.stderr
            report['artifacts'].append({'kind': label, 'path': str(output), 'sha256': hashlib.sha256(output.read_bytes()).hexdigest()})
            if args.quality and label == 'render':
                inspected = call('POST', f'/tasks/{task_id}/outputs/0/quality')
                write('output-quality.json', inspected)
                assert inspected['report']['decode']['ok']
                assert inspected['report']['sha256'] == report['artifacts'][-1]['sha256']
                assert inspected['report']['scope'] == 'technical_only'
                report['checks'].append('output_quality_bound_to_render')
        report['checks'].append('confirmed_preview_render_full_decode')
        report['checks'].append('execution_request_preserves_sentence_sources')
        selected = call('GET', '/agent/selection/agent')
        call('PUT', '/agent/selection/agent', {'session_id': sid, 'expected_revision': selected['revision']})
        worker.stop()
        worker = Worker(args.exe.resolve(), data, lab / 'worker-restart.log', 90)
        ready = worker.start()
        assert call('GET', prefix + '/sentences') == snapshot
        assert call('GET', prefix)['plan']['revision'] == plan['revision']
        if args.quality:
            saved_quality = call('GET', f'/tasks/{task_id}/outputs/0/quality')
            assert saved_quality['status'] == 'verified'
            assert saved_quality['report']['sha256'] == report['artifacts'][-1]['sha256']
            report['checks'].append('quality_persisted_after_restart')
        report['checks'].append('restart_documents_and_plan')
        report['inputs_unchanged'] = all(hashlib.sha256(Path(item['path']).read_bytes()).hexdigest() == item['sha256'] for item in inputs)
        assert report['inputs_unchanged']
        report['ok'] = True
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        worker.stop()
        write('report.json', report)
        print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
