from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuri.agent_session_service import SessionError, _digest
from jiuri.engine.ffmpeg import EngineError
from jiuri.engine.replicate import run_replicate
from test_creation_flow_safety import creation
from test_sentence_edit_review import sentence_plan, replace_contents_preserving_stat


@pytest.fixture
def retry(creation, monkeypatch):
    sessions, sid, plan, document = sentence_plan(creation)
    request = sessions._task_request(sessions._row(sid), plan, 'render')
    task = {'task_id': 'interrupted', 'request': request, 'output_dir': request['output_dir']}
    intent = {'plan_revision': plan['revision'], 'confirmation_id': '', 'kind': 'render'}
    monkeypatch.setattr(sessions, '_retry_source', lambda *args: (deepcopy(task), dict(intent)))
    monkeypatch.setattr(sessions, '_retry_existing', lambda *args: None)
    return SimpleNamespace(sessions=sessions, sid=sid, plan=plan, document=document,
                           request=request, task=task, intent=intent)


def rows(retry):
    return {table: [dict(row) for row in retry.sessions.db.query(f'SELECT * FROM {table}')]
            for table in ('agent_session_confirmations', 'agent_submission_intents', 'tasks')}


def legacy_payload(retry):
    data = retry.sessions._row(retry.sid)
    return {'source_task_id': 'interrupted', 'kind': 'render', 'plan_revision': retry.plan['revision'],
            'plan_digest': _digest(retry.plan), 'asset_manifest_revision': data['asset_manifest_revision'],
            'manifest_digest': _digest(data.get('asset_manifest') or {}),
            'output_dir': retry.request['output_dir'], 'source_request': deepcopy(retry.request),
            'source_request_digest': _digest(retry.request),
            'client_request_id': f'agsess:{retry.sid}:retry:interrupted'}


def test_legacy_sentence_prepare_has_no_writes(retry):
    retry.request.pop('sentence_sources')
    before = rows(retry)
    with pytest.raises(SessionError) as error:
        retry.sessions._tool_retry_execution(retry.sid, {'task_id': 'interrupted'}, '')
    assert error.value.code == 'E_SENTENCE_SOURCE_UNVERIFIED' and error.value.status == 409
    assert '重新预览并确认' in error.value.message
    assert rows(retry) == before
    assert 'sentence_sources' not in retry.request


def test_old_pending_confirmation_is_blocked_at_claim(retry):
    retry.request.pop('sentence_sources')
    confirmation = retry.sessions._create_confirmation(retry.sid, '', 'retry_execution', legacy_payload(retry))
    before = rows(retry)
    with pytest.raises(SessionError) as error:
        retry.sessions.confirm(retry.sid, confirmation['confirmation_id'], 'approve', confirmation['digest'], origin='ui')
    assert error.value.code == 'E_SENTENCE_SOURCE_UNVERIFIED'
    assert rows(retry) == before


@pytest.mark.parametrize('mutation', ['null', 'empty_sources', 'mapping', 'missing_asset', 'shape', 'wrong_type'])
def test_invalid_existing_proof_has_no_writes(retry, mutation):
    proof = retry.request['sentence_sources']
    if mutation == 'null':
        retry.request['sentence_sources'] = None
    elif mutation == 'empty_sources':
        proof['sources'] = {}
    elif mutation == 'mapping':
        proof['mapping_digest'] = '0' * 64
    elif mutation == 'missing_asset':
        retry.request['inputs']['asset_ids'].append('outside')
    elif mutation == 'shape':
        next(iter(proof['sources'].values()))['media'].pop('sha256')
    else:
        retry.request['type'] = 'mix'
    before = rows(retry)
    with pytest.raises(SessionError) as error:
        retry.sessions._tool_retry_execution(retry.sid, {'task_id': 'interrupted'}, '')
    assert error.value.code == 'E_SENTENCE_SOURCE_UNVERIFIED' and error.value.status == 409
    assert rows(retry) == before


def test_valid_retry_keeps_proof_and_rejects_queue_change(retry, monkeypatch):
    original = deepcopy(retry.request)
    pending = retry.sessions._tool_retry_execution(retry.sid, {'task_id': 'interrupted'}, '')
    confirmation = pending['confirmation']
    manager = retry.sessions.ctx.manager
    manager.store = SimpleNamespace(get_by_client_request=lambda key: None)
    row = retry.sessions._confirmation_row(retry.sid, confirmation['confirmation_id'])
    with retry.sessions.db.transaction():
        claimed = retry.sessions._claim_approve(retry.sid, confirmation['confirmation_id'], row,
            confirmation['args'], retry.sessions._row(retry.sid))
    expected = {**original, 'client_request_id': confirmation['args']['client_request_id']}
    assert claimed['request'] == expected
    assert retry.request == original
    replace_contents_preserving_stat(Path(retry.document['source_fingerprint']['path']))
    from jiuri.engine.base import Ctx
    from jiuri.engine import replicate
    render = Mock(side_effect=AssertionError('must not render changed source'))
    monkeypatch.setattr(replicate, 'render_plan', render)
    context = Ctx(task_id='retry_child', runner=Mock(), assets=retry.sessions.ctx.assets,
                  emit=lambda *args: None, log=lambda *args: None,
                  work_dir=Path(retry.request['output_dir']).parent / 'work')
    with pytest.raises(EngineError):
        run_replicate(context, claimed['request'])
    render.assert_not_called()


@pytest.mark.parametrize('state', ['existing', 'unknown'])
def test_existing_child_recovery_skips_new_submission(retry, monkeypatch, state):
    retry.request.pop('sentence_sources')
    recovered = {'task_id': 'existing-child', 'created': False} if state == 'existing' else {
        'state': 'unknown', 'found': False}
    monkeypatch.setattr(retry.sessions, '_retry_existing', lambda *args: recovered)
    before = rows(retry)
    result = retry.sessions._tool_retry_execution(retry.sid, {'task_id': 'interrupted'}, '')
    assert result == recovered
    assert rows(retry) == before
