"""编排工作流、许可与外部适配器（zcode / trae）的 v2 适配层。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query

from .legacy_api import LegacyAPIError, LegacyGateway


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def create_orchestrator_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    gateway = LegacyGateway(ctx)

    # ---------------- 编排 ----------------
    @router.get("/orchestrator/tools")
    def tools() -> dict:
        raw = gateway.request("/api/orchestrator/tools")
        data = _as_dict(raw)
        return {"tools": data.get("tools") or data}

    @router.post("/orchestrator/workflows")
    def workflow_create(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/orchestrator/workflows", "POST", _as_dict(payload), timeout=180)
        return _as_dict(raw)

    @router.get("/orchestrator/workflows")
    def workflow_list(limit: int = Query(default=100, ge=1, le=500)) -> dict:
        raw = gateway.request("/api/orchestrator/workflows")
        data = _as_dict(raw)
        items = data.get("workflows") or []
        return {"workflows": items[:limit], "total": len(items)}

    @router.get("/orchestrator/workflows/{workflow_id}")
    def workflow_get(workflow_id: str) -> dict:
        raw = gateway.request(f"/api/orchestrator/workflows/{workflow_id}")
        data = _as_dict(raw)
        return data.get("workflow") or data

    @router.post("/orchestrator/workflows/{workflow_id}/approve")
    def workflow_approve(workflow_id: str, payload: dict = Body(default={})) -> dict:
        raw = gateway.request(f"/api/orchestrator/workflows/{workflow_id}/approve", "POST",
                              _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    @router.post("/orchestrator/workflows/{workflow_id}/run")
    def workflow_run(workflow_id: str, payload: dict = Body(default={})) -> dict:
        raw = gateway.request(f"/api/orchestrator/workflows/{workflow_id}/run", "POST",
                              _as_dict(payload), timeout=300)
        return _as_dict(raw)

    @router.post("/orchestrator/workflows/{workflow_id}/cancel")
    def workflow_cancel(workflow_id: str, payload: dict = Body(default={})) -> dict:
        raw = gateway.request(f"/api/orchestrator/workflows/{workflow_id}/cancel", "POST",
                              _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    @router.post("/orchestrator/agent-workflow")
    def agent_workflow(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/orchestrator/agent-workflow", "POST", _as_dict(payload),
                              timeout=300)
        return _as_dict(raw)

    # ---------------- 许可 ----------------
    @router.get("/license/status")
    def license_status() -> dict:
        return _as_dict(gateway.request("/api/license/status"))

    @router.post("/license/activate")
    def license_activate(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/license/activate", "POST", _as_dict(payload), timeout=120)
        return _as_dict(raw)

    @router.post("/license/offline")
    def license_offline(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/license/offline", "POST", _as_dict(payload), timeout=120)
        return _as_dict(raw)

    @router.post("/license/renew")
    def license_renew(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/license/renew", "POST", _as_dict(payload), timeout=120)
        return _as_dict(raw)

    # ---------------- 外部适配器 ----------------
    @router.get("/adapters/{name}/health")
    def adapter_health(name: str) -> dict:
        if name not in ("zcode", "trae"):
            raise LegacyAPIError(404, f"未知适配器: {name}")
        return _as_dict(gateway.request(f"/api/{name}/health"))

    @router.post("/adapters/{name}/request")
    def adapter_request(name: str, payload: dict = Body(default={})) -> dict:
        if name not in ("zcode", "trae"):
            raise LegacyAPIError(404, f"未知适配器: {name}")
        raw = gateway.request(f"/api/{name}/request", "POST", _as_dict(payload), timeout=300)
        return _as_dict(raw)

    return router
