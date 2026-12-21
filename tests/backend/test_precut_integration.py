"""Real HTTP, confirmation, TaskManager and burned-subtitle precut integration."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace
import uuid

import pytest

from jiuri.engine.ffmpeg import FFmpegRunner, find_tools
from jiuri.subtitle_document import SubtitleDocumentService
from tests.backend.conftest import Api

ROOT = Path(__file__).resolve().parents[2]


def _six_second_source(path: Path) -> Path:
    ffmpeg, ffprobe = find_tools()
    if not ffmpeg or not ffprobe:
        pytest.skip("测试环境缺少 ffmpeg/ffprobe")
    filters = (
        "[1:a]aformat=sample_rates=48000:channel_layouts=mono,"
        "asplit=3[t0][t1][t2];"
        "[2:a]aformat=sample_rates=48000:channel_layouts=mono,"
        "asplit=2[n0][n1];"
        "[t0]atrim=start=0:end=1.5,asetpts=PTS-STARTPTS[a0];"
        "[n0]atrim=start=0:end=1.0,asetpts=PTS-STARTPTS[s0];"
        "[t1]atrim=start=0:end=1.5,asetpts=PTS-STARTPTS[a1];"
        "[n1]atrim=start=0:end=0.6,asetpts=PTS-STARTPTS[s1];"
        "[t2]atrim=start=0:end=1.4,asetpts=PTS-STARTPTS[a2];"
        "[a0][s0][a1][s1][a2]concat=n=5:v=0:a=1[aout]"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
            '-f', 'lavfi', '-i', 'testsrc=duration=6:size=320x256:rate=15',
            '-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000:duration=6',
            '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=mono',
            '-filter_complex', filters,
            '-map', '0:v:0', '-map', '[aout]', '-t', '6',
            '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '23',
            '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '96k',
            '-movflags', '+faststart', str(path),
        ],
        check=True,
        timeout=120,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    return path


@pytest.fixture(scope='module')
def precut_media():
    root = ROOT / '.pytest-media' / 'precut-integration' / uuid.uuid4().hex
    try:
        yield _six_second_source(root / 'precut-6s.mp4')
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def precut_live(monkeypatch):
    root = ROOT / '.pytest-media' / 'precut-integration-runtime' / uuid.uuid4().hex
    data_dir = root / 'data'
    output_dir = root / 'outputs'
    data_dir.mkdir(parents=True)
    output_dir.mkdir()
    monkeypatch.setenv('JIURI_DATA_DIR', str(data_dir))
    from jiuri.server import JiuriService

    token = 'precut-integration-token'
    service = JiuriService(data_dir=str(data_dir), token=token, start_worker=True)
    service.settings.update({'output_dir': str(output_dir)})
    service.start()
    try:
        yield SimpleNamespace(
            service=service,
            api=Api(service.base_url, token),
            output_dir=output_dir,
        )
    finally:
        service.stop()
        shutil.rmtree(root, ignore_errors=True)


def _tool(api, session_id, name, args):
    return api.post(
        f'/api/v1/agent/sessions/{session_id}/tools/{name}',
        {'args': args},
    )


def _success(api, session_id, name, args):
    status, body, _ = _tool(api, session_id, name, args)
    assert status == 200, body
    assert body['ok'] is True
    return body['result']


def _failure(api, session_id, name, args, status=422):
    actual, body, _ = _tool(api, session_id, name, args)
    assert actual == status, body
    assert body['detail']['code']
    return body['detail']


def _frame(ffmpeg: str, filename: Path, seconds: float) -> bytes:
    result = subprocess.run(
        [
            ffmpeg, '-v', 'error', '-ss', str(seconds), '-i', str(filename),
            '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-',
        ],
        capture_output=True,
        timeout=30,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _subtitle_difference(source: Path, output: Path, source_time: float,
                         output_time: float) -> float:
    ffmpeg, _ = find_tools()
    source_frame = _frame(ffmpeg, source, source_time)
    output_frame = _frame(ffmpeg, output, output_time)
    assert len(source_frame) == len(output_frame)
    start = 320 * int(256 * .65) * 3
    return sum(
        abs(left - right)
        for left, right in zip(source_frame[start:], output_frame[start:])
    ) / len(output_frame[start:])


@pytest.fixture
def precut_env(precut_media, precut_live):
    service = precut_live.service
    api = precut_live.api
    output_dir = precut_live.output_dir
    service.settings.update({'output_dir': str(output_dir)})
    sessions = service.ctx.agent_sessions
    session_id = sessions.create_session(
        'agent',
        material_root=str(precut_media.parent),
        output_dir=str(output_dir),
    )['session']['session_id']
    sessions.select_session('agent', session_id, 0)
    asset = service.ctx.assets.import_paths([str(precut_media)])['assets'][0]
    sessions._store_manifest(session_id, {
        'normalized_root': str(precut_media.parent),
        'files': [asset],
        'errors': [],
        'scanned': 1,
        'valid': 1,
        'failed': 0,
        'total_duration': asset['duration'],
    })
    subtitle = SubtitleDocumentService(sessions).save(
        session_id,
        asset['asset_id'],
        [
            {
                'cue_id': 'reading-cross-cut',
                'start': 1,
                'end': 3,
                'text': '家长和孩子一起阅读',
            },
            {
                'cue_id': 'reading-whole',
                'start': 4.7,
                'end': 5.5,
                'text': '每天留出亲子共读时间',
            },
        ],
        0,
        'precut-integration-subtitle',
    )
    detected = _success(api, session_id, 'inspect_silence_candidates', {
        'asset_id': asset['asset_id'],
        'noise_db': -35,
        'min_silence': .4,
        'padding_seconds': .1,
        'base_revision': 0,
        'client_request_id': 'precut-integration-detect',
    })['precut_draft']
    assert len(detected['candidates']) == 2
    decided = _success(api, session_id, 'decide_precut_candidates', {
        'base_revision': detected['revision'],
        'decisions': [
            {
                'candidate_id': detected['candidates'][0]['candidate_id'],
                'decision': 'accept',
            },
            {
                'candidate_id': detected['candidates'][1]['candidate_id'],
                'decision': 'reject',
            },
        ],
        'client_request_id': 'precut-integration-decide',
    })['precut_draft']
    return {
        'service': service,
        'api': api,
        'session_id': session_id,
        'asset': asset,
        'source': precut_media,
        'output_dir': output_dir,
        'subtitle': subtitle,
        'detected': detected,
        'precut': decided,
        'sessions': sessions,
    }


def _preview(env):
    return _success(
        env['api'],
        env['session_id'],
        'preview_precut_mapping',
        {
            'revision': env['precut']['revision'],
            'subtitle_revision': env['subtitle']['revision'],
        },
    )


def _reviewed(mapping):
    return [
        {key: cue[key] for key in ('cue_id', 'start', 'end', 'text')}
        for cue in mapping['subtitle_review']['cues']
    ]


def _prepare(env, *, replace=False, confirm=True, reviewed=None, request_id='precut-plan-1'):
    mapping = _preview(env)
    cues = reviewed if reviewed is not None else _reviewed(mapping)
    if confirm and mapping['subtitle_review']['review_required']:
        cues[0]['text'] = '家长和孩子'
        cues[1]['text'] = '一起阅读'
    return _success(
        env['api'],
        env['session_id'],
        'prepare_precut_plan',
        {
            'base_revision': env['precut']['revision'],
            'base_plan_revision': env['sessions'].current_plan(env['session_id'])['revision']
            if env['sessions'].current_plan(env['session_id']) else 0,
            'subtitle_revision': env['subtitle']['revision'],
            'replace_existing_plan': replace,
            'confirm_subtitle_review': confirm,
            'reviewed_cues': cues,
            'client_request_id': request_id,
        },
    )


def test_preview_is_read_only_exact_review_and_model_prepare_is_blocked(precut_env):
    env = precut_env
    before_tasks = len(env['api'].get('/api/v1/tasks')[1]['tasks'])
    mapping = _preview(env)
    assert mapping['duration_seconds'] == 5.2
    assert len(mapping['keep_ranges']) == 2
    assert mapping['cut_ranges'][0]['candidate_id'] == 'silence_0001'
    fragments = [
        cue for cue in mapping['subtitle_review']['cues']
        if cue['original_cue_id'] == 'reading-cross-cut'
    ]
    assert len(fragments) == 2
    assert all(cue['needs_review'] for cue in fragments)
    assert all(cue['text'] == '家长和孩子一起阅读' for cue in fragments)
    assert [cue['cut_span']['keep_index'] for cue in fragments] == [0, 1]
    assert len(env['api'].get('/api/v1/tasks')[1]['tasks']) == before_tasks

    intent = {}
    feedback = env['sessions']._run_model_tools(
        env['session_id'],
        'model-precut-blocked',
        '整理停顿',
        intent,
        [{'tool': 'prepare_precut_plan', 'args': {}}],
    )
    assert feedback is None
    assert intent['requires_clarification']
    assert any(event['type'] == 'agent_tool_blocked'
               and event['payload'].get('tool') == 'prepare_precut_plan'
               for event in env['sessions'].events(env['session_id']))
    assert env['sessions'].current_plan(env['session_id']) is None
    assert len(env['api'].get('/api/v1/tasks')[1]['tasks']) == before_tasks


def test_cross_review_timestamp_and_fingerprint_are_frozen_in_request(precut_env):
    env = precut_env
    mapping = _preview(env)
    blocked = _success(
        env['api'],
        env['session_id'],
        'prepare_precut_plan',
        {
            'base_revision': env['precut']['revision'],
            'base_plan_revision': 0,
            'subtitle_revision': env['subtitle']['revision'],
            'confirm_subtitle_review': False,
            'reviewed_cues': _reviewed(mapping),
            'client_request_id': 'precut-review-required',
        },
    )
    assert blocked['ready'] is False
    assert blocked['requirements'][0]['code'] == 'SUBTITLE_REVIEW_REQUIRED'

    changed_time = _reviewed(mapping)
    changed_time[0]['start'] += .1
    failure = _failure(
        env['api'],
        env['session_id'],
        'prepare_precut_plan',
        {
            'base_revision': env['precut']['revision'],
            'base_plan_revision': 0,
            'subtitle_revision': env['subtitle']['revision'],
            'confirm_subtitle_review': True,
            'reviewed_cues': changed_time,
            'client_request_id': 'precut-time-mutated',
        },
    )
    assert failure['code'] == 'E_PRECUT_SUBTITLE_MAPPING'

    prepared = _prepare(env)
    binding = prepared['plan']['source']['precut_binding']
    assert binding['revision'] == env['precut']['revision']
    assert binding['subtitle_revision'] == env['subtitle']['revision']
    assert binding['source_fingerprint'] == env['precut']['source_fingerprint']
    assert [cue['text'] for cue in binding['subtitle_cues'][:2]] == ['家长和孩子', '一起阅读']
    request = env['sessions']._task_request(
        env['sessions']._row(env['session_id']),
        prepared['plan'],
        'render',
    )
    assert request['type'] == 'precut_render'
    assert request['precut']['source_fingerprint'] == binding['source_fingerprint']
    assert request['precut']['binding']['revision'] == env['precut']['revision']


def _approve_render(env):
    prepared = _prepare(env)
    before_tasks = len(env['api'].get('/api/v1/tasks')[1]['tasks'])
    session_id = env['session_id']
    started = _success(
        env['api'],
        session_id,
        'start_render',
        {'plan_revision': prepared['plan']['revision']},
    )
    confirmation = started['confirmation']
    assert len(env['api'].get('/api/v1/tasks')[1]['tasks']) == before_tasks
    status, approved, _ = env['api'].post(
        f"/api/v1/agent/sessions/{session_id}/confirmations/{confirmation['confirmation_id']}",
        {'decision': 'approve', 'digest': confirmation['digest']},
    )
    assert status == 200, approved
    return prepared, confirmation, approved


def test_confirmed_precut_render_decodes_burns_and_rejects_repeat(precut_env):
    env = precut_env
    source_sha = hashlib.sha256(env['source'].read_bytes()).hexdigest()
    prepared, confirmation, approved = _approve_render(env)
    task_id = approved['result']['task_id']
    deadline = time.time() + 180
    while True:
        status, task, _ = env['api'].get(f'/api/v1/tasks/{task_id}')
        assert status == 200
        if task['state'] == 'succeeded':
            break
        if task['state'] in ('failed', 'cancelled'):
            pytest.fail(json.dumps(task, ensure_ascii=False))
        assert time.time() < deadline, task
        time.sleep(.15)
    assert task['request']['type'] == 'precut_render'
    assert task['request']['precut']['source_fingerprint'] == \
        prepared['plan']['source']['precut_binding']['source_fingerprint']
    output = Path(task['result']['output_files'][0])
    info = FFmpegRunner().verify_video(output)
    assert abs(info.duration - 5.2) <= .15
    assert info.has_audio
    assert hashlib.sha256(env['source'].read_bytes()).hexdigest() == source_sha
    runner = FFmpegRunner()
    runner.run(['-v', 'error', '-i', str(output), '-f', 'null', '-'], timeout=30)
    diffs = [
        _subtitle_difference(env['source'], output, 1.2, 1.2),
        _subtitle_difference(env['source'], output, 2.6, 1.8),
    ]
    assert all(value > 1 for value in diffs), diffs
    assert task['result']['summary']['cue_count'] == 3
    assert len(task['result']['summary']['keeps']) == 2

    status, repeated, _ = env['api'].post(
        f"/api/v1/agent/sessions/{env['session_id']}/confirmations/"
        f"{confirmation['confirmation_id']}",
        {'decision': 'approve', 'digest': confirmation['digest']},
    )
    assert status == 409
    assert repeated['detail']['code'] == 'E_CONFIRMATION_USED'


def test_candidate_revision_keeps_old_plan_bound_and_replace_is_explicit(precut_env):
    env = precut_env
    first = _prepare(env)
    first_binding = deepcopy(first['plan']['source']['precut_binding'])
    undone = _success(
        env['api'],
        env['session_id'],
        'decide_precut_candidates',
        {
            'base_revision': env['precut']['revision'],
            'decisions': [{
                'candidate_id': env['precut']['candidates'][0]['candidate_id'],
                'decision': 'pending',
            }],
            'client_request_id': 'precut-undo-after-plan',
        },
    )['precut_draft']
    assert undone['revision'] == env['precut']['revision'] + 1
    blocked = _success(
        env['api'],
        env['session_id'],
        'prepare_precut_plan',
        {
            'base_revision': undone['revision'],
            'base_plan_revision': first['plan']['revision'],
            'subtitle_revision': env['subtitle']['revision'],
            'replace_existing_plan': False,
            'confirm_subtitle_review': False,
            'client_request_id': 'precut-replace-required',
        },
    )
    assert blocked['ready'] is False
    assert blocked['requirements'][0]['code'] == 'PLAN_REPLACE_CONFIRMATION'
    assert env['sessions'].current_plan(env['session_id'])['revision'] == first['plan']['revision']
    assert env['sessions'].current_plan(env['session_id'])['source']['precut_binding'] == first_binding

    old_confirmation = _success(
        env['api'],
        env['session_id'],
        'start_render',
        {'plan_revision': first['plan']['revision']},
    )
    assert old_confirmation['summary']['plan_revision'] == first['plan']['revision']
    snapshot = env['api'].get(f"/api/v1/agent/sessions/{env['session_id']}")[1]
    assert snapshot['precut_draft']['revision'] == undone['revision']
    assert snapshot['plan']['source']['precut_binding']['revision'] == first_binding['revision']

    mapping = _success(
        env['api'],
        env['session_id'],
        'preview_precut_mapping',
        {
            'revision': undone['revision'],
            'subtitle_revision': env['subtitle']['revision'],
        },
    )
    replacement = _success(
        env['api'],
        env['session_id'],
        'prepare_precut_plan',
        {
            'base_revision': undone['revision'],
            'base_plan_revision': first['plan']['revision'],
            'subtitle_revision': env['subtitle']['revision'],
            'replace_existing_plan': True,
            'confirm_subtitle_review': False,
            'reviewed_cues': _reviewed(mapping),
            'client_request_id': 'precut-replace-explicit',
        },
    )
    assert replacement['plan']['revision'] > first['plan']['revision']
    assert replacement['precut_binding']['revision'] == undone['revision']
    assert len(replacement['precut_binding']['keep_ranges']) == 1


def test_scope_and_generation_revisions_are_rejected(precut_env, tmp_path):
    env = precut_env
    outside = tmp_path / 'outside.mp4'
    outside.write_bytes(env['source'].read_bytes())
    outside_asset = env['service'].ctx.assets.import_paths([str(outside)])['assets'][0]
    scope_session = env['sessions'].create_session('agent')['session']['session_id']
    scope = _failure(
        env['api'],
        scope_session,
        'inspect_silence_candidates',
        {
            'asset_id': outside_asset['asset_id'],
            'base_revision': 0,
            'client_request_id': 'outside-scope',
        },
    )
    assert scope['code'] == 'E_PRECUT_ASSET_SCOPE'
    stale_candidate = _failure(
        env['api'],
        env['session_id'],
        'preview_precut_mapping',
        {
            'revision': env['precut']['revision'] + 10,
            'subtitle_revision': env['subtitle']['revision'],
        },
    )
    assert stale_candidate['code'] == 'E_PRECUT_REVISION_CONFLICT'
    stale_subtitle = _failure(
        env['api'],
        env['session_id'],
        'preview_precut_mapping',
        {
            'revision': env['precut']['revision'],
            'subtitle_revision': env['subtitle']['revision'] + 10,
        },
    )
    assert stale_subtitle['code'] == 'E_PRECUT_SUBTITLE_CONFLICT'
    stale_plan = _failure(
        env['api'],
        env['session_id'],
        'prepare_precut_plan',
        {
            'base_revision': env['precut']['revision'],
            'base_plan_revision': 99,
            'subtitle_revision': env['subtitle']['revision'],
            'confirm_subtitle_review': True,
            'client_request_id': 'stale-plan-generation',
        },
    )
    assert stale_plan['code'] == 'E_REVISION_CONFLICT'
