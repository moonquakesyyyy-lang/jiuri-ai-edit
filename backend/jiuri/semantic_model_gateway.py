"""Session adapter for one frozen chat completion in the legacy sidecar."""
from __future__ import annotations

import re

from .legacy_api import LegacyAPIError, LegacyGateway


class SemanticModelError(RuntimeError):
    def __init__(self, code, message, status=502, response_unknown=False, request_count=0):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.response_unknown = response_unknown
        self.request_count = request_count


def _gateway(service):
    return LegacyGateway(service.ctx)


def _failure(exc, *, submitted):
    detail = (exc.payload or {}).get('detail')
    detail = detail if isinstance(detail, dict) else {}
    unknown = detail.get('response_unknown')
    unknown = unknown if type(unknown) is bool else (submitted and exc.status in (502, 503, 504))
    code = str(detail.get('code') or ('E_SEMANTIC_RESPONSE_UNKNOWN' if unknown else 'E_SEMANTIC_MODEL_GATEWAY'))
    message = str(detail.get('message') or ('模型响应状态未知，请核查本次记录后重新准备' if unknown else '语义审查模型服务暂不可用'))
    count = detail.get('request_count')
    count = count if type(count) is int and count in (0, 1) else int(submitted)
    return SemanticModelError(code, message, exc.status, unknown, count)


def freeze_model(service):
    try:
        raw = _gateway(service).request('/api/ai/semantic/capability', timeout=15)
    except LegacyAPIError as exc:
        raise _failure(exc, submitted=False) from None
    except (OSError, ValueError):
        raise SemanticModelError('E_SEMANTIC_MODEL_GATEWAY', '语义审查模型配置返回格式无效') from None
    if not isinstance(raw, dict):
        raise SemanticModelError('E_SEMANTIC_MODEL_GATEWAY', '语义审查模型配置返回格式无效')
    signature = raw.get('provider_signature') or raw.get('signature')
    if raw.get('ready') is not True or not isinstance(signature, str) or not re.fullmatch(r'[a-f0-9]{64}', signature):
        raise SemanticModelError('E_SEMANTIC_MODEL_CONFIG', '请在模型设置中配置可用的对话模型', 409)
    return {key: raw.get(key) for key in ('ready', 'reason', 'provider', 'profile', 'model', 'protocol',
            'single_request', 'input_max_chars', 'output_max_bytes', 'response_max_bytes', 'estimate')} | {
                'signature': signature, 'provider_signature': signature}


def request_once(service, snapshot, prompt, system='', json_schema=None, logical_request_id='',
                 max_tokens=4096, timeout_seconds=60):
    signature = snapshot.get('provider_signature') or snapshot.get('signature')
    if not isinstance(signature, str) or not re.fullmatch(r'[a-f0-9]{64}', signature):
        raise SemanticModelError('E_SEMANTIC_MODEL_CONFIG', '语义审查尚未冻结对话模型档案', 409)
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100000:
        raise SemanticModelError('E_SEMANTIC_INPUT', '语义审查输入须为 1 到 100000 字符', 422)
    if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 120:
        raise SemanticModelError('E_SEMANTIC_INPUT', '语义审查超时须为 1 到 120 秒', 422)
    body = {'provider_signature': signature, 'prompt': prompt, 'system': system,
            'json_schema': json_schema, 'logical_request_id': logical_request_id,
            'max_tokens': max_tokens, 'timeout_seconds': timeout_seconds}
    try:
        raw = _gateway(service).request('/api/ai/semantic/analyze', 'POST', body,
                                        timeout=timeout_seconds + 15)
    except LegacyAPIError as exc:
        raise _failure(exc, submitted=True) from None
    except (OSError, ValueError):
        raise SemanticModelError('E_SEMANTIC_RESPONSE_UNKNOWN', '模型响应状态未知，请核查本次记录后重新准备',
                                 502, True, 1) from None
    if (not isinstance(raw, dict) or raw.get('ok') is not True or type(raw.get('request_count')) is not int
            or raw.get('request_count') != 1
            or (raw.get('provider_signature') or raw.get('signature')) != signature
            or not isinstance(raw.get('content'), str)
            or len(raw['content'].encode()) > 256 * 1024):
        raise SemanticModelError('E_SEMANTIC_RESPONSE_INVALID', '语义审查模型回复格式无效', 502, False, 1)
    if raw.get('refusal') or raw.get('finish_reason') not in ('stop',):
        raise SemanticModelError('E_SEMANTIC_RESPONSE_INCOMPLETE', '语义审查模型未返回完整候选结果', 502, False, 1)
    usage = raw.get('usage')
    usage = usage if isinstance(usage, dict) else {}
    usage = {key: value for key, value in usage.items()
             if key in ('prompt_tokens', 'completion_tokens', 'total_tokens') and type(value) is int and value >= 0}
    return {'content': raw['content'], 'reply': raw['content'], 'usage': usage,
            'model': str(snapshot.get('model') or '')[:200], 'profile': str(snapshot.get('profile') or '')[:200],
            'signature': signature, 'provider_signature': signature, 'request_count': 1,
            'finish_reason': str(raw.get('finish_reason') or '')[:32], 'refusal': bool(raw.get('refusal'))}
