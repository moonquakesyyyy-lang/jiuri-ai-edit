"""Derive one editable shot plan from one successful mix output."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from copy import deepcopy
import json
import math
import re

from .agent_session_service import SessionError, now_iso
from .creation_flow import digest
from .media_fingerprint import MediaFingerprintError, create_source_binding, verified_source_binding
from .project_space_service import ProjectSpaceService
from .tasks.store import TaskStore


MAX_SHOTS = 60
MAX_OUTPUTS = 10
MAX_OUTPUT_SECONDS = 600.0
CLIENT_ID = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def _fail(code, message, status=409):
    raise SessionError(code, message, status)


def _asset(sessions, sid, asset_id):
    manifest = sessions.manifest(sid)
    if asset_id not in {item.get('asset_id') for item in manifest.get('assets') or []}:
        _fail('E_OUTPUT_DERIVATION_ASSET', '派生镜头来源不属于当前作品素材清单')
    return sessions.ctx.assets.require(asset_id)


def _task(sessions, sid, task_id):
    projects = ProjectSpaceService(sessions.ctx, sessions)
    owned = any(item.get('task_id') == task_id and item.get('system') == 'v2'
                for item in projects._tasks(projects._row(sid), check_files=False))
    referenced = sessions.db.query_one(
        'SELECT 1 FROM project_task_references WHERE session_id=? AND task_id=?', (sid, task_id))
    if not owned and not referenced:
        _fail('E_OUTPUT_DERIVATION_SCOPE', '父批次任务不属于当前作品')
    task = TaskStore(sessions.db).get(task_id)
    if (not task or task.get('state') != 'succeeded' or task.get('type') != 'mix'
            or not isinstance(task.get('request'), dict) or task['request'].get('type') != 'mix'):
        _fail('E_OUTPUT_DERIVATION_PARENT', '仅支持本作品已成功的混剪批次')
    return task


def _number(value, label, low=0.0):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail('E_OUTPUT_DERIVATION_PLAN', f'{label}必须为有限数值')
    number = float(value)
    if not math.isfinite(number) or number < low:
        _fail('E_OUTPUT_DERIVATION_PLAN', f'{label}超出允许范围')
    return number


def _actual_output(task, index):
    result = task.get('result') or {}
    if not isinstance(result, dict):
        _fail('E_OUTPUT_DERIVATION_RESULT', '批次产物记录无效')
    files = result.get('output_files')
    outputs = result.get('outputs')
    snapshots = result.get('plan_snapshot')
    if (not isinstance(files, list) or not isinstance(outputs, list) or not isinstance(snapshots, list)
            or len(files) != len(outputs) or len(files) != len(snapshots)
            or not 1 <= len(files) <= MAX_OUTPUTS or type(index) is not int or not 0 <= index < len(files)):
        _fail('E_OUTPUT_DERIVATION_PLAN_MISSING', '批次缺少完整实际镜头记录，无法派生')
    for position, (file, output, snapshot) in enumerate(zip(files, outputs, snapshots)):
        if (not isinstance(output, dict) or not isinstance(snapshot, dict)
                or type(snapshot.get('output_index')) is not int or snapshot['output_index'] != position):
            _fail('E_OUTPUT_DERIVATION_PLAN_MISSING', '成片与实际镜头快照编号不一致')
        path = file.get('path') if isinstance(file, dict) else file
        if not isinstance(path, str) or not path or output.get('path') != path:
            _fail('E_OUTPUT_DERIVATION_RESULT', '批次产物路径记录不一致')
    item, snapshot = outputs[index], snapshots[index]
    output_path = item['path']
    shots = item.get('plan')
    snapshot_shots = snapshot.get('shots')
    if shots is not None and snapshot_shots is not None and shots != snapshot_shots:
        _fail('E_OUTPUT_DERIVATION_PLAN_MISSING', '目标成片缺少一致的实际镜头计划')
    shots = shots if shots is not None else snapshot_shots
    if not isinstance(shots, list) or not shots:
        _fail('E_OUTPUT_DERIVATION_PLAN_MISSING', '目标成片缺少实际镜头计划')
    return result, files, outputs, snapshots, item, output_path, deepcopy(shots)


def _source_bindings(sessions, sid, shots):
    asset_ids = list(dict.fromkeys(str(shot.get('asset_id') or '') for shot in shots))
    if not asset_ids or any(not asset_id for asset_id in asset_ids):
        _fail('E_OUTPUT_DERIVATION_PLAN', '实际镜头缺少来源素材')
    return {asset_id: create_source_binding(_asset(sessions, sid, asset_id)['path'])
            for asset_id in asset_ids}


def _protected_output_bindings(files):
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_OUTPUTS:
        _fail('E_OUTPUT_DERIVATION_RESULT', '父批次产物数量无效')
    bindings = {}
    for index, item in enumerate(files):
        path = item.get('path') if isinstance(item, dict) else item
        if not isinstance(path, str) or not path:
            _fail('E_OUTPUT_DERIVATION_RESULT', '父批次产物路径无效')
        bindings[str(index)] = create_source_binding(path)
    return bindings


def _source_version(task, index, output_path, shots, outputs, sources):
    version = {'version': 1, 'parent_task_id': task['task_id'], 'output_index': index,
            'request_digest': digest(task.get('request') or {}),
            'result_digest': digest(task.get('result') or {}),
            'target_output_path': output_path,
            'target_output_sha256': outputs[str(index)]['media']['sha256'],
            'actual_shots_digest': digest(shots),
            'protected_outputs': outputs,
            'source_assets': sources}
    version['digest'] = _version_digest(version)
    return version


def _version_digest(version):
    return digest({key: value for key, value in version.items() if key != 'digest'})


def _read_parent(sessions, sid, parent_task_id, output_index):
    task = _task(sessions, sid, parent_task_id)
    result, files, outputs, snapshots, item, target_path, actual = _actual_output(task, output_index)
    if len(actual) > MAX_SHOTS:
        _fail('E_OUTPUT_DERIVATION_LIMIT', '实际镜头超过 60 镜派生上限')
    options = (task.get('request') or {}).get('options')
    if not isinstance(options, dict):
        _fail('E_OUTPUT_DERIVATION_OPTIONS', '父批次缺少渲染规格')
    if any(type(options.get(key)) is not int for key in ('width', 'height', 'fps')):
        _fail('E_OUTPUT_DERIVATION_OPTIONS', '父批次尺寸或帧率无效')
    width, height, fps = options['width'], options['height'], options['fps']
    if width < 256 or height < 256 or width > 3840 or height > 3840 or width % 2 or height % 2 or not 1 <= fps <= 60:
        _fail('E_OUTPUT_DERIVATION_OPTIONS', '父批次尺寸或帧率超出派生范围')
    timeline = 0.0
    shots = []
    for source in actual:
        if not isinstance(source, dict):
            _fail('E_OUTPUT_DERIVATION_PLAN', '实际镜头格式无效')
        start = _number(source.get('start'), '镜头起点')
        duration = _number(source.get('duration'), '镜头时长', 0.1)
        if duration < 0.1 or duration > MAX_OUTPUT_SECONDS:
            _fail('E_OUTPUT_DERIVATION_PLAN', '实际镜头时长超出派生范围')
        zoom, fade = source.get('zoom', False), source.get('fade_in', 0.0)
        if type(zoom) is not bool or zoom or _number(fade, '淡入时长') != 0:
            _fail('E_OUTPUT_DERIVATION_EFFECT', '实际镜头含一期不支持的变焦或淡入效果')
        if source.get('zoom_duration') not in (None, 0, 0.0):
            _fail('E_OUTPUT_DERIVATION_EFFECT', '实际镜头含一期不支持的变焦时长效果')
        asset_id = source.get('asset_id')
        if not isinstance(asset_id, str):
            _fail('E_OUTPUT_DERIVATION_PLAN', '实际镜头素材编号无效')
        asset = _asset(sessions, sid, asset_id)
        media_duration = _number(asset.get('duration'), '素材时长', 0.1)
        if start >= media_duration - 0.05 or start + duration > media_duration + 0.001:
            _fail('E_OUTPUT_DERIVATION_RANGE', '实际镜头区间超出当前素材范围')
        shots.append({'index': len(shots), 'asset_id': asset_id,
                      'asset_name': str(source.get('asset_name') or asset.get('name') or ''),
                      'source_start_seconds': round(start, 3),
                      'source_end_seconds': round(start + duration, 3),
                      'timeline_start_seconds': round(timeline, 3),
                      'timeline_end_seconds': round(timeline + duration, 3),
                      'zoom': False, 'fade_in': 0.0})
        timeline += duration
    if not 0.1 <= timeline <= MAX_OUTPUT_SECONDS:
        _fail('E_OUTPUT_DERIVATION_LIMIT', '派生成片时长须为 0.1 至 600 秒')
    try:
        source_assets = _source_bindings(sessions, sid, actual)
        output_bindings = _protected_output_bindings(files)
    except MediaFingerprintError:
        _fail('E_OUTPUT_DERIVATION_STALE', '父批次或派生来源不可读取或已变化，请重新准备')
    version = _source_version(task, output_index, target_path, actual,
                              output_bindings, source_assets)
    summary = {'parent_task_id': parent_task_id, 'output_index': output_index,
               'output_path': target_path, 'output_sha256': output_bindings[str(output_index)]['media']['sha256'],
               'shots': len(shots), 'duration': round(timeline, 3),
               'width': width, 'height': height, 'fps': fps}
    return task, result, item, shots, options, version, summary


@contextmanager
def _verified_files(sessions, sid, version, plan_shots):
    try:
        with ExitStack() as stack:
            for binding in version['protected_outputs'].values():
                stack.enter_context(verified_source_binding(binding['media']['path'], binding))
            assets = {shot.get('asset_id') for shot in plan_shots}
            if not assets or not all(isinstance(asset_id, str) and asset_id for asset_id in assets):
                _fail('E_OUTPUT_DERIVATION_PLAN', '派生方案镜头来源无效')
            sources = version['source_assets']
            if not assets <= set(sources):
                _fail('E_OUTPUT_DERIVATION_SOURCE', '本期派生镜头仅支持原成片来源素材，请使用原来源素材编辑')
            for asset_id in sources:
                asset = _asset(sessions, sid, asset_id)
                stack.enter_context(verified_source_binding(asset['path'], sources[asset_id]))
            yield
            task = _task(sessions, sid, version['parent_task_id'])
            if (digest(task['request']) != version['request_digest']
                    or digest(task.get('result') or {}) != version['result_digest']):
                _fail('E_OUTPUT_DERIVATION_STALE', '父批次记录在核验期间发生变化')
    except MediaFingerprintError:
        _fail('E_OUTPUT_DERIVATION_STALE', '父批次或派生来源已变化，请重新准备', 409)


def prepare_output_derivation(sessions, sid, parent_task_id, output_index):
    if not isinstance(parent_task_id, str) or not parent_task_id or type(output_index) is not int or output_index < 0:
        _fail('E_OUTPUT_DERIVATION_INPUT', '父批次编号或输出索引无效', 422)
    with sessions._lock:
        _, _, _, shots, _, version, summary = _read_parent(sessions, sid, parent_task_id, output_index)
        with _verified_files(sessions, sid, version, shots):
            pass
        return {'source_version': version, 'summary': summary}


def derive_output_plan(sessions, sid, payload):
    required = {'parent_task_id', 'output_index', 'source_version', 'base_plan_revision',
                'replace_existing_plan', 'client_request_id'}
    if not isinstance(payload, dict) or set(payload) != required:
        _fail('E_OUTPUT_DERIVATION_INPUT', '派生参数无效', 422)
    parent_id, output_index = payload['parent_task_id'], payload['output_index']
    if (not isinstance(parent_id, str) or not parent_id or type(output_index) is not int or output_index < 0
            or type(payload['base_plan_revision']) is not int or payload['base_plan_revision'] < 0
            or not isinstance(payload['source_version'], dict)
            or type(payload['replace_existing_plan']) is not bool or not isinstance(payload['client_request_id'], str)
            or CLIENT_ID.fullmatch(payload['client_request_id']) is None):
        _fail('E_OUTPUT_DERIVATION_INPUT', '派生参数无效', 422)
    try:
        body_digest = digest(payload)
    except (ValueError, TypeError, RecursionError):
        _fail('E_OUTPUT_DERIVATION_INPUT', '派生参数须为有限数值及有效JSON', 422)
    key = 'output-derivation:' + payload['client_request_id']
    with sessions._lock, sessions.db.transaction() as tx, ExitStack() as stack:
        sessions._row(sid)
        existing = tx.query_one('SELECT body_digest,result FROM agent_session_idempotency WHERE session_id=? AND key=?',
                                (sid, key))
        if existing:
            if existing['body_digest'] != body_digest:
                _fail('E_OUTPUT_DERIVATION_IDEMPOTENCY', '同一请求编号不能变更派生参数')
            response = json.loads(existing['result'])
            validate_binding(sessions, sid, response['plan'])
            stack.enter_context(_verified_files(sessions, sid,
                response['plan']['source']['output_derivation']['source_version'], response['plan']['shots']))
            return response
        project = ProjectSpaceService(sessions.ctx, sessions)._row(sid)
        if project.get('archived'):
            _fail('E_OUTPUT_DERIVATION_SCOPE', '已归档作品不能生成派生方案')
        if ProjectSpaceService(sessions.ctx, sessions)._busy(project):
            _fail('E_OUTPUT_DERIVATION_BUSY', '作品忙碌中，请稍后重试')
        current = sessions.current_plan(sid)
        current_revision = current['revision'] if current else 0
        if type(payload['base_plan_revision']) is not int or payload['base_plan_revision'] != current_revision:
            _fail('E_OUTPUT_DERIVATION_CAS', '方案已更新，请基于当前版本重新派生')
        if current and not payload['replace_existing_plan']:
            _fail('E_OUTPUT_DERIVATION_REPLACE', '请先确认替换当前方案')
        task, result, item, shots, parent_options, current_version, summary = _read_parent(
            sessions, sid, parent_id, output_index)
        if payload['source_version'] != current_version:
            _fail('E_OUTPUT_DERIVATION_STALE', '父批次或来源已变化，请重新准备派生')
        expected_digest = current_version['digest']
        if expected_digest != _version_digest(current_version):
            _fail('E_OUTPUT_DERIVATION_STALE', '派生来源摘要无效')
        try:
            stack.enter_context(_verified_files(sessions, sid, current_version, shots))
            plan = {'mode': 'shots', 'options': {**parent_options, 'target_duration_seconds': summary['duration'],
                    'output_count': 1, 'golden_three_seconds': False, 'shuffle_shots': False,
                    'micro_zoom': False, 'transition_seconds': 0.0}, 'shots': shots, 'unsupported': [],
                    'source': {'generated_by': 'manual', 'output_derivation': {
                        'version': 1, 'parent_task_id': parent_id, 'output_index': output_index,
                        'source_version': current_version, 'summary': summary}}}
            checked = sessions.validate_plan(sid, plan)
            if not checked['ok']:
                _fail('E_OUTPUT_DERIVATION_PLAN', '派生方案未通过校验：' + '；'.join(checked['blockers']))
            saved = sessions._save_plan(sid, plan,
                f"从父批次第 {output_index + 1} 条派生单输出方案", 'manual')
            sessions.append_event(sid, '', 'plan_proposed', {'plan_revision': saved['revision'],
                'mode': 'shots', 'generated_by': 'manual', 'parent_task_id': parent_id,
                'output_index': output_index})
            response = {'ready': True, 'plan': saved, 'validation': checked, 'summary': summary}
            tx.execute('INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) '
                'VALUES(?,?,?,?,?)', (sid, key, body_digest, json.dumps(response, ensure_ascii=False), now_iso()))
            return response
        except MediaFingerprintError as error:
            _fail('E_OUTPUT_DERIVATION_STALE', '父批次或来源文件在派生期间发生变化')


def _validate_binding(sessions, sid, plan):
    if not isinstance(plan, dict) or not isinstance(plan.get('source'), dict):
        _fail('E_OUTPUT_DERIVATION_BINDING', '派生方案来源绑定无效')
    binding = plan['source'].get('output_derivation')
    if (not isinstance(binding, dict) or type(binding.get('version')) is not int
            or binding['version'] != 1 or not isinstance(binding.get('parent_task_id'), str)
            or type(binding.get('output_index')) is not int):
        _fail('E_OUTPUT_DERIVATION_BINDING', '派生方案来源绑定无效')
    version = binding.get('source_version')
    if (not isinstance(version, dict) or version.get('parent_task_id') != binding['parent_task_id']
            or version.get('output_index') != binding['output_index']
            or version.get('digest') != _version_digest(version)):
        _fail('E_OUTPUT_DERIVATION_BINDING', '派生方案父批次绑定无效')
    _, _, _, _, parent_options, current, _ = _read_parent(
        sessions, sid, binding['parent_task_id'], binding['output_index'])
    if version != current:
        _fail('E_OUTPUT_DERIVATION_STALE', '父批次或其保护产物已变化，请重新派生')
    options = plan.get('options')
    if (plan.get('mode') != 'shots' or not isinstance(options, dict)
            or type(options.get('output_count')) is not int or options['output_count'] != 1
            or any(options.get(key) != parent_options[key] for key in ('width', 'height', 'fps'))
            or any(options.get(key) is not False for key in
                   ('micro_zoom', 'golden_three_seconds', 'shuffle_shots'))
            or options.get('transition_seconds', 0) != 0):
        _fail('E_OUTPUT_DERIVATION_OPTIONS', '派生方案须保持原尺寸帧率、单输出及兼容的镜头效果')
    shots = plan.get('shots')
    if (not isinstance(shots, list) or not 1 <= len(shots) <= MAX_SHOTS
            or any(not isinstance(shot, dict) or not isinstance(shot.get('asset_id'), str) for shot in shots)):
        _fail('E_OUTPUT_DERIVATION_PLAN', '派生方案镜头格式或数量无效')
    timeline = 0.0
    with _verified_files(sessions, sid, version, shots):
        for index, shot in enumerate(shots):
            if type(shot.get('index')) is not int or shot['index'] != index:
                _fail('E_OUTPUT_DERIVATION_PLAN', '派生镜头编号须按时间线连续排列')
            if (shot.get('zoom', False) is not False or _number(shot.get('fade_in', 0), '淡入时长') != 0
                    or shot.get('zoom_duration') not in (None, 0, 0.0)):
                _fail('E_OUTPUT_DERIVATION_EFFECT', '派生镜头含一期不支持的变焦或淡入效果')
            asset = _asset(sessions, sid, shot['asset_id'])
            start = _number(shot.get('source_start_seconds'), '镜头起点')
            end = _number(shot.get('source_end_seconds'), '镜头终点')
            duration = _number(asset.get('duration'), '素材时长', .1)
            if end - start < .1 - 1e-9 or end > duration + .001:
                _fail('E_OUTPUT_DERIVATION_RANGE', '派生镜头超出当前素材范围')
            timeline_start = _number(shot.get('timeline_start_seconds'), '时间线起点')
            timeline_end = _number(shot.get('timeline_end_seconds'), '时间线终点')
            if abs(timeline_start - timeline) > .001 or abs(timeline_end - timeline_start - (end - start)) > .001:
                _fail('E_OUTPUT_DERIVATION_RANGE', '派生镜头时间线须连续且与来源时长一致')
            timeline = timeline_end
        target = _number(options.get('target_duration_seconds'), '成片时长', 1)
        if timeline > MAX_OUTPUT_SECONDS or abs(target - timeline) > .001:
            _fail('E_OUTPUT_DERIVATION_RANGE', '派生成片目标时长须与镜头时间线一致且不超过600秒')
    return version


def validate_binding(sessions, sid, plan):
    """Validate immutable parent evidence and editable original-source shot ranges."""
    with sessions._lock:
        _validate_binding(sessions, sid, plan)


def freeze_execution(sessions, sid, plan, asset_ids):
    """Return verified stored bindings for a nonempty execution/preview subset."""
    with sessions._lock:
        version = _validate_binding(sessions, sid, plan)
        used = {shot['asset_id'] for shot in plan['shots']}
        if (not isinstance(asset_ids, (list, tuple, set, frozenset)) or not asset_ids
                or not all(isinstance(asset_id, str) for asset_id in asset_ids)
                or not set(asset_ids) <= used):
            _fail('E_OUTPUT_DERIVATION_SOURCE', '执行素材须为当前派生镜头实际使用的非空子集')
        with _verified_files(sessions, sid, version, plan['shots']):
            return {asset_id: deepcopy(version['source_assets'][asset_id]) for asset_id in asset_ids}
