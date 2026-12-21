from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from .agent_session_service import SessionError
from .creation_canvas_run_service import CreationCanvasRunService


def create_creation_canvas_run_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/projects/{session_id}/canvases/{canvas_id}/runs")
    service = CreationCanvasRunService(ctx)

    def invoke(action):
        try:
            return action()
        except SessionError as exc:
            raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                                    "detail": exc.detail}) from exc

    @router.get("")
    def projection(session_id: str, canvas_id: str, project_id: str = Query(...)):
        return invoke(lambda: service.projection(session_id, canvas_id, project_id))

    @router.post("/prepare")
    def prepare(session_id: str, canvas_id: str, payload: dict = Body(...)):
        return invoke(lambda: service.prepare(session_id, canvas_id, payload))

    @router.post("/execute")
    def execute(session_id: str, canvas_id: str, payload: dict = Body(...)):
        return invoke(lambda: service.execute(session_id, canvas_id, payload))

    @router.post("/{run_id}/cancel")
    def cancel(session_id: str, canvas_id: str, run_id: str):
        return invoke(lambda: service.cancel(session_id, canvas_id, run_id))

    @router.get("/{run_id}/recover")
    def recover(session_id: str, canvas_id: str, run_id: str):
        return invoke(lambda: service.recover(session_id, canvas_id, run_id))

    return router
