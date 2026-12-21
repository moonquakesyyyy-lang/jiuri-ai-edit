"""Source proof and validation for resuming an interrupted multi-output mix."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from copy import deepcopy
import math
from pathlib import Path
import re

from .media_fingerprint import (MediaFingerprintError, _check_binding, create_source_binding,
                                verified_source_bindings)


class PartialMixError(ValueError):
    pass


def normalize_resume(value, output_count):
    fields = {'version', 'source_task_id', 'requested_outputs', 'remaining_output_indices', 'completed_outputs'}
    if not isinstance(value, dict) or set(value) != fields or type(value.get('version')) is not int or value['version'] != 1:
        raise PartialMixError('批次续做记录版本或字段无效')
    source_task_id = value.get('source_task_id')
    requested = value.get('requested_outputs')
    remaining = value.get('remaining_output_indices')
    completed = value.get('completed_outputs')
    if (not isinstance(source_task_id, str) or not re.fullmatch(r'task_[A-Za-z0-9_-]{1,80}', source_task_id)
            or type(requested) is not int or requested != output_count or not 2 <= requested <= 20
            or not isinstance(remaining, list) or not isinstance(completed, list)):
        raise PartialMixError('批次续做编号或数量无效')
    if not remaining or not completed or len(remaining) + len(completed) != requested:
        raise PartialMixError('批次续做须同时包含已完成与待完成输出')
    indexes = []
    paths = set()
    normalized_completed = []
    for item in completed:
        if not isinstance(item, dict) or set(item) != {'output_index', 'output', 'plan_snapshot', 'source_binding'}:
            raise PartialMixError('已完成输出记录字段无效')
        index = item['output_index']
        output = item['output']
        snapshot = item['plan_snapshot']
        binding = item['source_binding']
        if (type(index) is not int or not 0 <= index < requested or not isinstance(output, dict)
                or not isinstance(snapshot, dict) or snapshot.get('output_index') != index
                or not isinstance(snapshot.get('shots'), list) or not snapshot['shots']
                or not isinstance(snapshot.get('seed'), str) or not snapshot['seed']
                or not isinstance(output.get('seed'), str) or not output['seed']
                or output['seed'] != snapshot['seed']
                or not isinstance(output.get('path'), str) or not Path(output['path']).is_absolute()
                or not isinstance(output.get('plan'), list) or output['plan'] != snapshot['shots']
                or not isinstance(binding, dict) or binding.get('version') != 1
                or not isinstance(binding.get('media'), dict)
                or binding['media'].get('path') != output['path']):
            raise PartialMixError('已完成输出与实际镜头快照或来源证明不匹配')
        try:
            _check_binding(binding)
        except MediaFingerprintError as exc:
            raise PartialMixError('已完成输出来源证明无效') from exc
        for name in ('duration',):
            if (type(output.get(name)) not in (int, float) or not math.isfinite(output[name])
                    or output[name] <= 0):
                raise PartialMixError('已完成输出媒体属性无效')
        for name in ('width', 'height', 'size_bytes', 'segments'):
            if type(output.get(name)) is not int or output[name] <= 0:
                raise PartialMixError('已完成输出媒体属性无效')
        if type(output.get('fps')) not in (int, float) or not math.isfinite(output['fps']) or output['fps'] <= 0:
            raise PartialMixError('已完成输出帧率无效')
        if output['path'] in paths:
            raise PartialMixError('已完成输出路径重复')
        paths.add(output['path'])
        indexes.append(index)
        normalized_completed.append({'output_index': index, 'output': deepcopy(output),
                                     'plan_snapshot': deepcopy(snapshot),
                                     'source_binding': deepcopy(binding)})
    if (not isinstance(remaining, list) or any(type(index) is not int for index in remaining)
            or remaining != sorted(set(remaining)) or any(not 0 <= index < requested for index in remaining)
            or set(indexes).intersection(remaining)
            or sorted(indexes + remaining) != list(range(requested))):
        raise PartialMixError('批次续做输出索引必须无重无缺并完整覆盖原批次')
    if indexes != sorted(set(indexes)):
        raise PartialMixError('批次续做输出索引必须无重无缺并完整覆盖原批次')
    return {'version': 1, 'source_task_id': source_task_id, 'requested_outputs': requested,
            'remaining_output_indices': list(remaining), 'completed_outputs': normalized_completed}


def capture_resume_proof(task, result):
    if not isinstance(task, dict) or not isinstance(result, dict):
        return None
    request = task.get('request') or {}
    options = request.get('options') or {}
    if (set(request) != {'schema_version', 'client_request_id', 'type', 'inputs', 'options', 'output_dir', 'seed'}
            or type(request.get('schema_version')) is not int or request['schema_version'] != 1
            or request.get('type') != 'mix' or 'mix_preview' in request):
        return None
    requested = options.get('output_count')
    summary = result.get('summary') or {}
    if (type(requested) is not int or summary.get('requested_outputs') != requested
            or result.get('partial') is not True or not isinstance(task.get('task_id'), str)):
        return None
    files, outputs, snapshots = result.get('output_files'), result.get('outputs'), result.get('plan_snapshot')
    if (not isinstance(files, list) or not isinstance(outputs, list) or not isinstance(snapshots, list)
            or not 1 <= len(files) < requested or len(files) != len(outputs) or len(files) != len(snapshots)):
        return None
    completed = []
    try:
        output_dir = Path(str(request.get('output_dir') or '')).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    try:
        task_dir = Path(str(task.get('output_dir') or '')).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if task_dir != output_dir:
        return None
    try:
        for index, (path, output, snapshot) in enumerate(zip(files, outputs, snapshots)):
            output_path = Path(path)
            if (not isinstance(output, dict) or not isinstance(snapshot, dict)
                    or (output.get('output_index', index) != index)
                    or output.get('path') != path or type(snapshot.get('output_index')) is not int
                    or snapshot['output_index'] != index or output.get('plan') != snapshot.get('shots')):
                return None
            resolved = output_path.resolve(strict=True)
            if output_path.is_symlink() or resolved.parent != output_dir:
                return None
            binding = create_source_binding(str(resolved))
            if output.get('size_bytes') != binding['media']['size_bytes']:
                return None
            try:
                if output['path'] != str(Path(path).resolve(strict=True)) or not Path(path).is_file():
                    return None
            except (OSError, RuntimeError):
                return None
            completed.append({'output_index': index, 'output': deepcopy(output),
                              'plan_snapshot': deepcopy(snapshot), 'source_binding': binding})
    except (MediaFingerprintError, OSError, TypeError, ValueError):
        return None
    try:
        return normalize_resume({'version': 1, 'source_task_id': task['task_id'], 'requested_outputs': requested,
            'remaining_output_indices': list(range(len(completed), requested)), 'completed_outputs': completed}, requested)
    except PartialMixError:
        return None


def resume_from_task(task):
    if (not isinstance(task, dict) or task.get('type') != 'mix' or task.get('state') != 'failed'
            or (task.get('error') or {}).get('code') != 'E_INTERRUPTED'):
        return None
    request, result = task.get('request') or {}, task.get('result') or {}
    if (not isinstance(result, dict) or result.get('partial') is not True
            or not isinstance(result.get('partial_resume'), dict)):
        return None
    try:
        resume = normalize_resume(result['partial_resume'], (request.get('options') or {}).get('output_count'))
        validate_resume_request(resume, request)
        if resume['source_task_id'] != task['task_id']:
            return None
        if (result.get('output_files') != [item['output']['path'] for item in resume['completed_outputs']]
                or result.get('outputs') != [item['output'] for item in resume['completed_outputs']]
                or result.get('plan_snapshot') != [item['plan_snapshot'] for item in resume['completed_outputs']]):
            return None
        with verified_resume_sources(resume):
            pass
        return resume
    except (PartialMixError, MediaFingerprintError, OSError, TypeError, ValueError):
        return None


def validate_resume_request(resume, original_request):
    if not isinstance(resume, dict) or not isinstance(original_request, dict):
        raise PartialMixError('批次续做缺少原始请求证明')
    if (not isinstance(resume.get('source_task_id'), str)
            or not isinstance(original_request.get('client_request_id'), str)
            or resume['requested_outputs'] != (original_request.get('options') or {}).get('output_count')
            or resume['requested_outputs'] < 2 or original_request.get('type') != 'mix'):
        raise PartialMixError('批次续做不匹配原混剪任务')
    for item in resume['completed_outputs']:
        index = item['output_index']
        expected_seed = f"{original_request.get('seed')}:{index}"
        snapshot = item['plan_snapshot']
        if (snapshot.get('seed') != expected_seed or item['output'].get('seed') != expected_seed
                or snapshot.get('shots') != item['output'].get('plan')
                or item['output'].get('width') != (original_request.get('options') or {}).get('width')
                or item['output'].get('height') != (original_request.get('options') or {}).get('height')
                or item['output'].get('fps') != (original_request.get('options') or {}).get('fps')):
            raise PartialMixError('已完成输出seed与原批次不匹配')
    return resume


@contextmanager
def verified_resume_sources(resume):
    grouped = {}
    for item in resume['completed_outputs']:
        binding = item['source_binding']
        grouped.setdefault(binding['media']['path'], {})[str(item['output_index'])] = binding
    with ExitStack() as stack:
        for path, bindings in grouped.items():
            stack.enter_context(verified_source_bindings(path, bindings))
        yield


def verify_resume_outputs(ctx, resume):
    with verified_resume_sources(resume):
        for item in resume['completed_outputs']:
            path = item['source_binding']['media']['path']
            try:
                ctx.runner.verify_video(path, min_duration=0.2)
            except Exception as exc:
                raise MediaFingerprintError('E_PARTIAL_MIX_OUTPUT',
                    '已完成的成片无法完整解析，停止续做且保留原文件') from exc
