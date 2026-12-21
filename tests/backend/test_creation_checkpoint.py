import pytest

from jiuri.creation_flow import CreationFlowService
from jiuri.agent_session_service import SessionError
from test_creation_flow_safety import creation, save_brief


def test_advances_plan_until_confirmation_and_replays(creation):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    result = creation.flow.advance_to_checkpoint(creation.sid, version, 'checkpoint')
    assert result['actions'] == ['propose_plan', 'preview']
    assert result['flow']['state'] == 'waiting_confirmation'
    assert 'checkpoint_resume' not in result['flow']
    assert len(creation.sessions.pending_confirmations(creation.sid)) == 1
    replay = creation.flow.advance_to_checkpoint(creation.sid, version, 'checkpoint')
    assert replay['actions'] == result['actions']
    assert len(creation.sessions.pending_confirmations(creation.sid)) == 1
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 1
    assert not creation.sessions.db.query('SELECT * FROM tasks')


def test_checkpoint_waits_for_missing_brief(creation):
    flow = creation.flow.snapshot(creation.sid)
    result = creation.flow.advance_to_checkpoint(creation.sid, flow['source_version'], 'missing')
    assert result['actions'] == []
    assert result['stop_reason'] == 'checkpoint'


def test_checkpoint_source_change_rejected(creation):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    save_brief(creation, objective='changed')
    with pytest.raises(SessionError, match='状态已变化'):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'stale')


def test_checkpoint_cancel_after_plan_stops_before_confirmation(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.flow.continue_flow

    def cancel(*args, **kwargs):
        result = original(*args, **kwargs)
        creation.sessions._cancel_flags[creation.sid] = True
        return result

    monkeypatch.setattr(creation.flow, 'continue_flow', cancel)
    result = creation.flow.advance_to_checkpoint(creation.sid, version, 'cancel')
    assert result['stop_reason'] == 'cancelled'
    assert result['actions'] == ['propose_plan']
    assert not creation.sessions.pending_confirmations(creation.sid)


@pytest.mark.parametrize('state', ['pending', 'unknown'])
def test_unknown_submit_never_dispatches_new_steps(creation, monkeypatch, state):
    save_brief(creation)
    creation.sessions.db.execute(
        'INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
        (creation.sid, 'original', 'render', 1, state, 'stamp', 'stamp'))
    monkeypatch.setattr(creation.sessions, 'call_tool', lambda *args, **kwargs: pytest.fail('unexpected tool dispatch'))
    flow = creation.flow.snapshot(creation.sid)
    result = creation.flow.advance_to_checkpoint(creation.sid, flow['source_version'], 'unknown')
    assert not result['actions']
    assert result['flow']['state'] == 'blocked'


def test_busy_session_rejects_chain_without_receipt(creation):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    creation.sessions._active[creation.sid] = 'other-run'
    with pytest.raises(SessionError) as failure:
        creation.flow.advance_to_checkpoint(creation.sid, version, 'busy')
    assert failure.value.code == 'E_SESSION_BUSY'
    assert not creation.sessions.db.query("SELECT 1 FROM agent_session_idempotency WHERE key LIKE 'creation_chain:%'")


def test_checkpoint_restarts_after_response_loss_without_repeating_plan(creation, monkeypatch):
    save_brief(creation)
    version = creation.flow.snapshot(creation.sid)['source_version']
    original = creation.flow.continue_flow

    def lose_response(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('response lost')

    monkeypatch.setattr(creation.flow, 'continue_flow', lose_response)
    with pytest.raises(OSError):
        creation.flow.advance_to_checkpoint(creation.sid, version, 'restart')
    creation.sessions.db.close()
    restarted = creation.reopen()
    flow = CreationFlowService(restarted)
    assert flow.snapshot(creation.sid)['checkpoint_resume'] == {
        'client_request_id': 'restart', 'source_version': version}
    result = flow.advance_to_checkpoint(creation.sid, version, 'restart')
    assert result['actions'] == ['propose_plan', 'preview']
    assert len(restarted.db.query('SELECT * FROM agent_session_plans')) == 1
    assert len(restarted.pending_confirmations(creation.sid)) == 1
