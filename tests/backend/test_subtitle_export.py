# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.subtitle_document import SubtitleDocumentService
from jiuri.subtitle_export import (
    claim_subtitle_export,
    prepare_subtitle_export,
)


class FakeManager:
    def __init__(self):
        self.create_calls = []

    def create(self, request):
        self.create_calls.append(request)
        raise AssertionError("prepare/claim must not create a task")


def replace_same_stat(path):
    before = path.stat()
    content = bytearray(path.read_bytes())
    content[-1] ^= 1
    path.write_bytes(content)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


@pytest.mark.parametrize('format_name', ['srt', 'video'])
@pytest.mark.parametrize('same_stat', [False, True])
def test_saved_subtitle_source_change_blocks_new_prepare(env, format_name, same_stat):
    if same_stat:
        replace_same_stat(env.source)
    else:
        env.source.write_bytes(env.source.read_bytes() + b'changed')
    before = env.db._conn.total_changes
    with pytest.raises(SessionError) as error:
        prepare(env, format_name=format_name)
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert env.db._conn.total_changes == before
    assert not env.manager.create_calls


def test_same_stat_change_after_prepare_blocks_claim(env):
    prepared = prepare(env)
    replace_same_stat(env.source)
    before = env.db._conn.total_changes
    result = claim(env, prepared['confirmation']['confirmation_id'])
    assert result['kind'] == 'fail'
    assert result['code'] == 'E_MEDIA_SOURCE_CHANGED'
    assert env.db._conn.total_changes == before


def test_legacy_document_and_pending_confirmation_are_blocked_but_receipt_replays(env):
    prepared = prepare(env)
    original_id = prepared['confirmation']['confirmation_id']
    legacy = dict(env.document)
    legacy.pop('source_binding')
    env.db.execute('UPDATE agent_session_subtitle_revisions SET document_json=? WHERE session_id=?',
                   (json.dumps(legacy), env.session_id))
    before = env.db._conn.total_changes
    assert prepare(env)['confirmation']['confirmation_id'] == original_id
    result = claim(env, original_id)
    assert result['code'] == 'E_MEDIA_SOURCE_UNVERIFIED'
    with pytest.raises(SessionError) as error:
        prepare(env, client_request_id='new-unverified')
    assert error.value.code == 'E_MEDIA_SOURCE_UNVERIFIED'
    assert env.db._conn.total_changes == before


def test_legacy_confirmation_without_proof_cannot_claim(env):
    prepared = prepare(env)
    identifier = prepared['confirmation']['confirmation_id']
    args = dict(prepared['confirmation']['args'])
    args.pop('source_binding')
    args.pop('document_digest')
    env.db.execute('UPDATE agent_session_confirmations SET args=? WHERE confirmation_id=?',
                   (json.dumps(args), identifier))
    assert claim(env, identifier)['code'] == 'E_MEDIA_SOURCE_UNVERIFIED'
    assert prepare(env)['duplicate'] is True


@pytest.mark.parametrize('stage', ['prepare', 'claim'])
def test_source_change_during_transaction_rolls_back(env, monkeypatch, stage):
    prepared = prepare(env) if stage == 'claim' else None
    original = env.db.execute
    changed = []

    def execute(sql, params=()):
        result = original(sql, params)
        target = 'INSERT INTO agent_session_idempotency' if stage == 'prepare' else "SET state = 'submitting'"
        if target in sql and not changed:
            changed.append(True)
            replace_same_stat(env.source)
        return result

    monkeypatch.setattr(env.db, 'execute', execute)
    confirmations = env.db.query('SELECT * FROM agent_session_confirmations')
    receipts = env.db.query('SELECT * FROM agent_session_idempotency')
    with pytest.raises(SessionError) as error:
        if stage == 'prepare':
            prepare(env)
        else:
            claim(env, prepared['confirmation']['confirmation_id'])
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert changed
    assert env.db.query('SELECT * FROM agent_session_confirmations') == confirmations
    assert env.db.query('SELECT * FROM agent_session_idempotency') == receipts


def test_frozen_document_digest_rejects_changed_content(env):
    prepared = prepare(env)
    altered = json.loads(json.dumps(env.document))
    altered['cues'][0]['text'] = 'changed'
    env.db.execute('UPDATE agent_session_subtitle_revisions SET document_json=? WHERE session_id=?',
                   (json.dumps(altered), env.session_id))
    assert claim(env, prepared['confirmation']['confirmation_id'])['code'] == 'E_SUBTITLE_EXPORT_STALE'


def test_claimed_receipt_replays_after_source_changes(env):
    prepared = prepare(env)
    claimed = claim(env, prepared['confirmation']['confirmation_id'])
    assert claimed['request']['subtitle']['document']['source_binding'] == env.document['source_binding']
    assert claimed['snapshot']['source_binding'] == env.document['source_binding']
    replace_same_stat(env.source)
    before = env.db._conn.total_changes
    replay = prepare(env)
    assert replay['duplicate'] is True
    assert replay['observe_required'] is True
    assert replay['confirmation']['confirmation_id'] == prepared['confirmation']['confirmation_id']
    assert env.db._conn.total_changes == before


def test_source_binding_change_is_rejected_before_claim_cas(env):
    prepared = prepare(env)
    altered = json.loads(json.dumps(env.document))
    altered['source_binding']['kind'] = 'transcription'
    env.db.execute('UPDATE agent_session_subtitle_revisions SET document_json=? WHERE session_id=?',
                   (json.dumps(altered), env.session_id))
    before = env.db._conn.total_changes
    result = claim(env, prepared['confirmation']['confirmation_id'])
    assert result['code'] == 'E_SUBTITLE_EXPORT_STALE'
    assert env.db._conn.total_changes == before


def cues():
    return [
        {"cue_id": "cue_1", "start": 0, "end": 1.5, "text": "一起读一页"},
        {"cue_id": "cue_2", "start": 1.6, "end": 3.0, "text": "从今天开始"},
    ]


@pytest.fixture()
def env(tmp_path, media):
    video = tmp_path / "source.mp4"
    shutil.copy2(media["a"], video)
    db = Database(tmp_path / "subtitle-export.db")
    settings = Settings(tmp_path / "settings.json")
    assets = AssetStore(db, settings)
    asset = assets.import_paths([str(video)])["assets"][0]
    manager = FakeManager()
    ctx = SimpleNamespace(db=db, settings=settings, assets=assets, manager=manager)
    sessions = AgentSessionService(ctx)
    session_id = sessions.create_session("agent")["session"]["session_id"]
    manifest_asset = {
        key: asset.get(key)
        for key in (
            "asset_id", "name", "path", "duration", "width", "height", "fps",
            "has_audio",
        )
    }
    db.execute(
        "UPDATE agent_sessions SET asset_manifest = ?, asset_manifest_revision = 1"
        " WHERE session_id = ?",
        (json.dumps({"revision": 1, "assets": [manifest_asset], "errors": []}), session_id),
    )
    documents = SubtitleDocumentService(sessions)
    document = documents.save(
        session_id,
        asset["asset_id"],
        cues(),
        0,
        "subtitle-document-1",
        "run-doc-1",
    )
    try:
        yield SimpleNamespace(
            tmp=tmp_path,
            db=db,
            settings=settings,
            assets=assets,
            manager=manager,
            sessions=sessions,
            session_id=session_id,
            asset=asset,
            source=video,
            documents=documents,
            document=document,
        )
    finally:
        db.close()


def prepare(env, client_request_id="export-request", format_name="srt"):
    return prepare_subtitle_export(
        env.sessions,
        env.session_id,
        {
            "revision": env.document["revision"],
            "format": format_name,
            "client_request_id": client_request_id,
        },
        "run-export-1",
    )


def claim(env, confirmation_id):
    row = env.sessions._confirmation_row(env.session_id, confirmation_id)
    args = json.loads(row["args"])
    with env.db.transaction():
        return claim_subtitle_export(
            env.sessions,
            env.session_id,
            row,
            args,
            env.sessions._row(env.session_id),
        )


def test_prepare_creates_confirmation_without_task(env):
    prepared = prepare(env)

    assert prepared["requires_confirmation"] is True
    assert prepared["summary"]["execution"] == "local_cpu"
    assert prepared["summary"]["cue_count"] == 2
    assert prepared["summary"]["format"] == "srt"
    assert prepared["summary"]["asset_id"] == env.asset["asset_id"]
    assert "model" not in prepared["summary"]
    assert env.manager.create_calls == []
    confirmation = env.db.query_one(
        "SELECT action, state, args FROM agent_session_confirmations"
        " WHERE session_id = ? AND confirmation_id = ?",
        (env.session_id, prepared["confirmation"]["confirmation_id"]),
    )
    assert confirmation["action"] == "export_subtitle"
    assert confirmation["state"] == "pending"
    assert json.loads(confirmation["args"]) == {
        "revision": 1,
        "document_id": env.document["document_id"],
        "asset_id": env.asset["asset_id"],
        "format": "srt",
        "client_request_id": "export-request",
        "input_fingerprint": prepared["confirmation"]["args"]["input_fingerprint"],
        "source_binding": env.document['source_binding'],
        "document_digest": prepared['confirmation']['args']['document_digest'],
    }
    fingerprint = prepared["confirmation"]["args"]["input_fingerprint"]
    assert fingerprint["path"] == str(env.source.resolve())
    assert fingerprint["size_bytes"] == env.source.stat().st_size
    assert fingerprint["mtime_ns"] == env.source.stat().st_mtime_ns


def test_claim_freezes_document_asset_and_request_without_task(env):
    prepared = prepare(env, format_name="video")
    claimed = claim(env, prepared["confirmation"]["confirmation_id"])

    assert claimed["kind"] == "claimed"
    assert claimed["action"] == "export_subtitle"
    assert claimed["task_kind"] == "subtitle_video"
    assert claimed["plan_revision"] == 0
    assert claimed["intent_owned"] is False
    assert claimed["client_request_id"].startswith("subexp:")
    request = claimed["request"]
    assert request["schema_version"] == 1
    assert request["type"] == "subtitle_export"
    assert request["inputs"] == {
        "asset_ids": [env.asset["asset_id"]],
        "reference_asset_id": None,
        "shot_mapping": [],
    }
    assert request["subtitle"]["document"] == env.document
    assert request["subtitle"]["format"] == "video"
    assert request["subtitle"]["input_fingerprint"]["path"] == str(env.source.resolve())
    assert request["subtitle"]["input_fingerprint"] == prepared["confirmation"]["args"]["input_fingerprint"]
    assert request["options"]["target_duration_seconds"] == env.asset["duration"]
    assert request["options"]["width"] % 2 == 0
    assert request["options"]["height"] % 2 == 0
    assert claimed["snapshot"]["subtitle_revision"] == 1
    assert claimed["snapshot"]["asset_id"] == env.asset["asset_id"]
    assert claimed["snapshot"]["format"] == "video"
    assert env.manager.create_calls == []

    row = env.db.query_one(
        "SELECT state, client_request_id, request_body, request_digest, snapshot"
        " FROM agent_session_confirmations WHERE session_id = ? AND confirmation_id = ?",
        (env.session_id, prepared["confirmation"]["confirmation_id"]),
    )
    assert row["state"] == "submitting"
    assert row["client_request_id"] == claimed["client_request_id"]
    assert json.loads(row["request_body"]) == request
    assert json.loads(row["snapshot"]) == claimed["snapshot"]
    assert row["request_digest"]
    assert env.manager.create_calls == []


def test_prepare_is_concurrently_idempotent(env):
    def run():
        return prepare(env, client_request_id="same-prepare")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in [pool.submit(run), pool.submit(run)]]

    confirmation_ids = {
        result["confirmation"]["confirmation_id"] for result in results
    }
    assert len(confirmation_ids) == 1
    assert env.db.query_one(
        "SELECT COUNT(*) AS count FROM agent_session_confirmations"
        " WHERE session_id = ? AND action = 'export_subtitle'",
        (env.session_id,),
    )["count"] == 1
    assert env.manager.create_calls == []


def test_repeat_after_claim_returns_observe_and_conflict_on_used_cas(env):
    prepared = prepare(env, client_request_id="reuse-after-claim")
    claimed = claim(env, prepared["confirmation"]["confirmation_id"])

    repeated = prepare(env, client_request_id="reuse-after-claim")
    assert repeated["requires_confirmation"] is False
    assert repeated["observe_required"] is True
    assert repeated["confirmation"]["state"] == "submitting"
    assert repeated["confirmation"]["confirmation_id"] == prepared["confirmation"]["confirmation_id"]

    with pytest.raises(SessionError) as used:
        claim(env, prepared["confirmation"]["confirmation_id"])
    assert used.value.code == "E_CONFIRMATION_USED"
    assert claimed["kind"] == "claimed"
    assert env.manager.create_calls == []


def test_new_subtitle_revision_makes_pending_confirmation_stale(env):
    prepared = prepare(env, client_request_id="stale-revision")
    env.documents.save(
        env.session_id,
        env.asset["asset_id"],
        [
            {**cues()[0], "text": "新版本第一句"},
            cues()[1],
        ],
        base_revision=1,
        client_request_id="subtitle-document-2",
        run_id="run-doc-2",
    )

    result = claim(env, prepared["confirmation"]["confirmation_id"])
    assert result["kind"] == "fail"
    assert result["code"] == "E_SUBTITLE_EXPORT_STALE"
    assert result["new_state"] == "stale"
    assert env.manager.create_calls == []


def test_reject_creates_no_task_and_reports_local_only(env):
    prepared = prepare(env, client_request_id="reject-request")
    result = env.sessions.confirm(
        env.session_id,
        prepared["confirmation"]["confirmation_id"],
        "reject",
    )

    assert result["state"] == "rejected"
    assert env.manager.create_calls == []
    row = env.db.query_one(
        "SELECT state FROM agent_session_confirmations"
        " WHERE session_id = ? AND confirmation_id = ?",
        (env.session_id, prepared["confirmation"]["confirmation_id"]),
    )
    assert row["state"] == "rejected"


def test_source_change_after_claim_is_detected_by_frozen_fingerprint(env):
    from jiuri.engine.subtitle import _check_fingerprint
    from jiuri.engine.ffmpeg import EngineError

    prepared = prepare(env, client_request_id="source-change")
    claimed = claim(env, prepared["confirmation"]["confirmation_id"])
    fingerprint = claimed["request"]["subtitle"]["input_fingerprint"]
    env.source.write_bytes(env.source.read_bytes() + b"changed")

    with pytest.raises(EngineError) as changed:
        _check_fingerprint(env.source, fingerprint)
    assert changed.value.code == "E_SUBTITLE_INPUT_CHANGED"
    assert env.manager.create_calls == []


def test_source_change_between_prepare_and_claim_returns_stale(env):
    prepared = prepare(env, client_request_id="prepare-source-change")
    env.source.write_bytes(env.source.read_bytes() + b"size-change")

    result = claim(env, prepared["confirmation"]["confirmation_id"])

    assert result["kind"] == "fail"
    assert result["code"] == "E_SUBTITLE_EXPORT_STALE"
    assert "修改或替换" in result["message"]
    row = env.db.query_one(
        "SELECT state FROM agent_session_confirmations"
        " WHERE session_id = ? AND confirmation_id = ?",
        (env.session_id, prepared["confirmation"]["confirmation_id"]),
    )
    assert row["state"] == "pending"
    assert env.manager.create_calls == []


def test_malformed_fingerprint_is_rejected_before_cas(env):
    prepared = prepare(env, client_request_id="malformed-fingerprint")
    row = env.sessions._confirmation_row(
        env.session_id,
        prepared["confirmation"]["confirmation_id"],
    )
    args = json.loads(row["args"])
    args["input_fingerprint"] = {"path": str(env.source), "size_bytes": "bad"}

    with env.db.transaction():
        result = claim_subtitle_export(
            env.sessions,
            env.session_id,
            row,
            args,
            env.sessions._row(env.session_id),
        )

    assert result["kind"] == "fail"
    assert result["code"] == "E_SUBTITLE_EXPORT_STALE"
    current = env.db.query_one(
        "SELECT state FROM agent_session_confirmations"
        " WHERE session_id = ? AND confirmation_id = ?",
        (env.session_id, prepared["confirmation"]["confirmation_id"]),
    )
    assert current["state"] == "pending"
    assert env.manager.create_calls == []


def test_prepare_rejects_non_current_revision_and_bad_args(env):
    env.documents.save(
        env.session_id,
        env.asset["asset_id"],
        cues(),
        base_revision=1,
        client_request_id="subtitle-document-2",
        run_id="run-doc-2",
    )
    with pytest.raises(SessionError) as stale:
        prepare_subtitle_export(
            env.sessions,
            env.session_id,
            {"revision": 1, "format": "srt", "client_request_id": "old-revision"},
        )
    assert stale.value.code == "E_SUBTITLE_EXPORT_STALE"

    with pytest.raises(SessionError) as bad_format:
        prepare_subtitle_export(
            env.sessions,
            env.session_id,
            {"revision": 2, "format": "ass", "client_request_id": "bad-format"},
        )
    assert bad_format.value.code == "E_SUBTITLE_EXPORT_FORMAT"
    assert env.manager.create_calls == []
