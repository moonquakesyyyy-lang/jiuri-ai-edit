# -*- coding: utf-8 -*-
"""按会话/轮次列出可证明归属的变更，并显式撤销。

变更来源只有一类：已经落库的会话事件。客户端提交的版本号、变更编号都不能
单独作为撤销依据。归属规则：

* 事件自带目标 run_id，直接归该轮；
* 事件 run_id 为空（现有 plan_proposed/plan_diff），必须由该轮
  tool_started -> tool_result 区间包住，且 tool_result 里的修订号与事件一致。

撤销只追加新修订，不删除历史，不改 tasks、媒体资产和确认记录。
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from copy import deepcopy
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from .agent_session_service import (AgentSessionService, SessionError, _digest,
                                    _dumps, _loads, now_iso)

RUN_ID_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{1,128}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

PLAN_TOOLS = ("propose_plan", "apply_plan_patch", "edit_shots",
              "prepare_story_edit_plan", "prepare_precut_plan")
STORY_TOOLS = ("prepare_story_draft", "update_story_draft")
SPEECH_TOOLS = ("prepare_speech_draft", "update_speech_draft")

EVENT_KINDS = {
    "plan_proposed": "plan",
    "plan_diff": "plan",
    "story_draft_updated": "story_draft",
    "speech_draft_updated": "speech_draft",
}

TARGET_LABELS = {
    "plan": "方案",
    "story_draft": "故事草稿",
    "speech_draft": "口播文稿",
}


def _fail(exc: SessionError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                             "detail": exc.detail})


def _change_id(session_id: str, run_id: str, kind: str, revision: int) -> str:
    raw = "%s|%s|%s|%d" % (session_id, run_id, kind, revision)
    return "chg_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _revision(value: Any) -> int | None:
    return value if type(value) is int and value >= 1 else None


def _plan_revision_from_result(result: Any) -> int | None:
    if not isinstance(result, dict):
        return None
    plan = result.get("plan")
    return _revision(plan.get("revision")) if isinstance(plan, dict) else None


def _story_revision_from_result(result: Any) -> int | None:
    if not isinstance(result, dict):
        return None
    draft = result.get("story_draft")
    return _revision(draft.get("revision")) if isinstance(draft, dict) else None


def _speech_revision_from_result(result: Any) -> int | None:
    if not isinstance(result, dict):
        return None
    draft = result.get("speech_draft")
    return _revision(draft.get("revision")) if isinstance(draft, dict) else None


class AgentRunChangesService:
    def __init__(self, ctx, sessions: AgentSessionService | None = None):
        self.ctx = ctx
        self.sessions = sessions or getattr(ctx, "agent_sessions", None) or AgentSessionService(ctx)
        self.db = self.sessions.db

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def _events(self, session_id: str) -> list[dict]:
        rows = self.db.query(
            "SELECT seq,run_id,event_type,payload,ts FROM agent_session_events"
            " WHERE session_id=? ORDER BY seq ASC", (session_id,))
        return [{"seq": int(row["seq"]), "run_id": row["run_id"] or "",
                 "type": row["event_type"], "payload": _loads(row["payload"], {}),
                 "ts": row["ts"]} for row in rows]

    def _spans(self, events: list[dict], run_id: str) -> list[dict]:
        starts: dict[str, dict] = {}
        spans: list[dict] = []
        for event in events:
            if event["run_id"] != run_id:
                continue
            payload = event["payload"]
            call_id = str(payload.get("tool_call_id") or "")
            if event["type"] == "tool_started" and call_id:
                starts[call_id] = event
            elif event["type"] == "tool_result":
                started = starts.get(call_id)
                if started is None:
                    continue
                spans.append({"started": started, "result": event,
                              "tool": str(payload.get("tool") or
                                          started["payload"].get("tool") or ""),
                              "tool_call_id": call_id})
        return spans

    def _span_for(self, spans: list[dict], seq: int, tools: tuple[str, ...],
                  extractor, revision: int) -> dict | None:
        matches = []
        for span in spans:
            if span["tool"] not in tools:
                continue
            if not (span["started"]["seq"] < seq < span["result"]["seq"]):
                continue
            payload = span["result"]["payload"]
            if payload.get("ok") is False:
                continue
            if extractor(payload.get("result")) == revision:
                matches.append(span)
        return matches[0] if len(matches) == 1 else None

    def _archived(self, session_id: str) -> bool:
        row = self.db.query_one(
            "SELECT archived FROM project_space_index WHERE session_id=?", (session_id,))
        return bool(int((row or {})["archived"] or 0)) if row else False

    def _busy(self, session_id: str) -> bool:
        from .project_space_service import ProjectSpaceService
        return ProjectSpaceService(self.ctx, self.sessions)._busy(self.sessions._row(session_id))

    def _blocked_state(self, session_id: str) -> tuple[str, str]:
        if self._archived(session_id):
            return "E_PROJECT_ARCHIVED", "作品已归档，恢复后才能撤销"
        if self._busy(session_id):
            return "E_PROJECT_BUSY", "当前作品有任务或确认待处理，完成后再撤销"
        return "", ""

    def _plan_at(self, session_id: str, revision: int) -> dict | None:
        return self.sessions.plan_at(session_id, revision) if revision >= 1 else None

    def _story_row(self, session_id: str, revision: int) -> dict | None:
        row = self.db.query_one(
            "SELECT story_id,revision,document_json,client_request_id,created_at"
            " FROM agent_session_story_revisions WHERE session_id=? AND revision=?",
            (session_id, revision))
        return dict(row) if row else None

    def _speech_row(self, session_id: str, revision: int) -> dict | None:
        row = self.db.query_one(
            "SELECT speech_id,revision,document_json,client_request_id,created_at"
            " FROM agent_session_speech_revisions WHERE session_id=? AND revision=?",
            (session_id, revision))
        return dict(row) if row else None

    def _head(self, table: str, session_id: str) -> dict | None:
        return self.db.query_one(
            "SELECT current_revision FROM %s WHERE session_id=?" % table, (session_id,))

    def _plan_change(self, session_id: str, run_id: str, event: dict, span: dict | None,
                     blocked: tuple[str, str]) -> dict | None:
        payload = event["payload"]
        after_rev = _revision(payload.get("plan_revision"))
        if after_rev is None:
            return None
        after = self._plan_at(session_id, after_rev)
        before_rev = payload.get("base_plan_revision")
        if type(before_rev) is not int:
            before_rev = after_rev - 1
        before = self._plan_at(session_id, before_rev)
        current_rev = int(self.sessions._row(session_id)["plan_revision"] or 0)
        code, reason = "", ""
        if after is None or after.get("revision") != after_rev:
            code, reason = "E_RUN_CHANGE_MISSING", "事件指向的方案版本不存在"
        elif before is None or before_rev != after_rev - 1:
            code, reason = "E_RUN_CHANGE_NO_BASE", "首个方案没有可回退版本"
        elif current_rev != after_rev:
            code, reason = "E_RUN_CHANGE_SUPERSEDED", "该变更之后已有新方案，请先撤销更晚的变更"
        elif blocked[0]:
            code, reason = blocked
        return {
            "change_id": _change_id(session_id, run_id, "plan", after_rev),
            "kind": "plan",
            "label": "方案 v%d → v%d" % (before_rev, after_rev),
            "before_revision": before_rev,
            "after_revision": after_rev,
            "current_revision": current_rev,
            "reversible": not code,
            "undo_blocked_code": code,
            "undo_blocked_reason": reason,
            "summary": {
                "mode": (after or {}).get("mode"),
                "shot_count": len((after or {}).get("shots") or []),
                "before_shot_count": len((before or {}).get("shots") or []),
                "options_changed": [
                    key for key in sorted(set(((before or {}).get("options") or {})) |
                                          set(((after or {}).get("options") or {})))
                    if ((before or {}).get("options") or {}).get(key) !=
                    ((after or {}).get("options") or {}).get(key)
                ],
            },
            "evidence": {
                "event_seq": event["seq"],
                "event_type": event["type"],
                "run_id": run_id,
                "tool_call_id": (span or {}).get("tool_call_id", ""),
                "tool": (span or {}).get("tool", ""),
            },
        }

    def _document_change(self, session_id: str, run_id: str, event: dict,
                         kind: str, span: dict | None, blocked: tuple[str, str]) -> dict | None:
        payload = event["payload"]
        after_rev = _revision(payload.get("revision"))
        if after_rev is None:
            return None
        before_rev = after_rev - 1
        table = "agent_session_story_heads" if kind == "story_draft" else "agent_session_speech_heads"
        row_reader = self._story_row if kind == "story_draft" else self._speech_row
        after = row_reader(session_id, after_rev)
        before = row_reader(session_id, before_rev) if before_rev >= 1 else None
        head = self._head(table, session_id)
        current_rev = int(head["current_revision"]) if head else 0
        code, reason = "", ""
        if after is None:
            code, reason = "E_RUN_CHANGE_MISSING", "事件指向的修订不存在"
        elif before is None or before_rev < 1:
            code, reason = "E_RUN_CHANGE_NO_BASE", "首个修订没有可回退版本"
        elif _dumps(_loads(after["document_json"], {})) == _dumps(_loads(before["document_json"], {})):
            code, reason = "E_RUN_CHANGE_NOOP", "该修订与前一版内容相同"
        elif current_rev != after_rev:
            code, reason = "E_RUN_CHANGE_SUPERSEDED", "该变更之后已有新修订，请先撤销更晚的变更"
        elif blocked[0]:
            code, reason = blocked
        before_content = _loads(before["document_json"], {}) if before else {}
        after_content = _loads(after["document_json"], {}) if after else {}
        if kind == "story_draft":
            summary = {
                "title": after_content.get("title") or "",
                "episode_count": len(after_content.get("episodes") or []),
                "shot_count": len(after_content.get("shots") or []),
                "changed_fields": [
                    key for key in sorted(set(before_content) | set(after_content))
                    if before_content.get(key) != after_content.get(key)
                    and key != "schema_version"
                ],
            }
        else:
            summary = {
                "title": after_content.get("title") or "",
                "segment_count": len(after_content.get("segments") or []),
                "changed_fields": [
                    key for key in sorted(set(before_content) | set(after_content))
                    if before_content.get(key) != after_content.get(key)
                    and key != "schema_version"
                ],
            }
        return {
            "change_id": _change_id(session_id, run_id, kind, after_rev),
            "kind": kind,
            "label": "%s v%d → v%d" % (TARGET_LABELS[kind], before_rev, after_rev),
            "before_revision": before_rev,
            "after_revision": after_rev,
            "current_revision": current_rev,
            "reversible": not code,
            "undo_blocked_code": code,
            "undo_blocked_reason": reason,
            "summary": summary,
            "evidence": {
                "event_seq": event["seq"],
                "event_type": event["type"],
                "run_id": run_id,
                "tool_call_id": (span or {}).get("tool_call_id", ""),
                "tool": (span or {}).get("tool", ""),
            },
        }

    def _collect(self, session_id: str, run_id: str) -> list[dict]:
        events = self._events(session_id)
        spans = self._spans(events, run_id)
        blocked = self._blocked_state(session_id)
        out: list[dict] = []
        seen: set[tuple[str, int]] = set()
        for event in events:
            kind = EVENT_KINDS.get(event["type"])
            if not kind:
                continue
            if event["run_id"] and event["run_id"] != run_id:
                continue
            payload = event["payload"]
            revision = _revision(payload.get("plan_revision" if kind == "plan" else "revision"))
            if revision is None:
                continue
            if kind == "plan":
                span = self._span_for(spans, event["seq"], PLAN_TOOLS,
                                      _plan_revision_from_result, revision)
            elif kind == "story_draft":
                span = self._span_for(spans, event["seq"], STORY_TOOLS,
                                      _story_revision_from_result, revision)
            else:
                span = self._span_for(spans, event["seq"], SPEECH_TOOLS,
                                      _speech_revision_from_result, revision)
            if span is None and not event["run_id"]:
                continue
            key = (kind, revision)
            if key in seen:
                continue
            seen.add(key)
            if kind == "plan":
                change = self._plan_change(session_id, run_id, event, span, blocked)
            else:
                change = self._document_change(session_id, run_id, event, kind, span, blocked)
            if change:
                out.append(change)
        return out

    def list_changes(self, session_id: str, run_id: str) -> dict:
        sid = self._session_id(session_id)
        rid = self._run_id(run_id)
        with self.sessions._lock:
            events = self._events(sid)
            if not any(event["run_id"] == rid for event in events):
                raise SessionError("E_RUN_NOT_FOUND", "本轮不存在或不属于当前会话", 404)
            changes = self._collect(sid, rid)
            row = self.sessions._row(sid)
            story_head = self._head("agent_session_story_heads", sid)
            speech_head = self._head("agent_session_speech_heads", sid)
            return {
                "ok": True,
                "session_id": sid,
                "run_id": rid,
                "target_revisions": {
                    "plan": int(row["plan_revision"] or 0),
                    "story_draft": int(story_head["current_revision"]) if story_head else 0,
                    "speech_draft": int(speech_head["current_revision"]) if speech_head else 0,
                },
                "changes": changes,
                "undoable_count": sum(1 for change in changes if change["reversible"]),
            }

    # ------------------------------------------------------------------
    # 撤销
    # ------------------------------------------------------------------
    def _session_id(self, value: Any) -> str:
        session_id = str(value or "").strip()
        if not re.fullmatch(r"sess_[0-9a-f]{14}", session_id):
            raise SessionError("E_SESSION_ID", "会话 ID 无效", 400)
        self.sessions._row(session_id)
        return session_id

    def _run_id(self, value: Any) -> str:
        run_id = str(value or "").strip()
        if not RUN_ID_RE.fullmatch(run_id):
            raise SessionError("E_RUN_ID", "轮次 ID 无效", 400)
        return run_id

    def _request_id(self, value: Any) -> str:
        request_id = str(value or "").strip()
        if not REQUEST_ID_RE.fullmatch(request_id):
            raise SessionError("E_UNDO_REQUEST_ID", "请提供 1 到 128 位撤销请求编号", 422)
        return request_id

    def _idempotency(self, session_id: str, key: str, digest: str) -> dict | None:
        row = self.db.query_one(
            "SELECT body_digest,result FROM agent_session_idempotency"
            " WHERE session_id=? AND key=?", (session_id, key))
        if row is None:
            return None
        if row["body_digest"] != digest:
            raise SessionError("E_IDEMPOTENCY_CONFLICT",
                               "同一撤销请求编号提交了不同内容", 409)
        return {**_loads(row["result"], {}), "duplicate": True}

    def _remember(self, session_id: str, key: str, digest: str, result: dict) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO agent_session_idempotency"
            "(session_id,key,body_digest,result,created_at) VALUES(?,?,?,?,?)",
            (session_id, key, digest, _dumps(result), now_iso()))

    def _undo_plan(self, session_id: str, run_id: str, change: dict) -> dict:
        after_rev = change["after_revision"]
        before_rev = change["before_revision"]
        row = self.sessions._row(session_id)
        if int(row["plan_revision"] or 0) != after_rev:
            raise SessionError("E_RUN_CHANGE_CONFLICT",
                               "方案已有新版本，撤销未执行", 409)
        current = self.sessions.current_plan(session_id)
        after = self._plan_at(session_id, after_rev)
        if not after or _dumps(current) != _dumps(after):
            raise SessionError("E_RUN_CHANGE_STALE",
                               "当前方案内容与事件证据不一致，撤销未执行", 409)
        before = self._plan_at(session_id, before_rev)
        if not before:
            raise SessionError("E_RUN_CHANGE_NO_BASE", "没有可回退的方案版本", 409)
        checked = self.sessions.validate_plan(session_id, before)
        if not checked.get("ok"):
            raise SessionError(
                "E_RUN_CHANGE_STALE",
                "恢复后的方案未通过当前素材校验：" + "；".join(checked.get("blockers") or [])[:300],
                409)
        restored = deepcopy(before)
        restored["source"] = {**(restored.get("source") or {}),
                              "generated_by": "undo",
                              "note": "撤销 %s：恢复方案 v%d" % (change["change_id"], before_rev)}
        plan = self.sessions._save_plan(
            session_id, restored,
            "撤销本轮变更：方案 v%d → 恢复 v%d" % (after_rev, before_rev),
            "undo")
        self.sessions.append_event(session_id, "", "plan_diff", {
            "plan_revision": plan["revision"],
            "base_plan_revision": after_rev,
            "diff": self.sessions.options_diff(
                (after or {}).get("options") or {}, (before or {}).get("options") or {}),
            "shot_changes": [],
            "undo_of": change["change_id"],
            "restored_revision": before_rev,
            "run_id": run_id,
        })
        return {"restored_revision": plan["revision"], "plan": plan}

    def _undo_document(self, session_id: str, run_id: str, change: dict,
                       request_id: str) -> dict:
        kind = change["kind"]
        after_rev = change["after_revision"]
        before_rev = change["before_revision"]
        head_table = ("agent_session_story_heads" if kind == "story_draft"
                      else "agent_session_speech_heads")
        row_reader = self._story_row if kind == "story_draft" else self._speech_row
        head = self._head(head_table, session_id)
        if not head or int(head["current_revision"]) != after_rev:
            raise SessionError("E_RUN_CHANGE_CONFLICT",
                               "该文稿已有新修订，撤销未执行", 409)
        after = row_reader(session_id, after_rev)
        before = row_reader(session_id, before_rev)
        if not after or not before:
            raise SessionError("E_RUN_CHANGE_NO_BASE",
                               "没有可回退的文稿修订", 409)
        content = _loads(before["document_json"], {})
        underlying_id = "undo_" + hashlib.sha256(
            ("%s|%s|%s" % (change["change_id"], request_id, kind)).encode("utf-8")
        ).hexdigest()[:32]
        from .speech_draft import SpeechDraftError
        from .story_draft_schema import StoryDraftError
        try:
            if kind == "story_draft":
                document = self.sessions._story_drafts().save(
                    session_id, content, after_rev, underlying_id, "", "")
            else:
                document = self.sessions._speech_drafts().save(
                    session_id, content, after_rev, underlying_id, "", "")
        except (StoryDraftError, SpeechDraftError) as exc:
            raise SessionError("E_RUN_CHANGE_CONFLICT",
                               "文稿已有新修订或引用失效：%s" % exc.message, 409) from exc
        self.sessions.append_event(session_id, "", "run_change_undone", {
            "change_id": change["change_id"],
            "kind": kind,
            "run_id": run_id,
            "before_revision": before_rev,
            "after_revision": after_rev,
            "restored_revision": document["revision"],
        })
        return {"restored_revision": document["revision"], "document": document}

    def undo_change(self, session_id: str, run_id: str, change_id: str,
                    expected_revision: Any, request_id: Any,
                    confirm_undo: bool) -> dict:
        sid = self._session_id(session_id)
        rid = self._run_id(run_id)
        change_id = str(change_id or "").strip()
        if not change_id:
            raise SessionError("E_RUN_CHANGE_ID", "缺少变更编号", 422)
        if type(expected_revision) is not int or expected_revision < 1:
            raise SessionError("E_RUN_CHANGE_REVISION", "请提供变更后的修订号", 422)
        request_key = self._request_id(request_id)
        if confirm_undo is not True:
            raise SessionError("E_UNDO_NOT_CONFIRMED", "请明确点击撤销后再提交", 422)
        if not any(event["run_id"] == rid for event in self._events(sid)):
            raise SessionError("E_RUN_NOT_FOUND", "本轮不存在或不属于当前会话", 404)
        key = "run-change-undo:" + request_key
        digest = _digest({"change_id": change_id, "expected_revision": expected_revision})
        replay = self._idempotency(sid, key, digest)
        if replay is not None:
            return replay
        with self.sessions._lock:
            if self._archived(sid):
                raise SessionError("E_PROJECT_ARCHIVED", "作品已归档，恢复后才能撤销", 409)
            if self._busy(sid):
                raise SessionError("E_PROJECT_BUSY",
                                   "当前作品有任务或确认待处理，完成后再撤销", 409)
            with self.db.transaction():
                replay = self._idempotency(sid, key, digest)
                if replay is not None:
                    return replay
                changes = self._collect(sid, rid)
                change = next((item for item in changes
                               if item["change_id"] == change_id), None)
                if change is None:
                    raise SessionError("E_RUN_CHANGE_NOT_FOUND",
                                       "变更不存在或不属于这一轮", 404)
                if expected_revision != change["after_revision"]:
                    raise SessionError("E_RUN_CHANGE_CONFLICT",
                                       "请以变更记录的修订号为准后重试", 409)
                if not change["reversible"]:
                    code = change["undo_blocked_code"] or "E_RUN_CHANGE_NOT_UNDOABLE"
                    status = 409
                    raise SessionError(
                        "E_RUN_CHANGE_CONFLICT" if code == "E_RUN_CHANGE_SUPERSEDED" else code,
                        change["undo_blocked_reason"] or "该变更当前不可撤销", status)
                if change["kind"] == "plan":
                    applied = self._undo_plan(sid, rid, change)
                else:
                    applied = self._undo_document(sid, rid, change, request_key)
                result = {
                    "ok": True,
                    "session_id": sid,
                    "run_id": rid,
                    "change_id": change_id,
                    "kind": change["kind"],
                    "before_revision": change["before_revision"],
                    "after_revision": change["after_revision"],
                    "restored_revision": applied["restored_revision"],
                    "client_request_id": request_key,
                    "duplicate": False,
                }
                self._remember(sid, key, digest, result)
                return result


def create_agent_run_changes_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/agent")
    service = AgentRunChangesService(ctx)

    @router.get("/sessions/{session_id}/runs/{run_id}/changes")
    def list_run_changes(session_id: str, run_id: str) -> dict:
        try:
            return service.list_changes(session_id, run_id)
        except SessionError as exc:
            raise _fail(exc)

    @router.post("/sessions/{session_id}/runs/{run_id}/changes/{change_id}/undo")
    def undo_run_change(session_id: str, run_id: str, change_id: str,
                        payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        try:
            return service.undo_change(
                session_id, run_id, change_id,
                body.get("expected_revision"),
                body.get("client_request_id"),
                body.get("confirm_undo") is True)
        except SessionError as exc:
            raise _fail(exc)

    return router
