"""Controlled legacy ledger fixture/source HTTP; never operates on historical user data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--ffmpeg-dir', type=Path, default=ROOT / 'tools/ffmpeg')
    args = parser.parse_args()
    lab = args.lab.resolve()
    if not lab.is_relative_to((ROOT / 'artifacts').resolve()):
        parser.error('Use a new lab within project artifacts')
    lab.mkdir(parents=True, exist_ok=False)
    for name in ('data', 'materials', 'outputs'):
        (lab / name).mkdir()
    report = {'ok': False, 'mode': 'controlled legacy ledger fixture/source HTTP',
              'installed': False, 'supplier_calls': 0, 'checks': [], 'network_blocks': []}
    service = None

    def write(name, value):
        (lab / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def guard(event, values):
        host = None
        if event in ('socket.connect', 'socket.sendto'):
            address = values[1]
            host = address[0] if isinstance(address, tuple) else address
        elif event in ('socket.getaddrinfo', 'socket.gethostbyname'):
            host = values[0]
        if host is not None and host not in ('localhost', '127.0.0.1', '::1'):
            report['network_blocks'].append({'event': event, 'host': str(host)})
            raise OSError('Loopback only')

    sys.addaudithook(guard)
    os.environ.update(JIURI_DATA_DIR=str(lab / 'data'), JIURI_UPDATE_DISABLE='1',
                      NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')
    config = {'output_dir': str(lab / 'outputs'), 'ffmpeg_dir': str(args.ffmpeg_dir.resolve())}
    for section in ('llm', 'vlm', 'tts', 'video'):
        config[section] = {'base_url': 'http://127.0.0.1:9', 'api_key': '', 'api_key2': '', 'model': ''}
    write('data/config.json', config)
    try:
        ffmpeg = args.ffmpeg_dir / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        media = lab / 'materials/source.mp4'
        for command in (
            [ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=320x256:r=25:d=6',
             '-f', 'lavfi', '-i', 'sine=frequency=440:duration=6', '-c:v', 'libx264',
             '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', media],
            [ffmpeg, '-v', 'error', '-xerror', '-i', media, '-f', 'null', '-'],
        ):
            completed = subprocess.run([str(value) for value in command], capture_output=True, timeout=60)
            assert completed.returncode == 0, completed.stderr.decode(errors='replace')
        original_hash = hashlib.sha256(media.read_bytes()).hexdigest()
        sys.path.insert(0, str(ROOT / 'backend'))
        from jiuri.server import JiuriService
        from jiuri.agent_session_service import _digest, _dumps
        service = JiuriService(data_dir=str(lab / 'data'), start_worker=False)
        port = service.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def http(method, route, payload=None, accepted=(200,)):
            request = urllib.request.Request(f'http://127.0.0.1:{port}/api/v1{route}', method=method,
                data=None if payload is None else json.dumps(payload).encode(),
                headers={'Authorization': 'Bearer ' + service.token, 'Content-Type': 'application/json'})
            try:
                with opener.open(request, timeout=60) as response:
                    status, value = response.status, json.load(response)
            except urllib.error.HTTPError as error:
                status, value = error.code, json.loads(error.read())
            assert status in accepted, (route, status, value)
            if status == 200:
                assert value.get('ok') is not False, value
            return status, value

        def api(method, route, payload=None):
            return http(method, route, payload)[1]

        def tool(sid, name, payload=None):
            return api('POST', f'/agent/sessions/{sid}/tools/{name}', {'args': payload or {}})['result']

        def approve(sid, confirmation):
            return api('POST', f'/agent/sessions/{sid}/confirmations/{confirmation["confirmation_id"]}',
                       {'decision': 'approve', 'digest': confirmation['digest']})['result']

        def parent(sentence):
            sid = api('POST', '/agent/sessions', {'workspace': 'agent', 'material_root': str(media.parent),
                        'output_dir': str(lab / 'outputs')})['session']['session_id']
            tool(sid, 'inspect_materials')
            prefix = '/agent/sessions/' + sid
            asset = api('GET', prefix)['manifest']['assets'][0]['asset_id']
            if sentence:
                document = api('PUT', prefix + '/sentences/' + asset, {'text':
                    '1\n00:00:00,500 --> 00:00:02,500\n旧账本验收字幕\n', 'base_revision': 0, 'client_request_id': 'save'})
                snapshot = api('GET', prefix + '/sentences')
                plan = api('POST', prefix + '/sentences/plan', {'selection_version': snapshot['selection_version'],
                    'base_plan_revision': 0, 'replace_existing_plan': False, 'client_request_id': 'plan',
                    'selections': [{'asset_id': asset, 'revision': document['revision'], 'cue_id': document['cues'][0]['cue_id']}]})['plan']
            else:
                plan = tool(sid, 'propose_plan', {'mode': 'shots', 'options': {'width': 320, 'height': 256,
                    'target_duration_seconds': 2, 'golden_three_seconds': False, 'shuffle_shots': False, 'micro_zoom': False},
                    'shots': [{'asset_id': asset, 'start': .5, 'end': 2.5}]})['plan']
            confirmation = tool(sid, 'start_render', {'plan_revision': plan['revision']})['confirmation']
            task_id = approve(sid, confirmation)['task_id']
            assert api('GET', '/tasks/' + task_id)['state'] == 'queued'
            assert service.manager._worker is None
            return sid, task_id, confirmation['confirmation_id'], plan

        def ledger():
            return {table: [dict(row) for row in service.db.query(f'SELECT * FROM {table} ORDER BY rowid')]
                    for table in ('tasks', 'agent_submission_intents', 'agent_session_confirmations')}

        sid, task_id, confirmation_id, plan = parent(True)
        request = service.manager.store.get(task_id)['request']
        assert request['type'] == 'replicate' and request.pop('sentence_sources')
        assert plan['source']['sentence_binding']
        origin = dict(service.db.query_one('SELECT * FROM agent_session_confirmations WHERE session_id=? AND confirmation_id=?',
                                          (sid, confirmation_id)))
        frozen = json.loads(origin['snapshot'])
        frozen['request_digest'] = _digest(request)
        with service.ctx.agent_sessions._lock, service.db.transaction() as transaction:
            transaction.execute("UPDATE tasks SET request=?,state='failed',stage='interrupted',error=? WHERE task_id=?",
                (_dumps(request), _dumps({'code': 'E_INTERRUPTED', 'message': 'controlled legacy interrupted ledger'}), task_id))
            transaction.execute('UPDATE agent_submission_intents SET request_digest=? WHERE session_id=? AND task_id=?',
                               (_digest(request), sid, task_id))
            transaction.execute('UPDATE agent_session_confirmations SET request_body=?,request_digest=?,snapshot=? '
                               'WHERE session_id=? AND confirmation_id=?',
                               (_dumps(request), _digest(request), _dumps(frozen), sid, confirmation_id))
        before = ledger()
        write('legacy-ledger-before.json', before)
        status, rejected = http('POST', f'/agent/sessions/{sid}/tools/retry_execution',
                               {'args': {'task_id': task_id}}, accepted=(409, 422))
        write('legacy-rejection.json', {'status': status, 'body': rejected})
        assert rejected['detail']['code'] == 'E_SENTENCE_SOURCE_UNVERIFIED', rejected
        after = ledger()
        write('legacy-ledger-after.json', after)
        assert after == before, 'Rejected legacy retry must not change task/intent/confirmation ledgers'
        report['checks'].append('legacy_sentence_missing_proof_rejected_without_ledger_mutation')
        report['legacy'] = {'session_id': sid, 'task_id': task_id, 'http_status': status,
                            'code': rejected['detail']['code'], 'counts': {key: len(value) for key, value in after.items()}}

        generic_status, generic_rejected = http('POST', f'/tasks/{task_id}/retry',
            {'client_request_id': 'controlled-legacy-generic-retry'}, accepted=(409,))
        assert generic_rejected['detail']['code'] == 'E_TASK_PROJECT_RETRY_REQUIRED', generic_rejected
        assert ledger() == after, 'Generic retry rejection must not mutate task/intent/confirmation ledgers'
        write('generic-rejection.json', {'status': generic_status, 'body': generic_rejected,
                                        'ledger_unchanged': True})
        report['checks'].append('generic_retry_rejects_linked_legacy_parent_without_ledger_mutation')

        normal_sid, normal_task, _, normal_plan = parent(False)
        normal_request = service.manager.store.get(normal_task)['request']
        assert normal_request['type'] == 'replicate' and 'sentence_sources' not in normal_request
        assert not (normal_plan.get('source') or {}).get('sentence_binding')
        service.manager.store.update(normal_task, state='failed', stage='interrupted',
                                     error={'code': 'E_INTERRUPTED', 'message': 'controlled interrupted ordinary replicate'})
        confirmation = tool(normal_sid, 'retry_execution', {'task_id': normal_task})['confirmation']
        child = approve(normal_sid, confirmation)
        assert child['task_id'] != normal_task
        assert api('GET', '/tasks/' + child['task_id'])['state'] == 'queued'
        report['checks'].append('ordinary_replicate_without_sentence_binding_retry_confirmed_queued')
        counts = {key: len(value) for key, value in ledger().items()}
        replay = tool(normal_sid, 'retry_execution', {'task_id': normal_task})
        assert replay['task_id'] == child['task_id'] and replay['created'] is False
        assert {key: len(value) for key, value in ledger().items()} == counts
        write('ordinary-retry.json', {'parent': normal_task, 'child': child, 'replay': replay, 'counts': counts})
        report['checks'].append('existing_child_replay_same_id_no_new_ledger_rows')
        assert service.manager._worker is None
        assert hashlib.sha256(media.read_bytes()).hexdigest() == original_hash
        assert not list((lab / 'outputs').rglob('*'))
        assert not report['network_blocks']
        report['media'] = {'sha256': original_hash, 'full_decode': True, 'unchanged': True}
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
