"""Verify isolated knowledge HTTP routes, evidence history and restart persistence.

python scripts/verify_research_knowledge_http.py --lab artifacts/knowledge-http-new
Add --exe PATH for a packaged Worker; --serve leaves the restarted server available
until lab/STOP exists (or --serve-seconds expires). server.json carries UI IDs.
Public reading uses the unmodified reader. Source fixtures replace only _connect
for one public-IP fixture URL and exercise the real reader and HTTP route. Worker
fixtures use source reader._extract and seed the isolated DB while Worker is
stopped. Both modes report fixture and genuine public-read evidence separately.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace
import urllib.request

from verify_creation_flow_http import Backend, require, sha256, write_json
from verify_release_alignment import http


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_URL = 'https://93.184.216.34/controlled-knowledge-fixture'
PUBLIC_URL = 'https://www.python.org/about/'
QUOTE_A = '亲子共读建议每天安排十分钟'
QUOTE_B = '新版阅读建议每天安排二十分钟'


def fixture_html(version):
    quote = QUOTE_A if version == 'A' else QUOTE_B
    paragraph = quote + '，让孩子选择感兴趣的故事，家长根据理解情况调整节奏。'
    return ('<!doctype html><html><head><meta charset="utf-8"><title>受控阅读资料' + version
            + '</title></head><body><article><h1>阅读安排</h1>'
            + ''.join('<p>' + paragraph + '</p>' for unused in range(8))
            + '</article></body></html>').encode('utf-8')


class FixtureConnection:
    def __init__(self, body):
        self.body = body
        self.sock = self

    def settimeout(self, timeout):
        pass

    def request(self, method, target, headers):
        require(method == 'GET', 'Fixture transport expects GET')

    def getresponse(self):
        response = io.BytesIO(self.body)
        response.status = 200
        response.getheader = lambda name, default=None: {
            'Content-Type': 'text/html; charset=utf-8',
            'Content-Length': str(len(self.body)), 'Content-Encoding': 'identity',
        }.get(name, default)
        return response

    def close(self):
        pass


class Verification:
    def __init__(self, backend, lab, report):
        self.backend, self.lab, self.report = backend, lab, report
        self.sid = ''

    def check(self, name, condition, **details):
        self.report['checks'].append({'name': name, 'ok': bool(condition), **details})
        write_json(self.lab / 'report.json', self.report)
        require(condition, name)

    def request(self, method, path, body=None, expected=200):
        status, result = http(method, self.backend.base + '/api/v1' + path,
                              self.backend.token, body, self.backend.timeout)
        require(status == expected, f'{method} {path}: expected {expected}, got {status}: {str(result)[:600]}')
        return result

    def session(self):
        return self.request('POST', '/agent/sessions', {'workspace': 'agent',
            'output_dir': str(self.lab / 'outputs')})['session']['session_id']

    def knowledge_path(self, sid=None):
        return '/agent/sessions/' + (sid or self.sid) + '/knowledge'

    def public_read(self, url):
        sid = self.session()
        started = time.monotonic()
        status, result = http('POST', self.backend.base + '/api/v1' + self.knowledge_path(sid) + '/read',
                             self.backend.token, {'url': url}, self.backend.timeout)
        error = result.get('detail', {}) if isinstance(result, dict) else {}
        code = error.get('code', '') if isinstance(error, dict) else ''
        state = 'read' if status == 200 else 'blocked' if code == 'E_RESEARCH_ADDRESS' else 'failed'
        self.report['public_read'] = {'status': state, 'url': url, 'http_status': status,
            'reader_unmodified': True, 'real_public_content_read': status == 200,
            'elapsed_seconds': time.monotonic() - started, 'error': error if status != 200 else None,
            'evidence_file': 'public-read.json', 'session_id': sid}
        write_json(self.lab / 'public-read.json', result)
        if status == 200:
            self.check('public_read_hash', result['content_sha256'] == hashlib.sha256(result['text'].encode()).hexdigest())
        else:
            self.check('public_read_reports_reader_error', status in (400, 422, 502, 504)
                       and code.startswith('E_RESEARCH_'), code=code)
        self.request('POST', self.knowledge_path(sid) + '/read', {'url': 'http://127.0.0.1/private'}, expected=422)
        self.check('private_address_read_rejected', True)

    def fixture_source(self, version):
        from jiuri import research_reader

        body = fixture_html(version)
        (self.lab / f'fixture-{version}.html').write_bytes(body)
        if self.backend.executable:
            from jiuri.agent_session_service import AgentSessionService
            from jiuri.config import Settings
            from jiuri.db import Database
            from jiuri.project_knowledge import ProjectKnowledgeService

            self.backend.stop()
            title, text, method, truncated = research_reader._extract(body, 'text/html; charset=utf-8')
            article = {'url': FIXTURE_URL, 'final_url': FIXTURE_URL, 'title': title, 'text': text,
                'content_sha256': hashlib.sha256(text.encode()).hexdigest(),
                'retrieved_at': '2026-11-15T00:00:00Z', 'extraction_method': method, 'truncated': truncated}
            database = Database(self.lab / 'data/tasks.db')
            try:
                context = SimpleNamespace(db=database, settings=Settings(self.lab / 'data/config.json'))
                sessions = AgentSessionService(context)
                context.agent_sessions = sessions
                source = ProjectKnowledgeService(sessions).save_source(self.sid, article)
            finally:
                database.close()
            self.backend.start()
            source = self.request('GET', self.knowledge_path() + '/sources/' + source['source_id'])
        else:
            original = research_reader._connect

            def controlled_connect(url, host, port, address, deadline):
                require(url == FIXTURE_URL, 'Fixture transport only accepts its exact URL')
                return FixtureConnection(body)

            research_reader._connect = controlled_connect
            try:
                source = self.request('POST', self.knowledge_path() + '/read', {'url': FIXTURE_URL})
            finally:
                research_reader._connect = original
        self.check('fixture_' + version + '_extracted_hash',
                   source['content_sha256'] == hashlib.sha256(source['text'].encode()).hexdigest())
        return source

    def run(self, public_url):
        self.public_read(public_url)
        self.sid = self.session()
        prefix = self.knowledge_path()
        source_old = self.fixture_source('A')
        replay = self.fixture_source('A')
        self.check('source_latest_replay', replay['source_id'] == source_old['source_id'] and replay['revision'] == 1)
        content = {'entries': [{'id': 'reading', 'claim': '安排亲子阅读时间',
            'source_id': source_old['source_id'], 'quote': QUOTE_A}], 'notes': '已确认第一版资料'}
        save = {'content': content, 'base_revision': 0, 'client_request_id': 'confirm-A'}
        document = self.request('PUT', prefix, save)
        self.check('knowledge_save_and_replay', document == self.request('PUT', prefix, save)
                   and document['revision'] == 1)
        self.request('PUT', prefix, {**save, 'client_request_id': 'stale'}, expected=409)
        invalid = {**content, 'entries': [{**content['entries'][0], 'quote': '此引文未出现在原文'}]}
        self.request('PUT', prefix, {'content': invalid, 'base_revision': 1, 'client_request_id': 'bad-quote'}, expected=422)
        other = self.session()
        self.request('PUT', self.knowledge_path(other), save, expected=404)
        self.check('cas_quote_and_session_scope', True)
        source_new = self.fixture_source('B')
        refreshed = self.request('GET', prefix)['document']
        self.check('source_refresh_preserves_confirmation', refreshed['content'] == content
                   and refreshed['revision'] == 1 and refreshed['source_changed'])
        rolled_back = self.fixture_source('A')
        after = self.request('GET', prefix)['document']
        self.check('a_b_a_source_history', rolled_back['revision'] == 3
                   and len({source_old['source_id'], source_new['source_id'], rolled_back['source_id']}) == 3
                   and rolled_back['content_sha256'] == source_old['content_sha256'] and after['source_changed'])
        updated = {**content, 'notes': '已确认第二版笔记'}
        self.request('PUT', prefix, {'content': updated, 'base_revision': 1, 'client_request_id': 'notes-v2'})
        historical = self.request('GET', prefix + '?revision=1')['document']
        self.check('confirmed_history', historical['content'] == content and historical['revision'] == 1)
        project = self.request('GET', '/projects/' + self.sid)
        copied = self.request('POST', '/projects/' + self.sid + '/copy', {
            'base_revision': project['index_revision'], 'source_version': project['source_version'],
            'client_request_id': 'copy-evidence'})
        target = copied['session_id']
        copied_knowledge = self.request('GET', self.knowledge_path(target))
        self.check('copy_history_and_owned_ids', len(copied_knowledge['sources']) == 3
                   and copied_knowledge['document']['knowledge_id'] != document['knowledge_id']
                   and copied_knowledge['document']['content']['entries'][0]['source_id'] != source_old['source_id'])
        for revision, expected_notes in ((1, content['notes']), (2, updated['notes'])):
            copied_revision = self.request('GET', self.knowledge_path(target) + f'?revision={revision}')['document']
            copied_entry = copied_revision['content']['entries'][0]
            evidence = self.request('GET', self.knowledge_path(target) + '/sources/' + copied_entry['source_id'])
            self.check(f'copy_revision_{revision}_quote_binding', copied_revision['content']['notes'] == expected_notes
                       and copied_entry['quote'] in evidence['text'] and evidence['session_id'] == target)
        self.request('DELETE', '/projects/' + target + '?revision=1&client_request_id=delete-copy')
        self.request('GET', self.knowledge_path(target), expected=410)
        before = self.request('GET', prefix)
        self.backend.stop()
        self.backend.start()
        restarted = self.request('GET', prefix)
        self.check('restart_full_knowledge_and_sources', restarted == before)
        self.check('restart_confirmed_revision', self.request('GET', prefix + '?revision=1')['document'] == historical)
        database = sqlite3.connect(f'file:{(self.lab / "data/tasks.db").as_posix()}?mode=ro', uri=True)
        try:
            for table in ('project_evidence_sources', 'agent_session_knowledge_heads', 'agent_session_knowledge_revisions'):
                count = database.execute(f'SELECT COUNT(*) FROM {table} WHERE session_id=?', (target,)).fetchone()[0]
                self.check('delete_' + table, count == 0)
            tasks = database.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
            paid = sum(database.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                       for table in ('agent_story_generations', 'agent_speech_generations', 'agent_precut_semantic_reviews'))
            self.check('zero_generation_tasks_and_paid_records', tasks == 0 and paid == 0)
        finally:
            database.close()
        selected = self.request('GET', '/agent/selection/agent')
        self.request('PUT', '/agent/selection/agent', {'session_id': self.sid, 'expected_revision': selected['revision']})
        write_json(self.lab / 'knowledge-final.json', restarted)
        return {'sid': self.sid, 'sessionId': self.sid, 'sourceOld': source_old['source_id'],
                'sourceNew': source_new['source_id'], 'sourceRollback': rolled_back['source_id']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lab', type=Path, required=True)
    parser.add_argument('--exe', type=Path)
    parser.add_argument('--serve', action='store_true')
    parser.add_argument('--serve-seconds', type=float, default=0)
    parser.add_argument('--public-url', default=PUBLIC_URL)
    parser.add_argument('--timeout', type=float, default=45)
    args = parser.parse_args(argv)
    lab = args.lab.resolve()
    require(lab.is_relative_to((ROOT / 'artifacts').resolve()) and lab != (ROOT / 'artifacts').resolve()
            and not lab.exists(), '--lab must be a new directory under repository artifacts')
    require(args.timeout >= 25 and args.serve_seconds >= 0, 'timeout >=25 and serve-seconds >=0 required')
    executable = args.exe.resolve() if args.exe else None
    if executable:
        require(executable.is_file() and executable.name.lower() == 'jiuri-backend.exe', 'Expected Worker executable')
    for directory in ('data', 'outputs', 'temp', 'cache'):
        (lab / directory).mkdir(parents=True)
    os.environ.update(JIURI_DATA_DIR=str(lab / 'data'), TEMP=str(lab / 'temp'), TMP=str(lab / 'temp'),
        JIURI_UPDATE_DISABLE='1', HF_HOME=str(lab / 'cache'), HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
        NO_PROXY='127.0.0.1,localhost,::1')
    for key in ('JIURI_SHELL_GATE', 'JIURI_BOOTSTRAP_SECRET'):
        os.environ.pop(key, None)
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
    config = {'output_dir': str(lab / 'outputs')}
    for provider in ('llm', 'vlm', 'tts', 'video'):
        config[provider] = {'api_key': '', 'api_key2': '', 'base_url': 'http://127.0.0.1:9', 'model': ''}
    write_json(lab / 'data/config.json', config)
    report = {'ok': False, 'status': 'running', 'checks': [], 'paid_calls': 0,
        'mode': 'worker' if executable else 'source', 'quality_acceptance': False,
        'fixture': {'real_public_content': False, 'url': FIXTURE_URL,
                    'ingestion': 'source_extract_then_offline_db_seed' if executable else 'http_route_reader_mock_connect',
                    'dns_mocked': False, 'connect_mocked': not bool(executable)},
        'public_read': {'status': 'not_attempted', 'real_public_content_read': False},
        'script_sha256': sha256(Path(__file__)), 'provider_credentials': 'empty',
        'source_sha256': {name: sha256(ROOT / 'backend/jiuri' / name) for name in
            ('research_reader.py', 'project_knowledge.py', 'db.py', 'project_copy_service.py', 'agent_session_api.py')}}
    if executable:
        report['executable_sha256'] = sha256(executable)
    backend = Backend(lab, executable, args.timeout)
    server = {'state': 'starting', 'lab': str(lab), 'pid': os.getpid()}
    try:
        backend.start()
        report['health'] = backend.call('GET', '/health')
        identifiers = Verification(backend, lab, report).run(args.public_url)
        changed = [name for name, expected in report['source_sha256'].items()
                   if sha256(ROOT / 'backend/jiuri' / name) != expected]
        report['source_changed_during_run'] = changed
        require(not changed, 'Source changed during verification: ' + ', '.join(changed))
        report.update(ok=True, status='passed', identifiers=identifiers)
        write_json(lab / 'report.json', report)
        server.update(state='running', base=backend.base, baseUrl=backend.base, token=backend.token,
                      dataDir=str(lab / 'data'), stopFile=str(lab / 'STOP'), **identifiers)
        write_json(lab / 'server.json', server)
        if args.serve:
            print(json.dumps({'state': 'serving', 'serverFile': str(lab / 'server.json')}, ensure_ascii=True), flush=True)
            deadline = time.monotonic() + args.serve_seconds if args.serve_seconds else float('inf')
            while not (lab / 'STOP').exists() and time.monotonic() < deadline:
                time.sleep(.5)
    except Exception as error:
        report.update(ok=False, status='failed', error=f'{type(error).__name__}: {error}')
    finally:
        try:
            backend.stop()
        except Exception as error:
            report.update(ok=False, status='failed', shutdown_error=str(error))
        server['state'] = 'stopped'
        write_json(lab / 'server.json', server)
        write_json(lab / 'report.json', report)
    print(json.dumps({'ok': report['ok'], 'checks': len(report['checks']),
                      'public_read': report['public_read']['status'], 'report': str(lab / 'report.json'),
                      'error': report.get('error')}, ensure_ascii=True), flush=True)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
