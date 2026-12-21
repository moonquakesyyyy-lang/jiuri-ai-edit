"""Validated, revisioned creation briefs saved explicitly by the user."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .agent_session_service import SessionError, now_iso


class CreationBriefError(SessionError):
    pass


class CreationBriefContent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)

    schema_version: Literal[1] = 1
    workflow: Literal['mix', 'replicate'] = 'mix'
    title: Annotated[str, Field(max_length=120)] = ''
    objective: Annotated[str, Field(max_length=2000)] = ''
    audience: Annotated[str, Field(max_length=500)] = ''
    product_facts: Annotated[str, Field(max_length=4000)] = ''
    style: Annotated[str, Field(max_length=1000)] = ''
    constraints: Annotated[str, Field(max_length=4000)] = ''
    output_count: Annotated[int, Field(ge=1, le=20)] | None = None
    target_duration_seconds: Annotated[float, Field(ge=0.1, le=900)] | None = None
    aspect_ratio: Literal['', '9:16', '16:9', '1:1', '4:3', '3:4'] = ''
    reference_asset_id: Annotated[str, Field(max_length=128)] = ''

    @field_validator('schema_version', mode='before')
    @classmethod
    def schema_integer(cls, value):
        if type(value) is not int:
            raise ValueError('schema_version 须为整数 1')
        return value


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


class CreationBriefService:
    def __init__(self, sessions):
        self.ss = sessions
        self.db = sessions.db

    def _empty(self, sid):
        return {'session_id': sid, 'brief_id': '', 'revision': 0,
                'content': CreationBriefContent().model_dump(), 'created_at': '', 'updated_at': ''}

    def _doc(self, sid, row):
        first = self.db.query_one(
            'SELECT created_at FROM agent_session_brief_revisions WHERE session_id=? ORDER BY revision LIMIT 1',
            (sid,))
        return {'session_id': sid, 'brief_id': row['brief_id'], 'revision': int(row['revision']),
                'content': json.loads(row['document_json']), 'created_at': first['created_at'],
                'updated_at': row['created_at']}

    def get(self, sid, revision=None):
        if revision is not None and (type(revision) is not int or not 0 <= revision <= 2**53 - 1):
            raise CreationBriefError('E_CREATION_BRIEF_REVISION', 'revision 须为非负安全整数', 400)
        with self.db.transaction():
            self.ss._row(sid)
            if revision == 0:
                return self._empty(sid)
            if revision is None:
                row = self.db.query_one(
                    'SELECT r.* FROM agent_session_brief_revisions r JOIN agent_session_brief_heads h '
                    'ON h.session_id=r.session_id AND h.current_revision=r.revision WHERE r.session_id=?', (sid,))
            else:
                row = self.db.query_one(
                    'SELECT * FROM agent_session_brief_revisions WHERE session_id=? AND revision=?', (sid, revision))
            if row:
                return self._doc(sid, row)
            if revision is None:
                return self._empty(sid)
            raise CreationBriefError('E_CREATION_BRIEF_NOT_FOUND', '创作档案版本不存在', 404)

    def save(self, sid, content, base_revision, client_request_id):
        if type(base_revision) is not int or not 0 <= base_revision < 2**53 - 1:
            raise CreationBriefError('E_CREATION_BRIEF_REVISION', 'base_revision 须为非负安全整数', 400)
        if not isinstance(client_request_id, str) or not re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,128}', client_request_id):
            raise CreationBriefError('E_CREATION_BRIEF_REQUEST_ID', 'client_request_id 无效', 400)
        try:
            normalized = CreationBriefContent.model_validate(content).model_dump()
        except ValidationError as exc:
            raise CreationBriefError('E_CREATION_BRIEF_SCHEMA', '创作档案字段或长度无效', 422) from exc
        request_digest = hashlib.sha256(_dumps({'base_revision': base_revision, 'content': normalized}).encode()).hexdigest()
        from .project_space_service import ProjectSpaceService

        projects = ProjectSpaceService(self.ss.ctx, self.ss)
        with self.ss._lock, self.db.transaction() as tx:
            session = projects._row(sid)
            replay = tx.query_one(
                'SELECT * FROM agent_session_brief_revisions WHERE session_id=? AND client_request_id=?',
                (sid, client_request_id))
            if replay:
                if replay['request_digest'] != request_digest:
                    raise CreationBriefError('E_CREATION_BRIEF_IDEMPOTENCY', '同一保存请求编号的参数已变化', 409)
                return self._doc(sid, replay)
            if session.get('archived'):
                raise CreationBriefError('E_PROJECT_ARCHIVED', '请先恢复作品后编辑创作档案', 409)
            if projects._busy(session):
                raise CreationBriefError('E_PROJECT_BUSY', '当前作品存在待完成操作，暂不能修改创作档案', 409)
            head = tx.query_one('SELECT * FROM agent_session_brief_heads WHERE session_id=?', (sid,))
            current = int(head['current_revision']) if head else 0
            if current != base_revision:
                raise CreationBriefError('E_CREATION_BRIEF_REVISION_CONFLICT', '创作档案已更新，请重新读取', 409)
            manifest = json.loads(session['asset_manifest']) if session.get('asset_manifest') else {}
            reference = normalized['reference_asset_id']
            if reference and reference not in {item.get('asset_id') for item in manifest.get('assets', [])}:
                raise CreationBriefError('E_CREATION_BRIEF_ASSET_SCOPE', '参考素材须在当前会话清单中', 422)
            brief_id = head['brief_id'] if head else 'brief_' + uuid.uuid4().hex[:20]
            revision, stamp = current + 1, now_iso()
            tx.execute(
                'INSERT INTO agent_session_brief_revisions(session_id,revision,brief_id,client_request_id,'
                'request_digest,document_json,created_at) VALUES(?,?,?,?,?,?,?)',
                (sid, revision, brief_id, client_request_id, request_digest, _dumps(normalized), stamp))
            if head:
                updated = tx.execute(
                    'UPDATE agent_session_brief_heads SET current_revision=?,updated_at=? '
                    'WHERE session_id=? AND current_revision=?', (revision, stamp, sid, current))
                if updated.rowcount != 1:
                    raise CreationBriefError('E_CREATION_BRIEF_REVISION_CONFLICT', '创作档案已更新，请重新读取', 409)
            else:
                tx.execute('INSERT INTO agent_session_brief_heads(session_id,brief_id,current_revision,updated_at) '
                           'VALUES(?,?,?,?)', (sid, brief_id, revision, stamp))
            tx.execute('UPDATE agent_sessions SET updated_at=? WHERE session_id=?', (stamp, sid))
            self.ss.append_event(sid, '', 'creation_brief_updated', {'brief_id': brief_id, 'revision': revision})
            row = tx.query_one('SELECT * FROM agent_session_brief_revisions WHERE session_id=? AND revision=?',
                               (sid, revision))
            return self._doc(sid, row)
