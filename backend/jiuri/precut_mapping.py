"""Map accepted precut candidates and subtitle cues to a cut timeline."""
from __future__ import annotations

import hashlib
import json
import math
import re

from .subtitle_document import SubtitleDocumentError, normalize_cues

MAX_SOURCE_SECONDS = 900.0
MAX_KEEP_RANGES = 60
MIN_KEEP_SECONDS = 0.05
MIN_MAPPING_SECONDS = 1.0
_DECISIONS = frozenset({'accept', 'pending', 'reject'})
_IDENTIFIER = re.compile(r'^[^\s\x00-\x1f\x7f]{1,128}$')


class PrecutMappingError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status: int = 422,
        detail: str = '',
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail


def _error(code: str, message: str, path: str = '', status: int = 422):
    detail = json.dumps({'path': path}, ensure_ascii=False) if path else ''
    return PrecutMappingError(code, message, status, detail)


def _is_finite_number(value) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _round_seconds(value: float) -> float:
    rounded = round(float(value), 3)
    return 0.0 if rounded == 0 else rounded


def _identifier(value, label: str, path: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise _error(
            'E_PRECUT_ID',
            f'{label}须为 1 到 128 个字符且不含空白或控制字符',
            path,
        )
    return value


def _document_inputs(document):
    if not isinstance(document, dict):
        raise _error('E_PRECUT_SCHEMA', '精剪文档必须为对象')
    duration = document.get('source_duration')
    if (
        not _is_finite_number(duration)
        or duration <= 0
        or duration > MAX_SOURCE_SECONDS
    ):
        raise _error(
            'E_PRECUT_DURATION',
            '素材时长须为大于 0 且不超过 900 秒的有限数值',
            'source_duration',
        )
    duration = float(duration)
    asset_id = _identifier(document.get('asset_id'), '素材编号', 'asset_id')
    raw_candidates = document.get('candidates')
    if not isinstance(raw_candidates, list):
        raise _error('E_PRECUT_SCHEMA', '精剪候选必须为列表', 'candidates')

    candidates = []
    seen_ids = set()
    for index, candidate in enumerate(raw_candidates):
        path = f'candidates.{index}'
        if not isinstance(candidate, dict):
            raise _error('E_PRECUT_SCHEMA', '精剪候选必须为对象', path)
        candidate_id = _identifier(
            candidate.get('candidate_id'),
            '候选编号',
            f'{path}.candidate_id',
        )
        if candidate_id in seen_ids:
            raise _error('E_PRECUT_ID', '候选编号重复', f'{path}.candidate_id')
        seen_ids.add(candidate_id)
        start = candidate.get('start')
        end = candidate.get('end')
        if not _is_finite_number(start) or not _is_finite_number(end):
            raise _error('E_PRECUT_RANGE', '候选起止时间必须为有限数值', path)
        start, end = float(start), float(end)
        if start < 0 or end <= start or end > duration:
            raise _error(
                'E_PRECUT_RANGE',
                '候选起止时间须递增并位于素材时长内',
                path,
            )
        decision = candidate.get('decision')
        if decision not in _DECISIONS:
            raise _error('E_PRECUT_DECISION', '候选决策必须为 accept、pending 或 reject',
                         f'{path}.decision')
        candidates.append({
            'candidate_id': candidate_id,
            'start': start,
            'end': end,
            'decision': decision,
        })
    return duration, asset_id, candidates


def _accepted_cuts(candidates):
    cuts = sorted(
        (candidate for candidate in candidates if candidate['decision'] == 'accept'),
        key=lambda candidate: (
            candidate['start'],
            candidate['end'],
            candidate['candidate_id'],
        ),
    )
    previous_end = None
    for candidate in cuts:
        if previous_end is not None and candidate['start'] < previous_end:
            raise _error(
                'E_PRECUT_OVERLAP',
                '已采纳的精剪候选不能重叠',
                f"candidates.{candidate['candidate_id']}",
            )
        previous_end = candidate['end']
    return cuts


def _keep_ranges(duration: float, cuts: list[dict]):
    raw_ranges = []
    cursor = 0.0
    for cut in cuts:
        if cut['start'] > cursor:
            raw_ranges.append((cursor, cut['start']))
        cursor = max(cursor, cut['end'])
    if cursor < duration:
        raw_ranges.append((cursor, duration))
    if not raw_ranges:
        raise _error('E_PRECUT_EMPTY', '已采纳候选删除了全部素材')
    if len(raw_ranges) > MAX_KEEP_RANGES:
        raise _error(
            'E_PRECUT_KEEP_LIMIT',
            '精剪后最多保留 60 个连续片段',
        )

    ranges = []
    timeline_cursor = 0.0
    for index, (raw_start, raw_end) in enumerate(raw_ranges):
        start = _round_seconds(raw_start)
        end = _round_seconds(raw_end)
        if end <= start:
            raise _error(
                'E_PRECUT_PRECISION',
                '保留片段不足一个可映射的毫秒',
            )
        span = _round_seconds(end - start)
        if span <= MIN_KEEP_SECONDS:
            raise _error(
                'E_PRECUT_FRAGMENT',
                '每个保留片段必须大于 0.05 秒',
            )
        timeline_start = timeline_cursor
        timeline_end = _round_seconds(timeline_start + span)
        ranges.append({
            'source_start_seconds': start,
            'source_end_seconds': end,
            'timeline_start_seconds': timeline_start,
            'timeline_end_seconds': timeline_end,
            '_keep_index': index,
        })
        timeline_cursor = timeline_end

    if timeline_cursor < MIN_MAPPING_SECONDS:
        raise _error('E_PRECUT_DURATION_SHORT', '精剪后目标时长不能小于 1 秒')
    return ranges, timeline_cursor


def _subtitle_document_id(document):
    if 'document_id' not in document:
        return None
    return document['document_id']


def _subtitle_revision(document):
    if 'revision' not in document:
        return None
    return document['revision']


def _stable_cue_id(original_cue_id: str, keep_index: int) -> str:
    digest = hashlib.sha256(
        f'{original_cue_id}/{keep_index}'.encode('utf-8'),
    ).hexdigest()
    return f'precut_{digest[:32]}'


def _map_subtitles(cues: list[dict], keep_ranges: list[dict], duration: float):
    mapped_cues = []
    removed_cue_ids = []
    for cue in cues:
        intersections = []
        source_spans = []
        for keep in keep_ranges:
            source_start = max(cue['start'], keep['source_start_seconds'])
            source_end = min(cue['end'], keep['source_end_seconds'])
            if source_start >= source_end:
                continue
            source_spans.append((source_start, source_end))
            start = _round_seconds(
                keep['timeline_start_seconds']
                + source_start
                - keep['source_start_seconds'],
            )
            end = _round_seconds(
                keep['timeline_start_seconds']
                + source_end
                - keep['source_start_seconds'],
            )
            if end <= start:
                raise _error(
                    'E_PRECUT_PRECISION',
                    '字幕交集不足一个可映射的毫秒',
                    f"cues.{cue['cue_id']}",
                )
            if end > duration:
                end = duration
            if end <= start:
                raise _error(
                    'E_PRECUT_PRECISION',
                    '字幕映射超出精剪后时长',
                    f"cues.{cue['cue_id']}",
                )
            intersections.append({
                'cue_id': _stable_cue_id(cue['cue_id'], keep['_keep_index']),
                'start': start,
                'end': end,
                'text': cue['text'],
                'original_cue_id': cue['cue_id'],
                'cut_span': {
                    'source_start_seconds': _round_seconds(source_start),
                    'source_end_seconds': _round_seconds(source_end),
                    'keep_index': keep['_keep_index'],
                },
                'needs_review': False,
            })
        if not intersections:
            removed_cue_ids.append(cue['cue_id'])
            continue
        partial = (
            len(intersections) > 1
            or any(
                source_start > cue['start'] or source_end < cue['end']
                for source_start, source_end in source_spans
            )
        )
        for item in intersections:
            item['needs_review'] = partial
        mapped_cues.extend(intersections)
    return mapped_cues, removed_cue_ids


def build_precut_mapping(
    document: dict,
    subtitle_document: dict | None,
) -> dict:
    """Build a pure source-to-timeline mapping for accepted precut candidates."""
    from .precut_semantic import semantic_stale
    if isinstance(document, dict) and any(candidate.get('decision') == 'accept' and semantic_stale(candidate, subtitle_document)
           for candidate in document.get('candidates', []) if isinstance(candidate, dict)):
        raise _error('E_SEMANTIC_STALE', '已采纳语义候选的源字幕已变化，请重新分析')
    duration, asset_id, candidates = _document_inputs(document)
    from .precut_semantic import validate_retained_evidence
    try:
        validate_retained_evidence(document, subtitle_document)
    except Exception as exc:
        if getattr(exc, 'code', '').startswith('E_SEMANTIC_'):
            raise _error(exc.code, exc.message, status=exc.status) from exc
        raise
    cuts = _accepted_cuts(candidates)
    keep_ranges, mapped_duration = _keep_ranges(duration, cuts)
    cut_ranges = [
        {
            'candidate_id': cut['candidate_id'],
            'start': _round_seconds(cut['start']),
            'end': _round_seconds(cut['end']),
        }
        for cut in cuts
    ]
    for cut in cut_ranges:
        if cut['end'] <= cut['start']:
            raise _error(
                'E_PRECUT_PRECISION',
                '已采纳候选不足一个可剪切的毫秒',
                f"candidates.{cut['candidate_id']}",
            )

    result = {
        'keep_ranges': [
            {key: value for key, value in item.items() if not key.startswith('_')}
            for item in keep_ranges
        ],
        'cut_ranges': cut_ranges,
        'duration_seconds': mapped_duration,
        'subtitle_cues': [],
        'review_required': False,
    }
    if subtitle_document is None:
        return result
    if not isinstance(subtitle_document, dict):
        raise _error('E_PRECUT_SUBTITLE', '字幕文档必须为对象或 null',
                     'subtitle_document')
    subtitle_asset_id = subtitle_document.get('asset_id')
    if subtitle_asset_id != asset_id:
        raise _error(
            'E_PRECUT_ASSET',
            '字幕文档与精剪文档必须属于同一素材',
            'subtitle_document.asset_id',
        )
    try:
        cues = normalize_cues(subtitle_document.get('cues'), duration)
    except SubtitleDocumentError as exc:
        raise PrecutMappingError(
            exc.code,
            exc.message,
            exc.status,
            exc.detail,
        ) from None

    mapped_cues, removed_cue_ids = _map_subtitles(
        cues,
        keep_ranges,
        mapped_duration,
    )
    result['subtitle_cues'] = mapped_cues
    result['review_required'] = bool(removed_cue_ids) or any(
        cue['needs_review'] for cue in mapped_cues
    )
    if removed_cue_ids:
        result['removed_cue_ids'] = removed_cue_ids
    document_id = _subtitle_document_id(subtitle_document)
    if document_id is not None:
        result['subtitle_document_id'] = document_id
    revision = _subtitle_revision(subtitle_document)
    if revision is not None:
        result['subtitle_revision'] = revision
    return result
