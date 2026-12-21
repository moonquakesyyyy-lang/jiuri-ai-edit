"""Single-request ModelHub bindings with signed admission and original-engine jobs."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from . import model_hub
from .legacy_api import LegacyAPIError, LegacyGateway


TOKEN_TTL_SECONDS = 600
Use = Literal["chat", "image", "video_t2v", "video_i2v", "video_r2v"]
_SIGNATURE = r"^[0-9a-f]{64}$"
_LIMIT_FIELDS = ("sizes", "count_min", "count_max", "count_mode", "duration_values",
                 "duration_min", "duration_max", "duration_note", "resolution_values",
                 "default_resolution", "aspect_values")
_VIDEO_HOSTS = {"minimax": ("api.minimax.chat", "minimaxi.com"),
                "minimax_v2": ("api.minimax.cn", "api.minimax.io"),
                "dashscope": ("aliyuncs.com",), "siliconflow": ("api.siliconflow.cn",),
                "crun": ("api.crun.ai", "crun.ai")}


class SelectionBody(BaseModel):
    model_config = {"strict": True, "extra": "forbid"}
    use: Use
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    model_id: str = Field(min_length=1, max_length=200)
    resolution: str = Field(default="", max_length=30)


class SubmitBody(SelectionBody):
    provider_signature: str = Field(pattern=_SIGNATURE)
    capability_token: str = Field(min_length=1, max_length=16000)
    confirmed: bool
    prompt: str = Field(min_length=1, max_length=16000)
    output: str = Field(min_length=1, max_length=4096)
    client_request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    size: str = "1024x1536"
    count: int = Field(default=1, ge=1, le=8)
    duration: int = Field(default=6, ge=1, le=30)
    aspect: str = Field(default="", max_length=20)
    reference: str = Field(default="", max_length=4096)


class ChatBody(SelectionBody):
    use: Literal["chat"] = "chat"
    provider_signature: str = Field(pattern=_SIGNATURE)
    capability_token: str = Field(min_length=1, max_length=16000)
    confirmed: bool
    prompt: str = Field(min_length=1, max_length=16000)
    system: str = Field(default="", max_length=16000)
    max_tokens: int = Field(default=2048, ge=1, le=16384)
    client_request_id: str = Field(default="", pattern=r"^(?:[A-Za-z0-9_-]{1,100})?$")


class CreationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validated(request):
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": {
                    "code": "E_CREATION_VALIDATION", "message": "请求字段或参数格式无效"}})

        return validated


def _fail(status, code, message, **extra):
    raise HTTPException(status, {"code": "E_CREATION_" + code, "message": message, **extra})


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _signing_key(ctx):
    key = getattr(ctx, "_creation_generation_signing_key", None)
    if key is None:
        key = secrets.token_bytes(32)
        ctx._creation_generation_signing_key = key
    return key


def _fingerprint(ctx, value):
    return hmac.new(_signing_key(ctx), b"creation-snapshot:" + _encoded(value), hashlib.sha256).hexdigest()


def _token(ctx, value):
    payload = base64.urlsafe_b64encode(_encoded(value)).decode().rstrip("=")
    signature = hmac.new(_signing_key(ctx), b"creation-capability:" + payload.encode(),
                         hashlib.sha256).hexdigest()
    return payload + "." + signature


def _claims(ctx, body):
    try:
        payload, signature = body.capability_token.split(".")
        expected = hmac.new(_signing_key(ctx), b"creation-capability:" + payload.encode(),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if (not isinstance(claims, dict) or claims.get("version") != 1
                or any(claims.get(key) != getattr(body, key) for key in
                       ("use", "provider_id", "model_id", "provider_signature"))
                or type(claims.get("expires_at")) is not int
                or not isinstance(claims.get("limits"), dict)):
            raise ValueError
        return claims
    except (ValueError, TypeError, UnicodeDecodeError):
        _fail(409, "SIGNATURE", "模型确认签名无效，请重新读取能力并确认")


def _read_engine_json(ctx, filename):
    directory = getattr(getattr(ctx, "legacy", None), "data_dir", None)
    if directory is None:
        _fail(503, "ENGINE_STORE", "当前引擎未提供可读取的任务与凭据目录")
    path = Path(directory) / filename
    try:
        if not path.exists():
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (OSError, ValueError):
        _fail(503, "ENGINE_STORE", "原引擎登记文件暂时不可读取")


def _credential(ctx, provider, body, protocol, base):
    key = provider.get("api_key")
    if isinstance(key, str) and key.strip() and key.strip() != "***":
        return key.strip()
    section = "video" if body.use.startswith("video_") else "llm" if body.use == "chat" else "image"
    saved = ctx.settings.get(section) or {}
    if (saved.get("provider_id") == body.provider_id
            and str(saved.get("base_url") or "").rstrip("/") == base
            and str(saved.get("api_key") or "").strip() not in ("", "***")):
        return str(saved["api_key"]).strip()
    if provider.get("key_in_engine"):
        raw = _read_engine_json(ctx, "语音参数.json")
        profiles = ((raw.get("profiles") or {}).get("video") or {}) if section == "video" else raw.get("ai_profiles") or {}
        source = provider.get("key_source_profile")
        candidates = [profiles.get(source)] if source else list(profiles.values())
        keys = set()
        for profile in candidates:
            if not isinstance(profile, dict) or str(profile.get("base_url") or "").rstrip("/") != base:
                continue
            model = profile.get("image_model") if body.use == "image" else profile.get("model")
            profile_protocol = profile.get("protocol") or ("openai" if section != "video" else profile.get("provider"))
            if ((source or model == body.model_id) and profile_protocol == protocol
                    and str(profile.get("key") or "").strip() not in ("", "***")):
                keys.add(str(profile["key"]).strip())
        if len(keys) == 1:
            return keys.pop()
    _fail(409, "CREDENTIALS", "所选模型缺少可用凭据，请在模型设置中保存密钥")


def _resolve(ctx, body):
    hub = ctx.settings.get("model_hub")
    providers = hub.get("providers") if isinstance(hub, dict) else None
    if not isinstance(providers, list):
        _fail(409, "MODEL_NOT_CONFIGURED", "请先在模型设置中保存服务商和模型")
    matches = [item for item in providers if isinstance(item, dict) and item.get("id") == body.provider_id]
    if len(matches) != 1:
        _fail(409, "PROVIDER", "所选服务商未保存或已改变")
    provider = matches[0]
    models = [item for item in provider.get("models") or [] if isinstance(item, dict)
              and item.get("id") == body.model_id]
    assignment = (hub.get("assignments") or {}).get(body.use) or {}
    assigned_manual = (not models and assignment.get("provider") == body.provider_id
                       and assignment.get("model") == body.model_id)
    protocol = model_hub.model_protocol(provider, body.model_id)
    supported = (model_hub.protocol_supports(protocol, body.use) if assigned_manual else
                 len(models) == 1 and model_hub.model_supports(provider, body.model_id, body.use))
    if not supported:
        _fail(422, "MODEL_USE", "所选模型未保存或不支持当前用途与协议")
    try:
        base = model_hub._base_url(provider.get("base_url"))
    except model_hub.HubError:
        _fail(422, "ENDPOINT", "所选模型的基础地址无效")
    key = _credential(ctx, provider, body, protocol, base)
    profile = "creation-" + body.provider_id
    if body.use in ("chat", "image"):
        snapshot = {"ai_provider": "custom", "ai_base_url": base, "ai_api_path": "/chat/completions",
                    "ai_model": body.model_id, "ai_key": key, "profile": profile}
        if body.use == "image":
            snapshot.update(ai_image_model=body.model_id, images_url=base + "/images/generations")
    else:
        mapping = (model_hub.PROTOCOL_BY_ID.get(protocol) or {}).get("legacy", {}).get("video")
        if not mapping:
            _fail(422, "PROTOCOL", "所选模型协议未提供视频生成适配")
        pid, proto = mapping
        host = urlsplit(base).hostname or ""
        official = any(host == suffix or host.endswith("." + suffix) for suffix in _VIDEO_HOSTS.get(proto, ()))
        snapshot = {"base": base, "key": key, "proto": proto, "pid": pid, "host": host,
                    "official": official, "minimax": official and proto == "minimax",
                    "provider": pid, "profile": profile, "kind": body.use.removeprefix("video_"),
                    "model": body.model_id}
    return snapshot, protocol


def _engine(gateway, path, method="GET", body=None):
    try:
        return gateway.request(path, method, body, timeout=120 if method == "POST" else 30)
    except LegacyAPIError as exc:
        code = {409: "REQUEST_CONFLICT", 410: "JOB_MISSING", 422: "VALIDATION",
                400: "VALIDATION", 404: "JOB_MISSING", 504: "ENGINE_TIMEOUT"}.get(exc.status, "ENGINE")
        status = exc.status if exc.status in (400, 403, 404, 409, 410, 422, 504) else 503
        _fail(status, code, "原引擎拒绝请求或暂时不可用，请查询原请求后继续")


def _capability(ctx, gateway, body, snapshot, protocol):
    if body.use == "chat":
        raw = {"ready": True, "provider_signature": _fingerprint(ctx, snapshot)}
    else:
        payload = {"endpoint_snapshot": snapshot}
        if body.use.startswith("video_"):
            payload.update(kind=body.use.removeprefix("video_"), resolution=body.resolution, model=body.model_id)
        raw = _engine(gateway, "/api/image/capability" if body.use == "image" else "/api/video/capability",
                      "POST", payload)
    if (not isinstance(raw, dict) or raw.get("ready") is not True or raw.get("resolution_error")
            or not re.fullmatch(_SIGNATURE, str(raw.get("provider_signature") or ""))):
        _fail(409, "CAPABILITY", "所选模型当前不可用，请核对用途、凭据与分辨率")
    limits = {key: raw[key] for key in _LIMIT_FIELDS if key in raw}
    limits.update(count_min=1, count_max=8 if body.use == "image" else 1)
    if body.use.startswith("video_"):
        limits.setdefault("duration_min", 1)
        limits.setdefault("duration_max", 30)
    return {"ready": True, "reason": "", "use": body.use, "provider_id": body.provider_id,
            "model_id": body.model_id, "protocol": protocol, "provider_signature": raw["provider_signature"],
            **limits}


def _path(value, suffixes):
    path = Path(value)
    if (not value.strip() or "\x00" in value or not path.is_absolute() or ".." in path.parts
            or path.suffix.lower() not in suffixes or ":" in str(path)[len(path.anchor):]):
        _fail(422, "PATH", "请提供有效的本地媒体绝对路径")
    try:
        for item in (path, *path.parents):
            try:
                stat = item.lstat()
            except FileNotFoundError:
                continue
            if item.is_symlink() or getattr(stat, "st_file_attributes", 0) & 0x400:
                _fail(422, "PATH", "媒体路径不能使用符号链接或重解析点")
            if (item == path and not item.is_file()) or (item != path and not item.is_dir()):
                _fail(422, "PATH", "媒体路径须指向文件")
    except (OSError, ValueError):
        _fail(422, "PATH", "媒体路径不可访问")
    return path


def _payload(body, limits):
    if body.confirmed is not True:
        _fail(422, "CONFIRMATION", "请明确确认本次模型生成")
    if not body.prompt.strip():
        _fail(422, "PROMPT", "请填写生成提示词")
    if body.use == "chat":
        _fail(422, "USE", "对话请使用单次对话接口")
    common = {"prompt": body.prompt, "out": str(_path(body.output, (".png", ".jpg", ".jpeg")
              if body.use == "image" else (".mp4",))), "client_request_id": body.client_request_id,
              "provider_signature": body.provider_signature}
    if body.use == "image":
        if body.model_fields_set & {"duration", "resolution", "aspect", "reference"}:
            _fail(422, "FIELDS", "图片请求包含视频参数")
        if body.size not in limits.get("sizes", []):
            _fail(422, "SIZE", "图片尺寸不在本次模型支持范围内")
        if body.count > limits.get("count_max", 1):
            _fail(422, "COUNT", "图片数量超出本次模型支持范围")
        return {**common, "size": body.size, "count": body.count}
    if "size" in body.model_fields_set or body.count != 1:
        _fail(422, "COUNT", "视频每次生成一条，请使用视频参数")
    if (body.duration < limits.get("duration_min", 1) or body.duration > limits.get("duration_max", 30)
            or limits.get("duration_values") and body.duration not in limits["duration_values"]):
        _fail(422, "DURATION", "视频时长不在本次模型支持范围内")
    if (limits.get("resolution_values") and body.resolution
            and body.resolution.casefold() not in [value.casefold() for value in limits["resolution_values"]]):
        _fail(422, "RESOLUTION", "视频分辨率不在本次模型支持范围内")
    aspects = limits.get("aspect_values") or ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "auto"]
    if body.aspect and body.aspect not in aspects:
        _fail(422, "ASPECT", "视频比例不在支持范围内")
    kind = body.use.removeprefix("video_")
    if (kind == "t2v" and body.reference) or (kind != "t2v" and not body.reference):
        _fail(422, "REFERENCE", "请按视频用途提供首帧图或参考图")
    reference = str(_path(body.reference, (".png", ".jpg", ".jpeg"))) if body.reference else ""
    return {**common, "kind": kind, "model": body.model_id, "duration": body.duration,
            "resolution": body.resolution, "aspect": body.aspect,
            "image": reference if kind == "i2v" else "", "ref_image": reference if kind == "r2v" else ""}


def _public_job(job, job_id, client_request_id, family):
    status = job.get("status")
    if status not in ("queued", "running", "done", "error", "cancelled", "interrupted"):
        _fail(503, "RECOVERY", "原任务状态无效")
    outputs = job.get("outputs")
    suffixes = (".png", ".jpg", ".jpeg") if family == "image" else (".mp4",)
    if (not isinstance(outputs, list) or len(outputs) > (8 if family == "image" else 1)
            or any(not isinstance(value, str) or len(value) > 4096 or not Path(value).is_absolute()
                   or Path(value).suffix.lower() not in suffixes for value in outputs)):
        _fail(503, "RECOVERY", "原任务产物登记无效")
    progress = job.get("progress")
    if type(progress) not in (int, float) or not math.isfinite(progress) or not 0 <= progress <= 100:
        progress = None
    created_at = ""
    try:
        if type(job.get("created")) in (int, float):
            created_at = datetime.fromtimestamp(job["created"], timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        pass
    error = {"error": "生成失败，请查看原任务记录", "cancelled": "已取消",
             "interrupted": "进程重启，任务中断"}.get(status, "")
    result = {"id": job_id, "job_id": job_id, "module": family + "_gen", "module_id": family + "_gen",
              "name": "图片生成" if family == "image" else "视频生成", "status": status, "state": status,
              "progress": progress, "message": "", "created_at": created_at, "started_at": "",
              "finished_at": "", "outputs": outputs, "result": None, "error": error,
              "interrupted": status == "interrupted", "log_tail": [], "client_request_id": client_request_id}
    signature = job.get("provider_signature")
    if isinstance(signature, str) and re.fullmatch(_SIGNATURE, signature):
        result["provider_signature"] = signature
    if family == "image":
        result["media_urls"] = [f"/api/v1/image/jobs/{quote(job_id, safe='')}/media/{index}"
                                for index in range(len(outputs))] if status == "done" else []
    return result


def _checked_readback_job(ctx, job, job_id, client_request_id, family, saved=None):
    if (not isinstance(job, dict) or job.get("module") != family + "_gen"
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(job_id or ""))
            or any(job.get(key) != job_id for key in ("id", "job_id") if key in job)):
        _fail(503, "RECOVERY", "原任务与请求登记不符")
    if not job.get("id") and not job.get("job_id"):
        _fail(503, "RECOVERY", "原任务缺少编号")
    request_id = job.get("client_request_id")
    if request_id is not None and request_id != client_request_id:
        _fail(503, "RECOVERY", "原任务请求编号与登记不符")
    if request_id is None:
        records = _read_engine_json(ctx, "任务历史.json")
        record = records.get(job_id)
        submission = record.get("submission") if isinstance(record, dict) else None
        if (not isinstance(submission, dict) or submission.get("client_request_id") != client_request_id
                or record.get("id") != job_id or record.get("module") != family + "_gen"
                or saved and submission.get("digest") != saved.get("digest")):
            _fail(503, "RECOVERY", "原任务请求身份不可核对")
    return _public_job(job, job_id, client_request_id, family)


def _request_readback(ctx, gateway, client_request_id, use):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", client_request_id):
        _fail(422, "VALIDATION", "请求编号格式无效")
    result = {"client_request_id": client_request_id, "state": "unknown"}
    if use == "chat":
        return result
    family = "image" if use == "image" else "video"
    route = f"/api/{family}/requests/{quote(client_request_id, safe='')}"
    try:
        raw = gateway.request(route)
    except LegacyAPIError as exc:
        if family != "video" or exc.status != 404:
            _fail(503, "RECOVERY", "原请求状态暂时不可查询，请稍后查询原请求")
        saved = _read_engine_json(ctx, "任务历史.json.video-requests.json").get(client_request_id)
        if not saved:
            return result
        if not isinstance(saved, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(saved.get("job_id") or "")):
            _fail(503, "RECOVERY", "原请求登记内容无效")
        try:
            raw = gateway.request("/api/jobs/" + saved["job_id"])
        except LegacyAPIError as lookup_error:
            if lookup_error.status == 404:
                return {**result, "state": "missing", "job_id": saved["job_id"]}
            _fail(503, "RECOVERY", "原任务暂时不可查询")
        job = _checked_readback_job(ctx, raw, saved["job_id"], client_request_id, family, saved)
        return {**result, "state": "known", "job_id": saved["job_id"], "job": job}
    if (not isinstance(raw, dict) or raw.get("client_request_id") != client_request_id
            or raw.get("state") not in ("known", "unknown", "missing")):
        _fail(503, "RECOVERY", "原请求状态响应无效")
    if raw["state"] == "unknown":
        return result
    job_id = raw.get("job_id")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(job_id or "")):
        _fail(503, "RECOVERY", "原请求缺少有效任务编号")
    result.update(state=raw["state"], job_id=job_id)
    if raw["state"] == "known":
        result["job"] = _checked_readback_job(ctx, raw.get("job"), job_id, client_request_id, family)
    return result


def _lookup(ctx, gateway, body):
    result = _request_readback(ctx, gateway, body.client_request_id, body.use)
    if result["state"] == "missing":
        _fail(410, "JOB_MISSING", "原任务历史已清理，请核查原产物")
    return result["state"]


def _current(ctx, gateway, body, claims):
    if claims["expires_at"] <= int(time.time()):
        _fail(409, "EXPIRED", "模型确认已过期，请重新读取能力并确认")
    snapshot, protocol = _resolve(ctx, body)
    if not hmac.compare_digest(claims.get("snapshot_fingerprint", ""), _fingerprint(ctx, snapshot)):
        _fail(409, "MODEL_CHANGED", "所选模型或凭据已改变，请重新读取能力并确认")
    capability = _capability(ctx, gateway, body, snapshot, protocol)
    if (capability["provider_signature"] != body.provider_signature
            or {key: value for key, value in capability.items() if key in _LIMIT_FIELDS} != claims["limits"]):
        _fail(409, "CAPABILITY_CHANGED", "所选模型能力已改变，请重新确认生成参数")
    return snapshot


def create_creation_generation_router(ctx):
    router = APIRouter(prefix="/api/v1/creation/generation", route_class=CreationRoute)
    gateway = LegacyGateway(ctx)
    _signing_key(ctx)

    @router.get("/requests/{client_request_id}")
    def request_readback(client_request_id: str, use: Use):
        return _request_readback(ctx, gateway, client_request_id, use)

    @router.post("/capability")
    def capability(body: SelectionBody):
        snapshot, protocol = _resolve(ctx, body)
        result = _capability(ctx, gateway, body, snapshot, protocol)
        expires_at = int(time.time()) + TOKEN_TTL_SECONDS
        claims = {"version": 1, **{key: result[key] for key in
                  ("use", "provider_id", "model_id", "provider_signature")}, "expires_at": expires_at,
                  "snapshot_fingerprint": _fingerprint(ctx, snapshot),
                  "limits": {key: result[key] for key in _LIMIT_FIELDS if key in result}}
        return {**result, "capability_token": _token(ctx, claims), "expires_at": expires_at}

    @router.post("/submit")
    def submit(body: SubmitBody):
        claims = _claims(ctx, body)
        payload = _payload(body, claims["limits"])
        state = _lookup(ctx, gateway, body)
        if state != "known":
            snapshot = _current(ctx, gateway, body, claims)
            if body.reference:
                from PIL import Image
                try:
                    with Image.open(body.reference) as picture:
                        if (picture.format not in ("PNG", "JPEG") or getattr(picture, "n_frames", 1) != 1
                                or Path(body.reference).stat().st_size > 20 * 1024 * 1024
                                or max(picture.size) > 8192 or picture.width * picture.height > 40_000_000):
                            raise ValueError
                        picture.verify()
                except (OSError, ValueError):
                    _fail(422, "REFERENCE", "参考文件须为有效PNG或JPEG图片")
            payload["endpoint_snapshot"] = snapshot
        raw = _engine(gateway, "/api/image/jobs" if body.use == "image" else "/api/video/gen", "POST", payload)
        if (not isinstance(raw, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(raw.get("job_id") or ""))
                or type(raw.get("duplicate")) is not bool):
            _fail(502, "JOB_RESPONSE", "生成任务响应缺少有效编号，请查询原请求")
        if state == "known" and raw["duplicate"] is not True:
            _fail(502, "RECOVERY", "原任务恢复响应异常，请查询原任务")
        return {"job_id": raw["job_id"], "duplicate": raw["duplicate"]}

    @router.post("/chat")
    def chat(body: ChatBody):
        if body.confirmed is not True or not body.prompt.strip():
            _fail(422, "CONFIRMATION", "请填写提示词并确认本次对话")
        claims = _claims(ctx, body)
        snapshot = _current(ctx, gateway, body, claims)
        try:
            raw = _engine(gateway, "/api/ai/chat", "POST", {"prompt": body.prompt, "system": body.system,
                          "max_tokens": body.max_tokens, "endpoint_snapshot": snapshot,
                          "logical_request_id": body.client_request_id})
        except HTTPException as exc:
            exc.detail = {**exc.detail, "state": "unknown"}
            raise
        if not isinstance(raw, dict) or raw.get("ok") is not True or not isinstance(raw.get("reply"), str):
            _fail(502, "CHAT_RESPONSE", "对话模型未返回有效正文", state="unknown")
        reply = raw["reply"].replace(snapshot["ai_key"], "<KEY>")
        return {"ok": True, "reply": reply, "provider_id": body.provider_id, "model_id": body.model_id}

    return router
