"""音视频工具、素材库、技能与质检的 v2 适配层。

这些能力在原引擎里都是「提交即入队」或「同步返回」的短接口，
统一在这里归一成 v2 形状；耗时接口给足超时，避免被 30s 默认值截断。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query

from .legacy_api import LegacyAPIError, LegacyGateway


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def create_tools_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    gateway = LegacyGateway(ctx)

    # ---------------- 素材库 ----------------
    @router.get("/stock/status")
    def stock_status() -> dict:
        return _as_dict(gateway.request("/api/stock/status"))

    @router.post("/stock/search")
    def stock_search(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/stock/search", "POST", _as_dict(payload), timeout=120)
        data = _as_dict(raw)
        return {"items": data.get("items") or data.get("results") or [], "raw": data}

    @router.post("/stock/download")
    def stock_download(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/stock/download", "POST", _as_dict(payload), timeout=600)
        return _as_dict(raw)

    # ---------------- 图像 / 语音 ----------------
    @router.post("/image/gen")
    def image_gen(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/image/gen", "POST", _as_dict(payload), timeout=600)
        return _as_dict(raw)

    @router.get("/image/capability")
    def image_capability() -> dict:
        raw = gateway.request("/api/image/capability")
        return _as_dict(raw)

    @router.post("/image/jobs")
    def image_job(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/image/jobs", "POST", _as_dict(payload), timeout=600)
        return _as_dict(raw)

    @router.post("/whisper/transcribe")
    def whisper_transcribe(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/whisper/transcribe", "POST", _as_dict(payload), timeout=1800)
        return _as_dict(raw)

    # ---------------- 视频 ----------------
    @router.get("/video/capability")
    def video_capability(kind: str = Query(default="t2v"), resolution: str = Query(default="")) -> dict:
        query = {"kind": kind}
        if resolution:
            query["resolution"] = resolution
        raw = gateway.request("/api/video/capability", query=query)
        return _as_dict(raw)

    @router.post("/video/gen")
    def video_gen(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/video/gen", "POST", _as_dict(payload), timeout=600)
        return _as_dict(raw)

    # ---------------- 质检 ----------------
    @router.post("/quality/check")
    def quality_check(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/quality/check", "POST", _as_dict(payload), timeout=300)
        return _as_dict(raw)

    # ---------------- 技能 ----------------
    @router.get("/skills")
    def skills() -> dict:
        raw = gateway.request("/api/skills")
        data = _as_dict(raw)
        return {"skills": data.get("skills") or data}

    @router.get("/skills/detail")
    def skill_detail(name: str = Query(default="")) -> dict:
        raw = gateway.request("/api/skills/detail", query={"name": name})
        return _as_dict(raw)

    @router.post("/skills/toggle")
    def skill_toggle(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/skills/toggle", "POST", _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    return router
