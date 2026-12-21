"""Session-scoped access to the legacy local Whisper job."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any

from .agent_session_service import SessionError
from .legacy_api import LegacyAPIError, LegacyGateway
from .media_fingerprint import MediaFingerprintError, create_source_binding, validate_source_binding

LANGS = {"auto", "zh", "en", "ja", "ko", "fr", "de", "es", "ru", "pt"}
MODEL_SIZES = {"tiny", "base", "small"}
MEDIA_EXTS = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi",
    ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg",
}
MAX_SRT_BYTES = 2 * 1024 * 1024
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_JOB_ID_RE = re.compile(r"^[^/\\\x00-\x1f]{1,128}$")
_REQUEST_ID_RE = re.compile(r"^[^/\\\x00-\x1f]{1,128}$")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _body_digest(asset_id: str, lang: str, model_size: str) -> str:
    return hashlib.sha256(_canonical_json({
        "asset_id": asset_id,
        "lang": lang,
        "model_size": model_size,
    }).encode("utf-8")).hexdigest()


def _is_reparse(path: Path) -> bool:
    try:
        stat = path.lstat()
    except OSError:
        return False
    return bool(
        getattr(stat, "st_file_attributes", 0)
        & FILE_ATTRIBUTE_REPARSE_POINT
    )


def _safe_local_file(raw: str, *, suffix: str | None = None) -> Path:
    text = str(raw or "").strip()
    if not text or "\x00" in text or PureWindowsPath(text).drive.startswith("\\\\"):
        raise SessionError("E_SUBTITLE_PATH", "字幕媒体路径无效", 400)
    initial = Path(text)
    if initial.is_symlink() or _is_reparse(initial):
        raise SessionError("E_SUBTITLE_PATH", "字幕媒体不能使用符号链接或重解析点", 400)
    try:
        resolved = initial.resolve(strict=True)
    except OSError as error:
        raise SessionError(
            "E_SUBTITLE_ASSET_MISSING",
            "字幕媒体文件不存在或无法解析",
            404,
        ) from error
    if resolved.is_symlink() or _is_reparse(resolved) or not resolved.is_file():
        raise SessionError("E_SUBTITLE_PATH", "字幕媒体不是安全的本地文件", 400)
    if suffix and resolved.suffix.lower() != suffix:
        raise SessionError("E_SUBTITLE_PATH", f"字幕文件必须是 {suffix}", 400)
    return resolved


class SubtitleTranscriptionService:
    def __init__(self, session_service, gateway=None):
        self.sessions = session_service
        self.gateway = gateway or LegacyGateway(session_service.ctx)

    def _session_asset(self, session_id: str, asset_id: str) -> tuple[dict, dict, Path]:
        session = self.sessions._row(session_id)
        manifest = session.get("asset_manifest") or {}
        manifest_asset = next(
            (
                item
                for item in manifest.get("assets") or []
                if isinstance(item, dict) and str(item.get("asset_id") or "") == asset_id
            ),
            None,
        )
        if manifest_asset is None:
            raise SessionError(
                "E_SUBTITLE_ASSET_SCOPE",
                "素材不属于当前会话素材清单",
                409,
            )
        asset = self.sessions.ctx.assets.require(asset_id)
        input_path = _safe_local_file(str(asset.get("path") or ""))
        if input_path.suffix.lower() not in MEDIA_EXTS:
            raise SessionError("E_SUBTITLE_MEDIA", "仅支持视频或音频素材", 400)
        manifest_path = str(manifest_asset.get("path") or "").strip()
        if manifest_path:
            try:
                resolved_manifest = Path(manifest_path).resolve(strict=True)
            except OSError as error:
                raise SessionError(
                    "E_SUBTITLE_ASSET_MISSING",
                    "会话素材路径已失效",
                    409,
                ) from error
            if resolved_manifest != input_path:
                raise SessionError(
                    "E_SUBTITLE_ASSET_SCOPE",
                    "会话素材路径与素材库记录不一致",
                    409,
                )
        if asset.get("has_audio") is False:
            raise SessionError("E_SUBTITLE_NO_AUDIO", "素材没有音频流，无法转写", 409)
        return session, asset, input_path

    def _mapping(self, session_id: str, job_id: str) -> dict:
        row = self.sessions.db.query_one(
            "SELECT session_id, job_id, asset_id, input_path, created_at"
            " FROM agent_session_subtitle_jobs"
            " WHERE session_id = ? AND job_id = ?",
            (session_id, job_id),
        )
        if row is None:
            raise SessionError(
                "E_SUBTITLE_JOB_NOT_FOUND",
                "当前会话没有这条字幕任务",
                404,
            )
        return dict(row)

    def _idempotency_key(self, request_id: str) -> str:
        return "subtitle:" + request_id

    @staticmethod
    def _intent_result(row: Any) -> dict:
        try:
            result = json.loads(row["result"])
        except (TypeError, ValueError, KeyError):
            return {}
        return result if isinstance(result, dict) else {}

    def _pending_intent(self, session_id: str, query=None) -> dict | None:
        database = query or self.sessions.db
        rows = database.query(
            "SELECT key, result, created_at FROM agent_session_idempotency"
            " WHERE session_id = ? AND key LIKE 'subtitle:%'"
            " ORDER BY rowid DESC",
            (session_id,),
        )
        for row in rows:
            result = self._intent_result(row)
            state = str(result.get("state") or "")
            if state not in ("unknown", "submitting"):
                continue
            item = {
                "state": state,
                "client_request_id": str(result.get("client_request_id") or ""),
                "asset_id": str(result.get("asset_id") or ""),
            }
            message = str(result.get("message") or "").strip()
            if message:
                item["message"] = message
            return item
        return None

    def _reserve_request(
        self,
        session_id: str,
        request_id: str,
        digest: str,
        asset_id: str,
    ) -> dict | None:
        with self.sessions._lock:
            with self.sessions.db.transaction() as tx:
                row = tx.query_one(
                    "SELECT body_digest, result FROM agent_session_idempotency"
                    " WHERE session_id = ? AND key = ?",
                    (session_id, self._idempotency_key(request_id)),
                )
                if row is not None:
                    if str(row["body_digest"]) != digest:
                        raise SessionError(
                            "E_SUBTITLE_IDEMPOTENCY",
                            "同一 client_request_id 提交了不同转写参数",
                            409,
                        )
                    try:
                        existing = json.loads(row["result"])
                    except (TypeError, ValueError):
                        existing = {}
                    if not isinstance(existing, dict):
                        existing = {}
                    if existing.get("state") == "unknown":
                        reason = str(existing.get("message") or "").strip()
                        raise SessionError(
                            "E_SUBTITLE_SUBMIT_UNKNOWN",
                            "上次转写提交结果未知；"
                            + (f"{reason}；" if reason else "请先核对原任务；")
                            + "系统不会自动重提",
                            409,
                        )
                    if existing.get("job_id"):
                        return {**existing, "duplicate": True}
                    if existing.get("state") not in ("failed", "done", "succeeded", "cancelled"):
                        raise SessionError(
                            "E_SUBTITLE_SUBMITTING",
                            "相同转写请求正在提交，请稍后查询",
                            409,
                        )
                    tx.execute(
                        "DELETE FROM agent_session_idempotency"
                        " WHERE session_id = ? AND key = ?",
                        (session_id, self._idempotency_key(request_id)),
                    )
                pending = self._pending_intent(session_id, tx)
                if pending is not None:
                    reason = str(pending.get("message") or "").strip()
                    subject = str(pending.get("client_request_id") or "")
                    raise SessionError(
                        "E_SUBTITLE_SUBMIT_UNKNOWN",
                        "本会话还有未核对的字幕提交"
                        + (f"（{subject}）" if subject else "")
                        + (f"：{reason}" if reason else "")
                        + "；请先核对原任务，系统不会自动重提",
                        409,
                    )
                tx.execute(
                    "INSERT INTO agent_session_idempotency("
                    "session_id,key,body_digest,result,created_at)"
                    " VALUES(?,?,?,?,?)",
                    (
                        session_id,
                        self._idempotency_key(request_id),
                        digest,
                        _canonical_json({
                            "state": "submitting",
                            "client_request_id": request_id,
                            "asset_id": asset_id,
                        }),
                        _now_iso(),
                    ),
                )
        return None

    def _set_idempotent_result(
        self,
        session_id: str,
        request_id: str,
        result: dict,
    ) -> None:
        self.sessions.db.execute(
            "UPDATE agent_session_idempotency SET result = ?"
            " WHERE session_id = ? AND key = ?",
            (
                _canonical_json(result),
                session_id,
                self._idempotency_key(request_id),
            ),
        )

    def _delete_idempotent_result(self, session_id: str, request_id: str) -> None:
        self.sessions.db.execute(
            "DELETE FROM agent_session_idempotency WHERE session_id = ? AND key = ?",
            (session_id, self._idempotency_key(request_id)),
        )

    def submit(
        self,
        session_id: str,
        asset_id: str,
        lang: str = "zh",
        model_size: str = "base",
        client_request_id: str = "",
        allow_model_download: bool = False,
    ) -> dict:
        if allow_model_download is not True:
            raise SessionError(
                "E_SUBTITLE_MODEL_DOWNLOAD_CONFIRMATION",
                "请先确认使用本地识别模型后再提交转写",
                409,
            )
        session_id = str(session_id or "")
        asset_id = str(asset_id or "")
        language = str(lang or "zh").strip().lower()
        size = str(model_size or "base").strip().lower()
        request_id = str(client_request_id or "").strip() or (
            "subtitle_" + hashlib.sha256(
                f"{session_id}:{asset_id}:{_now_iso()}".encode("utf-8")
            ).hexdigest()[:24]
        )
        if language not in LANGS:
            raise SessionError("E_SUBTITLE_LANG", "不支持的字幕识别语言", 400)
        if size not in MODEL_SIZES:
            raise SessionError(
                "E_SUBTITLE_MODEL_SIZE",
                "model_size 只能是 tiny / base / small",
                400,
            )
        if not _REQUEST_ID_RE.fullmatch(request_id):
            raise SessionError(
                "E_SUBTITLE_CLIENT_REQUEST_ID",
                "client_request_id 必须为 1 到 128 个字符且不能包含路径分隔符",
                400,
            )

        with self.sessions._lock:
            _session, asset, input_path = self._session_asset(session_id, asset_id)
            digest = _body_digest(asset_id, language, size)
            existing = self._reserve_request(session_id, request_id, digest, asset_id)
        if existing is not None:
            return existing

        expected_srt = input_path.with_suffix(".srt")
        if expected_srt.exists() or expected_srt.is_symlink() or _is_reparse(expected_srt):
            self._delete_idempotent_result(session_id, request_id)
            raise SessionError(
                "E_SUBTITLE_EXISTING_SRT",
                "同名字幕已存在，请导入已有字幕或更换来源副本",
                409,
            )
        try:
            source_binding = create_source_binding(input_path, kind='transcription')
        except MediaFingerprintError as error:
            self._delete_idempotent_result(session_id, request_id)
            raise SessionError(error.code, error.message, error.status) from error
        try:
            response = self.gateway.request(
                "/api/whisper/transcribe",
                "POST",
                {
                    "file_path": str(input_path),
                    "lang": "" if language == "auto" else language,
                    "model_size": size,
                },
                timeout=60,
            )
        except Exception as error:
            reason = str(
                getattr(error, "message", "")
                or str(error)
                or type(error).__name__
            )[:300]
            if isinstance(error, LegacyAPIError) and error.status in (400, 422):
                self._delete_idempotent_result(session_id, request_id)
                raise SessionError(
                    "E_SUBTITLE_SUBMIT_REJECTED",
                    f"转写请求未被接受：{reason}",
                    error.status,
                ) from error
            self._set_idempotent_result(session_id, request_id, {
                "state": "unknown",
                "client_request_id": request_id,
                "asset_id": asset_id,
                "message": reason,
            })
            raise SessionError(
                "E_SUBTITLE_SUBMIT_UNKNOWN",
                f"转写提交结果未知；系统不会自动重提：{reason}",
                409,
            ) from error

        job_id = str(response.get("job_id") or "").strip() if isinstance(response, dict) else ""
        if not _JOB_ID_RE.fullmatch(job_id):
            self._set_idempotent_result(session_id, request_id, {
                "state": "unknown",
                "client_request_id": request_id,
                "asset_id": asset_id,
                "message": "Whisper 提交响应是合法数据但缺少 job_id，结果未知",
            })
            raise SessionError(
                "E_SUBTITLE_SUBMIT_UNKNOWN",
                "转写提交响应无效：Whisper 返回的成功响应缺少 job_id；系统不会自动重提",
                409,
            )

        created_at = _now_iso()
        try:
            with self.sessions._lock:
                with self.sessions.db.transaction() as tx:
                    existing_mapping = tx.query_one(
                        "SELECT asset_id, input_path FROM agent_session_subtitle_jobs"
                        " WHERE session_id = ? AND job_id = ?",
                        (session_id, job_id),
                    )
                    if existing_mapping is not None and (
                        existing_mapping["asset_id"] != asset_id
                        or Path(existing_mapping["input_path"]).resolve(strict=False) != input_path
                    ):
                        raise SessionError(
                            "E_SUBTITLE_JOB_SCOPE",
                            "转写任务编号已被其他素材占用",
                            409,
                        )
                    if existing_mapping is None:
                        tx.execute(
                            "INSERT INTO agent_session_subtitle_jobs("
                            "session_id,job_id,asset_id,input_path,created_at)"
                            " VALUES(?,?,?,?,?)",
                            (session_id, job_id, asset_id, str(input_path), created_at),
                        )
                    source_key = 'subtitle-source:' + job_id
                    source_json = _canonical_json(source_binding)
                    stored_source = tx.query_one('SELECT result FROM agent_session_idempotency '
                        'WHERE session_id=? AND key=?', (session_id, source_key))
                    if stored_source and stored_source['result'] != source_json:
                        raise SessionError('E_SUBTITLE_JOB_SCOPE', '转写任务编号已绑定其他来源内容', 409)
                    if stored_source is None:
                        tx.execute('INSERT INTO agent_session_idempotency VALUES(?,?,?,?,?)',
                            (session_id, source_key, hashlib.sha256(source_json.encode()).hexdigest(),
                             source_json, created_at))
                    tx.execute(
                        "UPDATE agent_session_idempotency SET result = ?"
                        " WHERE session_id = ? AND key = ?",
                        (
                            _canonical_json({
                                "job_id": job_id,
                                "asset_id": asset_id,
                                "state": "queued",
                                "client_request_id": request_id,
                                "created_at": created_at,
                            }),
                            session_id,
                            self._idempotency_key(request_id),
                        ),
                    )
        except SessionError:
            raise
        except Exception as error:
            self._set_idempotent_result(session_id, request_id, {
                "state": "unknown",
                "client_request_id": request_id,
                "asset_id": asset_id,
                "message": "任务已提交但本地映射写入失败",
            })
            raise SessionError(
                "E_SUBTITLE_SUBMIT_UNKNOWN",
                "任务已提交但本地映射写入失败：job_id "
                f"{job_id}；请勿自动重提",
                409,
            ) from error
        return {
            "job_id": job_id,
            "asset_id": asset_id,
            "state": "queued",
            "client_request_id": request_id,
            "source_name": str(asset.get("name") or input_path.name),
            "created_at": created_at,
        }

    def latest(self, session_id: str) -> dict | None:
        with self.sessions._lock:
            self.sessions._row(session_id)
            row = self.sessions.db.query_one(
                "SELECT job_id, asset_id, input_path, created_at"
                " FROM agent_session_subtitle_jobs"
                " WHERE session_id = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (session_id,),
            )
        if row is None:
            return None
        source = Path(str(row["input_path"]))
        return {
            "job_id": str(row["job_id"]),
            "asset_id": str(row["asset_id"]),
            "state": "unknown",
            "source_name": source.name,
            "created_at": str(row["created_at"]),
        }

    def pending(self, session_id: str) -> dict | None:
        with self.sessions._lock:
            self.sessions._row(session_id)
            return self._pending_intent(session_id)

    def _job_detail(self, session_id: str, job_id: str) -> tuple[dict, dict]:
        normalized_id = str(job_id or "").strip()
        if not _JOB_ID_RE.fullmatch(normalized_id):
            raise SessionError("E_SUBTITLE_JOB_ID", "字幕任务编号无效", 400)
        with self.sessions._lock:
            mapping = self._mapping(session_id, normalized_id)
        raw = self.gateway.request(
            "/api/jobs/" + normalized_id,
            "GET",
            timeout=30,
        )
        if (
            not isinstance(raw, dict)
            or str(raw.get("id") or "") != normalized_id
            or str(raw.get("module") or "") != "whisper"
        ):
            raise SessionError(
                "E_SUBTITLE_JOB_SCOPE",
                "任务编号不属于 Whisper 转写任务",
                409,
            )
        return mapping, raw

    @staticmethod
    def _normalize_state(raw: Any) -> str:
        state = str(raw or "").strip().lower()
        return {
            "done": "succeeded",
            "error": "failed",
            "queued": "queued",
            "running": "running",
            "cancelled": "cancelled",
            "interrupted": "interrupted",
        }.get(state, "unknown")

    def observe(self, session_id: str, job_id: str) -> dict:
        mapping, raw = self._job_detail(session_id, job_id)
        outputs = raw.get("outputs") if isinstance(raw.get("outputs"), list) else []
        return {
            "job_id": str(mapping["job_id"]),
            "asset_id": str(mapping["asset_id"]),
            "state": self._normalize_state(raw.get("status")),
            "progress": max(0, min(100, int(raw.get("progress") or 0))),
            "error": str(raw.get("error") or ""),
            "outputs_count": len(outputs),
            "srt_available": any(
                isinstance(item, str) and Path(item).suffix.lower() == ".srt"
                for item in outputs
            ),
            "created_at": str(mapping["created_at"]),
        }

    def read_srt(self, session_id: str, job_id: str, index: int = 0) -> dict:
        if type(index) is not int or index < 0:
            raise SessionError("E_SUBTITLE_INDEX", "字幕产物索引必须是非负整数", 400)
        mapping, raw = self._job_detail(session_id, job_id)
        if self._normalize_state(raw.get("status")) != "succeeded":
            raise SessionError(
                "E_SUBTITLE_NOT_READY",
                "字幕任务尚未成功完成",
                409,
            )
        outputs = raw.get("outputs") if isinstance(raw.get("outputs"), list) else []
        if index >= len(outputs):
            raise SessionError("E_SUBTITLE_INDEX", "字幕产物索引不存在", 404)

        mapping_input = _safe_local_file(str(mapping["input_path"]))
        with self.sessions._lock:
            _session, asset, current_input = self._session_asset(
                session_id,
                str(mapping["asset_id"]),
            )
        if current_input != mapping_input:
            raise SessionError(
                "E_SUBTITLE_PATH_CHANGED",
                "素材路径在转写后发生变化",
                409,
            )
        evidence = self.sessions.db.query_one('SELECT result FROM agent_session_idempotency '
            'WHERE session_id=? AND key=?', (session_id, 'subtitle-source:' + str(mapping['job_id'])))
        if evidence is None:
            raise SessionError('E_SUBTITLE_SOURCE_UNVERIFIED', '旧转写缺少来源记录，请使用素材副本重新转写后导入', 409)
        try:
            source_binding = validate_source_binding(json.loads(evidence['result']), current_input)
        except MediaFingerprintError as error:
            raise SessionError(error.code, error.message, error.status) from error
        except (ValueError, TypeError) as error:
            raise SessionError('E_SUBTITLE_SOURCE_UNVERIFIED', '转写来源记录无效，请重新转写后导入', 409) from error
        actual = _safe_local_file(str(outputs[index] or ""), suffix=".srt")
        expected = mapping_input.with_suffix(".srt").resolve(strict=False)
        if actual != expected or actual.parent != mapping_input.parent:
            raise SessionError(
                "E_SUBTITLE_OUTPUT_SCOPE",
                "字幕产物路径超出该素材允许范围",
                409,
            )
        try:
            size = actual.stat().st_size
        except OSError as error:
            raise SessionError("E_SUBTITLE_READ", "无法读取字幕文件", 400) from error
        if size > MAX_SRT_BYTES:
            raise SessionError("E_SUBTITLE_TOO_LARGE", "字幕文件超过 2MB 上限", 413)
        try:
            text = actual.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise SessionError("E_SUBTITLE_ENCODING", "字幕文件必须是 UTF-8", 400) from error
        except OSError as error:
            raise SessionError("E_SUBTITLE_READ", "无法读取字幕文件", 400) from error
        return {
            "job_id": str(mapping["job_id"]),
            "asset_id": str(mapping["asset_id"]),
            "text": text,
            "source_name": str(asset.get("name") or mapping_input.name),
            "source_binding": source_binding,
        }
