import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.creation_flow import CreationFlowService
from jiuri.db import Database
from jiuri.tasks.manager import TaskManager


@pytest.fixture
def creation(tmp_path):
    database = Database(tmp_path / 'flow.db')
    settings = Settings(tmp_path / 'settings.json')
    assets = AssetStore(database, settings)
    manager = TaskManager(database, settings, assets)
    ctx = SimpleNamespace(db=database, settings=settings, assets=assets, manager=manager, legacy=None)
    sessions = AgentSessionService(ctx)
    ctx.agent_sessions = sessions
    sid = sessions.create_session('agent', material_root=str(tmp_path / 'materials'),
                                  output_dir=str(tmp_path / 'outputs'))['session']['session_id']
    sessions._creation_briefs().save(sid, {'objective': '图书混剪', 'target_duration_seconds': 2, 'output_count': 1}, 0, 'brief-one')
    yield sessions, sid, CreationFlowService(sessions)
    database.close()


def material(sessions, sid, tmp_path):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'local source fixture')
    sessions.db.execute('INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,video_codec,created_at) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?)', ('asset_flow', str(source), source.name, 5, 320, 240, 15, 1, 'h264', 'stamp'))
    sessions._store_manifest(sid, {'files': [sessions.ctx.assets.require('asset_flow')], 'normalized_root': str(tmp_path)})


def task(sessions, sid, tmp_path, kind, state='succeeded', revision=1, identifier=None):
    task_id = identifier or 'task_flow_' + kind
    output = tmp_path / (task_id + '.mp4')
    output.write_bytes(b'controlled output')
    sessions.ctx.manager.store.create({'task_id': task_id, 'client_request_id': task_id, 'type': 'mix', 'state': state,
        'request': {}, 'result': {'output_files': [str(output)]}, 'created_at': 'stamp'})
    sessions.db.execute('INSERT INTO agent_submission_intents(session_id,client_request_id,task_id,kind,plan_revision,state,created_at,updated_at) '
                        'VALUES(?,?,?,?,?,?,?,?)', (sid, task_id, task_id, kind, revision, 'submitted', 'stamp', 'stamp'))
    return task_id


def test_flow_is_read_only_and_next_action_tracks_current_versions(creation, tmp_path):
    sessions, sid, flow = creation
    before = sessions.db._conn.total_changes
    assert flow.snapshot(sid)['next_action']['kind'] == 'inspect_materials'
    assert sessions.db._conn.total_changes == before
    material(sessions, sid, tmp_path)
    assert flow.snapshot(sid)['next_action']['kind'] == 'propose_plan'
    plan = sessions.build_plan(sid, 'strategy', {'width': 320, 'height': 256})
    assert flow.snapshot(sid)['next_action']['kind'] == 'preview'
    task(sessions, sid, tmp_path, 'preview')
    assert flow.snapshot(sid)['next_action']['kind'] == 'prepare_render'
    task(sessions, sid, tmp_path, 'render')
    ready = flow.snapshot(sid)
    assert ready['state'] == 'complete' and ready['next_action']['kind'] == 'review_outputs'
    assert ready['steps'][-1]['detail'] == '成片待核对'
    sessions._creation_briefs().save(sid, {'objective': '更换创作目标'}, 1, 'brief-two')
    changed = flow.snapshot(sid)
    assert changed['next_action']['kind'] == 'propose_plan'
    assert changed['state'] != 'complete'
    assert plan['source']['creation_brief_binding']['revision'] == 1


def test_preview_and_render_require_existing_confirmation_and_replay_once(creation, tmp_path):
    sessions, sid, flow = creation
    material(sessions, sid, tmp_path)
    state = flow.snapshot(sid)
    proposed = flow.continue_flow(sid, state['source_version'], 'make-plan')
    replay = flow.continue_flow(sid, state['source_version'], 'make-plan')
    assert replay['result'] == proposed['result']
    assert sessions.current_plan(sid)['revision'] == 1
    state = proposed['flow']
    preview = flow.continue_flow(sid, state['source_version'], 'make-preview')
    assert preview['result']['result']['requires_confirmation'] is True
    assert preview['flow']['state'] == 'waiting_confirmation'
    assert sessions.db.query_one('SELECT COUNT(*) AS total FROM tasks')['total'] == 0
    flow.continue_flow(sid, state['source_version'], 'make-preview')
    assert len(sessions.pending_confirmations(sid)) == 1
    assert flow.continue_flow(sid, preview['flow']['source_version'], 'show-confirm')['action'] == 'confirm'
    with pytest.raises(SessionError, match='版本'):
        flow.continue_flow(sid, 'a' * 64, 'make-preview')


def test_stale_page_and_inflight_claim_do_not_repeat_tools(creation, monkeypatch, tmp_path):
    sessions, sid, flow = creation
    material(sessions, sid, tmp_path)
    state = flow.snapshot(sid)
    sessions._add_message(sid, 'user', '另一页更新', '', '')
    sessions.append_event(sid, '', 'changed', {})
    with pytest.raises(SessionError) as stale:
        flow.continue_flow(sid, state['source_version'], 'old-page')
    assert stale.value.code == 'E_CREATION_STALE'
    current = flow.snapshot(sid)
    count = []

    def explode(*args, **kwargs):
        count.append(1)
        raise OSError('response lost')

    monkeypatch.setattr(sessions, 'call_tool', explode)
    with pytest.raises(OSError):
        flow.continue_flow(sid, current['source_version'], 'lost-response')
    with pytest.raises(SessionError) as unknown:
        flow.continue_flow(sid, current['source_version'], 'lost-response')
    assert unknown.value.code == 'E_CREATION_UNKNOWN'
    assert len(count) == 1 and sid not in sessions._active


def test_reference_workflow_requires_explicit_mapping_and_partial_is_not_complete(creation, tmp_path):
    sessions, sid, flow = creation
    material(sessions, sid, tmp_path)
    sessions._creation_briefs().save(sid, {'workflow': 'replicate', 'objective': '参考片复刻', 'reference_asset_id': 'asset_flow'}, 1, 'reference-brief')
    assert flow.snapshot(sid)['next_action']['kind'] == 'analyze_reference'
    sessions.append_event(sid, '', 'tool_result', {'tool': 'analyze_reference', 'ok': True, 'result': {
        'analysis': {'analysis_id': 'analysis_a', 'reference_asset_id': 'asset_flow', 'state': 'running'}}})
    assert flow.snapshot(sid)['next_action']['kind'] == 'observe'
    sessions.append_event(sid, '', 'tool_result', {'tool': 'observe_reference', 'ok': True, 'result': {
        'analysis': {'analysis_id': 'analysis_a', 'reference_asset_id': 'asset_flow', 'state': 'partial'}}})
    current = flow.snapshot(sid)
    assert current['next_action']['kind'] == 'open_reference'
    assert next(item for item in current['steps'] if item['id'] == 'reference')['state'] == 'blocked'
    assert sessions.current_plan(sid) is None


def test_busy_unknown_and_missing_output_are_visible(creation, tmp_path):
    sessions, sid, flow = creation
    material(sessions, sid, tmp_path)
    sessions.build_plan(sid, 'shots', {'width': 320, 'height': 256})
    sessions._active[sid] = 'active'
    assert flow.snapshot(sid)['next_action']['enabled'] is False
    sessions._active.pop(sid)
    task_id = task(sessions, sid, tmp_path, 'preview', state='failed')
    assert flow.snapshot(sid)['state'] == 'blocked'
    sessions.ctx.manager.store.update(task_id, state='succeeded')
    (tmp_path / (task_id + '.mp4')).unlink()
    assert flow.snapshot(sid)['state'] == 'blocked'
    sessions.db.execute("UPDATE agent_submission_intents SET state='unknown',task_id='' WHERE session_id=?", (sid,))
    snapshot = flow.snapshot(sid)
    assert snapshot['state'] == 'blocked' and snapshot['next_action']['enabled'] is False


def test_completed_tool_can_recover_lost_continue_receipt(creation, monkeypatch, tmp_path):
    sessions, sid, flow = creation
    material(sessions, sid, tmp_path)
    original = sessions.call_tool
    calls = []

    def lose_after_record(*args, **kwargs):
        calls.append(1)
        original(*args, **kwargs)
        raise OSError('lost after durable event')

    monkeypatch.setattr(sessions, 'call_tool', lose_after_record)
    with pytest.raises(OSError):
        flow.continue_flow(sid, flow.snapshot(sid)['source_version'], 'lost-durable')
    current = flow.snapshot(sid)
    assert current['next_action']['kind'] == 'recover'
    response = flow.continue_flow(sid, current['source_version'], 'query-durable')
    assert response['result']['ok'] is True
    assert response['flow']['next_action']['kind'] == 'preview'
    assert len(calls) == 1 and sessions.current_plan(sid)['revision'] == 1


def test_ui_plan_mutation_rejects_other_active_run(creation, tmp_path):
    sessions, sid, flow = creation
    material(sessions, sid, tmp_path)
    sessions._active[sid] = 'other-run'
    with pytest.raises(SessionError) as failure:
        sessions.call_tool(sid, 'propose_plan', {'mode': 'strategy'}, origin='ui')
    assert failure.value.code == 'E_SESSION_BUSY'
    assert sessions.current_plan(sid) is None
