import pytest

from jiuri.agent_session_service import SessionError
from jiuri.sentence_edit import SentenceEditService
from test_creation_flow_safety import creation


def seed(creation):
    document = creation.sessions._subtitle_documents().save(creation.sid, 'asset-safety', [
        {'cue_id': 'one', 'start': 1.2, 'end': 3.4, 'text': '图书阅读第一句'},
        {'cue_id': 'two', 'start': 5.0, 'end': 7.0, 'text': '图书阅读第二句'},
    ], 0, 'original-subtitle')
    payload = {'asset_id': 'asset-safety', 'subtitle_revision': document['revision'],
               'base_revision': 0, 'client_request_id': 'import-one'}
    return SentenceEditService(creation.sessions), payload, document


def test_import_preserves_text_time_and_idempotency(creation):
    service, payload, original = seed(creation)
    result = service.import_subtitle(creation.sid, payload)
    assert [(cue['start'], cue['end'], cue['text']) for cue in result['cues']] == [
        (cue['start'], cue['end'], cue['text']) for cue in original['cues']]
    assert result['revision'] == 1
    before = creation.sessions.db._conn.total_changes
    assert service.import_subtitle(creation.sid, payload) == result
    assert creation.sessions.db._conn.total_changes == before
    assert creation.sessions._subtitle_documents().get(creation.sid) == original


@pytest.mark.parametrize('change', ['asset', 'subtitle_revision', 'base_revision', 'busy', 'foreign'])
def test_import_rejects_stale_or_foreign_state_without_writes(creation, change):
    service, payload, original = seed(creation)
    sid = creation.sid
    if change == 'asset':
        payload['asset_id'] = 'outside'
    elif change == 'subtitle_revision':
        payload['subtitle_revision'] = 0
    elif change == 'base_revision':
        payload['base_revision'] = 1
    elif change == 'busy':
        creation.sessions._active[sid] = 'busy'
    else:
        sid = creation.sessions.create_session('agent')['session']['session_id']
    before = creation.sessions.db._conn.total_changes
    with pytest.raises(SessionError):
        service.import_subtitle(sid, payload)
    assert creation.sessions.db._conn.total_changes == before
    assert service.snapshot(creation.sid)['documents'] == []


def test_request_id_change_requires_new_receipt(creation):
    service, payload, original = seed(creation)
    service.import_subtitle(creation.sid, payload)
    with pytest.raises(SessionError) as error:
        service.import_subtitle(creation.sid, {**payload, 'base_revision': 1})
    assert error.value.code == 'E_SENTENCE_IDEMPOTENCY'


def test_new_source_revision_requires_fresh_import(creation):
    service, payload, original = seed(creation)
    result = service.import_subtitle(creation.sid, payload)
    creation.sessions._subtitle_documents().save(creation.sid, 'asset-safety', [
        {'cue_id': 'one', 'start': 1.2, 'end': 3.4, 'text': '修正后的第一句'}], 1, 'subtitle-two')
    assert service.import_subtitle(creation.sid, payload) == result
    with pytest.raises(SessionError):
        service.import_subtitle(creation.sid, {**payload, 'base_revision': 1, 'client_request_id': 'stale-two'})
    updated = service.import_subtitle(creation.sid, {**payload, 'subtitle_revision': 2, 'base_revision': 1, 'client_request_id': 'fresh-two'})
    assert updated['revision'] == 2 and updated['cues'][0]['text'] == '修正后的第一句'
