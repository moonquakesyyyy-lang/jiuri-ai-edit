"""SRT 文本适配与会话字幕的版本化保存。"""
from __future__ import annotations

from datetime import datetime, timedelta
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import hashlib
import json
import math
import re

import srt

from .engine.ffmpeg import EngineError
from .media_fingerprint import MediaFingerprintError, verified_source_binding

MAX_CUES = 2000
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_CUE_TEXT_LENGTH = 32_000
_IDENTIFIER = re.compile(r'^[^\s\x00-\x1f\x7f]{1,128}$')


class SubtitleDocumentError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, detail: str = ''):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail


def _error(code: str, message: str, path: str = '', status: int = 422):
    return SubtitleDocumentError(code, message, status,
                                 json.dumps({'path': path}, ensure_ascii=False) if path else '')


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _finite(value) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _duration(value) -> float:
    if not _finite(value) or value <= 0:
        raise _error('E_SUBTITLE_DURATION', '素材时长必须为大于 0 的有限数值')
    return float(value)


def _bounded_json(value) -> str:
    try:
        text = _json(value)
        if len(text.encode('utf-8')) > MAX_DOCUMENT_BYTES:
            raise _error('E_SUBTITLE_SIZE', '字幕内容总量超过 2 MB 上限')
        return text
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise _error('E_SUBTITLE_SCHEMA', '字幕内容必须为有效 JSON 数据') from None


def normalize_cues(raw, duration: float) -> list[dict]:
    limit = _duration(duration)
    if not isinstance(raw, list) or len(raw) > MAX_CUES:
        raise _error('E_SUBTITLE_SCHEMA', '字幕须为最多 2000 条的列表')
    _bounded_json(raw)
    normalized = []
    seen = set()
    previous_end = 0.0
    for index, cue in enumerate(raw):
        path = f'cues.{index}'
        if not isinstance(cue, dict) or set(cue) - {'cue_id', 'start', 'end', 'text'}:
            raise _error('E_SUBTITLE_SCHEMA', '字幕项含有未定义字段或格式无效', path)
        cue_id = cue.get('cue_id', f'cue_{index + 1:04d}')
        if not isinstance(cue_id, str) or not _IDENTIFIER.fullmatch(cue_id):
            raise _error('E_SUBTITLE_SCHEMA', '字幕编号须为 1 到 128 个字符且不含空白或控制字符', path + '.cue_id')
        if cue_id in seen:
            raise _error('E_SUBTITLE_SCHEMA', '字幕编号重复', path + '.cue_id')
        seen.add(cue_id)
        start, end = cue.get('start'), cue.get('end')
        if not _finite(start) or not _finite(end):
            raise _error('E_SUBTITLE_RANGE', '字幕起止时间必须为有限数值', path)
        if start < 0 or end <= start or end > limit + 0.05:
            raise _error('E_SUBTITLE_RANGE', '字幕起止时间须递增并位于素材时长内', path)
        if index and start < previous_end:
            raise _error('E_SUBTITLE_OVERLAP', '字幕须按时间排序，相邻字幕不能重叠', path)
        text = cue.get('text')
        if not isinstance(text, str):
            raise _error('E_SUBTITLE_SCHEMA', '字幕文字必须为字符串', path + '.text')
        text = text.replace('\x00', '').replace('\r\n', '\n').replace('\r', '\n')
        if not text.strip() or len(text) > MAX_CUE_TEXT_LENGTH:
            raise _error('E_SUBTITLE_TEXT', '字幕文字不能为空且每条最多 32000 字', path + '.text')
        normalized.append({'cue_id': cue_id, 'start': float(start), 'end': float(end), 'text': text})
        previous_end = end
    _bounded_json(normalized)
    return normalized


def parse_srt(text: str, duration: float) -> list[dict]:
    _duration(duration)
    if not isinstance(text, str):
        raise _error('E_SUBTITLE_SRT', 'SRT 内容必须为文本')
    try:
        if len(text.encode('utf-8')) > MAX_DOCUMENT_BYTES:
            raise _error('E_SUBTITLE_SIZE', 'SRT 内容超过 2 MB 上限')
    except UnicodeError:
        raise _error('E_SUBTITLE_SRT', 'SRT 含有无效文字编码') from None
    text = text.lstrip('\ufeff').replace('\x00', '')
    if not text.strip():
        return []
    cues = []
    try:
        for index, subtitle in enumerate(srt.parse(text, ignore_errors=False)):
            if index >= MAX_CUES:
                raise _error('E_SUBTITLE_SCHEMA', '字幕数量超过 2000 条上限')
            if subtitle.proprietary.strip():
                raise _error('E_SUBTITLE_SRT', 'SRT 时间行含有附加设置，请保留纯起止时间')
            cues.append({'cue_id': f'cue_{index + 1:04d}', 'start': subtitle.start.total_seconds(),
                         'end': subtitle.end.total_seconds(), 'text': subtitle.content})
    except (srt.SRTParseError, ValueError, OverflowError):
        raise _error('E_SUBTITLE_SRT', 'SRT 格式无法读取，请核对序号、起止时间与字幕分隔') from None
    return normalize_cues(cues, duration)


def compose_srt(cues: list, duration: float) -> str:
    normalized = normalize_cues(cues, duration)
    subtitles = []
    try:
        for index, cue in enumerate(normalized):
            start = timedelta(seconds=cue['start'])
            end = timedelta(seconds=cue['end'])
            if start // timedelta(milliseconds=1) >= end // timedelta(milliseconds=1):
                raise _error('E_SUBTITLE_PRECISION', '字幕区间不足一个可导出的毫秒，请调整起止时间')
            subtitles.append(srt.Subtitle(index=index + 1, start=start, end=end, content=cue['text']))
        rendered = srt.compose(subtitles, reindex=False, strict=True, eol='\n')
    except (ValueError, OverflowError):
        raise _error('E_SUBTITLE_SRT', '字幕时间无法导出为 SRT，请核对时间范围') from None
    if len(rendered.encode('utf-8')) > MAX_DOCUMENT_BYTES:
        raise _error('E_SUBTITLE_SIZE', '导出 SRT 超过 2 MB 上限')
    return rendered


def _revision(value) -> int:
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise _error('E_SUBTITLE_REVISION', '字幕版本必须为安全非负整数', status=400)
    return value


def _document(row, sid: str) -> dict:
    return {**json.loads(row['document_json']),
            'document_id': row['document_id'], 'session_id': sid, 'asset_id': row['asset_id'],
            'revision': row['revision'],
            'created_at': row['created_at'], 'updated_at': row['updated_at'] or row['created_at']}


@contextmanager
def _source_binding(path, binding=None):
    try:
        with verified_source_binding(path, binding) as verified:
            yield verified
    except MediaFingerprintError as error:
        raise _error(error.code, error.message, status=409) from None


class SubtitleDocumentService:
    def __init__(self, ss):
        self.sessions = ss

    def get(self, sid: str, revision: int | None = None) -> dict | None:
        ss = self.sessions
        with ss._lock:
            ss._row(sid)
            if revision is None:
                row = ss.db.query_one(
                    'SELECT r.*,h.asset_id,h.updated_at FROM agent_session_subtitle_heads h'
                    ' JOIN agent_session_subtitle_revisions r ON r.session_id=h.session_id'
                    ' AND r.revision=h.current_revision WHERE h.session_id=?', (sid,))
            else:
                row = ss.db.query_one(
                    'SELECT r.*,h.asset_id,CASE WHEN h.current_revision=r.revision THEN h.updated_at'
                    " ELSE '' END AS updated_at FROM agent_session_subtitle_revisions r"
                    ' JOIN agent_session_subtitle_heads h ON h.session_id=r.session_id'
                    ' WHERE r.session_id=? AND r.revision=?', (sid, _revision(revision)))
            if row is None:
                if revision is not None:
                    raise _error('E_SUBTITLE_NOT_FOUND', '指定字幕版本不存在', status=404)
                return None
            return _document(row, sid)

    def save(self, sid: str, asset_id: str, cues: list, base_revision: int,
             client_request_id: str, run_id: str = '', *, expected_source_binding=None) -> dict:
        """Save a CAS revision; expected_source_binding is trusted internal evidence.

        Ordinary edits inherit evidence. Historical unbound edits remain unbound.
        An explicit verified binding can establish a new source at the given base.
        """
        ss = self.sessions
        base = _revision(base_revision)
        if not isinstance(asset_id, str) or not _IDENTIFIER.fullmatch(asset_id):
            raise _error('E_SUBTITLE_ASSET', '请指定有效的字幕来源素材')
        if not isinstance(client_request_id, str) or not _IDENTIFIER.fullmatch(client_request_id):
            raise _error('E_SUBTITLE_REQUEST_ID', '请求编号须为 1 到 128 个字符且不含空白')
        expected = deepcopy(expected_source_binding)
        request = {'asset_id': asset_id, 'cues': cues, 'base_revision': base}
        if expected is not None:
            request['expected_source_binding'] = expected
        raw = _bounded_json(request)
        digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        with ss._lock, ss.db.transaction() as tx, ExitStack() as sources:
            session = ss._row(sid)
            replay = tx.query_one('SELECT * FROM agent_session_subtitle_revisions'
                                  ' WHERE session_id=? AND client_request_id=?', (sid, client_request_id))
            if replay:
                if replay['request_digest'] != digest:
                    raise _error('E_SUBTITLE_IDEMPOTENCY', '同一请求编号提交了不同字幕内容', status=409)
                document = json.loads(replay['document_json'])
                return document
            allowed = {asset['asset_id'] for asset in (session.get('asset_manifest') or {}).get('assets', [])}
            if asset_id not in allowed:
                raise _error('E_SUBTITLE_ASSET', '字幕来源素材不在当前会话素材清单中')
            try:
                asset = ss.ctx.assets.require(asset_id)
            except (EngineError, OSError):
                raise _error('E_SUBTITLE_ASSET', '字幕来源素材已不可用，请重新导入') from None
            normalized = normalize_cues(cues, asset.get('duration'))
            head = tx.query_one('SELECT * FROM agent_session_subtitle_heads WHERE session_id=?', (sid,))
            if head and head['asset_id'] != asset_id:
                raise _error('E_SUBTITLE_ASSET_LOCKED', '当前字幕已绑定另一素材，请在新会话中编辑新素材', status=409)
            current = int(head['current_revision']) if head else 0
            if current != base:
                raise _error('E_SUBTITLE_REVISION_CONFLICT', '字幕版本已更新，请读取当前版本后保存', status=409)
            previous = self.get(sid, current) if head else None
            binding = expected if expected is not None else (previous or {}).get('source_binding')
            if expected is not None or binding is not None or head is None:
                binding = sources.enter_context(_source_binding(asset['path'], binding))
            import uuid
            stamp = datetime.now().astimezone().isoformat(timespec='seconds')
            document_id = head['document_id'] if head else 'subtitle_' + uuid.uuid4().hex[:20]
            document = {**(previous or {}), 'document_id': document_id, 'session_id': sid, 'asset_id': asset_id,
                        'revision': base + 1, 'cues': normalized, 'created_at': stamp, 'updated_at': stamp,
                        'source_binding': binding}
            tx.execute('INSERT INTO agent_session_subtitle_revisions(session_id,revision,document_id,'
                       'client_request_id,request_digest,document_json,created_at) VALUES(?,?,?,?,?,?,?)',
                       (sid, base + 1, document_id, client_request_id, digest, _bounded_json(document), stamp))
            if head:
                updated = tx.execute('UPDATE agent_session_subtitle_heads SET current_revision=?,updated_at=?'
                           ' WHERE session_id=? AND current_revision=?', (base + 1, stamp, sid, base))
                if updated.rowcount != 1:
                    raise _error('E_SUBTITLE_REVISION_CONFLICT', '字幕版本已更新，请重新读取', status=409)
            else:
                tx.execute('INSERT INTO agent_session_subtitle_heads(session_id,document_id,asset_id,'
                           'current_revision,updated_at) VALUES(?,?,?,?,?)', (sid, document_id, asset_id, 1, stamp))
            ss.append_event(sid, run_id, 'subtitle_draft_updated',
                            {'document_id': document_id, 'asset_id': asset_id,
                             'revision': base + 1, 'cue_count': len(normalized)})
            return document
