from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from jiuri.agent_session_service import SessionError
from test_creation_flow_safety import creation
from test_sentence_edit import setup


def snapshot(creation):
    database = creation.sessions.db
    return {table: [dict(row) for row in database.query(f'SELECT * FROM {table}')]
            for table in ('agent_sessions', 'agent_session_plans', 'agent_session_events')}


def sentence_plan(creation):
    service, _, payload = setup(creation)
    return service.plan(creation.sid, payload)['plan']


def manual_plan(creation):
    return creation.sessions.build_plan(creation.sid, 'shots', {'target_duration_seconds': 4},
        proposed_shots=[{'asset_id': 'asset-safety', 'source_start_seconds': 1, 'source_end_seconds': 3},
                        {'asset_id': 'asset-safety', 'source_start_seconds': 4, 'source_end_seconds': 6}])


def edit(creation, operation):
    return creation.sessions._tool_edit_shots(creation.sid,
        {'base_plan_revision': 1, 'operations': [operation]})


@pytest.mark.parametrize('operation', [
    {'op': 'retime', 'shot_index': 0, 'source_start_seconds': 7, 'source_end_seconds': 9},
    {'op': 'retime', 'shot_index': 0, 'source_start_seconds': 4.1, 'source_end_seconds': 6},
    {'op': 'move', 'shot_index': 0, 'to_index': 1},
])
def test_sentence_edit_invalidates_binding_without_writes(creation, operation):
    sentence_plan(creation)
    before = snapshot(creation)
    changes = creation.sessions.db._conn.total_changes
    with pytest.raises(SessionError) as error:
        edit(creation, operation)
    assert error.value.status == 409
    assert error.value.code == 'E_SENTENCE_STALE'
    assert '选句' in error.value.message
    assert snapshot(creation) == before
    assert creation.sessions.db._conn.total_changes == changes


def test_options_cannot_save_stale_sentence_source(creation):
    sentence_plan(creation)
    path = Path(creation.sessions.ctx.assets.require('asset-safety')['path'])
    path.write_bytes(path.read_bytes() + b'changed')
    before = snapshot(creation)
    with pytest.raises(SessionError) as error:
        creation.sessions._apply_options(creation.sid, 1, {'fps': 15})
    assert error.value.code == 'E_SENTENCE_STALE'
    assert snapshot(creation) == before


@pytest.mark.parametrize('kind', ['shots', 'options'])
def test_event_failure_rolls_back_plan_head_revision_and_event(creation, monkeypatch, kind):
    manual_plan(creation)
    before = snapshot(creation)
    original = creation.sessions.append_event

    def append(*args, **kwargs):
        original(*args, **kwargs)
        if args[2] == 'plan_diff':
            raise RuntimeError('event failure')

    monkeypatch.setattr(creation.sessions, 'append_event', append)
    with pytest.raises(RuntimeError, match='event failure'):
        if kind == 'shots':
            edit(creation, {'op': 'move', 'shot_index': 0, 'to_index': 1})
        else:
            creation.sessions._apply_options(creation.sid, 1, {'fps': 15})
    assert snapshot(creation) == before


@pytest.mark.parametrize('operation', [
    {'op': 'retime', 'shot_index': 0, 'source_start_seconds': 7, 'source_end_seconds': 9},
    {'op': 'move', 'shot_index': 0, 'to_index': 1},
    {'op': 'replace', 'shot_index': 0, 'asset_id': 'asset-second'},
])
def test_manual_operations_remain_valid(creation, operation):
    sessions = creation.sessions
    original_asset = sessions.ctx.assets.require('asset-safety')
    sessions.db.execute('INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,created_at) '
        'VALUES(?,?,?,?,?,?,?,?,?)', ('asset-second', str(creation.root / 'second.mp4'), 'second', 60, 1920, 1080, 30, 1, 'stamp'))
    (creation.root / 'second.mp4').write_bytes(b'second')
    sessions._store_manifest(creation.sid, {'files': [original_asset, sessions.ctx.assets.require('asset-second')]})
    original = manual_plan(creation)
    result = edit(creation, operation)
    assert result['validation']['ok']
    assert result['plan']['revision'] == 2
    assert result['validation']['plan_revision'] == 2
    assert sessions.plan_at(creation.sid, 1) == original
    assert sessions.current_plan(creation.sid) == result['plan']


@pytest.mark.parametrize('separate_connection', [False, True])
def test_concurrent_edit_and_options_have_one_cas_winner(creation, separate_connection):
    manual_plan(creation)
    options_service = creation.reopen() if separate_connection else creation.sessions
    barrier = Barrier(2)

    def attempt(kind):
        barrier.wait(timeout=5)
        try:
            if kind == 'shots':
                return edit(creation, {'op': 'move', 'shot_index': 0, 'to_index': 1})
            return options_service._apply_options(creation.sid, 1, {'fps': 15})
        except SessionError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ['shots', 'options']))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert 'E_REVISION_CONFLICT' in results
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 2
    assert len([event for event in creation.sessions.events(creation.sid) if event['type'] == 'plan_diff']) == 1


def test_sentence_replace_rejects_without_changing_digest(creation):
    sessions = creation.sessions
    original_asset = sessions.ctx.assets.require('asset-safety')
    path = creation.root / 'replacement.mp4'
    path.write_bytes(b'replacement')
    sessions.db.execute('INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,created_at) '
        'VALUES(?,?,?,?,?,?,?,?,?)', ('asset-replacement', str(path), path.name, 60, 1920, 1080, 30, 1, 'stamp'))
    sessions._store_manifest(creation.sid, {'files': [original_asset, sessions.ctx.assets.require('asset-replacement')]})
    plan = sentence_plan(creation)
    before = snapshot(creation)
    with pytest.raises(SessionError) as error:
        edit(creation, {'op': 'replace', 'shot_index': 0, 'asset_id': 'asset-replacement'})
    assert error.value.code == 'E_SENTENCE_STALE'
    assert snapshot(creation) == before
    assert sessions.current_plan(creation.sid)['source'] == plan['source']


@pytest.mark.parametrize('patch', [
    {'target_duration_seconds': 12}, {'fps': 25}, {'output_count': 5},
    {'width': 1080, 'height': 1920, 'shuffle_shots': True},
])
def test_strategy_parameter_changes_remain_valid(creation, patch):
    sessions = creation.sessions
    original = sessions.build_plan(creation.sid, 'strategy', {'target_duration_seconds': 20})
    result = sessions._apply_options(creation.sid, original['revision'], patch)
    assert result['plan']['revision'] == original['revision'] + 1
    assert sessions.validate_plan(creation.sid)['ok']
    assert sessions.plan_at(creation.sid, original['revision']) == original
    for key, value in patch.items():
        assert result['plan']['options'][key] == value
