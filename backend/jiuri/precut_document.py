"""静音候选文档：检测与逐项采纳决策的会话内版本化存储。"""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import contextmanager, ExitStack
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import threading
import uuid

from .engine.ffmpeg import EngineError, FFmpegRunner
from .remix_audio_api import _detect_silence
from .media_fingerprint import MediaFingerprintError, create_source_binding, verified_source_binding


_MAX_DURATION = 900.0
_MAX_TIMEOUT = 120.0
_MAX_PADDING = 0.5
_IDENTIFIER = re.compile(r"^[^\s\x00-\x1f\x7f]{1,128}$")
_DECISIONS = {"pending", "accept", "reject"}


class PrecutDocumentError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, detail: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail


def _error(code: str, message: str, status: int = 422, detail: str = ""):
    return PrecutDocumentError(code, message, status, detail)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(",", ":"))


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _identifier(value, field: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise _error("E_PRECUT_%s" % field.upper(), "%s 无效" % field)
    return value


def _revision(value, field: str = "revision") -> int:
    if type(value) is not int or value < 0 or value > 2**53 - 1:
        raise _error("E_PRECUT_REVISION", "%s 必须为安全非负整数" % field, 400)
    return value


def _number(value, field: str) -> float:
    if type(value) not in (int, float):
        raise _error("E_PRECUT_PARAM", "%s 必须为有限数值" % field, 400)
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise _error("E_PRECUT_PARAM", "%s 必须为有限数值" % field, 400) from None
    if not math.isfinite(result):
        raise _error("E_PRECUT_PARAM", "%s 必须为有限数值" % field, 400)
    return result


def _fingerprint(path: Path) -> dict:
    try:
        stat = path.stat()
    except OSError as exc:
        raise _error("E_PRECUT_SOURCE", "素材文件无法读取", 409, str(exc)) from None
    return {"path": str(path.resolve()), "size_bytes": int(stat.st_size),
            "mtime_ns": int(stat.st_mtime_ns)}


@contextmanager
def verified_precut_source(path, binding):
    if not binding:
        raise _error('E_PRECUT_SOURCE_UNVERIFIED', '精剪来源缺少内容证据，请重新检测或分析', 409)
    try:
        with verified_source_binding(path, binding) as verified:
            yield verified
    except MediaFingerprintError as exc:
        raise _error('E_PRECUT_SOURCE_CHANGED', '精剪来源已变化或证据无效，请重新检测并核对字幕', 409, exc.code) from exc


def _digest(payload: dict) -> str:
    return hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()


def _document(row) -> dict:
    return json.loads(row["document_json"])


class PrecutDocumentService:
    def __init__(self, ss):
        self.sessions = ss

    def _view(self, document, sid):
        if not any(item.get("source") == "semantic" for item in document.get("candidates", [])):
            return document
        from .precut_semantic import semantic_stale
        subtitle = self.sessions._subtitle_documents().get(sid)
        for item in document["candidates"]:
            if item.get("source") == "semantic":
                item["stale"] = semantic_stale(item, subtitle)
        return document

    def _session_asset(self, sid: str, asset_id: str) -> tuple[dict, dict, Path]:
        ss = self.sessions
        try:
            session = ss._row(sid)
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                raise _error("E_PRECUT_SESSION_NOT_FOUND", "会话不存在", 404) from None
            raise
        manifest = session.get("asset_manifest") or {}
        listed = next((item for item in manifest.get("assets") or []
                       if isinstance(item, dict) and item.get("asset_id") == asset_id), None)
        if listed is None:
            raise _error("E_PRECUT_ASSET_SCOPE", "素材不属于当前会话素材清单", 409)
        try:
            asset = ss.ctx.assets.require(asset_id)
        except (EngineError, OSError) as exc:
            raise _error("E_PRECUT_ASSET", "素材已不可用，请重新导入", 409, str(exc)) from None
        path = Path(str(asset.get("path") or "")).resolve()
        listed_path = str(listed.get("path") or "").strip()
        if listed_path:
            try:
                if Path(listed_path).resolve(strict=True) != path:
                    raise _error("E_PRECUT_ASSET_SCOPE", "会话素材路径与素材库记录不一致", 409)
            except OSError:
                raise _error("E_PRECUT_SOURCE", "会话素材路径已失效", 409) from None
        duration = _number(asset.get("duration"), "source_duration")
        if duration <= 0 or duration > _MAX_DURATION:
            raise _error("E_PRECUT_DURATION", "素材时长必须大于 0 且不超过 900 秒", 422)
        if not asset.get("has_audio") or not int(asset.get("width") or 0) or not int(asset.get("height") or 0):
            raise _error("E_PRECUT_MEDIA", "素材必须同时包含视频和音频", 422)
        if not path.is_file():
            raise _error("E_PRECUT_SOURCE", "素材文件已被移动或删除", 409)
        return session, asset, path

    def get(self, sid: str, revision: int | None = None) -> dict | None:
        if revision is not None:
            revision = _revision(revision)
        if revision is None:
            row = self.sessions.db.query_one(
                "SELECT r.document_json FROM agent_sessions s "
                "LEFT JOIN agent_session_precut_heads h ON h.session_id=s.session_id "
                "LEFT JOIN agent_session_precut_revisions r ON r.session_id=h.session_id "
                "AND r.revision=h.current_revision WHERE s.session_id=?", (sid,))
            if row is None:
                raise _error("E_PRECUT_SESSION_NOT_FOUND", "会话不存在", 404)
            return self._view(_document(row), sid) if row["document_json"] else None
        row = self.sessions.db.query_one(
            "SELECT r.document_json FROM agent_sessions s "
            "LEFT JOIN agent_session_precut_revisions r ON r.session_id=s.session_id "
            "AND r.revision=? WHERE s.session_id=?", (revision, sid))
        if row is None:
            raise _error("E_PRECUT_SESSION_NOT_FOUND", "会话不存在", 404)
        if not row["document_json"]:
            raise _error("E_PRECUT_NOT_FOUND", "指定精剪文档版本不存在", 404)
        return self._view(_document(row), sid)

    def _replay(self, tx, sid: str, request_id: str, digest: str) -> dict | None:
        row = tx.query_one("SELECT request_digest,document_json FROM agent_session_precut_revisions "
                           "WHERE session_id=? AND client_request_id=?", (sid, request_id))
        if row is None:
            return None
        if row["request_digest"] != digest:
            raise _error("E_PRECUT_IDEMPOTENCY", "同一请求编号提交了不同内容", 409)
        return json.loads(row["document_json"])

    def _write(self, tx, sid: str, document: dict, request_id: str, digest: str,
               base: int, asset_id: str, run_id: str) -> dict:
        stamp = document["updated_at"]
        tx.execute("INSERT INTO agent_session_precut_revisions(session_id,revision,document_id,"
                   "client_request_id,request_digest,document_json,created_at) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (sid, document["revision"], document["document_id"], request_id,
                    digest, _json(document), document["created_at"]))
        head = tx.query_one("SELECT current_revision FROM agent_session_precut_heads WHERE session_id=?", (sid,))
        if head is None:
            tx.execute("INSERT INTO agent_session_precut_heads(session_id,document_id,asset_id,"
                       "current_revision,updated_at) VALUES(?,?,?,?,?)",
                       (sid, document["document_id"], asset_id, document["revision"], stamp))
        else:
            changed = tx.execute("UPDATE agent_session_precut_heads SET current_revision=?,updated_at=? "
                                 "WHERE session_id=? AND current_revision=?",
                                 (document["revision"], stamp, sid, base)).rowcount
            if changed != 1:
                raise _error("E_PRECUT_REVISION_CONFLICT", "精剪文档版本已更新，请读取当前版本后重试", 409)
        self.sessions.append_event(sid, run_id, "precut_draft_updated",
                                   {"document_id": document["document_id"], "asset_id": asset_id,
                                    "revision": document["revision"],
                                    "candidate_count": len(document["candidates"])})
        return document

    def detect(self, sid: str, asset_id: str, noise_db: float, min_silence: float,
               padding_seconds: float, base_revision: int, client_request_id: str,
               run_id: str = "") -> dict:
        asset_id = _identifier(asset_id, "asset_id")
        request_id = _identifier(client_request_id, "client_request_id")
        base = _revision(base_revision, "base_revision")
        noise = _number(noise_db, "noise_db")
        minimum = _number(min_silence, "min_silence")
        padding = _number(padding_seconds, "padding_seconds")
        if not -100 <= noise <= 0 or not 0 < minimum <= _MAX_DURATION or not 0 <= padding <= _MAX_PADDING:
            raise _error("E_PRECUT_PARAM", "min_silence 必须大于 0，padding_seconds 须在 0 到 0.5 之间", 400)
        request = {"asset_id": asset_id, "noise_db": noise, "min_silence": minimum,
                   "padding_seconds": padding, "base_revision": base}
        digest = _digest(request)
        ss = self.sessions
        with ss._lock:
            locks = getattr(ss, "_precut_detection_locks", None)
            if locks is None:
                locks = {}
                ss._precut_detection_locks = locks
            lock_key = (sid, request_id)
            entry = locks.setdefault(lock_key, {"lock": threading.Lock(), "users": 0})
            entry["users"] += 1
        try:
            with entry["lock"]:
                return self._detect_once(sid, asset_id, noise, minimum, padding, base,
                                         request_id, digest, run_id)
        finally:
            with ss._lock:
                entry["users"] -= 1
                if entry["users"] == 0 and locks.get(lock_key) is entry:
                    locks.pop(lock_key, None)

    def _detect_once(self, sid, asset_id, noise, minimum, padding, base,
                     request_id, digest, run_id):
        ss = self.sessions
        with ss._lock:
            with ss.db.transaction() as tx:
                replay = self._replay(tx, sid, request_id, digest)
                if replay is not None:
                    return replay
                ss._row(sid)
                head = tx.query_one("SELECT * FROM agent_session_precut_heads WHERE session_id=?", (sid,))
                current = int(head["current_revision"]) if head else 0
                if current != base:
                    raise _error("E_PRECUT_REVISION_CONFLICT", "精剪文档版本已更新，请读取当前版本后重试", 409)
                if head is not None and head["asset_id"] != asset_id:
                    raise _error("E_PRECUT_ASSET_LOCKED", "当前精剪文档已绑定另一素材，请在新会话中处理", 409)
        _session, asset, path = self._session_asset(sid, asset_id)
        before = _fingerprint(path)
        try:
            source_binding = create_source_binding(path)
            runner = FFmpegRunner(timeout=_MAX_TIMEOUT)
            segments = _detect_silence(runner, path, noise, minimum, timeout=_MAX_TIMEOUT)
            with verified_precut_source(path, source_binding):
                pass
        except MediaFingerprintError as exc:
            raise _error('E_PRECUT_SOURCE_CHANGED', '检测来源无法核验，请重新检测', 409, exc.code) from exc
        except (EngineError, OSError, TimeoutError, subprocess.TimeoutExpired) as exc:
            raise _error("E_PRECUT_DETECT", "静音检测失败", 422, str(exc)) from None
        after = _fingerprint(path)
        if before != after:
            raise _error("E_PRECUT_SOURCE_CHANGED", "检测期间素材文件发生变化，请重试", 409)
        duration = float(asset.get("duration") or 0.0)
        if not isinstance(segments, list):
            raise _error("E_PRECUT_DETECT", "静音检测结果无效", 422)
        normalized = []
        for segment in segments:
            try:
                raw_start, raw_end = float(segment["start"]), float(segment["end"])
            except (KeyError, TypeError, ValueError):
                raise _error("E_PRECUT_DETECT", "静音检测结果无效", 422) from None
            if not math.isfinite(raw_start) or not math.isfinite(raw_end) or raw_end <= raw_start:
                raise _error("E_PRECUT_DETECT", "静音检测结果无效", 422)
            if raw_end <= 0 or raw_start >= duration:
                continue
            normalized.append((raw_start, raw_end))
        normalized.sort(key=lambda item: (item[0], item[1]))
        merged = []
        for start, end in normalized:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        candidates = []
        for raw_start, raw_end in merged:
            start, end = max(0.0, raw_start + padding), min(duration, raw_end - padding)
            if end - start <= 0.05 + 1e-9:
                continue
            candidates.append({"candidate_id": "silence_%04d" % (len(candidates) + 1),
                               "detected_start": raw_start, "detected_end": raw_end,
                               "start": start, "end": end, "duration": end - start,
                               "reason": "silence", "decision": "pending"})
        stamp = _now()
        document = {"document_id": (head["document_id"] if head else "precut_" + uuid.uuid4().hex[:20]),
                    "session_id": sid, "asset_id": asset_id, "revision": base + 1,
                    "source_fingerprint": before, "source_binding": source_binding, "source_duration": duration,
                    "detector": {"name": "ffmpeg_silencedetect", "noise_db": noise,
                                  "min_silence": minimum, "padding_seconds": padding},
                    "candidates": candidates, "created_at": stamp, "updated_at": stamp}
        with ss._lock, ss.db.transaction() as tx:
            replay = self._replay(tx, sid, request_id, digest)
            if replay is not None:
                return replay
            head = tx.query_one("SELECT * FROM agent_session_precut_heads WHERE session_id=?", (sid,))
            current = int(head["current_revision"]) if head else 0
            if current != base or (head is not None and head["asset_id"] != asset_id):
                raise _error("E_PRECUT_REVISION_CONFLICT", "精剪文档版本已更新，请读取当前版本后重试", 409)
            _session, current_asset, current_path = self._session_asset(sid, asset_id)
            if (_fingerprint(current_path) != before
                    or float(current_asset["duration"]) != duration):
                raise _error("E_PRECUT_SOURCE_CHANGED", "检测期间素材文件发生变化，请重试", 409)
            with verified_precut_source(current_path, source_binding):
                return self._write(tx, sid, document, request_id, digest, base, asset_id, run_id)

    def decide(self, sid: str, base_revision: int, decisions: list[dict],
               client_request_id: str, run_id: str = "") -> dict:
        base = _revision(base_revision, "base_revision")
        request_id = _identifier(client_request_id, "client_request_id")
        if not isinstance(decisions, list):
            raise _error("E_PRECUT_DECISIONS", "decisions 必须为列表", 400)
        normalized = []
        seen = set()
        for item in decisions:
            if not isinstance(item, dict) or set(item) != {"candidate_id", "decision"}:
                raise _error("E_PRECUT_DECISIONS", "每项须包含 candidate_id 和 decision", 400)
            candidate_id = _identifier(item.get("candidate_id"), "candidate_id")
            decision = item.get("decision")
            if not isinstance(decision, str) or decision not in _DECISIONS or candidate_id in seen:
                raise _error("E_PRECUT_DECISIONS", "候选编号重复或决策值无效", 400)
            seen.add(candidate_id)
            normalized.append({"candidate_id": candidate_id, "decision": decision})
        digest = _digest({"base_revision": base, "decisions": normalized})
        ss = self.sessions
        with ss._lock:
            replay = self._replay(ss.db, sid, request_id, digest)
            if replay is not None:
                return replay
        proof = None
        snapshot = self.get(sid)
        if snapshot and any(candidate.get("source") == "semantic" and
                            any(item["candidate_id"] == candidate["candidate_id"] and item["decision"] == "accept"
                                for item in normalized) for candidate in snapshot.get("candidates", [])):
            from .precut_semantic import source_proof
            proof = source_proof(snapshot["source_fingerprint"]["path"])
        with ss._lock, ss.db.transaction() as tx, ExitStack() as evidence:
            replay = self._replay(tx, sid, request_id, digest)
            if replay is not None:
                return replay
            ss._row(sid)
            head = tx.query_one("SELECT * FROM agent_session_precut_heads WHERE session_id=?", (sid,))
            if head is None or int(head["current_revision"]) != base:
                raise _error("E_PRECUT_REVISION_CONFLICT", "精剪文档版本已更新，请读取当前版本后重试", 409)
            current = json.loads(tx.query_one(
                "SELECT document_json FROM agent_session_precut_revisions WHERE session_id=? AND revision=?",
                (sid, base))["document_json"])
            by_id = {candidate["candidate_id"]: candidate for candidate in current.get("candidates", [])}
            if any(item["candidate_id"] not in by_id for item in normalized):
                raise _error("E_PRECUT_CANDIDATE", "候选编号不存在", 400)
            from .precut_semantic import semantic_stale
            subtitle = ss._subtitle_documents().get(sid)
            if any(item["decision"] == "accept" and semantic_stale(by_id[item["candidate_id"]], subtitle)
                   for item in normalized):
                raise _error("E_SEMANTIC_STALE", "源字幕已变化，请重新分析后采纳语义候选", 409)
            accepted_semantic = [by_id[item["candidate_id"]] for item in normalized
                                 if item["decision"] == "accept" and by_id[item["candidate_id"]].get("source") == "semantic"]
            if accepted_semantic:
                from .precut_semantic import check_proof
                _, _, path = self._session_asset(sid, current["asset_id"])
                evidence.enter_context(verified_precut_source(path, current.get('source_binding')))
                evidence.enter_context(verified_precut_source(path, (subtitle or {}).get('source_binding')))
                for candidate in accepted_semantic:
                    try:
                        check_proof(proof, _fingerprint(path), candidate.get("source_sha256"))
                    except Exception as exc:
                        raise _error("E_SEMANTIC_STALE", "素材内容已变化，请重新分析后采纳语义候选", 409) from exc
            for item in normalized:
                by_id[item["candidate_id"]]["decision"] = item["decision"]
            from .precut_semantic import validate_retained_evidence
            try:
                validate_retained_evidence({"candidates": [candidate for candidate in by_id.values()
                    if not semantic_stale(candidate, subtitle)]}, subtitle)
            except Exception as exc:
                if getattr(exc, "code", "") == "E_SEMANTIC_KEEP_CONFLICT":
                    raise _error(exc.code, exc.message, exc.status) from exc
                raise _error(getattr(exc, "code", "E_SEMANTIC_EVIDENCE"), str(exc), 409) from exc
            stamp = _now()
            document = dict(current)
            document["revision"] = base + 1
            document["candidates"] = list(by_id.values())
            document["updated_at"] = stamp
            return self._write(tx, sid, document, request_id, digest, base, head["asset_id"], run_id)

    def merge_semantic(self, sid, review, candidates):
        """Append pending suggestions to the frozen current candidate revision."""
        from .precut_semantic import subtitle_binding
        ss = self.sessions
        base = review["base_revision"]
        request_id = "semantic:" + review["review_id"]
        digest = _digest({"review_id": review["review_id"], "candidates": candidates})
        with ss._lock, ss.db.transaction() as tx:
            replay = self._replay(tx, sid, request_id, digest)
            if replay is not None:
                return replay
            current = self.get(sid)
            if (current["revision"] if current else 0) != base:
                raise _error("E_PRECUT_REVISION_CONFLICT", "分析期间精剪候选已更新，请重新准备分析", 409)
            subtitle = ss._subtitle_documents().get(sid)
            if subtitle_binding(subtitle) != review["subtitle_binding"]:
                raise _error("E_SEMANTIC_STALE", "分析期间源字幕已更新，请重新准备分析", 409)
            _, asset, path = self._session_asset(sid, review["asset_id"])
            if _fingerprint(path) != review["source_fingerprint"] or float(asset["duration"]) != review["source_duration"]:
                raise _error("E_PRECUT_SOURCE_CHANGED", "分析期间素材已变化，请重新准备分析", 409)
            if current:
                with verified_precut_source(path, current.get('source_binding')):
                    pass
            stamp = _now()
            document = dict(current or {"document_id": "precut_" + uuid.uuid4().hex[:20],
                "session_id": sid, "asset_id": review["asset_id"], "source_fingerprint": review["source_fingerprint"],
                "source_duration": review["source_duration"], "source_binding": review.get('source_binding'),
                "detector": {"name": "semantic_subtitles",
                    "noise_db": -35, "min_silence": .4, "padding_seconds": .1},
                "created_at": stamp})
            previous = list((current or {}).get("candidates", []))
            for candidate in previous:
                candidate.pop("stale", None)
            document.update(revision=base + 1, candidates=previous + candidates, updated_at=stamp)
            with verified_precut_source(path, review.get('source_binding')):
                with verified_precut_source(path, (subtitle or {}).get('source_binding')):
                    return self._write(tx, sid, document, request_id, digest, base, review["asset_id"], "")
