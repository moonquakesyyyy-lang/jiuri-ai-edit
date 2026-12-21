"""Run confirmed precut keeps and optional subtitle burn-in."""
from __future__ import annotations

import math
import os
from pathlib import Path
import re

from .. import errors
from ..subtitle_document import (
    SubtitleDocumentError,
    compose_srt,
    normalize_cues,
)
from . import subtitle as subtitle_engine
from .base import Ctx, publish, unique_output
from .ffmpeg import EngineError
from .mix import render_plan
from .replicate import prepare
from ..media_fingerprint import verified_source_bindings, MediaFingerprintError

DURATION_TOLERANCE = 0.15
MAX_SOURCE_SECONDS = 900.0
_PRECUT_KEYS = {'source_fingerprint', 'binding', 'subtitle_cues', 'source_binding', 'subtitle_source_binding'}
_BINDING_KEYS = {'document_id', 'revision', 'asset_id', 'source_duration'}
_FINGERPRINT_KEYS = {'path', 'size_bytes', 'mtime_ns'}
_TASK_ID = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def _validation(message: str, detail: str = ''):
    raise EngineError(errors.E_VALIDATION, message, detail)


def _number(value, label: str, low: float, high: float) -> float:
    if type(value) not in (int, float):
        _validation(f'{label}必须为数值')
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        _validation(f'{label}无效')
    if not math.isfinite(number) or not low <= number <= high:
        _validation(f'{label}超出范围', f'{low} <= {number} <= {high}')
    return number


def _integer(value, label: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        _validation(f'{label}必须为 {low} 到 {high} 的整数')
    return value


def _request_parts(request: dict):
    if not isinstance(request, dict) or request.get('type') != 'precut_render':
        _validation('精剪任务类型无效')
    inputs = request.get('inputs')
    if not isinstance(inputs, dict):
        _validation('精剪任务缺少 inputs')
    asset_ids = inputs.get('asset_ids')
    if not isinstance(asset_ids, list) or len(asset_ids) != 1:
        _validation('精剪任务须指定唯一源素材')
    source_asset_id = asset_ids[0]
    if not isinstance(source_asset_id, str) or not source_asset_id.strip():
        _validation('精剪源素材编号无效')
    if (
        inputs.get('reference_asset_id') is not None
        and inputs.get('reference_asset_id') != source_asset_id
    ):
        _validation('参考素材必须与精剪源素材一致')

    shots = inputs.get('shot_mapping')
    if not isinstance(shots, list) or not shots:
        _validation('精剪任务缺少保留区间')
    shot_ids = set()
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            _validation('精剪保留区间格式无效', f'shot_mapping[{index}]')
        shot_id = shot.get('shot_id')
        if not isinstance(shot_id, str) or not shot_id:
            _validation('精剪保留区间缺少 shot_id', f'shot_mapping[{index}]')
        if shot_id in shot_ids:
            _validation('精剪保留区间 shot_id 重复', shot_id)
        shot_ids.add(shot_id)
        if shot.get('source_asset_id') != source_asset_id:
            _validation('精剪保留区间必须使用同一源素材', shot_id)

    options = request.get('options')
    if not isinstance(options, dict):
        _validation('精剪任务缺少 options')
    target_duration = _number(
        options.get('target_duration_seconds'),
        '剪后时长',
        1.0,
        MAX_SOURCE_SECONDS,
    )
    width = _integer(options.get('width'), '输出宽度', 256, 3840)
    height = _integer(options.get('height'), '输出高度', 256, 3840)
    if width % 2 or height % 2:
        _validation('输出宽高必须为偶数')
    fps = _integer(options.get('fps'), '输出帧率', 1, 60)
    if options.get('output_count', 1) != 1:
        _validation('精剪任务每次只输出一个视频')

    precut = request.get('precut')
    if not isinstance(precut, dict) or set(precut) != _PRECUT_KEYS:
        _validation('精剪确认信息格式无效')
    binding = precut.get('binding')
    if not isinstance(binding, dict) or set(binding) != _BINDING_KEYS:
        _validation('精剪字幕绑定格式无效')
    document_id = binding.get('document_id')
    if not isinstance(document_id, str) or not document_id.strip():
        _validation('精剪字幕文档编号无效')
    _integer(binding.get('revision'), '精剪字幕版本', 1, 2**53 - 1)
    if binding.get('asset_id') != source_asset_id:
        _validation('精剪字幕绑定与源素材不一致')
    source_duration = _number(
        binding.get('source_duration'),
        '精剪源素材时长',
        0.001,
        MAX_SOURCE_SECONDS,
    )
    if target_duration > source_duration + DURATION_TOLERANCE:
        _validation('剪后时长不能超过源素材时长')
    fingerprint = precut.get('source_fingerprint')
    if not isinstance(fingerprint, dict) or set(fingerprint) != _FINGERPRINT_KEYS:
        _validation('精剪源素材指纹格式无效')
    if (
        not isinstance(fingerprint.get('path'), str)
        or type(fingerprint.get('size_bytes')) is not int
        or fingerprint['size_bytes'] <= 0
        or type(fingerprint.get('mtime_ns')) is not int
        or fingerprint['mtime_ns'] < 0
    ):
        _validation('精剪源素材指纹值无效')
    try:
        cues = normalize_cues(precut.get('subtitle_cues'), target_duration)
    except SubtitleDocumentError as exc:
        _validation('精剪字幕候选无效', f'{exc.code}: {exc.message} {exc.detail}'.strip())
    output_dir = request.get('output_dir')
    if not isinstance(output_dir, str) or not output_dir.strip():
        _validation('精剪任务缺少输出目录')
    try:
        output_path = Path(output_dir).resolve()
    except (OSError, ValueError):
        _validation('精剪输出目录无效')
    return {
        'inputs': inputs,
        'source_asset_id': source_asset_id,
        'options': options,
        'target_duration': target_duration,
        'binding': {**binding, 'source_duration': source_duration},
        'fingerprint': dict(fingerprint),
        'source_binding': precut.get('source_binding'),
        'subtitle_source_binding': precut.get('subtitle_source_binding'),
        'cues': cues,
        'width': width,
        'height': height,
        'fps': fps,
        'output_dir': output_path,
    }


def _signature(path: Path) -> dict:
    try:
        stat = path.stat()
    except OSError:
        raise EngineError(
            'E_PRECUT_INPUT_CHANGED',
            '来源素材不可用，请重新确认精剪',
        ) from None
    return {
        'path': str(path.resolve()),
        'size_bytes': stat.st_size,
        'mtime_ns': stat.st_mtime_ns,
    }


def _same_path(left: str, right: str) -> bool:
    try:
        left_path = str(Path(left).resolve())
        right_path = str(Path(right).resolve())
    except (OSError, ValueError):
        return False
    return os.path.normcase(left_path) == os.path.normcase(right_path)


def _check_fingerprint(path: Path, expected: dict):
    actual = _signature(path)
    if (
        not _same_path(expected['path'], actual['path'])
        or expected['size_bytes'] != actual['size_bytes']
        or expected['mtime_ns'] != actual['mtime_ns']
    ):
        raise EngineError(
            'E_PRECUT_INPUT_CHANGED',
            '来源素材已变化，请重新确认精剪',
        )


def _source_bindings(parts):
    bindings = {'candidate': parts.get('source_binding')}
    if parts['cues'] or parts.get('subtitle_source_binding') is not None:
        bindings['subtitle'] = parts.get('subtitle_source_binding')
    return bindings


def _check_sources(source, parts):
    _check_fingerprint(source, parts['fingerprint'])
    try:
        with verified_source_bindings(source, _source_bindings(parts)):
            pass
    except MediaFingerprintError as exc:
        raise EngineError('E_PRECUT_INPUT_CHANGED', '来源证据已失效，请重新检测并核对字幕', exc.code) from exc


def _mapping_summary(plan: list[dict]) -> list[dict]:
    keeps = []
    timeline = 0.0
    for shot in plan:
        start = round(float(shot['start']), 3)
        duration = round(float(shot['duration']), 3)
        end = round(start + duration, 3)
        timeline_end = round(timeline + duration, 3)
        keeps.append({
            'shot_id': shot['shot_id'],
            'source_start_seconds': start,
            'source_end_seconds': end,
            'timeline_start_seconds': timeline,
            'timeline_end_seconds': timeline_end,
        })
        timeline = timeline_end
    return keeps


def _burn_subtitles(
    ctx: Ctx,
    source: Path,
    output: Path,
    cues: list[dict],
    duration: float,
    on_progress,
) -> None:
    ctx.runner.require()
    source_info = ctx.runner.verify_video(source)
    core = subtitle_engine._legacy_core()
    font, font_name = subtitle_engine._font(core)
    safe_cues = [
        {
            **cue,
            'text': subtitle_engine.literal_subtitle_text(cue['text']),
        }
        for cue in cues
    ]
    temporary_srt = output.parent / '精剪字幕.srt'
    raw_ass, styled_ass = output.parent / '精剪字幕_raw.ass', output.parent / '精剪字幕.ass'
    temporary_srt.write_text(
        compose_srt(safe_cues, duration),
        encoding='utf-8',
    )
    core.R.srt_to_ass(
        subtitle_engine._LegacyRunner(ctx.runner),
        temporary_srt,
        raw_ass,
    )
    core.R.style_ass(raw_ass, styled_ass, {
        'w': source_info.width,
        'h': source_info.height,
        'font': font_name,
        'size': max(16, round(source_info.width * 0.052)),
        'primary': 'FFFFFF',
        'outline': '000000',
        'bold': False,
        'italic': False,
        'marginv': max(18, round(source_info.height * 0.07)),
    })
    filter_value = (
        f'ass=filename={subtitle_engine._filter_path(styled_ass)}'
        f':fontsdir={subtitle_engine._filter_path(font.parent)}'
    )
    ctx.runner.run(
        [
            '-i', str(source),
            '-vf', filter_value,
            '-map', '0:v:0',
            '-map', '0:a?',
            '-c:v', 'libx264',
            '-preset', 'veryfast',
            '-crf', '20',
            '-c:a', 'copy',
            '-t', f'{duration:.3f}',
            '-movflags', '+faststart',
            str(output),
        ],
        duration=duration,
        timeout=1800,
        on_progress=on_progress,
        stage_note='烧录精剪字幕',
    )
    ctx.check_cancel()


def run_precut(ctx: Ctx, request: dict) -> dict:
    """Render confirmed keep ranges, burn mapped cues, and publish one video."""
    ctx.check_cancel()
    if not _TASK_ID.fullmatch(str(ctx.task_id)):
        _validation('精剪任务编号无效')
    parts = _request_parts(request)
    asset = ctx.assets.require(parts['source_asset_id'])
    source = Path(asset['path']).resolve()
    asset_duration = _number(asset.get('duration'), '素材时长', 0.001, MAX_SOURCE_SECONDS)
    if abs(asset_duration - parts['binding']['source_duration']) > 0.05:
        _validation('精剪绑定时长与当前素材不一致')
    _check_sources(source, parts)

    plan, _ = prepare(ctx, request)
    planned_duration = round(sum(float(item['duration']) for item in plan), 3)
    if abs(planned_duration - parts['target_duration']) > DURATION_TOLERANCE:
        raise EngineError(
            errors.E_VALIDATION,
            '保留区间总时长与剪后目标时长不一致',
            f'目标 {parts["target_duration"]:.3f}s，计划 {planned_duration:.3f}s',
        )
    keeps = _mapping_summary(plan)
    ctx.emit('preparing', 0.0, f'已确认 {len(plan)} 个保留区间')

    work = Path(ctx.work_dir).resolve() / ctx.task_id
    render_dir = work / 'precut'
    trim = render_dir / 'trim.mp4'
    trim_stats = render_plan(
        ctx,
        plan,
        parts['options'],
        render_dir,
        trim,
        on_progress=lambda fraction, message='': ctx.emit(
            'rendering',
            3.0 + 82.0 * fraction,
            message or '精剪保留区间渲染中',
        ),
        label='精剪：',
    )
    ctx.check_cancel()
    if abs(float(trim_stats['duration']) - parts['target_duration']) > DURATION_TOLERANCE:
        raise EngineError(
            errors.E_OUTPUT_INVALID,
            '精剪片段实际时长与目标不一致',
            f'目标 {parts["target_duration"]:.3f}s，实际 '
            f'{float(trim_stats["duration"]):.3f}s',
        )

    final = trim
    if parts['cues']:
        final = render_dir / 'final.mp4'
        ctx.emit('subtitles', 85.0, '准备烧录精剪字幕')

        def subtitle_progress(fraction: float):
            ctx.emit('subtitles', 85.0 + 11.0 * fraction, '烧录精剪字幕')

        _burn_subtitles(
            ctx,
            trim,
            final,
            parts['cues'],
            parts['target_duration'],
            subtitle_progress,
        )

    ctx.emit('verifying', 97.0, '校验精剪成片与源素材')
    ctx.check_cancel()
    final_info = ctx.runner.verify_video(final, min_duration=0.2)
    if abs(final_info.duration - parts['target_duration']) > DURATION_TOLERANCE:
        raise EngineError(
            errors.E_OUTPUT_INVALID,
            '精剪成片实际时长与目标不一致',
            f'目标 {parts["target_duration"]:.3f}s，实际 {final_info.duration:.3f}s',
        )
    if (final_info.width, final_info.height) != (parts['width'], parts['height']):
        raise EngineError(
            errors.E_OUTPUT_INVALID,
            '精剪成片分辨率与输出设置不一致',
        )
    if asset.get('has_audio') and not final_info.has_audio:
        raise EngineError(errors.E_OUTPUT_INVALID, '精剪成片缺少源音频')
    final_size = final.stat().st_size
    destination = unique_output(parts['output_dir'], '九日AI剪辑_精剪', 1)
    if destination.resolve() == source:
        raise EngineError(errors.E_OUTPUT_INVALID, '精剪输出路径与源素材冲突')

    ctx.emit('publishing', 99.0, '发布精剪成片')
    ctx.check_cancel()
    published = False
    try:
        with verified_source_bindings(source, _source_bindings(parts)):
            _check_fingerprint(source, parts['fingerprint'])
            publish(final, destination)
            published = True
    except MediaFingerprintError as exc:
        if published:
            destination.unlink(missing_ok=True)
        raise EngineError('E_PRECUT_INPUT_CHANGED', '发布期间来源已变化，请重新检测', exc.code) from exc
    ctx.emit('done', 100.0, '精剪任务完成')
    ctx.log(f'精剪生成成功: {destination}')
    return {
        'output_files': [str(destination)],
        'outputs': [{
            'path': str(destination),
            'name': destination.name,
            'duration': round(final_info.duration, 3),
            'width': final_info.width,
            'height': final_info.height,
            'fps': round(final_info.fps, 3),
            'size_bytes': final_size,
            'segments': trim_stats['segments'],
        }],
        'summary': {
            'precut_binding': dict(parts['binding']),
            'cue_count': len(parts['cues']),
            'keeps': keeps,
            'target_duration_seconds': round(parts['target_duration'], 3),
            'rendered_duration_seconds': round(final_info.duration, 3),
            'width': parts['width'],
            'height': parts['height'],
            'fps': parts['fps'],
        },
    }
