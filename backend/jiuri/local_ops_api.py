# -*- coding: utf-8 -*-
"""Read-only routes for the single-user local operations workspace."""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from .local_ops_service import LocalOpsService, TASK_STATES


def create_local_ops_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/ops/local", tags=["local-ops"])
    service = LocalOpsService(ctx)

    @router.get("/overview")
    def overview() -> dict:
        return service.overview()

    @router.get("/tasks")
    def tasks(state: str | None = Query(None), limit: int = Query(50, ge=1, le=200)) -> dict:
        if state is not None and state not in (*TASK_STATES, "interrupted"):
            raise HTTPException(status_code=422, detail="state 取值非法")
        return service.tasks(state=state, limit=limit)

    @router.get("/audit")
    def audit(limit: int = Query(50, ge=1, le=200)) -> dict:
        return service.audit(limit=limit)

    @router.get("/failure-taxonomy")
    def failure_taxonomy(limit: int = Query(50, ge=1, le=200)) -> dict:
        return service.failure_taxonomy(limit=limit)

    @router.post("/failure-annotations")
    def add_failure_annotation(payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        try:
            item = service.add_failure_annotation(
                category=str(body.get("category") or ""),
                target_type=str(body.get("target_type") or "agent_session"),
                target_id=str(body.get("target_id") or ""),
                summary=str(body.get("summary") or ""),
                note=str(body.get("note") or ""),
            )
        except ValueError as exc:
            raise HTTPException(422, detail={"code": "E_VALIDATION", "message": str(exc)}) from exc
        return {"annotation": item, **service.failure_taxonomy(limit=50)}

    @router.delete("/failure-annotations/{annotation_id}")
    def delete_failure_annotation(annotation_id: str) -> dict:
        deleted = service.delete_failure_annotation(annotation_id)
        return {"deleted": deleted, **service.failure_taxonomy(limit=50)}

    return router
