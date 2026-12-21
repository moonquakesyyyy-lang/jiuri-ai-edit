"""Verify output derivation through JiuriService or an installed Worker over HTTP.

Run with --lab artifacts/output-derivation-http-new using the existing desktop
video manifest at artifacts/real-books-20261116/inputs.json.
Add --exe PATH to exercise an installed jiuri-backend.exe with isolated data.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def install_network_guard(report):
    def guard(event, arguments):
        if event in ('socket.connect', 'socket.bind'):
            address = arguments[1]
        elif event == 'socket.sendto':
            address = arguments[-1]
        elif event == 'socket.getaddrinfo':
            address = arguments[:2]
        else:
            return
        host = address[0] if isinstance(address, tuple) else address
        try:
            loopback = ipaddress.ip_address(str(host)).is_loopback
        except ValueError:
            loopback = host == 'localhost'
        permitted = loopback and (event in ('socket.bind', 'socket.getaddrinfo') or address[1] != 9)
        if not permitted:
            report['blocked_network'].append({'event': event, 'address': str(address)})
            raise PermissionError('HTTP lab permits loopback networking and blocks provider port 9')

    sys.addaudithook(guard)


class Journey:
    def __init__(self, lab, timeout, report, executable=None):
        self.lab, self.timeout, self.report = lab, timeout, report
        self.executable = executable
        self.worker = None
        self.generation = 0
        self.service = None
        self.prefix = ''
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        install_network_guard(report)

    def check(self, name, condition, **facts):
        self.report['checks'].append({'name': name, 'ok': bool(condition), **facts})
        write_json(self.lab / 'report.json', self.report)
        print(json.dumps({'check': name, 'ok': bool(condition)}, ensure_ascii=True), flush=True)
        require(condition, name)

    def start(self):
        self.generation += 1
        if self.executable:
            from verify_release_alignment import Worker

            self.worker = Worker(self.executable, self.lab / 'data',
                                 self.lab / f'worker-{self.generation}.log', self.timeout)
            ready = self.worker.start()
            self.service = SimpleNamespace(base_url=ready['baseUrl'].rstrip('/'), token=ready['sessionToken'])
            identity = {key: ready[key] for key in ('appVersion', 'apiVersion', 'buildId') if key in ready}
            write_json(self.lab / f'worker-{self.generation}-identity.json', identity)
            self.report.setdefault('worker_identities', []).append(identity)
        else:
            from jiuri.server import JiuriService

            self.service = JiuriService(data_dir=str(self.lab / 'data'), token=secrets.token_urlsafe(32))
            self.service.start()
        self.check('installed_worker_started' if self.executable else 'source_service_started',
                   self.service.base_url.startswith('http://127.0.0.1:'),
                   base_url=self.service.base_url)

    def stop(self):
        if self.worker is not None:
            worker, self.worker = self.worker, None
            self.service = None
            worker.stop()
        elif self.service is not None:
            service, self.service = self.service, None
            service.stop()

    def ownership(self, task_id):
        query = 'SELECT * FROM agent_submission_intents WHERE session_id=? AND task_id=?'
        parameters = (self.report['session_id'], task_id)
        if self.executable:
            database = sqlite3.connect((self.lab / 'data/tasks.db').as_uri() + '?mode=ro', uri=True)
            try:
                database.row_factory = sqlite3.Row
                row = database.execute(query, parameters).fetchone()
                return dict(row) if row else None
            finally:
                database.close()
        return self.service.db.query_one(query, parameters)

    def call(self, method, route, body=None):
        request = urllib.request.Request(self.service.base_url + '/api/v1' + route, method=method,
            data=None if body is None else json.dumps(body).encode('utf-8'),
            headers={'Authorization': 'Bearer ' + self.service.token, 'Content-Type': 'application/json'})
        started = time.monotonic()
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        except Exception as error:
            self.record_http({'method': method, 'route': route, 'body': body, 'error': repr(error)})
            raise
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw.decode('utf-8', 'replace')
        self.record_http({'method': method, 'route': route, 'body': body, 'status': status,
                          'response': payload, 'elapsed_seconds': round(time.monotonic() - started, 3)})
        require(status in (200, 201), f'{method} {route}: HTTP {status}: {payload}')
        return payload

    def record_http(self, item):
        with (self.lab / 'http.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(item, ensure_ascii=False) + '\n')

    def tool(self, name, args):
        result = self.call('POST', self.prefix + '/tools/' + name, {'args': args})
        require(result.get('ok') is True, result)
        return result['result']

    def task_ids(self):
        listing = self.call('GET', '/tasks?limit=200')
        require(listing['total'] == len(listing['tasks']), 'Unexpected task pagination')
        return sorted(task['task_id'] for task in listing['tasks'])

    def wait_task(self, task_id, label):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            task = self.call('GET', '/tasks/' + task_id)
            if task['state'] in ('succeeded', 'failed', 'cancelled'):
                write_json(self.lab / (label + '-task.json'), task)
                self.check(label + '_succeeded', task['state'] == 'succeeded', error=task.get('error'))
                break
            time.sleep(.3)
        else:
            write_json(self.lab / (label + '-timeout.json'), task)
            raise TimeoutError(f'{label}: task {task_id} exceeded {self.timeout}s')
        while time.monotonic() < deadline:
            session = self.call('GET', self.prefix)
            if not session.get('watching_tasks'):
                return task
            time.sleep(.2)
        raise TimeoutError(f'{label}: session execution watcher did not settle')

    def confirmed_render(self, plan, label, preview=False):
        before = self.task_ids()
        args = {'plan_revision': plan['revision']}
        if preview:
            args.update(seconds=6, explicit=False)
        prepared = self.tool('render_preview' if preview else 'start_render', args)
        self.check(label + '_requires_confirmation', prepared.get('requires_confirmation') is True
                   and self.task_ids() == before)
        confirmation = prepared['confirmation']
        approved = self.call('POST', self.prefix + '/confirmations/' + confirmation['confirmation_id'],
                             {'decision': 'approve', 'digest': confirmation['digest']})
        require(approved.get('ok') is True and approved['state'] == 'approved', approved)
        task_id = approved['result']['task_id']
        require(self.task_ids() == sorted([*before, task_id]), 'Confirmation must create exactly one task')
        task = self.wait_task(task_id, label)
        ledger = self.ownership(task_id)
        require(ledger and ledger['confirmation_id'] == confirmation['confirmation_id'],
                'Task must be owned by the real confirmation submission ledger')
        write_json(self.lab / (label + '-ownership.json'), dict(ledger))
        self.check(label + '_session_ownership', ledger['plan_revision'] == plan['revision'],
                   task_id=task_id, confirmation_id=confirmation['confirmation_id'])
        return task

    def decode(self, path, label):
        result = subprocess.run([str(ROOT / 'tools/ffmpeg/ffmpeg.exe'), '-nostdin', '-v', 'error',
            '-xerror', '-i', str(path), '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'],
            capture_output=True, timeout=self.timeout,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        (self.lab / (label + '-decode.log')).write_bytes(result.stdout + result.stderr)
        self.check(label + '_full_video_audio_decode', result.returncode == 0,
                   path=str(path), sha256=checksum(path), stderr=result.stderr.decode('utf-8', 'replace'))
        probe = subprocess.run([str(ROOT / 'tools/ffmpeg/ffprobe.exe'), '-v', 'error',
            '-show_streams', '-show_format', '-of', 'json', str(path)], capture_output=True,
            timeout=self.timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        require(probe.returncode == 0, probe.stderr.decode('utf-8', 'replace'))
        info = json.loads(probe.stdout)
        write_json(self.lab / (label + '-probe.json'), info)
        video = next(stream for stream in info['streams'] if stream['codec_type'] == 'video')
        numerator, denominator = map(int, video['avg_frame_rate'].split('/'))
        self.check(label + '_media_spec', video['width'] == 320 and video['height'] == 568
                   and numerator / denominator == 25 and abs(float(info['format']['duration']) - 6) < .15)

    def verify_execution(self, task, plan, version, label):
        from jiuri.validation import sentence_mapping_digest

        request = task['request']
        mapping = request['inputs']['shot_mapping']
        expected = [{'shot_id': f'shot_{index + 1:02d}', 'source_asset_id': shot['asset_id'],
            'source_start_seconds': shot['source_start_seconds'],
            'source_end_seconds': shot['source_end_seconds'],
            'reference_start_seconds': shot['timeline_start_seconds'],
            'reference_end_seconds': shot['timeline_end_seconds']}
            for index, shot in enumerate(plan['shots'])]
        used = {shot['source_asset_id'] for shot in mapping}
        frozen = request['sentence_sources']
        self.check(label + '_execution_bindings', request['type'] == 'replicate' and mapping == expected
                   and set(request['inputs']['asset_ids']) == used
                   and frozen['sources'] == {asset_id: version['source_assets'][asset_id] for asset_id in used}
                   and frozen['mapping_digest'] == sentence_mapping_digest(mapping)
                   and request['protected_outputs'] == version['protected_outputs'],
                   source_ids=sorted(used), protected_outputs=len(request['protected_outputs']))
        files = task['result']['output_files']
        require(len(files) == 1, f'{label} must produce one output')
        require(files[0] not in self.report['original_output_hashes'], 'Derived output replaced a parent path')
        self.decode(files[0], label)
        return files[0]

    def run(self, inputs):
        self.start()
        self.report['health'] = self.call('GET', '/health')
        parents = {str(Path(item['path']).parent) for item in inputs}
        require(len(parents) == 1 and len(inputs) == 3, 'Expected three desktop videos in one directory')
        self.check('input_manifest_hashes', all(checksum(item['path']) == item['sha256'] for item in inputs))
        session = self.call('POST', '/agent/sessions', {'workspace': 'agent', 'material_root': parents.pop(),
                           'output_dir': str(self.lab / 'outputs')})['session']
        sid = self.report['session_id'] = session['session_id']
        self.prefix = '/agent/sessions/' + sid
        assets = self.tool('inspect_materials', {})['assets']
        by_path = {str(Path(asset['path']).resolve()): asset for asset in assets}
        identifiers = [by_path[str(Path(item['path']).resolve())]['asset_id'] for item in inputs]
        options = {'width': 320, 'height': 568, 'fps': 25, 'target_duration_seconds': 6,
                   'output_count': 5, 'golden_three_seconds': False, 'micro_zoom': False, 'shuffle_shots': True}
        shots = [{'asset_id': asset_id, 'source_start_seconds': index * 4,
                  'source_end_seconds': index * 4 + 2} for index, asset_id in enumerate(identifiers)]
        parent_plan = self.tool('propose_plan', {'mode': 'strategy', 'options': options, 'shots': shots})['plan']
        write_json(self.lab / 'parent-plan.json', parent_plan)
        batch = self.confirmed_render(parent_plan, 'batch')
        result = batch['result']
        self.check('five_actual_output_snapshots', len(result['output_files']) == len(result['outputs'])
                   == len(result['plan_snapshot']) == 5 and all(
                       output['path'] == result['output_files'][index]
                       and result['plan_snapshot'][index]['output_index'] == index
                       and output['plan'] == result['plan_snapshot'][index]['shots']
                       for index, output in enumerate(result['outputs'])))
        require(all(batch['request']['options'][key] == value for key, value in options.items()),
                'Parent batch options differ from requested settings')
        original_hashes = {path: checksum(path) for path in result['output_files']}
        self.report.update(parent_task_id=batch['task_id'], original_output_hashes=original_hashes)
        for index, path in enumerate(original_hashes):
            self.decode(path, f'parent-{index + 1}')
        actual = result['outputs'][1]['plan']
        self.check('second_output_distinct_from_first', actual != result['outputs'][0]['plan'])
        prepared = self.call('POST', self.prefix + '/output-derivation/prepare',
                             {'parent_task_id': batch['task_id'], 'output_index': 1})
        write_json(self.lab / 'derivation-prepared.json', prepared)
        source_version = prepared['source_version']
        self.check('source_version_opaque_string', isinstance(source_version, str))
        version = json.loads(source_version)
        require(isinstance(version, dict), 'Opaque source version must contain a JSON object')
        self.check('prepare_protects_all_five', len(version['protected_outputs']) == 5 and all(
            binding['media']['sha256'] == original_hashes[binding['media']['path']]
            for binding in version['protected_outputs'].values())
            and version['target_output_path'] == result['output_files'][1])
        payload = {'parent_task_id': batch['task_id'], 'output_index': 1, 'source_version': source_version,
                   'base_plan_revision': parent_plan['revision'], 'replace_existing_plan': True,
                   'client_request_id': 'derive-second-output'}
        before_tasks = self.task_ids()
        planned = self.call('POST', self.prefix + '/output-derivation/plan', payload)
        plan = planned['plan']
        write_json(self.lab / 'derived-plan.json', plan)
        history = self.call('GET', self.prefix + '/plans')
        replay = self.call('POST', self.prefix + '/output-derivation/plan', payload)
        self.check('derive_idempotent_replay', replay == planned and self.task_ids() == before_tasks
                   and self.call('GET', self.prefix + '/plans') == history)
        self.check('actual_second_snapshot_mapping', len(plan['shots']) == len(actual) and all(
            shot['asset_id'] == source['asset_id']
            and abs(shot['source_start_seconds'] - source['start']) < .001
            and abs(shot['source_end_seconds'] - source['start'] - source['duration']) < .001
            for shot, source in zip(plan['shots'], actual))
            and plan['source']['output_derivation']['source_version'] == version
            and plan['options']['output_count'] == 1)
        first = plan['shots'][0]
        expected_shots = deepcopy(plan['shots'])
        for key in ('source_start_seconds', 'source_end_seconds'):
            expected_shots[0][key] = round(first[key] + .2, 3)
        edited = self.tool('edit_shots', {'base_plan_revision': plan['revision'], 'operations': [{
            'op': 'retime', 'shot_index': 0,
            'source_start_seconds': expected_shots[0]['source_start_seconds'],
            'source_end_seconds': expected_shots[0]['source_end_seconds']}]})['plan']
        write_json(self.lab / 'edited-plan.json', edited)
        self.check('retime_first_plus_point_two_equal_duration', edited['shots'] == expected_shots
                   and edited['options'] == plan['options'] and edited['source'] == plan['source'])
        preview = self.confirmed_render(edited, 'preview', preview=True)
        preview_path = self.verify_execution(preview, edited, version, 'preview')
        rendered = self.confirmed_render(edited, 'derived')
        render_path = self.verify_execution(rendered, edited, version, 'derived')
        require(preview_path != render_path, 'Preview and render must have separate paths')
        self.report.update(preview_task_id=preview['task_id'], derived_task_id=rendered['task_id'],
                           derived_outputs=[preview_path, render_path])
        self.check('original_five_sha_unchanged', all(checksum(path) == value for path, value in original_hashes.items()))
        history = self.call('GET', self.prefix + '/plans')
        task_ids = self.task_ids()
        self.stop()
        self.start()
        self.check('restart_plan_and_history', self.call('GET', self.prefix)['plan'] == edited
                   and self.call('GET', self.prefix + '/plans') == history and self.task_ids() == task_ids)
        for label, task in [('batch', batch), ('preview', preview), ('derived', rendered)]:
            saved = self.call('GET', '/tasks/' + task['task_id'])
            write_json(self.lab / ('restart-' + label + '-task.json'), saved)
            persisted_result = {key: value for key, value in saved['result'].items() if key != 'output_media_urls'}
            expected_result = {key: value for key, value in task['result'].items() if key != 'output_media_urls'}
            self.check('restart_' + label + '_evidence', saved['state'] == 'succeeded'
                       and saved['request'] == task['request'] and persisted_result == expected_result,
                       transient_response_fields=['result.output_media_urls'])
        self.check('restart_prepare_same_source_version', self.call('POST', self.prefix + '/output-derivation/prepare',
                   {'parent_task_id': batch['task_id'], 'output_index': 1}) == prepared)
        self.check('restart_idempotent_replay_preserves_edited_plan',
                   self.call('POST', self.prefix + '/output-derivation/plan', payload) == planned
                   and self.call('GET', self.prefix)['plan'] == edited and self.task_ids() == task_ids)
        self.check('inputs_and_parent_outputs_preserved',
                   all(checksum(item['path']) == item['sha256'] for item in inputs)
                   and all(checksum(path) == value for path, value in original_hashes.items()))
        self.check('harness_network_guard_clean' if self.executable else 'network_guard_clean',
                   not self.report['blocked_network'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path, help='Installed jiuri-backend.exe; omitted for source service')
    parser.add_argument('--timeout', type=float, default=300)
    args = parser.parse_args()
    lab = args.lab.resolve()
    require(lab.is_relative_to((ROOT / 'artifacts').resolve()), 'Use a new directory under repository artifacts')
    require(args.timeout > 0, 'Timeout must be positive')
    executable = args.exe.resolve() if args.exe else None
    require(executable is None or executable.is_file(), f'Worker executable missing: {executable}')
    lab.mkdir(parents=True, exist_ok=False)
    report = {'ok': False, 'scope': ('installed Worker' if executable else 'source JiuriService') + ' HTTP with desktop videos',
              'ownership': 'normal session plan and confirmed render submission ledger',
              'supplier_calls': None if executable else 0, 'blocked_network': [], 'checks': [],
              'network_isolation': {
                  'audit_guard_scope': 'harness process only' if executable else 'harness and source service process',
                  'worker_inherits_audit_guard': False,
                  'provider_credentials': 'empty', 'provider_base_url': 'http://127.0.0.1:9',
                  'legacy_enabled': False,
                  'supplier_call_evidence': 'isolated provider configuration; child network calls not measured'
                  if executable else 'provider endpoint blocked by in-process audit guard'}}
    journey = None
    try:
        (lab / 'data').mkdir()
        config = {'output_dir': str(lab / 'outputs'), 'legacyEnabled': False}
        for kind in ('llm', 'vlm', 'tts', 'video'):
            config[kind] = {'api_key': '', 'api_key2': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
        write_json(lab / 'data/config.json', config)
        if executable:
            report['executable'] = {'path': str(executable), 'sha256': checksum(executable)}
        os.environ['JIURI_DATA_DIR'] = str(lab / 'data')
        os.environ['NO_PROXY'] = '127.0.0.1,localhost'
        logging.basicConfig(filename=lab / 'service.log', level=logging.INFO, encoding='utf-8')
        inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
        write_json(lab / 'inputs.json', inputs)
        journey = Journey(lab, args.timeout, report, executable)
        journey.run(inputs)
        report['ok'] = True
    except Exception as error:
        report['error'] = f'{type(error).__name__}: {error}'
        (lab / 'error.log').write_text(traceback.format_exc(), encoding='utf-8')
        raise
    finally:
        try:
            if journey:
                journey.stop()
        finally:
            write_json(lab / 'report.json', report)
            print(json.dumps({'ok': report['ok'], 'lab': str(lab), 'error': report.get('error')},
                             ensure_ascii=True), flush=True)


if __name__ == '__main__':
    main()
