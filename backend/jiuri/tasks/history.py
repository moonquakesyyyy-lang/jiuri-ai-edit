from __future__ import annotations

import re
import uuid

from ..engine.ffmpeg import EngineError
from .. import errors
from ..events import now_iso


RELATIONS = """WITH task_projects AS (
    SELECT task_id,session_id FROM agent_submission_intents WHERE task_id<>''
    UNION
    SELECT json_extract(payload,'$.task_id'),session_id FROM agent_session_events
    WHERE event_type IN ('execution_result','execution_state') AND json_valid(payload)
      AND json_extract(payload,'$.task_id') IS NOT NULL
      AND COALESCE(json_extract(payload,'$.system'),'v2')='v2'
    UNION
    SELECT json_extract(task_binding,'$.task_id'),session_id FROM agent_sessions
    WHERE json_valid(task_binding) AND json_extract(task_binding,'$.system')='v2'
    UNION
    SELECT task_id,session_id FROM project_task_references
), linked AS (
    SELECT DISTINCT tp.task_id,tp.session_id FROM task_projects tp
    JOIN agent_sessions s ON s.session_id=tp.session_id
) """

PROJECT_TITLE = """COALESCE(NULLIF(i.title,''),
    NULLIF(json_extract(st.document_json,'$.title'),''),
    NULLIF(json_extract(sp.document_json,'$.title'),''),
    (SELECT SUBSTR(text,1,120) FROM agent_session_messages m WHERE m.session_id=s.session_id
        AND m.role='user' ORDER BY m.ts DESC,m.rowid DESC LIMIT 1),'新作品')"""
PROJECT_JOIN = """LEFT JOIN project_space_index i ON i.session_id=s.session_id
    LEFT JOIN agent_session_story_heads sh ON sh.session_id=s.session_id
    LEFT JOIN agent_session_story_revisions st ON st.session_id=s.session_id AND st.revision=sh.current_revision
    LEFT JOIN agent_session_speech_heads ph ON ph.session_id=s.session_id
    LEFT JOIN agent_session_speech_revisions sp ON sp.session_id=s.session_id AND sp.revision=ph.current_revision"""


def task_ids(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 200 or any(
            not isinstance(item, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', item) for item in value):
        raise EngineError(errors.E_VALIDATION, '请选择 1 到 200 条任务')
    return list(dict.fromkeys(value))


class TaskHistoryService:
    def __init__(self, ctx):
        self.ctx = ctx
        self.db = ctx.db

    def projects(self):
        return [dict(row, archived=bool(row['archived'])) for row in self.db.query(
            f"SELECT s.session_id,{PROJECT_TITLE} AS title,COALESCE(i.archived,0) AS archived "
            f"FROM agent_sessions s {PROJECT_JOIN} ORDER BY title,s.session_id")]

    def annotate(self, tasks):
        if not tasks:
            return tasks
        identifiers = [task['task_id'] for task in tasks]
        marks = ','.join('?' for _ in identifiers)
        relationships = self.db.query(RELATIONS +
            f"SELECT l.task_id,l.session_id,{PROJECT_TITLE} AS title,COALESCE(i.archived,0) AS archived "
            f"FROM linked l JOIN agent_sessions s ON s.session_id=l.session_id {PROJECT_JOIN} "
            f"WHERE l.task_id IN ({marks}) ORDER BY archived,title,l.session_id", tuple(identifiers))
        by_task = {}
        for row in relationships:
            by_task.setdefault(row['task_id'], []).append({
                'session_id': row['session_id'], 'title': row['title'], 'archived': bool(row['archived'])})
        metadata = {row['task_id']: dict(row) for row in self.db.query(
            "SELECT h.task_id,h.category_id,h.hidden,COALESCE(c.name,'') AS category_name "
            f"FROM task_history h LEFT JOIN task_categories c ON c.category_id=h.category_id WHERE h.task_id IN ({marks})",
            tuple(identifiers))}
        for task in tasks:
            projects = by_task.get(task['task_id'], [])
            history = metadata.get(task['task_id'], {})
            task.update(projects=projects, session_id=projects[0]['session_id'] if projects else '',
                        project_title=projects[0]['title'] if projects else '',
                        category_id=history.get('category_id', ''), category_name=history.get('category_name', ''),
                        history_hidden=bool(history.get('hidden', 0)))
        return tasks

    def list(self, limit=50, offset=0, query='', state=None, session_id='', category_id=''):
        clauses = ['COALESCE(h.hidden,0)=0']
        params = []
        if state:
            clauses.append('t.state=?')
            params.append(state)
        if category_id:
            clauses.append("COALESCE(h.category_id,'')=?")
            params.append('' if category_id == '__uncategorized__' else category_id)
        if session_id == '__unassigned__':
            clauses.append('NOT EXISTS(SELECT 1 FROM linked l WHERE l.task_id=t.task_id)')
        elif session_id:
            clauses.append('EXISTS(SELECT 1 FROM linked l WHERE l.task_id=t.task_id AND l.session_id=?)')
            params.append(session_id)
        if query.strip():
            needle = '%' + query.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            clauses.append("(t.task_id LIKE ? ESCAPE '\\' OR t.type LIKE ? ESCAPE '\\' "
                           "OR c.name LIKE ? ESCAPE '\\' OR t.result LIKE ? ESCAPE '\\' "
                           f"OR EXISTS(SELECT 1 FROM linked l JOIN agent_sessions s ON s.session_id=l.session_id {PROJECT_JOIN} "
                           f"WHERE l.task_id=t.task_id AND {PROJECT_TITLE} LIKE ? ESCAPE '\\'))")
            params.extend([needle] * 5)
        source = "FROM tasks t LEFT JOIN task_history h ON h.task_id=t.task_id "
        source += "LEFT JOIN task_categories c ON c.category_id=h.category_id WHERE " + ' AND '.join(clauses)
        with self.db._lock:
            total = self.db.query_one(RELATIONS + 'SELECT COUNT(*) AS total ' + source, tuple(params))['total']
            rows = self.db.query(RELATIONS + 'SELECT t.* ' + source +
                                 ' ORDER BY t.created_at DESC,t.rowid DESC LIMIT ? OFFSET ?',
                                 tuple(params + [limit, offset]))
            tasks = [self.ctx.manager.store._row_to_task(row) for row in rows]
            self.annotate(tasks)
        for task in tasks:
            task['last_event_seq'] = int(task.get('seq') or 0)
            task['queue_position'] = self.ctx.manager._queue_position(task['task_id']) if task['state'] == 'queued' else 0
        return {'tasks': tasks, 'count': len(tasks), 'total': total, 'has_more': offset + len(tasks) < total}

    def categories(self):
        with self.db._lock:
            categories = [dict(row) for row in self.db.query(
                "SELECT c.category_id,c.name,c.revision,COUNT(t.task_id) AS task_count FROM task_categories c "
                "LEFT JOIN task_history h ON h.category_id=c.category_id AND h.hidden=0 "
                "LEFT JOIN tasks t ON t.task_id=h.task_id GROUP BY c.category_id ORDER BY c.name_key,c.category_id")]
            total = self.db.query_one("SELECT COUNT(*) AS total FROM tasks t LEFT JOIN task_history h "
                                      "ON h.task_id=t.task_id WHERE COALESCE(h.hidden,0)=0")['total']
            return {'categories': categories, 'projects': self.projects(), 'total': total}

    @staticmethod
    def _name(value):
        if not isinstance(value, str):
            raise EngineError(errors.E_VALIDATION, '分类名称须为 1 到 60 字')
        name = ' '.join(value.split())
        if not 1 <= len(name) <= 60:
            raise EngineError(errors.E_VALIDATION, '分类名称须为 1 到 60 字')
        return name

    def create_category(self, name, request_id):
        name = self._name(name)
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
            raise EngineError(errors.E_VALIDATION, '分类请求编号无效')
        with self.db.transaction():
            replay = self.db.query_one('SELECT * FROM task_categories WHERE client_request_id=?', (request_id,))
            if replay:
                if replay['name'] != name:
                    raise EngineError(errors.E_CONFLICT, '同一分类请求的名称已变化')
                count = self.db.query_one('SELECT COUNT(*) AS count FROM task_history h JOIN tasks t ON t.task_id=h.task_id '
                                          'WHERE h.category_id=? AND h.hidden=0', (replay['category_id'],))['count']
                return {**{key: replay[key] for key in ('category_id', 'name', 'revision')}, 'task_count': count}
            if self.db.query_one('SELECT 1 FROM task_categories WHERE name_key=?', (name.casefold(),)):
                raise EngineError(errors.E_CONFLICT, '分类名称已存在')
            category_id, stamp = 'cat_' + uuid.uuid4().hex[:20], now_iso()
            self.db.execute('INSERT INTO task_categories VALUES(?,?,?,1,?,?,?)',
                            (category_id, name, name.casefold(), request_id, stamp, stamp))
        return {'category_id': category_id, 'name': name, 'revision': 1, 'task_count': 0}

    def _category(self, category_id, revision):
        row = self.db.query_one('SELECT * FROM task_categories WHERE category_id=?', (category_id,))
        if not row:
            raise EngineError(errors.E_NOT_FOUND, '分类不存在')
        if type(revision) is not int or revision != row['revision']:
            raise EngineError(errors.E_CONFLICT, '分类已更新，请刷新后重试')
        return row

    def rename_category(self, category_id, name, revision):
        name = self._name(name)
        with self.db.transaction():
            self._category(category_id, revision)
            if self.db.query_one('SELECT 1 FROM task_categories WHERE name_key=? AND category_id<>?',
                                 (name.casefold(), category_id)):
                raise EngineError(errors.E_CONFLICT, '分类名称已存在')
            self.db.execute('UPDATE task_categories SET name=?,name_key=?,revision=revision+1,updated_at=? WHERE category_id=?',
                            (name, name.casefold(), now_iso(), category_id))
            count = self.db.query_one('SELECT COUNT(*) AS count FROM task_history h JOIN tasks t ON t.task_id=h.task_id '
                                      'WHERE h.category_id=? AND h.hidden=0', (category_id,))['count']
        return {'category_id': category_id, 'name': name, 'revision': revision + 1, 'task_count': count}

    def remove_category(self, category_id, revision):
        with self.db.transaction():
            self._category(category_id, revision)
            self.db.execute("UPDATE task_history SET category_id='',revision=revision+1,updated_at=? WHERE category_id=?",
                            (now_iso(), category_id))
            self.db.execute('DELETE FROM task_categories WHERE category_id=?', (category_id,))
        return {'category_id': category_id, 'deleted': True}

    def assign(self, identifiers, category_id):
        identifiers = task_ids(identifiers)
        if not isinstance(category_id, str):
            raise EngineError(errors.E_VALIDATION, '请选择有效分类')
        with self.db.transaction():
            if category_id and not self.db.query_one('SELECT 1 FROM task_categories WHERE category_id=?', (category_id,)):
                raise EngineError(errors.E_NOT_FOUND, '分类不存在')
            for task_id in identifiers:
                row = self.db.query_one('SELECT COALESCE(h.hidden,0) AS hidden FROM tasks t '
                                        'LEFT JOIN task_history h ON h.task_id=t.task_id WHERE t.task_id=?', (task_id,))
                if not row or row['hidden']:
                    raise EngineError(errors.E_CONFLICT, '所选任务已移除，请刷新后重试')
            stamp = now_iso()
            self.db.executemany('INSERT INTO task_history(task_id,category_id,updated_at) VALUES(?,?,?) '
                               'ON CONFLICT(task_id) DO UPDATE SET category_id=excluded.category_id,'
                               'revision=task_history.revision+1,updated_at=excluded.updated_at',
                               [(task_id, category_id, stamp) for task_id in identifiers])
        return {'updated': identifiers, 'category_id': category_id}
