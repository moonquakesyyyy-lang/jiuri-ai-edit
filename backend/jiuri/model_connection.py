"""按类型与地址离线解析连接；evidence 的 kind 为 official_host、operation_path 或 assumption。

resolved 表示已选出本地适配方式，连接和模型能力仍需实际验证。
无法解析时不返回协议；非法地址返回空 base_url，避免回显 URL 中的凭据。
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit

from .model_hub import PROTOCOL_BY_ID


_CATEGORIES = {"chat", "vision", "image", "tts", "video"}
_OFFICIAL_HOSTS = {
    "api.openai.com": "openai",
    "api.crun.ai": "crun", "crun.ai": "crun",
    "api.minimax.chat": "minimax", "api.minimaxi.com": "minimax",
    "api.minimax.cn": "minimax_v2", "api.minimax.io": "minimax_v2",
    "dashscope.aliyuncs.com": "dashscope",
    "dashscope-intl.aliyuncs.com": "dashscope",
    "dashscope-us.aliyuncs.com": "dashscope",
    "api.siliconflow.cn": "siliconflow", "api.siliconflow.com": "siliconflow",
    "nls-gateway-cn-shanghai.aliyuncs.com": "ali_nls",
    "tts.tencentcloudapi.com": "tc3",
}
_OPERATIONS = (
    (r"/api/v1/client/job/(?:CreateTask|TaskInfo)$", "crun", {"tts", "video"}, ""),
    (r"/v2/(?:video_generation|query/video_generation(?:/[^/]+)?)$", "minimax_v2", {"video"}, ""),
    (r"/v1/(?:video_generation|query/video_generation)$", "minimax", {"video"}, "/v1"),
    (r"/v1/t2a_v2$", "minimax", {"tts"}, "/v1"),
    (r"/api/v1/services/aigc/video-generation/video-synthesis$", "dashscope", {"video"}, ""),
    (r"/api/v1/services/aigc/multimodal-generation/generation$", "dashscope", {"tts"}, ""),
    (r"/(?:v1/)?video/(?:submit|status)$", "siliconflow", {"video"}, "/v1"),
    (r"/chat/completions$", "openai", {"chat", "vision"}, ""),
    (r"/audio/speech$", "openai", {"tts"}, ""),
    (r"/images/(?:generations|edits)$", "openai", {"image"}, ""),
)


def _validated_url(value: str) -> tuple[str, str, str]:
    if not isinstance(value, str):
        raise ValueError
    raw = value.strip()
    if not raw or any(ord(character) < 32 or character.isspace() for character in raw):
        raise ValueError
    if any(character in raw for character in ("\\", "?", "#", "%")):
        raise ValueError
    if "://" not in raw:
        raw = "https://" + raw.lstrip("/")
    parsed = urlsplit(raw)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host or parsed.username is not None:
        raise ValueError
    if parsed.port == 0:
        raise ValueError
    if ":" in host:
        ipaddress.IPv6Address(host)
    else:
        host = host.encode("idna").decode("ascii").lower()
        if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                      for label in host.split(".")):
            raise ValueError
    path = parsed.path.rstrip("/")
    if "//" in path or any(segment in (".", "..") for segment in path.split("/")):
        raise ValueError
    authority = "[" + host + "]" if ":" in host else host
    if parsed.port is not None:
        authority += ":" + str(parsed.port)
    origin = urlunsplit((parsed.scheme, authority, "", "", ""))
    return origin, path, host


def _result(base: str, protocol: str | None, reason: str, evidence: list[dict]) -> dict:
    result = {"status": "resolved" if protocol else "needs_configuration",
              "base_url": base, "reason": reason, "evidence": evidence}
    if protocol:
        spec = PROTOCOL_BY_ID[protocol]
        result.update(protocol=protocol, list_protocol=protocol, list_models=bool(spec.get("list_models")))
    return result


def resolve_connection(base_url: str, category: str, model_id: str = "") -> dict:
    """返回连接建议，不访问网络；模型 ID 不作为中转协议证据。

    未知非视频地址采用 OpenAI 兼容假设，evidence 包含
    {"kind": "assumption", "value": "openai_compatible", "verified": False}。
    非根路径视为调用基址；只在空路径上补 /v1。
    """
    if not isinstance(category, str) or category not in _CATEGORIES:
        return _result("", None, "请选择对话、看图、生图、配音或视频类型", [])
    try:
        origin, path, host = _validated_url(base_url)
    except (ValueError, UnicodeError):
        return _result("", None, "请输入有效 HTTP(S) 基础地址，不含凭据、查询、片段或转义路径", [])
    base = origin + path
    official = _OFFICIAL_HOSTS.get(host)
    evidence = [{"kind": "official_host", "value": host}] if official else []
    if official == "crun" and category == "image":
        return _result(base, None, "当前 Crun 适配器尚未支持生图", evidence)
    for pattern, protocol, categories, suffix in _OPERATIONS:
        match = re.search(pattern, path, re.IGNORECASE)
        if not match:
            continue
        evidence.append({"kind": "operation_path", "value": match.group()})
        normalized = origin + path[:match.start()] + suffix
        if category not in categories:
            return _result(normalized, None, "操作地址与所选模型类型不匹配，请确认类型或基础地址", evidence)
        if protocol == "openai" and normalized == origin:
            normalized += "/v1"
        return _result(normalized, protocol, "已按操作路径选择接口格式，连接尚未验证", evidence)
    if re.search(r"/api/v1/services(?:/|$)", path):
        return _result(base, None, "该百炼服务操作路径尚未适配，请提供对应类型的受支持接口", evidence)
    if re.search(r"/(?:CreateTask|TaskInfo|video_generation|t2a_v2|submit|status|completions|"
                 r"generations|edits|responses|messages)$", path, re.IGNORECASE):
        return _result(base, None, "操作地址无法确定受支持的接口格式，请确认完整路径", evidence)
    if official == "crun":
        if category not in ("tts", "video"):
            return _result(base, None, "当前 Crun 原生适配器支持配音和视频，请提供所选类型的兼容接口地址", evidence)
        path = re.sub(r"/(?:api/v1/client/job|api/v1|client/job)/?$", "", path)
        return _result(origin + path, "crun", "已识别 Crun 官方任务接口", evidence)
    if official in ("minimax", "minimax_v2"):
        if category in ("image", "vision"):
            return _result(base, None, "该官方地址的所选类型尚未适配", evidence)
        if category == "video":
            if path.endswith("/v1"):
                protocol = "minimax"
            elif path.endswith("/v2"):
                protocol = "minimax_v2"
                path = path[:-3]
            else:
                protocol = official
            if protocol == "minimax" and not path:
                path = "/v1"
        else:
            if path.endswith("/v2"):
                return _result(base, None, "该 V2 基础地址用于视频，请提供所选类型的 V1 地址", evidence)
            protocol = "openai" if category == "chat" else "minimax"
            if not path:
                path = "/v1"
        return _result(origin + path, protocol, "已按 MiniMax 官方地址与类型选择接口", evidence)
    if official == "dashscope":
        if category in ("chat", "vision"):
            if not path:
                path = "/compatible-mode/v1"
            if not path.endswith("/compatible-mode/v1"):
                return _result(base, None, "百炼对话和看图需 compatible-mode/v1 兼容地址", evidence)
            protocol = "openai"
        elif category in ("tts", "video"):
            if path.endswith("/compatible-mode/v1"):
                return _result(base, None, "百炼配音和视频需原生服务基础地址", evidence)
            path = re.sub(r"/api/v1$", "", path)
            protocol = "dashscope"
        else:
            return _result(base, None, "当前百炼原生适配器尚未支持生图", evidence)
        return _result(origin + path, protocol, "已按百炼官方地址与类型选择接口", evidence)
    if official in ("ali_nls", "tc3"):
        if category != "tts":
            return _result(base, None, "该官方地址仅支持配音", evidence)
        return _result(base, official, "已识别官方语音接口，需配置两条凭据", evidence)
    if official in ("openai", "siliconflow"):
        if category == "video" and official == "openai":
            return _result(base, None, "当前 OpenAI 视频接口尚未适配", evidence)
        protocol = "siliconflow" if category == "video" else "openai"
        return _result(origin + (path or "/v1"), protocol, "已按官方地址与类型选择接口", evidence)
    if category == "video":
        return _result(base, None, "视频中转接口格式待确认，请提供完整操作地址或配置接口格式", evidence)
    evidence.append({"kind": "assumption", "value": "openai_compatible", "verified": False})
    return _result(origin + (path or "/v1"), "openai", "暂按 OpenAI 兼容格式连接，该假设尚未验证", evidence)
