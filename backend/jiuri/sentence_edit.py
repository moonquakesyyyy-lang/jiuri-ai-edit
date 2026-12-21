"""Revision-bound sentence selections over project-owned source media."""
from __future__ import annotations

import json
import re
from contextlib import ExitStack, contextmanager

from .agent_session_service import SessionError, SHOTS_MODE_UNSUPPORTED, now_iso
from .creation_flow import digest
from .project_space_service import ProjectSpaceService
from .subtitle_document import parse_srt, compose_srt, SubtitleDocumentError
from .media_fingerprint import MediaFingerprintError, create_source_binding, verified_source_binding
from . import validation


def fail(message, code='E_SENTENCE_INPUT', status=422):
    raise SessionError(code, message, status)


def revision(value):
    if type(value) is not int or not 0 <= value < 2**53:
        fail('版本须为非负整数')
    return value


def fingerprint(asset):
    try:
        return _sentence_fingerprint(create_source_binding(asset['path']))
    except MediaFingerprintError as error:
        fail(error.message, 'E_SENTENCE_STALE' if error.code == 'E_MEDIA_SOURCE_CHANGED'
             else 'E_SENTENCE_SOURCE', 409)


def _sentence_fingerprint(binding):
    media = binding['media']
    return {'path': media['path'], 'size': media['size_bytes'],
            'mtime_ns': media['mtime_ns'], 'sha256': media['sha256']}


@contextmanager
def _import_source(path, binding):
    if binding is None:
        fail('旧字幕缺少来源记录，请新建作品重新导入并核对字幕，或重新转写后导入',
             'E_MEDIA_SOURCE_UNVERIFIED', 409)
    try:
        with verified_source_binding(path, binding) as verified:
            yield verified
    except MediaFingerprintError as error:
        fail(error.message, error.code, 409)


def shot_signature(shots):
    return digest([{key: item.get(key) for key in ('asset_id', 'source_start_seconds',
                   'source_end_seconds', 'timeline_start_seconds', 'timeline_end_seconds')} for item in shots])


@contextmanager
def _verified_sentence_source(asset, document=None):
    binding = document.get('source_binding') if document is not None else None
    legacy = None
    if document is not None and binding is None:
        legacy = document.get('source_fingerprint')
        if (not isinstance(legacy, dict) or not isinstance(legacy.get('sha256'), str)
                or re.fullmatch(r'[0-9a-f]{64}', legacy['sha256']) is None
                or not isinstance(legacy.get('path'), str)
                or type(legacy.get('size')) is not int or legacy['size'] < 0
                or type(legacy.get('mtime_ns')) is not int or legacy['mtime_ns'] < 0):
            fail('旧句段缺少可核验来源，请重新导入字幕并核对', 'E_SENTENCE_SOURCE_UNVERIFIED', 409)
    try:
        with verified_source_binding(asset['path'], binding) as verified:
            if legacy is not None and any(
                legacy[key] != value for key, value in _sentence_fingerprint(verified).items()
            ):
                fail('原素材已变化，请重新导入字幕并核对', 'E_SENTENCE_STALE', 409)
            yield verified
    except MediaFingerprintError as error:
        fail(error.message, 'E_SENTENCE_STALE' if error.code == 'E_MEDIA_SOURCE_CHANGED'
             else 'E_SENTENCE_SOURCE', 409)


def _bound_documents(sessions, sid, plan):
    binding = (plan.get('source') or {}).get('sentence_binding')
    shots = plan.get('shots')
    if (not isinstance(binding, dict) or not isinstance(shots, list) or not shots
            or any(not isinstance(shot, dict) or not isinstance(shot.get('asset_id'), str) for shot in shots)
            or binding.get('session_id') != sid or binding.get('shot_digest') != shot_signature(shots)):
        fail('选句方案已变化，请重新核对选句', 'E_SENTENCE_STALE', 409)
    service = SentenceEditService(sessions)
    selected_documents = binding.get('documents')
    if not isinstance(selected_documents, list) or not selected_documents:
        fail('选句方案缺少来源文档，请重新生成', 'E_SENTENCE_STALE', 409)
    documents = {}
    for selected in selected_documents:
        if (not isinstance(selected, dict) or not isinstance(selected.get('asset_id'), str)
                or selected['asset_id'] in documents or type(selected.get('revision')) is not int):
            fail('选句来源文档无效，请重新生成', 'E_SENTENCE_STALE', 409)
        doc = service.document(sid, selected['asset_id'])
        if (not doc or doc.get('asset_id') != selected['asset_id']
                or doc['revision'] != selected['revision'] or digest(doc) != selected.get('digest')):
            fail('源字幕已更新，请重新生成选句方案', 'E_SENTENCE_STALE', 409)
        documents[selected['asset_id']] = doc
    if set(documents) != {shot['asset_id'] for shot in shots}:
        fail('选句镜头与来源文档不一致，请重新生成', 'E_SENTENCE_STALE', 409)
    return documents


def freeze_sources(sessions, sid, plan, asset_ids):
    """Read-only evidence for an execution subset; legacy SHA is checked before upgrade.

    Validates every bound document revision/digest, then holds each requested file
    through the complete read. Returns independent asset_id -> v1 bindings.
    """
    with sessions._lock, ExitStack() as sources:
        documents = _bound_documents(sessions, sid, plan)
        if (not isinstance(asset_ids, (list, tuple, set, frozenset)) or not asset_ids
                or any(not isinstance(asset_id, str) for asset_id in asset_ids)
                or len(set(asset_ids)) != len(asset_ids) or not set(asset_ids) <= set(documents)):
            fail('执行素材须来自选句方案', 'E_SENTENCE_SCOPE', 409)
        service = SentenceEditService(sessions)
        return {asset_id: sources.enter_context(_verified_sentence_source(
                    service.asset(sid, asset_id), documents[asset_id]))
                for asset_id in asset_ids}


def validate_binding(sessions, sid, plan):
    with sessions._lock:
        documents = _bound_documents(sessions, sid, plan)
        freeze_sources(sessions, sid, plan, list(documents))


class SentenceEditService:
    def __init__(self, sessions):
        self.ss, self.db = sessions, sessions.db

    def asset(self, sid, asset_id):
        row = self.ss._row(sid)
        if asset_id not in {item['asset_id'] for item in (row['asset_manifest'] or {}).get('assets', [])}:
            fail('素材不属于当前作品', 'E_SENTENCE_SCOPE', 409)
        return self.ss.ctx.assets.require(asset_id)

    def document(self, sid, asset_id):
        row = self.db.query_one('SELECT document_json FROM agent_sentence_documents WHERE session_id=? AND asset_id=? ORDER BY revision DESC LIMIT 1', (sid, asset_id))
        return json.loads(row['document_json']) if row else None

    def snapshot(self, sid):
        with self.ss._lock, self.db.transaction():
            session = self.ss._row(sid)
            documents = [json.loads(row['document_json']) for row in self.db.query(
                'SELECT d.document_json FROM agent_sentence_documents d WHERE d.session_id=? '
                'AND d.revision=(SELECT MAX(r.revision) FROM agent_sentence_documents r '
                'WHERE r.session_id=d.session_id AND r.asset_id=d.asset_id) ORDER BY d.asset_id', (sid,))]
            version = digest({'documents': documents, 'manifest_revision': session['asset_manifest_revision']})
            return {'documents': documents, 'selection_version': version}

    def writable(self, sid):
        projects = ProjectSpaceService(self.ss.ctx, self.ss)
        row = projects._row(sid)
        if row.get('archived') or projects._busy(row):
            fail('作品忙碌或已归档，请先处理当前任务', 'E_SENTENCE_BUSY', 409)

    def receipt(self, sid, prefix, payload):
        request_id = payload.get('client_request_id')
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
            fail('请求编号无效')
        key = prefix + request_id
        try:
            body_digest = digest(payload)
        except (ValueError, TypeError):
            fail('请求参数无效')
        row = self.db.query_one('SELECT body_digest,result FROM agent_session_idempotency WHERE session_id=? AND key=?', (sid, key))
        if row and row['body_digest'] != body_digest:
            fail('同一请求编号不能变更参数', 'E_SENTENCE_IDEMPOTENCY', 409)
        return key, body_digest, json.loads(row['result']) if row else None

    def persist(self, sid, key, body_digest, result):
        self.db.execute('INSERT INTO agent_session_idempotency VALUES(?,?,?,?,?)',
            (sid, key, body_digest, json.dumps(result, ensure_ascii=False), now_iso()))
        return result

    def import_subtitle(self, sid, payload):
        if set(payload) != {'asset_id', 'subtitle_revision', 'base_revision', 'client_request_id'}:
            fail('导入字幕参数无效')
        with self.ss._lock, self.db.transaction(), ExitStack() as sources:
            self.ss._row(sid)
            key, body_digest, replay = self.receipt(sid, 'sentence-import:', payload)
            if replay is not None:
                return replay
            self.writable(sid)
            asset_id = payload.get('asset_id')
            if not isinstance(asset_id, str):
                fail('素材编号无效')
            asset = self.asset(sid, asset_id)
            document = self.ss._subtitle_documents().get(sid)
            if not document or document['asset_id'] != asset_id:
                fail('当前素材没有本作品已保存字幕', 'E_SENTENCE_SUBTITLE_SCOPE', 409)
            if revision(payload.get('subtitle_revision')) != document['revision']:
                fail('已保存字幕版本变化，请重新读取', 'E_SENTENCE_SUBTITLE_STALE', 409)
            current = self.document(sid, asset_id)
            base = revision(payload.get('base_revision'))
            if base != (current['revision'] if current else 0):
                fail('该素材字幕已更新，请重新读取', 'E_SENTENCE_REVISION', 409)
            binding = sources.enter_context(_import_source(asset['path'], document.get('source_binding')))
            try:
                text = compose_srt(document['cues'], asset['duration'])
                cues = parse_srt(text, asset['duration'])
            except SubtitleDocumentError as error:
                fail(error.message, error.code, error.status)
            if not cues:
                fail('字幕不能为空')
            result = {'asset_id': asset_id, 'revision': base + 1, 'cues': cues,
                      'source_fingerprint': _sentence_fingerprint(binding), 'source_binding': binding,
                      'origin': {'kind': 'subtitle_document', 'document_id': document['document_id'],
                                 'revision': document['revision'], 'digest': digest(document)}}
            self.db.execute('INSERT INTO agent_sentence_documents VALUES(?,?,?,?)',
                (sid, asset_id, base + 1, json.dumps(result, ensure_ascii=False)))
            return self.persist(sid, key, body_digest, result)

    def save(self, sid, asset_id, payload):
        if set(payload) - {'text', 'base_revision', 'client_request_id'}:
            fail('字幕参数无效')
        with self.ss._lock, self.db.transaction(), ExitStack() as sources:
            self.ss._row(sid)
            key, body_digest, replay = self.receipt(sid, 'sentence-save:', {**payload, 'asset_id': asset_id})
            if replay is not None:
                return replay
            self.writable(sid)
            asset = self.asset(sid, asset_id)
            current = self.document(sid, asset_id)
            base = revision(payload.get('base_revision'))
            if base != (current['revision'] if current else 0):
                fail('该素材字幕已更新，请重新读取', 'E_SENTENCE_REVISION', 409)
            try:
                cues = parse_srt(payload.get('text'), asset['duration'])
            except SubtitleDocumentError as error:
                fail(error.message, error.code, error.status)
            if not cues:
                fail('字幕不能为空')
            binding = sources.enter_context(_verified_sentence_source(asset))
            document = {'asset_id': asset_id, 'revision': base + 1, 'cues': cues,
                        'source_binding': binding, 'source_fingerprint': _sentence_fingerprint(binding)}
            self.db.execute('INSERT INTO agent_sentence_documents VALUES(?,?,?,?)',
                (sid, asset_id, base + 1, json.dumps(document, ensure_ascii=False)))
            return self.persist(sid, key, body_digest, document)

    def plan(self, sid, payload):
        if set(payload) - {'selection_version', 'base_plan_revision', 'replace_existing_plan', 'client_request_id', 'selections'}:
            fail('选句参数无效')
        selected = payload.get('selections')
        if not isinstance(selected, list) or not 1 <= len(selected) <= 60:
            fail('请选择1至60个句段')
        if type(payload.get('replace_existing_plan', False)) is not bool:
            fail('替换方案选项无效')
        with self.ss._lock, self.db.transaction(), ExitStack() as sources:
            self.ss._row(sid)
            key, body_digest, replay = self.receipt(sid, 'sentence-plan:', payload)
            if replay is not None:
                return replay
            self.writable(sid)
            if self.ss._creation_briefs().get(sid)['content']['workflow'] == 'replicate':
                fail('选句剪辑请使用混剪作品，参考片复刻需保留原映射', 'E_SENTENCE_WORKFLOW', 409)
            snapshot = self.snapshot(sid)
            if payload.get('selection_version') != snapshot['selection_version']:
                fail('素材或字幕版本已变化，请重新核对', 'E_SENTENCE_STALE', 409)
            current = self.ss.current_plan(sid)
            if revision(payload.get('base_plan_revision')) != (current['revision'] if current else 0):
                fail('剪辑方案已更新', 'E_SENTENCE_PLAN_REVISION', 409)
            if current and not payload.get('replace_existing_plan'):
                fail('请先确认替换现有方案', 'E_SENTENCE_REPLACE', 409)
            documents = {doc['asset_id']: doc for doc in snapshot['documents']}
            shots, bindings, used = [], {}, set()
            verified_assets = {}
            timeline = 0.0
            first_asset = None
            for item in selected:
                if not isinstance(item, dict) or set(item) != {'asset_id', 'revision', 'cue_id'}:
                    fail('选句项须包含素材、版本和句段编号')
                asset_id, cue_id = item['asset_id'], item['cue_id']
                if not isinstance(asset_id, str) or not isinstance(cue_id, str):
                    fail('选句编号无效')
                doc = documents.get(asset_id)
                if not doc or revision(item['revision']) != doc['revision'] or (asset_id, cue_id) in used:
                    fail('重复选句或字幕版本已变化', 'E_SENTENCE_STALE', 409)
                used.add((asset_id, cue_id))
                asset = self.asset(sid, asset_id)
                first_asset = first_asset or asset
                if asset_id not in verified_assets:
                    verified_assets[asset_id] = sources.enter_context(_verified_sentence_source(asset, doc))
                cue = next((cue for cue in doc['cues'] if cue['cue_id'] == cue_id), None)
                if cue is None or cue['end'] - cue['start'] <= .05:
                    fail('句段不存在或时长不足')
                end = timeline + cue['end'] - cue['start']
                shots.append({'index': len(shots), 'asset_id': asset_id, 'asset_name': asset['name'],
                    'source_start_seconds': cue['start'], 'source_end_seconds': cue['end'],
                    'timeline_start_seconds': round(timeline, 3), 'timeline_end_seconds': round(end, 3),
                    'zoom': False, 'fade_in': 0.0})
                bindings[asset_id] = {'asset_id': asset_id, 'revision': doc['revision'], 'digest': digest(doc)}
                timeline = end
            options = validation.normalize_options({**validation.DEFAULT_OPTIONS,
                **self.ss._creation_brief_options(sid), 'output_count': 1, 'target_duration_seconds': timeline,
                'width': int(first_asset['width']) // 2 * 2, 'height': int(first_asset['height']) // 2 * 2,
                'golden_three_seconds': False, 'shuffle_shots': False, 'micro_zoom': False}, self.ss.settings.get('limits') or {})
            plan = {'mode': 'shots', 'options': options, 'shots': shots, 'unsupported': list(SHOTS_MODE_UNSUPPORTED),
                    'source': {'generated_by': 'manual', 'sentence_binding': {'session_id': sid,
                        'documents': list(bindings.values()), 'selections': selected, 'shot_digest': shot_signature(shots)}}}
            checked = self.ss.validate_plan(sid, plan)
            if not checked['ok']:
                fail('选句方案未通过校验：' + '；'.join(checked['blockers']), 'E_SENTENCE_PLAN')
            saved = self.ss._save_plan(sid, plan, '按用户选句顺序生成；切点与识别文字需试听核对', 'manual')
            self.ss.append_event(sid, '', 'plan_proposed', {'plan_revision': saved['revision'], 'mode': 'shots',
                'shots': len(shots), 'generated_by': 'manual'})
            return self.persist(sid, key, body_digest, {'ready': True, 'plan': saved, 'validation': checked})
