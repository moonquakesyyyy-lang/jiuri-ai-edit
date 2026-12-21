# -*- coding: utf-8 -*-
"""OpenAI-compatible chat response normalization tests; no provider calls."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEGACY_SRC = ROOT / "legacy" / "app" / "src"
if str(LEGACY_SRC) not in sys.path:
    sys.path.insert(0, str(LEGACY_SRC))

bch_ai = pytest.importorskip("bch_ai")


class FakeChat:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def _reply(monkeypatch, response):
    chat = FakeChat(response)
    monkeypatch.setattr(bch_ai, "_client", lambda *_args, **_kwargs:
                        SimpleNamespace(chat=SimpleNamespace(
                            completions=SimpleNamespace(create=chat.create))))
    return chat


def _choice(content=None, reasoning=None, finish="stop"):
    message = SimpleNamespace(content=content, reasoning_content=reasoning, refusal=None)
    choice = SimpleNamespace(message=message, finish_reason=finish)
    usage = SimpleNamespace(prompt_tokens=12, completion_tokens=34, total_tokens=46)
    return SimpleNamespace(choices=[choice], usage=usage, model="mock-chat")


def test_chat_accepts_text_parts_and_sends_history(monkeypatch):
    chat = _reply(monkeypatch, _choice(content=[{"type": "text", "text": "{\"reply\":"},
                                                {"type": "text", "text": "\"ok\"}"}]))
    result = bch_ai.chat(
        {"ai_model": "mock-chat", "ai_provider": "custom", "provider_name": "mock"},
        "current turn", system="JSON only", messages=[
            {"role": "user", "content": "first turn"},
            {"role": "assistant", "content": "prior reply"},
            {"role": "system", "content": "must be ignored"},
        ], log=lambda _message: None, return_metadata=True)
    assert result["reply"] == '{"reply":"ok"}'
    assert result["finish_reason"] == "stop"
    assert result["usage"]["completion_tokens"] == 34
    assert [item["role"] for item in chat.kwargs["messages"]] == [
        "system", "user", "assistant", "user"]
    assert "must be ignored" not in str(chat.kwargs["messages"])


def test_reasoning_only_response_is_diagnostic_not_answer(monkeypatch):
    private_reasoning = '{"tool_calls":[{"tool":"start_render"}]}'
    _reply(monkeypatch, _choice(content=None, reasoning=private_reasoning, finish="length"))
    result = bch_ai.chat(
        {"ai_model": "mock-chat", "ai_provider": "custom", "provider_name": "mock"},
        "make a plan", log=lambda _message: None, return_metadata=True)
    assert result["reply"] == ""
    assert result["finish_reason"] == "length"
    assert result["has_reasoning_content"] is True
    assert result["reasoning_content_chars"] == len(private_reasoning)
    assert private_reasoning not in str(result)


def test_empty_stop_response_keeps_usage_without_fabricating_text(monkeypatch):
    _reply(monkeypatch, _choice(content="", finish="stop"))
    result = bch_ai.chat(
        {"ai_model": "mock-chat", "ai_provider": "custom", "provider_name": "mock"},
        "hello", log=lambda _message: None, return_metadata=True)
    assert result["reply"] == ""
    assert result["finish_reason"] == "stop"
    assert result["has_reasoning_content"] is False
    assert result["usage"] == {"prompt_tokens": 12, "completion_tokens": 34,
                               "total_tokens": 46}


@pytest.mark.parametrize("status,message,expected_calls", [
    (400, "response_format json_object is not supported", 2),
    (400, "unknown parameter: response_format", 2),
    (400, "max_tokens must be positive", 1),
    (401, "invalid api key", 1),
    (429, "too many requests", 1),
    (503, "service unavailable", 1),
])
def test_json_fallback_only_handles_explicit_format_rejection(monkeypatch, status, message, expected_calls):
    import httpx
    import openai

    calls = []
    response = httpx.Response(status, request=httpx.Request("POST", "http://127.0.0.1/v1/chat/completions"))
    error_type = {400: openai.BadRequestError, 401: openai.AuthenticationError,
                  429: openai.RateLimitError, 503: openai.InternalServerError}[status]

    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise error_type(message, response=response, body={"error": {"message": message}})
        return _choice(content='{"reply":"ok"}')

    monkeypatch.setattr(bch_ai, "_client", lambda *_args, **_kwargs: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    kwargs = dict(system="Return JSON", messages=[{"role": "user", "content": "prior"}],
                  json_mode=True, json_fallback=True, return_metadata=True, log=lambda _: None)
    cfg = {"ai_model": "mock-chat", "ai_provider": "custom", "provider_name": "mock"}
    if expected_calls == 2:
        result = bch_ai.chat(cfg, "current", **kwargs)
        assert result["reply"] == '{"reply":"ok"}'
        assert result["response_format"] == "prompt_json" and result["format_fallback"] is True
        assert "response_format" not in calls[1]
        assert calls[1]["messages"] == calls[0]["messages"]
    else:
        with pytest.raises(RuntimeError):
            bch_ai.chat(cfg, "current", **kwargs)
    assert len(calls) == expected_calls
    assert calls[0]["response_format"] == {"type": "json_object"}


def test_supported_json_response_preserves_diagnostics(monkeypatch):
    chat = _reply(monkeypatch, _choice(content='{"reply":"ok"}'))
    result = bch_ai.chat({"ai_model": "mock-chat", "ai_provider": "custom"}, "JSON",
                         json_mode=True, json_fallback=True, return_metadata=True, log=lambda _: None)
    assert chat.kwargs["response_format"] == {"type": "json_object"}
    assert result["response_format"] == "json_object" and result["format_fallback"] is False


def test_agent_schema_limits_registered_tool_names_and_reaches_sdk(monkeypatch):
    from jiuri.agent_tool_registry import TOOLS, decision_schema
    import jsonschema

    schema = decision_schema()
    from jsonschema import Draft202012Validator
    Draft202012Validator.check_schema(schema)
    valid = {"tool_calls": [{"tool": "assess_material_quality", "args": {
        "asset_ids": ["asset-a"], "_tool": "assess_material_quality"}}]}
    jsonschema.validate(valid, schema)
    assert {variant["properties"]["tool"]["enum"][0]
            for variant in schema["properties"]["tool_calls"]["items"]["anyOf"]} == set(TOOLS)
    for invalid in ({"tool_calls": [{"tool": "inspect_material_quality", "args": {}}]},
                    {"tool_calls": [{"tool": "research_web", "args": {
                        "query": "books", "_tool": "assess_material_quality"}}]},
                    {"tool_calls": [{"tool": "assess_material_quality", "args": {"root": "agent"}}]},
                    {"tool_calls": valid["tool_calls"] * 2}, {"tool_calls": [], "action": "propose_plan"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(invalid, schema)
    chat = _reply(monkeypatch, _choice(content='{"tool_calls":[]}'))
    result = bch_ai.chat({"ai_model": "mock-chat", "ai_provider": "custom"}, "JSON",
        json_mode=True, json_schema=schema, json_fallback=True, return_metadata=True, log=lambda _: None)
    assert chat.kwargs["response_format"]["json_schema"]["schema"] == schema
    assert result["response_format"] == "json_schema" and result["format_fallback"] is False


def test_llama_tool_schema_uses_supported_alternation_constructs():
    from jiuri.agent_tool_registry import TOOLS, decision_schema

    schema = decision_schema()
    variants = schema["properties"]["tool_calls"]["items"]["anyOf"]
    assert len(variants) == len(TOOLS)
    for variant in variants:
        name = variant["properties"]["tool"]["enum"][0]
        args = variant["properties"]["args"]
        assert args["properties"]["_tool"]["enum"] == [name]
        assert "allOf" not in str(args)


@pytest.mark.parametrize("failure", ["timeout", "unsupported"])
def test_format_fallback_requires_opt_in_and_never_retries_timeouts(monkeypatch, failure):
    import httpx
    import openai

    calls = []
    request = httpx.Request("POST", "http://127.0.0.1/v1/chat/completions")

    def create(**kwargs):
        calls.append(kwargs)
        if failure == "timeout":
            raise openai.APITimeoutError(request=request)
        raise openai.BadRequestError("response_format is not supported",
                                     response=httpx.Response(400, request=request), body={})

    monkeypatch.setattr(bch_ai, "_client", lambda *_args, **_kwargs: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    with pytest.raises(RuntimeError):
        bch_ai.chat({"ai_model": "mock-chat", "ai_provider": "custom"}, "JSON",
                    json_mode=True, json_fallback=failure == "timeout", log=lambda _: None)
    assert len(calls) == 1
