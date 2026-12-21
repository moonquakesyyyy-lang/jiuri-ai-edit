"""Persistent, revisioned story drafts for one Agent session."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any

from .story_draft_schema import (
    StoryDraftError,
    normalize_story_content,
    story_validation_issues,
)

MAX_SOURCE_TEXT_LENGTH = 100_000
MAX_CLIENT_REQUEST_ID_LENGTH = 128
MAX_SAFE_REVISION = 2**53 - 1


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _request_digest(content: dict, base_revision: int, source_text: str) -> str:
    payload = {
        "base_revision": base_revision,
        "content": content,
        "source_text": source_text,
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _safe_revision(value: Any) -> int:
    if type(value) is not int or value < 0 or value > MAX_SAFE_REVISION:
        raise StoryDraftError(
            "E_STORY_BASE_REVISION",
            "base_revision 必须是安全非负整数",
            400,
        )
    return value


def _validate_request_id(value: Any) -> str:
    request_id = value.strip() if isinstance(value, str) else ""
    if not request_id or len(request_id) > MAX_CLIENT_REQUEST_ID_LENGTH:
        raise StoryDraftError(
            "E_STORY_CLIENT_REQUEST_ID",
            "client_request_id 必须为 1 到 128 个字符",
            400,
        )
    return request_id


def _validate_source_text(value: Any) -> str:
    if not isinstance(value, str):
        raise StoryDraftError("E_STORY_SOURCE_TEXT", "source_text 必须是字符串", 400)
    if len(value) > MAX_SOURCE_TEXT_LENGTH:
        raise StoryDraftError(
            "E_STORY_SOURCE_TOO_LONG",
            "source_text 不能超过 100000 个字符",
            400,
        )
    return value


def _document_from_row(row: Any, requested_session_id: str, updated_at: str = "") -> dict:
    content = json.loads(row["document_json"])
    created_at = str(row["created_at"])
    return {
        "story_id": str(row["story_id"]),
        "session_id": requested_session_id,
        "revision": int(row["revision"]),
        "content": content,
        "created_at": created_at,
        "updated_at": str(updated_at or created_at),
    }


def _content_counts(content: dict) -> tuple[str, int, int]:
    title = str(content.get("title") or "")
    episodes = content.get("episodes")
    shots = content.get("shots")
    return (
        title,
        len(episodes) if isinstance(episodes, list) else 0,
        len(shots) if isinstance(shots, list) else 0,
    )


def _allowed_asset_ids(session: dict) -> set[str]:
    manifest = session.get("asset_manifest")
    assets = manifest.get("assets") if isinstance(manifest, dict) else None
    if not isinstance(assets, list):
        return set()
    material_ids = {
        str(asset.get("asset_id"))
        for asset in assets
        if isinstance(asset, dict) and asset.get("asset_id")
    }
    material_ids.update({
        str(asset.get("asset_id"))
        for asset in session.get("story_media_assets", [])
        if isinstance(asset, dict) and asset.get("asset_id")
    })
    return material_ids


class StoryDraftService:
    def __init__(self, session_service):
        self.sessions = session_service

    def _session(self, session_id: str) -> dict:
        return self.sessions._row(str(session_id or ""))

    def get(self, session_id: str, revision: int | None = None) -> dict | None:
        requested_session = str(session_id or "")
        with self.sessions._lock:
            self._session(requested_session)
            if revision is None:
                row = self.sessions.db.query_one(
                    "SELECT r.session_id, r.revision, r.story_id, r.client_request_id,"
                    " r.request_digest, r.document_json, r.source_text, r.created_at,"
                    " h.updated_at"
                    " FROM agent_session_story_heads h"
                    " JOIN agent_session_story_revisions r"
                    " ON r.session_id = h.session_id"
                    " AND r.revision = h.current_revision"
                    " WHERE h.session_id = ?",
                    (requested_session,),
                )
                return (
                    _document_from_row(row, requested_session, str(row["updated_at"]))
                    if row is not None
                    else None
                )

            target_revision = _safe_revision(revision)
            row = self.sessions.db.query_one(
                "SELECT r.session_id, r.revision, r.story_id, r.client_request_id,"
                " r.request_digest, r.document_json, r.source_text, r.created_at,"
                " CASE WHEN h.current_revision = r.revision THEN h.updated_at ELSE '' END"
                " AS updated_at"
                " FROM agent_session_story_revisions r"
                " LEFT JOIN agent_session_story_heads h"
                " ON h.session_id = r.session_id"
                " WHERE r.session_id = ? AND r.revision = ?",
                (requested_session, target_revision),
            )
            if row is None:
                raise StoryDraftError(
                    "E_STORY_NOT_FOUND",
                    "指定故事版本不存在",
                    404,
                )
            return _document_from_row(row, requested_session, str(row["updated_at"]))

    def save(
        self,
        session_id: str,
        content: dict,
        base_revision: int,
        client_request_id: str,
        source_text: str = "",
        run_id: str = "",
    ) -> dict:
        requested_session = str(session_id or "")
        base = _safe_revision(base_revision)
        request_id = _validate_request_id(client_request_id)
        source = _validate_source_text(source_text)
        if not isinstance(content, dict):
            raise StoryDraftError("E_STORY_CONTENT", "content 必须是对象", 400)
        try:
            digest = _request_digest(content, base, source)
        except (TypeError, ValueError) as error:
            raise StoryDraftError(
                "E_STORY_CONTENT",
                "content 必须是可规范化的 JSON 对象",
                400,
            ) from error

        with self.sessions._lock:
            session = self._session(requested_session)
            session["story_media_assets"] = self.sessions._story_generations().media_assets(requested_session)
            allowed_asset_ids = _allowed_asset_ids(session)
            with self.sessions.db.transaction() as tx:
                replay = tx.query_one(
                    "SELECT session_id, revision, story_id, client_request_id,"
                    " request_digest, document_json, source_text, created_at"
                    " FROM agent_session_story_revisions"
                    " WHERE session_id = ? AND client_request_id = ?",
                    (requested_session, request_id),
                )
                if replay is not None:
                    if str(replay["request_digest"]) != digest:
                        raise StoryDraftError(
                            "E_STORY_IDEMPOTENCY",
                            "同一 client_request_id 提交了不同故事内容",
                            409,
                        )
                    return _document_from_row(replay, requested_session)

                normalized = normalize_story_content(
                    content,
                    allowed_asset_ids=allowed_asset_ids,
                )
                head = tx.query_one(
                    "SELECT story_id, current_revision, updated_at"
                    " FROM agent_session_story_heads WHERE session_id = ?",
                    (requested_session,),
                )
                if base == 0:
                    if head is not None:
                        raise StoryDraftError(
                            "E_STORY_REVISION_CONFLICT",
                            "故事已存在，首次保存必须使用当前 base_revision",
                            409,
                        )
                    story_id = "story_" + uuid.uuid4().hex[:20]
                    next_revision = 1
                else:
                    if head is None or int(head["current_revision"]) != base:
                        raise StoryDraftError(
                            "E_STORY_REVISION_CONFLICT",
                            "故事版本已被其他请求更新，请重新读取",
                            409,
                        )
                    story_id = str(head["story_id"])
                    next_revision = base + 1

                stamp = _now_iso()
                tx.execute(
                    "INSERT INTO agent_session_story_revisions("
                    "session_id,revision,story_id,client_request_id,request_digest,"
                    "document_json,source_text,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        requested_session,
                        next_revision,
                        story_id,
                        request_id,
                        digest,
                        _canonical_json(normalized),
                        source,
                        stamp,
                    ),
                )
                if base == 0:
                    tx.execute(
                        "INSERT INTO agent_session_story_heads("
                        "session_id,story_id,current_revision,updated_at)"
                        " VALUES(?,?,?,?)",
                        (requested_session, story_id, next_revision, stamp),
                    )
                else:
                    updated = tx.execute(
                        "UPDATE agent_session_story_heads"
                        " SET story_id = ?, current_revision = ?, updated_at = ?"
                        " WHERE session_id = ? AND current_revision = ?",
                        (story_id, next_revision, stamp, requested_session, base),
                    )
                    if updated.rowcount != 1:
                        raise StoryDraftError(
                            "E_STORY_REVISION_CONFLICT",
                            "故事版本已被其他请求更新，请重新读取",
                            409,
                        )

                title, episode_count, shot_count = _content_counts(normalized)
                self.sessions.append_event(
                    requested_session,
                    str(run_id or ""),
                    "story_draft_updated",
                    {
                        "story_id": story_id,
                        "revision": next_revision,
                        "title": title,
                        "episode_count": episode_count,
                        "shot_count": shot_count,
                    },
                )
                return {
                    "story_id": story_id,
                    "session_id": requested_session,
                    "revision": next_revision,
                    "content": normalized,
                    "created_at": stamp,
                    "updated_at": stamp,
                }

    def validate(self, session_id: str, content: dict) -> dict:
        requested_session = str(session_id or "")
        with self.sessions._lock:
            session = self._session(requested_session)
            normalized = normalize_story_content(
                content,
                allowed_asset_ids=_allowed_asset_ids(session),
            )
            issues = story_validation_issues(normalized)
            return {
                "valid": True,
                "issues": issues,
                "content": normalized,
            }
