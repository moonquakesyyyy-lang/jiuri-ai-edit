import subprocess

import pytest

from agent_harness import session_with_plan
from jiuri.engine.ffmpeg import EngineError, FFmpegRunner
from jiuri.validation import normalize_request
from tests.backend.conftest import mix_request


def _mapping(asset_ids):
    return [dict(shot_id='shot_%02d' % (i+1), source_asset_id=asset,
        source_start_seconds=.5, source_end_seconds=2.5,
        reference_start_seconds=i*2, reference_end_seconds=(i+1)*2)
        for i, asset in enumerate(asset_ids)]


def test_strategy_edits_are_in_frozen_request(service, api, media):
    sid, _ = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    asset = next(a for a in sessions._assets_by_id(sid).values() if a['name'] == '视频 一.mp4')
    plan = sessions.build_plan(sid, 'strategy', {'target_duration_seconds': 2},
        proposed_shots=[dict(asset_id=asset['asset_id'], source_start_seconds=0, source_end_seconds=2)])
    result = sessions.call_tool(sid, 'edit_shots', dict(base_plan_revision=plan['revision'],
        operations=[dict(op='retime', shot_index=0, source_start_seconds=.5, source_end_seconds=2.5)]))
    assert result['ok'], result
    edited = result['result']['plan']
    request = sessions._task_request(sessions._row(sid), edited, 'render')
    assert request['type'] == 'mix'
    assert request['inputs']['shot_mapping'] == _mapping([asset['asset_id']])


def test_strategy_duration_change_rebuilds_timeline(service, api, media):
    sid, _ = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    plan = sessions.build_plan(sid, 'strategy', {'target_duration_seconds': 4})
    result = sessions.call_tool(sid, 'apply_plan_patch', dict(base_plan_revision=plan['revision'],
        options_patch={'target_duration_seconds': 6}))
    assert result['ok'], result
    updated = result['result']['plan']
    assert sessions.validate_plan(sid, updated)['ok']
    assert updated['shots'][-1]['timeline_end_seconds'] == 6


def test_replace_respects_existing_source_end(service, api, media):
    sid, _ = session_with_plan(api, media)
    sessions = service.ctx.agent_sessions
    assets = list(sessions._assets_by_id(sid).values())
    long_asset = next(a for a in assets if a['name'] == '视频 一.mp4')
    short_asset = next(a for a in assets if a['name'] == '视频 二.mp4')
    plan = sessions.build_plan(sid, 'strategy', {'target_duration_seconds': 2},
        proposed_shots=[dict(asset_id=long_asset['asset_id'], source_start_seconds=2, source_end_seconds=4)])
    result = sessions.call_tool(sid, 'edit_shots', dict(base_plan_revision=plan['revision'],
        operations=[dict(op='replace', shot_index=0, asset_id=short_asset['asset_id'])]))
    assert not result['ok'] and result['result']['code'] == 'E_SHOT_BOUND'
    assert sessions.current_plan(sid)['revision'] == plan['revision']


def test_mapped_golden_split_preserves_full_source_range():
    from types import SimpleNamespace
    from jiuri.engine.mix import mapped_plan

    assets = {'a': {'asset_id': 'a', 'duration': 8}, 'b': {'asset_id': 'b', 'duration': 8}}
    ctx = SimpleNamespace(assets=SimpleNamespace(require=lambda name: assets[name]))
    mapping = [dict(shot_id='a', source_asset_id='a', source_start_seconds=1,
        source_end_seconds=5, reference_start_seconds=0, reference_end_seconds=4),
        dict(shot_id='b', source_asset_id='b', source_start_seconds=2,
        source_end_seconds=4, reference_start_seconds=4, reference_end_seconds=6)]
    request = dict(inputs=dict(shot_mapping=mapping), options=dict(
        golden_three_seconds=True, micro_zoom=False, shuffle_shots=True))
    first = mapped_plan(ctx, request, 0)
    second = mapped_plan(ctx, request, 1)
    assert [(s['asset_id'],s['start'],s['duration']) for s in first] == [
        ('a',1,3),('a',4,1),('b',2,2)]
    assert first[0] == second[0] and first[0]['fade_in'] == .3
    assert first[1:] == second[:0:-1]
    assert sum(s['duration'] for s in second) == 6


@pytest.mark.parametrize('change', ['missing_asset', 'gap', 'duration'])
def test_invalid_mix_mapping_is_rejected(tmp_path, change):
    mapping = _mapping(['a', 'b'])
    if change == 'missing_asset':
        mapping[1]['source_asset_id'] = 'c'
    elif change == 'gap':
        mapping[1]['reference_start_seconds'] = 3
    else:
        mapping[1]['reference_end_seconds'] = 5
    request = mix_request(['a', 'b'], tmp_path, target_duration_seconds=4)
    request['inputs']['shot_mapping'] = mapping
    with pytest.raises(EngineError):
        normalize_request(request)


def _pixels(runner, filename, seconds):
    return subprocess.run([runner.ffmpeg, '-v', 'error', '-ss', str(seconds), '-i', filename,
        '-frames:v', '1', '-vf', 'scale=320:256:force_original_aspect_ratio=increase,crop=320:256,setsar=1',
        '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], check=True, capture_output=True, timeout=30).stdout


def test_mapped_batch_preserves_intervals_and_preview(api, imported, tmp_path):
    names = ['视频 一.mp4', '视频 二.mp4']
    ids = [imported[n]['asset_id'] for n in names]
    request = mix_request(ids, tmp_path/'render', target_duration_seconds=4,
        output_count=2, width=320, height=256, fps=15, golden_three_seconds=False)
    request['inputs']['shot_mapping'] = _mapping(ids)
    request['seed'] = 'mapped-batch'
    status, task, _ = api.create(request)
    assert status == 201, task
    rendered = api.wait(task['task_id'])
    assert rendered['state'] == 'succeeded', rendered
    plans = rendered['result']['plan_snapshot']
    assert [s['asset_id'] for s in plans[0]['shots']] == ids
    assert [s['asset_id'] for s in plans[1]['shots']] == ids[::-1]
    assert all(s['start'] == .5 and s['duration'] == 2 for p in plans for s in p['shots'])
    runner = FFmpegRunner()
    for output in rendered['result']['outputs']:
        source = imported[names[ids.index(output['plan'][0]['asset_id'])]]['path']
        actual = _pixels(runner, output['path'], .8)
        expected = _pixels(runner, source, 1.3)
        assert len(actual) == len(expected) == 320*256*3
        assert sum(abs(a-b) for a,b in zip(actual, expected))/len(actual) < 4
    preview_request = {**request, 'client_request_id': 'mapped-preview',
        'output_dir': str(tmp_path/'preview'),
        'options': {**request['options'], 'output_count': 1, 'target_duration_seconds': 1},
        'mix_preview': {'plan_duration_seconds': 4}}
    status, task, _ = api.create(preview_request)
    assert status == 201, task
    preview = api.wait(task['task_id'])
    assert preview['state'] == 'succeeded', preview
    shot = preview['result']['plan_snapshot'][0]['shots'][0]
    assert shot['start'] == .5 and shot['duration'] == 1 and shot['zoom_duration'] == 2
