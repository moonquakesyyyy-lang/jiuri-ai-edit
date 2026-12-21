"""AI 与模型配置的 v2 适配层。

密钥一律走原引擎的脱敏口径（`key_masked` / `***`），v2 层不再二次拼装明文。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from fastapi import APIRouter, Body, Query

from .legacy_api import LegacyAPIError, LegacyGateway
from .version import HTTP_USER_AGENT as _USER_AGENT


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def create_ai_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    gateway = LegacyGateway(ctx)

    # ---------------- 设置 ----------------
    @router.get("/settings/ai")
    def ai_settings() -> dict:
        return _as_dict(gateway.request("/api/settings/ai"))

    @router.put("/settings/ai")
    def ai_settings_put(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/settings/ai", "PUT", _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    @router.get("/settings/keys")
    def keys_get() -> dict:
        return _as_dict(gateway.request("/api/settings/keys"))

    @router.put("/settings/keys")
    def keys_put(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/settings/keys", "PUT", _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    @router.get("/settings/profiles")
    def profiles_get() -> dict:
        return _as_dict(gateway.request("/api/settings/profiles"))

    @router.put("/settings/profiles")
    def profiles_put(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/settings/profiles", "PUT", _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    @router.post("/settings/profiles/test")
    def profiles_test(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/settings/profiles/test", "POST", _as_dict(payload), timeout=90)
        return _as_dict(raw)

    # ---------------- 模型能力 ----------------
    @router.get("/ai/providers")
    def providers() -> dict:
        raw = gateway.request("/api/ai/providers")
        data = _as_dict(raw)
        return {"providers": data.get("providers") or data}

    @router.post("/ai/test")
    def ai_test(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/ai/test", "POST", _as_dict(payload), timeout=90)
        return _as_dict(raw)

    @router.post("/ai/chat")
    def ai_chat(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/ai/chat", "POST", _as_dict(payload), timeout=180)
        return _as_dict(raw)

    @router.get("/ai/models")
    def ai_models(profile: str = Query(default="")) -> dict:
        raw = gateway.request("/api/ai/models", query={"profile": profile})
        data = _as_dict(raw)
        return {"models": data.get("models") or [], "profile": profile}

    @router.post("/ai/models/probe")
    def ai_models_probe(payload: dict = Body(default={})) -> dict:
        """用表单里尚未保存的地址/密钥直接拉模型列表。

        原引擎的 /api/ai/models 只认已保存的档案，新建模型时拿不到列表，
        所以这里直连服务商的 /models，让用户能先选模型再保存。
        """
        base_url = str(payload.get("base_url") or "").strip().rstrip("/")
        api_key = str(payload.get("api_key") or "").strip()
        if not base_url:
            return {"models": [], "error": "缺少 API 端点"}
        # 不带 User-Agent 时部分中转站（如 initapi）直接 403，前端只能退回别的档案列表，
        # 结果拉回一堆 gpt-*、没有真正能用的 deepseek-*（第 3 轮验收 M3）。
        headers = {"Accept": "application/json", "User-Agent": _USER_AGENT}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(f"{base_url}/models", headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read().decode("utf-8", "replace")
            data = json.loads(raw)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:1500]
            return {"models": [], "error": f"HTTP {exc.code}: {detail}"}
        except Exception as exc:  # 网络/解析失败都按可手输处理
            return {"models": [], "error": str(exc)}
        items = data.get("data") if isinstance(data, dict) else None
        models: list[str] = []
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    model_id = item.get("id") or item.get("name")
                    if model_id:
                        models.append(str(model_id))
        return {"models": models, "error": None if models else "服务商没有返回模型列表"}

    @router.post("/ai/tts")
    def ai_tts(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/ai/tts", "POST", _as_dict(payload), timeout=300)
        return _as_dict(raw)

    @router.get("/tts/capability")
    def tts_capability() -> dict:
        raw = gateway.request("/api/tts/capability")
        return _as_dict(raw)

    @router.post("/tts/jobs")
    def tts_job(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/tts/jobs", "POST", _as_dict(payload), timeout=600)
        return _as_dict(raw)

    @router.post("/ai/asr")
    def ai_asr(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/ai/asr", "POST", _as_dict(payload), timeout=300)
        return _as_dict(raw)

    return router
