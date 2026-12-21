"""真实中文路径、libass 烧录与字幕导出检查。"""
import hashlib
import os
from pathlib import Path
import subprocess
import shutil
from types import SimpleNamespace

import pytest

from jiuri.engine.base import Ctx
from jiuri.engine.ffmpeg import Cancelled, EngineError, FFmpegRunner, find_tools
from jiuri.engine import subtitle
from jiuri.subtitle_document import parse_srt
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.media_fingerprint import create_source_binding


@pytest.fixture
def env(tmp_path, media):
    source = tmp_path / '来源.mp4'
    shutil.copy2(media['a'], source)
    runner = FFmpegRunner()
    db = Database(tmp_path / 'subtitle-engine.sqlite')
    assets = AssetStore(db, Settings(tmp_path / 'settings.json'))
    asset = assets.import_paths([str(source)])['assets'][0]
    stages = []
    ctx = Ctx(task_id='task_subtitle_test', runner=runner, assets=assets,
              emit=lambda *values: stages.append(values), log=lambda _: None,
              work_dir=tmp_path / '字幕 工作目录')
    request = {'type': 'subtitle_export', 'inputs': {'asset_ids': [asset['asset_id']]},
               'subtitle': {'format': 'srt', 'document': {
                   'document_id': 'sub-test', 'session_id': 'session-test', 'revision': 1,
                   'asset_id': asset['asset_id'], 'source_binding': create_source_binding(source), 'cues': [
                       {'cue_id': 'cue-1', 'start': 0, 'end': 2, 'text': '亲子共读一本书\n从今天开始。'},
                       {'cue_id': 'cue-2', 'start': 2, 'end': 3.5, 'text': '一起发现阅读的乐趣。'}]},
                   'input_fingerprint': subtitle._signature(source)},
               'output_dir': str(tmp_path / '字幕 输出 中文 空格')}
    try:
        yield SimpleNamespace(ctx=ctx, request=request, source=source, stages=stages)
    finally:
        db.close()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def replace_same_stat(path):
    before = path.stat()
    content = bytearray(path.read_bytes())
    content[-1] ^= 1
    path.write_bytes(content)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


@pytest.mark.parametrize('format_name', ['srt', 'video'])
def test_queue_same_stat_source_change_blocks_execution(env, format_name):
    env.request['subtitle']['format'] = format_name
    replace_same_stat(env.source)
    with pytest.raises(EngineError) as error:
        subtitle.run_subtitle(env.ctx, env.request)
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert not Path(env.request['output_dir']).exists()


@pytest.mark.parametrize('format_name', ['srt', 'video'])
def test_unbound_queued_task_is_blocked(env, format_name):
    env.request['subtitle']['format'] = format_name
    env.request['subtitle']['document'].pop('source_binding')
    with pytest.raises(EngineError) as error:
        subtitle.run_subtitle(env.ctx, env.request)
    assert error.value.code == 'E_MEDIA_SOURCE_UNVERIFIED'
    assert not Path(env.request['output_dir']).exists()


@pytest.mark.parametrize('stage', ['render', 'publish'])
def test_same_stat_change_before_success_cleans_output(env, monkeypatch, stage):
    if stage == 'render':
        original = subtitle.compose_srt

        def compose(*args, **kwargs):
            result = original(*args, **kwargs)
            replace_same_stat(env.source)
            return result

        monkeypatch.setattr(subtitle, 'compose_srt', compose)
    else:
        original = subtitle.shutil.copyfile

        def copy(*args, **kwargs):
            result = original(*args, **kwargs)
            replace_same_stat(env.source)
            return result

        monkeypatch.setattr(subtitle.shutil, 'copyfile', copy)
    with pytest.raises(EngineError) as error:
        subtitle.run_subtitle(env.ctx, env.request)
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    output_dir = Path(env.request['output_dir'])
    assert not output_dir.exists() or not list(output_dir.iterdir())
    assert not list(env.ctx.work_dir.iterdir())


def test_video_render_source_change_blocks_publish(env, monkeypatch):
    env.request['subtitle']['format'] = 'video'
    original = env.ctx.runner.verify_video
    changed = []

    def verify(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if Path(path) != env.source:
            replace_same_stat(env.source)
            changed.append(True)
        return result

    monkeypatch.setattr(env.ctx.runner, 'verify_video', verify)
    with pytest.raises(EngineError) as error:
        subtitle.run_subtitle(env.ctx, env.request)
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert changed == [True]
    assert not Path(env.request['output_dir']).exists()
    assert not list(env.ctx.work_dir.iterdir())


def test_srt_export_roundtrip_unique_output_and_original_unchanged(env):
    before = sha(env.source)
    first = subtitle.run_subtitle(env.ctx, env.request)
    second = subtitle.run_subtitle(env.ctx, env.request)
    assert first['output_files'] != second['output_files']
    text = Path(first['output_files'][0]).read_text(encoding='utf-8')
    cues = parse_srt(text, 4)
    assert cues[0]['text'] == '亲子共读一本书\n从今天开始。'
    assert first['summary']['cue_count'] == 2
    assert sha(env.source) == before
    assert env.stages[0][0] == 'subtitles'
    assert not list(env.ctx.work_dir.iterdir())


def _frame(ffmpeg, path, at=.5):
    process = subprocess.run([ffmpeg, '-v', 'error', '-ss', str(at), '-i', str(path),
                              '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                             capture_output=True, timeout=15,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert process.returncode == 0, process.stderr
    return process.stdout


def test_video_burns_chinese_with_libass_preserves_audio_and_decodes(env):
    before = sha(env.source)
    env.request['subtitle']['format'] = 'video'
    result = subtitle.run_subtitle(env.ctx, env.request)
    output = Path(result['output_files'][0])
    info = env.ctx.runner.verify_video(output)
    original = env.ctx.runner.probe(env.source)
    assert (info.width, info.height) == (original.width, original.height)
    assert info.has_audio == original.has_audio
    assert info.audio_codec == original.audio_codec
    assert abs(info.duration - original.duration) < .1
    env.ctx.runner.run(['-v', 'error', '-i', str(output), '-f', 'null', '-'], timeout=15)
    ffmpeg, _ = find_tools()
    source_frame, result_frame = _frame(ffmpeg, env.source), _frame(ffmpeg, output)
    assert len(source_frame) == len(result_frame)
    width, height = info.width, info.height
    bottom_offset = width * int(height * .65) * 3
    mean_difference = sum(abs(a - b) for a, b in zip(source_frame[bottom_offset:], result_frame[bottom_offset:])) / len(result_frame[bottom_offset:])
    assert mean_difference > 1
    assert sha(env.source) == before
    assert output.is_file() and output.stat().st_size > 1024
    progress = [value for _, value, _ in env.stages if value is not None]
    assert progress == sorted(progress)
    assert all(0 <= value <= 100 for value in progress)
    assert progress[-1] == 100
    assert any(value > 1 for value in progress)


def test_ass_controls_and_backslashes_are_literal_only_in_render_copy(env, monkeypatch):
    env.request['subtitle']['format'] = 'video'
    original = r'{\p1}m 0 0 l 200 200{\p0} 阅读\N文字'
    env.request['subtitle']['document']['cues'][0]['text'] = original
    captured = []
    core = subtitle._legacy_core()
    original_convert = core.R.srt_to_ass

    def inspect(runner, source, output):
        captured.append(Path(source).read_text(encoding='utf-8'))
        return original_convert(runner, source, output)

    monkeypatch.setattr(core.R, 'srt_to_ass', inspect)
    subtitle.run_subtitle(env.ctx, env.request)
    assert '{\\p1}' not in captured[0] and '\\N' not in captured[0]
    assert '｛＼p1｝' in captured[0]
    assert env.request['subtitle']['document']['cues'][0]['text'] == original


def test_font_missing_reports_specific_error_and_no_published_partial(env, monkeypatch):
    env.request['subtitle']['format'] = 'video'
    monkeypatch.setattr(subtitle._legacy_core(), 'font_file', lambda _: '')
    with pytest.raises(EngineError) as error:
        subtitle.run_subtitle(env.ctx, env.request)
    assert error.value.code == 'E_SUBTITLE_FONT'
    assert not Path(env.request['output_dir']).exists()
    assert not list(env.ctx.work_dir.iterdir())


def test_cancel_before_export_creates_no_file(env):
    env.ctx.runner.cancel_event.set()
    with pytest.raises(Cancelled):
        subtitle.run_subtitle(env.ctx, env.request)
    assert not Path(env.request['output_dir']).exists()


def test_fingerprint_or_document_asset_mismatch_is_rejected(env):
    env.request['subtitle']['input_fingerprint']['size_bytes'] += 1
    with pytest.raises(EngineError) as error:
        subtitle.run_subtitle(env.ctx, env.request)
    assert error.value.code == 'E_SUBTITLE_INPUT_CHANGED'
    env.request['subtitle'].pop('input_fingerprint')
    env.request['subtitle']['document']['asset_id'] = 'other-video'
    with pytest.raises(EngineError):
        subtitle.run_subtitle(env.ctx, env.request)
    assert not Path(env.request['output_dir']).exists()


def test_runner_failure_cleans_work_and_never_publishes(env, monkeypatch):
    env.request['subtitle']['format'] = 'video'

    def failure(*args, **kwargs):
        raise EngineError('E_ENGINE', '模拟转换失败')

    monkeypatch.setattr(env.ctx.runner, 'run', failure)
    with pytest.raises(EngineError):
        subtitle.run_subtitle(env.ctx, env.request)
    assert not Path(env.request['output_dir']).exists()
    assert not list(env.ctx.work_dir.iterdir())


def test_cancel_from_render_progress_cleans_partial_output(env):
    env.request['subtitle']['format'] = 'video'
    original_emit = env.ctx.emit

    def cancel_on_progress(stage, progress, message):
        original_emit(stage, progress, message)
        if message == '烧录字幕':
            env.ctx.runner.cancel_event.set()

    env.ctx.emit = cancel_on_progress
    with pytest.raises(Cancelled):
        subtitle.run_subtitle(env.ctx, env.request)
    assert not Path(env.request['output_dir']).exists()
    assert not list(env.ctx.work_dir.iterdir())


def test_task_id_cannot_escape_work_directory(env):
    env.ctx.task_id = '../outside'
    with pytest.raises(EngineError):
        subtitle.run_subtitle(env.ctx, env.request)
    assert not Path(env.request['output_dir']).exists()


def test_absolute_filter_paths_escape_windows_drive_and_filter_delimiters(tmp_path):
    value = subtitle._filter_path(tmp_path / "中文 目录,分号;方括号[1]'字幕.ass")
    assert value.startswith("'") and value.endswith("'")
    assert '\\,' in value and '\\;' in value and '\\[' in value and "\\'" in value


@pytest.mark.parametrize('with_resource_copy', [False, True])
def test_frozen_layout_prefers_executable_sibling_legacy_source(tmp_path, monkeypatch, with_resource_copy):
    original_source = subtitle.paths.resource('legacy', 'app', 'src', 'bch_core.py')
    app_root = tmp_path / 'app'
    sibling = app_root / 'legacy' / 'app' / 'src' / 'bch_core.py'
    sibling.parent.mkdir(parents=True)
    shutil.copyfile(original_source, sibling)
    internal = app_root / '_internal'
    resource_source = internal / 'legacy' / 'app' / 'src' / 'bch_core.py'
    if with_resource_copy:
        resource_source.parent.mkdir(parents=True)
        resource_source.write_text('raise RuntimeError("错误资源不应优先加载")', encoding='utf-8')
    monkeypatch.setattr(subtitle.paths, 'app_root', lambda: app_root)
    monkeypatch.setattr(subtitle.paths, 'resource', lambda *parts: internal.joinpath(*parts))
    subtitle._legacy_core.cache_clear()
    try:
        core = subtitle._legacy_core()
        assert Path(core.__file__) == sibling.resolve()
        assert callable(core.R.srt_to_ass) and callable(core.R.style_ass)
    finally:
        subtitle._legacy_core.cache_clear()


def test_resource_layout_fallback_remains_available(tmp_path, monkeypatch):
    original_source = subtitle.paths.resource('legacy', 'app', 'src', 'bch_core.py')
    app_root = tmp_path / 'empty-app'
    resources = tmp_path / 'resources'
    resource_source = resources / 'legacy' / 'app' / 'src' / 'bch_core.py'
    resource_source.parent.mkdir(parents=True)
    shutil.copyfile(original_source, resource_source)
    monkeypatch.setattr(subtitle.paths, 'app_root', lambda: app_root)
    monkeypatch.setattr(subtitle.paths, 'resource', lambda *parts: resources.joinpath(*parts))
    subtitle._legacy_core.cache_clear()
    try:
        assert Path(subtitle._legacy_core().__file__) == resource_source.resolve()
    finally:
        subtitle._legacy_core.cache_clear()
