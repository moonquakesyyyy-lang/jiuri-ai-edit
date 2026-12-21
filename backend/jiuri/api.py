# -*- coding: utf-8 -*-
"""HTTP API：/api/v1 全套接口 + SSE + Bearer 鉴权 + 静态前端注入 bootstrap。

只监听 127.0.0.1（由 server.py 绑定），令牌由桌面启动器生成并注入页面，
SSE 走 fetch 流式读取（EventSource 不能带请求头，所以不用它）。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import mimetypes
import os
import queue
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from urllib.parse import urlsplit

from . import errors, model_connection, model_hub, models, paths, validation
from .upgrade_backup import create_backup, complete_pending_upgrade, cancel_pending_upgrade
from .agent_session_api import create_agent_session_router
from .analysis import schema as analysis_schema
from .analysis_api import create_analysis_router
from .assets import AssetStore
from .config import Settings
from .db import Database
from .engine import agent as agent_engine
from .engine.ffmpeg import EngineError, FFmpegRunner, tools_status
from .engine.shots import detect_shots
from .engine.asset_quality import MAX_BATCH as ASSET_QUALITY_MAX_BATCH
from .engine.asset_quality import assess_assets
from .events import now_iso
from .legacy_api import LegacyAPIError, LegacyGateway, create_legacy_router
from .legacy_routers import mount_legacy_routers
from .models_api import create_models_router
from .channel_hub_api import create_channel_hub_router
from .generation_stream_api import create_generation_stream_router
from .replicate_fact_api import create_replicate_fact_router
from .plugin_sandbox import PluginRegistry
from .remix_audio_api import create_remix_audio_router
from .output_quality_api import create_output_quality_router
from .project_space_api import create_project_space_router
from .creation_canvas_api import create_creation_canvas_router
from .tasks.manager import TaskConflict, TaskManager, TaskNotFound
from .tasks.history import TaskHistoryService, task_ids
from .version import API_VERSION, APP_NAME, APP_VERSION, BUILD_ID, SCHEMA_VERSION
from .version import HTTP_USER_AGENT

TERMINAL = ("succeeded", "failed", "cancelled")

# 媒体签名 URL 有效期：6 小时。过期后前端重新拉一次素材元数据即可拿到新 URL。
MEDIA_TTL_SECONDS = 6 * 3600
MEDIA_KINDS = ("thumb", "media")
_MEDIA_PATH = re.compile(
    r"^/api/v1/(assets/[^/]+/(thumbnail|media|frames/[a-f0-9]{24})|tasks/[^/]+/outputs/\d+/media"
    r"|analyses/[^/]+/artifacts/[^/]+|analyses/[^/]+/shots/[^/]+/preview"
    r"|generation-stream/media/[^/]+)$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK = 256 * 1024


def _media_signature(token: str, asset_id: str, kind: str, exp: int) -> str:
    msg = f"{asset_id}:{kind}:{exp}".encode("utf-8")
    return hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _media_allowed(ctx: "AppContext", request: Request, asset_id: str, kind: str,
                   exp: int, sig: str) -> bool:
    """Bearer 或签名 URL 二者其一。签名不暴露会话令牌，且绑定 asset+用途+过期时间。"""
    header = request.headers.get("authorization") or ""
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if token and hmac.compare_digest(token, ctx.session_token):
        return True
    if not sig or not exp:
        return False
    if exp < int(time.time()):
        return False
    return hmac.compare_digest(sig, _media_signature(ctx.session_token, asset_id, kind, exp))


def _with_media_urls(ctx: "AppContext", asset: dict) -> dict:
    """给素材补两个可直接放进 <img>/<video> 的签名地址（相对路径，前端拼 apiBaseUrl）。"""
    if not asset:
        return asset
    exp = int(time.time()) + MEDIA_TTL_SECONDS
    asset = dict(asset)
    aid = asset["asset_id"]
    asset["thumbnail_url"] = (
        f"/api/v1/assets/{aid}/thumbnail?exp={exp}"
        f"&sig={_media_signature(ctx.session_token, aid, 'thumb', exp)}")
    asset["media_url"] = (
        f"/api/v1/assets/{aid}/media?exp={exp}"
        f"&sig={_media_signature(ctx.session_token, aid, 'media', exp)}")
    return asset


def _output_kind(index: int) -> str:
    return f"output:{index}"


def _with_output_media(ctx: "AppContext", snapshot: dict) -> dict:
    """成片预览：<video> 不能读 file://（页面是 http://127.0.0.1），给每个成片一个签名流地址。"""
    result = snapshot.get("result") if isinstance(snapshot, dict) else None
    files = (result or {}).get("output_files") if isinstance(result, dict) else None
    if not files:
        return snapshot
    exp = int(time.time()) + MEDIA_TTL_SECONDS
    tid = snapshot["task_id"]
    snapshot = dict(snapshot)
    snapshot["result"] = dict(result, output_media_urls=[
        f"/api/v1/tasks/{tid}/outputs/{i}/media?exp={exp}"
        f"&sig={_media_signature(ctx.session_token, tid, _output_kind(i), exp)}"
        for i in range(len(files))])
    return snapshot


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    m = _RANGE_RE.match((header or "").strip())
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if start_s == "" and end_s == "":
        return None
    if start_s == "":
        # bytes=-N：最后 N 字节
        n = int(end_s)
        if n <= 0:
            return None
        start = max(0, size - n)
        end = size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else size - 1
    if start >= size or start > end:
        return None
    return start, min(end, size - 1)


def _file_range_response(path: Path, request: Request, media_type: str):
    """带 Range 的文件响应：视频 seek 必需，206 + Content-Range。"""
    size = path.stat().st_size
    header = request.headers.get("range") or ""
    rng = _parse_range(header, size)
    if rng is None:
        return FileResponse(str(path), media_type=media_type,
                            headers={"Accept-Ranges": "bytes"})
    start, end = rng
    length = end - start + 1

    def iterator():
        with path.open("rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(_CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(
        iterator(), status_code=206, media_type=media_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(length),
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=60",
        })


class AppContext:
    def __init__(self, settings: Settings, db: Database, assets: AssetStore,
                 manager: TaskManager, session_token: str, allow_no_auth: bool = False):
        self.settings = settings
        self.db = db
        self.assets = assets
        self.manager = manager
        self.session_token = session_token
        self.allow_no_auth = allow_no_auth
        self.legacy = None  # set by the desktop supervisor; no dependency on desktop imports
        #: 参考片深度拆解服务。由 `server.py` 构造并注入；None = 本次启动未启用
        #: （单测里 create_app 不启 worker，接口按"分析器缺失"如实回答，不假装可用）。
        self.analysis = None
        self.started_at = now_iso()
        #: 服务真实 origin（`http://127.0.0.1:<实际端口>`）。由 server.py 在 bind 之后、
        #: 开始处理请求之前注入；壳闸门只认这个可信状态，绝不从用户 Host 推导允许端口。
        self.shell_origin = ""
        self.upgrade_quiescing = False
        #: 升级准备实际停掉的服务；备份失败或取消后按这份清单恢复。
        self.upgrade_quiesced: dict[str, bool] = {}
        #: 进程级运行锁是否由当前服务持有（server.py 注入）。
        self.runtime_lock_held = False


def _error_response(status: int, code: str, message: str, detail: str = "") -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"error": {"code": code, "message": message,
                                           "detail": detail}})


def _hypit_capability() -> dict:
    """`capabilities.hypit_replicate`：复用 `hypit_health.summary()`，不重复探测。

    health 是最常被打的接口：自检本身不联网、不启浏览器（只读本地文件与 SDDL），
    而且任何异常都只能让这一项 `available=false` + 原因，绝不能把整个 health 打成 500。
    """
    try:
        from . import hypit_health

        data = hypit_health.summary()
    except Exception as exc:  # noqa: BLE001 - health 不许因此 500
        return {"available": False,
                "reason": f"Hypit 自检不可用：{type(exc).__name__}: {exc}"}
    if not isinstance(data, dict):
        return {"available": False, "reason": "Hypit 自检返回了非对象结果"}
    ready = bool(data.get("ready"))
    return {
        "available": ready,
        "reason": "" if ready else str(data.get("message") or "Hypit 本地渲染环境未就绪"),
        "code": data.get("code"),
        "failed": list(data.get("failed") or []),
    }


def _analysis_capability(ctx) -> dict:
    """`capabilities.reference_analysis`：只回答"分析器配没配"。

    health 不放依赖探测：探测要起子进程跑 `import cv2`，几秒起步，而 health 会被
    前端每秒轮询。深度探测在 `/api/v1/analyses/capability`（带进程内缓存）。
    这里也不返回任何路径：可用与否是布尔事实，路径是内部实现。
    """
    service = getattr(ctx, "analysis", None)
    if service is None:
        return {"available": False, "reason": "本次启动未启用参考片深度拆解"}
    try:
        config = service.configured()
    except Exception as exc:  # noqa: BLE001 - health 不许因此 500
        return {"available": False, "reason": f"分析器配置读取失败：{type(exc).__name__}"}
    if config is None:
        return {"available": False,
                "reason": "未找到 rea-video 分析器（vendor/rea-video 不存在）"}
    return {"available": True, "reason": "",
            "modes": ["offline", "vlm"],
            "note": "离线确定性分析始终可用；视觉模型需额外配置"}


def _reset_analysis_config(ctx) -> None:
    """设置里改了分析器相关项（视觉模型）后，让能力缓存重新算一次。"""
    service = getattr(ctx, "analysis", None)
    if service is None:
        return
    try:
        service.invalidate_config()
    except Exception:  # noqa: BLE001 - 缓存失效失败不能阻断保存
        pass


#: 配音档案写进原引擎时用的档案名（一个九日专用档案，避免动用户已有的档案）。
TTS_PROFILE_NAME = "九日配音（模型设置）"
#: 视频档案名（同理：独立一条，不动用户原有档案）。
VIDEO_PROFILE_NAME = "九日视频（模型设置）"


def _profile_probe_result(data: dict, fallback_profile: str, role: str = "") -> dict:
    """把原引擎 `/settings/profiles/test` 的回包整理成界面要的形状。

    一个坑：原引擎把**服务商显示名**放在 `provider` 字段里，不是 `provider_name`。
    只认后者时界面那一栏永远是空的（装机实测：配音/视频都空），所以两个都认。
    """
    result = {
        "ok": bool(data.get("ok")),
        "profile": data.get("profile") or fallback_profile,
        "provider_name": str(data.get("provider_name") or data.get("provider") or ""),
        "protocol": data.get("protocol") or "",
        "endpoint": data.get("endpoint") or "",
        "model": data.get("model") or "",
        "note": data.get("note") or "",
        "error_message": "" if data.get("ok") else str(data.get("error") or "档案解析失败"),
    }
    if role:
        result["role"] = role
    return result


#: 与桌面原引擎的 90 秒启动预算一致；独立部署冷启动实测达到 76 秒。
LEGACY_READY_WAIT_SECONDS = 90.0


def _merge_legacy_profiles(gateway, body: dict) -> dict:
    """原引擎 PUT 是整域替换：先把别人的档案按原样带上，只覆盖我们管的那几条。

    直接只发自己的档案会把用户自建的其他配音/视频档案连同密钥一起抹掉。
    """
    domain = body["domain"]
    current = gateway.request("/api/settings/profiles", "GET", query={"domain": domain})
    if not isinstance(current, dict) or not isinstance(current.get("profiles"), list):
        raise LegacyAPIError(502, "读取原引擎「%s」档案失败，为避免覆盖已存档案，本次未写入" % domain)
    managed = {p["name"]: p for p in body.get("profiles") or []}
    merged = []
    for p in current["profiles"]:
        if not isinstance(p, dict) or p.get("name") in managed:
            continue
        item = {k: p.get(k, "") for k in ("name", "provider", "base_url", "model", "voice")}
        item["key"] = "***" if p.get("has_key") else ""
        item["key2"] = "***" if p.get("has_key2") else ""
        if p.get("protocol"):
            item["protocol"] = p["protocol"]
        merged.append(item)
    merged.extend(managed.values())
    roles = dict(current.get("roles") or {})
    roles.update(body.get("roles") or {})
    return {"domain": domain, "profiles": merged,
            "delete": list(body.get("delete") or []), "roles": roles}


def _retry_legacy_ready(write, wait_seconds: float = LEGACY_READY_WAIT_SECONDS) -> None:
    """原引擎启动中重试写入，其他错误立即返回。"""
    deadline = time.monotonic() + max(0.0, wait_seconds)
    delay = 0.5
    while True:
        try:
            write()
            return
        except LegacyAPIError as exc:
            transient = exc.status == 503 and "尚未就绪" in str(exc.message or "")
            remaining = deadline - time.monotonic()
            if not transient or remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 1.5, 2.0)


def _write_legacy_profiles(gateway, body: dict, wait_seconds: float = LEGACY_READY_WAIT_SECONDS) -> None:
    _retry_legacy_ready(lambda: gateway.request(
        "/api/settings/profiles", "PUT", _merge_legacy_profiles(gateway, body), timeout=30), wait_seconds)


def _write_legacy_chat(gateway, body: dict) -> None:
    _retry_legacy_ready(lambda: gateway.save_model(body))


def _legacy_image_profile(gateway) -> dict | None:
    if not bool(getattr(gateway, "attached", False)):
        return None
    try:
        responses = []
        _retry_legacy_ready(lambda: responses.append(gateway.request("/api/settings/ai")), wait_seconds=20)
        raw = responses[0]
    except LegacyAPIError as exc:
        if exc.status == 503:
            raise
        raise EngineError(errors.E_VALIDATION, "读取原引擎图像档案失败：%s" % exc.message)
    roles = raw.get("roles") or {}
    profile = next((dict(item) for item in raw.get("profiles") or []
                    if item.get("name") == roles.get("image")), None)
    if profile and not profile.get("base_url"):
        profile["base_url"] = str(profile.get("effective_base_url") or "")
    return profile


def _public_model_hub(hub: dict) -> dict:
    public_hub = model_hub.public(hub)
    for provider in public_hub.get("providers") or []:
        provider.pop("key_source_profile", None)
    return public_hub


def _apply_video_settings(ctx, incoming: dict) -> tuple[dict, str]:
    """把「模型设置」里的视频生成配置写进原引擎的视频档案（domain=video）。

    和 TTS 同一个道理：真正出片的是原引擎的 `bch_video.gen_video`，它按
    `bch_profiles.resolve("video", role=...)` 取档案。自己另存一份配置只会变成
    「界面上配了、出片时没用」的假设置（缺陷 #176 的教训）。

    三个角色（t2v/i2v/r2v）在同一家服务商下常常是三个不同的模型名，
    所以这里按角色各写一条档案，roles 把三条角色都指过去。
    """
    video = dict(ctx.settings.get("video") or {})
    provider = str(incoming.get("provider") or video.get("provider") or "crun").strip()
    # 同 TTS：协议族可扩展，未知协议名先按地址认厂，认不出才落到本域通用腿
    # （MiniMax 三段式），不报错拦人。白名单在 models.py，加协议只改那一处。
    provider, normalized_from = models.normalize_provider(
        "video", provider, incoming.get("base_url") or video.get("base_url") or "")
    if normalized_from:
        video["provider_normalized_from"] = normalized_from
    else:
        video.pop("provider_normalized_from", None)
    video["provider"] = provider
    for key in ("base_url", "model", "t2v_model", "i2v_model", "r2v_model",
                "resolution", "aspect_ratio"):
        if key in incoming:
            video[key] = str(incoming.get(key) or "").strip()
    if "base_url" in incoming:
        video["base_url"] = models.normalize_base_url(video["base_url"])
    if incoming.get("api_key"):
        video["api_key"] = str(incoming["api_key"]).strip()
    if incoming.get("clear_api_key"):
        video["api_key"] = ""
    for key, lo, hi in (("default_duration", 1, 60), ("timeout_seconds", 30, 3600)):
        if key in incoming:
            try:
                video[key] = max(lo, min(hi, int(incoming[key])))
            except (TypeError, ValueError):
                return video, "video.%s 必须是整数" % key

    gateway: LegacyGateway = ctx.__dict__.get("_tts_gateway") or LegacyGateway(ctx)
    try:
        ctx.__dict__["_tts_gateway"] = gateway
    except Exception:
        pass
    if not gateway.attached:
        return video, ""
    # 角色取模型名的优先级：角色专用 > 通用 model。三条角色都指向同一份档案，
    # 但模型名不同，所以按 provider 一条档案 + 角色名承载模型，兼容原引擎
    # 「一条档案一个模型」的形状：这里给每家写三条档案（t2v/i2v/r2v）。
    base = str(video.get("base_url") or "").strip()
    key = video.get("api_key") or "***"
    profiles, roles = [], {}
    for role in ("t2v", "i2v", "r2v"):
        m = str(video.get(role + "_model") or video.get("model") or "").strip()
        name = "%s-%s" % (VIDEO_PROFILE_NAME, role)
        profiles.append({"name": name, "provider": provider,
                         "base_url": base, "model": m, "key": key})
        roles[role] = name
    try:
        _write_legacy_profiles(gateway, {"domain": "video", "profiles": profiles,
                                         "delete": [], "roles": roles})
        video["profiles"] = {r: roles[r] for r in roles}
    except LegacyAPIError as exc:
        return video, "视频档案写入原引擎失败：%s" % exc.message
    return video, ""


def _apply_tts_settings(ctx, incoming: dict) -> tuple[dict, str]:
    """把「模型设置」里的 TTS 配置写进原引擎的配音档案（domain=tts）。

    为什么落到原引擎而不是自己存一份：真正出声的是原引擎的合成腿
    （`bch_profiles.resolve("tts")` → ali_nls / bailian / tc3 / minimax / openai / sapi）。
    自己另存一份配置只会变成"界面上配了、渲染时没用"的假设置。
    """
    tts = dict(ctx.settings.get("tts") or {})
    provider = str(incoming.get("provider") or tts.get("provider") or "openai").strip()
    # 协议不写死：这里只认「协议族」，未知协议名先按地址认厂，认不出才落到本域通用腿
    # （OpenAI 兼容 /audio/speech）。换中转站 = 选同一种协议 + 改地址即可，不需要改程序，
    # 也不该用报错把人挡在门外。白名单在 models.py，加协议只改那一处。
    provider, normalized_from = models.normalize_provider(
        "tts", provider, incoming.get("base_url") or tts.get("base_url") or "")
    if normalized_from:
        tts["provider_normalized_from"] = normalized_from
    else:
        tts.pop("provider_normalized_from", None)
    tts["provider"] = provider
    for key in ("base_url", "model", "voice"):
        if key in incoming:
            tts[key] = str(incoming.get(key) or "").strip()
    if "base_url" in incoming:
        tts["base_url"] = models.normalize_base_url(tts["base_url"])
    if incoming.get("api_key"):
        tts["api_key"] = str(incoming["api_key"]).strip()
    if incoming.get("clear_api_key"):
        tts["api_key"] = ""
    if incoming.get("api_key2"):
        tts["api_key2"] = str(incoming["api_key2"]).strip()
    if incoming.get("clear_api_key2"):
        tts["api_key2"] = ""
    if "timeout_seconds" in incoming:
        try:
            tts["timeout_seconds"] = max(10, min(600, int(incoming["timeout_seconds"])))
        except (TypeError, ValueError):
            return tts, "tts.timeout_seconds 必须是整数"

    gateway: LegacyGateway = ctx.__dict__.get("_tts_gateway") or LegacyGateway(ctx)
    try:
        ctx.__dict__["_tts_gateway"] = gateway
    except Exception:
        pass
    if not gateway.attached:
        # 原引擎没起来时只存本地，返回时前端会看到 attached=false，不谎称"已生效"。
        return tts, ""
    profile = {
        "name": TTS_PROFILE_NAME,
        "provider": provider,
        "base_url": tts.get("base_url", ""),
        "model": tts.get("model", ""),
        "voice": tts.get("voice", ""),
        # `***` = 保持原引擎已存的旧密钥；只有用户真的填了新值才覆盖。
        "key": tts.get("api_key") or "***",
        "key2": tts.get("api_key2") or "***",
    }
    try:
        _write_legacy_profiles(gateway, {"domain": "tts", "profiles": [profile],
                                         "delete": [], "roles": {"default": TTS_PROFILE_NAME}})
        tts["profile"] = TTS_PROFILE_NAME
    except LegacyAPIError as exc:
        return tts, "配音档案写入原引擎失败：%s" % exc.message
    return tts, ""


def _apply_model_hub(ctx, gateway, hub: dict) -> dict:
    """把模型配置中心投影到现有链路，再落盘。

    顺序有讲究：先写原引擎（它可能拒绝，比如引擎认不得某个协议），全部成功后才把
    hub 与本地四段一起落盘 —— 不报「已保存」却实际没生效。原引擎没起来时只存本地，
    回包 attached=false，界面据此提示「引擎就绪后再保存一次」，不谎称已生效。
    """
    plan = model_hub.projection(hub)
    attached = bool(getattr(gateway, "attached", False))
    written: list[str] = []
    if attached:
        try:
            image = plan["legacy_image"]
            if image is not None and image["profile"].get("key_source_profile"):
                # Split a shared legacy chat/image profile before chat projection can
                # replace its key or address; the legacy server copies the key locally.
                image_body = {"profiles": [image["profile"]],
                              "roles": {"image": image["profile"]["name"]},
                              "delete": image["delete"]}
                gateway.save_image_model(image_body)
                written.append("image")
                for provider in hub.get("providers") or []:
                    if provider.get("id") == (hub.get("assignments", {}).get("image") or {}).get("provider"):
                        provider["key_source_profile"] = model_hub.IMAGE_PROFILE_NAME
                image["profile"]["key_source_profile"] = model_hub.IMAGE_PROFILE_NAME
            if plan["legacy_chat"] is not None:
                _write_legacy_chat(gateway, plan["legacy_chat"])
                written.append("chat")
            if image is not None:
                image_body = {"profiles": [image["profile"]],
                              "roles": {"image": image["profile"]["name"]},
                              "delete": image["delete"]}
                gateway.save_image_model(image_body)
                written.append("image")
            for name in ("legacy_tts", "legacy_video"):
                if plan[name] is not None:
                    _write_legacy_profiles(gateway, plan[name])
                    written.append(name[7:])
        except LegacyAPIError as exc:
            raise EngineError(errors.E_VALIDATION, "写入原引擎失败（%s 已写入，其余未写）：%s"
                              % ("、".join(written) or "无", exc.message))
    patch: dict[str, Any] = {"model_hub": {"providers": hub["providers"],
                                           "assignments": hub["assignments"]}}
    for section, values in plan["local"].items():
        current = dict(ctx.settings.get(section) or {})
        current.update(values)
        current.pop("provider_normalized_from", None)
        patch[section] = current
    ctx.settings.update(patch)
    if "vlm" in patch:
        _reset_analysis_config(ctx)
    return {"attached": attached, "written": written}


def _status_for(code: str) -> int:
    return {
        errors.E_VALIDATION: 422,
        errors.E_NOT_FOUND: 404,
        errors.E_ASSET_MISSING: 404,
        errors.E_CONFLICT: 409,
        errors.E_UNAUTHORIZED: 401,
        errors.E_CAPABILITY_UNAVAILABLE: 503,
        errors.E_FFMPEG_MISSING: 503,
        errors.E_FFPROBE_MISSING: 503,
        errors.E_OUTPUT_UNWRITABLE: 400,
    }.get(code, 500)


def _bootstrap_payload(ctx: AppContext, mode: str) -> dict:
    """apiBaseUrl 用 location.origin 在客户端求值：端口是动态的，服务端不硬编码。

    `buildId` 与 `appVersion` 一起注入：界面「关于」处要能区分「同一个版本号下的
    不同构建」，否则复验时说不清用户装的是哪一包（v2.2.1 的教训）。

    `frameOrigins` 是**这份文档**的 CSP 实际放行的 frame 源。旧工作台换端口后，
    当前文档不会自动放宽，视图据此提示「需刷新」。
    """
    return {
        "sessionToken": ctx.session_token,
        "appVersion": APP_VERSION,
        "buildId": BUILD_ID,
        "desktop": True,
        "frontendMode": mode,
        "frameOrigins": _frame_origins(ctx),
    }


def _inject_bootstrap(html: str, payload: dict, nonce: str | None = None) -> str:
    body = json.dumps(payload, ensure_ascii=False)
    attr = f' nonce="{nonce}"' if nonce else ""
    script = ("<script" + attr + ">window.__JIURI_BOOTSTRAP__ = Object.assign("
              "{apiBaseUrl: window.location.origin}, " + body + ");</script>")
    lower = html.lower()
    idx = lower.find("</head>")
    if idx >= 0:
        return html[:idx] + script + html[idx:]
    return script + html


def _shell_gate_config() -> tuple[bool, str]:
    """Electron 薄壳专用闸门；pywebview / 浏览器调试路径保持原行为。"""
    return (os.environ.get("JIURI_SHELL_GATE") == "1",
            os.environ.get("JIURI_BOOTSTRAP_SECRET", ""))


def _is_static_file(path: str, root: Path) -> bool:
    rel = path.lstrip("/")
    if not rel:
        return False
    try:
        base = root.resolve()
        target = (base / rel).resolve()
        target.relative_to(base)
    except (ValueError, OSError):
        return False
    return target.is_file()


def _loopback_origin(value: str) -> str:
    """把候选地址收敛成精确的 loopback origin；不合法就返回空串。

    只接受 http + 127.0.0.1 + 明确端口 + 根路径。不接受 localhost 别名、
    不接受通配端口、不接受带路径/查询的地址。
    """
    if not value:
        return ""
    try:
        parsed = urlsplit(str(value))
    except ValueError:
        return ""
    if parsed.scheme != "http":
        return ""
    if parsed.hostname != "127.0.0.1":
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if not port:
        return ""
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return ""
    return f"http://127.0.0.1:{port}"


def _legacy_frame_origin(ctx: AppContext) -> str:
    """旧引擎的精确 origin：只从本次 supervisor 的私有状态取，不猜端口。"""
    supervisor = getattr(ctx, "legacy", None)
    if supervisor is None:
        return ""
    try:
        info = supervisor.info() or {}
    except Exception:  # noqa: BLE001 - 取不到就当作没有可信 origin
        return ""
    return _loopback_origin(info.get("baseUrl") or "")


def _frame_origins(ctx: AppContext) -> list[str]:
    """本份文档 CSP 允许的额外 frame 源（精确 origin，无通配）。"""
    origin = _legacy_frame_origin(ctx)
    return [origin] if origin else []


def _shell_gate_denial(request: Request, ctx: AppContext, secret: str,
                       static_root: Path) -> str:
    """Host / Origin / 顶层文档凭据三重校验，防 DNS rebinding 与直连。

    允许集合来自 `ctx.shell_origin`（bind 之后的真实 origin），**不从请求 Host 推导**：
    上一版用 `request.url.port` 拼允许集合，等于让攻击者用自己的 Host 决定放行谁。

    除 `/api/*`（走 Bearer）和确实存在的静态文件外，其余 GET/HEAD 都会返回
    HTML（含 sessionToken），因此必须带桌面启动凭据。
    """
    expected = _loopback_origin(ctx.shell_origin)
    if not expected:
        return "服务 origin 尚未确定"
    expected_authority = urlsplit(expected).netloc

    host = (request.headers.get("host") or "").strip().lower()
    if host != expected_authority:
        return "Host 不被允许"
    origin = (request.headers.get("origin") or "").strip().lower()
    if origin and origin != expected:
        return "Origin 不被允许"
    path = request.url.path
    if request.method in ("GET", "HEAD") and not path.startswith("/api/"):
        if not _is_static_file(path, static_root):
            supplied = request.headers.get("x-jiuri-bootstrap") or ""
            if not secret or not hmac.compare_digest(supplied, secret):
                return "缺少桌面启动凭据"
    return ""


def _csp(nonce: str, frame_origins: list[str] | None = None) -> str:
    frames = " ".join(["'self'", *(frame_origins or [])])
    return (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob:; "
        "connect-src 'self'; "
        "font-src 'self' data:; "
        f"frame-src {frames}; "
        "worker-src 'self' blob:; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def _html_response(html: str, payload: dict, shell_gate: bool,
                   frame_origins: list[str] | None = None) -> HTMLResponse:
    nonce = secrets.token_urlsafe(18) if shell_gate else ""
    body = _inject_bootstrap(html, payload, nonce or None)
    headers = {"Cache-Control": "no-store"}
    if shell_gate:
        headers["Content-Security-Policy"] = _csp(nonce, frame_origins)
        headers["X-Content-Type-Options"] = "nosniff"
        headers["Referrer-Policy"] = "no-referrer"
    return HTMLResponse(body, headers=headers)


def _static_root() -> tuple[Path, str]:
    dist = paths.frontend_dist()
    if (dist / "index.html").is_file():
        return dist, "dist"
    return paths.fallback_page().parent, "fallback"


def _default_vlm_urlopen(request, timeout):
    import urllib.request

    return urllib.request.urlopen(request, timeout=timeout)


_VLM_URLOPEN = _default_vlm_urlopen


def _legacy_config_path() -> Path | None:
    """原引擎 config.ini 的安装位置；不存在就不把该文件纳入备份。"""
    roots = (paths.app_root() / "legacy", paths.resource("legacy"),
             paths.app_root() / "resources" / "backend" / "legacy")
    for root in roots:
        config = root / "config.ini"
        if config.is_file():
            return config
    return None


class UpgradeServiceError(RuntimeError):
    """升级准备/恢复中的服务生命周期失败。"""


def _stop_manager_for_upgrade(manager, timeout: float) -> None:
    manager.shutdown(timeout=timeout)
    worker = getattr(manager, "_worker", None)
    if worker is not None and worker.is_alive():
        raise UpgradeServiceError("任务 worker 在超时内未停止")


def _start_manager_after_upgrade(manager) -> None:
    worker = getattr(manager, "_worker", None)
    stop = getattr(manager, "_stop", None)
    if worker is not None and worker.is_alive() and stop is not None and stop.is_set():
        worker.join(5)
    manager.start()
    worker = getattr(manager, "_worker", None)
    if worker is None or not worker.is_alive():
        raise UpgradeServiceError("任务 worker 未能重新启动")
    if stop is not None and stop.is_set():
        raise UpgradeServiceError("任务 worker 仍处于停止状态")


def _stop_analysis_for_upgrade(service, timeout: float) -> None:
    service.shutdown(timeout=timeout)
    worker = getattr(service, "_worker", None)
    if worker is not None and worker.is_alive():
        raise UpgradeServiceError("分析 worker 在超时内未停止")


def _start_analysis_after_upgrade(service) -> None:
    worker = getattr(service, "_worker", None)
    stop = getattr(service, "_stop", None)
    if worker is not None and worker.is_alive() and stop is not None and stop.is_set():
        worker.join(5)
    service.start()
    worker = getattr(service, "_worker", None)
    if worker is None or not worker.is_alive():
        raise UpgradeServiceError("分析 worker 未能重新启动")
    if stop is not None and stop.is_set():
        raise UpgradeServiceError("分析 worker 仍处于停止状态")


def _stop_semantic_for_upgrade(service, timeout: float) -> None:
    service.shutdown()
    deadline = time.monotonic() + timeout
    threads = [thread for thread in list(getattr(service, "threads", ()) or ())
               if thread is not threading.current_thread()]
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    alive = [thread.name for thread in threads if thread.is_alive()]
    if alive:
        raise UpgradeServiceError("语义分析线程在超时内未停止: %s" % "、".join(alive))


def _restart_legacy_after_upgrade(ctx) -> None:
    from legacy_supervisor import LegacySupervisor

    previous = ctx.legacy
    if previous is None:
        return
    supervisor = LegacySupervisor(data_dir=previous.data_dir, root=previous.root,
                                  log_dir=previous.log_dir,
                                  ready_timeout=previous.ready_timeout)
    supervisor.start()
    ctx.legacy = supervisor


def _quiesce_upgrade_services(ctx, timeout: float = 15.0) -> None:
    """停止所有会写用户数据的后台服务，并验证它们真的停了。

    先让 Agent 停写并等活跃对话结束，再停任务/分析/语义/原引擎。任何一步失败都
    记录在 ``ctx.upgrade_quiesced`` 里，交给调用方统一恢复并如实报错。
    """
    state = {"agent": False, "legacy": False, "semantic": False,
             "analysis": False, "manager": False}
    ctx.upgrade_quiesced = state
    errors: list[str] = []

    def attempt(name: str, action) -> None:
        state[name] = True
        try:
            action()
        except BaseException as exc:
            errors.append("%s: %s" % (name, exc))

    attempt("agent", lambda: ctx.agent_sessions.quiesce(timeout=timeout))
    if ctx.legacy is not None:
        def stop_legacy() -> None:
            stopped = ctx.legacy.stop(timeout=6)
            if stopped is False:
                raise UpgradeServiceError("原引擎服务在超时内未停止")
        attempt("legacy", stop_legacy)
    semantic = getattr(ctx.agent_sessions, "_semantic_review_service", None)
    if semantic is not None:
        attempt("semantic", lambda: _stop_semantic_for_upgrade(semantic, timeout))
    if ctx.analysis is not None:
        attempt("analysis", lambda: _stop_analysis_for_upgrade(ctx.analysis, timeout))
    attempt("manager", lambda: _stop_manager_for_upgrade(ctx.manager, timeout))
    if errors:
        raise UpgradeServiceError("；".join(errors))


def _resume_upgrade_services(ctx) -> None:
    """按 ``ctx.upgrade_quiesced`` 恢复服务；每项独立尝试并汇总失败。"""
    state = dict(getattr(ctx, "upgrade_quiesced", {}) or {})
    remaining = dict(state)
    errors: list[str] = []

    def attempt(name: str, action) -> None:
        try:
            action()
        except BaseException as exc:
            errors.append("%s: %s" % (name, exc))
        else:
            remaining.pop(name, None)

    if state.get("manager"):
        attempt("manager", lambda: _start_manager_after_upgrade(ctx.manager))
    if state.get("analysis") and ctx.analysis is not None:
        attempt("analysis", lambda: _start_analysis_after_upgrade(ctx.analysis))
    if state.get("semantic"):
        attempt("semantic", lambda: setattr(ctx.agent_sessions, "_semantic_review_service", None))
    if state.get("agent"):
        def resume_agent() -> None:
            ctx.agent_sessions.resume()
            if not getattr(ctx.agent_sessions, "_active", None):
                ctx.agent_sessions.recover_task_results()
        attempt("agent", resume_agent)
    if state.get("legacy"):
        attempt("legacy", lambda: _restart_legacy_after_upgrade(ctx))
    ctx.upgrade_quiesced = remaining
    if errors:
        raise UpgradeServiceError("；".join(errors))


def create_app(ctx: AppContext) -> FastAPI:
    shell_gate, bootstrap_secret = _shell_gate_config()
    static_root, _static_mode = _static_root()
    app = FastAPI(title=f"{APP_NAME} API", version=APP_VERSION, docs_url=None, redoc_url=None)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173",
                       "http://127.0.0.1:4173", "http://localhost:4173"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # ---------------- 鉴权 ----------------
    @app.middleware("http")
    async def _auth(request: Request, call_next):
        if (ctx.upgrade_quiescing and request.method in {"POST", "PUT", "PATCH", "DELETE"}
                and request.url.path != "/api/v1/upgrade/cancel"):
            return _error_response(503, "E_UPGRADE_PREPARING", "正在准备升级，暂时停止写入")
        if shell_gate:
            denial = _shell_gate_denial(request, ctx, bootstrap_secret, static_root)
            if denial:
                return _error_response(403, errors.E_UNAUTHORIZED, denial)
        path = request.url.path
        # 媒体路由走签名 URL 校验（<img>/<video> 不能带请求头），由路由自身验签
        is_media = bool(_MEDIA_PATH.match(path))
        if path.startswith("/api/") and request.method != "OPTIONS" and not is_media:
            if not ctx.allow_no_auth:
                header = request.headers.get("authorization") or ""
                token = header[7:].strip() if header.lower().startswith("bearer ") else ""
                if not token or not hmac.compare_digest(token, ctx.session_token):
                    return _error_response(401, errors.E_UNAUTHORIZED,
                                           errors.MESSAGES[errors.E_UNAUTHORIZED])
        response = await call_next(request)
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # ---------------- 异常 ----------------
    @app.exception_handler(EngineError)
    async def _engine_error(_request: Request, exc: EngineError):
        return _error_response(_status_for(exc.code), exc.code, exc.message, exc.detail)

    @app.exception_handler(TaskNotFound)
    async def _not_found(_request: Request, exc: TaskNotFound):
        return _error_response(404, exc.code, exc.message, exc.detail)

    @app.exception_handler(TaskConflict)
    async def _conflict(_request: Request, exc: TaskConflict):
        return _error_response(409, exc.code, exc.message, exc.detail)

    @app.exception_handler(analysis_schema.AnalysisError)
    async def _analysis_error(_request: Request, exc: analysis_schema.AnalysisError):
        """分析链路的错误码自成一套（分析器缺失=503、结果损坏=502…），不混进出片码表。"""
        return _error_response(getattr(exc, "status", 500), exc.code, exc.message, exc.detail)

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception):
        return _error_response(500, errors.E_INTERNAL, "内部错误",
                               f"{type(exc).__name__}: {exc}")

    # ---------------- 健康 ----------------
    def _health() -> dict:
        tools = tools_status(ctx.settings.ffmpeg_dir() or None)
        planner = agent_engine.planner_status(ctx.settings)
        ffmpeg_ok = tools["ffmpeg_available"] and tools["ffprobe_available"]
        dist, mode = _static_root()
        tasks = ctx.manager.list(limit=200)
        return {
            "app": {"name": APP_NAME, "version": APP_VERSION,
                    "api_version": API_VERSION, "schema_version": SCHEMA_VERSION},
            "status": "ok" if ffmpeg_ok else "degraded",
            "started_at": ctx.started_at,
            "time": now_iso(),
            "engine": tools,
            "capabilities": {
                "mix": {"available": ffmpeg_ok,
                        "reason": "" if ffmpeg_ok else "缺少 ffmpeg/ffprobe"},
                "replicate": {"available": ffmpeg_ok,
                              "reason": "" if ffmpeg_ok else "缺少 ffmpeg/ffprobe"},
                "agent_plan": {"available": ffmpeg_ok,
                               "reason": "" if ffmpeg_ok else "缺少 ffmpeg/ffprobe",
                               **planner},
                # Hypit 一键出片：可用性来自 `hypit_health.summary()`（本地只读自检），
                # 不看 ffmpeg；自检异常只让这一项不可用（附原因），health 本身永远 200。
                "hypit_replicate": _hypit_capability(),
                # 参考片深度拆解：这里只报"有没有配置分析器"，**不做**依赖探测
                # （那要起子进程，health 是最常被打的接口）。深度探测在
                # `/api/v1/analyses/capability`，带缓存。
                "reference_analysis": _analysis_capability(ctx),
            },
            "paths": paths.describe(),
            "frontend": {"mode": mode, "built": mode == "dist", "root": str(dist)},
            "tasks": {
                "total": len(tasks),
                "queued": sum(1 for t in tasks if t["state"] == "queued"),
                "running": sum(1 for t in tasks if t["state"] in ("running", "cancelling")),
            },
        }

    @app.get("/api/v1/ready")
    def ready() -> dict:
        return {"app": {"name": APP_NAME, "version": APP_VERSION,
                        "api_version": API_VERSION, "schema_version": SCHEMA_VERSION},
                "status": "ready"}

    @app.post("/api/v1/upgrade/backup")
    def prepare_upgrade_backup() -> dict:
        if ctx.upgrade_quiescing:
            raise HTTPException(409, detail={"code": "E_UPGRADE_PREPARING", "message": "升级备份已在准备"})
        if getattr(ctx, "upgrade_quiesced", None):
            try:
                _resume_upgrade_services(ctx)
            except Exception as exc:  # noqa: BLE001 - 上次恢复未完成，先如实报错
                raise HTTPException(503, detail={
                    "code": "E_UPGRADE_RESUME_FAILED",
                    "message": "上次升级准备的服务尚未恢复：%s" % exc,
                }) from exc
        ctx.upgrade_quiescing = True
        try:
            _quiesce_upgrade_services(ctx, timeout=15.0)
            with ctx.settings._lock, ctx.db._lock:
                result = create_backup(paths.user_data_dir(), ctx.db._conn,
                                       _legacy_config_path())
            return result
        except Exception as exc:
            resume_error: Exception | None = None
            try:
                _resume_upgrade_services(ctx)
            except Exception as resume_exc:  # noqa: BLE001 - 恢复失败也要如实返回
                resume_error = resume_exc
            finally:
                ctx.upgrade_quiescing = False
            if resume_error is not None:
                raise HTTPException(503, detail={
                    "code": "E_UPGRADE_RESUME_FAILED",
                    "message": "升级备份失败，且后台服务未能完整恢复：%s" % resume_error,
                }) from exc
            raise HTTPException(503, detail={"code": "E_UPGRADE_BACKUP_FAILED", "message": str(exc)}) from exc

    @app.post("/api/v1/upgrade/cancel")
    def cancel_upgrade_backup() -> dict:
        if not ctx.upgrade_quiescing and not getattr(ctx, "upgrade_quiesced", None):
            return {"cancelled": True, "quiesced": False}
        cancel_error: Exception | None = None
        resume_error: Exception | None = None
        try:
            cancel_pending_upgrade(paths.user_data_dir(),
                                   runtime_locked=ctx.runtime_lock_held)
        except Exception as exc:  # noqa: BLE001 - 先恢复服务，再如实报取消失败
            cancel_error = exc
        try:
            _resume_upgrade_services(ctx)
        except Exception as exc:  # noqa: BLE001
            resume_error = exc
        finally:
            ctx.upgrade_quiescing = False
        if resume_error is not None:
            raise HTTPException(503, detail={
                "code": "E_UPGRADE_RESUME_FAILED",
                "message": "取消升级后后台服务未能完整恢复：%s" % resume_error,
            }) from resume_error
        if cancel_error is not None:
            raise HTTPException(503, detail={
                "code": "E_UPGRADE_CANCEL_FAILED",
                "message": "取消升级准备失败：%s" % cancel_error,
            }) from cancel_error
        return {"cancelled": True, "quiesced": False, "resumed": True}

    @app.post("/api/v1/upgrade/healthy")
    def finish_upgrade_health() -> dict:
        try:
            return complete_pending_upgrade(paths.user_data_dir(), APP_VERSION,
                                            runtime_locked=ctx.runtime_lock_held)
        except Exception as exc:
            raise HTTPException(503, detail={"code": "E_UPGRADE_HEALTH_COMMIT", "message": str(exc)}) from exc

    @app.get("/api/v1/health")
    def health() -> dict:
        return _health()

    @app.get("/api/v1/system/info")
    def system_info() -> dict:
        return {"app": {"name": APP_NAME, "version": APP_VERSION},
                "paths": paths.describe(),
                "engine": tools_status(ctx.settings.ffmpeg_dir() or None),
                "settings": ctx.settings.public()}

    # The original engine stays in its package-local runtime. Only its authenticated
    # facade is exposed here, so browser requests use one origin and one v2 contract.
    gateway = LegacyGateway(ctx)
    # 任务适配器要用同一份网关：`hypit_replicate` 的全部 HTTP 调用只走这一条出口。
    # TaskManager 在 AppContext 之前构造，所以网关在这里补注入（最小侵入）。
    attach_gateway = getattr(ctx.manager, "attach_gateway", None)
    if callable(attach_gateway):
        attach_gateway(gateway)
    app.include_router(create_legacy_router(ctx))
    # 原引擎全部能力的 v2 适配层（模块/任务/存储/AI/Agent/工具/编排/FS/Hypit）
    mount_legacy_routers(app, ctx)
    # 模型档案（读列表 / 存一条 / 连通测试）与混剪音频处理（真实 ffmpeg）
    app.include_router(create_models_router(ctx))
    plugin_registry = getattr(ctx, "plugin_registry", None)
    if plugin_registry is None:
        plugin_registry = PluginRegistry(ctx.settings.path.parent)
        ctx.plugin_registry = plugin_registry
    app.include_router(create_channel_hub_router(
        ctx,
        gateway,
        plugin_registry,
        apply_model_hub_fn=_apply_model_hub,
        legacy_image_fn=_legacy_image_profile,
    ))
    app.include_router(create_remix_audio_router(ctx))
    app.include_router(create_output_quality_router(ctx))
    # 透明对话 Agent：会话/事件/方案版本/确认（执行事实仍写 v2 任务账本）
    app.include_router(create_agent_session_router(ctx))
    from .agent_run_changes import create_agent_run_changes_router
    app.include_router(create_agent_run_changes_router(ctx))
    app.include_router(create_project_space_router(ctx,
        asset_presenter=lambda item: _with_media_urls(ctx, item),
        task_presenter=lambda item: _with_output_media(ctx, item)))
    app.include_router(create_creation_canvas_router(ctx))
    app.include_router(create_generation_stream_router(
        ctx,
        plugin_registry,
        gateway,
        legacy_image_fn=_legacy_image_profile,
        media_signer=lambda subject, kind, exp: _media_signature(ctx.session_token, subject, kind, exp),
        media_allowed_fn=_media_allowed,
        file_range_response_fn=_file_range_response,
    ))
    app.include_router(create_replicate_fact_router())
    # 参考片深度拆解：分析任务、标准结果、用户确认、采用计划、产物读取。
    # 产物图走签名 URL（`<img>` 带不了 Authorization 头），签名复用会话令牌。
    app.include_router(create_analysis_router(
        ctx, media_signer=lambda subject, kind, exp: _media_signature(
            ctx.session_token, subject, kind, exp)))

    @app.exception_handler(LegacyAPIError)
    def legacy_api_error(_request: Request, exc: LegacyAPIError):
        return _error_response(exc.status, "E_LEGACY_API", exc.message, exc.detail)

    # ---------------- 设置 ----------------
    @app.get("/api/v1/settings")
    def get_settings() -> dict:
        return gateway.settings()

    @app.post("/api/v1/settings/test-vlm")
    def test_vlm(payload: dict = Body(default={})) -> dict:
        """视频/视觉大模型连通测试：真发一次最小的多模态请求（1 帧小图）。

        为什么要点真请求：地址/密钥/模型名三者只要错一个，合成时才会发现，那时代价是
        整片分析跑完才降级。这里花一次极小请求换确定性。请求体用 8x8 的黑图，避免
        任何素材外泄，也不会因为图大而超时。
        """
        body = payload if isinstance(payload, dict) else {}
        saved = ctx.settings.get("vlm") or {}
        base = str(body.get("base_url") or saved.get("base_url") or "").strip().rstrip("/")
        key = str(body.get("api_key") or "").strip() or str(saved.get("api_key") or "").strip()
        model = str(body.get("model") or saved.get("model") or "").strip()
        try:
            timeout = float(body.get("timeout_seconds") or saved.get("timeout_seconds") or 180)
        except (TypeError, ValueError):
            timeout = 180.0
        if not (base and key and model):
            return {"ok": False, "error_message": "地址、密钥、模型名三项都要填才能测试"}
        if not (base.startswith("http://") or base.startswith("https://")):
            return {"ok": False, "error_message": "接入地址必须以 http:// 或 https:// 开头"}

        # 8x8 纯黑 PNG：只为了满足"多模态请求里必须有一张图"，不含任何用户素材。
        tiny_png = (
            "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAYAAADED76LAAAAF0lEQVR42mNk"
            "YPhfz0AEYBxVSF+FAP5FDvcfRYWgAAAAAElFTkSuQmCC"
        )
        payload_body = {
            "model": model,
            "max_tokens": 8,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "回复两个字：可用"},
                {"type": "image_url",
                 "image_url": {"url": "data:image/png;base64," + tiny_png}},
            ]}],
        }
        import urllib.error
        import urllib.request

        request = urllib.request.Request(
            base + "/chat/completions",
            data=json.dumps(payload_body).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + key})
        started = time.time()
        try:
            with _VLM_URLOPEN(request, timeout=min(120.0, timeout)) as response:
                raw = response.read().decode("utf-8", "replace")
            latency = int((time.time() - started) * 1000)
            data = json.loads(raw)
            choices = data.get("choices") or []
            text = ""
            if choices and isinstance(choices[0], dict):
                message = choices[0].get("message") or {}
                text = str(message.get("content") or "")[:120]
            return {"ok": True, "latency_ms": latency, "response_text": text or "接口有响应",
                    "model": data.get("model") or model}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            return {"ok": False, "error_message": "HTTP %d：%s" % (exc.code, detail),
                    "latency_ms": int((time.time() - started) * 1000)}
        except Exception as exc:  # noqa: BLE001 - 测试接口只回结论，不抛 500
            return {"ok": False, "error_message": "%s: %s" % (type(exc).__name__, str(exc)[:300]),
                    "latency_ms": int((time.time() - started) * 1000)}

    @app.post("/api/v1/settings/test-tts")
    def test_tts(payload: dict = Body(default={})) -> dict:
        """配音连通检查：解析原引擎里的配音档案，报告协议与端点。

        刻意**不**真发合成请求：配音按字符计费，点一次"测试"就扣钱不合理。
        这里只证明"档案解析得出来、密钥齐、协议认得"，真出声由分析/渲染链路负责。
        """
        body = payload if isinstance(payload, dict) else {}
        saved = ctx.settings.get("tts") or {}
        name = str(body.get("profile") or saved.get("profile") or TTS_PROFILE_NAME).strip()
        if not gateway.attached:
            return {"ok": False, "error_message": "原引擎未就绪，暂时无法检查配音档案"}
        try:
            raw = gateway.request("/api/settings/profiles/test", "POST",
                                  {"domain": "tts", "profile": name}, timeout=30)
        except LegacyAPIError as exc:
            return {"ok": False, "error_message": exc.message}
        data = raw if isinstance(raw, dict) else {}
        return _profile_probe_result(data, name)

    @app.post("/api/v1/settings/test-video")
    def test_video(payload: dict = Body(default={})) -> dict:
        """检查视频生成档案能不能解析（**不发单、不花钱**）。

        出片是计费接口，一次真任务就要按秒扣钱，所以这个按钮和前两家一样只做
        「档案能不能解析」：走原引擎 `/api/settings/profiles/test`，它明确不调计费接口。
        真正出片由生成方案那条链路自己发单（那里才记账）。
        """
        body = payload if isinstance(payload, dict) else {}
        role = str(body.get("role") or "t2v").strip()
        if role not in ("t2v", "i2v", "r2v"):
            return {"ok": False, "error_message": "role 只能是 t2v/i2v/r2v"}
        gateway: LegacyGateway = ctx.__dict__.get("_tts_gateway") or LegacyGateway(ctx)
        try:
            ctx.__dict__["_tts_gateway"] = gateway
        except Exception:
            pass
        if not gateway.attached:
            return {"ok": False, "error_message": "原引擎未就绪，暂时无法检查视频档案"}
        name = str((ctx.settings.get("video") or {}).get("profiles", {}).get(role) or
                   "%s-%s" % (VIDEO_PROFILE_NAME, role))
        try:
            raw = gateway.request("/api/settings/profiles/test", "POST",
                                  {"domain": "video", "profile": name}, timeout=30)
        except LegacyAPIError as exc:
            return {"ok": False, "error_message": exc.message}
        data = raw if isinstance(raw, dict) else {}
        return _profile_probe_result(data, name, role)

    @app.put("/api/v1/settings")
    def put_settings(payload: dict = Body(default={})) -> dict:
        if not isinstance(payload, dict):
            raise EngineError(errors.E_VALIDATION, "设置必须是 JSON 对象")
        patch: dict[str, Any] = {}
        if "output_dir" in payload:
            patch["output_dir"] = str(payload.get("output_dir") or "")
        if "ffmpeg_dir" in payload:
            patch["ffmpeg_dir"] = str(payload.get("ffmpeg_dir") or "")
        if "theme" in payload:
            theme = "light"
            patch["theme"] = theme
        if isinstance(payload.get("llm"), dict):
            llm = dict(ctx.settings.get("llm") or {})
            incoming = payload["llm"]
            for key in ("base_url", "model"):
                if key in incoming:
                    llm[key] = str(incoming.get(key) or "")
            if incoming.get("api_key"):
                llm["api_key"] = str(incoming["api_key"])
            if incoming.get("clear_api_key"):
                llm["api_key"] = ""
            if "timeout_seconds" in incoming:
                try:
                    llm["timeout_seconds"] = max(5, min(300, int(incoming["timeout_seconds"])))
                except (TypeError, ValueError):
                    raise EngineError(errors.E_VALIDATION, "timeout_seconds 必须是整数")
            if gateway.attached:
                # Save to the original profile first; do not report a local-only save
                # as successful when the actual engine rejected the configuration.
                _write_legacy_chat(gateway, incoming)
            patch["llm"] = llm
        if isinstance(payload.get("vlm"), dict):
            vlm = dict(ctx.settings.get("vlm") or {})
            incoming = payload["vlm"]
            for key in ("base_url", "model", "media"):
                if key in incoming:
                    vlm[key] = str(incoming.get(key) or "").strip()
            if vlm.get("media") not in ("both", "frames", "video", ""):
                raise EngineError(errors.E_VALIDATION, "vlm.media 只能是 both/frames/video")
            if incoming.get("api_key"):
                vlm["api_key"] = str(incoming["api_key"]).strip()
            if incoming.get("clear_api_key"):
                vlm["api_key"] = ""
            if "timeout_seconds" in incoming:
                try:
                    vlm["timeout_seconds"] = max(10, min(600, int(incoming["timeout_seconds"])))
                except (TypeError, ValueError):
                    raise EngineError(errors.E_VALIDATION, "vlm.timeout_seconds 必须是整数")
            patch["vlm"] = vlm
        if isinstance(payload.get("tts"), dict):
            tts, tts_error = _apply_tts_settings(ctx, payload["tts"])
            if tts_error:
                raise EngineError(errors.E_VALIDATION, tts_error)
            patch["tts"] = tts
        if isinstance(payload.get("video"), dict):
            video, video_error = _apply_video_settings(ctx, payload["video"])
            if video_error:
                raise EngineError(errors.E_VALIDATION, video_error)
            patch["video"] = video
        ctx.settings.update(patch)
        # 视觉模型改了要立刻反映到能力探测上，否则界面还显示旧的"未配置"。
        if "vlm" in patch:
            _reset_analysis_config(ctx)
        if not any(key in payload for key in ("llm", "vlm", "tts", "video")):
            return ctx.settings.public()
        return gateway.settings()

    # ---------------- 模型配置中心（服务商 + 显式协议 + 用途分配） ----------------
    @app.get("/api/v1/settings/models")
    def get_model_hub() -> dict:
        return _public_model_hub(model_hub.load(ctx.settings, _legacy_image_profile(gateway)))

    @app.put("/api/v1/settings/models")
    def put_model_hub(payload: dict = Body(default={})) -> dict:
        try:
            current = model_hub.load(ctx.settings, _legacy_image_profile(gateway))
            hub = model_hub.merge(current, payload)
        except model_hub.HubError as exc:
            raise EngineError(errors.E_VALIDATION, str(exc))
        result = _apply_model_hub(ctx, gateway, hub)
        return {**_public_model_hub(hub), **result}

    @app.post("/api/v1/settings/models/fetch")
    def fetch_hub_models(payload: dict = Body(default={})) -> dict:
        """拉某个服务商的模型列表。表单里还没保存的地址/密钥优先；密钥留空就用已存的。"""
        body = payload if isinstance(payload, dict) else {}
        pid = str(body.get("provider_id") or "").strip()
        saved = next((p for p in model_hub.load(ctx.settings).get("providers") or []
                      if p.get("id") == pid), {})
        base = models.normalize_base_url(body.get("base_url", saved.get("base_url"))).rstrip("/")
        protocol = str(body.get("protocol", saved.get("protocol")) or "openai").strip()
        list_models = body.get("list_models")
        if list_models is not None and type(list_models) is not bool:
            raise EngineError(errors.E_VALIDATION, "list_models 必须为布尔值")
        key = str(body.get("api_key") or "").strip()
        if body.get("clear_api_key") and not key:
            key = ""
        elif not key:
            if saved and base != models.normalize_base_url(saved.get("base_url")).rstrip("/"):
                raise EngineError(errors.E_VALIDATION, "地址已修改，请重新填写该服务商的密钥后获取模型")
            key = str(saved.get("api_key") or "")
        if list_models is None:
            list_models = saved.get("list_models") if saved else None
        return model_hub.fetch_models(base, key, protocol, HTTP_USER_AGENT, list_models=list_models)

    @app.post('/api/v1/settings/models/resolve')
    def resolve_model_connection(payload: dict = Body(default={})) -> dict:
        return model_connection.resolve_connection(
            payload.get('base_url', ''), payload.get('category', ''), payload.get('model_id', ''))

    # ---------------- 素材 ----------------
    @app.post("/api/v1/assets/import")
    def import_assets(payload: dict = Body(default={})) -> dict:
        raw = payload.get("paths") if isinstance(payload, dict) else None
        if not isinstance(raw, list) or not raw:
            raise EngineError(errors.E_VALIDATION, "paths 必须是非空数组")
        result = ctx.assets.import_paths(raw)
        result["assets"] = [_with_media_urls(ctx, a) for a in result["assets"]]
        return result

    @app.post("/api/v1/assets/scan")
    def scan_assets(payload: dict = Body(default={})) -> dict:
        """按目录扫描真实素材（只读枚举 + 复用 import 探测元数据）。

        边界全部由后端强制：只在用户给出的根内、深度/数量有上限、不跟随重解析点。
        前端不得把目录当"单视频路径"塞给 `/assets/import` 绕过这里。
        """
        body = payload if isinstance(payload, dict) else {}
        root = str(body.get("root") or "").strip()
        if not root:
            raise EngineError(errors.E_VALIDATION, "root 不能为空")
        try:
            depth = int(body.get("max_depth", 2))
            limit = int(body.get("max_files", 200))
        except (TypeError, ValueError):
            raise EngineError(errors.E_VALIDATION, "max_depth/max_files 必须是整数")
        depth = max(0, min(4, depth))
        limit = max(1, min(500, limit))
        result = ctx.assets.scan_directory(root, max_depth=depth, max_files=limit)
        result["assets"] = [_with_media_urls(ctx, a) for a in result["files"]]
        return result

    @app.get("/api/v1/assets/{asset_id}")
    def get_asset(asset_id: str) -> dict:
        asset = ctx.assets.get(asset_id)
        if not asset:
            raise EngineError(errors.E_ASSET_MISSING, f"素材不存在: {asset_id}")
        return _with_media_urls(ctx, asset)

    @app.post("/api/v1/assets/{asset_id}/shots")
    def detect_asset_shots(asset_id: str) -> dict:
        """参考视频自动拆分镜头（只读，不出片）。"""
        asset = ctx.assets.require(asset_id)
        runner = FFmpegRunner()
        result = detect_shots(runner, asset["path"], float(asset.get("duration") or 0))
        result["asset_id"] = asset_id
        return result

    @app.post("/api/v1/assets/{asset_id}/frame")
    def extract_asset_frame(asset_id: str, payload: dict = Body(default={})) -> dict:
        asset = ctx.assets.require(asset_id)
        try:
            seconds = float(payload.get("seconds", 0))
        except (ValueError, TypeError):
            raise EngineError(errors.E_VALIDATION, "抽帧时间必须为数字")
        import math
        if not math.isfinite(seconds) or seconds < 0 or seconds >= float(asset.get("duration") or 0):
            raise EngineError(errors.E_VALIDATION, "抽帧时间需在视频时长范围内")
        source = Path(asset["path"])
        stat = source.stat()
        version = f"{asset_id}:{stat.st_size}:{stat.st_mtime_ns}:{seconds:.3f}"
        key = hashlib.sha256(version.encode()).hexdigest()[:24]
        directory = paths.work_dir() / "reference-frames"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{key}.jpg"
        if not target.is_file():
            runner = FFmpegRunner()
            runner.run(["-ss", f"{seconds:.3f}", "-i", str(source), "-frames:v", "1",
                        "-q:v", "2", str(target)], timeout=60)
        if not target.is_file() or target.stat().st_size == 0:
            raise EngineError(errors.E_VALIDATION, "该时间点没有可读取的视频帧")
        exp = int(time.time()) + MEDIA_TTL_SECONDS
        signature = _media_signature(ctx.session_token, asset_id, "frame:" + key, exp)
        return {"asset_id": asset_id, "seconds": round(seconds, 3), "path": str(target),
                "preview_url": f"/api/v1/assets/{asset_id}/frames/{key}?exp={exp}&sig={signature}"}

    @app.get("/api/v1/assets/{asset_id}/frames/{frame_key}")
    def reference_frame_preview(asset_id: str, frame_key: str, request: Request,
                                exp: int = Query(0), sig: str = Query("")):
        if not re.fullmatch(r"[a-f0-9]{24}", frame_key):
            raise EngineError(errors.E_NOT_FOUND, "参考帧不存在")
        if not _media_allowed(ctx, request, asset_id, "frame:" + frame_key, exp, sig):
            return _error_response(401, errors.E_UNAUTHORIZED,
                                   errors.MESSAGES[errors.E_UNAUTHORIZED])
        ctx.assets.require(asset_id)
        target = paths.work_dir() / "reference-frames" / f"{frame_key}.jpg"
        if not target.is_file():
            raise EngineError(errors.E_NOT_FOUND, "参考帧已清理，请重新抽取")
        return FileResponse(str(target), media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=300"})

    @app.post("/api/v1/assets/quality")
    def analyze_asset_quality(payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        ids = body.get("asset_ids")
        if not isinstance(ids, list) or not ids:
            raise EngineError(errors.E_VALIDATION, "asset_ids 必须是非空数组")
        if len(ids) > ASSET_QUALITY_MAX_BATCH:
            raise EngineError(errors.E_VALIDATION,
                              "一次最多分析 %d 个素材" % ASSET_QUALITY_MAX_BATCH)
        clean_ids = list(dict.fromkeys(value.strip() for value in ids
                                      if isinstance(value, str) and value.strip()))
        return assess_assets(ctx.db, ctx.assets, clean_ids)

    @app.get("/api/v1/assets/{asset_id}/thumbnail")
    def asset_thumb(asset_id: str, request: Request, exp: int = Query(0),
                    sig: str = Query("")):
        if not _media_allowed(ctx, request, asset_id, "thumb", exp, sig):
            return _error_response(401, errors.E_UNAUTHORIZED,
                                   errors.MESSAGES[errors.E_UNAUTHORIZED])
        asset = ctx.assets.get(asset_id)
        if not asset:
            raise EngineError(errors.E_ASSET_MISSING, f"素材不存在: {asset_id}")
        thumb = Path(asset.get("thumbnail") or "")
        if not thumb.is_file():
            raise EngineError(errors.E_NOT_FOUND, "该素材没有可用缩略图")
        return FileResponse(str(thumb), media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=300"})

    @app.get("/api/v1/assets/{asset_id}/media")
    def asset_media(asset_id: str, request: Request, exp: int = Query(0),
                    sig: str = Query("")):
        """源视频读取通道：支持 Range/seek，供工作台内嵌播放器使用。"""
        if not _media_allowed(ctx, request, asset_id, "media", exp, sig):
            return _error_response(401, errors.E_UNAUTHORIZED,
                                   errors.MESSAGES[errors.E_UNAUTHORIZED])
        asset = ctx.assets.get(asset_id)
        if not asset:
            raise EngineError(errors.E_ASSET_MISSING, f"素材不存在: {asset_id}")
        src = Path(asset["path"])
        if not src.is_file():
            raise EngineError(errors.E_ASSET_MISSING, "素材文件已被移动或删除", str(src))
        media_type = mimetypes.guess_type(src.name)[0] or "video/mp4"
        return _file_range_response(src, request, media_type)

    # ---------------- 任务 ----------------
    @app.post("/api/v1/tasks")
    def create_task(response: Response, payload: dict = Body(default={})):
        if payload.get("type") == "precut_render":
            raise HTTPException(409, detail={"code": "E_PRECUT_CONFIRMATION_REQUIRED",
                "message": "请从当前会话准备精剪方案，并确认后执行"})
        if payload.get("type") == "subtitle_export":
            raise HTTPException(409, detail={"code": "E_SUBTITLE_CONFIRMATION_REQUIRED",
                "message": "请从当前会话准备字幕导出，并确认后执行"})
        limits = ctx.settings.get("limits") or {}
        request = validation.normalize_request(payload, limits)
        task, created = ctx.manager.create(request)
        response.status_code = 201 if created else 200
        response.headers["Idempotent-Replay"] = "false" if created else "true"
        return task

    @app.post('/api/v1/tasks/{task_id}/retry')
    def retry_task(task_id: str, response: Response, payload: dict = Body(...)):
        request_id = payload.get('client_request_id')
        if (set(payload) != {'client_request_id'} or not isinstance(request_id, str)
                or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id) is None):
            raise HTTPException(422, detail={'code': 'E_TASK_RETRY_REQUEST', 'message': '重试仅接受有效请求编号'})
        with ctx.agent_sessions._lock, ctx.manager._lock:
            parent = ctx.manager.snapshot(task_id)
            original = parent.get('request') or {}
            linked = ctx.db.query_one(
                'SELECT 1 FROM agent_submission_intents WHERE task_id=? OR (client_request_id=? AND ?<>\'\') LIMIT 1',
                (task_id, parent.get('client_request_id') or '', parent.get('client_request_id') or ''))
            linked = linked or ctx.db.query_one('SELECT 1 FROM project_task_references WHERE task_id=? LIMIT 1', (task_id,))
            linked = linked or ctx.db.query_one(
                "SELECT 1 FROM agent_sessions WHERE json_valid(task_binding) "
                "AND json_extract(task_binding,'$.task_id')=? AND json_extract(task_binding,'$.system')='v2' LIMIT 1", (task_id,))
            if linked or 'sentence_sources' in original or 'protected_outputs' in original:
                raise HTTPException(409, detail={'code': 'E_TASK_PROJECT_RETRY_REQUIRED',
                    'message': '该任务关联作品，请回到作品核对方案与来源后确认重试'})
            if parent['state'] not in ('failed', 'cancelled'):
                raise HTTPException(409, detail={'code': 'E_TASK_RETRY_STATE', 'message': '仅失败或已取消的任务可以重新发起'})
            if original.get('type') in ('precut_render', 'subtitle_export'):
                code = 'E_PRECUT_CONFIRMATION_REQUIRED' if original['type'] == 'precut_render' else 'E_SUBTITLE_CONFIRMATION_REQUIRED'
                raise HTTPException(409, detail={'code': code, 'message': '请回到作品核对并确认后执行'})
            server_key = 'task-retry-v2:' + hashlib.sha256(task_id.encode()).hexdigest()[:50]
            legacy_key = 'task-retry:' + hashlib.sha256(json.dumps([task_id, request_id], separators=(',', ':')).encode()).hexdigest()[:53]
            raw = json.loads(json.dumps(original))
            raw['client_request_id'] = server_key
            if raw.get('type') == 'mix' and not raw.get('seed'):
                raw['seed'] = hashlib.sha256(('task-retry-seed:' + task_id).encode()).hexdigest()
            request = validation.normalize_request(raw, ctx.settings.get('limits') or {})
            existing = ctx.manager.store.get_by_client_request(server_key)
            if existing is None:
                existing = ctx.manager.store.get_by_client_request(legacy_key)
                if existing is not None and existing['task_id'] == task_id:
                    existing = None
            if existing is not None:
                expected = {**request, 'client_request_id': existing['client_request_id']}
                if existing.get('request') != expected:
                    raise HTTPException(409, detail={'code': 'E_TASK_RETRY_CONFLICT', 'message': '重试请求与已保存任务不一致，请核查任务记录'})
                response.status_code = 200
                response.headers['Idempotent-Replay'] = 'true'
                return ctx.manager.snapshot(existing['task_id'])
            candidates = ctx.db.query(
                "SELECT task_id,client_request_id,request FROM tasks "
                "WHERE client_request_id LIKE 'task-retry:%' AND task_id<>? ORDER BY task_id LIMIT 201",
                (task_id,))
            if len(candidates) > 200:
                raise HTTPException(409, detail={'code': 'E_TASK_RETRY_LEGACY_LIMIT',
                    'message': '旧重试记录超过核查上限，请先核查任务记录，未创建新任务'})
            for candidate in candidates:
                try:
                    previous = json.loads(candidate['request'])
                    if not isinstance(previous, dict):
                        raise ValueError
                except (ValueError, TypeError):
                    raise HTTPException(409, detail={'code': 'E_TASK_RETRY_CONFLICT',
                        'message': '旧重试记录无法核验，请先核查任务记录'}) from None
                if {**previous, 'client_request_id': server_key} == request:
                    raise HTTPException(409, detail={'code': 'E_TASK_RETRY_LEGACY_AMBIGUOUS',
                        'message': '存在请求内容相同的旧重试任务，请核查已有任务并从该任务继续，未创建新任务'})
            task, created = ctx.manager.create(request)
            if task.get('request') != request:
                raise HTTPException(409, detail={'code': 'E_TASK_RETRY_CONFLICT', 'message': '重试请求与已保存任务不一致，请核查任务记录'})
            response.status_code = 201 if created else 200
            response.headers['Idempotent-Replay'] = 'false' if created else 'true'
            return task

    @app.get("/api/v1/tasks")
    def list_tasks(limit: int = Query(50, ge=1, le=200),
                   state: str | None = Query(None),
                   session_id: str = Query("", max_length=128),
                   category_id: str = Query("", max_length=128),
                   query: str = Query("", max_length=200),
                   offset: int = Query(0, ge=0)) -> dict:
        if state and state not in validation.STATES:
            raise EngineError(errors.E_VALIDATION, "state 取值非法")
        return TaskHistoryService(ctx).list(limit, offset, query, state, session_id, category_id)

    @app.get("/api/v1/task-categories")
    def task_categories() -> dict:
        return TaskHistoryService(ctx).categories()

    @app.post("/api/v1/task-categories")
    def create_task_category(payload: dict = Body(...)) -> dict:
        return TaskHistoryService(ctx).create_category(payload.get("name"), payload.get("client_request_id"))

    @app.put("/api/v1/task-categories/{category_id}")
    def rename_task_category(category_id: str, payload: dict = Body(...)) -> dict:
        return TaskHistoryService(ctx).rename_category(category_id, payload.get("name"), payload.get("revision"))

    @app.delete("/api/v1/task-categories/{category_id}")
    def remove_task_category(category_id: str, revision: int = Query(...)) -> dict:
        return TaskHistoryService(ctx).remove_category(category_id, revision)

    @app.put("/api/v1/tasks/category")
    def assign_task_category(payload: dict = Body(...)) -> dict:
        return TaskHistoryService(ctx).assign(payload.get("task_ids"), payload.get("category_id"))

    @app.post("/api/v1/tasks/delete")
    def remove_task_batch(payload: dict = Body(...)) -> dict:
        identifiers = task_ids(payload.get("task_ids"))
        remove_outputs = payload.get("remove_outputs", False)
        if type(remove_outputs) is not bool:
            raise EngineError(errors.E_VALIDATION, "清理成片选项须为布尔值")
        results, failed = [], []
        for task_id in identifiers:
            try:
                with ctx.agent_sessions._lock:
                    results.append(ctx.manager.delete(task_id, remove_outputs=remove_outputs))
            except EngineError as exc:
                failed.append({"task_id": task_id, "message": exc.message, "code": exc.code})
        return {"deleted": [item["task_id"] for item in results], "failed": failed, "results": results}

    @app.get("/api/v1/tasks/{task_id}")
    def get_task(task_id: str) -> dict:
        snapshot = TaskHistoryService(ctx).annotate([ctx.manager.snapshot(task_id)])[0]
        return _with_output_media(ctx, snapshot)

    @app.delete("/api/v1/tasks/{task_id}")
    def delete_task(task_id: str, remove_outputs: bool = Query(False)) -> dict:
        with ctx.agent_sessions._lock:
            return ctx.manager.delete(task_id, remove_outputs=remove_outputs)

    @app.get("/api/v1/tasks/{task_id}/outputs/{index}/media")
    def task_output_media(task_id: str, index: int, request: Request,
                          exp: int = Query(0), sig: str = Query("")):
        """成片读取通道：只认任务结果里登记过的文件（按序号），支持 Range/seek。"""
        if not _media_allowed(ctx, request, task_id, _output_kind(index), exp, sig):
            return _error_response(401, errors.E_UNAUTHORIZED,
                                   errors.MESSAGES[errors.E_UNAUTHORIZED])
        snapshot = ctx.manager.snapshot(task_id)
        files = ((snapshot.get("result") or {}).get("output_files")) or []
        if index < 0 or index >= len(files):
            raise EngineError(errors.E_NOT_FOUND, "这个任务没有该序号的成片")
        src = Path(files[index])
        if not src.is_file():
            raise EngineError(errors.E_NOT_FOUND, "成片文件已被移动或删除", str(src))
        media_type = mimetypes.guess_type(src.name)[0] or "video/mp4"
        return _file_range_response(src, request, media_type)

    @app.post("/api/v1/tasks/{task_id}/cancel")
    def cancel_task(task_id: str) -> dict:
        return ctx.manager.cancel(task_id)

    @app.get("/api/v1/tasks/{task_id}/events")
    async def task_events(request: Request, task_id: str,
                          after_seq: int = Query(0, ge=0)):
        snapshot = ctx.manager.snapshot(task_id)  # 不存在直接 404
        bus = ctx.manager.events
        subscriber = bus.subscribe(task_id)

        def sse(event: dict) -> str:
            return (f"id: {event['seq']}\ndata: "
                    f"{json.dumps(event, ensure_ascii=False)}\n\n")

        async def generator():
            last = after_seq
            try:
                history = ctx.db.query_one('SELECT hidden FROM task_history WHERE task_id=?', (task_id,))
                if history and history['hidden']:
                    yield sse({"task_id": task_id, "seq": snapshot['last_event_seq'],
                        "timestamp": now_iso(), "event_type": "resync", "state": snapshot['state'],
                        "stage": snapshot['stage'], "progress": snapshot['progress'],
                        "message": "任务记录已移除", "result": dict(snapshot, history_hidden=True), "error": None})
                    return
                if bus.has_gap(task_id, after_seq):
                    resync = {
                        "task_id": task_id, "seq": bus.latest_seq(task_id),
                        "timestamp": now_iso(), "event_type": "resync",
                        "state": snapshot["state"], "stage": snapshot["stage"],
                        "progress": snapshot["progress"],
                        "message": "事件缓存已过期，请以快照为准",
                        "result": snapshot, "error": None,
                    }
                    yield sse(resync)
                    last = resync["seq"]
                for event in bus.history(task_id, after_seq):
                    if event["seq"] <= last:
                        continue
                    yield sse(event)
                    last = event["seq"]
                    if event["state"] in TERMINAL:
                        return
                # 任务已终结且没有更新的事件：直接收流，别让客户端挂在一个永远不会有事件的连接上
                current = ctx.manager.snapshot(task_id)
                if current["state"] in TERMINAL:
                    history = ctx.db.query_one('SELECT hidden FROM task_history WHERE task_id=?', (task_id,))
                    if last >= current["last_event_seq"] or (history and history['hidden']):
                        return
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        event = await asyncio.to_thread(subscriber.get, True, 15.0)
                    except queue.Empty:
                        current = ctx.manager.snapshot(task_id)
                        if current['state'] in TERMINAL:
                            return
                        yield ": keep-alive\n\n"
                        continue
                    if event["seq"] <= last:
                        continue
                    yield sse(event)
                    last = event["seq"]
                    if event["state"] in TERMINAL:
                        return
            finally:
                bus.unsubscribe(task_id, subscriber)

        return StreamingResponse(generator(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store",
                                          "X-Accel-Buffering": "no",
                                          "Connection": "keep-alive"})

    # ---------------- 静态前端 ----------------
    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        root, mode = _static_root()
        page = root / "index.html"
        if not page.is_file():
            return HTMLResponse(
                "<h1>九日AI剪辑</h1><p>未找到前端构建产物，也未找到最小验证页。</p>",
                status_code=500)
        html = page.read_text(encoding="utf-8", errors="replace")
        return _html_response(html, _bootstrap_payload(ctx, mode), shell_gate,
                              _frame_origins(ctx))

    @app.get("/{path:path}")
    def static_files(path: str):
        root, _mode = _static_root()
        root = root.resolve()
        target = (root / path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise EngineError(errors.E_NOT_FOUND, "路径越界")
        if target.is_file():
            return FileResponse(str(target))
        # SPA 回退：非 API 的未知路径回首页，交给前端路由
        index_page = root / "index.html"
        if index_page.is_file() and not path.startswith("api/"):
            html = index_page.read_text(encoding="utf-8", errors="replace")
            return _html_response(
                html, _bootstrap_payload(ctx, _static_root()[1]), shell_gate,
                _frame_origins(ctx))
        raise EngineError(errors.E_NOT_FOUND, f"资源不存在: {path}")

    app.state.jiuri = ctx
    return app
