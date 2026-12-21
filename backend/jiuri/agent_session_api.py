# -*- coding: utf-8 -*-
"""透明对话 Agent 的会话 HTTP/SSE 接口（薄层：只做校验、幂等、事件流）。

路由（全部挂 Bearer 鉴权中间件下）：

    POST   /api/v1/agent/sessions                       建会话（带 workspace/任务绑定）
    GET    /api/v1/agent/sessions                       最近会话列表
    GET    /api/v1/agent/sessions/{sid}                 会话快照（含方案/待确认/清单）
    POST   /api/v1/agent/sessions/{sid}/messages        发消息 → 返回 run_id
    GET    /api/v1/agent/sessions/{sid}/messages        消息历史
    GET    /api/v1/agent/sessions/{sid}/events          事件回放（JSON，after_seq）
    GET    /api/v1/agent/sessions/{sid}/events/stream   SSE：先回放再续流
    POST   /api/v1/agent/sessions/{sid}/tools/{name}    直接调工具（右侧面板用）
    POST   /api/v1/agent/sessions/{sid}/confirmations/{cid}
    POST   /api/v1/agent/sessions/{sid}/cancel
    GET    /api/v1/agent/sessions/{sid}/plans           方案版本历史
    GET    /api/v1/agent/contract                      参数白名单/工具目录（自描述）

约定：错误统一 `{"detail": {"code","message","detail"}}`，code 稳定给前端分支。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from . import redaction
from .agent_session_service import (AgentSessionService, SessionError,
                                    describe_session_contract, now_iso)



def _fail(exc: SessionError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                             "detail": exc.detail})


def create_agent_session_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/agent")
    service = AgentSessionService(ctx)
    ctx.agent_sessions = service          # 让其它路由/诊断能取到同一实例

    from .skill_service import SkillError, SkillService
    skills = SkillService(ctx.db)

    def skill_action(action, *args):
        try:
            return action(*args)
        except SkillError as exc:
            raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc

    @router.get('/skills')
    def list_skills():
        return skill_action(skills.list)

    @router.post('/skills')
    def create_skill(payload: dict = Body(...)):
        return skill_action(skills.save, payload)

    @router.get('/skills/{skill_id}/versions/{revision}')
    def read_skill_version(skill_id: str, revision: int):
        return skill_action(skills.read, skill_id, revision)

    @router.post('/skills/{skill_id}/versions')
    def save_skill_version(skill_id: str, payload: dict = Body(...)):
        return skill_action(skills.save, payload, skill_id)

    @router.put('/skills/{skill_id}/state')
    def update_skill_state(skill_id: str, payload: dict = Body(...)):
        return skill_action(skills.set_state, skill_id, payload)

    @router.get('/sessions/{session_id}/skills/runs')
    def list_skill_runs(session_id: str):
        try:
            service.get_session(session_id)
            return {'runs': skills.list_runs(session_id)}
        except SkillError as exc:
            raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc
        except SessionError as exc:
            raise _fail(exc)

    @router.get("/contract")
    def agent_contract() -> dict:
        return {"ok": True, "contract": describe_session_contract()}

    @router.post("/sessions")
    def create_session(payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        try:
            session = service.create_session(
                body.get("workspace") or "agent",
                material_root=str(body.get("material_root") or ""),
                output_dir=str(body.get("output_dir") or ""),
                task_binding=body.get("task_binding"))
        except SessionError as exc:
            raise _fail(exc)
        return {"ok": True, **session}

    @router.get("/sessions")
    def list_sessions(limit: int = Query(50, ge=1, le=200)) -> dict:
        items = service.list_sessions(limit)
        return {"sessions": items, "count": len(items)}

    @router.get("/selection/{workspace}")
    def get_selection(workspace: str) -> dict:
        try:
            return service.selected_session(workspace)
        except SessionError as exc:
            raise _fail(exc)

    @router.put("/selection/{workspace}")
    def put_selection(workspace: str, payload: dict = Body(...)) -> dict:
        try:
            return {"ok": True, **service.select_session(
                workspace, payload.get("session_id"), payload.get("expected_revision"))}
        except SessionError as exc:
            raise _fail(exc)

    @router.post("/selection/{workspace}/clear")
    def clear_selection(workspace: str, payload: dict = Body(...)) -> dict:
        try:
            return {"ok": True, **service.clear_selected_session(
                workspace, payload.get("expected_revision"))}
        except SessionError as exc:
            raise _fail(exc)

    @router.get("/sessions/{session_id}")
    def get_session(session_id: str) -> dict:
        try:
            return {"ok": True, **service.get_session(session_id)}
        except SessionError as exc:
            raise _fail(exc)

    @router.get("/sessions/{session_id}/messages")
    def get_messages(session_id: str, limit: int = Query(200, ge=1, le=500)) -> dict:
        try:
            service.get_session(session_id)
            items = service.messages(session_id, limit)
        except SessionError as exc:
            raise _fail(exc)
        return {"messages": items, "count": len(items)}

    @router.get('/sessions/{session_id}/creation')
    def creation_project(session_id: str):
        from .creation_flow import CreationFlowService
        try:
            return {'brief': service._creation_briefs().get(session_id),
                    'flow': CreationFlowService(service).snapshot(session_id)}
        except SessionError as exc:
            raise _fail(exc)

    @router.get('/sessions/{session_id}/sentences')
    def sentence_documents(session_id: str):
        from .sentence_edit import SentenceEditService
        try:
            return SentenceEditService(service).snapshot(session_id)
        except SessionError as exc:
            raise _fail(exc)

    @router.put('/sessions/{session_id}/sentences/{asset_id}')
    def save_sentence_document(session_id: str, asset_id: str, payload: dict = Body(...)):
        from .sentence_edit import SentenceEditService
        try:
            return SentenceEditService(service).save(session_id, asset_id, payload)
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/sentences/plan')
    def sentence_plan(session_id: str, payload: dict = Body(...)):
        from .sentence_edit import SentenceEditService
        try:
            return SentenceEditService(service).plan(session_id, payload)
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/sentences/import-subtitle')
    def import_sentence_subtitle(session_id: str, payload: dict = Body(...)):
        from .sentence_edit import SentenceEditService
        try:
            return SentenceEditService(service).import_subtitle(session_id, payload)
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/output-derivation/prepare')
    def prepare_output_derivation(session_id: str, payload: dict = Body(...)):
        from .output_derivation import prepare_output_derivation as prepare
        try:
            if set(payload) != {'parent_task_id', 'output_index'}:
                raise SessionError('E_OUTPUT_DERIVATION_INPUT', '派生准备参数无效', 422)
            result = prepare(service, session_id, payload['parent_task_id'], payload['output_index'])
            return {**result, 'source_version': json.dumps(result['source_version'], ensure_ascii=False, separators=(',', ':'))}
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/output-derivation/plan')
    def derive_output_plan(session_id: str, payload: dict = Body(...)):
        from .output_derivation import derive_output_plan as derive
        try:
            source_version = payload.get('source_version')
            if not isinstance(source_version, str) or len(source_version.encode('utf-8')) > 131072:
                raise SessionError('E_OUTPUT_DERIVATION_INPUT', '派生来源版本无效，请重新核验', 422)
            try:
                source_version = json.loads(source_version)
            except (ValueError, TypeError, RecursionError):
                raise SessionError('E_OUTPUT_DERIVATION_INPUT', '派生来源版本无效，请重新核验', 422) from None
            return derive(service, session_id, {**payload, 'source_version': source_version})
        except SessionError as exc:
            raise _fail(exc)

    @router.get('/sessions/{session_id}/knowledge')
    def project_knowledge(session_id: str, revision: int | None = Query(default=None, ge=0)):
        try:
            knowledge = service._project_knowledge()
            return {'document': knowledge.get(session_id, revision), 'sources': knowledge.list_sources(session_id)}
        except SessionError as exc:
            raise _fail(exc)

    @router.get('/sessions/{session_id}/knowledge/sources/{source_id}')
    def project_source(session_id: str, source_id: str):
        try:
            return service._project_knowledge().get_source(session_id, source_id)
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/knowledge/read')
    def read_project_source(session_id: str, payload: dict = Body(...)):
        from .agent_research_tools import read_and_save_source
        try:
            if set(payload) != {'url'}:
                raise SessionError('E_KNOWLEDGE_ARGS', '来源读取参数无效', 422)
            return read_and_save_source(service, session_id, payload['url'])
        except SessionError as exc:
            raise _fail(exc)

    @router.put('/sessions/{session_id}/knowledge')
    def save_project_knowledge(session_id: str, payload: dict = Body(...)):
        try:
            if set(payload) != {'content', 'base_revision', 'client_request_id'}:
                raise SessionError('E_KNOWLEDGE_ARGS', '项目知识参数无效', 422)
            return service._project_knowledge().save(session_id, payload['content'], payload['base_revision'],
                                                     payload['client_request_id'])
        except SessionError as exc:
            raise _fail(exc)

    @router.get('/sessions/{session_id}/specialists')
    def specialist_runs(session_id: str):
        try:
            runs = service._specialists().list(session_id, 10)
            return {'runs': runs, 'count': len(runs)}
        except SessionError as exc:
            raise _fail(exc)

    @router.get('/sessions/{session_id}/specialists/{subtask_id}')
    def specialist_run(session_id: str, subtask_id: str):
        try:
            return service._specialists().get(session_id, subtask_id)
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/specialists')
    def run_specialists(session_id: str, payload: dict = Body(...)):
        try:
            result = service._specialists().run(session_id, payload)
            return {'ok': not result['all_failed'], **result}
        except SessionError as exc:
            raise _fail(exc)

    @router.put('/sessions/{session_id}/creation/brief')
    def save_creation_brief(session_id: str, payload: dict = Body(...)):
        try:
            if set(payload) - {'content', 'base_revision', 'client_request_id'}:
                raise SessionError('E_CREATION_ARGS', '创作档案参数无效', 422)
            return service._creation_briefs().save(session_id, payload.get('content'),
                payload.get('base_revision'), payload.get('client_request_id'))
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/creation/continue')
    def continue_creation(session_id: str, payload: dict = Body(...)):
        from .creation_flow import CreationFlowService
        try:
            if set(payload) - {'source_version', 'client_request_id'}:
                raise SessionError('E_CREATION_ARGS', '续做参数无效', 422)
            return CreationFlowService(service).continue_flow(session_id,
                payload.get('source_version'), payload.get('client_request_id'))
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/creation/reference-plan')
    def reference_creation_plan(session_id: str, payload: dict = Body(...)):
        from .creation_reference_plan import CreationReferencePlanService
        try:
            return CreationReferencePlanService(service).prepare(session_id, payload)
        except SessionError as exc:
            raise _fail(exc)

    @router.post('/sessions/{session_id}/creation/advance')
    def advance_creation(session_id: str, payload: dict = Body(...)):
        from .creation_flow import CreationFlowService
        try:
            if set(payload) - {'source_version', 'client_request_id'}:
                raise SessionError('E_CREATION_ARGS', '连续推进参数无效', 422)
            return CreationFlowService(service).advance_to_checkpoint(session_id,
                payload.get('source_version'), payload.get('client_request_id'))
        except SessionError as exc:
            raise _fail(exc)

    @router.post("/sessions/{session_id}/messages")
    def post_message(session_id: str, payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        text = str(body.get("text") or "").strip()
        try:
            response = service.submit_message(
                session_id, text, str(body.get("client_message_id") or ""))
        except SessionError as exc:
            raise _fail(exc)
        return {"ok": True, **response}

    @router.get("/sessions/{session_id}/events")
    def get_events(session_id: str, after_seq: int = Query(0, ge=0),
                   limit: int = Query(500, ge=1, le=1000)) -> dict:
        try:
            service.get_session(session_id)
            events = service.events(session_id, after_seq, limit)
        except SessionError as exc:
            raise _fail(exc)
        return {"events": events, "count": len(events),
                "latest_seq": service.latest_seq(session_id)}

    @router.get("/sessions/{session_id}/events/stream")
    async def stream_events(request: Request, session_id: str,
                            after_seq: int = Query(0, ge=0)):
        """先回放已落库事件，再按 seq 增量推送；没有运行中的轮次、没有在等结果的任务、
        事件也读完了才收流（P1-7：run_finished 之后出片结果还会来）。

        事件的**唯一**权威序列在 sqlite；这里不额外开一套内存总线，
        因此进程重启后客户端带 after_seq 重连依然不会丢事件。
        """
        try:
            service.get_session(session_id)
        except SessionError as exc:
            raise _fail(exc)

        def sse(event: dict) -> str:
            return "id: %s\ndata: %s\n\n" % (
                event["seq"], json.dumps(event, ensure_ascii=False))

        async def generator():
            last = after_seq
            try:
                while True:
                    if await request.is_disconnected():
                        return
                    batch = await asyncio.to_thread(service.events, session_id, last, 200)
                    if batch:
                        # 终态事件（run_finished）不再立刻收流（P1-7）：这一轮结束时出片/预览
                        # 任务可能还在跑，结果事件之后才会来。收不收流统一交给下面的空闲判断。
                        for event in batch:
                            yield sse(event)
                            last = event["seq"]
                        continue
                    snapshot = await asyncio.to_thread(service.get_session, session_id)
                    if (snapshot.get("session", {}).get("state") not in ("running",)
                            and not snapshot.get("watching_tasks")):
                        if last >= snapshot.get("events_seq", 0):
                            # 没有运行中的轮次、没有在等的任务、事件已读完：收流
                            return
                    await asyncio.sleep(0.5)
                    yield ": keep-alive %s\n\n" % now_iso()
            finally:
                return

        return StreamingResponse(generator(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store",
                                          "X-Accel-Buffering": "no",
                                          "Connection": "keep-alive"})

    @router.post("/sessions/{session_id}/tools/{tool}")
    def call_tool(session_id: str, tool: str, payload: dict = Body(default={})) -> dict:
        """右侧工作台直接改方案/校验/观察都走这里：与对话里是同一批已声明工具。"""
        body = payload if isinstance(payload, dict) else {}
        args: Any = body.get("args") if "args" in body else {
            k: v for k, v in body.items() if k != "args"}
        try:
            result = service.call_tool(session_id, tool, args if isinstance(args, dict) else {}, origin="ui")
        except SessionError as exc:
            raise _fail(exc)
        except Exception as exc:  # noqa: BLE001 - 工具层未知异常也要结构化回前端
            # 异常原文可能带上游返回的凭据：出口这里也过一遍脱敏，不只依赖落库前那一层。
            detail_text = redaction.redact_text("%s: %s" % (type(exc).__name__, exc))
            raise HTTPException(500, detail={"code": "E_TOOL_INTERNAL",
                                             "message": detail_text,
                                             "detail": ""})
        status = 200 if result["ok"] else 422
        if status != 200:
            raise HTTPException(status, detail={"code": (result.get("result") or {}).get("code")
                                                or "E_TOOL_FAILED",
                                                "message": (result.get("result") or {}).get("message")
                                                or "工具执行失败",
                                                "detail": ""})
        return {"ok": True, **result}

    @router.post("/sessions/{session_id}/confirmations/{confirmation_id}")
    def decide_confirmation(session_id: str, confirmation_id: str,
                            payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        try:
            result = service.confirm(session_id, confirmation_id,
                                     str(body.get("decision") or ""),
                                     str(body.get("digest") or ""), origin="ui",
                                     cost_confirmed=body.get("cost_confirmed") is True)
        except SessionError as exc:
            raise _fail(exc)
        return result

    @router.get("/sessions/{session_id}/story-generations/{generation_id}/outputs/{index}/media")
    def story_generation_media(session_id: str, generation_id: str, index: int, request: Request):
        from .api import _file_range_response
        from .engine.ffmpeg import VIDEO_EXTS
        from .story_generation import IMAGE_EXTS, _image_info
        try:
            path = service._story_generations().media(session_id, generation_id, index)
        except SessionError as exc:
            raise _fail(exc)
        import mimetypes
        media_type = mimetypes.guess_type(path.name)[0] or "video/mp4"
        if path.suffix.lower() in IMAGE_EXTS:
            media_type = _image_info(path)['mime_type']
        elif path.suffix.lower() not in VIDEO_EXTS:
            raise HTTPException(415, detail={"code": "E_STORY_GENERATION_OUTPUT_SCOPE",
                                             "message": "生成产物格式不支持", "detail": ""})
        return _file_range_response(path, request, media_type)

    @router.get("/sessions/{session_id}/speech-generations/{generation_id}/outputs/{index}/media")
    def speech_generation_media(session_id: str, generation_id: str, index: int, request: Request):
        from .api import _file_range_response
        try:
            path, media_type = service._speech_generations().media(session_id, generation_id, index)
        except SessionError as exc:
            raise _fail(exc)
        return _file_range_response(path, request, media_type)

    @router.post("/sessions/{session_id}/cancel")
    def cancel_session(session_id: str, payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        try:
            service.get_session(session_id)
            return {"ok": True, **service.cancel(session_id,
                                                 str(body.get("task_id") or ""))}
        except SessionError as exc:
            raise _fail(exc)

    @router.get("/sessions/{session_id}/plans")
    def plan_history(session_id: str, limit: int = Query(50, ge=1, le=200)) -> dict:
        try:
            service.get_session(session_id)
            items = service.plan_history(session_id, limit)
        except SessionError as exc:
            raise _fail(exc)
        return {"plans": items, "count": len(items)}

    @router.get("/sessions/{session_id}/plans/{revision}")
    def plan_at(session_id: str, revision: int) -> dict:
        try:
            plan = service.plan_at(session_id, revision)
        except SessionError as exc:
            raise _fail(exc)
        if plan is None:
            raise HTTPException(404, detail={"code": "E_PLAN_REVISION",
                                            "message": "该版本方案不存在", "detail": ""})
        return {"ok": True, "plan": plan}

    return router
