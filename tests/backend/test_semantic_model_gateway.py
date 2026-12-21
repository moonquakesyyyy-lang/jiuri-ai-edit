"""Semantic sidecar gateway signatures and explicit response-loss semantics."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuri import semantic_model_gateway as gateway
from jiuri.legacy_api import LegacyAPIError

SIGNATURE = 'a' * 64


def test_freeze_exposes_only_safe_capability_fields(monkeypatch):
    calls = []

    def request(self, path, **kwargs):
        calls.append(path)
        return {'ready': True, 'signature': SIGNATURE, 'provider': 'custom', 'profile': 'fixture',
                'model': 'semantic-fixture', 'single_request': True, 'ai_key': 'fixture-key'}

    monkeypatch.setattr(gateway.LegacyGateway, 'request', request)
    result = gateway.freeze_model(SimpleNamespace(ctx=object()))
    assert result['signature'] == result['provider_signature'] == SIGNATURE
    assert 'ai_key' not in result
    assert calls == ['/api/ai/semantic/capability']


def test_gateway_request_preserves_frozen_signature_and_scrubs_metadata(monkeypatch):
    calls = []

    def request(self, path, method, body, timeout):
        calls.append((path, method, body, timeout))
        return {'ok': True, 'content': '{"candidates": []}', 'signature': SIGNATURE,
                'request_count': 1, 'usage': {'total_tokens': 30, 'raw_key': 'fixture-key'},
                'extra': 'fixture-key', 'finish_reason': 'stop'}

    monkeypatch.setattr(gateway.LegacyGateway, 'request', request)
    result = gateway.request_once(SimpleNamespace(ctx=object()), {'signature': SIGNATURE,
                                  'model': 'semantic-fixture'}, '审核字幕')
    assert len(calls) == 1
    assert calls[0][0] == '/api/ai/semantic/analyze'
    assert calls[0][2]['provider_signature'] == SIGNATURE
    assert result['content'] == '{"candidates": []}'
    assert result['usage'] == {'total_tokens': 30}
    assert 'extra' not in result


@pytest.mark.parametrize('status', [502, 503, 504])
def test_unknown_response_is_explicit_and_not_retried(monkeypatch, status):
    calls = []

    def request(self, *args, **kwargs):
        calls.append(args)
        raise LegacyAPIError(status, 'secret provider error')

    monkeypatch.setattr(gateway.LegacyGateway, 'request', request)
    with pytest.raises(gateway.SemanticModelError) as caught:
        gateway.request_once(SimpleNamespace(ctx=object()), {'signature': SIGNATURE}, '审核字幕')
    assert caught.value.response_unknown is True
    assert caught.value.code == 'E_SEMANTIC_RESPONSE_UNKNOWN'
    assert caught.value.request_count == 1
    assert 'secret' not in str(caught.value)
    assert len(calls) == 1


def test_changed_model_error_preserves_zero_request_count(monkeypatch):
    def request(self, *args, **kwargs):
        raise LegacyAPIError(409, 'changed', payload={'detail': {'code': 'E_SEMANTIC_MODEL_CHANGED',
            'message': '对话模型档案已变化', 'response_unknown': False, 'request_count': 0}})

    monkeypatch.setattr(gateway.LegacyGateway, 'request', request)
    with pytest.raises(gateway.SemanticModelError) as caught:
        gateway.request_once(SimpleNamespace(ctx=object()), {'signature': SIGNATURE}, '审核字幕')
    assert caught.value.request_count == 0
    assert caught.value.code == 'E_SEMANTIC_MODEL_CHANGED'


@pytest.mark.parametrize('changed', [
    {'request_count': True}, {'refusal': True}, {'finish_reason': 'length'},
    {'finish_reason': 'content_filter'}, {'finish_reason': ''},
])
def test_gateway_rejects_incomplete_or_malformed_metadata(monkeypatch, changed):
    def request(self, *args, **kwargs):
        return {'ok': True, 'content': '{"candidates": []}', 'signature': SIGNATURE,
                'request_count': 1, 'finish_reason': 'stop', 'usage': None, **changed}

    monkeypatch.setattr(gateway.LegacyGateway, 'request', request)
    with pytest.raises(gateway.SemanticModelError):
        gateway.request_once(SimpleNamespace(ctx=object()), {'signature': SIGNATURE}, '审核字幕')


def test_gateway_accepts_omitted_usage_with_valid_content(monkeypatch):
    def request(self, *args, **kwargs):
        return {'ok': True, 'content': '{"candidates": []}', 'signature': SIGNATURE,
                'request_count': 1, 'finish_reason': 'stop', 'usage': None}

    monkeypatch.setattr(gateway.LegacyGateway, 'request', request)
    result = gateway.request_once(SimpleNamespace(ctx=object()), {'signature': SIGNATURE}, '审核字幕')
    assert result['usage'] == {}


def test_known_invalid_response_does_not_become_unknown(monkeypatch):
    def request(self, *args, **kwargs):
        raise LegacyAPIError(502, 'invalid', payload={'detail': {'code': 'E_SEMANTIC_RESPONSE_INVALID',
            'message': '模型回复超过上限', 'response_unknown': False, 'request_count': 1}})

    monkeypatch.setattr(gateway.LegacyGateway, 'request', request)
    with pytest.raises(gateway.SemanticModelError) as caught:
        gateway.request_once(SimpleNamespace(ctx=object()), {'signature': SIGNATURE}, '审核字幕')
    assert caught.value.response_unknown is False
    assert caught.value.code == 'E_SEMANTIC_RESPONSE_INVALID'
