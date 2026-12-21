from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from threading import Barrier

import pytest

from jiuri.agent_session_service import SessionError
from jiuri import media_fingerprint
from jiuri.creation_flow import digest
from jiuri.media_fingerprint import (
    MediaFingerprintError, create_source_binding, validate_source_binding,
    verified_source_binding,
)
from jiuri.sentence_edit import SentenceEditService
from jiuri.subtitle_document import SubtitleDocumentError
from test_creation_flow_safety import creation


def source(creation):
    return Path(creation.sessions.ctx.assets.require('asset-safety')['path'])


def cues():
    return [{'cue_id': 'one', 'start': 1.0, 'end': 3.0, 'text': '原字幕'}]


def save(creation, base=0, request='save-one', **kwargs):
    return creation.sessions._subtitle_documents().save(
        creation.sid, 'asset-safety', cues(), base, request, **kwargs)


def payload(base=0, subtitle=1, request='import-one'):
    return {'asset_id': 'asset-safety', 'subtitle_revision': subtitle,
            'base_revision': base, 'client_request_id': request}


def replace_same_stat(path):
    before = path.stat()
    original = path.read_bytes()
    path.write_bytes(bytes(value ^ 255 for value in original))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    assert path.stat().st_mtime_ns == before.st_mtime_ns


def test_binding_contract_and_history_roundtrip(creation):
    first = save(creation)
    binding = first['source_binding']
    assert binding['version'] == 1 and binding['kind'] == 'user_declared'
    assert set(binding['media']) == {'path', 'size_bytes', 'mtime_ns', 'sha256', 'device', 'inode'}
    assert binding['media']['sha256'] == hashlib.sha256(source(creation).read_bytes()).hexdigest()
    assert validate_source_binding(binding, source(creation)) == binding
    second = save(creation, 1, 'save-two')
    documents = creation.sessions._subtitle_documents()
    assert second['source_binding'] == binding
    assert documents.get(creation.sid, 1) == first
    assert documents.get(creation.sid) == second


@pytest.mark.parametrize('same_stat', [False, True])
def test_first_sentence_import_rejects_changed_original_source(creation, same_stat):
    save(creation)
    if same_stat:
        replace_same_stat(source(creation))
    else:
        source(creation).write_bytes(b'changed source')
    db = creation.sessions.db
    before = db._conn.total_changes
    service = SentenceEditService(creation.sessions)
    with pytest.raises(SessionError) as error:
        service.import_subtitle(creation.sid, payload())
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert error.value.status == 409
    assert db._conn.total_changes == before
    assert service.document(creation.sid, 'asset-safety') is None


def test_edit_cannot_rebind_but_existing_receipt_replays(creation):
    first = save(creation)
    replace_same_stat(source(creation))
    before = creation.sessions.db._conn.total_changes
    with pytest.raises(SubtitleDocumentError) as error:
        save(creation, 1, 'edited-after-change')
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert '新建作品' in error.value.message
    assert save(creation) == first
    assert creation.sessions._subtitle_documents().get(creation.sid) == first
    assert creation.sessions.db._conn.total_changes == before


@pytest.mark.parametrize('binding', [None, {}])
def test_legacy_binding_is_not_claimed_by_edit(creation, binding):
    first = save(creation)
    first.pop('source_binding')
    if binding is not None:
        first['source_binding'] = binding
    first['historical_extension'] = {'kept': True}
    creation.sessions.db.execute(
        'UPDATE agent_session_subtitle_revisions SET document_json=? WHERE session_id=?',
        (json.dumps(first), creation.sid))
    documents = creation.sessions._subtitle_documents()
    assert documents.get(creation.sid, 1) == first
    assert save(creation) == first
    replace_same_stat(source(creation))
    if binding is not None:
        with pytest.raises(SubtitleDocumentError) as error:
            save(creation, 1, 'legacy-edit')
        assert error.value.code == 'E_MEDIA_SOURCE_UNVERIFIED'
        return
    edited = save(creation, 1, 'legacy-edit')
    assert edited['source_binding'] is None
    assert edited['historical_extension'] == {'kept': True}
    with pytest.raises(SessionError) as error:
        SentenceEditService(creation.sessions).import_subtitle(creation.sid, payload(subtitle=2))
    assert error.value.code == 'E_MEDIA_SOURCE_UNVERIFIED'
    assert documents.get(creation.sid, 1) == first


def test_internal_transcription_binding_explicitly_updates_source(creation):
    first = save(creation)
    replace_same_stat(source(creation))
    proof = create_source_binding(source(creation), kind='transcription')
    second = save(creation, 1, 'transcription-two', expected_source_binding=proof)
    assert second['source_binding'] == proof
    assert second['source_binding'] != first['source_binding']
    third = save(creation, 2, 'ordinary-edit')
    assert third['source_binding'] == proof
    proof['kind'] = 'user_declared'
    assert creation.sessions._subtitle_documents().get(creation.sid, 2) == second
    with pytest.raises(SubtitleDocumentError) as error:
        save(creation, 1, 'transcription-two', expected_source_binding=proof)
    assert error.value.code == 'E_SUBTITLE_IDEMPOTENCY'


def test_explicit_stale_binding_rejected_and_replay_unchanged(creation):
    proof = create_source_binding(source(creation), kind='transcription')
    first = save(creation, expected_source_binding=proof)
    replace_same_stat(source(creation))
    before = creation.sessions.db._conn.total_changes
    assert save(creation, expected_source_binding=proof) == first
    with pytest.raises(SubtitleDocumentError) as error:
        save(creation, 1, 'stale-proof', expected_source_binding=proof)
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert creation.sessions.db._conn.total_changes == before


def test_import_origin_and_receipt_bind_frozen_subtitle(creation):
    original = save(creation)
    service = SentenceEditService(creation.sessions)
    result = service.import_subtitle(creation.sid, payload())
    assert result['origin'] == {'kind': 'subtitle_document', 'document_id': original['document_id'],
                                'revision': 1, 'digest': digest(original)}
    assert result['source_binding'] == original['source_binding']
    assert result['source_fingerprint']['sha256'] == original['source_binding']['media']['sha256']
    replace_same_stat(source(creation))
    before = creation.sessions.db._conn.total_changes
    assert service.import_subtitle(creation.sid, payload()) == result
    with pytest.raises(SessionError) as error:
        service.import_subtitle(creation.sid, payload(base=1))
    assert error.value.code == 'E_SENTENCE_IDEMPOTENCY'
    assert creation.sessions.db._conn.total_changes == before


@pytest.mark.parametrize('operation', ['subtitle', 'sentence'])
def test_change_during_persist_rolls_back(creation, monkeypatch, operation):
    sessions = creation.sessions
    if operation == 'sentence':
        save(creation)
        service = SentenceEditService(sessions)
        original = service.persist

        def persist(*args):
            result = original(*args)
            replace_same_stat(source(creation))
            return result

        monkeypatch.setattr(service, 'persist', persist)
        call = lambda: service.import_subtitle(creation.sid, payload())
        expected_error = SessionError
    else:
        original = sessions.append_event

        def append(*args, **kwargs):
            result = original(*args, **kwargs)
            replace_same_stat(source(creation))
            return result

        monkeypatch.setattr(sessions, 'append_event', append)
        call = lambda: save(creation)
        expected_error = SubtitleDocumentError
    receipts = sessions.db.query('SELECT * FROM agent_session_idempotency')
    events = sessions.db.query('SELECT * FROM agent_session_events')
    with pytest.raises(expected_error) as error:
        call()
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert sessions.db.query('SELECT * FROM agent_session_idempotency') == receipts
    assert sessions.db.query('SELECT * FROM agent_session_events') == events
    assert not sessions.db.query('SELECT * FROM agent_sentence_documents')
    if operation == 'subtitle':
        assert sessions._subtitle_documents().get(creation.sid) is None


@pytest.mark.parametrize('same_request', [False, True])
def test_concurrent_import_cas_and_idempotency(creation, same_request):
    save(creation)
    service = SentenceEditService(creation.sessions)
    barrier = Barrier(2)

    def attempt(index):
        barrier.wait(timeout=5)
        try:
            return service.import_subtitle(creation.sid, payload(request='same' if same_request else f'import-{index}'))
        except SessionError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [0, 1]))
    if same_request:
        assert results[0] == results[1]
    else:
        assert sum(isinstance(result, dict) for result in results) == 1
        assert 'E_SENTENCE_REVISION' in results
    assert len(creation.sessions.db.query('SELECT * FROM agent_sentence_documents')) == 1
    receipts = creation.sessions.db.query(
        "SELECT * FROM agent_session_idempotency WHERE key LIKE 'sentence-import:%'")
    assert len(receipts) == 1


def test_import_source_cas_rejects_old_subtitle_revision(creation):
    save(creation)
    save(creation, 1, 'save-two')
    before = creation.sessions.db._conn.total_changes
    with pytest.raises(SessionError) as error:
        SentenceEditService(creation.sessions).import_subtitle(creation.sid, payload())
    assert error.value.code == 'E_SENTENCE_SUBTITLE_STALE'
    assert creation.sessions.db._conn.total_changes == before


def test_helper_does_not_expose_paths_and_catches_same_stat_mutation(creation):
    proof = create_source_binding(source(creation))
    with pytest.raises(MediaFingerprintError) as error:
        with verified_source_binding(source(creation), proof):
            replace_same_stat(source(creation))
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert str(source(creation)) not in error.value.message
    assert error.value.status == 409


@pytest.mark.parametrize('field,value', [('version', True), ('kind', 'proven'), ('media', {})])
def test_malformed_binding_is_rejected(creation, field, value):
    proof = create_source_binding(source(creation))
    invalid = deepcopy(proof)
    invalid[field] = value
    with pytest.raises(MediaFingerprintError) as error:
        validate_source_binding(invalid, source(creation))
    assert error.value.code == 'E_MEDIA_SOURCE_BINDING'


def test_helper_detects_same_stat_replacement_identity(creation):
    path = source(creation)
    proof = create_source_binding(path)
    replacement = path.with_suffix('.new')
    replacement.write_bytes(path.read_bytes())
    os.utime(replacement, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
    replacement.replace(path)
    with pytest.raises(MediaFingerprintError) as error:
        validate_source_binding(proof, path)
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'


def test_hash_in_progress_change_is_rejected(creation, monkeypatch):
    original = media_fingerprint._hash
    calls = []

    def changed_hash(stream):
        result = original(stream)
        if not calls:
            calls.append(True)
            replace_same_stat(source(creation))
        return result

    monkeypatch.setattr(media_fingerprint, '_hash', changed_hash)
    with pytest.raises(MediaFingerprintError) as error:
        create_source_binding(source(creation))
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'


def test_hash_timeout_is_sanitized(creation, monkeypatch):
    clock = iter([0, 61])
    monkeypatch.setattr(media_fingerprint.time, 'monotonic', lambda: next(clock))
    with pytest.raises(MediaFingerprintError) as error:
        create_source_binding(source(creation))
    assert error.value.code == 'E_MEDIA_SOURCE_TIMEOUT'
    assert str(source(creation)) not in error.value.message


@pytest.mark.parametrize('path', ['relative.mp4', '//server/share/a.mp4', 'https://example.invalid/a.mp4'])
def test_helper_requires_local_absolute_file(path):
    with pytest.raises(MediaFingerprintError) as error:
        create_source_binding(path)
    assert error.value.code == 'E_MEDIA_SOURCE_UNAVAILABLE'


def test_explicit_binding_obeys_base_cas(creation):
    save(creation)
    proof = create_source_binding(source(creation), kind='transcription')
    before = creation.sessions.db._conn.total_changes
    with pytest.raises(SubtitleDocumentError) as error:
        save(creation, 0, 'stale-cas', expected_source_binding=proof)
    assert error.value.code == 'E_SUBTITLE_REVISION_CONFLICT'
    assert creation.sessions.db._conn.total_changes == before


def test_explicit_binding_can_establish_legacy_source(creation):
    first = save(creation)
    first.pop('source_binding')
    creation.sessions.db.execute(
        'UPDATE agent_session_subtitle_revisions SET document_json=? WHERE session_id=?',
        (json.dumps(first), creation.sid))
    proof = create_source_binding(source(creation), kind='transcription')
    second = save(creation, 1, 'verified-source', expected_source_binding=proof)
    assert second['source_binding'] == proof
    assert creation.sessions._subtitle_documents().get(creation.sid, 1) == first


@pytest.mark.parametrize('field', ['source_binding', 'expected_source_binding', 'origin'])
def test_sentence_payload_cannot_override_provenance(creation, field):
    save(creation)
    before = creation.sessions.db._conn.total_changes
    with pytest.raises(SessionError) as error:
        SentenceEditService(creation.sessions).import_subtitle(
            creation.sid, {**payload(), field: {}})
    assert error.value.code == 'E_SENTENCE_INPUT'
    assert creation.sessions.db._conn.total_changes == before
