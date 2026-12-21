"""Versioned speech script drafts for a session."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime

MAX_SOURCE_TEXT = 100_000
ID_RE = re.compile(r'^[^\s\x00-\x1f\x7f]{1,128}$')


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


class SpeechDraftError(Exception):
    def __init__(self, code, message, status=422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _content(raw):
    if not isinstance(raw, dict) or set(raw) - {'schema_version', 'title', 'script', 'character_source', 'segments'}:
        raise SpeechDraftError('E_SPEECH_SCHEMA', '口播文稿字段无效')
    if type(raw.get('schema_version', 1)) is not int or raw.get('schema_version', 1) != 1 or not isinstance(raw.get('title'), str) or not isinstance(raw.get('script'), str):
        raise SpeechDraftError('E_SPEECH_SCHEMA', '文稿需要 schema_version、title 和 script')
    title, script = raw['title'].strip(), raw['script']
    if not title or len(title) > 200 or len(script) > 100_000:
        raise SpeechDraftError('E_SPEECH_SCHEMA', '标题或文稿超过长度上限')
    character = raw.get('character_source', '')
    if not isinstance(character, str) or len(character) > 2_000:
        raise SpeechDraftError('E_SPEECH_SCHEMA', '人物来源说明超过长度上限')
    segments = raw.get('segments')
    if not isinstance(segments, list) or not segments or len(segments) > 240:
        raise SpeechDraftError('E_SPEECH_SCHEMA', 'segments 须为 1 到 240 项')
    seen, orders, normalized = set(), set(), []
    for item in segments:
        if not isinstance(item, dict) or set(item) != {'segment_id', 'order', 'text'}:
            raise SpeechDraftError('E_SPEECH_SCHEMA', 'segment 仅支持 segment_id、order、text')
        sid = item['segment_id']
        if not isinstance(sid, str) or not ID_RE.fullmatch(sid) or sid in seen:
            raise SpeechDraftError('E_SPEECH_SCHEMA', 'segment_id 无效或重复')
        if type(item['order']) is not int or not 0 <= item['order'] <= 10_000 or item['order'] in orders:
            raise SpeechDraftError('E_SPEECH_SCHEMA', 'segment order 必须唯一的非负整数')
        if not isinstance(item['text'], str) or not item['text'].strip() or len(item['text']) > 4_000:
            raise SpeechDraftError('E_SPEECH_SCHEMA', 'segment text 不能为空且不超过 4000 字')
        seen.add(sid); orders.add(item['order'])
        normalized.append({'segment_id': sid, 'order': item['order'], 'text': item['text']})
    normalized.sort(key=lambda item: item['order'])
    return {'schema_version': 1, 'title': title, 'script': script,
            'character_source': character, 'segments': normalized}


class SpeechDraftService:
    def __init__(self, sessions):
        self.ss = sessions
        self.db = sessions.db

    def _doc(self, sid, row):
        return {'speech_id': row['speech_id'], 'session_id': sid, 'revision': int(row['revision']),
                **json.loads(row['document_json']), 'created_at': row['created_at'],
                'updated_at': row['created_at']}

    def get(self, sid, revision=None):
        self.ss._row(sid)
        if revision is not None and (type(revision) is not int or not 1 <= revision <= 2**53 - 1):
            raise SpeechDraftError('E_SPEECH_REVISION', 'revision 必须是正安全整数', 400)
        if revision is None:
            row = self.db.query_one('SELECT r.* FROM agent_session_speech_revisions r JOIN agent_session_speech_heads h ON h.session_id=r.session_id AND h.current_revision=r.revision WHERE r.session_id=?', (sid,))
        else:
            row = self.db.query_one('SELECT * FROM agent_session_speech_revisions WHERE session_id=? AND revision=?', (sid, revision))
        if not row:
            if revision is None: return None
            raise SpeechDraftError('E_SPEECH_NOT_FOUND', '口播文稿版本不存在', 404)
        return self._doc(sid, row)

    def save(self, sid, content, base_revision, request_id, source_text='', run_id=''):
        if type(base_revision) is not int or not 0 <= base_revision < 2**53 - 1:
            raise SpeechDraftError('E_SPEECH_REVISION', 'base_revision 必须是非负整数', 400)
        if not isinstance(request_id, str) or not ID_RE.fullmatch(request_id):
            raise SpeechDraftError('E_SPEECH_REQUEST_ID', 'client_request_id 无效', 400)
        if not isinstance(source_text, str) or len(source_text) > MAX_SOURCE_TEXT:
            raise SpeechDraftError('E_SPEECH_SOURCE_TEXT', 'source_text 超过长度上限', 400)
        normalized = _content(content)
        digest = _digest({'base_revision': base_revision, 'content': normalized, 'source_text': source_text})
        with self.ss._lock, self.db.transaction() as tx:
            self.ss._row(sid)
            replay = tx.query_one('SELECT * FROM agent_session_speech_revisions WHERE session_id=? AND client_request_id=?', (sid, request_id))
            if replay:
                if replay['request_digest'] != digest: raise SpeechDraftError('E_SPEECH_IDEMPOTENCY', '同一请求编号参数已变化', 409)
                return self._doc(sid, replay)
            head = tx.query_one('SELECT * FROM agent_session_speech_heads WHERE session_id=?', (sid,))
            current = int(head['current_revision']) if head else 0
            if current != base_revision:
                raise SpeechDraftError('E_SPEECH_REVISION_CONFLICT', '口播文稿已更新，请重新读取', 409)
            speech_id = head['speech_id'] if head else 'speech_' + uuid.uuid4().hex[:20]
            revision = base_revision + 1; stamp = _now()
            tx.execute('INSERT INTO agent_session_speech_revisions(session_id,revision,speech_id,client_request_id,request_digest,document_json,source_text,created_at) VALUES(?,?,?,?,?,?,?,?)',
                (sid, revision, speech_id, request_id, digest, _json(normalized), source_text, stamp))
            if head:
                tx.execute('UPDATE agent_session_speech_heads SET current_revision=?,updated_at=? WHERE session_id=? AND current_revision=?', (revision, stamp, sid, base_revision))
            else:
                tx.execute('INSERT INTO agent_session_speech_heads(session_id,speech_id,current_revision,updated_at) VALUES(?,?,?,?)', (sid, speech_id, revision, stamp))
            self.ss.append_event(sid, run_id, 'speech_draft_updated', {'speech_id': speech_id, 'revision': revision, 'segment_count': len(normalized['segments'])})
            row = tx.query_one('SELECT * FROM agent_session_speech_revisions WHERE session_id=? AND revision=?', (sid, revision))
            return self._doc(sid, row)

    def validate(self, content):
        _content(content)
        return {'valid': True, 'issues': []}
