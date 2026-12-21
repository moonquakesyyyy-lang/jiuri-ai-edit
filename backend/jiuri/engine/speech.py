"""Compose adopted speech audio and coarse subtitles over a complete video."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import uuid

from .. import errors, paths
from ..subtitle_document import SubtitleDocumentError, compose_srt, parse_srt
from . import subtitle as subtitle_engine
from .base import Ctx
from .ffmpeg import EngineError, FFmpegRunner

SAMPLE_RATE = 48000
MAX_SPEECH_SECONDS = 900
MAX_AUDIO_BYTES = 100 * 1024 * 1024
MP4_COPY_VIDEO_CODECS = frozenset(('h264', 'hevc'))
_SAMPLE_CACHE: OrderedDict[tuple[str, int], int] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _input_error(message, changed=False):
    raise EngineError('E_SPEECH_RENDER_INPUT_CHANGED' if changed else 'E_SPEECH_RENDER_INPUT', message)


def _safe_file(value) -> Path:
    path = Path(value)
    if str(value).startswith(('\\\\', '//')) or not path.is_absolute():
        _input_error('口播媒体路径须为绝对路径')
    try:
        for part in (path, *path.parents):
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                _input_error('口播媒体路径不能包含链接或 Junction')
        if not path.is_file():
            _input_error('口播媒体文件不可用')
    except OSError:
        _input_error('口播媒体文件不可用')
    return path.resolve()


def file_fingerprint(path, runner=None) -> dict:
    source = _safe_file(path)
    before = source.stat()
    digest = hashlib.sha256()
    with source.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            if runner:
                runner.check_cancel()
            digest.update(chunk)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        _input_error('口播媒体在核验时发生变化', True)
    return {'path': str(source), 'size_bytes': before.st_size,
            'mtime_ns': before.st_mtime_ns, 'sha256': digest.hexdigest()}


def _check_video(path, expected, runner):
    actual = file_fingerprint(path, runner)
    if (os.path.normcase(actual['path']) != os.path.normcase(str(Path(expected['path']).resolve()))
            or any(actual[key] != expected[key] for key in ('size_bytes', 'mtime_ns', 'sha256'))):
        _input_error('来源视频已变化，请重新准备口播成片', True)
    return actual


def _check_audio(segment, runner):
    path = _safe_file(segment['path'])
    if not 0 < path.stat().st_size <= MAX_AUDIO_BYTES:
        _input_error('口播音轨须为 100 MiB 以内的有效文件')
    actual = file_fingerprint(path, runner)
    if actual['sha256'] != segment['fingerprint']:
        _input_error('已采纳音轨发生变化，请重新准备口播成片', True)
    return path, actual


def _decode_audio(runner, source, output):
    info = runner.probe(source)
    if not info.readable or not info.has_audio or info.has_video:
        _input_error('已采纳文件缺少独立音轨')
    runner.run(['-v', 'error', '-xerror', '-i', str(source), '-map', '0:a:0', '-vn',
                '-ac', '1', '-ar', str(SAMPLE_RATE), '-c:a', 'pcm_s16le',
                '-t', f'{MAX_SPEECH_SECONDS + 1 / SAMPLE_RATE:.8f}',
                '-f', 's16le', str(output)], timeout=180,
               stage_note='核验口播采样时长')
    runner.check_cancel()
    size = output.stat().st_size
    samples = size // 2
    if size % 2 or samples < 48 or samples > MAX_SPEECH_SECONDS * SAMPLE_RATE:
        _input_error('口播音轨解码时长须为 1 毫秒到 900 秒')
    return samples


def inspect_speech_segments(segments, runner=None, *, work_dir=None) -> dict:
    """Measure decoded sample counts; repeated preparation reuses content-keyed counts."""
    runner = runner or FFmpegRunner()
    runner.require()
    runner.check_cancel()
    from ..validation import normalize_speech_payload
    placeholder = {'path': str(Path.cwd() / 'speech-video.mp4'), 'size_bytes': 1,
                   'mtime_ns': 0, 'sha256': '0' * 64}
    normalized = normalize_speech_payload({'session_id': 'measure', 'speech_id': 'measure',
        'revision': 1, 'segments': segments, 'video_fingerprint': placeholder, 'burn_subtitles': False})['segments']
    root = Path(work_dir) if work_dir else paths.temp_dir()
    root.mkdir(parents=True, exist_ok=True)
    measured, total = [], 0
    with tempfile.TemporaryDirectory(prefix='speech_measure_', dir=root) as temporary:
        for index, segment in enumerate(normalized):
            runner.check_cancel()
            source, before = _check_audio(segment, runner)
            key = (before['sha256'], SAMPLE_RATE)
            with _CACHE_LOCK:
                count = _SAMPLE_CACHE.get(key)
                if count is not None:
                    _SAMPLE_CACHE.move_to_end(key)
            if count is None:
                count = _decode_audio(runner, source, Path(temporary) / f'{index:04d}.pcm')
                if file_fingerprint(source, runner) != before:
                    _input_error('音轨在解码时发生变化', True)
                with _CACHE_LOCK:
                    _SAMPLE_CACHE[key] = count
                    while len(_SAMPLE_CACHE) > 512:
                        _SAMPLE_CACHE.popitem(last=False)
            end = total + count
            if end > MAX_SPEECH_SECONDS * SAMPLE_RATE:
                _input_error('口播音轨总时长不能超过 900 秒')
            measured.append({key: segment[key] for key in ('segment_id', 'order', 'text', 'asset_id', 'fingerprint')}
                            | {'sample_count': count, 'duration_seconds': count / SAMPLE_RATE,
                               'start': total / SAMPLE_RATE, 'end': end / SAMPLE_RATE})
            total = end
    digest = hashlib.sha256(json.dumps(measured, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode('utf-8')).hexdigest()
    return {'sample_rate': SAMPLE_RATE, 'total_samples': total,
            'total_duration_seconds': total / SAMPLE_RATE, 'segments': measured,
            'digest': digest, 'timeline_digest': digest}


def _subtitle_filter(ctx, work, cues, duration, width, height):
    core = subtitle_engine._legacy_core()
    font, font_name = subtitle_engine._font(core)
    safe_cues = [{**cue, 'text': subtitle_engine.literal_subtitle_text(cue['text'])} for cue in cues]
    source, raw_ass, styled_ass = work / 'display.srt', work / 'raw.ass', work / 'styled.ass'
    source.write_bytes(compose_srt(safe_cues, duration).encode('utf-8'))
    core.R.srt_to_ass(subtitle_engine._LegacyRunner(ctx.runner), source, raw_ass)
    core.R.style_ass(raw_ass, styled_ass, {'w': width, 'h': height,
        'font': font_name, 'size': max(16, round(width * .052)),
        'primary': 'FFFFFF', 'outline': '000000', 'bold': False, 'italic': False,
        'marginv': max(18, round(height * .07))})
    return f'ass=filename={subtitle_engine._filter_path(styled_ass)}:fontsdir={subtitle_engine._filter_path(font.parent)}'


def verify_speech_result(runner, result, duration):
    files = result.get('output_files') or []
    if len(files) != 2 or [Path(item).suffix.lower() for item in files] != ['.mp4', '.srt']:
        raise EngineError(errors.E_OUTPUT_INVALID, '口播成片须同时返回 MP4 与 SRT')
    info = runner.verify_video(files[0], min_duration=.001)
    if (not info.has_audio or abs(info.duration - duration) > max(.15, 1 / max(info.fps, 1))):
        raise EngineError(errors.E_OUTPUT_INVALID, '口播成片音轨或完整视频时长无效')
    try:
        cues = parse_srt(Path(files[1]).read_bytes().decode('utf-8'), duration)
    except (OSError, UnicodeError, SubtitleDocumentError):
        raise EngineError(errors.E_OUTPUT_INVALID, '口播 SRT 内容或编码无效') from None
    expected = result.get('summary', {}).get('cue_count')
    if not cues or (expected is not None and len(cues) != expected):
        raise EngineError(errors.E_OUTPUT_INVALID, '口播 SRT 分段数量无效')
    return info


def run_speech(ctx: Ctx, request: dict) -> dict:
    ctx.check_cancel()
    from ..validation import normalize_request
    request = normalize_request(request)
    if request['type'] != 'speech_render' or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', str(ctx.task_id)):
        raise EngineError(errors.E_VALIDATION, '口播成片任务无效')
    speech = request['speech']
    asset = ctx.assets.require(request['inputs']['asset_ids'][0])
    source = _safe_file(asset['path'])
    _check_video(source, speech['video_fingerprint'], ctx.runner)
    video_info = ctx.runner.verify_video(source, min_duration=.001)
    duration = video_info.duration
    if not math.isfinite(duration) or duration <= 0:
        _input_error('来源视频时长无效')
    expected_duration = request['options'].get('target_duration_seconds', duration)
    if abs(expected_duration - duration) > .05:
        _input_error('来源视频时长与确认不一致', True)
    work_root = Path(ctx.work_dir).resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    work = work_root / ('speech_' + ctx.task_id + '_' + uuid.uuid4().hex[:8])
    work.mkdir(exist_ok=False)
    published, reserved = False, []
    try:
        ctx.stage('speech_preparing', 0, '核验视频与已采纳音轨')
        timeline = inspect_speech_segments(speech['segments'], ctx.runner, work_dir=work)
        if timeline['total_samples'] > round(duration * SAMPLE_RATE):
            raise EngineError('E_SPEECH_RENDER_TOO_LONG', '配音长于视频，请选择更长视频或调整文稿')
        cues = [{'cue_id': item['segment_id'], 'start': item['start'], 'end': item['end'],
                 'text': item['text']} for item in timeline['segments']]
        partial_srt = work / 'result.srt'
        partial_srt.write_bytes(compose_srt(cues, duration).encode('utf-8'))
        combined = work / 'narration.pcm'
        with combined.open('xb') as destination:
            for index, (segment, measured) in enumerate(zip(speech['segments'], timeline['segments'])):
                source_audio, before = _check_audio(segment, ctx.runner)
                decoded = work / f'{index:04d}.pcm'
                samples = _decode_audio(ctx.runner, source_audio, decoded)
                if samples != measured['sample_count'] or file_fingerprint(source_audio, ctx.runner) != before:
                    _input_error('音轨与已确认采样时间线不一致', True)
                with decoded.open('rb') as chunk_stream:
                    while chunk := chunk_stream.read(1024 * 1024):
                        ctx.check_cancel()
                        destination.write(chunk)
                decoded.unlink()
                ctx.stage('speech_audio', 20 * (index + 1) / len(cues), '整理分段旁白')
        partial_video = work / 'result.mp4'
        args = ['-v', 'error', '-xerror', '-i', str(source), '-f', 's16le', '-ar', str(SAMPLE_RATE),
                '-ac', '1', '-i', str(combined), '-map', '0:v:0', '-map', '1:a:0']
        render_width = video_info.width + video_info.width % 2
        render_height = video_info.height + video_info.height % 2
        video_filters = []
        if (render_width, render_height) != (video_info.width, video_info.height):
            video_filters.append(f'pad={render_width}:{render_height}:0:0')
        if speech['burn_subtitles']:
            video_filters.append(_subtitle_filter(ctx, work, cues, duration, render_width, render_height))
        if video_filters:
            args += ['-vf', ','.join(video_filters)]
        needs_transcode = (speech['burn_subtitles']
                           or str(video_info.video_codec or '').lower() not in MP4_COPY_VIDEO_CODECS
                           or (render_width, render_height) != (video_info.width, video_info.height))
        if needs_transcode:
            args += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p']
        else:
            args += ['-c:v', 'copy']
        args += ['-af', 'apad', '-c:a', 'aac', '-b:a', '192k', '-ar', str(SAMPLE_RATE),
                 '-t', f'{duration:.9f}', '-movflags', '+faststart', str(partial_video)]
        last_progress = 20.0

        def progress(fraction):
            nonlocal last_progress
            last_progress = max(last_progress, min(95.0, 20 + 75 * fraction))
            ctx.stage('speech_rendering', last_progress, '制作口播成片')

        ctx.runner.run(args, duration=duration, timeout=max(180, duration * 12 + 60),
                       on_progress=progress, stage_note='制作口播成片')
        result = {'output_files': [str(partial_video), str(partial_srt)],
                  'summary': {'cue_count': len(cues), 'audio_duration_seconds': timeline['total_duration_seconds'],
                      'video_duration_seconds': duration, 'timeline_digest': timeline['digest'],
                      'sample_rate': SAMPLE_RATE, 'total_samples': timeline['total_samples'],
                      'speech_id': speech['speech_id'], 'revision': speech['revision'],
                      'burn_subtitles': speech['burn_subtitles']}}
        info = verify_speech_result(ctx.runner, result, duration)
        ctx.runner.run(['-v', 'error', '-xerror', '-i', str(partial_video), '-f', 'null', '-'],
                       timeout=max(180, duration * 4 + 60), stage_note='完整解码口播成片')
        _check_video(source, speech['video_fingerprint'], ctx.runner)
        for segment in speech['segments']:
            _check_audio(segment, ctx.runner)
        ctx.check_cancel()
        output_dir = Path(request['output_dir']).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        basename = '九日AI剪辑_口播_' + uuid.uuid4().hex
        outputs = [output_dir / (basename + extension) for extension in ('.mp4', '.srt')]
        for output in outputs:
            descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
            reserved.append(output)
        for index, (partial, output) in enumerate(zip((partial_video, partial_srt), outputs)):
            ctx.check_cancel()
            if partial.drive == output.drive:
                os.replace(partial, output)
            else:
                staged = output_dir / ('.speech_' + uuid.uuid4().hex + str(index) + '.tmp')
                try:
                    with staged.open('xb') as destination, partial.open('rb') as origin:
                        while chunk := origin.read(1024 * 1024):
                            ctx.check_cancel()
                            destination.write(chunk)
                    ctx.check_cancel()
                    os.replace(staged, output)
                finally:
                    staged.unlink(missing_ok=True)
        ctx.check_cancel()
        result['output_files'] = [str(output) for output in outputs]
        result['outputs'] = [{'path': str(output), 'name': output.name, 'format': output.suffix[1:],
            'role': 'video' if index == 0 else 'subtitle', 'bytes': output.stat().st_size,
            'size_bytes': output.stat().st_size, 'duration': duration if index == 0 else timeline['total_duration_seconds'],
            **({'width': info.width, 'height': info.height} if index == 0 else {})}
            for index, output in enumerate(outputs)]
        ctx.stage('speech_rendering', 100, '口播成片与字幕已完成')
        published = True
        return result
    finally:
        if not published:
            for output in reserved:
                output.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
