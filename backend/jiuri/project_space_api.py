"""Project-space metadata and read-only summaries over existing sessions."""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from .agent_session_service import SessionError
from .project_space_service import ProjectSpaceService
from .project_copy_service import ProjectCopyService


def create_project_space_router(ctx, asset_presenter=None, task_presenter=None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/projects")
    service = ProjectSpaceService(ctx)
    copier = ProjectCopyService(ctx)

    def invoke(action):
        try:
            return action()
        except SessionError as exc:
            raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                                    "detail": exc.detail})

    @router.get("")
    def list_projects(query: str = Query("", max_length=200), archived: bool = False,
                      limit: int = Query(100, ge=1, le=200)):
        return invoke(lambda: service.list(query=query, archived=archived, limit=limit))

    @router.get("/{session_id}")
    def get_project(session_id: str):
        return invoke(lambda: service.detail(session_id))

    @router.post("/{session_id}/copy")
    def copy_project(session_id: str, payload: dict = Body(...)):
        return invoke(lambda: copier.copy(session_id, payload))

    @router.get("/{session_id}/assets/{asset_id}")
    def project_asset_media(session_id: str, asset_id: str):
        item = invoke(lambda: service.asset(session_id, asset_id))
        return asset_presenter(item) if asset_presenter else item

    @router.get("/{session_id}/tasks/{task_id}")
    def project_task(session_id: str, task_id: str):
        item = invoke(lambda: service.task(session_id, task_id))
        return task_presenter(item) if task_presenter else item

    @router.put("/{session_id}/open")
    def open_project(session_id: str, payload: dict = Body(...)):
        return invoke(lambda: service.open(session_id, payload.get("expected_revision"), payload.get("current_session_id") or ""))

    @router.put("/{session_id}/title")
    def rename_project(session_id: str, payload: dict = Body(...)):
        body = payload if isinstance(payload, dict) else {}
        return invoke(lambda: service.rename(session_id, body.get("title"), body.get("revision")))

    @router.put("/{session_id}/archive")
    def archive_project(session_id: str, payload: dict = Body(...)):
        body = payload if isinstance(payload, dict) else {}
        return invoke(lambda: service.archive(session_id, body.get("archived"), body.get("revision")))

    @router.put("/{session_id}/move")
    def move_project(session_id: str, payload: dict = Body(...)):
        body = payload if isinstance(payload, dict) else {}
        return invoke(lambda: service.move(session_id, body.get("workspace"), body.get("revision"),
                                           body.get("client_request_id")))

    @router.delete("/{session_id}")
    def delete_project(session_id: str, revision: int = Query(...), client_request_id: str = Query(...)):
        return invoke(lambda: service.delete(session_id, revision, client_request_id))

    return router
