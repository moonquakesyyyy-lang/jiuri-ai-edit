"""Subtitle-bound semantic suggestions and one confirmed asynchronous analysis."""
from __future__ import annotations

from copy import deepcopy
from contextlib import ExitStack
import json
import hashlib
import threading
import uuid

from .precut_document import _digest, _fingerprint, _identifier, _now, _revision, verified_precut_source, PrecutDocumentError
from .media_fingerprint import create_source_binding, MediaFingerprintError

MAX_CUES = 2000
MAX_TEXT_CHARS = 30000
MAX_CANDIDATES = 100
MAX_RESPONSE_BYTES = 256 * 1024
TOOL_NAMES = frozenset({"prepare_semantic_review", "observe_semantic_review"})
CATEGORIES = frozenset({"filler", "repetition", "false_start"})


def _error(code, message, status=422):
    from .agent_session_service import SessionError
    return SessionError(code, message, status)


def subtitle_binding(subtitle):
    if not isinstance(subtitle, dict):
        return None
    payload = {key: subtitle.get(key) for key in ("document_id", "revision", "asset_id", "cues", "source_binding")}
    return {"document_id": subtitle.get("document_id"), "revision": subtitle.get("revision"),
            "digest": _digest(payload)}


def semantic_stale(candidate, subtitle):
    return candidate.get("source") == "semantic" and candidate.get("subtitle_binding") != subtitle_binding(subtitle)


def validate_retained_evidence(document, subtitle):
    accepted = [item for item in document.get("candidates", []) if item.get("decision") == "accept"]
    by_id = {cue["cue_id"]: cue for cue in (subtitle or {}).get("cues", [])}
    for item in accepted:
        if item.get("source") != "semantic":
            continue
        if semantic_stale(item, subtitle):
            raise _error("E_SEMANTIC_STALE", "已采纳语义候选的源字幕已变化，请撤销旧采纳或重新分析", 409)
        for cue_id in item.get("kept_cue_ids", []):
            cue = by_id.get(cue_id)
            if cue is None:
                raise _error("E_SEMANTIC_EVIDENCE", "保留修正句的源字幕证据已失效", 409)
            if any(cut.get("start", 0) < cue["end"] and cut.get("end", 0) > cue["start"] for cut in accepted):
                raise _error("E_SEMANTIC_KEEP_CONFLICT", "已采纳删除区间覆盖了应保留的修正句，请撤销冲突候选", 409)


def source_hash(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_proof(path):
    try:
        binding = create_source_binding(path)
    except MediaFingerprintError as exc:
        raise _error('E_SEMANTIC_STALE', '素材来源无法核验，请重新检测并核对字幕', 409) from exc
    media = binding['media']
    return {'fingerprint': {key: media[key] for key in ('path', 'size_bytes', 'mtime_ns')},
            'sha256': media['sha256']}


def check_proof(proof, fingerprint, sha256):
    if not proof or proof.get("fingerprint") != fingerprint or proof.get("sha256") != sha256:
        raise _error("E_SEMANTIC_STALE", "素材内容已变化，请重新核对语义候选", 409)


def validate_suggestions(raw, subtitle, review_id):
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise _error("E_SEMANTIC_RESPONSE_SIZE", "语义响应超过 256 KiB 上限")
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raise _error("E_SEMANTIC_RESPONSE", "语义响应必须为 JSON 对象") from None
    try:
        if len(json.dumps(raw, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise _error("E_SEMANTIC_RESPONSE_SIZE", "语义响应超过 256 KiB 上限")
    except (TypeError, ValueError, UnicodeError):
        raise _error("E_SEMANTIC_RESPONSE", "语义响应格式无效") from None
    if not isinstance(raw, dict) or set(raw) != {"candidates"} or not isinstance(raw["candidates"], list):
        raise _error("E_SEMANTIC_RESPONSE", "语义响应只允许 candidates 列表")
    if len(raw["candidates"]) > MAX_CANDIDATES:
        raise _error("E_SEMANTIC_RESPONSE_SIZE", "单次分析最多返回 100 个候选")
    cues = subtitle["cues"]
    positions = {cue["cue_id"]: index for index, cue in enumerate(cues)}

    def evidence(ids, quotes, required=True):
        if not isinstance(ids, list) or not isinstance(quotes, list) or len(ids) != len(quotes):
            raise _error("E_SEMANTIC_EVIDENCE", "候选字幕编号和原文证据不匹配")
        if not ids and not required:
            return []
        if not ids or any(not isinstance(i, str) or i not in positions for i in ids) or len(set(ids)) != len(ids):
            raise _error("E_SEMANTIC_EVIDENCE", "候选必须引用已保存字幕的有效编号")
        indices = [positions[i] for i in ids]
        if indices != list(range(indices[0], indices[0] + len(indices))):
            raise _error("E_SEMANTIC_EVIDENCE", "候选须引用按顺序连续的完整字幕")
        selected = [cues[i] for i in indices]
        if any(not isinstance(q, str) or q != cue["text"] for q, cue in zip(quotes, selected)):
            raise _error("E_SEMANTIC_EVIDENCE", "候选引文须逐字匹配完整源字幕")
        return selected

    result, deleted, retained, signatures = [], set(), set(), set()
    fields = {"cue_ids", "exact_quotes", "category", "explanation", "kept_cue_ids", "kept_exact_quotes"}
    binding = subtitle_binding(subtitle)
    for index, item in enumerate(raw["candidates"]):
        if not isinstance(item, dict) or set(item) != fields:
            raise _error("E_SEMANTIC_RESPONSE", "候选字段不符合语义证据契约")
        category = item["category"]
        explanation = item["explanation"]
        if not isinstance(category, str) or category not in CATEGORIES:
            raise _error("E_SEMANTIC_CATEGORY", "候选类别须为赘词、重复或重说")
        if not isinstance(explanation, str) or not explanation.strip() or len(explanation) > 1000:
            raise _error("E_SEMANTIC_RESPONSE", "候选说明须为 1 到 1000 字")
        selected = evidence(item["cue_ids"], item["exact_quotes"])
        kept = evidence(item["kept_cue_ids"], item["kept_exact_quotes"], category != "filler")
        if category == "filler" and kept:
            raise _error("E_SEMANTIC_EVIDENCE", "赘词候选的保留修正句证据须为空")
        signature = tuple(item["cue_ids"])
        if signature in signatures:
            raise _error("E_SEMANTIC_EVIDENCE", "语义候选重复引用相同删除区间")
        signatures.add(signature)
        deleted.update(item["cue_ids"])
        retained.update(item["kept_cue_ids"])
        if selected[-1]["end"] - selected[0]["start"] <= .05:
            raise _error("E_SEMANTIC_EVIDENCE", "候选字幕区间须大于 0.05 秒")
        result.append({"candidate_id": "semantic_%s_%03d" % (review_id[-12:], index + 1),
            "source": "semantic", "analysis_id": review_id, "reason": category, "category": category,
            "explanation": explanation, "source_cue_ids": list(item["cue_ids"]),
            "source_quotes": list(item["exact_quotes"]), "kept_cue_ids": [cue["cue_id"] for cue in kept],
            "kept_quotes": [cue["text"] for cue in kept], "subtitle_binding": binding,
            "start": selected[0]["start"], "end": selected[-1]["end"],
            "duration": selected[-1]["end"] - selected[0]["start"], "decision": "pending"})
    if deleted & retained:
        raise _error("E_SEMANTIC_EVIDENCE", "保留的修正句不能同时列为删除候选")
    return result


class PrecutSemanticService:
    def __init__(self, sessions):
        self.sessions = sessions
        self.owner = uuid.uuid4().hex
        self.stopped = False
        self.threads = set()

    def shutdown(self):
        with self.sessions._lock, self.sessions.db.transaction():
            self.stopped = True
            for row in self.sessions.db.query("SELECT record_json FROM agent_precut_semantic_reviews WHERE state='running'"):
                record = json.loads(row["record_json"])
                if record.get("owner") == self.owner:
                    record.update(state="interrupted", error={"code": "E_SEMANTIC_INTERRUPTED",
                        "message": "应用关闭中断了语义分析；再次分析需重新核对费用"})
                    self._save(record)

    def _row(self, sid, review_id):
        self.sessions._row(sid)
        row = self.sessions.db.query_one("SELECT record_json FROM agent_precut_semantic_reviews "
            "WHERE session_id=? AND review_id=?", (sid, review_id))
        if row is None:
            raise _error("E_SEMANTIC_NOT_FOUND", "语义分析记录不属于当前会话", 404)
        return json.loads(row["record_json"])

    def _save(self, record):
        record["updated_at"] = _now()
        self.sessions.db.execute("UPDATE agent_precut_semantic_reviews SET state=?,record_json=?,updated_at=? "
            "WHERE session_id=? AND review_id=?", (record["state"], json.dumps(record, ensure_ascii=False),
            record["updated_at"], record["session_id"], record["review_id"]))

    def _recover(self, record):
        if record["state"] == "running" and record.get("owner") != self.owner:
            record.update(state="interrupted", error={"code": "E_SEMANTIC_INTERRUPTED",
                "message": "应用重启中断了语义分析；再次分析需重新核对费用"})
            self._save(record)
        return record

    @staticmethod
    def public(record):
        return {key: deepcopy(record[key]) for key in ("session_id", "review_id", "asset_id", "state", "base_revision",
            "subtitle_revision", "provider", "estimate", "confirmation_id", "created_at", "updated_at",
            "subtitle_binding", "error", "candidate_count", "precut_revision") if key in record}

    def list(self, sid):
        with self.sessions._lock:
            rows = self.sessions.db.query("SELECT record_json FROM agent_precut_semantic_reviews "
                "WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 30", (sid,))
            return [self.public(self._recover(json.loads(row["record_json"]))) for row in rows]

    def observe(self, sid, review_id):
        review_id = _identifier(review_id, "review_id")
        with self.sessions._lock:
            record = self._recover(self._row(sid, review_id))
            result = {"semantic_review": self.public(record)}
            if record["state"] == "succeeded":
                result["precut_draft"] = self.sessions._precut_documents().get(sid)
            return result

    def _context(self, sid, asset_id, subtitle_revision, base_revision):
        ss = self.sessions
        _, asset, path = ss._precut_documents()._session_asset(sid, asset_id)
        subtitle = ss._subtitle_documents().get(sid)
        if not subtitle or subtitle["asset_id"] != asset_id or subtitle["revision"] != subtitle_revision:
            raise _error("E_SEMANTIC_SUBTITLE_CONFLICT", "请保存并选择当前素材的最新字幕版本", 409)
        with verified_precut_source(path, subtitle.get('source_binding')) as binding:
            source_binding = binding
        cues = subtitle["cues"]
        chars = sum(len(cue["text"]) for cue in cues)
        if not cues or len(cues) > MAX_CUES or chars > MAX_TEXT_CHARS:
            raise _error("E_SEMANTIC_SCOPE", "单次语义分析须有 1–2000 条字幕且文字总数不超过 30000 字")
        from .precut_semantic_model import build_prompt
        build_prompt(cues)
        document = ss._precut_documents().get(sid)
        if (document["revision"] if document else 0) != base_revision:
            raise _error("E_PRECUT_REVISION_CONFLICT", "精剪候选已更新，请读取后重新准备分析", 409)
        if document and document["asset_id"] != asset_id:
            raise _error("E_PRECUT_ASSET_LOCKED", "精剪候选已绑定另一素材", 409)
        fingerprint = _fingerprint(path)
        if document and document["source_fingerprint"] != fingerprint:
            raise _error("E_PRECUT_SOURCE_CHANGED", "素材文件已变化，请重新检测候选", 409)
        if document:
            with verified_precut_source(path, document.get('source_binding')):
                pass
        return {"subtitle": subtitle, "subtitle_binding": subtitle_binding(subtitle),
                "source_binding": source_binding,
                "source_fingerprint": fingerprint, "source_duration": float(asset["duration"])}

    def _check_frozen(self, record, proof):
        try:
            context = self._context(record["session_id"], record["asset_id"], record["subtitle_revision"], record["base_revision"])
        except PrecutDocumentError as exc:
            raise _error('E_SEMANTIC_STALE', '语义来源证据已失效，请重新检测并核对字幕', 409) from exc
        if any(context[key] != record.get(key) for key in ("subtitle_binding", "source_fingerprint", "source_duration", "source_binding")):
            raise _error("E_SEMANTIC_STALE", "语义分析绑定的字幕或素材已变化，请重新准备", 409)
        check_proof(proof, context["source_fingerprint"], record["source_sha256"])
        return context

    def prepare(self, sid, args, run_id=""):
        from .precut_semantic_model import freeze_model
        asset_id = _identifier(args.get("asset_id"), "asset_id")
        request_id = _identifier(args.get("client_request_id"), "client_request_id")
        base = _revision(args.get("base_revision"), "base_revision")
        subtitle_revision = _revision(args.get("subtitle_revision"), "subtitle_revision")
        digest = _digest({"asset_id": asset_id, "base_revision": base, "subtitle_revision": subtitle_revision})
        ss = self.sessions
        with ss._lock:
            replay = ss.db.query_one("SELECT request_digest,record_json FROM agent_precut_semantic_reviews "
                "WHERE session_id=? AND client_request_id=?", (sid, request_id))
            if replay:
                if replay["request_digest"] != digest:
                    raise _error("E_SEMANTIC_IDEMPOTENCY", "同一请求编号提交了不同分析内容", 409)
                record = self._recover(json.loads(replay["record_json"]))
                return self._prepared_result(record)
            frozen_context = self._context(sid, asset_id, subtitle_revision, base)
        proof = source_proof(frozen_context["source_fingerprint"]["path"])
        model = freeze_model(ss)
        with ss._lock, ss.db.transaction(), ExitStack() as evidence:
            replay = ss.db.query_one("SELECT request_digest,record_json FROM agent_precut_semantic_reviews "
                "WHERE session_id=? AND client_request_id=?", (sid, request_id))
            if replay:
                if replay["request_digest"] != digest:
                    raise _error("E_SEMANTIC_IDEMPOTENCY", "同一请求编号提交了不同分析内容", 409)
                return self._prepared_result(json.loads(replay["record_json"]))
            context = self._context(sid, asset_id, subtitle_revision, base)
            evidence.enter_context(verified_precut_source(context['source_fingerprint']['path'], context['source_binding']))
            if context != frozen_context or context["source_fingerprint"] != proof["fingerprint"]:
                raise _error("E_SEMANTIC_STALE", "字幕或素材在核对期间发生变化，请重新准备", 409)
            stamp = _now()
            estimate = {"text_chars": sum(len(c["text"]) for c in context["subtitle"]["cues"]),
                "cue_count": len(context["subtitle"]["cues"]), "request_count": 1,
                "price_known": False, "cost": None, "currency": "CNY"}
            record = {"session_id": sid, "review_id": "semantic_" + uuid.uuid4().hex[:20],
                "client_request_id": request_id, "base_revision": base, "subtitle_revision": subtitle_revision,
                "asset_id": asset_id, "state": "pending_confirmation", "provider": model["public"], "model_snapshot": model,
                "estimate": estimate, "created_at": stamp, "updated_at": stamp, **context}
            record["source_sha256"] = proof["sha256"]
            confirmation_args = {key: record[key] for key in ("review_id", "asset_id") if key in record}
            confirmation_args.update(asset_id=asset_id, base_revision=base, subtitle_revision=subtitle_revision,
                estimate=estimate, provider=model["public"], source_digest=_digest(context), model_signature=model["signature"])
            confirmation = ss._create_confirmation(sid, run_id, "precut_semantic_analysis", confirmation_args)
            record["confirmation_id"] = confirmation["confirmation_id"]
            ss.db.execute("INSERT INTO agent_precut_semantic_reviews(session_id,review_id,client_request_id,"
                "request_digest,state,record_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (sid,
                record["review_id"], request_id, digest, record["state"], json.dumps(record, ensure_ascii=False), stamp, stamp))
            return {"semantic_review": self.public(record), "requires_confirmation": True, "confirmation": confirmation}

    def _prepared_result(self, record):
        row = self.sessions._confirmation_row(record["session_id"], record["confirmation_id"])
        row["args"] = json.loads(row["args"])
        return {"semantic_review": self.public(record), "requires_confirmation": row["state"] == "pending",
                "confirmation": {key: row[key] for key in ("confirmation_id", "action", "args", "digest", "state", "created_at", "expires_at")}}

    def preflight(self, sid, confirmation):
        from .precut_semantic_model import freeze_model
        args = json.loads(confirmation["args"])
        record = self._row(sid, args["review_id"])
        current = freeze_model(self.sessions)
        if current["signature"] != record["model_snapshot"]["signature"]:
            raise _error("E_SEMANTIC_MODEL_CHANGED", "对话模型档案已变化，请重新准备分析并核对费用", 409)
        return {**current, "source_proof": source_proof(record["source_fingerprint"]["path"])}

    def claim(self, sid, confirmation, args, capability):
        record = self._row(sid, args["review_id"])
        if record["confirmation_id"] != confirmation["confirmation_id"] or record["state"] != "pending_confirmation":
            raise _error("E_SEMANTIC_STATE", "语义分析确认已处理", 409)
        if not capability or capability["signature"] != record["model_snapshot"]["signature"]:
            raise _error("E_SEMANTIC_MODEL_CHANGED", "对话模型档案已变化，请重新核对费用", 409)
        self._check_frozen(record, capability.get("source_proof"))
        try:
            with self.sessions.db.transaction(), verified_precut_source(record['source_fingerprint']['path'], record.get('source_binding')):
                if self.stopped:
                    raise _error("E_SEMANTIC_INTERRUPTED", "应用正在关闭，请重新打开后准备分析", 409)
                record.update(state="running", owner=self.owner)
                self._save(record)
                changed = self.sessions.db.execute("UPDATE agent_session_confirmations SET state='submitting',decided_at=?,updated_at=? "
                    "WHERE session_id=? AND confirmation_id=? AND state='pending'", (_now(), _now(), sid, confirmation["confirmation_id"])).rowcount
                if changed != 1:
                    raise _error("E_CONFIRMATION_USED", "语义分析确认已处理", 409)
        except PrecutDocumentError as exc:
            raise _error('E_SEMANTIC_STALE', '确认期间素材来源已变化，请重新核对', 409) from exc
        return {"kind": "claimed", "action": "precut_semantic_analysis", "review_id": record["review_id"]}

    def reject(self, sid, args):
        record = self._row(sid, args["review_id"])
        record["state"] = "rejected"
        self._save(record)

    def submit(self, sid, review_id):
        record = self._row(sid, review_id)
        thread = threading.Thread(target=self._run, args=(sid, review_id), name="precut-semantic", daemon=True)
        try:
            self.threads.add(thread)
            thread.start()
        except Exception:
            record.update(state="interrupted", error={"code": "E_SEMANTIC_INTERRUPTED", "message": "分析线程未启动，请重新核对费用"})
            self._save(record)
        return {"semantic_review": self.public(record)}

    def _run(self, sid, review_id):
        from .precut_semantic_model import request_once
        ss = self.sessions
        try:
            with ss._lock:
                if self.stopped:
                    return
                record = self._row(sid, review_id)
            proof = source_proof(record["source_fingerprint"]["path"])
            with ss._lock, ss.db.transaction():
                if self.stopped:
                    return
                record = self._row(sid, review_id)
                if record["state"] != "running" or record.get("request_started"):
                    return
                self._check_frozen(record, proof)
                record["request_started"] = True
                self._save(record)
            raw = request_once(ss, record["model_snapshot"], record["subtitle"]["cues"], review_id)
            candidates = validate_suggestions(raw, record["subtitle"], review_id)
            for candidate in candidates:
                candidate["source_sha256"] = record["source_sha256"]
            proof = source_proof(record["source_fingerprint"]["path"])
            with ss._lock:
                if self.stopped:
                    return
            with ss._lock, ss.db.transaction():
                if self.stopped:
                    return
                self._check_frozen(record, proof)
                document = ss._precut_documents().merge_semantic(sid, record, candidates)
                record.update(state="succeeded", candidate_count=len(candidates), precut_revision=document["revision"])
                self._save(record)
                ss.append_event(sid, "", "semantic_review_updated", self.public(record))
        except Exception as exc:
            with ss._lock:
                if self.stopped:
                    return
            with ss._lock, ss.db.transaction():
                if self.stopped:
                    return
                record = self._row(sid, review_id)
                code = str(getattr(exc, "code", "E_SEMANTIC_INTERRUPTED"))
                unknown = code == "E_SEMANTIC_INTERRUPTED" or getattr(exc, "response_unknown", False) is True
                message = ("模型请求中断或结果未知；再次分析需重新核对费用" if unknown
                           else str(getattr(exc, "message", "语义分析未完成")))
                record.update(state="interrupted" if unknown else "failed",
                              error={"code": code, "message": message[:1000]})
                self._save(record)
                ss.append_event(sid, "", "semantic_review_updated", self.public(record))
        finally:
            self.threads.discard(threading.current_thread())
