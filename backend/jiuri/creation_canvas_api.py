from __future__ import annotations

import re

from fastapi import APIRouter, Body, HTTPException

from .agent_session_service import SessionError
from .creation_canvas_store import MAX_REVISION, CreationCanvasStore
from .creation_flow import CreationFlowService


def _validate_request_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", value):
        raise SessionError("E_CANVAS_EXECUTION_ARGS", "画布执行请求编号无效", 422)


def create_creation_canvas_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/projects/{session_id}/canvases")
    store = CreationCanvasStore(ctx.db, ctx)
    ctx.creation_canvases = store

    def invoke(action):
        try:
            return action()
        except SessionError as exc:
            raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                                    "detail": exc.detail}) from exc

    @router.get("")
    def list_canvases(session_id: str, project_id: str):
        return {"canvases": invoke(lambda: store.list(session_id, project_id))}

    @router.post("")
    def create_initial_canvas(session_id: str, payload: dict = Body(...)):
        return invoke(lambda: store.create_initial(session_id, payload.get("canvas_id"), payload.get("project_id"),
                                                   payload.get("owner_scope"), payload.get("document")))

    @router.get("/{canvas_id}")
    def get_canvas(session_id: str, canvas_id: str, project_id: str):
        value = invoke(lambda: store.get(session_id, canvas_id, project_id))
        if value is None:
            raise HTTPException(404, detail={"code": "E_CANVAS_NOT_FOUND", "message": "画布不存在"})
        return value

    @router.get("/{canvas_id}/revisions/{revision}")
    def get_canvas_revision(session_id: str, canvas_id: str, revision: int, project_id: str):
        value = invoke(lambda: store.get_revision(session_id, canvas_id, project_id, revision))
        if value is None:
            raise HTTPException(404, detail={"code": "E_CANVAS_REVISION_NOT_FOUND", "message": "画布修订不存在"})
        return value

    @router.put("/{canvas_id}")
    def save_canvas(session_id: str, canvas_id: str, payload: dict = Body(...)):
        return invoke(lambda: store.save(session_id, canvas_id, payload.get("project_id"),
                                         payload.get("owner_scope"), payload.get("expected_revision"),
                                         payload.get("document")))

    @router.delete("/{canvas_id}")
    def delete_canvas(session_id: str, canvas_id: str, payload: dict = Body(...)):
        deleted = invoke(lambda: store.delete(session_id, canvas_id, payload.get("project_id"),
                                              payload.get("expected_revision")))
        return {"deleted": deleted}

    @router.put("/{canvas_id}/restore")
    def restore_canvas(session_id: str, canvas_id: str, payload: dict = Body(...)):
        value = invoke(lambda: store.restore(session_id, canvas_id, payload.get("project_id"),
                                             payload.get("expected_revision")))
        if value is None:
            raise HTTPException(404, detail={"code": "E_CANVAS_NOT_FOUND", "message": "画布不存在"})
        return value

    @router.post("/{canvas_id}/execute")
    def execute_canvas_node(session_id: str, canvas_id: str, payload: dict = Body(...)):
        def run():
            if set(payload) != {"project_id", "expected_revision", "node_id", "node_revision", "action",
                                "source_version", "client_request_id"}:
                raise SessionError("E_CANVAS_EXECUTION_ARGS", "画布执行参数无效", 422)
            if (type(payload["expected_revision"]) is not int or not 1 <= payload["expected_revision"] <= MAX_REVISION
                    or type(payload["node_revision"]) is not int or not 1 <= payload["node_revision"] <= MAX_REVISION
                    or not isinstance(payload["node_id"], str) or not payload["node_id"]
                    or not isinstance(payload["action"], str)
                    or not isinstance(payload["source_version"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", payload["source_version"])):
                raise SessionError("E_CANVAS_EXECUTION_ARGS", "画布执行版本或动作无效", 422)
            _validate_request_id(payload["client_request_id"])
            if payload["project_id"] != session_id:
                raise SessionError("E_CANVAS_OWNER", "作品 ID 须与所属会话一致", 409)
            return CreationFlowService(ctx.agent_sessions).continue_flow(
                session_id, payload["source_version"], payload["client_request_id"],
                canvas_binding={"canvas_id": canvas_id, "canvas_revision": payload["expected_revision"],
                                "node_id": payload["node_id"], "node_revision": payload["node_revision"],
                                "action": payload["action"]})

        return invoke(run)

    @router.get("/{canvas_id}/executions/{request_id}")
    def get_canvas_execution(session_id: str, canvas_id: str, request_id: str, project_id: str):
        def read():
            _validate_request_id(request_id)
            return CreationFlowService(ctx.agent_sessions).canvas_execution(session_id, canvas_id, project_id, request_id)

        return invoke(read)

    @router.post("/{canvas_id}/executions/{request_id}/recover")
    def recover_canvas_execution(session_id: str, canvas_id: str, request_id: str, payload: dict = Body(...)):
        def recover():
            _validate_request_id(request_id)
            if set(payload) != {"project_id"}:
                raise SessionError("E_CANVAS_EXECUTION_ARGS", "需指定原执行请求所属的作品", 422)
            return CreationFlowService(ctx.agent_sessions).canvas_execution(
                session_id, canvas_id, payload["project_id"], request_id, recover=True)

        return invoke(recover)

    return router
