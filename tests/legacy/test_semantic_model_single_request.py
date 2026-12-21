"""Frozen semantic review admission and one physical local HTTP completion."""
from __future__ import annotations

import copy
import importlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def local_model(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'legacy' / 'app' / 'src'))
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    monkeypatch.setenv('no_proxy', '127.0.0.1,localhost')
    import bch_ai
    state = {'calls': [], 'status': 200, 'delay': 0, 'content': '{"candidates": []}', 'malformed': False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['calls'].append({'path': self.path, 'body': body})
            time.sleep(state['delay'])
            status = state['status']
            payload = ({'error': {'message': 'unsupported response_format fixture-key', 'type': 'invalid_request_error'}}
                       if status != 200 else {'id': 'semantic-fixture', 'object': 'chat.completion',
                       'created': 1, 'model': 'semantic-fixture', 'choices': [{'index': 0,
                       'message': {'role': 'assistant', 'content': state['content']}, 'finish_reason': 'stop'}],
                       'usage': {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30}})
            data = b'{"choices": invalid' if state['malformed'] else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = 'http://127.0.0.1:%s/v1' % server.server_port
    cfg = {'ai_provider': 'custom', 'url': base + '/chat/completions', 'sdk_base': base,
           'ai_model': 'semantic-fixture', 'profile': 'fixture', 'ai_key': 'fixture-key',
           'ai_temperature': 1, 'ai_max_tokens': 2048}
    yield bch_ai, cfg, state
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def test_chat_once_uses_one_structured_http_call_and_frozen_cfg(local_model, monkeypatch):
    ai, cfg, state = local_model
    monkeypatch.setattr(ai, '_failover_enabled', lambda: pytest.fail('single call reached failover'))
    result = ai.chat_once(cfg, '审核 cue-1 的字幕', '逐条给出原文依据', json_schema={
        'type': 'object', 'properties': {'candidates': {'type': 'array', 'items': {'type': 'object'}}}})
    assert result['content'] == '{"candidates": []}'
    assert result['request_count'] == 1
    assert result['usage']['total_tokens'] == 30
    assert len(state['calls']) == 1
    assert state['calls'][0]['path'] == '/v1/chat/completions'
    body = state['calls'][0]['body']
    assert body['response_format']['type'] == 'json_schema'
    assert body['stream'] is False
    assert body['temperature'] == 0
    assert 'fixture-key' not in json.dumps(result)


@pytest.mark.parametrize('status', [400, 401, 429, 500])
def test_chat_once_http_failure_never_retries_or_echoes_provider_body(local_model, status, monkeypatch):
    ai, cfg, state = local_model
    state['status'] = status
    monkeypatch.setattr(ai, '_next_profile_cfg', lambda *_args: pytest.fail('single call switched profile'))
    with pytest.raises(ai.ChatOnceError) as caught:
        ai.chat_once(cfg, '审核字幕')
    assert caught.value.status == status
    assert caught.value.request_count == 1
    assert caught.value.response_unknown == (status >= 500)
    assert 'fixture-key' not in str(caught.value)
    assert len(state['calls']) == 1


def test_chat_once_timeout_is_unknown_and_never_retries(local_model):
    ai, cfg, state = local_model
    state['delay'] = 1.5
    with pytest.raises(ai.ChatOnceError) as caught:
        ai.chat_once(cfg, '审核字幕', timeout=1)
    assert caught.value.status == 504
    assert caught.value.response_unknown is True
    assert caught.value.request_count == 1
    assert len(state['calls']) == 1


def test_chat_signature_detects_key_and_model_changes_without_exposing_key(local_model):
    ai, cfg, _state = local_model
    before = ai.chat_provider_signature(cfg)
    assert len(before) == 64
    assert before != ai.chat_provider_signature({**cfg, 'ai_key': 'rotated-fixture-key'})
    assert before != ai.chat_provider_signature({**cfg, 'ai_model': 'changed-model'})
    assert before == ai.chat_provider_signature(copy.deepcopy(cfg))


@pytest.fixture
def semantic_web(local_model, tmp_path, monkeypatch):
    ai, cfg, state = local_model
    monkeypatch.setenv('BCH_STORE_DIR', str(tmp_path / 'store'))
    import bch_portable
    import bch_license
    monkeypatch.setattr(bch_portable, 'material_root', lambda: str(tmp_path / 'materials'))
    monkeypatch.setattr(bch_portable, 'output_root', lambda: str(tmp_path / 'out'))
    monkeypatch.setattr(bch_license, 'startup_renew', lambda: None)
    monkeypatch.setattr(bch_license, 'block_new_tasks', lambda: (False, ''))
    ws = importlib.import_module('web_server')
    monkeypatch.setattr(ai, 'resolve_cfg', lambda **_kwargs: copy.deepcopy(cfg))
    return ws, cfg, state


def test_semantic_capability_and_changed_key_reject_before_http(semantic_web):
    ws, cfg, state = semantic_web
    cap = ws.semantic_capability()
    assert cap['ready'] is True
    assert cap['model'] == 'semantic-fixture'
    assert cap['signature'] == cap['provider_signature']
    assert 'fixture-key' not in json.dumps(cap)
    cfg['ai_key'] = 'rotated-key'
    with pytest.raises(ws.HTTPException) as caught:
        ws.semantic_analyze(ws.SemanticAnalyzeBody(provider_signature=cap['signature'], prompt='审核字幕'))
    assert caught.value.status_code == 409
    assert caught.value.detail['request_count'] == 0
    assert state['calls'] == []


def test_semantic_route_passes_one_frozen_http_completion(semantic_web):
    ws, cfg, state = semantic_web
    cap = ws.semantic_capability()
    result = ws.semantic_analyze(ws.SemanticAnalyzeBody(provider_signature=cap['signature'], prompt='审核字幕'))
    assert result['ok'] is True
    assert result['signature'] == cap['signature']
    assert result['profile'] == cfg['profile']
    assert result['request_count'] == 1
    assert len(state['calls']) == 1


def test_semantic_rejects_oversized_reply_after_one_call(local_model):
    ai, cfg, state = local_model
    state['content'] = '中' * 100000
    with pytest.raises(ai.ChatOnceError) as caught:
        ai.chat_once(cfg, '审核字幕')
    assert caught.value.code == 'E_SEMANTIC_RESPONSE_INVALID'
    assert len(state['calls']) == 1


def test_chat_once_malformed_http_json_is_not_retried(local_model):
    ai, cfg, state = local_model
    state['malformed'] = True
    with pytest.raises(ai.ChatOnceError) as caught:
        ai.chat_once(cfg, '审核字幕')
    assert caught.value.code == 'E_SEMANTIC_RESPONSE_INVALID'
    assert caught.value.response_unknown is False
    assert caught.value.request_count == 1
    assert len(state['calls']) == 1
