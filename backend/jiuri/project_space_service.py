"""Read-only project projection and revisioned metadata over existing sessions."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .agent_session_service import SessionError, now_iso


def _json(value, fallback=None):
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value) if isinstance(value, str) and value else fallback
    except (TypeError, ValueError, RecursionError):
        return fallback


def _object(value):
    parsed = _json(value)
    return parsed if isinstance(parsed, dict) else {}


def _items(value):
    return value if isinstance(value, list) else []


def _text(value):
    return value if isinstance(value, str) else ""


def _index(value):
    return value if type(value) is int and 0 <= value <= 9007199254740991 else None


def _name(value):
    return _text(value).replace("\\", "/").rsplit("/", 1)[-1]


class ProjectSpaceService:
    def __init__(self, ctx, sessions=None):
        self.ctx = ctx
        self.db = ctx.db
        self.sessions = sessions or ctx.agent_sessions
        self.canvases = getattr(ctx, "creation_canvases", None)

    def _canvas_store(self):
        if self.canvases is None:
            from .creation_canvas_store import CreationCanvasStore
            self.canvases = getattr(self.ctx, "creation_canvases", None) or CreationCanvasStore(self.db, self.ctx)
        return self.canvases

    def _row(self, session_id):
        row = self.db.query_one(
            "SELECT s.*,i.title,i.archived,i.revision AS index_revision,i.updated_at AS index_updated_at "
            "FROM agent_sessions s LEFT JOIN project_space_index i ON i.session_id=s.session_id "
            "WHERE s.session_id=?", (session_id,))
        if not row:
            raise SessionError("E_SESSION_NOT_FOUND", "作品不存在", 404)
        return dict(row)

    def _draft(self, session_id, kind):
        tables = {"story": ("agent_session_story_heads", "agent_session_story_revisions"),
                  "speech": ("agent_session_speech_heads", "agent_session_speech_revisions"),
                  "subtitle": ("agent_session_subtitle_heads", "agent_session_subtitle_revisions"),
                  "precut": ("agent_session_precut_heads", "agent_session_precut_revisions")}
        head, revisions = tables[kind]
        row = self.db.query_one(
            f"SELECT r.* FROM {head} h JOIN {revisions} r "
            "ON r.session_id=h.session_id AND r.revision=h.current_revision WHERE h.session_id=?", (session_id,))
        if not row:
            return None
        content = _json(row["document_json"], {})
        if kind == "story":
            return {"session_id": session_id, "story_id": row["story_id"], "revision": row["revision"],
                    "content": content, "created_at": row["created_at"]}
        if kind == "speech":
            return {**content, "session_id": session_id, "speech_id": row["speech_id"],
                    "revision": row["revision"], "created_at": row["created_at"]}
        if kind == "subtitle":
            head_row = self.db.query_one("SELECT asset_id FROM agent_session_subtitle_heads WHERE session_id=?", (session_id,))
            return {"session_id": session_id, "document_id": row["document_id"], "revision": row["revision"],
                    "asset_id": head_row["asset_id"], "cues": content.get("cues", []), "created_at": row["created_at"]}
        return content

    def _pending(self, sid):
        labels = {"precut_semantic_analysis": "语义精剪分析", "speech_tts_generation": "口播配音生成",
                  "speech_render": "口播视频制作", "story_shot_generation": "故事镜头生成",
                  "render_preview": "方案预览", "start_render": "成片制作", "export_subtitle": "字幕导出"}
        items = [{"id": row["confirmation_id"], "label": labels.get(row["action"], "执行确认"), "state": row["state"]}
                 for row in self.db.query("SELECT confirmation_id,action,state FROM agent_session_confirmations "
                    "WHERE session_id=? AND state IN ('pending','submitting','unknown') ORDER BY created_at", (sid,))]
        for row in self.db.query("SELECT key,result FROM agent_session_idempotency WHERE session_id=? AND key LIKE 'subtitle:%'", (sid,)):
            record = _json(row["result"], {}) or {}
            if record.get("state") in ("unknown", "submitting"):
                items.append({"id": row["key"], "label": "字幕识别提交", "state": record["state"]})
        for row in self.db.query("SELECT client_request_id,state FROM agent_submission_intents WHERE session_id=? "
                                "AND state IN ('pending','unknown')", (sid,)):
            items.append({"id": row["client_request_id"], "label": "任务提交核查", "state": row["state"]})
        for table, label in (("agent_story_generations", "故事镜头生成"), ("agent_speech_generations", "口播音轨生成")):
            for row in self.db.query(f"SELECT generation_id,status FROM {table} WHERE session_id=? "
                                     "AND status IN ('submitting','unknown','queued','running')", (sid,)):
                items.append({"id": row["generation_id"], "label": label, "state": row["status"]})
        for row in self.db.query("SELECT review_id,state FROM agent_precut_semantic_reviews WHERE session_id=? "
                                "AND state IN ('pending_confirmation','running','interrupted','failed')", (sid,)):
            items.append({"id": row["review_id"], "label": "语义候选分析", "state": row["state"]})
        return items

    def _resources(self, sid):
        result = []
        for table, label in (("agent_story_media_assets", "故事媒体"), ("agent_speech_audio_assets", "口播音轨")):
            for row in self.db.query(f"SELECT * FROM {table} WHERE session_id=? ORDER BY created_at", (sid,)):
                record = _object(row["record_json"])
                stored = dict(row)
                result.append({"asset_id": row["asset_id"], "label": label, "media_kind": _text(record.get("media_kind")),
                    "name": _name(record.get("path")) or row["asset_id"], "shot_id": _text(stored.get("shot_id")),
                    "segment_id": _text(stored.get("segment_id")), "source_generation_id": row["generation_id"]})
        return result

    @staticmethod
    def _generation_lineage(record, family):
        outputs = []
        for position, item in enumerate(_items(record.get("outputs"))):
            if not isinstance(item, dict):
                continue
            output_index = _index(item.get("index", position))
            if output_index is None:
                continue
            outputs.append({"index": output_index, "name": _name(item.get("name")),
                            "available": item.get("available") is True, "asset_id": _text(item.get("asset_id"))})
        if family == "story":
            label, kind = "故事镜头", _text(record.get("stage")) or _text(record.get("kind"))
        else:
            label, kind = "口播音轨", "tts"
        segment_ids = record.get("segment_ids")
        if not isinstance(segment_ids, list):
            segments = record.get("segments")
            segment_ids = [item.get("segment_id") for item in segments if isinstance(item, dict)] \
                if isinstance(segments, list) else None
        valid_segments = list(dict.fromkeys(item for item in _items(segment_ids) if _text(item)))
        adopted = record.get("status") == "adopted" or any(
            _text(value) for value in _object(record.get("adopted_assets")).values()) \
            or bool(_text(record.get("output_asset_id")))
        return {"generation_id": _text(record.get("generation_id")), "family": family, "label": label,
                "kind": kind, "model": _text(record.get("model")), "provider": _text(record.get("provider")),
                "status": _text(record.get("status")), "adopted": adopted,
                "shot_id": _text(record.get("shot_id")), "story_revision": _index(record.get("story_revision")),
                "speech_revision": _index(record.get("draft_revision", record.get("speech_revision"))),
                "segment_count": len(valid_segments) if family == "speech" and segment_ids is not None else None,
                "segment_ids": valid_segments if family == "speech" else [],
                "created_at": _text(record.get("created_at")), "outputs": outputs}

    @staticmethod
    def _plan_lineage(plan, allowed_tasks):
        if not isinstance(plan, dict) or not plan:
            return None
        source = _object(plan.get("source"))
        shots = [item for item in _items(plan.get("shots")) if isinstance(item, dict)]
        result = {"revision": _index(plan.get("revision")), "mode": _text(plan.get("mode")),
                  "generated_by": _text(plan.get("generated_by")) or _text(source.get("generated_by")),
                  "shot_count": len(shots), "derivation": None,
                  "asset_ids": list(dict.fromkeys(item["asset_id"] for item in shots if _text(item.get("asset_id"))))}
        derivation = _object(source.get("output_derivation"))
        parent_id = _text(derivation.get("parent_task_id"))
        output_index = _index(derivation.get("output_index"))
        if parent_id in allowed_tasks and output_index is not None:
            summary = _object(derivation.get("summary"))
            if (summary.get("parent_task_id", parent_id) != parent_id
                    or summary.get("output_index", output_index) != output_index):
                summary = {}
            duration = summary.get("duration")
            result["derivation"] = {"parent_task_id": parent_id, "output_index": output_index,
                "name": _name(summary.get("output_path")), "shot_count": _index(summary.get("shots")),
                "duration": duration if type(duration) in (int, float) and 0 <= duration <= 1e9
                and math.isfinite(duration) else None}
        return result

    def _lineage(self, session, plan, tasks, resources):
        sid = session["session_id"]
        manifest = _object(session.get("asset_manifest"))
        assets = [{"asset_id": item["asset_id"], "name": _text(item.get("name"))}
                  for item in _items(manifest.get("assets"))
                  if isinstance(item, dict) and _text(item.get("asset_id"))]
        generations = []
        for table, family in (("agent_story_generations", "story"), ("agent_speech_generations", "speech")):
            for row in self.db.query(f"SELECT generation_id,status,created_at,record_json FROM {table} "
                                     "WHERE session_id=? ORDER BY created_at,rowid", (sid,)):
                record = _object(row["record_json"])
                record.update(generation_id=row["generation_id"], status=row["status"], created_at=row["created_at"])
                generations.append(self._generation_lineage(record, family))
        generations.sort(key=lambda item: item["created_at"])
        allowed_tasks = {task["task_id"] for task in tasks if task.get("system") == "v2"}
        allowed_tasks.update(row["task_id"] for row in self.db.query(
            "SELECT task_id FROM project_task_references WHERE session_id=?", (sid,)))
        plan_lineage = self._plan_lineage(plan, allowed_tasks)
        revisions = {}
        for row in self.db.query("SELECT task_id,plan_revision FROM agent_submission_intents "
                                 "WHERE session_id=? AND task_id<>''", (sid,)):
            revisions.setdefault(row["task_id"], set()).add(_index(row["plan_revision"]))
        plans = {}
        for revision in {value for values in revisions.values() for value in values if value}:
            row = self.db.query_one("SELECT plan FROM agent_session_plans WHERE session_id=? AND plan_revision=?",
                                    (sid, revision))
            stored = _object(row["plan"]) if row else {}
            plans[revision] = self._plan_lineage({**stored, "revision": revision}, allowed_tasks) if stored else None
        task_lineage = []
        for task in tasks:
            values = revisions.get(task["task_id"], set()) if task.get("system") == "v2" else set()
            revision = next(iter(values)) if len(values) == 1 else None
            task_lineage.append({"task_id": task["task_id"], "kind": _text(task.get("kind")),
                "type": _text(task.get("type")), "state": _text(task.get("state")),
                "output_count": len(task.get("files") or []), "plan_revision": revision,
                "plan": plans.get(revision)})
        used_plans = {item["revision"]: item for item in [plan_lineage, *plans.values()] if item}
        parent_ids = {item["derivation"]["parent_task_id"] for item in used_plans.values() if item["derivation"]}
        known = {item["task_id"] for item in task_lineage}
        for parent_id in sorted(parent_ids - known):
            row = self.db.query_one("SELECT type,state FROM tasks WHERE task_id=?", (parent_id,))
            if row:
                task_lineage.append({"task_id": parent_id, "kind": "来源批次", "type": row["type"],
                    "state": row["state"], "output_count": None, "linked": "derivation_parent",
                    "plan_revision": None, "plan": None})
        outputs = []
        for task in tasks:
            for file in task.get("files") or []:
                outputs.append({"task_id": str(task["task_id"]), "kind": str(task.get("kind") or ""),
                                "index": int(file.get("index") or 0), "name": str(file.get("name") or ""),
                                "exists": bool(file.get("exists")), "state": str(task.get("state") or "")})
        edges = []
        for item in used_plans.values():
            revision = item["revision"]
            if revision is None:
                continue
            edges.extend({"from": "asset:" + asset_id, "to": f"plan:{revision}", "relation": "plan_input"}
                         for asset_id in item["asset_ids"])
            if item["derivation"]:
                parent = item["derivation"]
                edges.append({"from": f"output:{parent['parent_task_id']}:{parent['output_index']}",
                              "to": f"plan:{revision}", "relation": "derived_from"})
        for task in task_lineage:
            if task["plan"]:
                edges.append({"from": f"plan:{task['plan_revision']}", "to": "task:" + task["task_id"],
                              "relation": "submitted_plan"})
        edges.extend({"from": "task:" + item["task_id"], "to": f"output:{item['task_id']}:{item['index']}",
                      "relation": "task_output"} for item in outputs)
        generation_ids = {item["generation_id"] for item in generations}
        for resource in resources:
            if resource["source_generation_id"] in generation_ids:
                edges.append({"from": "generation:" + resource["source_generation_id"],
                              "to": "asset:" + resource["asset_id"], "relation": "adopted_resource"})
        return {"has_data": bool(assets or plan_lineage or generations or task_lineage or outputs or resources),
                "assets": assets, "plan": plan_lineage, "generations": generations,
                "tasks": task_lineage, "outputs": outputs, "edges": edges}

    def _tasks(self, session, check_files=True):
        sid = session["session_id"]
        known = {}
        for row in self.db.query(
                "SELECT task_id,kind,state FROM agent_submission_intents WHERE session_id=? "
                "AND task_id<>'' ORDER BY created_at", (sid,)):
            known[row["task_id"]] = {"task_id": row["task_id"], "kind": row["kind"], "state": row["state"], "system": "v2"}
        for row in self.db.query(
                "SELECT payload FROM agent_session_events WHERE session_id=? AND event_type='execution_result' ORDER BY seq", (sid,)):
            event = _object(row["payload"])
            if _text(event.get("task_id")):
                known[event["task_id"]] = {"task_id": event["task_id"], "kind": event.get("kind", "render"),
                    "state": event.get("state", "unknown"), "system": "v2"}
        binding = _object(session.get("task_binding"))
        if _text(binding.get("task_id")) and binding["task_id"] not in known:
            known[binding["task_id"]] = {"task_id": binding["task_id"], "kind": "render",
                                       "state": "unobserved" if binding.get("system") == "legacy" else "unknown", "system": binding.get("system", "v2")}
        result = []
        for item in known.values():
            task = self.db.query_one("SELECT type,state,result,error,created_at FROM tasks WHERE task_id=?", (item["task_id"],)) \
                if item["system"] == "v2" else None
            files = []
            if task:
                task = dict(task)
                item.update(state=task["state"], type=task["type"], created_at=task["created_at"])
                for index, value in enumerate(_items(_object(task.get("result")).get("output_files"))):
                    path = _text(value.get("path")) if isinstance(value, dict) else _text(value)
                    if path:
                        exists = False
                        if check_files:
                            try:
                                exists = Path(path).is_file()
                            except (OSError, ValueError):
                                pass
                        files.append({"index": index, "name": _name(path), "exists": exists})
                item["error_code"] = _text(_object(task.get("error")).get("code"))
            item["files"] = files
            result.append(item)
        return result

    def _busy(self, session, tasks=None):
        sid = session["session_id"]
        if sid in self.sessions._active:
            return True
        if self.db.query_one("SELECT 1 FROM agent_session_idempotency WHERE session_id=? "
                             "AND key LIKE 'creation:%' AND json_extract(result,'$.state') IN ('pending','unknown') LIMIT 1", (sid,)):
            return True
        if self.db.query_one("SELECT 1 FROM agent_session_confirmations WHERE session_id=? "
                             "AND state IN ('pending','submitting','unknown') LIMIT 1", (sid,)):
            return True
        if self.db.query_one("SELECT 1 FROM agent_submission_intents WHERE session_id=? "
                             "AND state IN ('pending','unknown') LIMIT 1", (sid,)):
            return True
        if self.db.query_one("SELECT 1 FROM agent_precut_semantic_reviews WHERE session_id=? "
                             "AND state IN ('pending_confirmation','running') LIMIT 1", (sid,)):
            return True
        for row in self.db.query("SELECT result FROM agent_session_idempotency WHERE session_id=? AND key LIKE 'subtitle:%'", (sid,)):
            if (_json(row["result"], {}) or {}).get("state") in ("submitting", "unknown"):
                return True
        for table in ("agent_story_generations", "agent_speech_generations"):
            if self.db.query_one(f"SELECT 1 FROM {table} WHERE session_id=? "
                                 "AND status IN ('submitting','unknown','queued','running') LIMIT 1", (sid,)):
                return True
        return any(task["state"] in ("queued", "running", "cancelling", "unknown")
                   for task in (tasks if tasks is not None else self._tasks(session, check_files=False)))

    def _project(self, session, detail=False):
        sid = session["session_id"]
        story, speech = self._draft(sid, "story"), self._draft(sid, "speech")
        subtitle, precut = self._draft(sid, "subtitle"), self._draft(sid, "precut")
        plan = _object(self.sessions.current_plan(sid)) or None
        if plan:
            plan = {**plan, "shots": [item for item in _items(plan.get("shots")) if isinstance(item, dict)]}
        manifest = _object(session.get("asset_manifest")) or {"revision": 0, "assets": [], "errors": []}
        assets = [item for item in _items(manifest.get("assets")) if isinstance(item, dict)]
        manifest = {**manifest, "assets": assets}
        tasks = self._tasks(session)
        user = self.db.query_one("SELECT text FROM agent_session_messages WHERE session_id=? AND role='user' "
                                 "ORDER BY ts DESC,rowid DESC LIMIT 1", (sid,))
        story_title = str(((story or {}).get("content") or {}).get("title") or "")
        speech_title = str((speech or {}).get("title") or "")
        excerpt = story_title or speech_title or (user["text"] if user else "")
        kind = ("短剧/漫剧" if story else "口播配音" if speech else "真人精剪" if subtitle or precut else
                "参考片复刻" if (plan or {}).get("mode") == "shots" else "批量混剪" if plan else "自由创作")
        busy = self._busy(session, tasks)
        summary = {"kind": kind, "asset_count": len(assets), "task_count": len(tasks),
                   "asset_names": [str(item.get("name") or "") for item in assets],
                   "story_title": story_title, "speech_title": speech_title,
                   "task_types": list(dict.fromkeys(str(task.get("type") or task["kind"]) for task in tasks)),
                   "excerpt": excerpt[:180], "plan_revision": int(session["plan_revision"] or 0),
                   "workspace": session["workspace"], "state": "running" if sid in self.sessions._active else "idle"}
        result = {key: session[key] for key in ("session_id", "workspace", "created_at", "plan_revision")}
        result.update(title=session.get("title") or excerpt[:120] or "新作品", custom_title=session.get("title") or "",
                      archived=int(session.get("archived") or 0), index_revision=int(session.get("index_revision") or 1),
                      updated_at=max(session["updated_at"], session.get("index_updated_at") or ""),
                      state=summary["state"], busy=busy, summary=summary)
        if detail:
            from .creation_brief import CreationBriefService

            resources = self._resources(sid)
            canvas_snapshots = []
            if session["workspace"] == "agent" and not session["archived"]:
                canvas_snapshots = [self._canvas_store().snapshot(sid, row["canvas_id"], sid)
                    for row in self.db.query("SELECT canvas_id FROM creation_canvases WHERE session_id=? ORDER BY canvas_id", (sid,))]
            canvases = [snapshot["document"] for snapshot in canvas_snapshots if snapshot and not snapshot["archived"]]
            canvas_history = {snapshot["canvas_id"]: snapshot["history"] for snapshot in canvas_snapshots if snapshot}
            result.update(tasks=tasks, canvases=canvases, canvas_history=canvas_history,
                snapshot={"session": {key: session[key] for key in ("session_id", "workspace", "plan_revision")},
                "manifest": manifest, "plan": plan, "story_draft": story, "speech_draft": speech,
                "subtitle_draft": subtitle, "precut_draft": precut,
                "creation_brief": CreationBriefService(self.sessions).get(sid)}, activity={"busy": busy, "task_count": len(tasks)},
                pending_items=self._pending(sid), resources=resources,
                lineage=self._lineage(session, plan, tasks, resources))
        return result

    def list(self, *, query="", archived=False, limit=100):
        limit = max(1, min(200, int(limit or 100)))
        q = " ".join(str(query or "").split()).casefold()[:200]
        result, offset = [], 0
        while len(result) < limit:
            rows = self.db.query("""
                SELECT s.*,i.title,i.archived,i.revision AS index_revision,i.updated_at AS index_updated_at,
                  st.document_json AS story_json,sp.document_json AS speech_json,p.plan AS plan_json,
                  sh.current_revision AS subtitle_revision,ph.current_revision AS precut_revision,
                  (SELECT text FROM agent_session_messages m WHERE m.session_id=s.session_id AND role='user'
                   ORDER BY ts DESC,rowid DESC LIMIT 1) AS latest_user,
                  (SELECT COUNT(*) FROM agent_submission_intents x WHERE x.session_id=s.session_id AND task_id<>'') AS task_count,
                  (SELECT GROUP_CONCAT(DISTINCT kind) FROM agent_submission_intents x WHERE x.session_id=s.session_id) AS task_types,
                  EXISTS(SELECT 1 FROM agent_session_confirmations x WHERE x.session_id=s.session_id
                         AND state IN ('pending','submitting','unknown')) AS pending_confirmation,
                  EXISTS(SELECT 1 FROM agent_submission_intents x WHERE x.session_id=s.session_id
                         AND state IN ('pending','unknown')) AS pending_intent,
                  EXISTS(SELECT 1 FROM agent_precut_semantic_reviews x WHERE x.session_id=s.session_id
                         AND state IN ('pending_confirmation','running')) AS semantic_busy,
                  EXISTS(SELECT 1 FROM agent_story_generations x WHERE x.session_id=s.session_id
                         AND status IN ('submitting','unknown','queued','running')) AS story_busy,
                  EXISTS(SELECT 1 FROM agent_speech_generations x WHERE x.session_id=s.session_id
                         AND status IN ('submitting','unknown','queued','running')) AS speech_busy
                FROM agent_sessions s LEFT JOIN project_space_index i ON i.session_id=s.session_id
                LEFT JOIN agent_session_story_heads sth ON sth.session_id=s.session_id
                LEFT JOIN agent_session_story_revisions st ON st.session_id=s.session_id AND st.revision=sth.current_revision
                LEFT JOIN agent_session_speech_heads sph ON sph.session_id=s.session_id
                LEFT JOIN agent_session_speech_revisions sp ON sp.session_id=s.session_id AND sp.revision=sph.current_revision
                LEFT JOIN agent_session_subtitle_heads sh ON sh.session_id=s.session_id
                LEFT JOIN agent_session_precut_heads ph ON ph.session_id=s.session_id
                LEFT JOIN agent_session_plans p ON p.session_id=s.session_id AND p.plan_revision=s.plan_revision
                WHERE COALESCE(i.archived,0)=?
                ORDER BY MAX(s.updated_at,COALESCE(i.updated_at,'')) DESC,s.session_id LIMIT 100 OFFSET ?
                """, (int(bool(archived)), offset))
            if not rows:
                break
            ids = [row['session_id'] for row in rows]
            marks = ','.join('?' for _ in ids)
            subtitle_busy = set()
            for row in self.db.query(f"SELECT session_id,result FROM agent_session_idempotency WHERE session_id IN ({marks}) AND key LIKE 'subtitle:%'", tuple(ids)):
                if (_json(row['result'], {}) or {}).get('state') in ('unknown', 'submitting'):
                    subtitle_busy.add(row['session_id'])
            intent_tasks = {}
            active_tasks = set()
            for task_row in self.db.query(
                f"SELECT x.session_id,x.task_id,x.kind,t.state,t.type FROM agent_submission_intents x LEFT JOIN tasks t ON t.task_id=x.task_id "
                f"WHERE x.session_id IN ({marks}) AND x.task_id<>''", tuple(ids)):
                intent_tasks.setdefault(task_row['session_id'], set()).add(task_row['task_id'])
                if task_row['state'] in ('queued','running','cancelling'):
                    active_tasks.add(task_row['session_id'])
            binding_ids = [_json(row['task_binding'], {}) or {} for row in rows]
            binding_ids = [item['task_id'] for item in binding_ids if item.get('system') == 'v2' and item.get('task_id')]
            binding_active = set()
            if binding_ids:
                binding_marks = ','.join('?' for _ in binding_ids)
                binding_active = {row['task_id'] for row in self.db.query(
                    f"SELECT task_id FROM tasks WHERE task_id IN ({binding_marks}) AND state IN ('queued','running','cancelling')", tuple(binding_ids))}
            event_tasks = {}
            for event_row in self.db.query(f"SELECT session_id,payload FROM agent_session_events WHERE session_id IN ({marks}) AND event_type='execution_result'", tuple(ids)):
                event = _json(event_row['payload'], {}) or {}
                if event.get('task_id'):
                    event_tasks.setdefault(event_row['session_id'], {})[event['task_id']] = str(event.get('kind') or '')
            for raw in rows:
                row = dict(raw)
                sid = row['session_id']
                story, speech, plan = _json(row['story_json'], {}) or {}, _json(row['speech_json'], {}) or {}, _json(row['plan_json'], {}) or {}
                manifest = _json(row['asset_manifest'], {}) or {}
                names = [str(asset.get('name') or '') for asset in manifest.get('assets', [])]
                story_title, speech_title = str(story.get('title') or ''), str(speech.get('title') or '')
                excerpt = story_title or speech_title or row['latest_user'] or ''
                types = str(row['task_types'] or '').split(',') if row['task_types'] else []
                types = list(dict.fromkeys([*types, *event_tasks.get(sid, {}).values()]))
                kind = ('短剧/漫剧' if story else '口播配音' if speech else '真人精剪' if row['subtitle_revision'] or row['precut_revision'] else
                        '参考片复刻' if plan.get('mode') == 'shots' else '批量混剪' if plan else '自由创作')
                binding = _json(row['task_binding'], {}) or {}
                task_ids = set(event_tasks.get(sid, {})) | intent_tasks.get(sid, set())
                if binding.get('task_id'):
                    task_ids.add(binding['task_id'])
                busy = sid in self.sessions._active or sid in subtitle_busy or sid in active_tasks or binding.get('task_id') in binding_active or any(row[key] for key in
                    ('pending_confirmation','pending_intent','semantic_busy','story_busy','speech_busy'))
                summary = {'kind': kind, 'asset_count': len(names), 'task_count': len(task_ids), 'asset_names': names,
                           'story_title': story_title, 'speech_title': speech_title, 'task_types': types, 'excerpt': excerpt[:180],
                           'plan_revision': row['plan_revision'], 'workspace': row['workspace'], 'state': 'running' if sid in self.sessions._active else 'idle'}
                item = {key: row[key] for key in ('session_id','workspace','created_at','plan_revision')}
                item.update(title=row['title'] or excerpt[:120] or '新作品', custom_title=row['title'] or '',
                    archived=int(row['archived'] or 0), index_revision=int(row['index_revision'] or 1),
                    updated_at=max(row['updated_at'],row['index_updated_at'] or ''),state=summary['state'],busy=bool(busy),summary=summary)
                searchable = ' '.join((item['title'],story_title,speech_title,*names,*types,excerpt)).casefold()
                if not q or q in searchable:
                    result.append(item)
                    if len(result) == limit:
                        break
            offset += len(rows)
        return {'projects': result, 'count': len(result)}

    def detail(self, session_id):
        result = self._project(self._row(session_id), detail=True)
        from .project_copy_service import ProjectCopyService
        try:
            result['source_version'] = ProjectCopyService(self.ctx).version(session_id)
        except (ValueError, TypeError, AttributeError, RecursionError):
            result['source_version'] = ''
            result['lineage']['warnings'] = ['部分历史记录格式异常，复制版本暂不可用。']
        return result

    def asset(self, session_id, asset_id):
        manifest = _json(self._row(session_id).get("asset_manifest"), {}) or {}
        if not any(item.get("asset_id") == asset_id for item in manifest.get("assets", [])):
            raise SessionError("E_PROJECT_ASSET_NOT_FOUND", "该素材不属于当前作品", 404)
        item = self.ctx.assets.require(asset_id)
        return {**item, "exists": Path(item["path"]).is_file()}

    def task(self, session_id, task_id):
        project = self.detail(session_id)
        task = next((task for task in project["tasks"] if task["task_id"] == task_id and task["system"] == "v2"), None)
        if not task:
            raise SessionError("E_PROJECT_TASK_NOT_FOUND", "该任务不属于当前作品", 404)
        return self.ctx.manager.snapshot(task_id)

    def open(self, session_id, expected_revision, current_session_id=""):
        with self.sessions._lock, self.db.transaction():
            target = self._row(session_id)
            if target.get("archived"):
                raise SessionError("E_PROJECT_ARCHIVED", "请先恢复已归档作品", 409)
            if current_session_id and current_session_id != session_id and self._busy(self._row(current_session_id)):
                raise SessionError("E_PROJECT_BUSY", "当前作品存在待完成操作，请先处理后切换", 409)
            current = self.sessions.selected_session(target["workspace"])
            if current["session_id"] and current["session_id"] != session_id and self._busy(self._row(current["session_id"])):
                raise SessionError("E_PROJECT_BUSY", "当前作品存在待完成操作，请先处理后切换", 409)
            if current["session_id"] == session_id:
                if type(expected_revision) is not int or expected_revision != current["revision"]:
                    raise SessionError("E_SELECTION_CONFLICT", "作品选择已在其他窗口变更，请刷新", 409)
                return current
            return self.sessions.select_session(target["workspace"], session_id, expected_revision)

    def rename(self, session_id, title, revision):
        if not isinstance(title, str) or len(title) > 120:
            raise SessionError("E_PROJECT_TITLE", "作品标题须为不超过 120 字的文字")
        title = " ".join(title.split())
        return self._change(session_id, {"title": title}, revision)

    def archive(self, session_id, archived, revision):
        if type(archived) is not bool:
            raise SessionError("E_PROJECT_REVISION", "作品状态无效", 409)
        return self._change(session_id, {"archived": int(archived)}, revision)

    def move(self, session_id, workspace, revision, client_request_id):
        from .agent_session_service import WORKSPACES
        if workspace not in WORKSPACES:
            raise SessionError("E_WORKSPACE", "工作区不受支持", 422)
        if not isinstance(client_request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", client_request_id):
            raise SessionError("E_PROJECT_REQUEST_ID", "请提供有效的移动请求编号", 422)
        if type(revision) is not int or revision < 1:
            raise SessionError("E_PROJECT_REVISION", "请读取当前作品版本后再移动", 409)
        with self.sessions._lock, self.db.transaction():
            session = self._row(session_id)
            if int(session.get("index_revision") or 1) != revision:
                raise SessionError("E_PROJECT_REVISION_CONFLICT", "作品已在其他窗口更新，请刷新后重试", 409)
            previous = session["workspace"]
            if previous == workspace:
                return self.detail(session_id)
            if self._busy(session):
                raise SessionError("E_PROJECT_BUSY", "当前作品存在待完成操作，暂不能移动", 409)
            stamp = now_iso()
            self.db.execute("INSERT OR IGNORE INTO project_space_index(session_id,title,archived,revision,created_at,updated_at) "
                            "VALUES(?,'',0,1,?,?)", (session_id, stamp, stamp))
            self.db.execute("UPDATE project_space_index SET revision=revision+1,updated_at=? WHERE session_id=?",
                            (stamp, session_id))
            self.db.execute("UPDATE agent_sessions SET workspace=?,updated_at=? WHERE session_id=? AND workspace=?",
                            (workspace, stamp, session_id, previous))
            self.db.execute("UPDATE agent_session_selection SET session_id='',revision=revision+1 WHERE session_id=?",
                            (session_id,))
        self.sessions.append_event(session_id, "", "session_moved", {
            "from": previous, "to": workspace, "client_request_id": client_request_id})
        return self.detail(session_id)

    DELETE_TABLES = (
        "agent_sentence_documents",
        "agent_session_knowledge_heads",
        "agent_session_knowledge_revisions",
        "project_evidence_sources",
        "agent_session_brief_heads",
        "agent_session_brief_revisions",
        "agent_session_events",
        "agent_session_messages",
        "agent_session_plans",
        "agent_session_confirmations",
        "agent_session_idempotency",
        "agent_submission_intents",
        "agent_session_story_heads",
        "agent_session_story_revisions",
        "agent_session_speech_heads",
        "agent_session_speech_revisions",
        "agent_session_subtitle_heads",
        "agent_session_subtitle_revisions",
        "agent_session_subtitle_jobs",
        "agent_session_precut_heads",
        "agent_session_precut_revisions",
        "agent_precut_semantic_reviews",
        "agent_story_generations",
        "agent_story_generation_adoptions",
        "agent_story_media_assets",
        "agent_speech_generations",
        "agent_speech_generation_adoptions",
        "agent_speech_audio_assets",
        "project_task_references",
        "skill_run_snapshots",
    )

    def delete(self, session_id, revision, client_request_id):
        if not isinstance(client_request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", client_request_id):
            raise SessionError("E_PROJECT_REQUEST_ID", "请提供有效的删除请求编号", 422)
        if type(revision) is not int or revision < 1:
            raise SessionError("E_PROJECT_REVISION", "请读取当前作品版本后再删除", 409)
        with self.sessions._lock, self.db.transaction():
            receipt = self.db.query_one(
                "SELECT client_request_id,source_revision,snapshot_json FROM project_delete_receipts "
                "WHERE session_id=?", (session_id,))
            if receipt:
                if receipt["client_request_id"] != client_request_id:
                    raise SessionError("E_PROJECT_DELETED", "作品已永久删除", 410)
                return {"session_id": session_id, "deleted": True,
                        "client_request_id": client_request_id, "replay": True}
            session = self._row(session_id)
            if int(session.get("index_revision") or 1) != revision:
                raise SessionError("E_PROJECT_REVISION_CONFLICT", "作品已在其他窗口更新，请刷新后重试", 409)
            if self._busy(session):
                raise SessionError("E_PROJECT_BUSY", "当前作品存在待完成操作，暂不能删除", 409)
            selected = self.db.query_one(
                "SELECT workspace FROM agent_session_selection WHERE session_id=?", (session_id,))
            if selected:
                raise SessionError("E_PROJECT_SELECTED", "请先切换到其他作品再永久删除", 409)
            self.db.execute("UPDATE agent_session_selection SET session_id='',revision=revision+1 WHERE session_id=?",
                            (session_id,))
            snapshot = json.dumps({
                "title": session.get("title") or "",
                "workspace": session["workspace"],
                "index_revision": int(session.get("index_revision") or 1),
                "plan_revision": int(session.get("plan_revision") or 0),
                "asset_ids": [item.get("asset_id") for item in
                              (_json(session.get("asset_manifest"), {}) or {}).get("assets", [])],
                "tasks": [task["task_id"] for task in self._tasks(session, check_files=False)],
                "copied_from": next((row["source_session_id"] for row in self.db.query(
                    "SELECT source_session_id FROM project_copy_receipts WHERE target_session_id=?",
                    (session_id,))), ""),
                "copied_to": [row["target_session_id"] for row in self.db.query(
                    "SELECT target_session_id FROM project_copy_receipts WHERE source_session_id=?",
                    (session_id,))],
            }, ensure_ascii=False)
            self.db.execute("INSERT INTO project_delete_receipts(session_id,client_request_id,source_revision,"
                            "snapshot_json,created_at) VALUES(?,?,?,?,?)",
                            (session_id, client_request_id, revision, snapshot, now_iso()))
            self.db.execute("DELETE FROM project_copy_receipts WHERE source_session_id=? OR target_session_id=?",
                            (session_id, session_id))
            self.db.execute("DELETE FROM project_copy_versions WHERE source_session_id=?", (session_id,))
            self.db.execute("DELETE FROM project_copy_resource_maps WHERE source_session_id=? OR target_session_id=?",
                            (session_id, session_id))
            for table in self.DELETE_TABLES:
                self.db.execute(f"DELETE FROM {table} WHERE session_id=?", (session_id,))
            self._canvas_store().delete_session(self.db, session_id)
            self.db.execute("DELETE FROM project_space_index WHERE session_id=?", (session_id,))
            self.db.execute("DELETE FROM agent_sessions WHERE session_id=?", (session_id,))
        return {"session_id": session_id, "deleted": True, "client_request_id": client_request_id}

    def _change(self, session_id, values, revision):
        if type(revision) is not int or revision < 1:
            raise SessionError("E_PROJECT_REVISION", "请读取当前作品版本后再保存", 409)
        with self.sessions._lock, self.db.transaction():
            session = self._row(session_id)
            if int(session.get("index_revision") or 1) != revision:
                raise SessionError("E_PROJECT_REVISION_CONFLICT", "作品已在其他窗口更新，请刷新后重试", 409)
            if values.get("archived") and self._busy(session):
                raise SessionError("E_PROJECT_BUSY", "当前作品存在待完成操作，暂不能归档", 409)
            stamp = now_iso()
            self.db.execute("INSERT OR IGNORE INTO project_space_index(session_id,title,archived,revision,created_at,updated_at) "
                            "VALUES(?,'',0,1,?,?)", (session_id, stamp, stamp))
            key = next(iter(values))
            self.db.execute(f"UPDATE project_space_index SET {key}=?,revision=revision+1,updated_at=? WHERE session_id=?",
                            (values[key], stamp, session_id))
            if values.get("archived"):
                self.db.execute("UPDATE agent_session_selection SET session_id='',revision=revision+1 WHERE session_id=?", (session_id,))
        return self.detail(session_id)
