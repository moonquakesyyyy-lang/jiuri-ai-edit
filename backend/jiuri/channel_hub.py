# -*- coding: utf-8 -*-
"""渠道—模型—协议双层解耦配置中心（channel_hub）。

设计理念（对标 video-canvas 渠道模型重构）：
- 渠道（Channel）只管「连到哪、什么凭证、自定义请求头、并发限流」，彻底不含协议概念；
- 模型（ChannelModel）归属某个渠道，自己声明能力（text/image/video/audio/agent）、
  绑定的 JS 协议插件（含锁定版本号与协议专属 settings）、结构化 capabilities 与可选成本参考 pricing；
- 无感迁移：首次加载时若尚无 channel_hub，自动把用户已有 model_hub 的服务商、密钥与模型无损迁移进来；
- 反向兼容投影：保存渠道/模型/用途映射时同步维护旧 model_hub 投影，现有混剪/复刻/配音老链路零中断。
"""
from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from . import model_hub, models as model_rules
from .plugin_sandbox import FORBIDDEN_PLUGIN_HEADERS, HEADER_TOKEN_RE, PluginRegistry, _redact_secrets
from .version import HTTP_USER_AGENT

CHANNEL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MODEL_KEY_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,119}$")
VALID_MODEL_KINDS = {"", "text", "image", "video", "audio", "agent"}
VALID_BILLINGS = {"per_call", "per_second", "token"}
MAX_CUSTOM_HEADERS = 32
MAX_HEADER_VALUE_LEN = 1024


class ChannelHubError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _mask(value: str) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return text[:4] + "*" * (len(text) - 8) + text[-4:]


def _slugify(raw: str, prefix: str = "ch") -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", str(raw or "").strip().lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if cleaned and CHANNEL_KEY_RE.match(cleaned):
        return cleaned[:48]
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def default_capabilities(kind: str) -> dict[str, Any]:
    if kind == "video":
        return {
            "ops": ["t2v", "i2v", "omni"],
            "refs": {
                "image": {"on": True, "max": 4, "max_mb": 10},
                "audio": {"on": True, "max": 1, "max_mb": 15},
                "video": {"on": True, "max": 1, "max_mb": 100},
            },
            "prompt": {"max_length": 2000},
            "params": {
                "ratio": {"type": "enum", "label": "比例", "open": True, "options": ["Auto", "16:9", "9:16", "4:3", "3:4", "1:1"], "default": "16:9"},
                "resolution": {"type": "enum", "label": "清晰度", "open": True, "options": ["720P", "1080P", "4K"], "default": "720P", "spec": True},
                "duration": {"type": "number", "label": "视频时长", "open": True, "min": 4, "max": 15, "step": 1, "default": 5, "unit": "秒"},
                "audio": {"type": "boolean", "label": "生成音频", "open": True, "default": True, "spec": True},
                "count": {"type": "enum", "label": "生成数量", "open": True, "options": [1, 2, 4], "default": 1, "fanout": True, "unit": "个"},
            },
        }
    if kind == "image":
        return {
            "ops": ["t2i", "i2i"],
            "refs": {
                "image": {"on": True, "max": 4, "max_mb": 10},
                "audio": {"on": False, "max": 0, "max_mb": 0},
                "video": {"on": False, "max": 0, "max_mb": 0},
            },
            "prompt": {"max_length": 1500},
            "params": {
                "ratio": {"type": "enum", "label": "比例", "open": True, "options": ["Auto", "1:1", "16:9", "9:16", "4:3", "3:4"], "default": "1:1"},
                "resolution": {"type": "enum", "label": "清晰度", "open": True, "options": ["1K", "2K", "4K"], "default": "1K", "spec": True},
                "count": {"type": "enum", "label": "生成数量", "open": True, "options": [1, 2, 4], "default": 1, "fanout": True, "unit": "张"},
            },
        }
    if kind == "audio":
        return {
            "refs": {
                "image": {"on": False, "max": 0, "max_mb": 0},
                "audio": {"on": True, "max": 1, "max_mb": 15},
                "video": {"on": False, "max": 0, "max_mb": 0},
            },
            "prompt": {"max_length": 2000},
            "params": {},
        }
    if kind in ("text", "agent"):
        return {
            "prompt": {"max_length": 32000},
            "context": {"window": 128000, "output": 8192},
            "system": "",
            "vision": kind == "agent",
            "video": False,
            "params": {},
        }
    return {"prompt": {"max_length": 2000}, "params": {}}


def default_pricing(kind: str) -> dict[str, Any]:
    if kind == "video":
        return {"billing": "per_second", "currency": "CNY", "unit": 0, "per_second": 0, "tiers": []}
    if kind in ("text", "agent"):
        return {"billing": "token", "currency": "CNY", "token_in": 0, "token_out": 0, "tiers": []}
    return {"billing": "per_call", "currency": "CNY", "unit": 0, "tiers": []}


def _guess_vendor(text: str) -> str:
    low = str(text or "").lower()
    mapping = [
        ("doubao", "doubao"), ("seedance", "doubao"), ("seedream", "doubao"), ("seed-audio", "doubao"), ("volc", "volcengine"),
        ("kling", "kling"), ("jimeng", "jimeng"), ("vidu", "vidu"),
        ("minimax", "minimax"), ("hailuo", "hailuo"), ("speech-2", "minimax"), ("speech-02", "minimax"),
        ("gpt", "openai"), ("sora", "sora"), ("dall-e", "openai"), ("openai", "openai"),
        ("claude", "anthropic"), ("anthropic", "anthropic"),
        ("gemini", "google"), ("veo", "google"), ("google", "google"), ("vertex", "google"),
        ("qwen", "qwen"), ("wan", "qwen"), ("dashscope", "qwen"), ("bailian", "qwen"), ("alibaba", "qwen"),
        ("deepseek", "deepseek"), ("grok", "xai"), ("xai", "xai"), ("suno", "sunoapi"), ("incho", "incho"),
        ("crun", "crun"), ("glm", "zhipu"), ("moonshot", "kimi"), ("kimi", "kimi"), ("agnes", "agnes"),
    ]
    for needle, vendor in mapping:
        if needle in low:
            return vendor
    return ""


def _legacy_kind_and_plugin(legacy_protocol: str, legacy_kinds: list[str], registry: PluginRegistry) -> tuple[str, str]:
    kinds_set = set(legacy_kinds or [])
    if kinds_set & {"video_t2v", "video_i2v", "video_r2v"}:
        kind = "video"
        proto_map = {
            "crun": "crun-video",
            "minimax": "hailuo",
            "minimax_v2": "hailuo",
            "dashscope": "alibaba-video",
            "openai": "new-api-video",
        }
        pkey = proto_map.get(legacy_protocol, "new-api-video")
    elif "image" in kinds_set:
        kind = "image"
        pkey = "alibaba-image" if legacy_protocol == "dashscope" else "openai-image"
    elif "tts" in kinds_set:
        kind = "audio"
        pkey = "crun-tts" if legacy_protocol == "crun" else "doubao-audio"
    elif "chat" in kinds_set or "vision" in kinds_set:
        kind = "agent"
        pkey = ""
    else:
        kind = ""
        pkey = ""
    if pkey and registry.resolve(pkey) is None:
        pkey = ""
    return kind, pkey


def migrate_from_legacy_hub(legacy_hub: dict[str, Any], registry: PluginRegistry) -> dict[str, Any]:
    """将已有 model_hub 无损迁移到 channel_hub 结构（保留全部密钥与模型映射）。"""
    channels: list[dict[str, Any]] = []
    models: list[dict[str, Any]] = []
    used_model_keys: set[str] = set()
    model_key_lookup: dict[tuple[str, str], str] = {}

    for idx, p in enumerate(legacy_hub.get("providers") or []):
        if not isinstance(p, dict):
            continue
        ckey = _slugify(str(p.get("id") or p.get("name") or f"ch-{idx + 1}"))
        existing_ckeys = {c["key"] for c in channels}
        base_ckey = ckey
        n = 2
        while ckey in existing_ckeys:
            ckey = f"{base_ckey}-{n}"
            n += 1

        channels.append({
            "key": ckey,
            "legacy_provider_id": str(p.get("id") or ckey),
            "name": str(p.get("name") or p.get("id") or ckey),
            "base_url": str(p.get("base_url") or ""),
            "api_key": str(p.get("api_key") or ""),
            "secret_key": str(p.get("api_key2") or ""),
            "key_in_engine": bool(p.get("key_in_engine")),
            "secret_key_in_engine": bool(p.get("key2_in_engine")),
            "key_source_profile": str(p.get("key_source_profile") or ""),
            "headers": {},
            "rate_limit": {"rps": None, "max_concurrency": None, "max_running": None},
            "enabled": True,
            "sort": (idx + 1) * 10,
        })

        p_proto = str(p.get("protocol") or "openai")
        for midx, m in enumerate(p.get("models") or []):
            if not isinstance(m, dict):
                continue
            upstream_id = str(m.get("id") or "").strip()
            if not upstream_id:
                continue
            m_proto = str(m.get("protocol") or p_proto)
            m_kinds = m.get("kinds") if isinstance(m.get("kinds"), list) else []
            kind, plugin_key = _legacy_kind_and_plugin(m_proto, m_kinds, registry)

            raw_mkey = re.sub(r"[^a-zA-Z0-9._:-]+", "-", upstream_id).strip("-") or f"model-{midx + 1}"
            mkey = raw_mkey
            if mkey in used_model_keys:
                mkey = f"{ckey}-{raw_mkey}"
            suffix = 2
            base_mkey = mkey
            while mkey in used_model_keys:
                mkey = f"{base_mkey}-{suffix}"
                suffix += 1
            used_model_keys.add(mkey)
            model_key_lookup[(str(p.get("id") or ""), upstream_id)] = mkey

            protocol_obj = None
            if kind and kind != "agent" and plugin_key:
                resolved = registry.resolve(plugin_key)
                if resolved:
                    protocol_obj = {
                        "plugin": plugin_key,
                        "version": resolved["version"],
                        "settings": {
                            sk: sdef["default"]
                            for sk, sdef in (resolved["meta"].get("channelSettings") or {}).items()
                            if "default" in sdef
                        },
                    }
            caps = default_capabilities(kind)
            if kind == "agent" and "vision" in m_kinds:
                caps["vision"] = True
            models.append({
                "key": mkey,
                "channel_key": ckey,
                "upstream_model": upstream_id,
                "label": upstream_id,
                "vendor": _guess_vendor(f"{upstream_id} {plugin_key} {m_proto}"),
                "hint": "",
                "tags": [],
                "kind": kind,
                "protocol": protocol_obj,
                "capabilities": caps,
                "pricing": default_pricing(kind),
                "enabled": bool(kind and (kind == "agent" or protocol_obj)),
                "sort": (midx + 1) * 10,
                "legacy_protocol": m_proto,
                "legacy_kinds": list(m_kinds),
            })

    assignments: dict[str, dict[str, str]] = {}
    chan_by_legacy = {c.get("legacy_provider_id"): c["key"] for c in channels}
    for use in model_hub.USE_IDS:
        old_a = (legacy_hub.get("assignments") or {}).get(use) or {}
        old_pid = str(old_a.get("provider") or "")
        old_mid = str(old_a.get("model") or "")
        ckey = chan_by_legacy.get(old_pid, "")
        mkey = model_key_lookup.get((old_pid, old_mid), "")
        entry = {"channel_key": ckey, "model_key": mkey}
        if use == "tts":
            entry["voice"] = str(old_a.get("voice") or "")
        assignments[use] = entry

    return {
        "schema_version": 1,
        "channels": channels,
        "models": models,
        "assignments": assignments,
        "migrated_from_model_hub": True,
    }


def load_channel_hub(settings, registry: PluginRegistry, legacy_image: dict | None = None) -> dict[str, Any]:
    stored = settings.get("channel_hub")
    if isinstance(stored, dict) and isinstance(stored.get("channels"), list) and isinstance(stored.get("models"), list):
        data = copy.deepcopy(stored)
        data.setdefault("assignments", {})
        for use in model_hub.USE_IDS:
            data["assignments"].setdefault(use, {"channel_key": "", "model_key": "", **({"voice": ""} if use == "tts" else {})})
        return data
    legacy = model_hub.load(settings, legacy_image)
    migrated = migrate_from_legacy_hub(legacy, registry)
    settings.update({"channel_hub": migrated})
    return copy.deepcopy(migrated)


def save_channel_hub_state(settings, hub: dict[str, Any]) -> None:
    settings.update({"channel_hub": copy.deepcopy(hub)})


def validate_headers(raw_headers: Any) -> dict[str, str]:
    if raw_headers is None:
        return {}
    if not isinstance(raw_headers, dict):
        raise ChannelHubError("自定义请求头必须为键值对对象")
    if len(raw_headers) > MAX_CUSTOM_HEADERS:
        raise ChannelHubError(f"自定义请求头最多 {MAX_CUSTOM_HEADERS} 条")
    out: dict[str, str] = {}
    for k, v in raw_headers.items():
        name = str(k or "").strip()
        if not name:
            continue
        if not HEADER_TOKEN_RE.match(name):
            raise ChannelHubError(f"请求头名称不合法：{name}")
        if name.lower() in FORBIDDEN_PLUGIN_HEADERS:
            raise ChannelHubError(f"禁止在自定义请求头中设置受保护头：{name}")
        val = str(v or "").strip()
        if len(val) > MAX_HEADER_VALUE_LEN or "\r" in val or "\n" in val:
            raise ChannelHubError(f"请求头 {name} 的值过长或包含非法换行")
        out[name] = val
    return out


def validate_rate_limit(raw_limit: Any) -> dict[str, int | None]:
    if not isinstance(raw_limit, dict):
        return {"rps": None, "max_concurrency": None, "max_running": None}
    out: dict[str, int | None] = {}
    for field in ("rps", "max_concurrency", "max_running"):
        val = raw_limit.get(field)
        if val is None or val == "":
            out[field] = None
            continue
        try:
            num = int(val)
        except (TypeError, ValueError):
            raise ChannelHubError(f"限流参数 {field} 必须是正整数") from None
        if num < 1 or num > 100000:
            raise ChannelHubError(f"限流参数 {field} 范围必须在 1–100000 之间")
        out[field] = num
    return out


def validate_base_url(raw: Any, required: bool = True) -> str:
    text = str(raw or "").strip()
    if not text:
        if required:
            raise ChannelHubError("Base URL 不能为空")
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in text) or "\\" in text:
        raise ChannelHubError("Base URL 包含空白或非法字符")
    normalized = model_rules.normalize_base_url(text)
    parsed = urllib.parse.urlsplit(normalized)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ChannelHubError("Base URL 必须以 http:// 或 https:// 开头")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ChannelHubError("Base URL 不能包含用户名密码、查询参数或锚点")
    return normalized.rstrip("/")


def check_model_enable_chain(model: dict[str, Any], channels_by_key: dict[str, dict[str, Any]], registry: PluginRegistry) -> list[str]:
    """启用检查链：返回阻断原因列表；空列表代表可启用。"""
    issues: list[str] = []
    if not str(model.get("label") or "").strip():
        issues.append("展示名称不能为空")
    if not str(model.get("upstream_model") or "").strip():
        issues.append("上游模型标识不能为空")
    kind = str(model.get("kind") or "")
    if not kind or kind not in VALID_MODEL_KINDS:
        issues.append("请先选择模型能力（文本 / 图片 / 视频 / 音频 / Agent）")
    ch = channels_by_key.get(str(model.get("channel_key") or ""))
    if not ch:
        issues.append("所属渠道不存在")
        return issues
    if not ch.get("enabled", True):
        issues.append(f"所属渠道「{ch.get('name')}」已停用")
    has_key = bool(str(ch.get("api_key") or "").strip()) or bool(ch.get("key_in_engine"))
    if kind == "agent":
        if not has_key and not str(ch.get("base_url") or "").startswith("http://127.0.0.1"):
            issues.append("Agent 模型所在渠道尚未填写 API Key")
        return issues
    if not kind:
        return issues
    proto = model.get("protocol")
    if not isinstance(proto, dict) or not proto.get("plugin"):
        issues.append("该模型还没有选择调用协议插件")
        return issues
    plugin = registry.resolve(str(proto["plugin"]), str(proto.get("version") or ""))
    if not plugin:
        issues.append(f"模型锁定的协议插件版本不存在（{proto['plugin']}@{proto.get('version') or 'latest'}）")
        return issues
    if not plugin.get("enabled", True):
        issues.append(f"所选协议插件「{plugin['meta'].get('name') or proto['plugin']}」已停用")
    if plugin.get("kind") != kind:
        issues.append(f"协议插件能力（{plugin.get('kind')}）与模型能力（{kind}）不匹配")
    auth_type = str(((plugin["meta"].get("auth") or {}).get("type")) or "none")
    if auth_type != "none" and not has_key:
        issues.append("该协议需要鉴权，但所属渠道尚未配置 API Key")
    return issues


def upsert_channel(hub: dict[str, Any], payload: dict[str, Any], existing_key: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ChannelHubError("渠道参数必须是 JSON 对象")
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 128:
        raise ChannelHubError("渠道名称必填且不超过 128 字")

    channels = copy.deepcopy(hub.get("channels") or [])
    by_key = {c["key"]: c for c in channels}
    if existing_key:
        if existing_key not in by_key:
            raise ChannelHubError(f"渠道不存在：{existing_key}", 404)
        ckey = existing_key
        prev = by_key[existing_key]
    else:
        raw_key = str(payload.get("key") or "").strip().lower()
        ckey = raw_key if raw_key else _slugify(name)
        if not CHANNEL_KEY_RE.match(ckey):
            raise ChannelHubError("渠道标识只能包含小写字母、数字和连字符，且须以字母或数字开头")
        if ckey in by_key:
            # 自动生成的 key 撞车时追加后缀；用户手填撞车直接 409
            if raw_key:
                raise ChannelHubError(f"渠道标识已存在：{ckey}", 409)
            base_k = ckey[:56]
            idx = 2
            while f"{base_k}-{idx}" in by_key:
                idx += 1
            ckey = f"{base_k}-{idx}"
        prev = {}

    base_url = validate_base_url(payload.get("base_url", prev.get("base_url", "")), required=True)
    headers = validate_headers(payload.get("headers", prev.get("headers", {})))
    rate_limit = validate_rate_limit(payload.get("rate_limit", prev.get("rate_limit", {})))
    enabled = bool(payload.get("enabled", prev.get("enabled", True)))
    sort_val = int(payload.get("sort", prev.get("sort", (len(channels) + 1) * 10)))

    api_key = str(payload.get("api_key") or "").strip()
    key_in_engine = bool(prev.get("key_in_engine"))
    if api_key:
        key_in_engine = False
    elif payload.get("clear_api_key") is True:
        api_key, key_in_engine = "", False
    else:
        api_key = str(prev.get("api_key") or "")

    secret_key = str(payload.get("secret_key") or "").strip()
    secret_in_engine = bool(prev.get("secret_key_in_engine"))
    if secret_key:
        secret_in_engine = False
    elif payload.get("clear_secret_key") is True:
        secret_key, secret_in_engine = "", False
    else:
        secret_key = str(prev.get("secret_key") or "")

    item = {
        "key": ckey,
        "legacy_provider_id": str(prev.get("legacy_provider_id") or ckey),
        "name": name,
        "base_url": base_url,
        "api_key": api_key,
        "secret_key": secret_key,
        "key_in_engine": key_in_engine,
        "secret_key_in_engine": secret_in_engine,
        "key_source_profile": str(prev.get("key_source_profile") or "") if key_in_engine else "",
        "headers": headers,
        "rate_limit": rate_limit,
        "enabled": enabled,
        "sort": sort_val,
    }
    if existing_key:
        channels = [item if c["key"] == existing_key else c for c in channels]
    else:
        channels.append(item)
    next_hub = {**copy.deepcopy(hub), "channels": channels}
    return next_hub, item


def delete_channel(hub: dict[str, Any], channel_key: str, force: bool = False) -> dict[str, Any]:
    channels = copy.deepcopy(hub.get("channels") or [])
    if not any(c["key"] == channel_key for c in channels):
        raise ChannelHubError(f"渠道不存在：{channel_key}", 404)
    models = copy.deepcopy(hub.get("models") or [])
    bound = [m for m in models if m.get("channel_key") == channel_key]
    if bound and not force:
        raise ChannelHubError(f"该渠道下还有 {len(bound)} 个模型，请先删除或清空模型后再删除渠道", 409)
    channels = [c for c in channels if c["key"] != channel_key]
    models = [m for m in models if m.get("channel_key") != channel_key]
    assignments = copy.deepcopy(hub.get("assignments") or {})
    for use, a in assignments.items():
        if a.get("channel_key") == channel_key:
            a["channel_key"] = ""
            a["model_key"] = ""
    return {**copy.deepcopy(hub), "channels": channels, "models": models, "assignments": assignments}


def upsert_model(hub: dict[str, Any], payload: dict[str, Any], registry: PluginRegistry, existing_key: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ChannelHubError("模型参数必须是 JSON 对象")
    channels_by_key = {c["key"]: c for c in hub.get("channels") or []}
    models = copy.deepcopy(hub.get("models") or [])
    by_key = {m["key"]: m for m in models}

    if existing_key:
        if existing_key not in by_key:
            raise ChannelHubError(f"模型不存在：{existing_key}", 404)
        prev = by_key[existing_key]
        mkey = existing_key
    else:
        prev = {}
        raw_key = str(payload.get("key") or "").strip()
        upstream_for_key = str(payload.get("upstream_model") or payload.get("label") or "").strip()
        if raw_key:
            if not MODEL_KEY_RE.match(raw_key):
                raise ChannelHubError("模型标识格式不合法")
            if raw_key in by_key:
                raise ChannelHubError(f"模型标识已存在：{raw_key}", 409)
            mkey = raw_key
        else:
            base_k = re.sub(r"[^a-zA-Z0-9._:-]+", "-", upstream_for_key).strip("-") or f"model-{uuid.uuid4().hex[:6]}"
            ckey_prefix = str(payload.get("channel_key") or "m")
            mkey = base_k if base_k not in by_key else f"{ckey_prefix}-{base_k}"
            n = 2
            orig = mkey
            while mkey in by_key:
                mkey = f"{orig}-{n}"
                n += 1

    channel_key = str(payload.get("channel_key", prev.get("channel_key", ""))).strip()
    if channel_key not in channels_by_key:
        raise ChannelHubError(f"所属渠道不存在：{channel_key}")

    upstream_model = str(payload.get("upstream_model", prev.get("upstream_model", ""))).strip()
    label = str(payload.get("label", prev.get("label", upstream_model))).strip() or upstream_model
    if not upstream_model:
        raise ChannelHubError("上游模型标识不能为空")

    kind = str(payload.get("kind", prev.get("kind", ""))).strip()
    if kind not in VALID_MODEL_KINDS:
        raise ChannelHubError(f"不支持的模型能力类型：{kind}")

    vendor = str(payload.get("vendor", prev.get("vendor", ""))).strip() or _guess_vendor(upstream_model)
    hint = str(payload.get("hint", prev.get("hint", ""))).strip()[:500]
    raw_tags = payload.get("tags", prev.get("tags", []))
    tags = [str(t).strip()[:12] for t in (raw_tags if isinstance(raw_tags, list) else []) if str(t).strip()][:5]

    raw_proto = payload.get("protocol", prev.get("protocol"))
    protocol_obj = None
    if kind and kind != "agent" and isinstance(raw_proto, dict) and raw_proto.get("plugin"):
        pkey = str(raw_proto["plugin"]).strip()
        pver = str(raw_proto.get("version") or "").strip()
        resolved = registry.resolve(pkey, pver)
        if not resolved:
            raise ChannelHubError(f"所选协议插件不存在：{pkey}@{pver or 'latest'}")
        settings_val = raw_proto.get("settings") if isinstance(raw_proto.get("settings"), dict) else {}
        protocol_obj = {
            "plugin": pkey,
            "version": resolved["version"],
            "settings": copy.deepcopy(settings_val),
        }

    caps = payload.get("capabilities")
    if not isinstance(caps, dict):
        caps = copy.deepcopy(prev.get("capabilities")) if isinstance(prev.get("capabilities"), dict) else default_capabilities(kind)

    pricing = payload.get("pricing")
    if not isinstance(pricing, dict):
        pricing = copy.deepcopy(prev.get("pricing")) if isinstance(prev.get("pricing"), dict) else default_pricing(kind)
    if pricing.get("billing") not in VALID_BILLINGS:
        pricing["billing"] = default_pricing(kind)["billing"]

    enabled = bool(payload.get("enabled", prev.get("enabled", False)))
    sort_val = int(payload.get("sort", prev.get("sort", (len([m for m in models if m["channel_key"] == channel_key]) + 1) * 10)))

    item = {
        "key": mkey,
        "channel_key": channel_key,
        "upstream_model": upstream_model,
        "label": label,
        "vendor": vendor,
        "hint": hint,
        "tags": tags,
        "kind": kind,
        "protocol": protocol_obj,
        "capabilities": caps,
        "pricing": pricing,
        "enabled": enabled,
        "sort": sort_val,
    }
    if enabled:
        issues = check_model_enable_chain(item, channels_by_key, registry)
        if issues:
            raise ChannelHubError("无法启用模型：" + "；".join(issues))

    if existing_key:
        models = [item if m["key"] == existing_key else m for m in models]
    else:
        models.append(item)

    return {**copy.deepcopy(hub), "models": models}, item


def delete_model(hub: dict[str, Any], model_key: str) -> dict[str, Any]:
    models = copy.deepcopy(hub.get("models") or [])
    if not any(m["key"] == model_key for m in models):
        raise ChannelHubError(f"模型不存在：{model_key}", 404)
    models = [m for m in models if m["key"] != model_key]
    assignments = copy.deepcopy(hub.get("assignments") or {})
    for a in assignments.values():
        if a.get("model_key") == model_key:
            a["channel_key"] = ""
            a["model_key"] = ""
    return {**copy.deepcopy(hub), "models": models, "assignments": assignments}


def pull_channel_models(channel: dict[str, Any], existing_models: list[dict[str, Any]], timeout: float = 25.0) -> dict[str, Any]:
    """通用模型拉取：GET {base_url}/v1/models（支持渠道自定义头 + Bearer）。"""
    base = str(channel.get("base_url") or "").strip().rstrip("/")
    api_key = str(channel.get("api_key") or "").strip()
    secret_key = str(channel.get("secret_key") or "").strip()
    if not base:
        return {"ok": False, "models": [], "total": 0, "error": "该渠道尚未填写 Base URL"}
    if not api_key and not base.startswith("http://127.0.0.1"):
        return {"ok": False, "models": [], "total": 0, "error": "该渠道尚未配置 API Key，请先在编辑渠道中填写后再拉取"}

    url = f"{base}/models" if base.lower().endswith("/v1") else f"{base}/v1/models"
    headers: dict[str, str] = {"Accept": "application/json", "User-Agent": HTTP_USER_AGENT}
    for k, v in (channel.get("headers") or {}).items():
        if str(k).lower() not in FORBIDDEN_PLUGIN_HEADERS:
            headers[str(k)] = str(v)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    secrets = [api_key, secret_key]
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4 * 1024 * 1024)
            data = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body_txt = exc.read(1024).decode("utf-8", "replace") if exc.fp else ""
        exc.close()
        msg = "API Key 无效或无权限（HTTP %d）" % exc.code if exc.code in (401, 403) else f"HTTP {exc.code}：{body_txt[:200]}"
        return {"ok": False, "models": [], "total": 0, "error": _redact_secrets(msg, secrets)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "models": [], "total": 0, "error": _redact_secrets(f"请求失败：{exc}", secrets)}

    raw_items = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else None)
    if not isinstance(raw_items, list):
        return {"ok": False, "models": [], "total": 0, "error": "该上游返回不是标准 OpenAI /models 格式，请使用「手动新增模型」"}

    existing_upstreams = {
        str(m.get("upstream_model") or "")
        for m in existing_models
        if m.get("channel_key") == channel["key"]
    }
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for entry in raw_items[:2000]:
        mid = (entry.get("id") or entry.get("name")) if isinstance(entry, dict) else (entry if isinstance(entry, str) else "")
        mid = str(mid or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        items.append({
            "id": mid,
            "exists": mid in existing_upstreams,
            "vendor": _guess_vendor(mid),
        })
    return {"ok": True, "models": items, "total": len(items), "error": None}


def import_pulled_models(hub: dict[str, Any], channel_key: str, ids: list[str], registry: PluginRegistry) -> tuple[dict[str, Any], dict[str, Any]]:
    channels_by_key = {c["key"]: c for c in hub.get("channels") or []}
    if channel_key not in channels_by_key:
        raise ChannelHubError(f"渠道不存在：{channel_key}", 404)
    if not isinstance(ids, list) or len(ids) > 500:
        raise ChannelHubError("单次最多导入 500 个模型")

    existing_upstreams = {
        str(m.get("upstream_model") or "")
        for m in hub.get("models") or []
        if m.get("channel_key") == channel_key
    }
    created: list[dict[str, Any]] = []
    skipped: list[str] = []
    next_hub = copy.deepcopy(hub)
    seen: set[str] = set()
    for raw in ids:
        mid = str(raw or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        if mid in existing_upstreams:
            skipped.append(mid)
            continue
        next_hub, item = upsert_model(
            next_hub,
            {
                "channel_key": channel_key,
                "upstream_model": mid,
                "label": mid,
                "vendor": _guess_vendor(mid),
                "kind": "",
                "enabled": False,
            },
            registry,
        )
        created.append({"key": item["key"], "upstream_model": mid})
        existing_upstreams.add(mid)
    return next_hub, {"created": created, "skipped": skipped}


def _to_legacy_protocol(model: dict[str, Any]) -> str:
    kind = str(model.get("kind") or "")
    plugin = str(((model.get("protocol") or {}).get("plugin")) or "")
    if kind == "agent" or plugin in ("openai", "openai-image", "openai-chat-image"):
        return "openai"
    if plugin in ("crun-video", "crun-tts"):
        return "crun"
    if plugin == "hailuo":
        return "minimax"
    if plugin in ("alibaba-video", "alibaba-image"):
        return "dashscope"
    return "openai"


def build_legacy_model_hub_projection(hub: dict[str, Any], current_legacy_hub: dict[str, Any]) -> dict[str, Any]:
    """将 channel_hub 反向投影回旧 model_hub 结构，保证原引擎配音/出片/对话链路无缝吃到最新配置。"""
    channels = sorted(hub.get("channels") or [], key=lambda c: (int(c.get("sort", 100)), c["key"]))
    models = sorted(hub.get("models") or [], key=lambda m: (int(m.get("sort", 100)), m["key"]))
    channels_by_key = {c["key"]: c for c in channels}
    models_by_key = {m["key"]: m for m in models}
    old_by_id = {p.get("id"): p for p in current_legacy_hub.get("providers") or []}

    providers: list[dict[str, Any]] = []
    for ch in channels:
        if not ch.get("enabled", True):
            continue
        pid = ch["key"]
        if not model_hub.ID_RE.match(pid):
            pid = _slugify(pid, "p")[:40]
        ch_models = [m for m in models if m.get("channel_key") == ch["key"] and m.get("enabled")]
        legacy_models: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        default_proto = "openai"
        for m in ch_models:
            mid = str(m.get("upstream_model") or "").strip()
            if not mid or mid in seen_ids:
                continue
            lproto = _to_legacy_protocol(m)
            kind = str(m.get("kind") or "")
            if kind == "agent":
                lkinds = ["chat", "vision"] if (m.get("capabilities") or {}).get("vision") else ["chat"]
            elif kind == "text":
                lkinds = ["chat"]
            elif kind == "image":
                lkinds = ["image"]
            elif kind == "audio":
                lkinds = ["tts"]
            elif kind == "video":
                lkinds = [u for u in ("video_t2v", "video_i2v", "video_r2v") if model_hub.protocol_supports(lproto, u)]
            else:
                lkinds = []
            if not lkinds:
                continue
            seen_ids.add(mid)
            legacy_models.append({"id": mid, "kinds": lkinds, "protocol": lproto})
            if default_proto == "openai" and lproto != "openai":
                default_proto = lproto
        prev_old = old_by_id.get(ch.get("legacy_provider_id")) or old_by_id.get(pid) or {}
        providers.append({
            "id": pid,
            "name": ch["name"],
            "base_url": ch["base_url"],
            "protocol": default_proto,
            "api_key": ch.get("api_key") or "",
            "api_key2": ch.get("secret_key") or "",
            "models": legacy_models,
            "list_models": True,
            "list_protocol": "openai",
            "key_in_engine": bool(ch.get("key_in_engine", prev_old.get("key_in_engine"))),
            "key2_in_engine": bool(ch.get("secret_key_in_engine", prev_old.get("key2_in_engine"))),
            "key_source_profile": str(ch.get("key_source_profile") or prev_old.get("key_source_profile") or ""),
        })

    valid_pids = {p["id"]: p for p in providers}
    assignments: dict[str, dict[str, str]] = {}
    for use in model_hub.USE_IDS:
        a = (hub.get("assignments") or {}).get(use) or {}
        ckey = str(a.get("channel_key") or "")
        mkey = str(a.get("model_key") or "")
        ch = channels_by_key.get(ckey)
        m = models_by_key.get(mkey)
        out = {"provider": "", "model": ""}
        if use == "tts":
            out["voice"] = str(a.get("voice") or "")
        if ch and m and ch.get("enabled", True) and m.get("enabled"):
            pid = ch["key"] if model_hub.ID_RE.match(ch["key"]) else _slugify(ch["key"], "p")[:40]
            if pid in valid_pids and model_hub.model_supports(valid_pids[pid], m["upstream_model"], use):
                out["provider"] = pid
                out["model"] = m["upstream_model"]
        assignments[use] = out

    return {"providers": providers, "assignments": assignments}


def public_state(hub: dict[str, Any], registry: PluginRegistry) -> dict[str, Any]:
    channels = sorted(hub.get("channels") or [], key=lambda c: (int(c.get("sort", 100)), c["key"]))
    models = sorted(hub.get("models") or [], key=lambda m: (int(m.get("sort", 100)), m["key"]))
    channels_by_key = {c["key"]: c for c in channels}

    model_counts: dict[str, int] = {}
    plugin_usage: dict[str, int] = {}
    for m in models:
        ck = str(m.get("channel_key") or "")
        model_counts[ck] = model_counts.get(ck, 0) + 1
        pk = str(((m.get("protocol") or {}).get("plugin")) or "")
        if pk:
            plugin_usage[pk] = plugin_usage.get(pk, 0) + 1

    pub_channels = []
    for c in channels:
        key = str(c.get("api_key") or "")
        sec = str(c.get("secret_key") or "")
        pub_channels.append({
            "key": c["key"],
            "name": c["name"],
            "base_url": c.get("base_url") or "",
            "api_key_set": bool(key) or bool(c.get("key_in_engine")),
            "api_key_masked": _mask(key) if key else ("已保存在引擎里" if c.get("key_in_engine") else ""),
            "secret_key_set": bool(sec) or bool(c.get("secret_key_in_engine")),
            "secret_key_masked": _mask(sec) if sec else ("已保存在引擎里" if c.get("secret_key_in_engine") else ""),
            "headers": copy.deepcopy(c.get("headers") or {}),
            "rate_limit": copy.deepcopy(c.get("rate_limit") or {"rps": None, "max_concurrency": None, "max_running": None}),
            "enabled": bool(c.get("enabled", True)),
            "sort": int(c.get("sort", 100)),
            "model_count": model_counts.get(c["key"], 0),
        })

    pub_models = []
    for m in models:
        issues = check_model_enable_chain(m, channels_by_key, registry)
        kind = str(m.get("kind") or "")
        proto = m.get("protocol")
        if not kind or (kind != "agent" and not (isinstance(proto, dict) and proto.get("plugin"))):
            status = "pending_config"
        elif m.get("enabled") and not issues:
            status = "online"
        elif m.get("enabled") and issues:
            status = "unavailable"
        else:
            status = "disabled"
        pub_models.append({
            **copy.deepcopy(m),
            "status": status,
            "enable_issues": issues,
        })

    plugins = registry.list_public()
    for p in plugins:
        p["model_count"] = plugin_usage.get(p["key"], 0)

    return {
        "channels": pub_channels,
        "models": pub_models,
        "plugins": plugins,
        "assignments": copy.deepcopy(hub.get("assignments") or {}),
        "uses": [{"id": u, "label": l} for u, l in model_hub.USES],
        "runtime": registry.sandbox.status(),
    }
