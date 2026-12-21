# -*- coding: utf-8 -*-
"""Read-only aggregation of local task, agent, database, and model state."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from . import model_hub, redaction
from .db import DB_SCHEMA_VERSION
from .events import now_iso
from .version import API_VERSION, APP_VERSION


TASK_STATES = ("queued", "running", "cancelling", "succeeded", "failed", "cancelled")
USAGE_NOTE = "当前本机账本无真实费用字段，费用显示未知、不按请求数推算；Token 仅汇总账本中实际记录的数据。"
SUMMARY_LIMIT = 240

#: Agent 11 类失败分类学（用于复盘 Prompt、工具描述与模型稳定性）
AGENT_FAILURE_TAXONOMY: tuple[dict[str, str], ...] = (
    {"code": "misread_intent", "label": "误解意图", "group": "理解", "hint": "Agent 曲解用户目标、画幅、受众或风格要求"},
    {"code": "over_ask", "label": "过度追问", "group": "交互", "hint": "已有足够上下文仍反复提问拖慢执行"},
    {"code": "under_ask", "label": "漏问关键信息", "group": "交互", "hint": "缺失核心事实或素材路径却盲目假设执行"},
    {"code": "wrong_tool", "label": "选错工具", "group": "编排", "hint": "调用了与任务不匹配的工具或流程分支"},
    {"code": "bad_params", "label": "参数错误", "group": "编排", "hint": "传入模型/工具的参数越界、格式不合或字段缺失"},
    {"code": "canvas_mess", "label": "画布布局凌乱", "group": "画布", "hint": "节点重叠、连线错乱或未正确归并多结果"},
    {"code": "loop_waste", "label": "无效循环耗费", "group": "效率", "hint": "重复尝试相同失败动作浪费时间或额度"},
    {"code": "hallucinated_fact", "label": "虚构商品/素材事实", "group": "事实", "hint": "编造价格、背书、残留原片品牌或不存在的镜头"},
    {"code": "model_refusal", "label": "模型拒答/审核拦截", "group": "模型", "hint": "触发上游安全审核策略或莫名拒答"},
    {"code": "upstream_timeout", "label": "上游超时/状态未知", "group": "上游", "hint": "提交或轮询超时，落入 submit_unknown 待核查"},
    {"code": "infra_error", "label": "本地环境/依赖故障", "group": "环境", "hint": "FFmpeg、磁盘权限、网络断开或本地端口异常"},
)
VALID_FAILURE_CODES = frozenset(item["code"] for item in AGENT_FAILURE_TAXONOMY)


class LocalOpsService:
    def __init__(self, ctx):
        self.ctx = ctx

    @property
    def db(self):
        return self.ctx.db

    def overview(self) -> dict[str, Any]:
        db_ok, schema_version = self._database_health()
        task_rows = self.db.query(
            "SELECT t.state,COUNT(*) AS total,SUM(CASE WHEN json_valid(t.error) THEN "
            "CASE WHEN json_extract(t.error,'$.code')='E_INTERRUPTED' THEN 1 ELSE 0 END "
            "ELSE 0 END) AS interrupted "
            "FROM tasks t WHERE NOT EXISTS (SELECT 1 FROM task_history h "
            "WHERE h.task_id=t.task_id AND h.hidden=1) GROUP BY t.state"
        )
        tasks = {state: 0 for state in (*TASK_STATES, "interrupted")}
        task_total = 0
        for row in task_rows:
            state = str(row["state"] or "")
            count = int(row["total"] or 0)
            task_total += count
            interrupted = int(row["interrupted"] or 0) if state == "failed" else 0
            tasks["interrupted"] += interrupted
            if state in tasks:
                tasks[state] += count - interrupted if state == "failed" else count

        pending_row = self.db.query_one(
            "SELECT SUM(CASE WHEN state='pending' THEN 1 ELSE 0 END) AS pending, "
            "SUM(CASE WHEN state='unknown' THEN 1 ELSE 0 END) AS unknown "
            "FROM agent_submission_intents"
        )
        confirmation_row = self.db.query_one(
            "SELECT COUNT(*) AS total FROM agent_session_confirmations WHERE state='pending'"
        )
        models = self._model_summary()
        return {
            "scope": "single-user-local",
            "generated_at": now_iso(),
            "runtime": {
                "app_version": APP_VERSION,
                "api_version": API_VERSION,
                "db_schema_version": schema_version,
                "db_ok": db_ok,
            },
            "tasks": {"total": task_total, **tasks},
            "pending": {
                "confirmations": int((confirmation_row["total"] if confirmation_row else 0) or 0),
                "unknown_submissions": int((pending_row["unknown"] if pending_row else 0) or 0),
                "pending_submissions": int((pending_row["pending"] if pending_row else 0) or 0),
            },
            "models": models,
            "usage": {
                "ledger_available": False,
                "total_cost_cny": None,
                "total_tokens": self._event_tokens_total(),
                "note": USAGE_NOTE,
            },
            "generation_ledger": self._generation_ledger(),
        }

    def _generation_ledger(self) -> dict[str, Any]:
        """聚合插件直出生成的真实预估成本账本（按模型/渠道分布 + 状态计数）。"""
        tables = self._existing_tables()
        if "generation_records" not in tables or "generation_plugin_jobs" not in tables:
            return {
                "record_count": 0,
                "total_estimated_cost": 0.0,
                "currency": "CNY",
                "by_model": [],
                "job_stats": {"succeeded": 0, "failed": 0, "submit_unknown": 0, "active": 0},
            }
        rec_row = self.db.query_one(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(estimated_cost), 0) AS total_cost "
            "FROM generation_records WHERE deleted_at=''"
        )
        by_model_rows = self.db.query(
            "SELECT model_key, model_label, channel_key, kind, COUNT(*) AS calls, "
            "COALESCE(SUM(count), 0) AS slots, COALESCE(SUM(estimated_cost), 0) AS cost, currency "
            "FROM generation_records WHERE deleted_at='' "
            "GROUP BY model_key, channel_key, currency ORDER BY cost DESC, calls DESC LIMIT 20"
        )
        job_rows = self.db.query(
            "SELECT status, COUNT(*) AS cnt FROM generation_plugin_jobs GROUP BY status"
        )
        jmap = {str(r["status"]): int(r["cnt"] or 0) for r in job_rows}
        return {
            "record_count": int((rec_row["cnt"] if rec_row else 0) or 0),
            "total_estimated_cost": round(float((rec_row["total_cost"] if rec_row else 0) or 0), 4),
            "currency": "CNY",
            "by_model": [
                {
                    "model_key": str(r["model_key"]),
                    "model_label": str(r["model_label"] or r["model_key"]),
                    "channel_key": str(r["channel_key"]),
                    "kind": str(r["kind"]),
                    "calls": int(r["calls"] or 0),
                    "slots": int(r["slots"] or 0),
                    "estimated_cost": round(float(r["cost"] or 0), 4),
                    "currency": str(r["currency"] or "CNY"),
                }
                for r in by_model_rows
            ],
            "job_stats": {
                "succeeded": jmap.get("succeeded", 0),
                "failed": jmap.get("failed", 0),
                "submit_unknown": jmap.get("submit_unknown", 0),
                "active": jmap.get("queued", 0) + jmap.get("running", 0),
            },
        }

    def failure_taxonomy(self, limit: int = 50) -> dict[str, Any]:
        """返回 11 类 Agent 失败分类字典、各分类计数及近期标注记录。"""
        tables = self._existing_tables()
        counts: dict[str, int] = {item["code"]: 0 for item in AGENT_FAILURE_TAXONOMY}
        annotations: list[dict[str, Any]] = []
        if "ops_failure_annotations" in tables:
            for r in self.db.query("SELECT category, COUNT(*) AS cnt FROM ops_failure_annotations GROUP BY category"):
                cat = str(r["category"])
                if cat in counts:
                    counts[cat] = int(r["cnt"] or 0)
            rows = self.db.query(
                "SELECT * FROM ops_failure_annotations ORDER BY created_at DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            )
            annotations = [
                {
                    "annotation_id": str(r["annotation_id"]),
                    "category": str(r["category"]),
                    "target_type": str(r["target_type"]),
                    "target_id": str(r["target_id"]),
                    "summary": str(r["summary"]),
                    "note": str(r["note"]),
                    "created_at": str(r["created_at"]),
                }
                for r in rows
            ]
        return {
            "categories": [{**item, "count": counts.get(item["code"], 0)} for item in AGENT_FAILURE_TAXONOMY],
            "total_annotations": sum(counts.values()),
            "annotations": annotations,
        }

    def add_failure_annotation(
        self,
        *,
        category: str,
        target_type: str = "agent_session",
        target_id: str = "",
        summary: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        import uuid as _uuid

        cat = str(category or "").strip()
        if cat not in VALID_FAILURE_CODES:
            raise ValueError(f"不支持的失败分类标签：{cat}")
        ttype = str(target_type or "agent_session").strip()
        if ttype not in ("agent_session", "task", "generation_job", "replicate"):
            ttype = "agent_session"
        aid = f"fail_{_uuid.uuid4().hex[:12]}"
        stamp = now_iso()
        self.db.execute(
            "INSERT INTO ops_failure_annotations(annotation_id,category,target_type,target_id,summary,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (aid, cat, ttype, str(target_id or "")[:80], str(summary or "")[:200], str(note or "")[:600], stamp),
        )
        return {
            "annotation_id": aid,
            "category": cat,
            "target_type": ttype,
            "target_id": str(target_id or "")[:80],
            "summary": str(summary or "")[:200],
            "note": str(note or "")[:600],
            "created_at": stamp,
        }

    def delete_failure_annotation(self, annotation_id: str) -> bool:
        cur = self.db.execute("DELETE FROM ops_failure_annotations WHERE annotation_id=?", (annotation_id,))
        return cur.rowcount > 0

    def tasks(self, state: str | None = None, limit: int = 50) -> dict[str, Any]:
        limit = max(1, min(200, int(limit)))
        conditions = ["NOT EXISTS (SELECT 1 FROM task_history h "
                      "WHERE h.task_id=t.task_id AND h.hidden=1)"]
        params: list[Any] = []
        if state == "interrupted":
            conditions.append("t.state='failed' AND CASE WHEN json_valid(t.error) THEN "
                              "json_extract(t.error,'$.code')='E_INTERRUPTED' ELSE 0 END")
        elif state == "failed":
            conditions.append("t.state='failed' AND CASE WHEN json_valid(t.error) THEN "
                              "COALESCE(json_extract(t.error,'$.code')!='E_INTERRUPTED',1) "
                              "ELSE 1 END")
        elif state:
            conditions.append("t.state=?")
            params.append(state)
        where = " AND ".join(conditions)
        with self.db._lock:
            total_row = self.db.query_one(f"SELECT COUNT(*) AS total FROM tasks t WHERE {where}",
                                          tuple(params))
            rows = self.db.query(
                f"SELECT t.task_id,t.client_request_id,t.type,t.state,t.stage,t.progress,t.message,"
                f"t.created_at,t.started_at,t.finished_at,t.error "
                f"FROM tasks t WHERE {where} ORDER BY t.created_at DESC,t.rowid DESC LIMIT ?",
                tuple(params + [limit]),
            )
        items = []
        for row in rows:
            error = self._json_object(row["error"])
            task_state = "interrupted" if error.get("code") == "E_INTERRUPTED" else row["state"]
            items.append({
                "task_id": self._safe_identifier(self._safe_text(row["task_id"])) or "redacted",
                "client_request_id": self._safe_identifier(
                    self._safe_text(row["client_request_id"])),
                "type": self._safe_code(row["type"]) or "unknown",
                "state": self._safe_code(task_state) or "unknown",
                "stage": self._safe_code(row["stage"]) or "",
                "progress": row["progress"],
                "message": self._safe_text(row["message"]),
                "duration_ms": self._duration_ms(row["started_at"], row["finished_at"]),
                "created_at": self._safe_text(row["created_at"]),
                "started_at": (self._safe_text(row["started_at"])
                               if row["started_at"] else None),
                "finished_at": (self._safe_text(row["finished_at"])
                                if row["finished_at"] else None),
                "error_code": self._safe_code(error.get("code")),
                "error_message": self._safe_text(error.get("message") or error.get("detail")),
                "can_cancel": task_state in ("queued", "running"),
            })
        return {"total": int((total_row["total"] if total_row else 0) or 0),
                "items": items}

    def audit(self, limit: int = 50) -> dict[str, Any]:
        limit = max(1, min(200, int(limit)))
        tables = self._existing_tables()
        sources: list[str] = []
        if "agent_session_events" in tables:
            sources.append(
                "SELECT 'agent_session' AS source,event_type,session_id,run_id AS ref_id,"
                "payload AS detail,ts AS created_at FROM agent_session_events"
            )
        if "tasks" in tables:
            sources.append(
                "SELECT 'task' AS source,CASE WHEN state='failed' AND json_valid(error) THEN "
                "CASE WHEN json_extract(error,'$.code')='E_INTERRUPTED' THEN 'interrupted' "
                "ELSE state END ELSE state END AS event_type,NULL AS session_id,task_id AS ref_id,"
                "CASE WHEN state='failed' AND json_valid(error) THEN error ELSE message END AS detail,"
                "COALESCE(finished_at,started_at,created_at) AS created_at FROM tasks t "
                "WHERE NOT EXISTS (SELECT 1 FROM task_history h "
                "WHERE h.task_id=t.task_id AND h.hidden=1)"
            )
        if "agent_submission_intents" in tables:
            sources.append(
                "SELECT 'submission' AS source,state AS event_type,session_id,"
                "client_request_id AS ref_id,kind AS detail,updated_at AS created_at "
                "FROM agent_submission_intents"
            )
        if not sources:
            return {"total": 0, "events": [], "usage_note": USAGE_NOTE}

        combined = " UNION ALL ".join(sources)
        with self.db._lock:
            count_row = self.db.query_one(f"SELECT COUNT(*) AS total FROM ({combined})")
            rows = self.db.query(
                f"SELECT * FROM ({combined}) ORDER BY created_at DESC,ref_id DESC LIMIT ?",
                (limit,),
            )
        events = []
        for row in rows:
            details = self._json_object(row["detail"])
            session_id = row["session_id"]
            ref_id = row["ref_id"]
            ref_id = self._safe_identifier(self._safe_text(ref_id))
            session_id = self._safe_identifier(self._safe_text(session_id))
            summary = self._event_summary(row["source"], row["event_type"], row["detail"], details)
            created_at = self._safe_text(row["created_at"])
            events.append({
                "id": self._safe_text(
                    f"{row['source']}:{session_id or ''}:{ref_id or ''}:{created_at}"),
                "source": row["source"],
                "event_type": self._safe_code(row["event_type"]) or "unknown",
                "session_id": self._safe_identifier(session_id),
                "ref_id": self._safe_identifier(ref_id),
                "summary": summary,
                "usage_tokens": self._event_usage_tokens(details),
                "cost_cny": None,
                "created_at": created_at,
            })
        return {"total": int((count_row["total"] if count_row else 0) or 0),
                "events": events, "usage_note": USAGE_NOTE}

    def _database_health(self) -> tuple[bool, int | None]:
        try:
            result = self.db.query_one("PRAGMA quick_check")
            schema = self.db.query_one(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            )
            version = int(schema["value"]) if schema else None
            return bool(result and result[0] == "ok" and version == DB_SCHEMA_VERSION), version
        except Exception:
            return False, None

    def _existing_tables(self) -> set[str]:
        rows = self.db.query("SELECT name FROM sqlite_master WHERE type='table'")
        return {str(row["name"]) for row in rows}

    def _model_summary(self) -> dict[str, Any]:
        configured_uses = 0
        uses = []
        try:
            hub = model_hub.load(self.ctx.settings)
        except Exception:
            hub = {"providers": [], "assignments": {}}
        providers = {str(item.get("id") or ""): item for item in hub.get("providers", [])
                     if isinstance(item, dict)}
        assignments = hub.get("assignments") or {}
        for use, label in model_hub.USES:
            assignment = assignments.get(use) if isinstance(assignments, dict) else None
            assignment = assignment if isinstance(assignment, dict) else {}
            provider = providers.get(str(assignment.get("provider") or ""))
            model_id = str(assignment.get("model") or "")
            configured = self._model_use_configured(provider, model_id, use)
            configured_uses += int(configured)
            uses.append({
                "use": use,
                "label": label,
                "configured": configured,
                "provider_name": self._safe_text(provider.get("name") or provider.get("id"))
                if provider else None,
                "model_id": self._safe_identifier(self._safe_text(model_id)) if model_id else None,
                "protocol": self._safe_identifier(self._safe_text(
                    model_hub.model_protocol(provider, model_id))) if provider else None,
                "gap_reason": self._model_gap(provider, model_id, use) if not configured else None,
            })
        return {"total_providers": len(providers), "configured_uses": configured_uses,
                "unconfigured_uses": len(model_hub.USES) - configured_uses, "uses": uses}

    @staticmethod
    def _model_use_configured(provider: dict[str, Any] | None, model_id: str,
                              use: str) -> bool:
        if not provider:
            return False
        protocol = model_hub.model_protocol(provider, model_id)
        spec = model_hub.PROTOCOL_BY_ID.get(protocol)
        if not spec or not model_hub.protocol_supports(protocol, use):
            return False
        if spec.get("needs_base", True) and not str(provider.get("base_url") or "").strip():
            return False
        if spec.get("needs_key", True):
            if not (provider.get("api_key") or provider.get("key_in_engine")):
                return False
            if spec.get("key2_label") and not (provider.get("api_key2") or
                    provider.get("key2_in_engine")):
                return False
        if model_hub.protocol_needs_model(protocol) and not model_id:
            return False
        return model_hub.model_supports(provider, model_id, use)

    @staticmethod
    def _model_gap(provider: dict[str, Any] | None, model_id: str, use: str) -> str:
        if not provider:
            return "未配置服务商和模型用途分配"
        protocol = model_hub.model_protocol(provider, model_id)
        spec = model_hub.PROTOCOL_BY_ID.get(protocol)
        if not spec:
            return "服务商协议未配置"
        if not model_hub.protocol_supports(protocol, use):
            return "服务商协议不支持此用途"
        if not model_id and model_hub.protocol_needs_model(protocol):
            return "未选择模型"
        if spec.get("needs_base", True) and not str(provider.get("base_url") or "").strip():
            return "未配置 API 地址"
        if spec.get("needs_key", True):
            if not (provider.get("api_key") or provider.get("key_in_engine")):
                return "未配置 API 密钥"
            if spec.get("key2_label") and not (provider.get("api_key2") or
                    provider.get("key2_in_engine")):
                return "未配置第二项凭据"
        if not model_hub.model_supports(provider, model_id, use):
            return "用途未配置兼容模型"
        return "服务商协议配置不完整"

    def _safe_text(self, value: Any) -> str:
        secrets = self._known_secrets()
        text = redaction.redact_text(str(value or ""), secrets)
        for secret in secrets:
            if secret and secret in text:
                text = text.replace(secret, "***")
        text = self._redact_inline_credentials(text)
        return re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", text)[:SUMMARY_LIMIT]

    def _known_secrets(self) -> list[str]:
        try:
            settings = self.ctx.settings.get("llm") or {}
            other_settings = [self.ctx.settings.get(section) or {}
                              for section in ("vlm", "tts", "video", "image")]
            hub = self.ctx.settings.get("model_hub") or {}
        except Exception:
            return []
        secrets = redaction.collect_known_secrets(
            settings, *other_settings, getattr(self.ctx, "legacy", None),
            getattr(self.ctx, "session_token", ""))

        def visit(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if any(hint in str(key).lower().replace("-", "_")
                           for hint in ("key", "token", "secret", "password", "passwd",
                                        "credential", "authorization", "cookie", "auth")):
                        if isinstance(item, str) and item:
                            secrets.append(item)
                        elif isinstance(item, (dict, list, tuple)):
                            visit(item)
                    else:
                        visit(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    visit(item)

        visit(settings)
        for section in other_settings:
            visit(section)
        visit(hub)
        legacy_token = getattr(getattr(self.ctx, "legacy", None), "token", "")
        if legacy_token:
            secrets.append(str(legacy_token))
        return list(dict.fromkeys(secrets))

    @staticmethod
    def _redact_inline_credentials(value: str) -> str:
        text = value
        for hint in (r"(?:x-)?api[_-]?key", r"access[_-]?key", "apikey", "token",
                     "secret", "password", "passwd", "credential", "authorization",
                     "refresh_token"):
            pattern = re.compile(rf"(?i)\b{hint}\b\s*[=:]\s*([^\s,;}}]+)")
            text = pattern.sub(lambda match: match.group(0)[:match.start(1) - match.start()]
                               + "***", text)
        return text

    @staticmethod
    def _safe_identifier(value: Any) -> str | None:
        text = str(value or "").strip()
        if not text:
            return None
        if len(text) > 128 or re.search(r"[^A-Za-z0-9_.:@/-]", text):
            return None
        if re.search(r"(?:sk|pk|rk|ak)-[A-Za-z0-9_-]{8,}", text, re.IGNORECASE):
            return None
        return text

    def _safe_code(self, value: Any) -> str | None:
        text = self._safe_text(value).strip()
        if not text or len(text) > 80 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", text):
            return None
        return text

    @staticmethod
    def _event_usage_tokens(details: dict[str, Any]) -> int | None:
        response = details.get("result")
        response = response.get("response") if isinstance(response, dict) else None
        usage = response.get("usage") if isinstance(response, dict) else None
        value = usage.get("total_tokens") if isinstance(usage, dict) else None
        return value if type(value) is int and value >= 0 else None

    def _event_tokens_total(self) -> int | None:
        if "agent_session_events" not in self._existing_tables():
            return None
        row = self.db.query_one(
            "SELECT SUM(CASE WHEN json_valid(payload) THEN "
            "CASE WHEN json_type(payload,'$.result.response.usage.total_tokens')='integer' "
            "AND json_extract(payload,'$.result.response.usage.total_tokens')>=0 "
            "THEN json_extract(payload,'$.result.response.usage.total_tokens') ELSE 0 END "
            "ELSE 0 END) AS total,SUM(CASE WHEN json_valid(payload) THEN "
            "CASE WHEN json_type(payload,'$.result.response.usage.total_tokens')='integer' "
            "AND json_extract(payload,'$.result.response.usage.total_tokens')>=0 "
            "THEN 1 ELSE 0 END ELSE 0 END) AS recorded FROM agent_session_events "
            "WHERE event_type='tool_result'"
        )
        return int(row["total"] or 0) if row and row["recorded"] else None

    def _event_summary(self, source: str, event_type: Any, raw: Any,
                       details: dict[str, Any]) -> str:
        if source == "agent_session":
            label = details.get("label") or details.get("tool") or details.get("action") or ""
            text = label or event_type or "操作"
        elif source == "task":
            error = details if isinstance(details, dict) else {}
            text = error.get("message") or error.get("detail") or raw or event_type
        else:
            text = details.get("kind") if details else raw
            text = text or event_type
        return self._safe_text(text)

    @staticmethod
    def _json_object(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return {}

    @staticmethod
    def _duration_ms(started_at: Any, finished_at: Any) -> int | None:
        if not started_at or not finished_at:
            return None
        try:
            start = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(finished_at).replace("Z", "+00:00"))
            if start.tzinfo is None:
                start = start.astimezone()
            if end.tzinfo is None:
                end = end.astimezone()
            elapsed_ms = int((end - start).total_seconds() * 1000)
            return elapsed_ms if elapsed_ms >= 0 else None
        except (TypeError, ValueError, OverflowError):
            return None
