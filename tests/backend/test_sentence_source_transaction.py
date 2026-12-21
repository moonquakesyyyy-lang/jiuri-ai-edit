from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.sentence_edit import SentenceEditService, freeze_sources
from test_creation_flow_safety import creation
from test_sentence_edit import TEXT, setup


def source(creation, asset_id='asset-safety'):
    return Path(creation.sessions.ctx.assets.require(asset_id)['path'])


def change(path, same_stat=True):
    before = path.stat()
    content = path.read_bytes()
    path.write_bytes(bytes(value ^ 255 for value in content) if same_stat else content + b'changed')
    if same_stat:
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def snapshot(creation):
    return {table: [dict(row) for row in creation.sessions.db.query(f'SELECT * FROM {table}')]
            for table in ('agent_sessions', 'agent_sentence_documents', 'agent_session_plans',
                          'agent_session_events', 'agent_session_idempotency')}


@pytest.mark.parametrize('same_stat', [True, False])
def test_save_change_after_persist_rolls_back(creation, monkeypatch, same_stat):
    service = SentenceEditService(creation.sessions)
    before = snapshot(creation)
    original = service.persist

    def persist(*args):
        result = original(*args)
        change(source(creation), same_stat)
        return result

    monkeypatch.setattr(service, 'persist', persist)
    with pytest.raises(SessionError) as error:
        service.save(creation.sid, 'asset-safety', {
            'text': TEXT, 'base_revision': 0, 'client_request_id': 'save-change'})
    assert error.value.code == 'E_SENTENCE_STALE' and error.value.status == 409
    assert snapshot(creation) == before


@pytest.mark.parametrize('stage', ['before_save', 'after_save', 'event', 'receipt'])
@pytest.mark.parametrize('same_stat', [True, False])
def test_plan_change_during_write_rolls_back(creation, monkeypatch, stage, same_stat):
    service, _, payload = setup(creation)
    sessions = creation.sessions
    before = snapshot(creation)
    target = service if stage == 'receipt' else sessions
    method = 'persist' if stage == 'receipt' else ('append_event' if stage == 'event' else '_save_plan')
    original = getattr(target, method)

    def mutate(*args, **kwargs):
        if stage == 'before_save':
            change(source(creation), same_stat)
        result = original(*args, **kwargs)
        if stage != 'before_save':
            change(source(creation), same_stat)
        return result

    monkeypatch.setattr(target, method, mutate)
    with pytest.raises(SessionError) as error:
        service.plan(creation.sid, payload)
    assert error.value.code == 'E_SENTENCE_STALE'
    assert snapshot(creation) == before


def legacy_document(creation, remove_sha=False):
    service, document, payload = setup(creation)
    document.pop('source_binding')
    if remove_sha:
        document['source_fingerprint'].pop('sha256')
    creation.sessions.db.execute('UPDATE agent_sentence_documents SET document_json=? WHERE session_id=?',
                                (json.dumps(document), creation.sid))
    payload['selection_version'] = service.snapshot(creation.sid)['selection_version']
    return service, document, payload


def test_legacy_sha_upgrade_is_verified_and_read_only(creation):
    service, document, payload = legacy_document(creation)
    plan = service.plan(creation.sid, payload)['plan']
    before = snapshot(creation)
    changes = creation.sessions.db._conn.total_changes
    frozen = freeze_sources(creation.sessions, creation.sid, plan, ['asset-safety'])
    assert frozen['asset-safety']['media']['sha256'] == document['source_fingerprint']['sha256']
    assert frozen['asset-safety']['media']['inode'] == source(creation).stat().st_ino
    assert frozen['asset-safety']['kind'] == 'user_declared'
    assert service.document(creation.sid, 'asset-safety') == document
    assert snapshot(creation) == before and creation.sessions.db._conn.total_changes == changes
    frozen['asset-safety']['media']['sha256'] = '0' * 64
    assert freeze_sources(creation.sessions, creation.sid, plan, ['asset-safety'])['asset-safety']['media']['sha256'] != '0' * 64


@pytest.mark.parametrize('field', ['sha256', 'path', 'size', 'mtime_ns'])
def test_legacy_each_fingerprint_field_must_match(creation, field):
    service, document, payload = legacy_document(creation)
    old = document['source_fingerprint'][field]
    document['source_fingerprint'][field] = ('0' * 64 if field == 'sha256' else str(old) + '.other') if isinstance(old, str) else old + 1
    creation.sessions.db.execute('UPDATE agent_sentence_documents SET document_json=? WHERE session_id=?',
                                (json.dumps(document), creation.sid))
    payload['selection_version'] = service.snapshot(creation.sid)['selection_version']
    before = snapshot(creation)
    with pytest.raises(SessionError) as error:
        service.plan(creation.sid, payload)
    assert error.value.code == 'E_SENTENCE_STALE'
    assert snapshot(creation) == before


def test_legacy_missing_sha_blocks_new_plan_but_receipt_replays(creation):
    service, document, payload = setup(creation)
    original = service.plan(creation.sid, payload)
    document.pop('source_binding')
    document['source_fingerprint'].pop('sha256')
    creation.sessions.db.execute('UPDATE agent_sentence_documents SET document_json=? WHERE session_id=?',
                                (json.dumps(document), creation.sid))
    before = snapshot(creation)
    assert service.plan(creation.sid, payload) == original
    fresh = {**payload, 'selection_version': service.snapshot(creation.sid)['selection_version'],
             'base_plan_revision': 1, 'replace_existing_plan': True, 'client_request_id': 'new-plan'}
    with pytest.raises(SessionError) as error:
        service.plan(creation.sid, fresh)
    assert error.value.code == 'E_SENTENCE_SOURCE_UNVERIFIED'
    assert '重新导入' in error.value.message
    assert snapshot(creation) == before


def test_new_binding_is_authoritative_and_stale_binding_cannot_fall_back(creation):
    service, document, payload = setup(creation)
    assert document['source_binding']['media']['sha256'] == document['source_fingerprint']['sha256']
    document['source_binding']['media']['inode'] += 1
    creation.sessions.db.execute('UPDATE agent_sentence_documents SET document_json=? WHERE session_id=?',
                                (json.dumps(document), creation.sid))
    payload['selection_version'] = service.snapshot(creation.sid)['selection_version']
    with pytest.raises(SessionError) as error:
        service.plan(creation.sid, payload)
    assert error.value.code == 'E_SENTENCE_STALE'


def multi_source(creation):
    sessions = creation.sessions
    path = creation.root / 'second.mp4'
    path.write_bytes(b'second media')
    sessions.db.execute('INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,created_at) '
        'VALUES(?,?,?,?,?,?,?,?,?)', ('asset-second', str(path), path.name, 60, 1920, 1080, 30, 1, 'stamp'))
    sessions._store_manifest(creation.sid, {'files': [sessions.ctx.assets.require(identifier)
                             for identifier in ('asset-safety', 'asset-second')]})
    service, document, payload = setup(creation)
    second = service.save(creation.sid, 'asset-second', {'text': TEXT, 'base_revision': 0, 'client_request_id': 'second'})
    payload['selections'].append({'asset_id': 'asset-second', 'revision': 1, 'cue_id': second['cues'][0]['cue_id']})
    payload['selection_version'] = service.snapshot(creation.sid)['selection_version']
    return service, payload


@pytest.mark.parametrize('asset_id', ['asset-safety', 'asset-second'])
def test_multi_source_plan_exit_checks_each_file(creation, monkeypatch, asset_id):
    service, payload = multi_source(creation)
    before = snapshot(creation)
    original = service.persist

    def persist(*args):
        result = original(*args)
        change(source(creation, asset_id))
        return result

    monkeypatch.setattr(service, 'persist', persist)
    with pytest.raises(SessionError) as error:
        service.plan(creation.sid, payload)
    assert error.value.code == 'E_SENTENCE_STALE'
    assert snapshot(creation) == before


def test_freeze_subset_checks_all_document_digests(creation):
    service, payload = multi_source(creation)
    plan = service.plan(creation.sid, payload)['plan']
    assert set(freeze_sources(creation.sessions, creation.sid, plan, ['asset-second'])) == {'asset-second'}
    service.save(creation.sid, 'asset-safety', {'text': TEXT, 'base_revision': 1, 'client_request_id': 'updated'})
    with pytest.raises(SessionError) as error:
        freeze_sources(creation.sessions, creation.sid, plan, ['asset-second'])
    assert error.value.code == 'E_SENTENCE_STALE'


@pytest.mark.parametrize('ids', [[], ['outside'], ['asset-safety', 'asset-safety'], 'asset-safety'])
def test_freeze_rejects_invalid_execution_subset(creation, ids):
    service, _, payload = setup(creation)
    plan = service.plan(creation.sid, payload)['plan']
    with pytest.raises(SessionError) as error:
        freeze_sources(creation.sessions, creation.sid, plan, ids)
    assert error.value.code == 'E_SENTENCE_SCOPE'


@pytest.mark.parametrize('mutation', ['session', 'shot', 'missing_doc', 'digest'])
def test_freeze_validates_plan_binding(creation, mutation):
    service, _, payload = setup(creation)
    plan = deepcopy(service.plan(creation.sid, payload)['plan'])
    binding = plan['source']['sentence_binding']
    if mutation == 'session':
        binding['session_id'] = 'other'
    elif mutation == 'shot':
        plan['shots'][0]['source_start_seconds'] += .1
    elif mutation == 'missing_doc':
        binding['documents'] = []
    else:
        binding['documents'][0]['digest'] = 'wrong'
    with pytest.raises(SessionError) as error:
        freeze_sources(creation.sessions, creation.sid, plan, ['asset-safety'])
    assert error.value.code == 'E_SENTENCE_STALE'


def test_save_replay_after_change_does_not_rebind(creation):
    service, document, _ = setup(creation)
    change(source(creation))
    before = snapshot(creation)
    result = service.save(creation.sid, 'asset-safety', {'text': TEXT, 'base_revision': 0, 'client_request_id': 'save-one'})
    assert result == document
    assert snapshot(creation) == before


def test_legacy_same_stat_change_is_not_claimed(creation):
    service, _, payload = legacy_document(creation)
    change(source(creation))
    before = snapshot(creation)
    with pytest.raises(SessionError) as error:
        service.plan(creation.sid, payload)
    assert error.value.code == 'E_SENTENCE_STALE'
    assert snapshot(creation) == before


def test_freeze_holds_prior_source_until_all_sources_checked(creation, monkeypatch):
    service, payload = multi_source(creation)
    plan = service.plan(creation.sid, payload)['plan']
    original = SentenceEditService.asset
    before = snapshot(creation)

    def lookup(self, sid, asset_id):
        if asset_id == 'asset-second':
            change(source(creation))
        return original(self, sid, asset_id)

    monkeypatch.setattr(SentenceEditService, 'asset', lookup)
    with pytest.raises(SessionError) as error:
        freeze_sources(creation.sessions, creation.sid, plan, ['asset-safety', 'asset-second'])
    assert error.value.code == 'E_SENTENCE_STALE'
    assert snapshot(creation) == before
