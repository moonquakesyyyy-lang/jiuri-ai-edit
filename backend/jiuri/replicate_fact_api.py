# -*- coding: utf-8 -*-
"""爆款复刻 stepkit 事实锚点与模型提示词格式化 REST 接口（/api/v1/replicate/fact-kit/*）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body

from .replicate_fact_kit import (
    VIDEO_FORMATTERS,
    audit_replicate_script,
    extract_product_fact_card,
    format_video_prompt,
)


def create_replicate_fact_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/replicate/fact-kit", tags=["replicate-fact-kit"])

    @router.get("/formatters")
    def list_formatters() -> dict[str, Any]:
        return {"formatters": VIDEO_FORMATTERS}

    @router.post("/extract-card")
    def extract_card(payload: dict = Body(default={})) -> dict[str, Any]:
        body = payload if isinstance(payload, dict) else {}
        card = extract_product_fact_card(
            str(body.get("raw_text") or ""),
            source_transcript=str(body.get("source_transcript") or ""),
            known_source_brands=body.get("known_source_brands") if isinstance(body.get("known_source_brands"), list) else None,
        )
        return {"fact_card": card}

    @router.post("/audit-script")
    def audit_script(payload: dict = Body(default={})) -> dict[str, Any]:
        body = payload if isinstance(payload, dict) else {}
        return audit_replicate_script(
            str(body.get("script_text") or ""),
            body.get("fact_card") if isinstance(body.get("fact_card"), dict) else {},
        )

    @router.post("/format-video-prompt")
    def build_video_prompt(payload: dict = Body(default={})) -> dict[str, Any]:
        body = payload if isinstance(payload, dict) else {}
        return format_video_prompt(
            str(body.get("formatter_id") or "seedance"),
            fact_card=body.get("fact_card") if isinstance(body.get("fact_card"), dict) else {},
            shot=body.get("shot") if isinstance(body.get("shot"), dict) else {},
        )

    return router
