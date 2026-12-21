"""Atomic, idempotent copies of a project's revision graph."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
import uuid
from pathlib import Path

from .agent_session_service import SessionError, now_iso

DRAFTS = {
    'knowledge': ('agent_session_knowledge_heads', 'agent_session_knowledge_revisions', 'knowledge_id', 'knowledge_'),
    'brief': ('agent_session_brief_heads', 'agent_session_brief_revisions', 'brief_id', 'brief_'),
    'story': ('agent_session_story_heads', 'agent_session_story_revisions', 'story_id', 'story_'),
    'speech': ('agent_session_speech_heads', 'agent_session_speech_revisions', 'speech_id', 'speech_'),
    'subtitle': ('agent_session_subtitle_heads', 'agent_session_subtitle_revisions', 'document_id', 'subtitle_'),
    'precut': ('agent_session_precut_heads', 'agent_session_precut_revisions', 'document_id', 'precut_'),
}
MEDIA = ('agent_story_media_assets', 'agent_speech_audio_assets')
GEN = ('agent_story_generations', 'agent_speech_generations')


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def new_id(prefix):
    return prefix + uuid.uuid4().hex[:20]


def _json(value, fallback=None):
    if isinstance(value, str):
        if not value:
            return fallback
        try:
            return json.loads(value)
        except ValueError:
            return fallback
    return fallback if value is None else value


class ProjectCopyService:
    def __init__(self, ctx):
        from .project_space_service import ProjectSpaceService
        self.ctx, self.db, self.ss = ctx, ctx.db, ctx.agent_sessions
        self.projects = ProjectSpaceService(ctx)

    # ---------------- 快照与版本 ----------------
    def snapshot(self, sid):
        session = self.projects._row(sid)
        result = {'session': session, 'drafts': {}, 'media': {}, 'generations': {}}
        result['canvases'] = [dict(row) for row in self.db.query(
            'SELECT * FROM creation_canvases WHERE session_id=? AND archived=0 ORDER BY canvas_id', (sid,))]
        result['canvas_revisions'] = [dict(row) for row in self.db.query(
            'SELECT r.* FROM creation_canvas_revisions r JOIN creation_canvases c '
            'ON c.session_id=r.session_id AND c.canvas_id=r.canvas_id '
            'WHERE r.session_id=? AND r.archived=0 AND c.archived=0 ORDER BY r.canvas_id,r.revision', (sid,))]
        result['sentence_documents'] = [dict(row) for row in self.db.query(
            'SELECT * FROM agent_sentence_documents WHERE session_id=? ORDER BY asset_id', (sid,))]
        result['sources'] = [dict(row) for row in self.db.query(
            'SELECT * FROM project_evidence_sources WHERE session_id=? ORDER BY url,revision', (sid,))]
        for kind, (heads, revisions, _field, _prefix) in DRAFTS.items():
            head = self.db.query_one(f'SELECT * FROM {heads} WHERE session_id=?', (sid,))
            result['drafts'][kind] = {
                'head': dict(head) if head else None,
                'rows': [dict(row) for row in self.db.query(
                    f'SELECT * FROM {revisions} WHERE session_id=? ORDER BY revision', (sid,))]}
        result['plans'] = [dict(row) for row in self.db.query(
            'SELECT * FROM agent_session_plans WHERE session_id=? ORDER BY plan_revision', (sid,))]
        for table in MEDIA:
            result['media'][table] = [dict(row) for row in self.db.query(
                f'SELECT * FROM {table} WHERE session_id=? ORDER BY asset_id', (sid,))]
        story_adopted = {row['generation_id'] for row in self.db.query(
            "SELECT DISTINCT generation_id FROM agent_story_media_assets WHERE session_id=?", (sid,))}
        manifest = _json(session.get('asset_manifest'), {}) or {}
        for generation in self.db.query(
                "SELECT record_json FROM agent_story_generations WHERE session_id=? AND status='adopted'", (sid,)):
            record = json.loads(generation['record_json'])
            if record.get('output_asset_id') and any(
                    asset.get('asset_id') == record['output_asset_id'] for asset in manifest.get('assets', [])):
                story_adopted.add(record['generation_id'])
        speech_adopted = {row['generation_id'] for row in self.db.query(
            "SELECT DISTINCT generation_id FROM agent_speech_audio_assets WHERE session_id=?", (sid,))}
        for table, adopted_ids in ((GEN[0], story_adopted), (GEN[1], speech_adopted)):
            result['generations'][table] = [dict(row) for row in self.db.query(
                f'SELECT * FROM {table} WHERE session_id=? ORDER BY generation_id', (sid,))
                if json.loads(row['record_json']).get('generation_id') in adopted_ids]
        result['reviews'] = [dict(row) for row in self.db.query(
            "SELECT * FROM agent_precut_semantic_reviews WHERE session_id=? AND state='succeeded' "
            "ORDER BY review_id", (sid,))]
        result['tasks'] = [task for task in self.projects._tasks(session, check_files=False)
                           if task.get('state') in ('succeeded', 'failed', 'cancelled') and task.get('system') == 'v2']
        known_tasks = {task['task_id'] for task in result['tasks']}
        for reference in self.db.query('SELECT r.task_id,r.kind,t.state FROM project_task_references r '
                'JOIN tasks t ON t.task_id=r.task_id WHERE r.session_id=? '
                "AND t.state IN ('succeeded','failed','cancelled') ORDER BY r.task_id", (sid,)):
            if reference['task_id'] not in known_tasks:
                result['tasks'].append({**dict(reference), 'system': 'v2'})
                known_tasks.add(reference['task_id'])
        result['latest_seq'] = self.ss.latest_seq(sid)
        copied = self.db.query_one(
            'SELECT client_request_id FROM project_copy_receipts WHERE source_session_id=? '
            'ORDER BY created_at DESC LIMIT 1', (sid,))
        result['copy_request_id'] = copied['client_request_id'] if copied else None
        return result

    def version(self, sid):
        return digest(self.snapshot(sid))

    def _insert(self, table, row):
        keys = list(row)
        self.db.execute(f"INSERT INTO {table}({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
                        tuple(row[key] for key in keys))

    # ---------------- 入口 ----------------
    def copy(self, sid, args):
        if not isinstance(args, dict) or set(args) - {'base_revision', 'source_version', 'client_request_id', 'title'}:
            raise SessionError('E_PROJECT_COPY_ARGS', '复制参数无效', 422)
        request_id, version = args.get('client_request_id'), args.get('source_version')
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
            raise SessionError('E_PROJECT_COPY_ARGS', '请提供有效的复制请求编号', 422)
        if not isinstance(version, str) or not re.fullmatch(r'[a-f0-9]{64}', version):
            raise SessionError('E_PROJECT_COPY_ARGS', '请读取作品当前版本后再复制', 422)
        if type(args.get('base_revision')) is not int or args['base_revision'] < 0:
            raise SessionError('E_PROJECT_COPY_ARGS', '作品索引版本无效', 422)
        title = args.get('title')
        if title is not None and (not isinstance(title, str) or len(title) > 120 or not title.strip()):
            raise SessionError('E_PROJECT_TITLE', '副本标题须为 1 到 120 字', 422)
        body_digest = digest(args)
        with self.ss._lock:
            version_row = self.db.query_one(
                'SELECT version FROM project_copy_versions WHERE source_session_id=? AND client_request_id=?',
                (sid, request_id))
            receipt = self.db.query_one(
                'SELECT * FROM project_copy_receipts WHERE source_session_id=? AND client_request_id=?',
                (sid, request_id))
            if receipt:
                if receipt['request_digest'] != body_digest:
                    raise SessionError('E_PROJECT_COPY_IDEMPOTENCY', '同一复制请求编号的参数已变化', 409)
                return self.projects.detail(receipt['target_session_id'])
            if version_row:
                if version_row['version'] != version:
                    raise SessionError('E_PROJECT_COPY_IDEMPOTENCY', '同一复制请求编号的源版本已变化', 409)
            else:
                self._check_source(self.snapshot(sid), args)
                with self.db.transaction():
                    self._insert('project_copy_versions', {'source_session_id': sid,
                        'client_request_id': request_id, 'version': version, 'created_at': now_iso()})
            replay = self._replay(sid, request_id, body_digest)
            if replay:
                return replay
            frozen = self.snapshot(sid)
            self._check_source(frozen, args)
        checked_files, generation_outputs, media_records = self._check_files(frozen)
        with self.ss._lock, self.db.transaction():
            replay = self._replay(sid, request_id, body_digest)
            if replay:
                return replay
            current = self.snapshot(sid)
            self._check_source(current, args)
            if digest(current) != digest(frozen):
                raise SessionError('E_PROJECT_COPY_STALE', '复制期间作品内容已更新，请刷新后重试', 409)
            for path, expected in checked_files.items():
                stat = Path(path).stat()
                if (stat.st_size, stat.st_mtime_ns) != expected:
                    raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '媒体文件在复制期间变化，请核对后重试', 409)
            target, mapping = self._clone(frozen, title, generation_outputs, media_records)
            self._insert('project_copy_receipts', {'source_session_id': sid, 'client_request_id': request_id,
                'request_digest': body_digest, 'target_session_id': target, 'source_version': version,
                'mapping_json': dumps(mapping), 'created_at': now_iso()})
        return self.projects.detail(target)

    def _check_source(self, frozen, args):
        session = frozen['session']
        if session.get('archived'):
            raise SessionError('E_PROJECT_ARCHIVED', '请先恢复作品再复制', 409)
        if self.projects._busy(session):
            raise SessionError('E_PROJECT_BUSY', '作品仍有待完成操作，请处理后复制', 409)
        if int(session.get('index_revision') or 1) != args['base_revision'] or digest(frozen) != args['source_version']:
            raise SessionError('E_PROJECT_COPY_STALE', '作品内容已更新，请刷新详情后再复制', 409)

    def _replay(self, sid, request_id, body_digest):
        row = self.db.query_one(
            'SELECT * FROM project_copy_receipts WHERE source_session_id=? AND client_request_id=?',
            (sid, request_id))
        if not row:
            return None
        if row['request_digest'] != body_digest:
            raise SessionError('E_PROJECT_COPY_IDEMPOTENCY', '同一复制请求编号的参数已变化', 409)
        return self.projects.detail(row['target_session_id'])

    # ---------------- 输入核验 ----------------
    def _check_files(self, frozen):
        checked, generation_outputs, media_records = {}, {}, {}
        from .project_knowledge import content_digest, normalize_content
        evidence = {}
        for source in frozen['sources']:
            article = json.loads(source['article_json'])
            if (hashlib.sha256(article['text'].encode('utf-8')).hexdigest() != source['content_hash']
                    or content_digest(article) != source['snapshot_hash']):
                raise SessionError('E_KNOWLEDGE_INTEGRITY', '来源快照校验失败', 409)
            evidence[source['source_id']] = article['text']
        for revision in frozen['drafts']['knowledge']['rows']:
            document = json.loads(revision['document_json'])
            normalize_content(document)
            if content_digest(document) != revision['content_hash']:
                raise SessionError('E_KNOWLEDGE_INTEGRITY', '知识版本校验失败', 409)
            for entry in document['entries']:
                if entry['source_id'] not in evidence or entry['quote'] not in evidence[entry['source_id']]:
                    raise SessionError('E_KNOWLEDGE_INTEGRITY', '知识引用与当前作品来源不匹配', 409)
        manifest = _json(frozen['session'].get('asset_manifest'), {}) or {}
        scoped_media = {row['asset_id']: json.loads(row['record_json'])
                        for rows in frozen['media'].values() for row in rows}
        assets = {}
        for item in manifest.get('assets', []):
            asset_id = item.get('asset_id')
            try:
                stored = scoped_media[asset_id] if asset_id in scoped_media else self.ctx.assets.require(asset_id)
            except Exception as exc:
                raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '作品素材不可用，请重新读取素材后复制', 409) from exc
            path = Path(stored['path'])
            if path.is_symlink() or not path.is_file():
                raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '作品素材位置发生变化，请重新导入后复制', 409)
            stat = path.stat()
            checked[str(path)] = (stat.st_size, stat.st_mtime_ns)
            assets[asset_id] = stored
        for kind in ('brief', 'story', 'subtitle', 'precut'):
            for revision in frozen['drafts'][kind]['rows']:
                document = json.loads(revision['document_json'])
                if kind == 'brief':
                    head = frozen['drafts']['brief']['head']
                    references = ([document['reference_asset_id']]
                                  if head and revision['revision'] == head['current_revision']
                                  and document.get('reference_asset_id') else [])
                elif kind == 'story':
                    content = document
                    references = [asset_id for shot in content.get('shots', [])
                                  for asset_id in shot.get('source_asset_ids', [])]
                    references += [asset_id for item in [*content.get('characters', []), *content.get('scenes', [])]
                                   for asset_id in item.get('reference_asset_ids', [])]
                elif kind == 'subtitle':
                    head = frozen['drafts']['subtitle']['head']
                    references = [head['asset_id']] if head else []
                else:
                    references = [document.get('asset_id')] if document.get('asset_id') else []
                if not set(references) <= set(assets):
                    raise SessionError('E_PROJECT_COPY_ASSET_SCOPE', '作品草稿引用的素材不在其清单中', 409)
        for table, rows in frozen['media'].items():
            for row in rows:
                record = json.loads(row['record_json'])
                path = Path(record['path'])
                if path.is_symlink() or not path.is_file():
                    raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '已采纳媒体不可用，请恢复后复制', 409)
                stat = path.stat()
                with path.open('rb') as stream:
                    actual = hashlib.file_digest(stream, 'sha256').hexdigest()
                if actual != record.get('fingerprint'):
                    raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '已采纳媒体内容已变化，请核对后复制', 409)
                checked[str(path)] = (stat.st_size, stat.st_mtime_ns)
                generation_table = GEN[0] if table == MEDIA[0] else GEN[1]
                generation_id = (record.get('source_generation_id') if table == MEDIA[0]
                                 else record.get('generation_id'))
                index = int(row['output_index'])
                generation_outputs.setdefault((generation_table, generation_id), {})[index] = {
                    'path': str(path), 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns}
                media_records[(generation_table, generation_id, index)] = record
        for table, rows in frozen['generations'].items():
            for row in rows:
                generation = json.loads(row['record_json'])
                generation_id = generation['generation_id']
                proofs = generation_outputs.setdefault((table, generation_id), {})
                if table == GEN[1]:
                    continue
                if generation.get('kind') == 'image' or proofs:
                    if not proofs:
                        raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '关键帧采纳记录不完整', 409)
                    continue
                asset = assets.get(generation.get('output_asset_id'))
                if not asset:
                    raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '生成视频素材不在作品清单中', 409)
                index = self._adoption_index(frozen['session']['session_id'], generation_id)
                path = Path(asset['path'])
                stat = path.stat()
                proofs.setdefault(index, {'path': str(path), 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns})
        return checked, generation_outputs, media_records

    def _adoption_index(self, sid, generation_id):
        row = self.db.query_one(
            'SELECT output_index FROM agent_story_generation_adoptions '
            'WHERE session_id=? AND generation_id=? ORDER BY adopted_revision DESC LIMIT 1',
            (sid, generation_id))
        return int(row['output_index']) if row else 0

    # ---------------- 素材与关系复制 ----------------
    def _shared_manifest(self, frozen, mapping):
        manifest = deepcopy(_json(frozen['session'].get('asset_manifest'), {}) or {})
        for item in manifest.get('assets', []):
            mapping.setdefault(item['asset_id'], item['asset_id'])
            item['asset_id'] = mapping[item['asset_id']]
        return manifest

    def _clone(self, frozen, title, generation_outputs, media_records):
        old = frozen['session']
        source_sid = old['session_id']
        target = 'sess_' + uuid.uuid4().hex[:14]
        stamp = now_iso()
        mapping = {source_sid: target}
        for row in frozen['sources']:
            mapping[row['source_id']] = new_id('source_')
        for kind, (_heads, _revisions, field, prefix) in DRAFTS.items():
            for row in frozen['drafts'][kind]['rows']:
                mapping.setdefault(row[field], new_id(prefix))
        for row in frozen['plans']:
            plan = json.loads(row['plan'])
            if plan.get('plan_id'):
                mapping.setdefault(plan['plan_id'], new_id('plan_'))
        for table, rows in frozen['media'].items():
            prefix = 'story_image_' if table == MEDIA[0] else 'speech_audio_'
            for row in rows:
                mapping.setdefault(row['asset_id'], new_id(prefix))
        for row in frozen['drafts']['precut']['rows']:
            for item in json.loads(row['document_json']).get('candidates', []) or []:
                if item.get('candidate_id'):
                    mapping.setdefault(item['candidate_id'], new_id('candidate_'))
        for table, rows in frozen['generations'].items():
            prefix = 'sg_' if table == GEN[0] else 'spg_'
            for row in rows:
                mapping.setdefault(row['generation_id'], new_id(prefix))
        for row in frozen['reviews']:
            mapping.setdefault(row['review_id'], new_id('semantic_'))
        for asset in (_json(old.get('asset_manifest'), {}) or {}).get('assets', []):
            if isinstance(asset, dict) and asset.get('asset_id'):
                mapping.setdefault(asset['asset_id'], asset['asset_id'])

        def rewrite(value, key=''):
            if isinstance(value, dict):
                return {name: rewrite(item, name) for name, item in value.items()}
            if isinstance(value, list):
                return [rewrite(item, key) for item in value]
            if isinstance(value, str) and (key.endswith('_id') or key.endswith('_ids')):
                return mapping.get(value, value)
            return value

        from .precut_semantic import subtitle_binding
        subtitle_head = frozen['drafts']['subtitle']['head']
        subtitle_asset = (mapping.get(subtitle_head['asset_id'], subtitle_head['asset_id'])
                          if subtitle_head else '')
        subtitle_docs = {}
        for row in frozen['drafts']['subtitle']['rows']:
            document = rewrite(deepcopy(json.loads(row['document_json'])))
            document.update(document_id=mapping[row['document_id']], revision=int(row['revision']),
                            asset_id=subtitle_asset, created_at=stamp, updated_at=stamp)
            subtitle_docs[int(row['revision'])] = document

        def rebind_binding(binding):
            if not isinstance(binding, dict):
                return binding
            revision = int(binding.get('revision') or 0)
            document = subtitle_docs.get(revision)
            payload = {'document_id': mapping.get(binding.get('document_id'), binding.get('document_id')),
                'revision': binding.get('revision'),
                'asset_id': mapping.get(binding.get('asset_id'), binding.get('asset_id')),
                'cues': document.get('cues') if document is not None else binding.get('cues'),
                'source_binding': document.get('source_binding') if document is not None else binding.get('source_binding')}
            return subtitle_binding(payload)

        def rebind(value):
            if isinstance(value, list):
                return [rebind(item) for item in value]
            if not isinstance(value, dict):
                return value
            result = {}
            for name, item in value.items():
                if name in ('subtitle_binding', 'semantic_subtitle_binding') and isinstance(item, dict):
                    result[name] = rebind_binding(item)
                else:
                    result[name] = rebind(item)
            return result

        manifest = self._shared_manifest(frozen, mapping)
        new_plan_id = mapping.get(old.get('plan_id') or '') or new_id('plan_')
        session = {name: deepcopy(old[name]) for name in (
            'workspace', 'material_root', 'output_dir', 'plan_revision', 'asset_manifest_revision')}
        session.update(session_id=target, state='idle', task_binding='', operation_ref='', last_run_id='',
                       plan_id=new_plan_id, asset_manifest=dumps(manifest),
                       created_at=stamp, updated_at=stamp)
        self._insert('agent_sessions', session)
        source_title = self.projects._project(old)['title']
        self._insert('project_space_index', {'session_id': target,
            'title': title or (source_title[:117] + ' 副本'), 'archived': 0, 'revision': 1,
            'created_at': stamp, 'updated_at': stamp})

        for row in frozen.get('canvases', []):
            canvas = rewrite(json.loads(row['document_json']))
            canvas.update(project_id=target, session_id=target, owner_scope='single-user-local')
            for node in canvas.get('nodes', []):
                data = node.get('data') if isinstance(node, dict) else None
                if isinstance(data, dict) and isinstance(data.get('refs'), list):
                    data['refs'] = [mapping.get(ref, ref) for ref in data['refs']]
            self._insert('creation_canvases', {**row, 'session_id': target, 'project_id': target,
                'revision': int(canvas['revision']), 'document_json': dumps(canvas), 'updated_at': stamp})
        for row in frozen.get('canvas_revisions', []):
            canvas = rewrite(json.loads(row['document_json']))
            canvas.update(project_id=target, session_id=target, owner_scope='single-user-local')
            for node in canvas.get('nodes', []):
                data = node.get('data') if isinstance(node, dict) else None
                if isinstance(data, dict) and isinstance(data.get('refs'), list):
                    data['refs'] = [mapping.get(ref, ref) for ref in data['refs']]
            self._insert('creation_canvas_revisions', {**row, 'canvas_id': canvas['canvas_id'], 'session_id': target,
                'archived': 0,
                'document_json': dumps(canvas)})

        story_docs = {}
        for source in frozen['sources']:
            self._insert('project_evidence_sources', {**source, 'session_id': target,
                         'source_id': mapping[source['source_id']]})
        for sentence in frozen.get('sentence_documents', []):
            copied = rewrite(json.loads(sentence['document_json']))
            origin = copied.get('origin')
            if isinstance(origin, dict) and origin.get('kind') == 'subtitle_document':
                subtitle = subtitle_docs.get(origin.get('revision'))
                if subtitle and subtitle['document_id'] == origin.get('document_id'):
                    origin['digest'] = digest(subtitle)
            self._insert('agent_sentence_documents', {**sentence, 'session_id': target,
                'asset_id': copied['asset_id'], 'document_json': dumps(copied)})
        for kind, (heads, revisions, field, _prefix) in DRAFTS.items():
            for old_row in frozen['drafts'][kind]['rows']:
                row = deepcopy(old_row)
                if kind == 'subtitle':
                    document = subtitle_docs[int(row['revision'])]
                else:
                    document = rewrite(rebind(json.loads(row['document_json'])))
                if kind == 'story':
                    story_docs[int(row['revision'])] = document
                row.update(session_id=target, **{field: mapping[row[field]]}, document_json=dumps(document),
                           client_request_id='copy-' + uuid.uuid4().hex,
                           request_digest=digest({'copy': target, 'document': document}),
                           created_at=stamp)
                if kind == 'knowledge':
                    row['content_hash'] = digest(document)
                self._insert(revisions, row)
            head = frozen['drafts'][kind]['head']
            if head:
                copied_head = {**head, 'session_id': target, field: mapping[head[field]], 'updated_at': stamp}
                if kind in ('subtitle', 'precut'):
                    copied_head['asset_id'] = mapping.get(head['asset_id'], head['asset_id'])
                self._insert(heads, copied_head)

        for old_row in frozen['plans']:
            row = deepcopy(old_row)
            plan = rewrite(rebind(json.loads(row['plan'])))
            plan['plan_id'] = new_plan_id
            plan['session_id'] = target
            binding = (plan.get('source') or {}).get('sentence_binding')
            if binding:
                from .sentence_edit import shot_signature
                binding['session_id'] = target
                binding['shot_digest'] = shot_signature(plan['shots'])
                for document in binding['documents']:
                    row_document = self.db.query_one('SELECT document_json FROM agent_sentence_documents WHERE session_id=? AND asset_id=? AND revision=?',
                        (target, document['asset_id'], document['revision']))
                    if row_document:
                        document['digest'] = digest(json.loads(row_document['document_json']))
            for shot in plan.get('shots', []) or []:
                if shot.get('shot_id'):
                    shot['shot_id'] = new_id('shot_')
            row.update(session_id=target, plan=dumps(plan), created_at=stamp)
            self._insert('agent_session_plans', row)

        from .story_generation import _shot_anchor_digest
        for table, rows in frozen['media'].items():
            for old_row in rows:
                record = json.loads(old_row['record_json'])
                row = rewrite(deepcopy(old_row))
                row.update(session_id=target, created_at=stamp)
                copied = rewrite(deepcopy(record))
                copied['session_id'] = target
                if table == MEDIA[0]:
                    revision = int(record.get('story_revision') or 0)
                    content = story_docs.get(revision) or (story_docs[max(story_docs)] if story_docs else None)
                    shot = next((item for item in (content or {}).get('shots', [])
                                 if item.get('shot_id') == copied.get('shot_id')), None)
                    if content is None or shot is None:
                        raise SessionError('E_PROJECT_COPY_LINK', '关键帧关联的故事镜头不存在', 409)
                    copied['shot_anchor_digest'] = _shot_anchor_digest(content, shot)
                    copied['media_url'] = (f'/api/v1/agent/sessions/{target}/story-generations/'
                                           f'{row["generation_id"]}/outputs/{row["output_index"]}/media')
                else:
                    copied['media_url'] = (f'/api/v1/agent/sessions/{target}/speech-generations/'
                                           f'{row["generation_id"]}/outputs/{row["output_index"]}/media')
                row['record_json'] = dumps(copied)
                self._insert(table, row)

        self._clone_generations(frozen, target, mapping, rewrite, stamp, generation_outputs, media_records)

        for old_row in frozen['reviews']:
            record = rewrite(deepcopy(json.loads(old_row['record_json'])))
            record.update(session_id=target, review_id=mapping[old_row['review_id']],
                          client_request_id='copy-' + uuid.uuid4().hex, state='succeeded',
                          confirmation_id='', updated_at=stamp)
            record['subtitle_binding'] = rebind_binding(record.get('subtitle_binding'))
            if isinstance(record.get('subtitle'), dict):
                record['subtitle']['asset_id'] = mapping.get(record['subtitle'].get('asset_id'),
                                                             record['subtitle'].get('asset_id'))
            row = deepcopy(old_row)
            row.update(session_id=target, review_id=record['review_id'], state='succeeded',
                       client_request_id=record['client_request_id'], request_digest=digest(record),
                       record_json=dumps(record), created_at=stamp, updated_at=stamp)
            self._insert('agent_precut_semantic_reviews', row)

        for task in frozen['tasks']:
            origin = self.db.query_one(
                'SELECT source_session_id FROM project_task_references WHERE session_id=? AND task_id=?',
                (source_sid, task['task_id']))
            self._insert('project_task_references', {'session_id': target,
                'source_session_id': origin['source_session_id'] if origin else source_sid,
                'task_id': task['task_id'], 'kind': task.get('kind') or 'render', 'created_at': stamp})
        self.ss.append_event(target, '', 'session_created', {'workspace': old['workspace']})
        self.ss.append_event(target, '', 'project_copied', {
            'copied_drafts': [kind for kind, draft in frozen['drafts'].items() if draft['head']],
            'copied_plan_revision': old['plan_revision']})
        return target, mapping

    def _clone_generations(self, frozen, target, mapping, rewrite, stamp, generation_outputs, media_records):
        for table, rows in frozen['generations'].items():
            for old_row in rows:
                old = json.loads(old_row['record_json'])
                old_gid = old['generation_id']
                new_gid = mapping[old_gid]
                proofs = generation_outputs.get((table, old_gid), {})
                record = rewrite(deepcopy(old))
                record.update(generation_id=new_gid, session_id=target, request_state='resolved',
                              job_id='', confirmation_id='', fee_confirmed=False, error='',
                              copied_local_outputs={str(index): proof for index, proof in sorted(proofs.items())},
                              copy_origin={'session_id': old['session_id'], 'generation_id': old_gid},
                              created_at=stamp, updated_at=stamp)
                record['client_request_id'] = 'copy-' + uuid.uuid4().hex
                if isinstance(record.get('request'), dict):
                    record['request']['client_request_id'] = record['client_request_id']
                outputs = []
                if table == GEN[0]:
                    image_indices = sorted(index for (kind_table, gid, index) in media_records
                                           if kind_table == table and gid == old_gid)
                    if old.get('kind') == 'image' or image_indices:
                        if not proofs:
                            raise SessionError('E_PROJECT_COPY_INPUT_CHANGED', '关键帧采纳记录不完整', 409)
                        index = image_indices[0] if image_indices else sorted(proofs)[0]
                        record['output_asset_id'] = mapping[media_records[(table, old_gid, index)]['asset_id']]
                        record['status'] = 'adopted'
                        for index in sorted(proofs):
                            asset = media_records[(table, old_gid, index)]
                            info = {key: asset[key] for key in ('fingerprint', 'width', 'height',
                                                                'size_bytes', 'mime_type') if key in asset}
                            outputs.append({'index': index, 'name': Path(proofs[index]['path']).name,
                                'media_kind': 'image', 'available': True, 'duration': None,
                                **info,
                                'asset_id': mapping[asset['asset_id']], 'imported': True,
                                'media_url': f'/api/v1/agent/sessions/{target}/story-generations/'
                                             f'{new_gid}/outputs/{index}/media'})
                    else:
                        record['output_asset_id'] = mapping.get(old.get('output_asset_id'),
                                                                old.get('output_asset_id'))
                        record['status'] = 'adopted'
                        asset = self.ctx.assets.require(old['output_asset_id'])
                        for index in sorted(proofs):
                            outputs.append({'index': index, 'name': Path(proofs[index]['path']).name,
                                'media_kind': 'video', 'available': True,
                                'duration': asset.get('duration') or None,
                                'asset_id': record['output_asset_id'], 'imported': True,
                                'media_url': f'/api/v1/agent/sessions/{target}/story-generations/'
                                             f'{new_gid}/outputs/{index}/media'})
                else:
                    adopted = {}
                    segments = old.get('segments') or []
                    for index in sorted(proofs):
                        asset = media_records[(table, old_gid, index)]
                        segment = segments[index] if index < len(segments) else {}
                        adopted[str(index)] = mapping[asset['asset_id']]
                        outputs.append({'index': index,
                            'segment_id': segment.get('segment_id', ''),
                            'order': segment.get('order', index),
                            'name': segment.get('filename', Path(proofs[index]['path']).name),
                            'media_kind': 'audio', 'available': True,
                            'duration_seconds': asset.get('duration_seconds'),
                            'mime_type': asset.get('mime_type', ''),
                            'asset_id': mapping[asset['asset_id']], 'imported': True,
                            'media_url': f'/api/v1/agent/sessions/{target}/speech-generations/'
                                         f'{new_gid}/outputs/{index}/media'})
                    record['adopted_assets'] = adopted
                    record['status'] = 'adopted'
                    record.setdefault('segments', [])
                record['outputs'] = outputs
                row = rewrite(deepcopy(old_row))
                row.update(status=record['status'], record_json=dumps(record),
                           prepare_request_id='copy-' + uuid.uuid4().hex,
                           prepare_digest=digest({'copy': target, 'generation': new_gid}),
                           created_at=stamp, updated_at=stamp)
                self._insert(table, row)
