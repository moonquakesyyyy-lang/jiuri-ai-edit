from __future__ import annotations

import json
import socket
import urllib.request

import pytest

from jiuri.model_connection import resolve_connection
from jiuri.model_hub import PROTOCOL_BY_ID


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("连接解析必须完全离线")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", blocked)


@pytest.mark.parametrize("path,category,protocol,base_path", [
    ("/api/v1/client/job/CreateTask", "video", "crun", ""),
    ("/api/v1/client/job/TaskInfo/", "tts", "crun", ""),
    ("/v1/video_generation", "video", "minimax", "/v1"),
    ("/v1/query/video_generation", "video", "minimax", "/v1"),
    ("/v2/video_generation", "video", "minimax_v2", ""),
    ("/v2/query/video_generation/fixture-task", "video", "minimax_v2", ""),
    ("/v1/t2a_v2", "tts", "minimax", "/v1"),
    ("/api/v1/services/aigc/video-generation/video-synthesis", "video", "dashscope", ""),
    ("/api/v1/services/aigc/multimodal-generation/generation", "tts", "dashscope", ""),
    ("/v1/video/submit", "video", "siliconflow", "/v1"),
    ("/v1/video/status", "video", "siliconflow", "/v1"),
    ("/video/submit", "video", "siliconflow", "/v1"),
    ("/video/status", "video", "siliconflow", "/v1"),
    ("/v1/chat/completions", "chat", "openai", "/v1"),
    ("/v1/chat/completions", "vision", "openai", "/v1"),
    ("/v1/audio/speech", "tts", "openai", "/v1"),
    ("/v1/images/generations", "image", "openai", "/v1"),
    ("/v1/images/edits", "image", "openai", "/v1"),
])
@pytest.mark.parametrize("prefix", ["", "/relay/team/vendor"])
def test_operation_paths_preserve_forwarding_prefix(path, category, protocol, base_path, prefix):
    result = resolve_connection("https://relay.example" + prefix + path, category)
    assert result["status"] == "resolved"
    assert result["base_url"] == "https://relay.example" + prefix + base_path
    assert result["protocol"] == result["list_protocol"] == protocol
    assert result["list_models"] == bool(PROTOCOL_BY_ID[protocol].get("list_models"))
    assert result["evidence"][0]["kind"] == "operation_path"


@pytest.mark.parametrize("host,category,protocol,path", [
    ("api.openai.com", "chat", "openai", "/v1"),
    ("api.openai.com", "tts", "openai", "/v1"),
    ("api.crun.ai", "video", "crun", ""),
    ("crun.ai", "tts", "crun", ""),
    ("api.minimax.chat", "video", "minimax", "/v1"),
    ("api.minimax.cn", "video", "minimax_v2", ""),
    ("api.minimax.io", "tts", "minimax", "/v1"),
    ("api.minimax.cn", "chat", "openai", "/v1"),
    ("dashscope.aliyuncs.com", "video", "dashscope", ""),
    ("dashscope-intl.aliyuncs.com", "tts", "dashscope", ""),
    ("dashscope-us.aliyuncs.com", "vision", "openai", "/compatible-mode/v1"),
    ("api.siliconflow.cn", "video", "siliconflow", "/v1"),
    ("api.siliconflow.com", "image", "openai", "/v1"),
    ("tts.tencentcloudapi.com", "tts", "tc3", ""),
    ("nls-gateway-cn-shanghai.aliyuncs.com", "tts", "ali_nls", ""),
])
def test_exact_official_hosts(host, category, protocol, path):
    result = resolve_connection(host.upper(), category)
    assert result["status"] == "resolved"
    assert result["protocol"] == protocol
    assert result["base_url"] == "https://" + host + path
    assert result["evidence"][0] == {"kind": "official_host", "value": host}


@pytest.mark.parametrize("category", ["chat", "vision", "image", "tts"])
@pytest.mark.parametrize("path", ["", "/", "/forward/api/v3/", "/forward/v1"])
def test_unknown_nonvideo_is_explicit_unverified_assumption(category, path):
    result = resolve_connection("relay.example:8443" + path, category, "MiniMax-H3")
    assert result["protocol"] == "openai"
    assert result["base_url"] == "https://relay.example:8443" + (path.rstrip("/") or "/v1")
    assert result["evidence"] == [{"kind": "assumption", "value": "openai_compatible", "verified": False}]


@pytest.mark.parametrize("model", ["", "bytedance/seedance2-5-t2v", "MiniMax-H3", "wan2.7-t2v", "gpt-4o"])
@pytest.mark.parametrize("host", ["relay.example", "api.crun.ai.evil.example", "evil-api.minimax.cn",
                                  "api.siliconflow.cn.evil.example", "relay.api.crun.ai"])
def test_unknown_video_and_suffix_hosts_require_configuration(host, model):
    result = resolve_connection("https://" + host, "video", model)
    assert result["status"] == "needs_configuration"
    assert "protocol" not in result
    assert result["evidence"] == []


@pytest.mark.parametrize("base", [
    "", None, "https://", "https:///path", "ftp://relay.example", "https://[bad",
    "https://relay.example:bad", "https://relay.example:65536", "https://relay.example:0",
    "https://user:dummy-secret@relay.example/v1", "https://relay.example/v1?key=dummy-secret",
    "https://relay.example/v1?", "https://relay.example/v1#dummy-secret", "https://relay.example/a b",
    "https://relay.example/\npath", "https://api.crun.ai\\@evil.example", "https://api.crun.ai%2eevil.example",
    "https://relay.example/%2e%2e/v1", "https://relay.example/a/../v1", "https://relay.example//v1",
])
def test_bad_urls_return_sanitized_validation_result(base):
    result = resolve_connection(base, "tts")
    assert result["status"] == "needs_configuration"
    assert result["base_url"] == ""
    assert "dummy-secret" not in json.dumps(result)
    assert "protocol" not in result


@pytest.mark.parametrize("base,category", [
    ("https://relay.example/v1/audio/speech", "video"),
    ("https://relay.example/api/v1/client/job/CreateTask", "chat"),
    ("https://relay.example/v2/video_generation", "tts"),
    ("https://api.crun.ai", "image"),
    ("https://api.crun.ai/v1/images/generations", "image"),
    ("https://api.openai.com", "video"),
    ("https://dashscope.aliyuncs.com", "image"),
    ("https://dashscope.aliyuncs.com/compatible-mode/v1", "video"),
    ("https://relay.example/api/v1/services/aigc/text2image/image-synthesis", "image"),
    ("https://relay.example/v1/responses", "chat"),
    ("https://api.minimax.io/v2", "tts"),
    ("https://api.minimax.cn/v2", "chat"),
])
def test_incompatible_or_unsupported_endpoints_need_configuration(base, category):
    result = resolve_connection(base, category)
    assert result["status"] == "needs_configuration"
    assert "protocol" not in result
    assert result["reason"]


def test_explicit_minimax_v1_overrides_official_root_default():
    result = resolve_connection("https://api.minimax.cn/v1/video_generation", "video", "MiniMax-H3")
    assert result["protocol"] == "minimax"
    assert result["base_url"] == "https://api.minimax.cn/v1"


@pytest.mark.parametrize("category", ["unknown", "", None, []])
def test_invalid_category_is_handled(category):
    assert resolve_connection("relay.example", category)["status"] == "needs_configuration"


def test_local_ipv6_base_is_preserved():
    assert resolve_connection("http://[::1]:8000", "chat")["base_url"] == "http://[::1]:8000/v1"


@pytest.mark.parametrize("path,category", [
    ("/chat/completions", "chat"), ("/audio/speech", "tts"), ("/images/edits", "image"),
])
def test_openai_operation_at_root_adds_version(path, category):
    result = resolve_connection("https://relay.example" + path, category)
    assert result["base_url"] == "https://relay.example/v1"
    assert result["protocol"] == "openai"


@pytest.mark.parametrize("base,category", [
    ("https://api.openai.com", "chat"), ("https://api.crun.ai/api/v1", "video"),
    ("https://api.minimax.io/v2", "video"), ("https://api.minimax.chat", "tts"),
    ("https://dashscope.aliyuncs.com", "vision"), ("https://api.siliconflow.cn", "video"),
    ("https://relay.example/forward/v3", "chat"),
])
def test_repeated_resolution_preserves_normalized_base_and_protocol(base, category):
    first = resolve_connection(base, category)
    second = resolve_connection(first["base_url"], category)
    assert first["status"] == second["status"] == "resolved"
    assert first["base_url"] == second["base_url"]
    assert first["protocol"] == second["protocol"]


def test_returned_evidence_can_be_modified_without_affecting_future_results():
    first = resolve_connection("relay.example", "chat")
    first["evidence"][0]["verified"] = True
    assert resolve_connection("relay.example", "chat")["evidence"][0]["verified"] is False
