from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.creation_flow import CreationFlowService
from jiuri.project_space_service import ProjectSpaceService
from test_creation_flow_safety import creation, save_brief


def restart(creation):
    creation.sessions.db.close()
    creation.sessions = creation.reopen()
    creation.flow = CreationFlowService(creation.sessions)


def lose_first_step_response(creation, monkeypatch):
    original = creation.flow.continue_flow

    def interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('review: response lost after persisted step')

    monkeypatch.setattr(creation.flow, 'continue_flow', interrupted)


def test_checkpoint_review_concurrent_requests_dispatch_once(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    entered, release = Event(), Event()
    original = creation.flow.continue_flow

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(creation.flow, 'continue_flow', paused)
    with ThreadPoolExecutor(max_workers=1) as executor:
        running = executor.submit(creation.flow.advance_to_checkpoint, creation.sid, version, 'review-first')
        try:
            assert entered.wait(5)
            for request_id in ('review-first', 'review-second'):
                with pytest.raises(SessionError) as failure:
                    creation.flow.advance_to_checkpoint(creation.sid, version, request_id)
                assert failure.value.code == 'E_SESSION_BUSY'
        finally:
            release.set()
        result = running.result(timeout=5)
    assert result['actions'] == ['propose_plan', 'preview']
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 1
    assert len(creation.sessions.pending_confirmations(creation.sid)) == 1
    assert not creation.sessions.db.query('SELECT * FROM tasks')


def test_checkpoint_review_cancel_after_check_before_dispatch(creation, monkeypatch):
    save_brief(creation)
    creation.sessions.build_plan(creation.sid, 'strategy')
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.flow.continue_flow

    def cancel_before_dispatch(*args, **kwargs):
        cancellation = creation.sessions.cancel(creation.sid)
        assert cancellation['requested']
        return original(*args, **kwargs)

    monkeypatch.setattr(creation.flow, 'continue_flow', cancel_before_dispatch)
    try:
        result = creation.flow.advance_to_checkpoint(creation.sid, version, 'review-cancel')
    except SessionError as failure:
        assert failure.code in ('E_CREATION_STALE', 'E_CREATION_CANCELLED', 'E_SESSION_CANCELLED')
    else:
        assert result['stop_reason'] == 'cancelled'
    assert not creation.sessions.pending_confirmations(creation.sid)
    assert not creation.sessions.db.query('SELECT * FROM tasks')


def test_checkpoint_review_cancel_after_child_claim_before_tool(creation, monkeypatch):
    save_brief(creation)
    creation.sessions.build_plan(creation.sid, 'strategy')
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.sessions.call_tool

    def cancel_before_tool(*args, **kwargs):
        creation.sessions.cancel(creation.sid)
        return original(*args, **kwargs)

    monkeypatch.setattr(creation.sessions, 'call_tool', cancel_before_tool)
    try:
        creation.flow.advance_to_checkpoint(creation.sid, version, 'review-cancel-claimed')
    except SessionError as failure:
        assert failure.code in ('E_CREATION_CANCELLED', 'E_SESSION_CANCELLED', 'E_CREATION_STALE')
    assert not creation.sessions.db.query('SELECT * FROM tasks')
    assert not creation.sessions.pending_confirmations(creation.sid), 'Cancellation acknowledged before dispatch still created a preview confirmation'


@pytest.mark.parametrize('changed', ['brief', 'manifest', 'plan'])
def test_checkpoint_review_restart_replay_rejects_changed_source(creation, monkeypatch, changed):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    lose_first_step_response(creation, monkeypatch)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'review-changed')
    restart(creation)
    if changed == 'brief':
        save_brief(creation, objective='Changed after interruption', target_duration_seconds=24)
    elif changed == 'manifest':
        creation.sessions._store_manifest(creation.sid, {
            'files': [creation.sessions.ctx.assets.require('asset-safety')],
        })
    else:
        plan = creation.sessions.current_plan(creation.sid)
        creation.sessions._apply_options(creation.sid, plan['revision'], {'fps': 25})
    plans_before = len(creation.sessions.db.query('SELECT * FROM agent_session_plans'))
    try:
        response = creation.flow.advance_to_checkpoint(creation.sid, version, 'review-changed')
    except SessionError as failure:
        assert failure.code == 'E_CREATION_STALE'
    else:
        observed = {
            'changed': changed,
            'actions': response['actions'],
            'plans': len(creation.sessions.db.query('SELECT * FROM agent_session_plans')),
            'confirmations': len(creation.sessions.pending_confirmations(creation.sid)),
        }
        assert not creation.sessions.db.query('SELECT * FROM tasks')
        assert response['stop_reason'] == 'source_changed', observed
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == plans_before
    assert not creation.sessions.pending_confirmations(creation.sid)


@pytest.mark.parametrize('state', ['pending', 'unknown'])
def test_checkpoint_review_restart_unknown_submission_blocks_dispatch(creation, monkeypatch, state):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    lose_first_step_response(creation, monkeypatch)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'review-unknown')
    restart(creation)
    creation.sessions.db.execute(
        'INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
        (creation.sid, 'review-existing-submit', 'render', 1, state, 'stamp', 'stamp'))
    monkeypatch.setattr(creation.sessions, 'call_tool', lambda *args, **kwargs: pytest.fail('Unknown submission dispatched a new tool'))
    response = creation.flow.advance_to_checkpoint(creation.sid, version, 'review-unknown')
    assert response['flow']['state'] == 'blocked'
    assert not creation.sessions.pending_confirmations(creation.sid)


def test_checkpoint_review_restart_archive_blocks_dispatch(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    lose_first_step_response(creation, monkeypatch)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'review-archive')
    restart(creation)
    projects = ProjectSpaceService(creation.sessions.ctx, creation.sessions)
    revision = projects._row(creation.sid)['index_revision']
    projects.archive(creation.sid, True, revision)
    assert creation.sessions.db.query_one('SELECT archived FROM project_space_index WHERE session_id=?', (creation.sid,))['archived'] == 1
    monkeypatch.setattr(creation.sessions, 'call_tool', lambda *args, **kwargs: pytest.fail('Archived project dispatched a new tool'))
    response = creation.flow.advance_to_checkpoint(creation.sid, version, 'review-archive')
    assert response['flow']['state'] == 'blocked'
    assert not creation.sessions.pending_confirmations(creation.sid)


def test_checkpoint_review_restart_after_lost_plan_event_needs_recovery(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.sessions.append_event

    def fail_result(sid, run_id, event_type, payload=None):
        if event_type == 'tool_result' and (payload or {}).get('tool') == 'propose_plan':
            raise OSError('review: lost plan event')
        return original(sid, run_id, event_type, payload)

    monkeypatch.setattr(creation.sessions, 'append_event', fail_result)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'review-event-loss')
    restart(creation)
    with pytest.raises(SessionError) as failure:
        creation.flow.advance_to_checkpoint(creation.sid, version, 'review-event-loss')
    assert failure.value.code == 'E_CREATION_UNKNOWN'
    assert creation.flow.recover(creation.sid)['ok'] is True
    result = creation.flow.advance_to_checkpoint(creation.sid, version, 'review-event-loss')
    assert result['flow']['state'] == 'waiting_confirmation'
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 1
    assert len(creation.sessions.pending_confirmations(creation.sid)) == 1
    assert not creation.sessions.db.query('SELECT * FROM tasks')


def test_checkpoint_review_acknowledged_cancel_survives_restart(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.flow.continue_flow

    def cancelled_then_interrupted(*args, **kwargs):
        original(*args, **kwargs)
        assert creation.sessions.cancel(creation.sid)['requested'] is True
        raise OSError('review: crash after acknowledged cancellation')

    monkeypatch.setattr(creation.flow, 'continue_flow', cancelled_then_interrupted)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'review-cancel-restart')
    restart(creation)
    try:
        response = creation.flow.advance_to_checkpoint(creation.sid, version, 'review-cancel-restart')
    except SessionError as failure:
        assert failure.code in ('E_CREATION_CANCELLED', 'E_SESSION_CANCELLED', 'E_CREATION_STALE')
    else:
        assert not creation.sessions.db.query('SELECT * FROM tasks')
        assert response['stop_reason'] == 'cancelled', response['actions']
    assert not creation.sessions.pending_confirmations(creation.sid)


def test_checkpoint_review_child_request_isolated_from_direct_continue(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']

    def interrupt_before_dispatch(*args, **kwargs):
        raise OSError('review: interrupted before child claim')

    monkeypatch.setattr(creation.flow, 'continue_flow', interrupt_before_dispatch)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'child-collision')
    restart(creation)
    direct = creation.flow.continue_flow(creation.sid, version, 'child-collision_step_0')
    assert direct['action'] == 'propose_plan'
    try:
        response = creation.flow.advance_to_checkpoint(creation.sid, version, 'child-collision')
    except SessionError as failure:
        assert failure.code == 'E_CREATION_STALE'
    else:
        assert response['stop_reason'] == 'source_changed'
        assert response['actions'] == []
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 1
    assert not creation.sessions.pending_confirmations(creation.sid)


@pytest.mark.parametrize('changed', ['manifest', 'plan'])
def test_checkpoint_review_uses_binding_from_atomic_effect(creation, monkeypatch, changed):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.sessions.call_tool

    def change_after_effect(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[1] == 'propose_plan':
            if changed == 'manifest':
                creation.sessions._store_manifest(creation.sid, {
                    'files': [creation.sessions.ctx.assets.require('asset-safety')],
                })
            else:
                plan = creation.sessions.current_plan(creation.sid)
                creation.sessions._apply_options(creation.sid, plan['revision'], {'fps': 25})
        return result

    monkeypatch.setattr(creation.sessions, 'call_tool', change_after_effect)
    response = creation.flow.advance_to_checkpoint(creation.sid, version, 'effect-binding')
    assert response['stop_reason'] == 'source_changed'
    assert not creation.sessions.pending_confirmations(creation.sid)


def test_checkpoint_review_source_binding_reads_one_snapshot(creation, monkeypatch):
    save_brief(creation)
    before = creation.flow.source_binding(creation.sid)
    row_read, writer_done = Event(), Event()
    original = creation.sessions._row

    def pause_after_row(sid):
        row = original(sid)
        row_read.set()
        writer_done.wait(0.2)
        return row

    def change_sources():
        assert row_read.wait(5)
        with creation.sessions.db.transaction():
            creation.sessions.db.execute(
                'UPDATE agent_sessions SET asset_manifest_revision=asset_manifest_revision+1 WHERE session_id=?',
                (creation.sid,))
            document = creation.sessions.db.query_one(
                'SELECT document_json FROM agent_session_brief_revisions WHERE session_id=? AND revision=1',
                (creation.sid,))
            content = json.loads(document['document_json'])
            content['objective'] = 'Updated atomically with manifest'
            creation.sessions.db.execute(
                'UPDATE agent_session_brief_revisions SET document_json=? WHERE session_id=? AND revision=1',
                (json.dumps(content), creation.sid))
        writer_done.set()

    with monkeypatch.context() as reading:
        reading.setattr(creation.sessions, '_row', pause_after_row)
        with ThreadPoolExecutor(max_workers=2) as executor:
            writer = executor.submit(change_sources)
            reader = executor.submit(creation.flow.source_binding, creation.sid)
            observed = reader.result(timeout=5)
            writer.result(timeout=5)
    after = creation.flow.source_binding(creation.sid)
    assert before != after
    assert observed in (before, after)


@pytest.mark.parametrize('changed', ['manifest', 'plan', 'archive', 'submission'])
def test_checkpoint_review_revalidates_at_confirmation_write(creation, monkeypatch, changed):
    save_brief(creation)
    creation.sessions.build_plan(creation.sid, 'strategy')
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.sessions._create_confirmation

    def change_before_confirmation(*args, **kwargs):
        if changed == 'manifest':
            creation.sessions._store_manifest(creation.sid, {
                'files': [creation.sessions.ctx.assets.require('asset-safety')],
            })
        elif changed == 'plan':
            creation.sessions._apply_options(creation.sid, 1, {'fps': 25})
        elif changed == 'archive':
            creation.sessions.db.execute('UPDATE project_space_index SET archived=1 WHERE session_id=?', (creation.sid,))
        else:
            creation.sessions.db.execute(
                'INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,state,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?,?)', (creation.sid, 'late-unknown', 'render', 1, 'unknown', 'stamp', 'stamp'))
        return original(*args, **kwargs)

    monkeypatch.setattr(creation.sessions, '_create_confirmation', change_before_confirmation)
    creation.flow.advance_to_checkpoint(creation.sid, version, 'late-source')
    assert not creation.sessions.pending_confirmations(creation.sid)
    assert not creation.sessions.db.query('SELECT * FROM tasks')


@pytest.mark.parametrize('changed', ['cancel', 'manifest', 'archive', 'submission'])
def test_checkpoint_review_revalidates_scan_effect_after_io(creation, monkeypatch, changed):
    from test_creation_flow_recovery import setup_scan

    save_brief(creation)
    scans = setup_scan(creation, monkeypatch)
    original = creation.sessions.ctx.assets.scan_directory

    def change_during_scan(*args, **kwargs):
        result = original(*args, **kwargs)
        if changed == 'cancel':
            assert creation.sessions.cancel(creation.sid)['requested']
        elif changed == 'manifest':
            creation.sessions._store_manifest(creation.sid, {'files': []})
        elif changed == 'archive':
            creation.sessions.db.execute('UPDATE project_space_index SET archived=1 WHERE session_id=?', (creation.sid,))
        else:
            creation.sessions.db.execute(
                'INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,state,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?,?)', (creation.sid, 'scan-unknown', 'render', 0, 'unknown', 'stamp', 'stamp'))
        return result

    monkeypatch.setattr(creation.sessions.ctx.assets, 'scan_directory', change_during_scan)
    version = creation.flow.snapshot(creation.sid)['source_version']
    creation.flow.advance_to_checkpoint(creation.sid, version, 'scan-boundary')
    assert len(scans) == 1
    assert not creation.sessions.manifest(creation.sid)['assets']
    assert creation.sessions.current_plan(creation.sid) is None
    assert not creation.sessions.pending_confirmations(creation.sid)


def test_checkpoint_review_pending_chain_rejects_new_request_after_restart(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    lose_first_step_response(creation, monkeypatch)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'original-chain')
    restart(creation)
    current = creation.flow.snapshot(creation.sid)['source_version']
    with pytest.raises(SessionError) as failure:
        creation.flow.advance_to_checkpoint(creation.sid, current, 'replacement-chain')
    assert failure.value.code == 'E_CREATION_UNKNOWN'
    assert not creation.sessions.pending_confirmations(creation.sid)
    assert len(creation.sessions.db.query("SELECT 1 FROM agent_session_idempotency WHERE key LIKE 'creation_chain:%'")) == 1


def test_checkpoint_review_legacy_child_receipt_resumes_once(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    lose_first_step_response(creation, monkeypatch)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'legacy-chain')
    creation.sessions.db.execute(
        "UPDATE agent_session_idempotency SET result=json_remove(result,'$.child_namespace') WHERE key=?",
        ('creation_chain:legacy-chain',))
    creation.sessions.db.execute('UPDATE agent_session_idempotency SET key=? WHERE key=?',
        ('creation:legacy-chain_step_0', 'creation:checkpoint:legacy-chain_step_0'))
    restart(creation)
    response = creation.flow.advance_to_checkpoint(creation.sid, version, 'legacy-chain')
    assert response['actions'] == ['propose_plan', 'preview']
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 1
    assert len(creation.sessions.pending_confirmations(creation.sid)) == 1


@pytest.mark.parametrize('keep_run_id', [False, True])
def test_checkpoint_review_legacy_receipt_ownership_is_verified(creation, monkeypatch, keep_run_id):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    lose_first_step_response(creation, monkeypatch)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'legacy-owner')
    creation.sessions.db.execute(
        "UPDATE agent_session_idempotency SET result=json_remove(result,'$.child_namespace') WHERE key=?",
        ('creation_chain:legacy-owner',))
    creation.sessions.db.execute('UPDATE agent_session_idempotency SET key=? WHERE key=?',
        ('creation:legacy-owner_step_0', 'creation:checkpoint:legacy-owner_step_0'))
    if not keep_run_id:
        creation.sessions.db.execute(
            "UPDATE agent_session_idempotency SET result=json_remove(result,'$.run_id') WHERE key=?",
            ('creation:legacy-owner_step_0',))
    restart(creation)
    response = creation.flow.advance_to_checkpoint(creation.sid, version, 'legacy-owner')
    assert response['actions'] == ['propose_plan', 'preview']
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 1
    assert len(creation.sessions.pending_confirmations(creation.sid)) == 1


@pytest.mark.parametrize('request_id', ['repeat', 'long-' + 'a' * 91])
def test_checkpoint_review_replay_checks_initial_version(creation, request_id):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    response = creation.flow.advance_to_checkpoint(creation.sid, version, request_id)
    current = creation.flow.snapshot(creation.sid)['source_version']
    with pytest.raises(SessionError) as failure:
        creation.flow.advance_to_checkpoint(creation.sid, current, request_id)
    assert failure.value.code == 'E_CREATION_IDEMPOTENCY'
    replay = creation.flow.advance_to_checkpoint(creation.sid, version, request_id)
    assert replay['actions'] == response['actions']
    assert len(creation.sessions.pending_confirmations(creation.sid)) == 1
