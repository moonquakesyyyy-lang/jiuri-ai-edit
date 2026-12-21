import copy
from pathlib import Path

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.sentence_edit import SentenceEditService, validate_binding
from test_creation_flow_safety import creation


TEXT = '1\n00:00:01,000 --> 00:00:03,000\n有漫画有思维导图\n\n2\n00:00:04,000 --> 00:00:06,000\n翻页阅读看清楚\n'


def setup(creation):
    service = SentenceEditService(creation.sessions)
    doc = service.save(creation.sid, 'asset-safety', {'text': TEXT, 'base_revision': 0, 'client_request_id': 'save-one'})
    payload = {'selection_version': service.snapshot(creation.sid)['selection_version'],
               'base_plan_revision': 0, 'client_request_id': 'plan-one', 'selections': [
                   {'asset_id': doc['asset_id'], 'revision': 1, 'cue_id': cue['cue_id']}
                   for cue in reversed(doc['cues'])]}
    return service, doc, payload


def test_sentence_order_plan_replay_and_confirmation(creation):
    service, doc, payload = setup(creation)
    result = service.plan(creation.sid, payload)
    assert result['plan']['generated_by'] == 'manual'
    assert [shot['source_start_seconds'] for shot in result['plan']['shots']] == [4, 1]
    assert result['plan']['options']['target_duration_seconds'] == 4
    assert service.plan(creation.sid, payload) == result
    assert len(creation.sessions.db.query('SELECT * FROM agent_session_plans')) == 1
    prepared = creation.sessions.call_tool(creation.sid, 'render_preview', {'explicit': False}, origin='ui')
    assert prepared['result']['requires_confirmation']
    assert not creation.sessions.db.query('SELECT * FROM tasks')


@pytest.mark.parametrize('change', ['revision', 'file', 'shots'])
def test_changed_source_or_plan_invalidates_binding(creation, change):
    service, doc, payload = setup(creation)
    plan = service.plan(creation.sid, payload)['plan']
    if change == 'revision':
        service.save(creation.sid, doc['asset_id'], {'text': TEXT, 'base_revision': 1, 'client_request_id': 'save-two'})
    elif change == 'file':
        Path(doc['source_fingerprint']['path']).write_bytes(b'changed input')
    else:
        plan['shots'][0]['source_start_seconds'] = 4.5
    with pytest.raises(SessionError) as failure:
        validate_binding(creation.sessions, creation.sid, plan)
    assert failure.value.code == 'E_SENTENCE_STALE'


@pytest.mark.parametrize('change', ['duplicate', 'foreign', 'revision', 'version', 'replace'])
def test_selection_rejects_bad_or_stale_inputs(creation, change):
    service, doc, payload = setup(creation)
    if change == 'duplicate':
        payload['selections'].append(copy.deepcopy(payload['selections'][0]))
    elif change == 'foreign':
        payload['selections'][0]['asset_id'] = 'foreign'
    elif change == 'revision':
        payload['selections'][0]['revision'] = 0
    elif change == 'version':
        payload['selection_version'] = 'old'
    else:
        service.plan(creation.sid, payload)
        payload['client_request_id'] = 'plan-two'
        payload['base_plan_revision'] = 1
    with pytest.raises(SessionError):
        service.plan(creation.sid, payload)


def test_save_conflict_and_isolation(creation):
    service, doc, payload = setup(creation)
    with pytest.raises(SessionError):
        service.save(creation.sid, doc['asset_id'], {'text': TEXT, 'base_revision': 0, 'client_request_id': 'save-two'})
    other = creation.sessions.create_session('agent')['session']['session_id']
    assert service.snapshot(other)['documents'] == []
    with pytest.raises(SessionError):
        service.save(other, doc['asset_id'], {'text': TEXT, 'base_revision': 0, 'client_request_id': 'save-one'})


def test_save_replay_rejects_parameter_change(creation):
    service, doc, payload = setup(creation)
    assert service.save(creation.sid, doc['asset_id'], {'text': TEXT, 'base_revision': 0, 'client_request_id': 'save-one'}) == doc
    with pytest.raises(SessionError):
        service.save(creation.sid, doc['asset_id'], {'text': TEXT+'修改', 'base_revision': 0, 'client_request_id': 'save-one'})


def test_old_revisions_preserved_and_latest_selected(creation):
    service, doc, payload = setup(creation)
    second = service.save(creation.sid, doc['asset_id'], {'text': TEXT.replace('漫画', '图片'),
        'base_revision': 1, 'client_request_id': 'save-two'})
    assert second['revision'] == 2
    assert service.snapshot(creation.sid)['documents'] == [second]
    assert len(creation.sessions.db.query('SELECT * FROM agent_sentence_documents')) == 2
    assert service.save(creation.sid, doc['asset_id'], {'text': TEXT, 'base_revision': 0, 'client_request_id': 'save-one'}) == doc


def test_sentence_documents_copy_and_delete(creation):
    from jiuri.project_copy_service import ProjectCopyService
    from jiuri.project_space_service import ProjectSpaceService

    service, doc, payload = setup(creation)
    service.plan(creation.sid, payload)
    copier = ProjectCopyService(creation.sessions.ctx)
    projects = ProjectSpaceService(creation.sessions.ctx, creation.sessions)
    copied = copier.copy(creation.sid, {'base_revision': projects._row(creation.sid)['index_revision'],
        'source_version': copier.version(creation.sid), 'client_request_id': 'copy-sentences'})
    target = copied['session_id']
    assert service.document(target, doc['asset_id']) == doc
    validate_binding(creation.sessions, target, creation.sessions.current_plan(target))
    assert creation.sessions.validate_plan(target)['ok']
