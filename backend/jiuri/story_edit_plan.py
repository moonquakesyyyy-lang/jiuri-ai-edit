"""把用户指定的故事镜头素材区间保存为现有逐镜剪辑方案。"""
from __future__ import annotations

import hashlib
import json
import math

from . import validation
from .engine.ffmpeg import EngineError

MAX_EDIT_SHOTS = 60
_ARG_KEYS = {'base_story_revision', 'base_plan_revision', 'client_request_id',
             'bindings', 'replace_existing_plan', 'options'}
_BINDING_KEYS = {'shot_id', 'asset_id', 'source_start_seconds', 'source_end_seconds'}


def _error(code: str, message: str, status: int = 422):
    from .agent_session_service import SessionError
    return SessionError(code, message, status)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def _validate_args(args: dict) -> tuple[str, str]:
    if not isinstance(args, dict) or set(args) - _ARG_KEYS:
        raise _error('E_STORY_EDIT_ARGS', '剪辑方案参数含有未定义字段')
    for key in ('base_story_revision', 'base_plan_revision'):
        value = args.get(key)
        if type(value) is not int or not 0 <= value <= 2**53 - 1:
            raise _error('E_STORY_EDIT_REVISION', '故事与方案版本必须为安全非负整数')
    request_id = args.get('client_request_id')
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise _error('E_STORY_EDIT_REQUEST_ID', 'client_request_id 必须为 1 到 128 个字符')
    if 'replace_existing_plan' in args and type(args['replace_existing_plan']) is not bool:
        raise _error('E_STORY_EDIT_ARGS', '替换现有方案的选项必须为布尔值')
    options = args.get('options', {})
    if not isinstance(options, dict) or set(options) - {'width', 'height', 'fps'}:
        raise _error('E_STORY_EDIT_OPTIONS', '剪辑参数只支持 width、height、fps')
    if any(type(value) is not int for value in options.values()):
        raise _error('E_STORY_EDIT_OPTIONS', '画面尺寸与帧率必须为整数')
    bindings = args.get('bindings')
    if not isinstance(bindings, list) or len(bindings) > MAX_EDIT_SHOTS:
        raise _error('E_STORY_EDIT_BINDINGS', '素材区间须为最多 60 项的列表')
    seen = set()
    for item in bindings:
        if not isinstance(item, dict) or set(item) != _BINDING_KEYS:
            raise _error('E_STORY_EDIT_BINDINGS', '每项须包含镜头 ID、素材 ID、起点与终点')
        for key in ('shot_id', 'asset_id'):
            value = item[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise _error('E_STORY_EDIT_BINDINGS', '镜头和素材 ID 必须为有效字符串')
        if item['shot_id'] in seen:
            raise _error('E_STORY_EDIT_BINDINGS', '同一镜头只能指定一个素材区间')
        seen.add(item['shot_id'])
        for key in ('source_start_seconds', 'source_end_seconds'):
            value = item[key]
            try:
                finite = type(value) in (int, float) and math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise _error('E_STORY_EDIT_BINDINGS', '素材起止时间必须为有限数值')
    digest = hashlib.sha256(_json(args).encode('utf-8')).hexdigest()
    return 'story-edit-plan:' + request_id, digest


def prepare_story_edit_plan(ss, sid: str, args: dict, run_id: str = '') -> dict:
    from .agent_session_service import SHOTS_MODE_UNSUPPORTED, now_iso

    key, digest = _validate_args(args)
    initial_story = ss._story_drafts().get(sid)
    with ss._lock, ss.db.transaction() as tx:
        session = ss._row(sid)
        replay = tx.query_one('SELECT body_digest,result FROM agent_session_idempotency'
                              ' WHERE session_id=? AND key=?', (sid, key))
        if replay:
            if replay['body_digest'] != digest:
                raise _error('E_STORY_EDIT_IDEMPOTENCY', '同一请求编号提交了不同剪辑方案参数', 409)
            return json.loads(replay['result'])
        story = ss._story_drafts().get(sid)
        story_revision = story['revision'] if story else 0
        story_id = story['story_id'] if story else ''
        if args['base_story_revision'] != story_revision:
            raise _error('E_STORY_REVISION_CONFLICT', '故事版本已更新，请读取当前草稿后重新准备', 409)
        if initial_story and initial_story['revision'] != story_revision:
            raise _error('E_STORY_REVISION_CONFLICT', '故事版本已更新，请读取当前草稿后重新准备', 409)
        if args['base_plan_revision'] != int(session['plan_revision'] or 0):
            raise _error('E_REVISION_CONFLICT', '剪辑方案已更新，请核对当前方案后重新准备', 409)
        requirements = []

        def missing(shot_id: str, code: str, message: str):
            requirements.append({'shot_id': shot_id, 'code': code, 'message': message})

        def not_ready():
            return {'ready': False, 'requirements': requirements, 'plan_unchanged': True,
                    'story_id': story_id, 'story_revision': story_revision}

        if not story:
            missing('', 'STORY_REQUIRED', '请先保存故事草稿')
            return not_ready()
        content = story['content']
        if not content['shots']:
            missing('', 'STORY_SHOTS_REQUIRED', '请先整理故事分镜')
        elif len(content['shots']) > MAX_EDIT_SHOTS:
            missing('', 'STORY_SHOT_LIMIT', '本次剪辑方案最多支持 60 个镜头，请精简故事分镜')
        current_plan = ss.current_plan(sid)
        if current_plan and args.get('replace_existing_plan') is not True:
            missing('', 'PLAN_REPLACE_CONFIRMATION', '已有剪辑方案，请核对后点击替换现有方案')
        if requirements:
            return not_ready()
        episode_order = {item['episode_id']: item['order'] for item in content['episodes']}
        story_shots = sorted(content['shots'], key=lambda item: (episode_order[item['episode_id']], item['order']))
        known_shots = {item['shot_id'] for item in story_shots}
        bindings = {item['shot_id']: item for item in args['bindings']}
        for unknown in bindings.keys() - known_shots:
            missing(unknown, 'STORY_SHOT_UNKNOWN', '指定镜头不在当前故事版本中')
        manifest_ids = {item['asset_id'] for item in (session['asset_manifest'] or {}).get('assets', [])}
        plan_shots = []
        links = []
        timeline = 0.0
        for shot in story_shots:
            shot_id = shot['shot_id']
            binding = bindings.get(shot_id)
            if binding is None:
                missing(shot_id, 'STORY_BINDING_REQUIRED', '请选择该镜头的视频素材及起止时间')
                continue
            asset_id = binding['asset_id']
            if asset_id not in shot['source_asset_ids']:
                missing(shot_id, 'STORY_SOURCE_REQUIRED', '请先把所选素材关联到该故事镜头并保存')
                continue
            if asset_id not in manifest_ids:
                missing(shot_id, 'STORY_ASSET_SCOPE', '所选素材不在当前会话素材清单中')
                continue
            try:
                asset = ss.ctx.assets.require(asset_id)
            except (EngineError, OSError):
                missing(shot_id, 'STORY_ASSET_MISSING', '素材已不可用，请重新导入并核对')
                continue
            duration = asset.get('duration')
            if (type(duration) not in (int, float) or not math.isfinite(duration)
                    or duration <= 0 or not asset.get('video_codec')):
                missing(shot_id, 'STORY_VIDEO_REQUIRED', '请选择具有有效时长的视频素材')
                continue
            start = float(binding['source_start_seconds'])
            end = float(binding['source_end_seconds'])
            length = end - start
            if start < 0 or length <= 0.05 or end > duration:
                missing(shot_id, 'STORY_SOURCE_RANGE', '素材区间须大于 0.05 秒且位于视频有效时长内')
                continue
            if abs(length - shot['duration_seconds']) > 0.05 + 1e-9:
                missing(shot_id, 'STORY_DURATION_MISMATCH', '所选区间与故事镜头时长相差超过 0.05 秒，请调整后保存')
                continue
            index = len(plan_shots)
            plan_shots.append({'index': index, 'asset_id': asset_id, 'asset_name': str(asset.get('name') or ''),
                               'source_start_seconds': start, 'source_end_seconds': end,
                               'timeline_start_seconds': timeline, 'timeline_end_seconds': timeline + length,
                               'zoom': False, 'fade_in': 0.0})
            links.append({'story_shot_id': shot_id, 'plan_shot_index': index, 'asset_id': asset_id,
                          'start': start, 'end': end})
            timeline += length
        if requirements:
            return not_ready()
        raw_options = {**validation.DEFAULT_OPTIONS, **args.get('options', {}),
                       'golden_three_seconds': False, 'shuffle_shots': False, 'micro_zoom': False,
                       'target_duration_seconds': timeline, 'output_count': 1}
        try:
            options = validation.normalize_options(raw_options, ss.settings.get('limits') or {})
        except EngineError as exc:
            missing('', 'STORY_PLAN_OPTIONS', exc.message)
            return not_ready()
        story_binding = {'story_id': story_id, 'story_revision': story_revision, 'bindings': links}
        plan = {'plan_id': (current_plan or {}).get('plan_id') or '', 'mode': 'shots',
                'options': options, 'shots': plan_shots,
                'audio': {'preserve_voice': True, 'bgm_level': None,
                          'applies_to': 'POST /api/v1/remix/audio/process（真实后处理合同）'},
                'unsupported': list(SHOTS_MODE_UNSUPPORTED),
                'source': {'generated_by': 'story_binding', 'story_binding': story_binding}}
        checked = ss.validate_plan(sid, plan)
        if not checked['ok']:
            for message in checked['blockers']:
                missing('', 'STORY_PLAN_INVALID', message)
            return not_ready()
        saved = ss._save_plan(sid, plan, '由故事分镜与用户指定素材区间生成', 'story_binding')
        ss.append_event(sid, run_id, 'plan_proposed', {'plan_revision': saved['revision'], 'mode': 'shots',
                        'shots': len(plan_shots), 'generated_by': 'story_binding',
                        'story_id': story_id, 'story_revision': story_revision})
        result = {'ready': True, 'plan': saved, 'validation': {**checked, 'plan_revision': saved['revision']},
                  'story_id': story_id, 'story_revision': story_revision, 'story_binding': story_binding}
        tx.execute('INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at)'
                   ' VALUES(?,?,?,?,?)', (sid, key, digest, _json(result), now_iso()))
        return result
