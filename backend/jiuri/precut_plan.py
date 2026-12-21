"""把已核对的精剪候选与字幕映射保存为现有逐镜方案。"""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path

from . import validation
from .precut_mapping import build_precut_mapping, PrecutMappingError
from .subtitle_document import normalize_cues
from .precut_document import verified_precut_source


def _error(code, message, status=422):
    from .agent_session_service import SessionError
    return SessionError(code, message, status)


def _revision(value, label):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise _error('E_PRECUT_REVISION', f'{label}必须为安全非负整数')
    return value


def semantic_source_proof(ss, sid):
    document = ss._precut_documents().get(sid)
    if document and any(candidate.get('source') == 'semantic' and candidate.get('decision') == 'accept'
                        for candidate in document.get('candidates', [])):
        from .precut_semantic import source_proof
        return source_proof(document['source_fingerprint']['path'])
    return None


def checked_precut_context(ss, sid, revision, subtitle_revision, proof=None):
    document = ss._precut_documents().get(sid)
    if document is None:
        raise _error('E_PRECUT_NOT_FOUND', '请先检测并核对精剪候选', 409)
    if document['revision'] != _revision(revision, '候选版本'):
        raise _error('E_PRECUT_REVISION_CONFLICT', '候选已更新，请重新读取后核对', 409)
    allowed = {item['asset_id'] for item in ss.manifest(sid).get('assets') or []}
    if document['asset_id'] not in allowed:
        raise _error('E_PRECUT_ASSET', '精剪素材不在当前会话清单中')
    asset = ss.ctx.assets.require(document['asset_id'])
    source = Path(asset['path']).resolve(strict=True)
    stat = source.stat()
    fingerprint = {'path': str(source), 'size_bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns}
    expected = document['source_fingerprint']
    if (os.path.normcase(fingerprint['path']) != os.path.normcase(str(expected.get('path') or ''))
            or fingerprint['size_bytes'] != expected.get('size_bytes')
            or fingerprint['mtime_ns'] != expected.get('mtime_ns')):
        raise _error('E_PRECUT_INPUT_CHANGED', '素材已变化，请重新检测精剪候选', 409)
    with verified_precut_source(source, document.get('source_binding')):
        pass
    subtitle = ss._subtitle_documents().get(sid)
    expected_subtitle = subtitle['revision'] if subtitle else 0
    if expected_subtitle != _revision(subtitle_revision, '源字幕版本'):
        raise _error('E_PRECUT_SUBTITLE_CONFLICT', '源字幕已更新，请重新预览映射', 409)
    if subtitle:
        if subtitle.get('asset_id') != document['asset_id']:
            raise PrecutMappingError('E_PRECUT_ASSET', '字幕与精剪候选来源不同', 409)
        with verified_precut_source(source, subtitle.get('source_binding')):
            pass
    from .precut_semantic import semantic_stale
    if any(candidate.get('decision') == 'accept' and semantic_stale(candidate, subtitle)
           for candidate in document.get('candidates', [])):
        raise _error('E_SEMANTIC_STALE', '已采纳语义候选的源字幕已变化，请撤销旧采纳或重新分析', 409)
    semantic = [candidate for candidate in document.get('candidates', [])
                if candidate.get('source') == 'semantic' and candidate.get('decision') == 'accept']
    if semantic:
        from .precut_semantic import check_proof
        for candidate in semantic:
            check_proof(proof, fingerprint, candidate.get('source_sha256'))
    mapped = build_precut_mapping(document, subtitle)
    return document, asset, subtitle, mapped


def preview_precut_mapping(ss, sid, args):
    proof = semantic_source_proof(ss, sid)
    with ss._lock:
        document, _, subtitle, mapped = checked_precut_context(
            ss, sid, args.get('revision'), args.get('subtitle_revision', 0), proof)
        return {'revision': document['revision'], 'document_id': document['document_id'],
                'asset_id': document['asset_id'], 'subtitle_revision': subtitle['revision'] if subtitle else 0,
                **{key: mapped[key] for key in ('keep_ranges', 'cut_ranges', 'duration_seconds')},
                'removed_cue_ids': mapped.get('removed_cue_ids', []),
                'subtitle_review': {'cues': mapped['subtitle_cues'], 'review_required': mapped['review_required'],
                                    'duration_seconds': mapped['duration_seconds']}}


def prepare_precut_plan(ss, sid, args, run_id=''):
    from .agent_session_service import _dumps, now_iso, SHOTS_MODE_UNSUPPORTED
    request_id = args.get('client_request_id')
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise _error('E_PRECUT_REQUEST_ID', '请提供有效的精剪请求编号')
    if type(args.get('replace_existing_plan', False)) is not bool:
        raise _error('E_PRECUT_REPLACE', '替换方案选项无效')
    try:
        digest = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError):
        raise _error('E_PRECUT_ARGS', '精剪方案参数必须是有效 JSON') from None
    key = 'precut-plan:' + request_id
    with ss._lock, ss.db.transaction() as tx, ExitStack() as evidence:
        ss._row(sid)
        replay = tx.query_one('SELECT body_digest,result FROM agent_session_idempotency WHERE session_id=? AND key=?', (sid, key))
        if replay:
            if replay['body_digest'] != digest:
                raise _error('E_PRECUT_IDEMPOTENCY', '同一请求编号提交了不同精剪参数', 409)
            return json.loads(replay['result'])
        proof = semantic_source_proof(ss, sid)
        def persist_result(result):
            tx.execute('INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) VALUES(?,?,?,?,?)',
                       (sid, key, digest, _dumps(result), now_iso()))
            return result
        document, asset, subtitle, mapped = checked_precut_context(
            ss, sid, args.get('base_revision'), args.get('subtitle_revision', 0), proof)
        evidence.enter_context(verified_precut_source(asset['path'], document.get('source_binding')))
        if subtitle:
            evidence.enter_context(verified_precut_source(asset['path'], subtitle.get('source_binding')))
        current = ss.current_plan(sid)
        if _revision(args.get('base_plan_revision'), '剪辑方案版本') != (current['revision'] if current else 0):
            raise _error('E_REVISION_CONFLICT', '剪辑方案已更新，请重新核对后生成', 409)
        if current and args.get('replace_existing_plan') is not True:
            return persist_result({'ready': False, 'requirements': [{'code': 'PLAN_REPLACE_CONFIRMATION',
                    'message': '当前已有剪辑方案，请核对后勾选替换'}], 'plan_unchanged': True})
        if mapped['review_required'] and args.get('confirm_subtitle_review') is not True:
            return persist_result({'ready': False, 'review_required': True, 'requirements': [{'code': 'SUBTITLE_REVIEW_REQUIRED',
                    'message': '请逐条核对跨切点字幕及被删除字幕后再生成方案'}], 'plan_unchanged': True})
        expected_cues = [{key: cue[key] for key in ('cue_id', 'start', 'end', 'text')} for cue in mapped['subtitle_cues']]
        submitted = args.get('reviewed_cues', expected_cues)
        cues = normalize_cues(submitted, mapped['duration_seconds'])
        signature = lambda items: [(item['cue_id'], item['start'], item['end']) for item in items]
        if signature(cues) != signature(expected_cues):
            raise _error('E_PRECUT_SUBTITLE_MAPPING', '字幕编号和时间已变化，请重新预览映射')
        for cue, expected, original in zip(cues, expected_cues, mapped['subtitle_cues']):
            if not original['needs_review'] and cue['text'] != expected['text']:
                raise _error('E_PRECUT_SUBTITLE_MAPPING', '完整字幕保留原文，请在源字幕工作区修改后重新预览')
        ranges = mapped['keep_ranges']
        options = validation.normalize_options({**validation.DEFAULT_OPTIONS,
            'width': max(256, int(asset.get('width') or 1080) // 2 * 2),
            'height': max(256, int(asset.get('height') or 1920) // 2 * 2),
            'golden_three_seconds': False, 'shuffle_shots': False, 'micro_zoom': False,
            'target_duration_seconds': mapped['duration_seconds'], 'output_count': 1}, ss.settings.get('limits') or {})
        shots = [{'index': index, 'asset_id': document['asset_id'], 'asset_name': asset.get('name', ''),
                  **item, 'zoom': False, 'fade_in': 0.0} for index, item in enumerate(ranges)]
        binding = {'document_id': document['document_id'], 'revision': document['revision'],
                   'asset_id': document['asset_id'], 'source_duration': document['source_duration'],
                   'source_fingerprint': document['source_fingerprint'], 'keep_ranges': ranges,
                   'source_binding': document['source_binding'],
                   'subtitle_source_binding': subtitle.get('source_binding') if subtitle else None,
                   'cut_ranges': mapped['cut_ranges'], 'subtitle_document_id': subtitle['document_id'] if subtitle else None,
                   'subtitle_revision': subtitle['revision'] if subtitle else 0,
                   'subtitle_cues': cues, 'subtitle_review_confirmed': bool(args.get('confirm_subtitle_review'))}
        if any(candidate.get('source') == 'semantic' and candidate.get('decision') == 'accept'
               for candidate in document.get('candidates', [])):
            from .precut_semantic import subtitle_binding
            binding['semantic_subtitle_binding'] = subtitle_binding(subtitle)
            binding['semantic_source_sha256'] = next(candidate['source_sha256'] for candidate in document['candidates']
                if candidate.get('source') == 'semantic' and candidate.get('decision') == 'accept')
        plan = {'plan_id': (current or {}).get('plan_id') or '', 'mode': 'shots', 'options': options,
                'shots': shots, 'unsupported': list(SHOTS_MODE_UNSUPPORTED),
                'source': {'generated_by': 'precut', 'precut_binding': binding}}
        checked = ss.validate_plan(sid, plan)
        if not checked['ok']:
            raise _error('E_PRECUT_PLAN', '精剪方案未通过校验：' + '；'.join(checked['blockers'][:3]))
        saved = ss._save_plan(sid, plan, '根据已采纳精剪候选与核对后的字幕生成', 'precut')
        ss.append_event(sid, run_id, 'plan_proposed', {'plan_revision': saved['revision'], 'mode': 'shots',
            'shots': len(shots), 'generated_by': 'precut', 'precut_document_id': document['document_id'],
            'precut_revision': document['revision']})
        result = {'ready': True, 'plan': saved, 'validation': checked, 'precut_binding': binding}
        return persist_result(result)
