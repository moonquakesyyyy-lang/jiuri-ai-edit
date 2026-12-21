"""Read-only review reproductions for sentence source integrity at confirmation."""
import os
from pathlib import Path

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.sentence_edit import SentenceEditService
from test_creation_flow_safety import creation


TEXT = '1\n00:00:01,000 --> 00:00:03,000\n翻页阅读\n'


def sentence_plan(creation):
    sessions, sid = creation.sessions, creation.sid
    sentences = SentenceEditService(sessions)
    document = sentences.save(sid, 'asset-safety', {
        'text': TEXT, 'base_revision': 0, 'client_request_id': 'review-save'})
    result = sentences.plan(sid, {
        'selection_version': sentences.snapshot(sid)['selection_version'],
        'base_plan_revision': 0, 'client_request_id': 'review-plan',
        'selections': [{'asset_id': 'asset-safety', 'revision': document['revision'],
                        'cue_id': document['cues'][0]['cue_id']}]})
    return sessions, sid, result['plan'], document


def replace_contents_preserving_stat(path):
    before = path.stat()
    original = path.read_bytes()
    replacement = bytes((value ^ 0xFF) for value in original)
    path.write_bytes(replacement)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert path.read_bytes() != original


def test_same_size_content_change_with_restored_mtime_is_rejected(creation):
    sessions, sid, plan, document = sentence_plan(creation)
    path = document['source_fingerprint']['path']
    replace_contents_preserving_stat(Path(path))
    checked = sessions.validate_plan(sid, plan)
    assert not checked['ok'], checked
    assert not next(item for item in checked['checks'] if item['name'] == 'sentence_binding')['ok']


@pytest.mark.parametrize('change', ['same_stat', 'different_size'])
@pytest.mark.parametrize('action', ['start_render', 'render_preview'])
def test_confirmation_rejects_changed_sentence_source(creation, monkeypatch, change, action):
    sessions, sid, plan, document = sentence_plan(creation)
    prepared = sessions.call_tool(sid, action, {'plan_revision': plan['revision']}, origin='ui')
    assert prepared['ok'], prepared
    confirmation = prepared['result']['confirmation']
    source = Path(document['source_fingerprint']['path'])
    if change == 'same_stat':
        replace_contents_preserving_stat(source)
    else:
        source.write_bytes(source.read_bytes() + b'changed source')
        assert not sessions.validate_plan(sid, plan)['ok']
    submitted = []

    def capture(session_id, request, kind, revision, confirmation_id=''):
        submitted.append((session_id, request, kind, revision, confirmation_id))
        return {'task_id': 'task-review', 'state': 'queued', 'client_request_id': request['client_request_id']}

    monkeypatch.setattr(sessions, '_submit_request', capture)
    with pytest.raises(SessionError) as blocked:
        sessions.confirm(sid, confirmation['confirmation_id'], 'approve',
                         confirmation['digest'], origin='ui')
    assert blocked.value.code in ('E_PLAN_INVALID', 'E_SENTENCE_STALE', 'E_SENTENCE_SOURCE')
    assert not submitted
    row = sessions._confirmation_row(sid, confirmation['confirmation_id'])
    assert row['state'] in ('pending', 'stale')
    assert not sessions.db.query('SELECT * FROM tasks')
    assert not sessions.db.query('SELECT * FROM agent_submission_intents')


def test_explicit_preview_rechecks_binding_after_prepare_validation(creation, monkeypatch):
    sessions, sid, plan, document = sentence_plan(creation)
    original_validate = sessions.validate_plan

    def validate_then_replace(session_id, candidate=None):
        result = original_validate(session_id, candidate)
        assert result['ok']
        replace_contents_preserving_stat(Path(document['source_fingerprint']['path']))
        return result

    monkeypatch.setattr(sessions, 'validate_plan', validate_then_replace)
    result = sessions.call_tool(sid, 'render_preview', {'explicit': True}, origin='ui')
    assert not result['ok']
    assert result['result']['code'] == 'E_SENTENCE_STALE'
    assert not sessions.db.query('SELECT * FROM agent_submission_intents')
    assert not sessions.db.query('SELECT * FROM tasks')


@pytest.mark.parametrize('change', ['source', 'document', 'mapping'])
def test_retry_snapshot_rechecks_sentence_binding_at_confirmation(creation, monkeypatch, change):
    from copy import deepcopy
    import json

    from jiuri.agent_session_service import _digest

    sessions, sid, plan, document = sentence_plan(creation)
    request = sessions._task_request(sessions._row(sid), plan, 'render')
    task = {'task_id': 'task-interrupted', 'request': request, 'output_dir': request['output_dir']}
    intent = {'plan_revision': plan['revision'], 'confirmation_id': '', 'kind': 'render'}
    monkeypatch.setattr(sessions, '_retry_source', lambda session_id, task_id: (deepcopy(task), dict(intent)))
    payload, _, _ = sessions._retry_context(sid, task['task_id'])
    assert payload['source_request_digest'] == _digest(request)
    confirmation = sessions._create_confirmation(sid, '', 'retry_execution', payload)
    if change == 'source':
        replace_contents_preserving_stat(Path(document['source_fingerprint']['path']))
    elif change == 'document':
        document['cues'][0]['text'] = 'updated sentence'
        sessions.db.execute('UPDATE agent_sentence_documents SET document_json=? WHERE session_id=?',
                            (json.dumps(document), sid))
    else:
        plan['shots'][0]['source_start_seconds'] += .25
        sessions.db.execute('UPDATE agent_session_plans SET plan=? WHERE session_id=?',
                            (json.dumps(plan), sid))
    with pytest.raises(SessionError) as blocked:
        sessions.confirm(sid, confirmation['confirmation_id'], 'approve', confirmation['digest'], origin='ui')
    assert blocked.value.code == 'E_PLAN_INVALID'
    assert sessions._confirmation_row(sid, confirmation['confirmation_id'])['state'] == 'pending'
    assert not sessions.db.query('SELECT * FROM agent_submission_intents')
    assert not sessions.db.query('SELECT * FROM tasks')


def test_sentence_revision_history_copy_and_idempotent_replay_are_read_only(creation):
    import json

    from jiuri.project_copy_service import ProjectCopyService
    from jiuri.project_space_service import ProjectSpaceService
    from jiuri.sentence_edit import digest

    sessions, sid = creation.sessions, creation.sid
    service = SentenceEditService(sessions)
    first_text = '1\n00:00:01,000 --> 00:00:03,000\n第一版选句\n'
    second_text = '1\n00:00:04,000 --> 00:00:06,000\n第二版选句\n'
    first = service.save(sid, 'asset-safety', {
        'text': first_text, 'base_revision': 0, 'client_request_id': 'history-save-1'})
    save_replay_changes = sessions.db._conn.total_changes
    assert service.save(sid, 'asset-safety', {
        'text': first_text, 'base_revision': 0, 'client_request_id': 'history-save-1'}) == first
    assert sessions.db._conn.total_changes == save_replay_changes
    selection = {'asset_id': 'asset-safety', 'revision': 1, 'cue_id': first['cues'][0]['cue_id']}
    first_payload = {'selection_version': service.snapshot(sid)['selection_version'],
        'base_plan_revision': 0, 'client_request_id': 'history-plan-1', 'selections': [selection]}
    first_plan = service.plan(sid, first_payload)['plan']
    second = service.save(sid, 'asset-safety', {
        'text': second_text, 'base_revision': 1, 'client_request_id': 'history-save-2'})
    assert second['revision'] == 2
    assert service.document(sid, 'asset-safety')['revision'] == 2
    assert [item['revision'] for item in service.snapshot(sid)['documents']] == [2]
    save_replay_changes = sessions.db._conn.total_changes
    assert service.save(sid, 'asset-safety', {
        'text': first_text, 'base_revision': 0, 'client_request_id': 'history-save-1'}) == first
    assert service.document(sid, 'asset-safety') == second
    assert service.save(sid, 'asset-safety', {
        'text': second_text, 'base_revision': 1, 'client_request_id': 'history-save-2'}) == second
    assert sessions.db._conn.total_changes == save_replay_changes
    changes_before_plan_replay = sessions.db._conn.total_changes
    assert service.plan(sid, first_payload)['plan'] == first_plan
    assert sessions.db._conn.total_changes == changes_before_plan_replay

    second_payload = {'selection_version': service.snapshot(sid)['selection_version'],
        'base_plan_revision': first_plan['revision'], 'replace_existing_plan': True,
        'client_request_id': 'history-plan-2', 'selections': [
            {'asset_id': 'asset-safety', 'revision': 2, 'cue_id': second['cues'][0]['cue_id']}]}
    second_plan = service.plan(sid, second_payload)['plan']
    copier = ProjectCopyService(sessions.ctx)
    projects = ProjectSpaceService(sessions.ctx, sessions)
    copied = copier.copy(sid, {'base_revision': projects._row(sid)['index_revision'],
        'source_version': copier.version(sid), 'client_request_id': 'copy-history'})
    target = copied['session_id']
    copied_rows = sessions.db.query(
        'SELECT revision,document_json FROM agent_sentence_documents WHERE session_id=? ORDER BY revision',
        (target,))
    assert [row['revision'] for row in copied_rows] == [1, 2]
    copied_documents = {row['revision']: json.loads(row['document_json']) for row in copied_rows}
    copied_first_plan = sessions.plan_at(target, first_plan['revision'])
    first_binding = copied_first_plan['source']['sentence_binding']
    assert first_binding['documents'] == [{'asset_id': 'asset-safety', 'revision': 1,
                                           'digest': digest(copied_documents[1])}]
    assert digest(copied_documents[1]) == first_binding['documents'][0]['digest']
    copied_plan = sessions.current_plan(target)
    binding = copied_plan['source']['sentence_binding']
    assert copied_plan['revision'] == second_plan['revision']
    assert binding['documents'] == [{'asset_id': 'asset-safety', 'revision': 2,
                                     'digest': digest(copied_documents[2])}]
    assert sessions.validate_plan(target)['ok']
    with pytest.raises(SessionError) as stale:
        from jiuri.sentence_edit import validate_binding
        validate_binding(sessions, target, first_plan)
    assert stale.value.code == 'E_SENTENCE_STALE'


@pytest.mark.parametrize('state', ['busy', 'archived'])
def test_sentence_writes_obey_busy_and_archive_gates_without_writes(creation, state):
    from jiuri.project_space_service import ProjectSpaceService

    sessions, sid = creation.sessions, creation.sid
    sentences = SentenceEditService(sessions)
    projects = ProjectSpaceService(sessions.ctx, sessions)
    if state == 'busy':
        sessions._active[sid] = 'run-review'
    else:
        row = projects._row(sid)
        projects.archive(sid, True, row['index_revision'])
    before = sessions.db._conn.total_changes
    with pytest.raises(SessionError) as blocked:
        sentences.save(sid, 'asset-safety', {
            'text': TEXT, 'base_revision': 0, 'client_request_id': f'blocked-{state}'})
    assert blocked.value.code == 'E_SENTENCE_BUSY'
    assert sessions.db._conn.total_changes == before


@pytest.mark.parametrize('state', ['busy', 'archived'])
def test_existing_receipts_replay_without_writes_when_project_is_busy_or_archived(creation, state):
    from jiuri.project_space_service import ProjectSpaceService

    sessions, sid, plan, document = sentence_plan(creation)
    sentences = SentenceEditService(sessions)
    payload = {'selection_version': sentences.snapshot(sid)['selection_version'],
        'base_plan_revision': 0, 'client_request_id': 'review-plan', 'selections': [
            {'asset_id': 'asset-safety', 'revision': 1, 'cue_id': document['cues'][0]['cue_id']}]}
    if state == 'busy':
        sessions._active[sid] = 'review-active'
    else:
        projects = ProjectSpaceService(sessions.ctx, sessions)
        projects.archive(sid, True, projects._row(sid)['index_revision'])
    before = sessions.db._conn.total_changes
    assert sentences.save(sid, 'asset-safety', {
        'text': TEXT, 'base_revision': 0, 'client_request_id': 'review-save'}) == document
    assert sentences.plan(sid, payload)['plan'] == plan
    assert sessions.db._conn.total_changes == before


def test_concurrent_saves_use_cas_and_rejected_request_does_not_write(creation):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    sessions, sid = creation.sessions, creation.sid
    sentences = SentenceEditService(sessions)
    barrier = threading.Barrier(2)

    def save(request_id):
        barrier.wait(timeout=10)
        try:
            return sentences.save(sid, 'asset-safety', {
                'text': TEXT, 'base_revision': 0, 'client_request_id': request_id})
        except SessionError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(save, request_id) for request_id in ('cas-first', 'cas-second')]
        results = [future.result(timeout=20) for future in futures]
    assert sum(isinstance(result, dict) for result in results) == 1
    assert 'E_SENTENCE_REVISION' in results
    assert len(sessions.db.query('SELECT * FROM agent_sentence_documents')) == 1
    assert len(sessions.db.query('SELECT * FROM agent_session_idempotency')) == 1


def test_copy_delete_removes_all_sentence_revisions_only_from_target(creation):
    from jiuri.project_copy_service import ProjectCopyService
    from jiuri.project_space_service import ProjectSpaceService

    sessions, sid, plan, document = sentence_plan(creation)
    sentences = SentenceEditService(sessions)
    sentences.save(sid, 'asset-safety', {
        'text': TEXT, 'base_revision': 1, 'client_request_id': 'delete-save-2'})
    projects = ProjectSpaceService(sessions.ctx, sessions)
    copier = ProjectCopyService(sessions.ctx)
    target = copier.copy(sid, {'base_revision': projects._row(sid)['index_revision'],
        'source_version': copier.version(sid), 'client_request_id': 'copy-for-delete'})['session_id']
    assert len(sessions.db.query('SELECT * FROM agent_sentence_documents WHERE session_id=?', (target,))) == 2
    projects.delete(target, projects._row(target)['index_revision'], 'delete-copied')
    assert not sessions.db.query('SELECT * FROM agent_sentence_documents WHERE session_id=?', (target,))
    assert len(sessions.db.query('SELECT * FROM agent_sentence_documents WHERE session_id=?', (sid,))) == 2
    before = sessions.db._conn.total_changes
    assert projects.delete(target, 1, 'delete-copied')['replay']
    assert sessions.db._conn.total_changes == before
