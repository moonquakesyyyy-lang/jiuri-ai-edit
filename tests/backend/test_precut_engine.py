"""真实精剪渲染、字幕烧录、指纹与取消测试。"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.engine import precut
from jiuri.engine import subtitle as subtitle_engine
from jiuri.engine.base import Ctx
from jiuri.engine.ffmpeg import Cancelled, EngineError, FFmpegRunner, find_tools
from jiuri.validation import normalize_options
from jiuri.media_fingerprint import create_source_binding
from tests.backend.conftest import ROOT, make_clip


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def mapping(asset_id: str) -> list[dict]:
    ranges = [(0.0, 1.6), (1.6, 3.2), (3.2, 4.8)]
    return [
        {
            'shot_id': f'keep-{index + 1}',
            'reference_start_seconds': start,
            'reference_end_seconds': end,
            'source_asset_id': asset_id,
            'source_start_seconds': start,
            'source_end_seconds': end,
        }
        for index, (start, end) in enumerate(ranges)
    ]


def cues() -> list[dict]:
    return [
        {'cue_id': 'cue-1', 'start': 0.2, 'end': 1.4, 'text': '第一句字幕'},
        {'cue_id': 'cue-2', 'start': 1.8, 'end': 3.0, 'text': '中间字幕\n保留换行'},
        {'cue_id': 'cue-3', 'start': 3.4, 'end': 4.5, 'text': '最后一句字幕'},
    ]


@pytest.fixture
def env(tmp_path):
    render_root = ROOT / '.pytest-media' / 'precut-engine' / uuid.uuid4().hex
    source_root = render_root / '源 素材 中文 空格'
    source = make_clip(
        source_root / '原片 4.8秒.mp4',
        seconds=4.8,
        size='320x256',
        audio=True,
        fps=15,
    )
    db = Database(tmp_path / 'precut-engine.sqlite')
    assets = AssetStore(db, Settings(tmp_path / 'settings.json'))
    asset = assets.import_paths([str(source)])['assets'][0]
    stages = []
    runner = FFmpegRunner()
    ctx = Ctx(
        task_id='task_precut_engine',
        runner=runner,
        assets=assets,
        emit=lambda *values: stages.append(values),
        log=lambda _: None,
        work_dir=render_root / '工作 目录 中文 空格',
    )
    options = normalize_options({
        'width': 320,
        'height': 256,
        'fps': 15,
        'target_duration_seconds': 4.8,
    })
    request = {
        'type': 'precut_render',
        'inputs': {
            'asset_ids': [asset['asset_id']],
            'reference_asset_id': asset['asset_id'],
            'shot_mapping': mapping(asset['asset_id']),
        },
        'options': options,
        'output_dir': str(render_root / '精剪 输出 中文 空格'),
        'precut': {
            'source_fingerprint': precut._signature(source),
            'source_binding': create_source_binding(source),
            'subtitle_source_binding': create_source_binding(source),
            'binding': {
                'document_id': 'subtitle-doc-1',
                'revision': 2,
                'asset_id': asset['asset_id'],
                'source_duration': 4.8,
            },
            'subtitle_cues': cues(),
        },
    }
    try:
        yield SimpleNamespace(
            ctx=ctx,
            request=request,
            source=source,
            output_dir=Path(request['output_dir']),
            stages=stages,
        )
    finally:
        db.close()
        shutil.rmtree(render_root, ignore_errors=True)


def _frame(ffmpeg: str, path: Path, at: float = 0.5) -> bytes:
    process = subprocess.run(
        [
            ffmpeg,
            '-v', 'error',
            '-ss', str(at),
            '-i', str(path),
            '-frames:v', '1',
            '-f', 'rawvideo',
            '-pix_fmt', 'rgb24',
            '-',
        ],
        capture_output=True,
        timeout=20,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    assert process.returncode == 0, process.stderr
    return process.stdout


def test_three_keep_ranges_burn_subtitles_keep_audio_and_publish_once(env, monkeypatch):
    before = sha(env.source)
    request_before = deepcopy(env.request)
    captured_srt = []
    core = subtitle_engine._legacy_core()
    original_convert = core.R.srt_to_ass

    def inspect_srt(runner, source, output):
        captured_srt.append(Path(source).read_text(encoding='utf-8'))
        return original_convert(runner, source, output)

    monkeypatch.setattr(core.R, 'srt_to_ass', inspect_srt)
    result = precut.run_precut(env.ctx, env.request)

    output = Path(result['output_files'][0])
    info = env.ctx.runner.verify_video(output)
    assert output.is_file() and output.parent == env.output_dir
    assert output.resolve() != env.source.resolve()
    assert abs(info.duration - 4.8) <= .15
    assert (info.width, info.height) == (320, 256)
    assert info.has_audio
    assert sha(env.source) == before
    assert env.request == request_before
    assert len(list(env.output_dir.iterdir())) == 1
    assert captured_srt and all(text['text'] in captured_srt[0] for text in cues())
    progress = [value for _, value, _ in env.stages if value is not None]
    assert progress == sorted(progress)
    assert all(0 <= value <= 100 for value in progress)
    assert progress[-1] == 100
    assert result['summary']['precut_binding'] == request_before['precut']['binding']
    assert result['summary']['cue_count'] == 3
    assert len(result['summary']['keeps']) == 3
    assert result['outputs'][0]['segments'] == 3

    ffmpeg, _ = find_tools()
    source_frame = _frame(ffmpeg, env.source)
    output_frame = _frame(ffmpeg, output)
    bottom_offset = info.width * int(info.height * .65) * 3
    mean_difference = sum(
        abs(left - right)
        for left, right in zip(source_frame[bottom_offset:], output_frame[bottom_offset:])
    ) / len(output_frame[bottom_offset:])
    assert mean_difference > 1


def test_no_subtitles_directly_publishes_trim(env, monkeypatch):
    env.request['precut']['subtitle_cues'] = []
    calls = []
    original_publish = precut.publish

    def counted_publish(source, destination):
        calls.append((source, destination))
        return original_publish(source, destination)

    monkeypatch.setattr(precut, 'publish', counted_publish)
    result = precut.run_precut(env.ctx, env.request)

    assert len(calls) == 1
    assert Path(result['output_files'][0]).is_file()
    assert result['summary']['cue_count'] == 0
    assert len(result['summary']['keeps']) == 3
    assert not list(env.output_dir.glob('*.srt'))


def test_missing_font_fails_before_any_output_is_published(env, monkeypatch):
    before = sha(env.source)

    def missing_font(_core):
        raise EngineError('E_SUBTITLE_FONT', '未找到可用中文字体')

    monkeypatch.setattr(subtitle_engine, '_font', missing_font)
    with pytest.raises(EngineError) as error:
        precut.run_precut(env.ctx, env.request)

    assert error.value.code == 'E_SUBTITLE_FONT'
    assert not env.output_dir.exists()
    assert sha(env.source) == before


def test_cancel_before_render_creates_no_output(env):
    env.ctx.runner.cancel_event.set()
    with pytest.raises(Cancelled):
        precut.run_precut(env.ctx, env.request)
    assert not env.output_dir.exists()


def test_source_change_after_render_blocks_publish(env, monkeypatch):
    original_render_plan = precut.render_plan

    def mutate_after_render(*args, **kwargs):
        result = original_render_plan(*args, **kwargs)
        with env.source.open('ab') as stream:
            stream.write(b'changed')
        return result

    monkeypatch.setattr(precut, 'render_plan', mutate_after_render)
    with pytest.raises(EngineError) as error:
        precut.run_precut(env.ctx, env.request)

    assert error.value.code == 'E_PRECUT_INPUT_CHANGED'
    assert not env.output_dir.exists()


@pytest.mark.parametrize(
    'change',
    ['extra_asset', 'binding_asset', 'fingerprint', 'output_dir', 'task_id'],
)
def test_unique_source_and_binding_scope_are_enforced(env, change):
    if change == 'extra_asset':
        env.request['inputs']['asset_ids'].append('asset-other')
    elif change == 'binding_asset':
        env.request['precut']['binding']['asset_id'] = 'asset-other'
    elif change == 'fingerprint':
        env.request['precut']['source_fingerprint']['size_bytes'] += 1
    elif change == 'output_dir':
        env.request['output_dir'] = ''
    else:
        env.ctx.task_id = '../outside'

    with pytest.raises(EngineError) as error:
        precut.run_precut(env.ctx, env.request)

    expected = (
        'E_PRECUT_INPUT_CHANGED'
        if change == 'fingerprint'
        else 'E_VALIDATION'
    )
    assert error.value.code == expected
    assert not env.output_dir.exists()


@pytest.mark.parametrize('stage', ['queued', 'rendered', 'publishing', 'published'])
def test_same_size_restored_mtime_replacement_blocks_precut(env, monkeypatch, stage):
    from tests.backend.test_precut_source_binding import replace_same_stat

    env.request['precut']['subtitle_cues'] = []
    if stage == 'queued':
        replace_same_stat(env.source)
        monkeypatch.setattr(precut, 'render_plan', lambda *args, **kwargs: pytest.fail('changed queued source rendered'))
    elif stage == 'rendered':
        original = precut.render_plan

        def render(*args, **kwargs):
            result = original(*args, **kwargs)
            replace_same_stat(env.source)
            return result

        monkeypatch.setattr(precut, 'render_plan', render)
    elif stage == 'publishing':
        original = env.ctx.emit

        def emit(state, *values):
            if state == 'publishing':
                replace_same_stat(env.source)
            original(state, *values)

        env.ctx.emit = emit
    else:
        original = precut.publish

        def publish(source, destination):
            result = original(source, destination)
            replace_same_stat(env.source)
            return result

        monkeypatch.setattr(precut, 'publish', publish)
    with pytest.raises(EngineError) as failure:
        precut.run_precut(env.ctx, env.request)
    assert failure.value.code == 'E_PRECUT_INPUT_CHANGED'
    assert not list(env.output_dir.glob('*.mp4'))
    assert not any(values[0] == 'done' for values in env.stages)


@pytest.mark.parametrize('with_subtitles,expected_hashes', [(True, 4), (False, 4)])
def test_source_hash_reads_are_bounded_per_execution(env, monkeypatch, with_subtitles, expected_hashes):
    import jiuri.media_fingerprint as fingerprints

    if with_subtitles:
        env.request['precut']['subtitle_source_binding']['kind'] = 'transcription'
    else:
        env.request['precut']['subtitle_cues'] = []
        env.request['precut']['subtitle_source_binding'] = None
    original = fingerprints._hash
    reads = []

    def counted(stream):
        reads.append(len(env.stages))
        return original(stream)

    monkeypatch.setattr(fingerprints, '_hash', counted)
    original_request = deepcopy(env.request)
    result = precut.run_precut(env.ctx, env.request)
    print(f'subtitles={with_subtitles} source_hash_calls={len(reads)}')
    assert len(reads) == expected_hashes
    assert reads[:2] == [0, 0]
    assert all(env.stages[index - 1][0] == 'publishing' for index in reads[2:])
    assert env.request == original_request
    assert Path(result['output_files'][0]).is_file()
    assert env.stages[-1][0] == 'done'
    repeated = precut.run_precut(env.ctx, env.request)
    assert len(reads) == expected_hashes * 2
    assert repeated['output_files'] != result['output_files']
    assert env.request == original_request


@pytest.mark.parametrize('invalid', ['candidate_missing', 'subtitle_missing', 'subtitle_mismatch', 'subtitle_malformed'])
def test_source_groups_reject_each_invalid_binding_before_render(env, monkeypatch, invalid):
    if invalid == 'candidate_missing':
        env.request['precut']['source_binding'] = None
    elif invalid == 'subtitle_missing':
        env.request['precut']['subtitle_source_binding'] = None
    elif invalid == 'subtitle_mismatch':
        env.request['precut']['subtitle_source_binding']['media']['sha256'] = '0' * 64
    else:
        env.request['precut']['subtitle_source_binding']['kind'] = 'invalid'
    monkeypatch.setattr(precut, 'render_plan', lambda *args, **kwargs: pytest.fail('invalid evidence reached render'))
    with pytest.raises(EngineError) as failure:
        precut.run_precut(env.ctx, env.request)
    assert failure.value.code == 'E_PRECUT_INPUT_CHANGED'
    assert not list(env.output_dir.glob('*.mp4'))
