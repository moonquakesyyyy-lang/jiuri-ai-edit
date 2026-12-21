"""字幕文档导出与复用原引擎样式的字幕烧录。"""
from __future__ import annotations

from functools import lru_cache
import importlib.util
import math
import os
from pathlib import Path
import re
import shutil
import uuid

from .. import errors, paths
from ..subtitle_document import compose_srt, normalize_cues
from ..media_fingerprint import MediaFingerprintError, validate_source_binding
from .ffmpeg import EngineError


@lru_cache(maxsize=1)
def _legacy_core():
    roots = [paths.app_root() / 'legacy' / 'app' / 'src',
             paths.resource('legacy', 'app', 'src')]
    source = None
    for root in roots:
        candidate = root / 'bch_core.py'
        if candidate.is_file():
            resolved = candidate.resolve()
            if resolved.is_relative_to(root.resolve()):
                source = resolved
                break
    if source is None:
        raise EngineError('E_SUBTITLE_RUNTIME', '缺少字幕样式组件')
    spec = importlib.util.spec_from_file_location('_jiuri_subtitle_bch_core', source)
    if spec is None or spec.loader is None:
        raise EngineError('E_SUBTITLE_RUNTIME', '无法加载字幕样式组件')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def literal_subtitle_text(text: str) -> str:
    return text.replace('\\', '＼').replace('{', '｛').replace('}', '｝')


def _filter_path(path: Path) -> str:
    value = str(path.resolve()).replace('\\', '/')
    for char in (':', "'", ',', ';', '[', ']'):
        value = value.replace(char, '\\' + char)
    return "'" + value + "'"


def _font(core) -> tuple[Path, str]:
    supported = {'msyh.ttc': 'Microsoft YaHei', 'msyhbd.ttc': 'Microsoft YaHei',
                 'simhei.ttf': 'SimHei', 'simsun.ttc': 'SimSun', 'simkai.ttf': 'KaiTi'}
    for name in ('Microsoft YaHei', 'SimHei', 'SimSun', 'KaiTi'):
        candidate = core.font_file(name)
        if not candidate:
            continue
        file = Path(candidate)
        if file.is_file() and file.name.lower() in supported:
            return file.resolve(), supported[file.name.lower()]
    raise EngineError('E_SUBTITLE_FONT', '未找到可用中文字体，请安装微软雅黑、黑体或宋体')


def _signature(path: Path) -> dict:
    stat = path.stat()
    return {'path': str(path.resolve()), 'size_bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns}


def _check_fingerprint(path: Path, expected: dict | None):
    if expected is None:
        return
    if not isinstance(expected, dict) or set(expected) != {'path', 'size_bytes', 'mtime_ns'}:
        raise EngineError('E_SUBTITLE_INPUT', '素材指纹格式无效，请重新准备字幕导出')
    actual = _signature(path)
    if (type(expected['size_bytes']) is not int or type(expected['mtime_ns']) is not int
            or not isinstance(expected['path'], str)
            or os.path.normcase(str(Path(expected['path']).resolve())) != os.path.normcase(actual['path'])
            or expected['size_bytes'] != actual['size_bytes'] or expected['mtime_ns'] != actual['mtime_ns']):
        raise EngineError('E_SUBTITLE_INPUT_CHANGED', '来源素材已变化，请重新准备字幕导出')


class _LegacyRunner:
    def __init__(self, runner):
        self.runner = runner
        self.ffmpeg = runner.ffmpeg

    def run_ok(self, cmd, timeout=None):
        return self.runner.run(cmd[1:], timeout=timeout, stage_note='转换字幕样式')


def _check_source_binding(source, binding):
    try:
        return validate_source_binding(binding, source)
    except MediaFingerprintError as error:
        raise EngineError(error.code, error.message) from None


def run_subtitle(ctx, request: dict) -> dict:
    ctx.check_cancel()
    if request.get('type') != 'subtitle_export':
        raise EngineError(errors.E_VALIDATION, '字幕任务类型无效')
    ids = (request.get('inputs') or {}).get('asset_ids')
    subtitle = request.get('subtitle') or {}
    document = subtitle.get('document')
    format_name = subtitle.get('format')
    if (not isinstance(ids, list) or len(ids) != 1 or not isinstance(document, dict)
            or document.get('asset_id') != ids[0] or format_name not in ('srt', 'video')):
        raise EngineError(errors.E_VALIDATION, '字幕任务须绑定同一来源素材及有效字幕文档')
    asset = ctx.assets.require(ids[0])
    source = Path(asset['path']).resolve()
    signature = _signature(source)
    _check_fingerprint(source, subtitle.get('input_fingerprint'))
    binding = _check_source_binding(source, document.get('source_binding'))
    duration = asset.get('duration')
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise EngineError(errors.E_VALIDATION, '来源素材时长无效')
    cues = normalize_cues(document.get('cues'), duration)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', str(ctx.task_id)):
        raise EngineError(errors.E_VALIDATION, '字幕任务编号无效')
    output_dir = Path(request['output_dir']).resolve()
    work = Path(ctx.work_dir).resolve() / ('subtitle_' + ctx.task_id + '_' + uuid.uuid4().hex[:8])
    work.mkdir(parents=True, exist_ok=False)
    extension = '.srt' if format_name == 'srt' else '.mp4'
    output = output_dir / ('九日AI剪辑_字幕_' + uuid.uuid4().hex + extension)
    reserved = False
    published = False
    last_progress = 0.0

    def render_progress(fraction):
        nonlocal last_progress
        last_progress = max(last_progress, min(100.0, max(0.0, fraction * 100.0)))
        ctx.stage('subtitles', last_progress, '烧录字幕')

    try:
        ctx.stage('subtitles', 0.0, '整理字幕文档')
        partial = work / ('字幕成品' + extension)
        if format_name == 'srt':
            partial.write_text(compose_srt(cues, duration), encoding='utf-8')
            output_info = None
        else:
            ctx.runner.require()
            original_info = ctx.runner.verify_video(source)
            if abs(original_info.duration - duration) > max(.1, duration * .01):
                raise EngineError('E_SUBTITLE_INPUT_CHANGED', '来源素材时长已变化，请重新核对字幕')
            core = _legacy_core()
            font, font_name = _font(core)
            safe_cues = [{**cue, 'text': literal_subtitle_text(cue['text'])} for cue in cues]
            if not safe_cues:
                raise EngineError(errors.E_VALIDATION, '烧录字幕需要至少一条字幕')
            temporary_srt = work / '显示字幕.srt'
            raw_ass, styled_ass = work / '转换字幕.ass', work / '样式字幕.ass'
            temporary_srt.write_text(compose_srt(safe_cues, duration), encoding='utf-8')
            core.R.srt_to_ass(_LegacyRunner(ctx.runner), temporary_srt, raw_ass)
            size = max(16, round(original_info.width * .052))
            core.R.style_ass(raw_ass, styled_ass, {
                'w': original_info.width, 'h': original_info.height, 'font': font_name,
                'size': size, 'primary': 'FFFFFF', 'outline': '000000', 'bold': False,
                'italic': False, 'marginv': max(18, round(original_info.height * .07)),
            })
            vf = f'ass=filename={_filter_path(styled_ass)}:fontsdir={_filter_path(font.parent)}'
            ctx.runner.run(['-i', str(source), '-vf', vf, '-map', '0:v:0', '-map', '0:a?',
                            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
                            '-c:a', 'copy', '-movflags', '+faststart', str(partial)],
                           duration=duration, timeout=1800,
                           on_progress=render_progress,
                           stage_note='烧录字幕')
            ctx.check_cancel()
            output_info = ctx.runner.verify_video(partial)
        _check_fingerprint(source, signature)
        _check_source_binding(source, binding)
        ctx.check_cancel()
        output_dir.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
        reserved = True
        shutil.copyfile(partial, output)
        ctx.check_cancel()
        _check_source_binding(source, binding)
        ctx.stage('subtitles', 100.0, '字幕导出完成')
        published = True
        detail = {'path': str(output), 'name': output.name, 'size_bytes': output.stat().st_size,
                  'format': format_name}
        if output_info:
            detail.update(duration=output_info.duration, width=output_info.width, height=output_info.height)
        return {'output_files': [str(output)], 'outputs': [detail],
                'summary': {'format': format_name, 'asset_id': ids[0],
                            'document_id': document.get('document_id'), 'revision': document.get('revision'),
                            'cue_count': len(cues)}}
    finally:
        if reserved and not published:
            output.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
