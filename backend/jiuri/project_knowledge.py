"""Immutable article evidence and user-confirmed, revisioned project knowledge.

save_source consumes an already-read article with url/text and reader metadata.
content_hash is SHA256 of the exact UTF-8 text; snapshot_hash covers the canonical
article JSON. Supplied content_hash/content_sha256 must match the computed hash.
save is for the UI confirmation route; model tools may save sources and read
knowledge, but must not expose knowledge save. No fetching occurs in this service.
Only a match with the latest URL revision replays; returning to historical text
creates a new snapshot so source rollbacks remain traceable.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
import uuid
from urllib.parse import urlsplit

from .agent_session_service import SessionError, now_iso


class ProjectKnowledgeError(SessionError):
    pass


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def content_digest(value):
    return hashlib.sha256(dumps(value).encode('utf-8')).hexdigest()


def require(condition, code, message, status=422):
    if not condition:
        raise ProjectKnowledgeError(code, message, status)


def text_field(value, maximum, name, allow_empty=False):
    require(isinstance(value, str) and len(value) <= maximum
            and (allow_empty or bool(value.strip())), 'E_KNOWLEDGE_SCHEMA', f'{name} 内容或长度无效')
    return value


def normalize_content(content):
    require(isinstance(content, dict) and not set(content) - {'entries', 'notes'},
            'E_KNOWLEDGE_SCHEMA', '知识内容字段无效')
    entries = content.get('entries')
    require(isinstance(entries, list) and len(entries) <= 30, 'E_KNOWLEDGE_SCHEMA', 'entries 须为最多30项的列表')
    normalized, seen = [], set()
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {'id', 'claim', 'source_id', 'quote'},
                'E_KNOWLEDGE_SCHEMA', '知识条目须包含 id、claim、source_id、quote')
        identifier = text_field(entry['id'], 128, 'id')
        require(identifier not in seen, 'E_KNOWLEDGE_SCHEMA', '知识条目id重复')
        seen.add(identifier)
        normalized.append({'id': identifier, 'claim': text_field(entry['claim'], 1000, 'claim'),
                           'source_id': text_field(entry['source_id'], 128, 'source_id'),
                           'quote': text_field(entry['quote'], 2000, 'quote')})
    return {'entries': normalized, 'notes': text_field(content.get('notes', ''), 4000, 'notes', True)}


class ProjectKnowledgeService:
    def __init__(self, sessions):
        self.ss, self.db = sessions, sessions.db

    def _session(self, sid, writing=False):
        from .project_space_service import ProjectSpaceService
        if self.db.query_one('SELECT 1 FROM project_delete_receipts WHERE session_id=?', (sid,)):
            raise ProjectKnowledgeError('E_PROJECT_DELETED', '作品已永久删除', 410)
        session = ProjectSpaceService(self.ss.ctx, self.ss)._row(sid)
        if writing and session.get('archived'):
            raise ProjectKnowledgeError('E_PROJECT_ARCHIVED', '请先恢复作品后保存知识与来源', 409)
        return session

    def _source(self, row):
        article = json.loads(row['article_json'])
        require(hashlib.sha256(article['text'].encode('utf-8')).hexdigest() == row['content_hash']
                and content_digest(article) == row['snapshot_hash'],
                'E_KNOWLEDGE_INTEGRITY', '来源快照校验失败', 409)
        latest = self.db.query_one('SELECT source_id,revision,content_hash FROM project_evidence_sources '
                                  'WHERE session_id=? AND url=? ORDER BY revision DESC LIMIT 1',
                                  (row['session_id'], row['url']))
        return {**article, **{key: row[key] for key in
                ('session_id', 'source_id', 'url', 'revision', 'content_hash', 'snapshot_hash', 'created_at')},
                'content_sha256': row['content_hash'], 'title': article.get('title', ''),
                'final_url': article.get('final_url', row['url']),
                'retrieved_at': article.get('retrieved_at', article.get('fetched_at', '')),
                'latest_source_id': latest['source_id'], 'latest_revision': latest['revision'],
                'latest_content_sha256': latest['content_hash'],
                'source_changed': row['source_id'] != latest['source_id']}

    def list_sources(self, sid):
        with self.db.transaction():
            self._session(sid)
            rows = self.db.query('SELECT * FROM project_evidence_sources WHERE session_id=? '
                                 'ORDER BY url,revision DESC', (sid,))
            latest = {}
            result = []
            for row in rows:
                source = self._source(row)
                latest.setdefault(source['url'], source['source_id'])
                summary = {key: source[key] for key in
                           ('session_id', 'source_id', 'url', 'revision', 'content_hash', 'content_sha256',
                            'snapshot_hash', 'created_at', 'retrieved_at', 'final_url',
                            'latest_revision', 'latest_content_sha256')}
                summary.update(title=source.get('title', ''),
                               text_chars=len(source['text']), latest_source_id=latest[source['url']],
                               source_changed=source['source_id'] != latest[source['url']])
                result.append(summary)
            return result

    def get_source(self, sid, source_id):
        with self.db.transaction():
            self._session(sid)
            row = self.db.query('SELECT * FROM project_evidence_sources WHERE session_id=? AND source_id=?',
                                (sid, source_id))
            require(bool(row), 'E_KNOWLEDGE_SOURCE_NOT_FOUND', '来源不属于当前作品或不存在', 404)
            return self._source(row[0])

    def save_source(self, sid, article):
        require(isinstance(article, dict), 'E_KNOWLEDGE_SOURCE', 'article 须为已读取的正文对象')
        require(not set(article) - {'url', 'final_url', 'title', 'text', 'content_sha256',
                'content_hash', 'retrieved_at', 'fetched_at', 'extraction_method', 'truncated'},
                'E_KNOWLEDGE_SOURCE', 'article 含reader契约以外字段')
        article = deepcopy(article)
        url = text_field(article.get('url'), 4096, 'url')
        try:
            parsed = urlsplit(url)
            valid_url = parsed.scheme in ('http', 'https') and bool(parsed.hostname) and not parsed.username and not parsed.password
        except ValueError:
            valid_url = False
        require(valid_url and url == url.strip(), 'E_KNOWLEDGE_SOURCE', '来源须提供有效HTTP URL')
        text = text_field(article.get('text'), 40_000, 'text')
        actual_hash = hashlib.sha256(text.encode('utf-8')).hexdigest()
        require(article.get('content_hash', actual_hash) == actual_hash
                and article.get('content_sha256', actual_hash) == actual_hash,
                'E_KNOWLEDGE_SOURCE_HASH', '正文hash与实际内容不一致')
        article['content_hash'] = actual_hash
        article['content_sha256'] = actual_hash
        if 'fetched_at' in article:
            article.setdefault('retrieved_at', article['fetched_at'])
            del article['fetched_at']
        for field, maximum in (('title', 1000), ('retrieved_at', 128), ('extraction_method', 128), ('final_url', 4096)):
            if field in article:
                text_field(article[field], maximum, field, field == 'title')
        if 'final_url' in article:
            try:
                final = urlsplit(article['final_url'])
                valid_final = final.scheme in ('http', 'https') and bool(final.hostname) and not final.username and not final.password
            except ValueError:
                valid_final = False
            require(valid_final, 'E_KNOWLEDGE_SOURCE', 'final_url须为有效HTTP URL')
        require('truncated' not in article or type(article['truncated']) is bool,
                'E_KNOWLEDGE_SOURCE', 'truncated须为布尔值')
        try:
            encoded = dumps(article)
            require(len(encoded) <= 500_000, 'E_KNOWLEDGE_SOURCE', '来源快照过大')
            snapshot_hash = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
        except (TypeError, ValueError, UnicodeError) as error:
            raise ProjectKnowledgeError('E_KNOWLEDGE_SOURCE', '来源元数据须为有效JSON', 422) from error
        with self.ss._lock, self.db.transaction() as tx:
            self._session(sid, writing=True)
            latest = tx.query_one('SELECT * FROM project_evidence_sources WHERE session_id=? AND url=? '
                                  'ORDER BY revision DESC LIMIT 1', (sid, url))
            if latest and latest['content_hash'] == actual_hash:
                return self._source(latest)
            revision, stamp = (int(latest['revision']) if latest else 0) + 1, now_iso()
            source_id = 'source_' + uuid.uuid4().hex[:20]
            tx.execute('INSERT INTO project_evidence_sources(source_id,session_id,url,revision,content_hash,'
                       'snapshot_hash,article_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
                       (source_id, sid, url, revision, actual_hash, snapshot_hash, encoded, stamp))
            tx.execute('UPDATE agent_sessions SET updated_at=? WHERE session_id=?', (stamp, sid))
            self.ss.append_event(sid, '', 'project_source_saved', {'source_id': source_id, 'revision': revision,
                                                                 'content_hash': actual_hash})
            return self.get_source(sid, source_id)

    def _document(self, sid, row):
        content = json.loads(row['document_json'])
        require(content_digest(content) == row['content_hash'],
                'E_KNOWLEDGE_INTEGRITY', '知识版本校验失败', 409)
        changes = []
        for source_id in dict.fromkeys(entry['source_id'] for entry in content['entries']):
            source = self.get_source(sid, source_id)
            latest = self.db.query_one('SELECT source_id,revision,content_hash FROM project_evidence_sources '
                                      'WHERE session_id=? AND url=? ORDER BY revision DESC LIMIT 1', (sid, source['url']))
            if latest['source_id'] != source_id:
                changes.append({'source_id': source_id, 'latest_source_id': latest['source_id'],
                                'revision': source['revision'], 'latest_revision': latest['revision'],
                                'content_hash': source['content_hash'], 'latest_content_hash': latest['content_hash']})
        return {'session_id': sid, 'knowledge_id': row['knowledge_id'], 'revision': row['revision'],
                'content': content, 'content_hash': row['content_hash'], 'created_at': row['created_at'],
                'source_changed': bool(changes), 'source_changes': changes}

    def get(self, sid, revision=None):
        require(revision is None or type(revision) is int and 0 <= revision < 2**53,
                'E_KNOWLEDGE_REVISION', 'revision 须为非负安全整数', 400)
        with self.db.transaction():
            self._session(sid)
            if revision == 0:
                row = None
            elif revision is None:
                row = self.db.query_one('SELECT r.* FROM agent_session_knowledge_revisions r '
                    'JOIN agent_session_knowledge_heads h ON h.session_id=r.session_id '
                    'AND h.current_revision=r.revision WHERE r.session_id=?', (sid,))
            else:
                row = self.db.query_one('SELECT * FROM agent_session_knowledge_revisions WHERE session_id=? AND revision=?',
                                        (sid, revision))
            if row:
                return self._document(sid, row)
            require(revision in (None, 0), 'E_KNOWLEDGE_NOT_FOUND', '知识版本不存在', 404)
            return {'session_id': sid, 'knowledge_id': '', 'revision': 0, 'content': {'entries': [], 'notes': ''},
                    'content_hash': '', 'created_at': '', 'source_changed': False, 'source_changes': []}

    def save(self, sid, content, base_revision, client_request_id):
        require(type(base_revision) is int and 0 <= base_revision < 2**53 - 1,
                'E_KNOWLEDGE_REVISION', 'base_revision 须为非负安全整数', 400)
        require(isinstance(client_request_id, str) and re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,128}', client_request_id),
                'E_KNOWLEDGE_REQUEST_ID', 'client_request_id 无效', 400)
        normalized = normalize_content(content)
        request_digest = content_digest({'base_revision': base_revision, 'content': normalized})
        with self.ss._lock, self.db.transaction() as tx:
            session = self._session(sid)
            replay = tx.query_one('SELECT * FROM agent_session_knowledge_revisions WHERE session_id=? AND client_request_id=?',
                                  (sid, client_request_id))
            if replay:
                require(replay['request_digest'] == request_digest, 'E_KNOWLEDGE_IDEMPOTENCY', '同一请求编号参数已变化', 409)
                return self._document(sid, replay)
            require(not session.get('archived'), 'E_PROJECT_ARCHIVED', '请先恢复作品后保存知识', 409)
            from .project_space_service import ProjectSpaceService
            require(not ProjectSpaceService(self.ss.ctx, self.ss)._busy(session),
                    'E_PROJECT_BUSY', '当前作品存在待完成操作，暂不能保存知识', 409)
            head = tx.query_one('SELECT * FROM agent_session_knowledge_heads WHERE session_id=?', (sid,))
            current = head['current_revision'] if head else 0
            require(current == base_revision, 'E_KNOWLEDGE_REVISION_CONFLICT', '知识版本已更新，请重新读取', 409)
            for entry in normalized['entries']:
                source = self.get_source(sid, entry['source_id'])
                require(entry['quote'] in source['text'], 'E_KNOWLEDGE_QUOTE', '引文须为来源正文的连续原文', 422)
            knowledge_id = head['knowledge_id'] if head else 'knowledge_' + uuid.uuid4().hex[:20]
            revision, stamp = current + 1, now_iso()
            tx.execute('INSERT INTO agent_session_knowledge_revisions(session_id,revision,knowledge_id,client_request_id,'
                       'request_digest,content_hash,document_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
                       (sid, revision, knowledge_id, client_request_id, request_digest, content_digest(normalized), dumps(normalized), stamp))
            if head:
                updated = tx.execute('UPDATE agent_session_knowledge_heads SET current_revision=?,updated_at=? '
                                     'WHERE session_id=? AND current_revision=?', (revision, stamp, sid, current))
                require(updated.rowcount == 1, 'E_KNOWLEDGE_REVISION_CONFLICT', '知识版本已更新，请重新读取', 409)
            else:
                tx.execute('INSERT INTO agent_session_knowledge_heads(session_id,knowledge_id,current_revision,updated_at) '
                           'VALUES(?,?,?,?)', (sid, knowledge_id, revision, stamp))
            tx.execute('UPDATE agent_sessions SET updated_at=? WHERE session_id=?', (stamp, sid))
            self.ss.append_event(sid, '', 'project_knowledge_saved', {'knowledge_id': knowledge_id, 'revision': revision})
            return self.get(sid, revision)
