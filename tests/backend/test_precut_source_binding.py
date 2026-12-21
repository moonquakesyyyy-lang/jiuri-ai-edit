from copy import deepcopy
import json
import os

import pytest

from jiuri.agent_session_service import SessionError
from jiuri.precut_document import PrecutDocumentError
from jiuri.precut_plan import prepare_precut_plan, preview_precut_mapping
from jiuri.precut_semantic import subtitle_binding
from tests.backend.test_precut_plan import env, plan_media, args, cross_subtitle


def replace_same_stat(source):
    previous = source.stat()
    payload = bytearray(source.read_bytes())
    payload[-1] ^= 1
    source.write_bytes(payload)
    os.utime(source, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert source.stat().st_size == previous.st_size
    assert source.stat().st_mtime_ns == previous.st_mtime_ns


def test_detect_rejects_same_stat_replacement_during_scan(env, monkeypatch):
    import jiuri.precut_document as documents

    def scan(*values, **kwargs):
        replace_same_stat(env.source)
        return [{'start': 2, 'end': 3}]

    monkeypatch.setattr(documents, '_detect_silence', scan)
    with pytest.raises(PrecutDocumentError):
        env.documents.detect(env.sid, env.asset['asset_id'], -35, .3, 0, env.doc['revision'], 'replace-scan')
    assert env.documents.get(env.sid)['revision'] == env.doc['revision']


def test_decision_preserves_original_binding_and_prepare_refuses_replacement(env):
    binding = deepcopy(env.doc['source_binding'])
    replace_same_stat(env.source)
    updated = env.documents.decide(env.sid, env.doc['revision'], [], 'same-evidence')
    assert updated['source_binding'] == binding
    with pytest.raises(PrecutDocumentError):
        prepare_precut_plan(env.ss, env.sid, args(env, base_revision=updated['revision']))


def test_old_subtitle_cannot_bind_to_redetected_source(env):
    cross_subtitle(env)
    replace_same_stat(env.source)
    detected = env.documents.detect(env.sid, env.asset['asset_id'], -35, .3, 0, env.doc['revision'], 'redetect')
    with pytest.raises(PrecutDocumentError):
        preview_precut_mapping(env.ss, env.sid, {'revision': detected['revision'], 'subtitle_revision': 1})
    with pytest.raises(PrecutDocumentError):
        env.ss._semantic_reviews()._context(env.sid, env.asset['asset_id'], 1, detected['revision'])


def test_legacy_candidate_requires_redetection_and_decision_keeps_missing_binding(env):
    legacy = deepcopy(env.doc)
    legacy.pop('source_binding')
    env.db.execute('UPDATE agent_session_precut_revisions SET document_json=? WHERE session_id=? AND revision=?',
                   (json.dumps(legacy), env.sid, legacy['revision']))
    updated = env.documents.decide(env.sid, legacy['revision'], [], 'legacy-edit')
    assert 'source_binding' not in updated
    with pytest.raises(PrecutDocumentError) as failure:
        prepare_precut_plan(env.ss, env.sid, args(env, base_revision=updated['revision']))
    assert failure.value.code == 'E_PRECUT_SOURCE_UNVERIFIED'


def test_historical_plan_receipt_replays_after_replacement(env):
    request = args(env)
    original = prepare_precut_plan(env.ss, env.sid, request)
    replace_same_stat(env.source)
    assert prepare_precut_plan(env.ss, env.sid, request) == original
    assert env.documents.detect(env.sid, env.asset['asset_id'], -35, .3, 0, 0, 'detect')['revision'] == 1


@pytest.mark.parametrize('action', ['request', 'preview', 'render'])
def test_prepared_plan_rechecks_before_confirmation_and_request(env, action):
    plan = prepare_precut_plan(env.ss, env.sid, args(env))['plan']
    replace_same_stat(env.source)
    with pytest.raises(SessionError):
        if action == 'request':
            env.ss._task_request(env.ss._row(env.sid), plan, 'render')
        elif action == 'preview':
            env.ss._tool_render_preview(env.sid, {'explicit': False}, 'test')
        else:
            env.ss._tool_start_render(env.sid, {}, 'test')
    assert env.ss.pending_confirmations(env.sid) == []


def test_semantic_subtitle_digest_includes_source_binding(env):
    subtitle = cross_subtitle(env)
    original = subtitle_binding(subtitle)
    changed = deepcopy(subtitle)
    changed['source_binding']['media']['sha256'] = '0' * 64
    assert subtitle_binding(changed) != original


def test_prepare_rolls_back_when_source_changes_during_plan_save(env, monkeypatch):
    original = env.ss._save_plan

    def changed(*values, **kwargs):
        result = original(*values, **kwargs)
        replace_same_stat(env.source)
        return result

    monkeypatch.setattr(env.ss, '_save_plan', changed)
    with pytest.raises(PrecutDocumentError):
        prepare_precut_plan(env.ss, env.sid, args(env))
    assert env.ss.current_plan(env.sid) is None
    assert not env.db.query('SELECT * FROM agent_session_idempotency')


def test_confirmation_rolls_back_if_source_changes_during_write(env, monkeypatch):
    prepare_precut_plan(env.ss, env.sid, args(env))
    original = env.ss._create_confirmation

    def changed(*values, **kwargs):
        result = original(*values, **kwargs)
        replace_same_stat(env.source)
        return result

    monkeypatch.setattr(env.ss, '_create_confirmation', changed)
    with pytest.raises(SessionError):
        env.ss._tool_start_render(env.sid, {}, 'source-confirmation')
    assert env.ss.pending_confirmations(env.sid) == []


def test_confirmation_claim_refuses_source_replaced_after_preparation(env):
    prepare_precut_plan(env.ss, env.sid, args(env))
    confirmation = env.ss._tool_start_render(env.sid, {}, 'claim-source')['confirmation']
    replace_same_stat(env.source)
    with pytest.raises(SessionError):
        env.ss.confirm(env.sid, confirmation['confirmation_id'], 'approve', confirmation['digest'], origin='ui')
    assert not env.db.query('SELECT * FROM agent_submission_intents')


def test_semantic_source_proof_maps_missing_file_to_session_error(tmp_path):
    from jiuri.precut_semantic import source_proof

    with pytest.raises(SessionError) as failure:
        source_proof(tmp_path / 'missing.mp4')
    assert failure.value.code == 'E_SEMANTIC_STALE'
    assert failure.value.status == 409


def test_semantic_dispatch_maps_source_error_before_provider_probe(env, monkeypatch):
    import jiuri.precut_semantic_model as model

    cross_subtitle(env)
    replace_same_stat(env.source)
    monkeypatch.setattr(model, 'freeze_model', lambda *values: pytest.fail('provider probe before source validation'))
    with pytest.raises(SessionError) as failure:
        env.ss._dispatch(env.sid, 'prepare_semantic_review', {
            'asset_id': env.asset['asset_id'], 'base_revision': env.doc['revision'],
            'subtitle_revision': 1, 'client_request_id': 'invalid-semantic-source'}, 'review-source')
    assert failure.value.status == 409
    assert failure.value.code == 'E_PRECUT_SOURCE_CHANGED'


def test_confirmation_claim_rolls_back_source_change_after_frozen_request(env, monkeypatch):
    prepare_precut_plan(env.ss, env.sid, args(env))
    confirmation = env.ss._tool_start_render(env.sid, {}, 'claim-race')['confirmation']
    original = env.ss._claim_approve

    def changed(*values, **kwargs):
        result = original(*values, **kwargs)
        replace_same_stat(env.source)
        return result

    monkeypatch.setattr(env.ss, '_claim_approve', changed)
    with pytest.raises(SessionError):
        env.ss._claim_confirmation(env.sid, confirmation['confirmation_id'], confirmation['digest'], 'approve')
    assert not env.db.query('SELECT * FROM agent_submission_intents')
    assert env.ss._confirmation_row(env.sid, confirmation['confirmation_id'])['state'] == 'pending'
