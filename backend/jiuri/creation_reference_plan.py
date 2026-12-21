"""Save a session-scoped, user-confirmed reference mapping as an edit plan."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import validation
from .agent_session_service import SessionError, now_iso
from .analysis import store
from .analysis.schema import AnalysisError
from .engine.ffmpeg import EngineError
from .project_space_service import ProjectSpaceService


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r'^[^\s\x00-\x1f\x7f]+$')]
Seconds = Annotated[float, Field(ge=0, le=86400)]


class ReferenceShot(_Strict):
    shot_id: Identifier
    reference_start_seconds: Seconds
    reference_end_seconds: Seconds
    source_asset_id: Identifier
    source_start_seconds: Seconds
    source_end_seconds: Seconds


class ReferenceOptions(_Strict):
    golden_three_seconds: bool = False
    shuffle_shots: bool = False
    micro_zoom: bool = False
    width: Annotated[int, Field(ge=256, le=3840)] = 1080
    height: Annotated[int, Field(ge=256, le=3840)] = 1920
    fps: Annotated[int, Field(ge=1, le=60)] = 30
    target_duration_seconds: Annotated[float, Field(ge=0.1, le=900)] = 30
    output_count: Annotated[int, Field(ge=1, le=20)] = 1
    transition_seconds: Annotated[float, Field(ge=0, le=2)] = 0


class ReferencePlanRequest(_Strict):
    analysis_id: Annotated[str, Field(pattern=r'^ana_[0-9a-f]{12}$')]
    reference_asset_id: Identifier
    shots: Annotated[list[ReferenceShot], Field(min_length=1, max_length=200)]
    options: ReferenceOptions
    base_plan_revision: Annotated[int, Field(ge=0, le=2**53 - 1)]
    brief_revision: Annotated[int, Field(ge=1, le=2**53 - 1)]
    client_request_id: Annotated[str, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]
    replace_existing_plan: bool = False


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _fail(code, message, status=409):
    raise SessionError('E_REFERENCE_PLAN_' + code, message, status)


class CreationReferencePlanService:
    def __init__(self, sessions):
        self.ss, self.db = sessions, sessions.db

    def _analysis(self, sid, request):
        owned = False
        for row in self.db.query("SELECT payload FROM agent_session_events WHERE session_id=? "
                                 "AND event_type='tool_result'", (sid,)):
            event = json.loads(row['payload'])
            meta = ((event.get('result') or {}).get('analysis') or {})
            if (event.get('ok') is True and event.get('tool') in ('analyze_reference', 'observe_reference')
                    and meta.get('analysis_id') == request.analysis_id
                    and meta.get('reference_asset_id') == request.reference_asset_id):
                owned = True
                break
        if not owned:
            _fail('SCOPE', '参考分析不属于当前会话', 404)
        analysis = getattr(self.ss.ctx, 'analysis', None)
        if analysis is None:
            _fail('ANALYSIS', '参考分析服务未启用')
        try:
            snapshot = analysis.snapshot(request.analysis_id, with_result=True)
            confirmation = store.read_confirmation(request.analysis_id) or {}
        except AnalysisError as exc:
            _fail('ANALYSIS', exc.message)
        if (snapshot.get('reference_asset_id') != request.reference_asset_id
                or snapshot.get('state') not in ('succeeded', 'partial')):
            _fail('ANALYSIS', '参考分析未完成或参考素材已变化')
        return snapshot, confirmation

    def prepare(self, sid, args):
        try:
            request = ReferencePlanRequest.model_validate(args)
        except ValidationError as exc:
            raise SessionError('E_REFERENCE_PLAN_ARGS', '参考方案字段、类型或范围无效', 422) from exc
        body = request.model_dump()
        body_digest = _digest(body)
        key = 'reference-plan:' + request.client_request_id
        projects = ProjectSpaceService(self.ss.ctx, self.ss)
        with self.ss._lock, self.db.transaction() as tx:
            session = projects._row(sid)
            replay = tx.query_one('SELECT body_digest,result FROM agent_session_idempotency '
                                  'WHERE session_id=? AND key=?', (sid, key))
            if replay:
                if replay['body_digest'] != body_digest:
                    _fail('IDEMPOTENCY', '同一请求编号的参考方案参数已变化')
                return json.loads(replay['result'])
            if session.get('archived'):
                _fail('ARCHIVED', '请先恢复作品后保存参考方案')
            if projects._busy(session) or tx.query_one(
                    "SELECT 1 FROM agent_session_idempotency WHERE session_id=? AND key LIKE 'creation:%' "
                    "AND json_extract(result,'$.state') IN ('pending','unknown') LIMIT 1", (sid,)):
                _fail('BUSY', '作品存在待完成或未知操作，请先核查原结果')
            if int(session['plan_revision'] or 0) != request.base_plan_revision:
                _fail('REVISION', '剪辑方案已变化，请读取当前版本')
            current = self.ss.current_plan(sid)
            if current and not request.replace_existing_plan:
                _fail('REPLACE', '请核对并明确选择替换现有方案')
            brief = self.ss._creation_briefs().get(sid)
            if (brief['revision'] != request.brief_revision or brief['content']['workflow'] != 'replicate'
                    or brief['content']['reference_asset_id'] != request.reference_asset_id):
                _fail('BRIEF', '创作档案版本、复刻工作流或参考素材已变化')
            snapshot, confirmation = self._analysis(sid, request)
            content = snapshot.get('analysis') or {}
            analysis_shots = {item['shot_id']: item for item in content.get('shots', [])}
            adopted = {item['shot_id']: item for item in confirmation.get('adopted_shots', [])}
            confirmed = set(confirmation.get('confirmed_shot_ids', [])) | set(adopted)
            requested_ids = [shot.shot_id for shot in request.shots]
            if (not analysis_shots or len(set(requested_ids)) != len(requested_ids)
                    or not set(requested_ids) <= set(analysis_shots) or not set(requested_ids) <= confirmed):
                _fail('CONFIRMATION', '所选镜头须属于当前分析并已确认，每镜仅提交一项映射')
            manifest = json.loads(session['asset_manifest']) if session.get('asset_manifest') else {}
            manifest_ids = {item['asset_id'] for item in manifest.get('assets', [])}
            if request.reference_asset_id not in manifest_ids:
                _fail('ASSET_SCOPE', '参考素材不在当前会话清单中', 422)
            raw_options = request.options.model_dump()
            if raw_options['output_count'] != 1:
                _fail('OUTPUT_COUNT', '现有逐镜复刻仅支持单条输出', 422)
            if any(raw_options[name] for name in ('golden_three_seconds', 'shuffle_shots', 'micro_zoom', 'transition_seconds')):
                _fail('OPTIONS', '逐镜复刻需要保持镜序和时长，请关闭混剪效果与转场', 422)
            plan_shots, links, timeline = [], [], 0.0
            previous_reference_end = 0.0
            try:
                reference = self.ss.ctx.assets.require(request.reference_asset_id)
                for shot in request.shots:
                    if shot.source_asset_id not in manifest_ids:
                        _fail('ASSET_SCOPE', '映射素材不在当前会话清单中', 422)
                    expected = adopted.get(shot.shot_id) or {
                        'reference_start_seconds': analysis_shots[shot.shot_id]['start'],
                        'reference_end_seconds': analysis_shots[shot.shot_id]['end']}
                    if any(abs(getattr(shot, name) - expected[name]) > 0.001001
                           for name in ('reference_start_seconds', 'reference_end_seconds')):
                        _fail('RANGE_CHANGED', '参考镜头区间与已确认区间不一致')
                    ref_length = shot.reference_end_seconds - shot.reference_start_seconds
                    src_length = shot.source_end_seconds - shot.source_start_seconds
                    if ref_length <= 0.05 or src_length <= 0.05 or shot.reference_end_seconds > reference['duration'] + 0.001:
                        _fail('RANGE', '镜头区间须大于 0.05 秒且位于参考视频有效时长内', 422)
                    if abs(src_length - ref_length) > 0.050001:
                        _fail('TIME_STRETCH_UNSUPPORTED', '现有渲染不支持变速对齐，请选择与参考镜头等时长的源区间', 422)
                    if shot.reference_start_seconds < previous_reference_end - 0.001001:
                        _fail('TIMELINE', '参考镜头须按时间顺序提交，区间不能重叠', 422)
                    asset = self.ss.ctx.assets.require(shot.source_asset_id)
                    if not asset.get('video_codec') or shot.source_end_seconds > asset['duration'] + 0.001:
                        _fail('SOURCE_RANGE', '源素材须为视频且所选区间须在有效时长内', 422)
                    plan_shots.append({'index': len(plan_shots), 'asset_id': shot.source_asset_id,
                        'asset_name': str(asset.get('name') or ''),
                        'source_start_seconds': shot.source_start_seconds, 'source_end_seconds': shot.source_end_seconds,
                        'timeline_start_seconds': timeline, 'timeline_end_seconds': timeline + src_length,
                        'zoom': False, 'fade_in': 0.0})
                    links.append(shot.model_dump())
                    timeline += src_length
                    previous_reference_end = shot.reference_end_seconds
                raw_options['target_duration_seconds'] = round(timeline, 3)
                options = validation.normalize_options(raw_options, self.ss.settings.get('limits') or {})
            except EngineError as exc:
                raise SessionError('E_REFERENCE_PLAN_MEDIA', exc.message, 422) from exc
            binding = {'session_id': sid, 'analysis_id': request.analysis_id, 'reference_asset_id': request.reference_asset_id,
                       'brief_revision': brief['revision'], 'confirmation_digest': _digest(confirmation),
                       'analysis_digest': _digest(content), 'duration_seconds': round(timeline, 3), 'shots': links,
                       'plan_shots_digest': _digest(plan_shots), 'options_digest': _digest(options),
                       'mapping_digest': _digest(links)}
            plan = {'plan_id': (current or {}).get('plan_id') or '', 'mode': 'shots', 'options': options,
                    'shots': plan_shots, 'unsupported': [], 'source': {'generated_by': 'reference_binding',
                    'reference_binding': binding, 'creation_brief_binding': {
                        'brief_id': brief['brief_id'], 'revision': brief['revision']}}}
            checked = self.ss.validate_plan(sid, plan)
            if not checked['ok']:
                _fail('INVALID', '；'.join(checked['blockers'][:3]), 422)
            latest, latest_confirmation = self._analysis(sid, request)
            if _digest(latest.get('analysis') or {}) != binding['analysis_digest'] or _digest(latest_confirmation) != binding['confirmation_digest']:
                _fail('ANALYSIS_CHANGED', '参考分析或镜头确认已变化，请重新核对')
            saved = self.ss._save_plan(sid, plan, '根据用户已确认的参考镜头与素材映射生成', 'reference_binding')
            self.ss.append_event(sid, '', 'plan_proposed', {'plan_revision': saved['revision'], 'mode': 'shots',
                                 'generated_by': 'reference_binding', 'analysis_id': request.analysis_id})
            response = {'ready': True, 'plan': saved}
            tx.execute('INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) '
                       'VALUES(?,?,?,?,?)', (sid, key, body_digest, _json(response), now_iso()))
            return response

    def validate_binding(self, sid, plan):
        with self.db.transaction():
            self.ss._row(sid)
            brief = self.ss._creation_briefs().get(sid)
            source = plan.get('source') or {}
            binding = source.get('reference_binding')
            if not isinstance(binding, dict):
                _fail('BINDING_REQUIRED', '请先在参考片工作区核对并采纳当前映射')
            if binding.get('session_id') != sid:
                _fail('BINDING_SCOPE', '当前作品须重新关联参考分析并采纳映射')
            if (brief['content']['workflow'] != 'replicate'
                    or brief['content']['reference_asset_id'] != binding.get('reference_asset_id')
                    or brief['revision'] != binding.get('brief_revision')
                    or source.get('creation_brief_binding') != {
                        'brief_id': brief['brief_id'], 'revision': brief['revision']}):
                _fail('BINDING_STALE', '创作档案或参考素材已变化，请重新核对映射')
            if (plan.get('mode') != 'shots' or binding.get('plan_shots_digest') != _digest(plan.get('shots') or [])
                    or binding.get('options_digest') != _digest(plan.get('options') or {})
                    or binding.get('mapping_digest') != _digest(binding.get('shots') or [])):
                _fail('BINDING_CHANGED', '镜头或输出参数已改变，请重新采纳参考映射')
            try:
                shots = [ReferenceShot.model_validate(item) for item in binding.get('shots', [])]
            except ValidationError as exc:
                raise SessionError('E_REFERENCE_PLAN_BINDING_CHANGED', '参考映射凭据无效，请重新采纳', 409) from exc
            if len(shots) != len(plan.get('shots') or []):
                _fail('BINDING_CHANGED', '参考映射凭据与镜头数量不一致')
            manifest_ids = {item['asset_id'] for item in (self.ss._row(sid)['asset_manifest'] or {}).get('assets', [])}
            if not {binding.get('reference_asset_id'), *(shot.source_asset_id for shot in shots)} <= manifest_ids:
                _fail('ASSET_SCOPE', '参考或映射素材已离开当前会话清单')
            request = SimpleNamespace(analysis_id=binding.get('analysis_id'),
                                      reference_asset_id=binding.get('reference_asset_id'))
            snapshot, confirmation = self._analysis(sid, request)
            if (_digest(snapshot.get('analysis') or {}) != binding.get('analysis_digest')
                    or _digest(confirmation) != binding.get('confirmation_digest')):
                _fail('BINDING_STALE', '参考分析或镜头确认已改变，请重新核对并采纳映射')
            return True


def prepare_reference_plan(sessions, sid, args):
    return CreationReferencePlanService(sessions).prepare(sid, args)


def validate_binding(sessions, sid, plan):
    return CreationReferencePlanService(sessions).validate_binding(sid, plan)
