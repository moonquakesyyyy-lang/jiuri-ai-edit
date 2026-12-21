"""Confirmed, frozen submission adapter for subtitle SRT or video export."""
from __future__ import annotations

import hashlib
from contextlib import ExitStack, contextmanager
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from . import validation
from .engine.ffmpeg import EngineError
from .media_fingerprint import MediaFingerprintError, verified_source_binding
from .subtitle_document import (
    SubtitleDocumentError,
    SubtitleDocumentService,
    compose_srt,
)

FORMATS = {"srt", "video"}
CLIENT_ID_RE = re.compile(r"^[^\s\x00-\x1f]{1,128}$")
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _session_error(code: str, message: str, status: int = 409, detail: str = ""):
    from .agent_session_service import SessionError
    return SessionError(code, message, status, detail=detail)


def _revision(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 2**53 - 1:
        raise _session_error(
            "E_SUBTITLE_EXPORT_REVISION",
            "字幕导出必须指定当前字幕版本",
            400,
        )
    return value


def _format(value: Any) -> str:
    result = str(value or "").strip().lower()
    if result not in FORMATS:
        raise _session_error(
            "E_SUBTITLE_EXPORT_FORMAT",
            "字幕导出格式只能是 srt 或 video",
            400,
        )
    return result


def _client_request_id(value: Any) -> str:
    result = str(value or "").strip()
    if not CLIENT_ID_RE.fullmatch(result):
        raise _session_error(
            "E_SUBTITLE_EXPORT_REQUEST_ID",
            "client_request_id 必须为 1 到 128 个字符且不能含空白",
            400,
        )
    return result


def _normalized_args(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise _session_error("E_SUBTITLE_EXPORT_ARGS", "字幕导出参数必须是对象", 400)
    return {
        "revision": _revision(raw.get("revision")),
        "format": _format(raw.get("format")),
        "client_request_id": _client_request_id(raw.get("client_request_id")),
    }


def _confirmation_view(row: dict) -> dict:
    args = row.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    state = str(row.get("state") or "")
    expires_at = str(row.get("expires_at") or "")
    if state == "pending" and expires_at:
        try:
            if datetime.fromisoformat(expires_at) <= datetime.now().astimezone():
                state = "expired"
        except ValueError:
            pass
    return {
        "confirmation_id": str(row.get("confirmation_id") or ""),
        "action": str(row.get("action") or ""),
        "args": args if isinstance(args, dict) else {},
        "digest": str(row.get("digest") or ""),
        "state": state,
        "created_at": str(row.get("created_at") or ""),
        "expires_at": expires_at,
    }


def _document(ss, session_id: str, revision: int | None = None) -> dict | None:
    try:
        return SubtitleDocumentService(ss).get(session_id, revision)
    except SubtitleDocumentError as error:
        raise _session_error(error.code, error.message, error.status, error.detail) from error


def _asset_for_document(ss, session: dict, asset_id: str) -> tuple[dict, Path]:
    manifest = session.get("asset_manifest") or {}
    listed = next(
        (
            item
            for item in manifest.get("assets") or []
            if isinstance(item, dict) and str(item.get("asset_id") or "") == asset_id
        ),
        None,
    )
    if listed is None:
        raise _session_error(
            "E_SUBTITLE_EXPORT_ASSET",
            "字幕来源素材不属于当前会话",
            409,
        )
    try:
        asset = ss.ctx.assets.require(asset_id)
    except EngineError as error:
        raise _session_error(error.code, error.message, 409, error.detail) from error
    initial = Path(str(asset.get("path") or ""))
    try:
        source_stat = initial.lstat()
    except OSError as error:
        raise _session_error(
            "E_SUBTITLE_EXPORT_ASSET",
            "字幕来源素材文件已不存在",
            409,
        ) from error
    if initial.is_symlink() or (
        getattr(source_stat, "st_file_attributes", 0)
        & FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise _session_error(
            "E_SUBTITLE_EXPORT_ASSET",
            "字幕来源素材不能使用符号链接或重解析点",
            409,
        )
    try:
        source = initial.resolve(strict=True)
    except OSError as error:
        raise _session_error(
            "E_SUBTITLE_EXPORT_ASSET",
            "字幕来源素材文件已不存在",
            409,
        ) from error
    if not source.is_file() or source.is_symlink():
        raise _session_error(
            "E_SUBTITLE_EXPORT_ASSET",
            "字幕来源素材必须是安全可读的视频文件",
            409,
        )
    manifest_path = str(listed.get("path") or "").strip()
    if manifest_path:
        try:
            listed_path = Path(manifest_path).resolve(strict=True)
        except OSError as error:
            raise _session_error(
                "E_SUBTITLE_EXPORT_ASSET",
                "会话素材路径已失效",
                409,
            ) from error
        if listed_path != source:
            raise _session_error(
                "E_SUBTITLE_EXPORT_ASSET",
                "会话素材路径与素材库记录不一致",
                409,
            )
    duration = asset.get("duration")
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise _session_error(
            "E_SUBTITLE_EXPORT_DURATION",
            "字幕来源视频时长无效",
            422,
        )
    if int(asset.get("width") or 0) <= 0 or int(asset.get("height") or 0) <= 0:
        raise _session_error(
            "E_SUBTITLE_EXPORT_ASSET",
            "字幕导出需要可解析的视频素材",
            422,
        )
    return asset, source


def _fingerprint(source: Path) -> dict:
    stat = source.stat()
    return {
        "path": str(source),
        "size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _fingerprint_matches(expected: Any, actual: dict) -> bool:
    if not isinstance(expected, dict) or set(expected) != {"path", "size_bytes", "mtime_ns"}:
        return False
    if (
        not isinstance(expected.get("path"), str)
        or type(expected.get("size_bytes")) is not int
        or type(expected.get("mtime_ns")) is not int
    ):
        return False
    try:
        expected_path = Path(expected["path"]).resolve(strict=False)
    except (OSError, ValueError):
        return False
    return (
        expected_path == Path(actual["path"]).resolve(strict=False)
        and expected["size_bytes"] == actual["size_bytes"]
        and expected["mtime_ns"] == actual["mtime_ns"]
    )


def _even(value: Any, fallback: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = fallback
    if number <= 0:
        number = fallback
    return number if number % 2 == 0 else max(256, number - 1)


def _summary(document: dict, asset: dict, format_name: str) -> dict:
    return {
        "document_id": str(document["document_id"]),
        "revision": int(document["revision"]),
        "asset_id": str(document["asset_id"]),
        "asset_name": str(asset.get("name") or Path(str(asset.get("path") or "")).name),
        "cue_count": len(document.get("cues") or []),
        "format": format_name,
        "execution": "local_cpu",
    }


@contextmanager
def _verified_export_source(document, source):
    binding = document.get('source_binding')
    if binding is None:
        raise MediaFingerprintError('E_MEDIA_SOURCE_UNVERIFIED',
            '旧字幕缺少来源记录，请新建作品重新导入字幕，或重新转写后导入')
    with verified_source_binding(source, binding) as verified:
        yield verified


@contextmanager
def _source_errors():
    try:
        yield
    except MediaFingerprintError as error:
        raise _session_error(error.code, error.message, 409) from None


def prepare_subtitle_export(session_service, session_id: str, args: dict,
                            run_id: str = "") -> dict:
    from .agent_session_service import _digest, _dumps

    requested = _normalized_args(args)
    key = "subtitle-export-prepare:" + requested["client_request_id"]
    body_digest = _digest(requested)
    with _source_errors(), session_service._lock, session_service.db.transaction() as tx, ExitStack() as sources:
        session = session_service._row(session_id)
        existing = tx.query_one(
            "SELECT body_digest, result FROM agent_session_idempotency"
            " WHERE session_id = ? AND key = ?",
            (session_id, key),
        )
        if existing is not None:
            if str(existing["body_digest"]) != body_digest:
                raise _session_error(
                    "E_SUBTITLE_EXPORT_IDEMPOTENCY",
                    "同一 client_request_id 提交了不同导出参数",
                    409,
                )
            try:
                saved = json.loads(existing["result"])
            except (TypeError, ValueError):
                saved = {}
            confirmation_id = str(saved.get("confirmation_id") or "")
            row = tx.query_one(
                "SELECT * FROM agent_session_confirmations"
                " WHERE session_id = ? AND confirmation_id = ?",
                (session_id, confirmation_id),
            )
            if row is None:
                raise _session_error(
                    "E_SUBTITLE_EXPORT_CONFIRMATION",
                    "原字幕导出确认记录不存在",
                    409,
                )
            confirmation = _confirmation_view(dict(row))
            pending = confirmation["state"] == "pending"
            return {
                "requires_confirmation": pending,
                "confirmation": confirmation,
                "observe_required": not pending,
                "summary": saved.get("summary") or {},
                "duplicate": True,
            }

        current = _document(session_service, session_id)
        document = _document(session_service, session_id, requested["revision"])
        if current is None or document is None or (
            int(document["revision"]) != int(current["revision"])
            or document["document_id"] != current["document_id"]
        ):
            raise _session_error(
                "E_SUBTITLE_EXPORT_STALE",
                "只能导出当前字幕版本，请重新读取后再准备",
                409,
            )
        if not str(document.get("asset_id") or "").strip():
            raise _session_error(
                "E_SUBTITLE_EXPORT_ASSET",
                "字幕文档素材绑定无效",
                409,
            )
        asset, source = _asset_for_document(
            session_service,
            session,
            str(document["asset_id"]),
        )
        binding = sources.enter_context(_verified_export_source(document, source))
        try:
            compose_srt(document.get("cues") or [], float(asset["duration"]))
        except (SubtitleDocumentError, EngineError) as error:
            raise _session_error(
                getattr(error, "code", "E_SUBTITLE_EXPORT_INVALID"),
                getattr(error, "message", str(error)),
                422,
                getattr(error, "detail", ""),
            ) from error

        confirmation_args = {
            "revision": int(document["revision"]),
            "document_id": str(document["document_id"]),
            "asset_id": str(document["asset_id"]),
            "format": requested["format"],
            "client_request_id": requested["client_request_id"],
            "input_fingerprint": _fingerprint(source),
            "source_binding": binding,
            "document_digest": _digest(document),
        }
        confirmation = session_service._create_confirmation(
            session_id,
            run_id,
            "export_subtitle",
            confirmation_args,
        )
        summary = _summary(document, asset, requested["format"])
        tx.execute(
            "INSERT INTO agent_session_idempotency("
            "session_id,key,body_digest,result,created_at)"
            " VALUES(?,?,?,?,?)",
            (
                session_id,
                key,
                body_digest,
                _dumps({
                    "confirmation_id": confirmation["confirmation_id"],
                    "summary": summary,
                }),
                confirmation["created_at"],
            ),
        )
        return {
            "requires_confirmation": True,
            "confirmation": confirmation,
            "summary": {
                **summary,
                "output_dir": str(session.get("output_dir") or ""),
            },
            "note": "确认后只提交一次本地 CPU 字幕导出任务",
        }


def claim_subtitle_export(session_service, session_id: str, row: dict,
                          args: dict, data: dict) -> dict:
    try:
        with session_service._lock, session_service.db.transaction(), ExitStack() as sources:
            return _claim_subtitle_export(session_service, session_id, row, args, data, sources)
    except MediaFingerprintError as error:
        raise _session_error(error.code, error.message, 409) from None


def _claim_subtitle_export(session_service, session_id: str, row: dict,
                           args: dict, data: dict, sources: ExitStack) -> dict:
    from .agent_session_service import SessionError, _digest, _dumps, now_iso

    requested = _normalized_args(args)
    if str(row.get("action") or "") != "export_subtitle":
        raise SessionError("E_CONFIRMATION_ACTION", "确认动作不是字幕导出", 400)
    try:
        current = _document(session_service, session_id)
        document = _document(session_service, session_id, requested["revision"])
    except Exception:
        return {
            "kind": "fail",
            "code": "E_SUBTITLE_EXPORT_STALE",
            "message": "字幕版本或来源素材已变化，请重新准备导出",
            "new_state": "stale",
        }
    if current is None or document is None or (
        int(document["revision"]) != int(current["revision"])
        or document["document_id"] != current["document_id"]
        or document["document_id"] != str(args.get("document_id") or "")
    ):
        return {
            "kind": "fail",
            "code": "E_SUBTITLE_EXPORT_STALE",
            "message": "字幕版本已更新，请重新准备导出",
            "new_state": "stale",
        }
    if (
        str(document.get("asset_id") or "") != str(args.get("asset_id") or "")
    ):
        return {
            "kind": "fail",
            "code": "E_SUBTITLE_EXPORT_STALE",
            "message": "字幕来源素材绑定已变化，请重新准备导出",
            "new_state": "stale",
        }
    try:
        asset, source = _asset_for_document(
            session_service,
            data,
            str(document["asset_id"]),
        )
        compose_srt(document.get("cues") or [], float(asset["duration"]))
    except Exception:
        return {
            "kind": "fail",
            "code": "E_SUBTITLE_EXPORT_STALE",
            "message": "字幕来源素材或内容已变化，请重新准备导出",
            "new_state": "stale",
        }

    format_name = requested["format"]
    fingerprint = _fingerprint(source)
    if not _fingerprint_matches(args.get("input_fingerprint"), fingerprint):
        return {
            "kind": "fail",
            "code": "E_SUBTITLE_EXPORT_STALE",
            "message": "来源素材在确认后被修改或替换，请重新准备导出",
            "new_state": "stale",
        }
    if (args.get('source_binding') is None or document.get('source_binding') is None):
        return {'kind': 'fail', 'code': 'E_MEDIA_SOURCE_UNVERIFIED',
                'message': '原导出确认缺少来源记录，请重新核对字幕并准备导出', 'new_state': 'stale'}
    if (args['source_binding'] != document['source_binding']
            or args.get('document_digest') != _digest(document)):
        return {'kind': 'fail', 'code': 'E_SUBTITLE_EXPORT_STALE',
                'message': '字幕内容或来源绑定已变化，请重新准备导出', 'new_state': 'stale'}
    try:
        binding = sources.enter_context(_verified_export_source(document, source))
    except MediaFingerprintError as error:
        return {'kind': 'fail', 'code': error.code, 'message': error.message, 'new_state': 'stale'}
    target_duration = max(1.0, float(asset["duration"]))
    options = validation.normalize_options({
        "target_duration_seconds": target_duration,
        "width": _even(asset.get("width"), int(validation.DEFAULT_OPTIONS["width"])),
        "height": _even(asset.get("height"), int(validation.DEFAULT_OPTIONS["height"])),
        "fps": validation.DEFAULT_OPTIONS["fps"],
        "output_count": 1,
    }, session_service.settings.get("limits") or {})
    request_client_id = "subexp:" + hashlib.sha256(
        (
            session_id
            + requested["client_request_id"]
            + format_name
        ).encode("utf-8")
    ).hexdigest()[:40]
    raw_request = {
        "schema_version": 1,
        "type": "subtitle_export",
        "client_request_id": request_client_id,
        "inputs": {
            "asset_ids": [str(document["asset_id"])],
            "reference_asset_id": None,
            "shot_mapping": [],
        },
        "options": options,
        "output_dir": str(data["output_dir"]),
        "subtitle": {
            "format": format_name,
            "document": document,
            "input_fingerprint": fingerprint,
        },
    }
    try:
        request = validation.normalize_request(
            raw_request,
            session_service.settings.get("limits") or {},
        )
    except EngineError:
        return {
            "kind": "fail",
            "code": "E_SUBTITLE_EXPORT_STALE",
            "message": "字幕导出请求无法从当前冻结内容构建，请重新准备",
            "new_state": "stale",
        }
    task_kind = "subtitle_srt" if format_name == "srt" else "subtitle_video"
    snapshot = {
        "schema": 1,
        "session_id": session_id,
        "action": "export_subtitle",
        "task_kind": task_kind,
        "request_digest": _digest(request),
        "subtitle_revision": int(document["revision"]),
        "document_id": str(document["document_id"]),
        "asset_id": str(document["asset_id"]),
        "format": format_name,
        "input_fingerprint": fingerprint,
        "output_dir": str(data["output_dir"]),
        "source_binding": binding,
        "document_digest": _digest(document),
        "frozen_at": now_iso(),
    }
    stamp = now_iso()
    confirmation_id = str(row.get("confirmation_id") or "")
    updated = session_service.db.execute(
        "UPDATE agent_session_confirmations SET state = 'submitting', decided_at = ?,"
        " client_request_id = ?, request_body = ?, request_digest = ?, snapshot = ?,"
        " updated_at = ? WHERE session_id = ? AND confirmation_id = ? AND state = 'pending'",
        (
            stamp,
            request_client_id,
            _dumps(request),
            _digest(request),
            _dumps(snapshot),
            stamp,
            session_id,
            confirmation_id,
        ),
    )
    if int(updated.rowcount or 0) != 1:
        raise SessionError(
            "E_CONFIRMATION_USED",
            "这条字幕导出确认已被其他请求处理",
            409,
        )
    return {
        "kind": "claimed",
        "action": "export_subtitle",
        "task_kind": task_kind,
        "plan_revision": 0,
        "request": request,
        "snapshot": snapshot,
        "client_request_id": request_client_id,
        "intent_owned": False,
    }
