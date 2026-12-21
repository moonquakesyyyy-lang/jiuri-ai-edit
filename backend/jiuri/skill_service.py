"""Versioned text guidance with explicit activation and immutable run bindings."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
import uuid

from .agent_skill_catalog import skill_catalog
from .agent_tool_registry import TOOLS


class SkillError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def content_sha(content: str) -> str:
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SkillService:
    def __init__(self, db):
        self.db = db

    def _sync_builtins(self):
        catalog = skill_catalog()
        for group in catalog['groups']:
            skill_id = 'builtin:' + group['name']
            lines = [group['label'], '按当前项目状态选择工具，确认和执行条件以服务端工具策略为准。']
            for name in group['tools']:
                spec = TOOLS[name]
                if name in {item['name'] for item in catalog['tools'] if item['ui_only']}:
                    continue
                lines.append(f"{name}：{spec['description']}")
            text = '\n'.join(lines)
            latest = self.db.query_one('SELECT * FROM skill_revisions WHERE skill_id=? '
                                       'ORDER BY revision DESC LIMIT 1', (skill_id,))
            if latest and latest['content_sha'] == content_sha(text) and latest['title'] == group['label']:
                continue
            revision = latest['revision'] + 1 if latest else 1
            self.db.execute('INSERT INTO skill_revisions VALUES(?,?,?,?,?,?)',
                            (skill_id, revision, group['label'], text, content_sha(text), _now()))
            self.db.execute('INSERT OR IGNORE INTO skill_heads VALUES(?,?,?,?,?)',
                            (skill_id, 'builtin', 1, 1, 1))

    def _head(self, skill_id):
        row = self.db.query_one('SELECT * FROM skill_heads WHERE skill_id=?', (skill_id,))
        if not row:
            raise SkillError('E_SKILL_NOT_FOUND', '技能不存在', 404)
        return dict(row)

    def _version(self, skill_id, revision):
        row = self.db.query_one('SELECT * FROM skill_revisions WHERE skill_id=? AND revision=?',
                                (skill_id, revision))
        if not row:
            raise SkillError('E_SKILL_VERSION', '技能版本不存在', 404)
        value = dict(row)
        if value['content_sha'] != content_sha(value['content']):
            raise SkillError('E_SKILL_INTEGRITY', '技能内容校验失败', 409)
        return value

    def _detail(self, skill_id):
        head = self._head(skill_id)
        versions = [dict(row) for row in self.db.query('SELECT revision,title,content_sha,created_at '
            'FROM skill_revisions WHERE skill_id=? ORDER BY revision DESC', (skill_id,))]
        return {**head, 'enabled': bool(head['enabled']), 'latest_revision': versions[0]['revision'],
                'versions': versions, 'active': self._version(skill_id, head['active_revision'])}

    def list(self):
        with self.db.transaction():
            self._sync_builtins()
            return {'catalog': skill_catalog(), 'skills': [self._detail(row['skill_id'])
                for row in self.db.query('SELECT skill_id FROM skill_heads ORDER BY kind,skill_id')]}

    def read(self, skill_id, revision=None):
        with self.db.transaction():
            self._sync_builtins()
            head = self._head(skill_id)
            if revision is not None:
                self._positive_integer(revision, 'revision')
            return self._version(skill_id, revision if revision is not None else head['active_revision'])

    @staticmethod
    def _positive_integer(value, field, allow_zero=False):
        if type(value) is not int or value < (0 if allow_zero else 1):
            raise SkillError('E_SKILL_INPUT', f'{field} 必须是有效版本号')

    def save(self, payload, skill_id=None):
        if not isinstance(payload, dict) or set(payload) - {'title', 'content', 'base_revision'}:
            raise SkillError('E_SKILL_INPUT', '技能参数无效')
        title, content = payload.get('title'), payload.get('content')
        if not isinstance(title, str) or not title.strip() or len(title) > 100:
            raise SkillError('E_SKILL_INPUT', '技能名称需为 1–100 个字符')
        if not isinstance(content, str) or not content.strip() or len(content) > 12000:
            raise SkillError('E_SKILL_INPUT', '技能指引需为 1–12000 个字符')
        base = payload.get('base_revision', 0)
        self._positive_integer(base, 'base_revision', allow_zero=True)
        with self.db.transaction():
            if skill_id:
                head = self._head(skill_id)
                if head['kind'] != 'text':
                    raise SkillError('E_SKILL_BUILTIN', '内置技能说明由软件版本维护', 409)
                latest = self.db.query_one('SELECT MAX(revision) AS revision FROM skill_revisions '
                                           'WHERE skill_id=?', (skill_id,))['revision']
            else:
                skill_id, latest = 'text:' + uuid.uuid4().hex, 0
            if base != latest:
                raise SkillError('E_SKILL_CONFLICT', '技能版本已更新，请刷新后保存', 409)
            revision = latest + 1
            self.db.execute('INSERT INTO skill_revisions VALUES(?,?,?,?,?,?)',
                            (skill_id, revision, title.strip(), content, content_sha(content), _now()))
            if not latest:
                self.db.execute('INSERT INTO skill_heads VALUES(?,?,?,?,?)', (skill_id, 'text', 1, 0, 1))
            return self._detail(skill_id)

    def set_state(self, skill_id, payload):
        if not isinstance(payload, dict) or set(payload) - {'active_revision', 'enabled', 'expected_state_revision'}:
            raise SkillError('E_SKILL_INPUT', '技能状态参数无效')
        expected = payload.get('expected_state_revision')
        self._positive_integer(expected, 'expected_state_revision')
        if 'enabled' in payload and type(payload['enabled']) is not bool:
            raise SkillError('E_SKILL_INPUT', 'enabled 必须为布尔值')
        if 'active_revision' in payload:
            self._positive_integer(payload['active_revision'], 'active_revision')
        with self.db.transaction():
            self._sync_builtins()
            head = self._head(skill_id)
            if head['state_revision'] != expected:
                raise SkillError('E_SKILL_CONFLICT', '技能生效状态已更新，请刷新后重试', 409)
            revision = payload.get('active_revision', head['active_revision'])
            self._version(skill_id, revision)
            self.db.execute('UPDATE skill_heads SET active_revision=?,enabled=?,state_revision=state_revision+1 '
                'WHERE skill_id=?', (revision, int(payload.get('enabled', bool(head['enabled']))), skill_id))
            self._check_limits()
            return self._detail(skill_id)

    def _active_versions(self):
        rows = self.db.query('SELECT skill_id,kind,active_revision FROM skill_heads WHERE enabled=1 ORDER BY skill_id')
        versions = [{**self._version(row['skill_id'], row['active_revision']), 'kind': row['kind']} for row in rows]
        if len(versions) > 64 or sum(len(item['content']) for item in versions) > 64000:
            raise SkillError('E_SKILL_LIMIT', '已启用技能的指引总量超限，请停用部分技能', 409)
        return versions

    def _active_references(self):
        totals = self.db.query_one('SELECT COUNT(*) AS count,COALESCE(SUM(length(r.content)),0) AS chars '
            'FROM skill_heads h JOIN skill_revisions r ON r.skill_id=h.skill_id '
            'AND r.revision=h.active_revision WHERE h.enabled=1')
        if totals['count'] > 64 or totals['chars'] > 64000:
            raise SkillError('E_SKILL_LIMIT', '已启用技能的指引总量超限，请停用部分技能', 409)
        rows = self.db.query('SELECT skill_id,kind,active_revision FROM skill_heads WHERE enabled=1 ORDER BY skill_id')
        references = []
        for row in rows:
            version = self._version(row['skill_id'], row['active_revision'])
            references.append({key: version[key] for key in ('skill_id', 'revision', 'title', 'content_sha')}
                              | {'kind': row['kind']})
        return references

    def _check_limits(self):
        totals = self.db.query_one('SELECT COUNT(*) AS count,COALESCE(SUM(length(r.content)),0) AS chars '
            'FROM skill_heads h JOIN skill_revisions r ON r.skill_id=h.skill_id '
            'AND r.revision=h.active_revision WHERE h.enabled=1')
        if totals['count'] > 64 or totals['chars'] > 64000:
            raise SkillError('E_SKILL_LIMIT', '已启用技能的指引总量超限，请停用部分技能', 409)

    def pin_run(self, session_id, run_id):
        if not isinstance(run_id, str) or not run_id or len(run_id) > 160:
            raise SkillError('E_SKILL_RUN', '需要有效的运行编号')
        with self.db.transaction():
            saved = self.db.query_one('SELECT snapshot_json FROM skill_run_snapshots WHERE session_id=? AND run_id=?',
                                      (session_id, run_id))
            if saved:
                try:
                    snapshot = json.loads(saved['snapshot_json'])
                except (TypeError, ValueError) as exc:
                    raise SkillError('E_SKILL_INTEGRITY', '运行技能快照格式无效', 409) from exc
            else:
                if not self.db.query_one('SELECT 1 FROM agent_sessions WHERE session_id=?', (session_id,)):
                    raise SkillError('E_SKILL_SESSION', '会话不存在', 404)
                self._sync_builtins()
                snapshot = {'catalog_version': skill_catalog()['catalog_version'],
                            'registry_digest': skill_catalog()['registry_digest'],
                            'skills': self._active_references()}
                self.db.execute('INSERT INTO skill_run_snapshots VALUES(?,?,?,?)',
                    (session_id, run_id, json.dumps(snapshot, ensure_ascii=False, sort_keys=True), _now()))
            versions = self._validate_snapshot(snapshot)
            if sum(len(version['content']) for version in versions) > 64000:
                raise SkillError('E_SKILL_LIMIT', '本轮技能指引总量超限，请停用部分技能', 409)
            return snapshot

    def _validate_snapshot(self, snapshot):
        if (not isinstance(snapshot, dict)
                or type(snapshot.get('catalog_version')) is not int
                or not isinstance(snapshot.get('registry_digest'), str)
                or len(snapshot['registry_digest']) != 64
                or not isinstance(snapshot.get('skills'), list)
                or len(snapshot['skills']) > 64):
            raise SkillError('E_SKILL_INTEGRITY', '运行技能快照格式无效', 409)
        seen = set()
        versions = []
        for item in snapshot['skills']:
            if (not isinstance(item, dict)
                    or not isinstance(item.get('skill_id'), str)
                    or type(item.get('revision')) is not int
                    or not isinstance(item.get('content_sha'), str)
                    or item.get('kind') not in ('builtin', 'text')
                    or not isinstance(item.get('title'), str)
                    or item['skill_id'] in seen):
                raise SkillError('E_SKILL_INTEGRITY', '运行技能快照格式无效', 409)
            seen.add(item['skill_id'])
            version = self._version(item['skill_id'], item['revision'])
            head = self._head(item['skill_id'])
            if (version['content_sha'] != item['content_sha']
                    or version['title'] != item['title']
                    or head['kind'] != item['kind']):
                raise SkillError('E_SKILL_INTEGRITY', '运行技能快照校验失败', 409)
            versions.append(version)
        return versions

    def discover(self, session_id, run_id):
        snapshot = self.pin_run(session_id, run_id)
        return [{key: item[key] for key in ('skill_id', 'revision', 'title', 'content_sha', 'kind')}
                for item in snapshot['skills']]

    def list_runs(self, session_id):
        rows = self.db.query('SELECT run_id,created_at,snapshot_json FROM skill_run_snapshots '
                             'WHERE session_id=? ORDER BY created_at DESC LIMIT 50', (session_id,))
        result = []
        for row in rows:
            try:
                snapshot = json.loads(row['snapshot_json'])
            except (TypeError, ValueError) as exc:
                raise SkillError('E_SKILL_INTEGRITY', '运行技能快照格式无效', 409) from exc
            self._validate_snapshot(snapshot)
            skills = []
            for item in snapshot.get('skills', []):
                skills.append({key: item[key] for key in ('skill_id', 'revision', 'title', 'content_sha', 'kind')})
            result.append({'run_id': row['run_id'], 'created_at': row['created_at'],
                           'catalog_version': snapshot['catalog_version'],
                           'registry_digest': snapshot['registry_digest'], 'skills': skills})
        return result

    def read_for_run(self, session_id, run_id, skill_id):
        for item in self.pin_run(session_id, run_id)['skills']:
            if item['skill_id'] == skill_id:
                version = self._version(skill_id, item['revision'])
                if version['content_sha'] != item['content_sha']:
                    raise SkillError('E_SKILL_INTEGRITY', '运行技能内容校验失败', 409)
                if len(version['content']) > 12000:
                    raise SkillError('E_SKILL_LIMIT', '技能指引长度超出限制', 409)
                return {**item, 'content': version['content']}
        raise SkillError('E_SKILL_INACTIVE', '该技能未在本轮启用', 404)
