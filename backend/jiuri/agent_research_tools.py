"""Reference analysis and web research using existing services."""
from __future__ import annotations

import json
import re

from .analysis.runner import AnalysisMode
from .analysis.schema import AnalysisError
from .events import now_iso


def run_tool(service, session_id: str, name: str, args: dict, run_id: str) -> dict:
    from .agent_session_service import SessionError

    if name == 'get_project_knowledge':
        return service._knowledge_model_context(session_id)
    if name == 'read_research_source':
        url = str(args.get('url') or '').strip()
        allowed = set()
        for row in service.db.query("SELECT payload FROM agent_session_events WHERE session_id=? "
                "AND event_type='tool_result' AND json_extract(payload,'$.tool')='research_web' "
                "AND json_extract(payload,'$.ok')=1 ORDER BY seq DESC LIMIT 100", (session_id,)):
            result = (json.loads(row['payload']).get('result') or {})
            allowed.update(item.get('url') for item in result.get('sources', []) if isinstance(item, dict))
        for row in service.db.query("SELECT text FROM agent_session_messages WHERE session_id=? AND run_id=? "
                                   "AND role='user'", (session_id, run_id)) if run_id else []:
            allowed.update(match.rstrip('。，、；）)]>') for match in re.findall(r'https?://[^\s<>"\u3000]+', row['text']))
        allowed.update(item['url'] for item in service._project_knowledge().list_sources(session_id))
        if url not in allowed:
            raise SessionError('E_RESEARCH_SOURCE_SCOPE', '请读取本会话搜索结果或当前用户提供的网页链接', 422)
        return read_and_save_source(service, session_id, url)

    if name == "research_web":
        query = str(args.get("query") or "").strip()
        if not query or len(query) > 300:
            raise SessionError("E_TOOL_ARGS", "搜索词需为 1–300 字")
        if service._model_safe_text(query) != query:
            raise SessionError("E_TOOL_ARGS", "搜索词包含密钥或本地路径，请移除后重试")
        try:
            from ddgs.ddgs import DDGS

            results = DDGS(timeout=12).text(query, max_results=5)
            sources = [{"title": str(item.get("title") or "")[:240],
                        "url": str(item.get("href") or "")[:2000],
                        "snippet": str(item.get("body") or "")[:1000]}
                       for item in results if str(item.get("href") or "").startswith(("https://", "http://"))][:5]
        except Exception as exc:
            reason = service._model_safe_text("%s: %s" % (type(exc).__name__, exc), limit=400)
            raise SessionError("E_WEB_SEARCH", "联网搜索失败：%s" % reason) from None
        if not sources:
            raise SessionError("E_WEB_SEARCH", "未找到搜索结果，请调整搜索词")
        return {"query": query, "retrieved_at": now_iso(), "sources": sources,
                "source_type": "external_search_snippets"}

    analysis = getattr(service.ctx, "analysis", None)
    if analysis is None:
        raise SessionError("E_ANALYZER_MISSING", "参考片分析服务未启用")
    try:
        if name == "analyze_reference":
            asset_id = str(args.get("reference_asset_id") or "").strip()
            assets = (service._row(session_id)["asset_manifest"] or {}).get("assets") or []
            if asset_id not in {item.get("asset_id") for item in assets}:
                raise SessionError("E_TOOL_ARGS", "请从本会话素材清单中选择参考片")
            meta = analysis.create(asset_id, mode=AnalysisMode.from_dict({"offline_only": True}),
                                   client_request_id="agent:%s:%s:%s" % (session_id, run_id, asset_id))
            return {"analysis": analysis._public(meta), "offline_only": True,
                    "next_step": "observe_reference"}

        analysis_id = str(args.get("analysis_id") or "").strip()
        rows = service.db.query(
            "SELECT payload FROM agent_session_events WHERE session_id=? "
            "AND event_type='tool_result'", (session_id,))
        events = [json.loads(row["payload"]) for row in rows]
        owned = any(event.get("tool") in ("analyze_reference", "observe_reference") and event.get("ok")
                    and ((event.get("result") or {}).get("analysis") or {}).get("analysis_id") == analysis_id
                    for event in events)
        if analysis_id and not owned and name == "observe_reference":
            meta = analysis.snapshot(analysis_id)
            reference_id = meta.get("reference_asset_id")
            owned = bool(reference_id) and any(
                event.get("tool") == "analyze_reference" and event.get("ok")
                and ((event.get("result") or {}).get("analysis") or {}).get("reference_asset_id") == reference_id
                for event in events)
        if not analysis_id or not owned:
            raise SessionError("E_ANALYSIS_SCOPE", "该分析不属于本会话", 404)
        if name == "prepare_reference_shot":
            snapshot = analysis.snapshot(analysis_id, with_result=True)
            result = snapshot.get("analysis") or {}
            if snapshot.get("state") not in ("succeeded", "partial"):
                raise SessionError("E_ANALYSIS_PENDING", "参考片拆解尚未完成")
            shot_id = str(args.get("shot_id") or "").strip()
            shot = next((item for item in result.get("shots", []) if item.get("shot_id") == shot_id), None)
            confirmation = result.get("confirmation") or {}
            if not shot or shot_id not in (confirmation.get("confirmed_shot_ids") or []):
                raise SessionError("E_SHOT_UNCONFIRMED", "请先在参考片拆解中确认本镜区间")
            from .analysis import store

            record = store.read_confirmation(analysis_id) or {}
            override = next((item for item in record.get("adopted_shots", [])
                             if item.get("shot_id") == shot_id), {})
            start = float(override.get("reference_start_seconds", shot["start"]))
            end = float(override.get("reference_end_seconds", shot["end"]))
            duration = float((result.get("source") or {}).get("duration") or 0)
            if not 0 <= start < end or (duration and end > duration + .05):
                raise SessionError("E_SHOT_RANGE", "本镜区间无效，请重新确认")
            prompt = str(args.get("prompt") or "").strip()
            if not prompt or len(prompt) > 3000 or service._model_safe_text(prompt, limit=3001) != prompt:
                raise SessionError("E_TOOL_ARGS", "提示词需为1–3000字，使用画面描述")
            return {"analysis": analysis._public({k: v for k, v in snapshot.items() if k != "analysis"}), "generation_draft": {
                "shot_id": shot_id, "reference_start_seconds": start,
                "reference_end_seconds": end, "prompt": prompt},
                "next_step": "review_video_generation", "submitted": False}
        snapshot = analysis._public(analysis.snapshot(analysis_id))
        result = {"analysis": snapshot}
        if snapshot.get("state") in ("succeeded", "partial"):
            result["reference_summary"] = analysis.digest(analysis_id)
            full = analysis.snapshot(analysis_id, with_result=True).get("analysis") or {}
            confirmed = set((full.get("confirmation") or {}).get("confirmed_shot_ids") or [])
            result["reference_shots"] = [{
                "shot_id": shot.get("shot_id"), "start": shot.get("start"), "end": shot.get("end"),
                "confirmed": shot.get("shot_id") in confirmed,
                "description": str(shot.get("description") or "")[:1000],
                "visual_evidence": shot.get("visual_evidence") or {},
                "confirmation_reasons": shot.get("confirmation_reasons") or [],
                "video_prompt": str((shot.get("replication_hint") or {}).get("video_prompt") or "")[:1500],
            } for shot in (full.get("shots") or [])[:60]]
            result["next_step"] = "open_replicate"
        return result
    except AnalysisError as exc:
        raise SessionError(exc.code, exc.message) from None


def read_and_save_source(service, session_id, url):
    from .agent_session_service import SessionError
    from .research_reader import read_article, ResearchReadError
    from .project_space_service import ProjectSpaceService

    if not isinstance(url, str) or not url.strip() or len(url) > 2000:
        raise SessionError('E_RESEARCH_URL', '请填写有效公开网页链接', 422)
    url = url.strip()
    if service._model_safe_text(url, limit=2001) != url:
        raise SessionError('E_RESEARCH_URL', '链接含有密钥或本地路径，请使用公开资料地址', 422)
    with service._lock:
        project = ProjectSpaceService(service.ctx, service)._row(session_id)
        if project.get('archived'):
            raise SessionError('E_PROJECT_ARCHIVED', '请先恢复作品后读取新来源', 409)
    try:
        article = read_article(url)
    except ResearchReadError as exc:
        raise SessionError(exc.code, exc.message, 422) from None
    source = service._project_knowledge().save_source(session_id, article)
    return source
