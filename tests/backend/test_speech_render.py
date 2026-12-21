"""Real FFmpeg narration composition, timeline and publication checks."""
from copy import deepcopy
import hashlib
from pathlib import Path
import struct
import subprocess
from types import SimpleNamespace

import pytest

from jiuri.engine import speech
from jiuri.engine import subtitle as subtitle_engine
from jiuri.engine.base import Ctx
from jiuri.engine.ffmpeg import Cancelled, EngineError, FFmpegRunner
from jiuri.subtitle_document import parse_srt
from jiuri.validation import normalize_request
from tests.backend.conftest import make_clip


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def make_audio(runner, path, frequency, duration=1, fmt='mp3'):
    path.parent.mkdir(parents=True, exist_ok=True)
    runner.run(['-f', 'lavfi', '-i', f'sine=frequency={frequency}:sample_rate=48000',
                '-t', str(duration), '-c:a', 'libmp3lame' if fmt == 'mp3' else 'pcm_s16le',
                '-f', fmt, str(path)])
    return path


def make_codec_video(runner, path, codec, seconds=6, size='320x240', fps=6):
    path.parent.mkdir(parents=True, exist_ok=True)
    args = ['-v', 'error', '-f', 'lavfi', '-i', f'testsrc=size={size}:rate={fps}',
            '-t', str(seconds), '-an']
    if codec in ('vp8', 'h264'):
        args += ['-c:v', 'libvpx' if codec == 'vp8' else 'libx264']
        if codec == 'vp8':
            args += ['-b:v', '200k']
        else:
            args += ['-preset', 'ultrafast', '-pix_fmt', 'yuv420p']
    else:
        args += ['-c:v', 'ffv1']
    runner.run([*args, str(path)])
    return path


def make_render_request(runner, source, audio, output_dir, burn_subtitles, request_id):
    return {
        'schema_version': 1, 'type': 'speech_render', 'client_request_id': request_id,
        'inputs': {'asset_ids': ['asset_video']},
        'options': {'output_count': 1, 'target_duration_seconds': runner.probe(source).duration},
        'output_dir': str(output_dir),
        'speech': {
            'session_id': 'session_test', 'speech_id': 'speech_test', 'revision': 1,
            'segments': [{'segment_id': 'segment_one', 'order': 0, 'text': '完整画面与口播',
                'asset_id': 'speech_audio_one', 'path': str(audio),
                'fingerprint': sha(audio), 'duration_seconds': runner.probe(audio).duration}],
            'video_fingerprint': speech.file_fingerprint(source),
            'burn_subtitles': burn_subtitles,
        },
    }


def make_render_ctx(runner, source, work_dir, task_id):
    return Ctx(task_id=task_id, runner=runner,
        assets=SimpleNamespace(require=lambda _: {'path': str(source)}),
        emit=lambda *values: None, log=lambda _: None, work_dir=work_dir)


def assert_full_decode(runner, path):
    runner.run(['-v', 'error', '-xerror', '-i', str(path), '-f', 'null', '-'], timeout=120)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(speech.paths, 'temp_dir', lambda: tmp_path / 'private-temp')
    runner = FFmpegRunner()
    source = make_clip(tmp_path / '源 视频 中文 空格.mp4', seconds=4, size='320x256', fps=15)
    audios = [make_audio(runner, tmp_path / '配音 一.mp3', 660),
              make_audio(runner, tmp_path / '配音 二.mp3', 990, fmt='wav')]
    segments = [{'segment_id': '../literal-segment' if index == 0 else '段落二',
        'order': index, 'text': '第一句阅读：{\\p1}字面\\N文本' if index == 0 else '第二句\n亲子共读。',
        'asset_id': f'speech_audio_{index}', 'path': str(path), 'fingerprint': sha(path),
        'duration_seconds': runner.probe(path).duration} for index, path in enumerate(audios)]
    request = {'schema_version': 1, 'type': 'speech_render', 'client_request_id': 'test-speech',
        'inputs': {'asset_ids': ['asset_video']}, 'options': {'output_count': 1, 'target_duration_seconds': 4},
        'speech': {'session_id': 'session_test', 'speech_id': 'speech_test', 'revision': 1,
            'segments': segments, 'video_fingerprint': speech.file_fingerprint(source), 'burn_subtitles': False},
        'output_dir': str(tmp_path / '口播 输出 中文 空格')}
    stages = []
    ctx = Ctx(task_id='task_speech_render', runner=runner,
        assets=SimpleNamespace(require=lambda _: {'path': str(source), 'duration': 4}),
        emit=lambda *values: stages.append(values), log=lambda _: None, work_dir=tmp_path / 'work')
    return SimpleNamespace(ctx=ctx, request=request, source=source, audios=audios, stages=stages)


def decoded_audio(runner, source):
    process = subprocess.run([runner.ffmpeg, '-v', 'error', '-i', str(source),
        '-map', '0:a:0', '-ac', '1', '-ar', '48000', '-f', 's16le', '-'],
        capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert process.returncode == 0, process.stderr
    return struct.unpack('<' + 'h' * (len(process.stdout) // 2), process.stdout)


def frame(runner, source, at=.5):
    process = subprocess.run([runner.ffmpeg, '-v', 'error', '-ss', str(at), '-i', str(source),
        '-frames:v', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'],
        capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert process.returncode == 0, process.stderr
    return process.stdout


def test_decoded_timeline_ignores_mp3_padding_and_cache_rechecks_hash(env, monkeypatch):
    speech._SAMPLE_CACHE.clear()
    segments = env.request['speech']['segments']
    assert segments[0]['duration_seconds'] > 1
    first = speech.inspect_speech_segments(list(reversed(segments)), env.ctx.runner, work_dir=env.ctx.work_dir)
    assert first['total_samples'] == 96000
    assert [(item['start'], item['end'], item['sample_count']) for item in first['segments']] == [(0, 1, 48000), (1, 2, 48000)]
    monkeypatch.setattr(speech, '_decode_audio', lambda *args: pytest.fail('cached preparation decoded again'))
    second = speech.inspect_speech_segments(segments, env.ctx.runner, work_dir=env.ctx.work_dir)
    assert second == first
    env.audios[0].write_bytes(env.audios[0].read_bytes() + b'changed')
    with pytest.raises(EngineError) as error:
        speech.inspect_speech_segments(segments, env.ctx.runner, work_dir=env.ctx.work_dir)
    assert error.value.code == 'E_SPEECH_RENDER_INPUT_CHANGED'
    assert not list(env.ctx.work_dir.iterdir())


def test_fractional_sample_cues_share_exact_boundaries(env):
    for index, duration in enumerate((1.001, .733)):
        path = make_audio(env.ctx.runner, env.audios[index], 660 + index * 330, duration,
                          'mp3' if index == 0 else 'wav')
        env.request['speech']['segments'][index].update(fingerprint=sha(path),
            duration_seconds=env.ctx.runner.probe(path).duration)
    timeline = speech.inspect_speech_segments(env.request['speech']['segments'], env.ctx.runner)
    assert [item['sample_count'] for item in timeline['segments']] == [48048, 35184]
    assert timeline['total_samples'] == 83232
    assert timeline['segments'][0]['end'] == timeline['segments'][1]['start'] == 1.001
    result = speech.run_speech(env.ctx, env.request)
    cues = parse_srt(Path(result['output_files'][1]).read_text(encoding='utf-8'), 4)
    assert [(cue['start'], cue['end']) for cue in cues] == [(0, 1.001), (1.001, 1.734)]


@pytest.mark.parametrize('source_has_audio', [True, False])
def test_full_video_exact_cues_replaced_audio_and_silent_tail(env, source_has_audio):
    if not source_has_audio:
        make_clip(env.source, seconds=4, size='320x256', fps=15, audio=False)
        env.request['speech']['video_fingerprint'] = speech.file_fingerprint(env.source)
    before = [sha(path) for path in [env.source, *env.audios]]
    result = speech.run_speech(env.ctx, env.request)
    video, srt = map(Path, result['output_files'])
    assert [item['format'] for item in result['outputs']] == ['mp4', 'srt']
    assert video.parent == srt.parent == Path(env.request['output_dir'])
    assert video.stem == srt.stem
    info = speech.verify_speech_result(env.ctx.runner, result, 4)
    assert info.has_audio and abs(info.duration - 4) < .1
    assert (info.width, info.height) == (320, 256)
    assert frame(env.ctx.runner, env.source) == frame(env.ctx.runner, video)
    cues = parse_srt(srt.read_bytes().decode('utf-8'), 4)
    assert [(item['start'], item['end']) for item in cues] == [(0, 1), (1, 2)]
    assert [item['text'] for item in cues] == [item['text'] for item in env.request['speech']['segments']]
    samples = decoded_audio(env.ctx.runner, video)
    for start, expected_frequency in [(12000, 660), (60000, 990)]:
        window = samples[start:start + 12000]
        crossings = sum(left <= 0 < right for left, right in zip(window, window[1:]))
        assert abs(crossings * 4 - expected_frequency) < 12
    assert max(abs(sample) for sample in samples[120000:180000]) <= 2
    assert before == [sha(path) for path in [env.source, *env.audios]]
    assert result['summary']['audio_duration_seconds'] == 2
    assert not list(env.ctx.work_dir.iterdir())
    progress = [progress for _, progress, _ in env.stages]
    assert progress == sorted(progress)
    assert progress[-1] == 100


def test_burn_reuses_style_and_preserves_literal_exported_text(env, monkeypatch):
    env.request['speech']['burn_subtitles'] = True
    core = subtitle_engine._legacy_core()
    original = core.R.srt_to_ass
    captured = []

    def inspect(runner, source, output):
        captured.append(Path(source).read_text(encoding='utf-8'))
        return original(runner, source, output)

    monkeypatch.setattr(core.R, 'srt_to_ass', inspect)
    result = speech.run_speech(env.ctx, env.request)
    assert '｛＼p1｝' in captured[0] and '\\N' not in captured[0]
    text = Path(result['output_files'][1]).read_text(encoding='utf-8')
    assert '{\\p1}' in text and '\\N' in text
    source_frame = frame(env.ctx.runner, env.source)
    output_frame = frame(env.ctx.runner, result['output_files'][0])
    bottom = 320 * 160 * 3
    difference = sum(abs(a - b) for a, b in zip(source_frame[bottom:], output_frame[bottom:])) / len(output_frame[bottom:])
    assert difference > 1


def test_audio_longer_than_video_is_rejected_without_truncation(env):
    make_clip(env.source, seconds=1.5, size='320x256', fps=10)
    env.request['options']['target_duration_seconds'] = 1.5
    env.request['speech']['video_fingerprint'] = speech.file_fingerprint(env.source)
    with pytest.raises(EngineError) as error:
        speech.run_speech(env.ctx, env.request)
    assert error.value.code == 'E_SPEECH_RENDER_TOO_LONG'
    assert not Path(env.request['output_dir']).exists()
    assert not list(env.ctx.work_dir.iterdir())


def test_video_longer_than_900_seconds_is_kept_in_full(env):
    make_clip(env.source, seconds=901, size='32x32', fps=1, audio=False)
    env.request['speech']['video_fingerprint'] = speech.file_fingerprint(env.source)
    env.request['options']['target_duration_seconds'] = 901
    result = speech.run_speech(env.ctx, env.request)
    info = env.ctx.runner.verify_video(result['output_files'][0])
    assert info.duration == pytest.approx(901, abs=.1)
    assert result['summary']['video_duration_seconds'] == 901
    assert result['summary']['audio_duration_seconds'] == 2


@pytest.mark.parametrize('kind', ['video', 'audio', 'missing', 'no-audio'])
def test_changed_missing_and_non_audio_inputs_fail_before_publication(env, kind):
    if kind == 'video':
        env.source.write_bytes(env.source.read_bytes() + b'changed')
    elif kind == 'audio':
        env.audios[0].write_bytes(env.audios[0].read_bytes() + b'changed')
    elif kind == 'missing':
        env.audios[0].unlink()
    else:
        segment = env.request['speech']['segments'][0]
        segment['path'], segment['fingerprint'] = str(env.source), sha(env.source)
    with pytest.raises(EngineError):
        speech.run_speech(env.ctx, env.request)
    assert not Path(env.request['output_dir']).exists()


@pytest.mark.parametrize('when', ['before', 'decode', 'render', 'publish'])
def test_cancellation_cleans_work_and_both_outputs(env, monkeypatch, when):
    if when == 'before':
        env.ctx.runner.cancel_event.set()
    elif when == 'decode':
        original = speech._decode_audio

        def cancel_decode(*args):
            result = original(*args)
            env.ctx.runner.cancel_event.set()
            return result

        monkeypatch.setattr(speech, '_decode_audio', cancel_decode)
    elif when == 'render':
        env.ctx.emit = lambda stage, progress, message: env.ctx.runner.cancel_event.set() if stage == 'speech_rendering' else None
    else:
        original = speech.os.replace

        def cancel_publish(source, target):
            result = original(source, target)
            env.ctx.runner.cancel_event.set()
            return result

        monkeypatch.setattr(speech.os, 'replace', cancel_publish)
    with pytest.raises(Cancelled):
        speech.run_speech(env.ctx, env.request)
    assert not list(Path(env.request['output_dir']).glob('*'))
    assert not list(env.ctx.work_dir.glob('*'))


def test_source_mutation_after_render_blocks_publication(env, monkeypatch):
    original = env.ctx.runner.run

    def mutate(args, **kwargs):
        result = original(args, **kwargs)
        if kwargs.get('stage_note') == '制作口播成片':
            env.source.write_bytes(env.source.read_bytes() + b'changed')
        return result

    monkeypatch.setattr(env.ctx.runner, 'run', mutate)
    with pytest.raises(EngineError) as error:
        speech.run_speech(env.ctx, env.request)
    assert error.value.code == 'E_SPEECH_RENDER_INPUT_CHANGED'
    assert not Path(env.request['output_dir']).exists()


@pytest.mark.parametrize('mutation', ['extra', 'bool-revision', 'bad-fingerprint', 'string-duration', 'unknown-option', 'relative', 'duplicate', 'bool-schema', 'numeric-output', 'huge-duration'])
def test_strict_request_validation(env, mutation):
    request = deepcopy(env.request)
    segment = request['speech']['segments'][0]
    if mutation == 'extra':
        segment['untrusted'] = True
    elif mutation == 'bool-revision':
        request['speech']['revision'] = True
    elif mutation == 'bad-fingerprint':
        segment['fingerprint'] = 'not-sha256'
    elif mutation == 'string-duration':
        segment['duration_seconds'] = '1'
    elif mutation == 'unknown-option':
        request['options']['micro_zoom'] = True
    elif mutation == 'relative':
        segment['path'] = '../outside'
    elif mutation == 'duplicate':
        request['speech']['segments'][1]['order'] = segment['order']
    elif mutation == 'bool-schema':
        request['schema_version'] = True
    elif mutation == 'numeric-output':
        request['output_dir'] = 123
    else:
        request['options']['target_duration_seconds'] = 10**1000
    with pytest.raises(EngineError) as error:
        normalize_request(request)
    assert error.value.code == 'E_VALIDATION'


def test_task_manager_verifies_mp4_and_srt(env, tmp_path, monkeypatch):
    from jiuri.config import Settings
    from jiuri.db import Database
    from jiuri.tasks import manager as manager_module
    from jiuri.tasks.manager import TaskManager
    monkeypatch.setattr(manager_module, 'work_dir', lambda: env.ctx.work_dir)
    db = Database(tmp_path / 'tasks.sqlite')
    manager = TaskManager(db, Settings(tmp_path / 'settings.json'), env.ctx.assets)
    try:
        task, created = manager.create(normalize_request(env.request))
        assert created
        manager._run(manager._claim(task['task_id']))
        actual = manager.snapshot(task['task_id'])
        assert actual['state'] == 'succeeded', actual.get('error')
        assert actual['result']['verified'] is True
        assert len(actual['result']['output_files']) == 2
        result = actual['result']
        Path(result['output_files'][1]).write_bytes(b'broken srt')
        with pytest.raises(EngineError) as error:
            speech.verify_speech_result(env.ctx.runner, result, 4)
        assert error.value.code == 'E_OUTPUT_INVALID'
    finally:
        db.close()


def test_render_never_overwrites_and_keeps_source_hash(env):
    before = sha(env.source)
    first = speech.run_speech(env.ctx, env.request)
    hashes = [sha(path) for path in first['output_files']]
    second = speech.run_speech(env.ctx, env.request)
    assert set(first['output_files']).isdisjoint(second['output_files'])
    assert hashes == [sha(path) for path in first['output_files']]
    assert sha(env.source) == before


@pytest.mark.parametrize(('codec', 'suffix'), [('vp8', '.webm'), ('h264', '.mp4')])
def test_mp4_codec_policy_uses_copy_only_for_h264_and_hevc(tmp_path, monkeypatch, codec, suffix):
    runner = FFmpegRunner()
    source = make_codec_video(runner, tmp_path / ('源' + suffix), codec)
    audio = make_audio(runner, tmp_path / '口播音轨.wav', 660, fmt='wav')
    request = make_render_request(runner, source, audio, tmp_path / '输出', False, 'format-' + codec)
    ctx = make_render_ctx(runner, source, tmp_path / 'work', 'task_format_' + codec)
    render_commands = []
    original_run = runner.run

    def capture_render(args, **kwargs):
        if kwargs.get('stage_note') == '制作口播成片':
            render_commands.append([str(item) for item in args])
        return original_run(args, **kwargs)

    monkeypatch.setattr(runner, 'run', capture_render)
    result = speech.run_speech(ctx, request)
    command = render_commands[0]
    video_codec = command[command.index('-c:v') + 1]
    assert video_codec == ('copy' if codec == 'h264' else 'libx264')
    info = runner.verify_video(result['output_files'][0])
    assert info.video_codec == 'h264'
    assert (info.width, info.height) == (320, 240)
    assert info.duration == pytest.approx(6, abs=.1)
    assert_full_decode(runner, result['output_files'][0])


@pytest.mark.parametrize('burn_subtitles', [False, True])
def test_odd_dimensions_are_padded_and_subtitle_style_uses_final_size(
        tmp_path, monkeypatch, burn_subtitles):
    runner = FFmpegRunner()
    source = make_codec_video(runner, tmp_path / '奇数尺寸.mkv', 'ffv1', size='321x241')
    audio = make_audio(runner, tmp_path / '口播音轨.wav', 880, fmt='wav')
    request = make_render_request(
        runner, source, audio, tmp_path / '输出奇数', burn_subtitles, 'format-odd')
    ctx = make_render_ctx(runner, source, tmp_path / 'work', 'task_format_odd')
    rendered_styles = []
    if burn_subtitles:
        core = subtitle_engine._legacy_core()
        original_style = core.R.style_ass

        def capture_style(raw_ass, styled_ass, values):
            rendered_styles.append(deepcopy(values))
            return original_style(raw_ass, styled_ass, values)

        monkeypatch.setattr(core.R, 'style_ass', capture_style)
    result = speech.run_speech(ctx, request)
    info = runner.verify_video(result['output_files'][0])
    assert (info.width, info.height) == (322, 242)
    assert (result['outputs'][0]['width'], result['outputs'][0]['height']) == (322, 242)
    assert info.duration == pytest.approx(6, abs=.1)
    assert result['summary']['video_duration_seconds'] == pytest.approx(6, abs=.1)
    if burn_subtitles:
        assert (rendered_styles[0]['w'], rendered_styles[0]['h']) == (322, 242)
    assert_full_decode(runner, result['output_files'][0])
