# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.db import Database
from jiuri.story_draft_service import StoryDraftService
from jiuri.story_draft_schema import StoryDraftError


def _content(title: str = "三镜重逢", shot_count: int = 3) -> dict:
    return {
        "schema_version": 1,
        "title": title,
        "synopsis": "雨夜重逢的三镜短剧。",
        "episodes": [{
            "episode_id": "episode-1",
            "order": 0,
            "title": "第一集",
            "content": "雨夜重逢。",
            "synopsis": "两人在雨夜重逢。",
        }],
        "characters": [{
            "character_id": "character-1",
            "name": "林夏",
            "appearance": "短发，米色风衣",
            "role": "主角",
            "reference_asset_ids": ["asset-a"],
        }],
        "scenes": [{
            "scene_id": "scene-1",
            "name": "雨夜街口",
            "description": "霓虹灯下的街口",
            "lighting": "冷色路灯",
            "reference_asset_ids": ["asset-b"],
        }],
        "shots": [
            {
                "shot_id": f"shot-{index + 1}",
                "episode_id": "episode-1",
                "order": index,
                "character_ids": ["character-1"],
                "scene_id": "scene-1",
                "duration_seconds": 3,
                "visual_prompt": f"镜头 {index + 1} 的画面",
                "video_prompt": f"镜头 {index + 1} 的运动",
                "dialogue": "",
                "voiceover": "",
                "continuity": "保持同一服装",
                "source_asset_ids": ["asset-a" if index % 2 == 0 else "asset-b"],
            }
            for index in range(shot_count)
        ],
    }


@pytest.fixture()
def draft_env(tmp_path):
    db = Database(tmp_path / "story-drafts.sqlite")
    sessions = AgentSessionService(SimpleNamespace(db=db, settings={}))
    session_id = sessions.create_session("agent")["session"]["session_id"]
    manifest = {
        "revision": 1,
        "assets": [
            {"asset_id": "asset-a", "name": "A", "path": "a.mp4"},
            {"asset_id": "asset-b", "name": "B", "path": "b.mp4"},
        ],
        "errors": [],
    }
    db.execute(
        "UPDATE agent_sessions SET asset_manifest = ?, asset_manifest_revision = 1"
        " WHERE session_id = ?",
        (json.dumps(manifest, ensure_ascii=False), session_id),
    )
    try:
        yield SimpleNamespace(
            db=db,
            sessions=sessions,
            drafts=StoryDraftService(sessions),
            session_id=session_id,
        )
    finally:
        db.close()


def _story_events(env) -> list[dict]:
    rows = env.db.query(
        "SELECT payload FROM agent_session_events"
        " WHERE session_id = ? AND event_type = 'story_draft_updated' ORDER BY seq",
        (env.session_id,),
    )
    return [json.loads(row["payload"]) for row in rows]


def _trace_sql(db, operation):
    statements: list[str] = []
    db._conn.set_trace_callback(statements.append)
    try:
        result = operation()
    finally:
        db._conn.set_trace_callback(None)
    return result, statements


def test_first_save_three_shots_and_reopen(draft_env):
    env = draft_env
    assert env.drafts.get(env.session_id) is None

    document = env.drafts.save(
        env.session_id,
        _content(),
        base_revision=0,
        client_request_id="create-1",
        source_text="雨夜重逢",
        run_id="run-1",
    )

    assert document["story_id"].startswith("story_")
    assert document["session_id"] == env.session_id
    assert document["revision"] == 1
    assert len(document["content"]["shots"]) == 3
    assert document["created_at"] == document["updated_at"]
    assert env.drafts.get(env.session_id) == document

    reopened = AgentSessionService(SimpleNamespace(db=env.db, settings={}))
    assert StoryDraftService(reopened).get(env.session_id) == document
    head = env.db.query_one(
        "SELECT story_id, current_revision FROM agent_session_story_heads"
        " WHERE session_id = ?",
        (env.session_id,),
    )
    assert (head["story_id"], head["current_revision"]) == (
        document["story_id"],
        document["revision"],
    )
    assert _story_events(env) == [{
        "story_id": document["story_id"],
        "revision": 1,
        "title": "三镜重逢",
        "episode_count": 1,
        "shot_count": 3,
    }]


def test_revision_cas_history_and_cross_session_not_found(draft_env):
    env = draft_env
    first = env.drafts.save(
        env.session_id,
        _content(),
        base_revision=0,
        client_request_id="create-1",
    )
    second = env.drafts.save(
        env.session_id,
        _content("第二版"),
        base_revision=1,
        client_request_id="update-1",
    )
    assert second["story_id"] == first["story_id"]
    assert second["revision"] == 2
    assert env.drafts.get(env.session_id, revision=1)["content"]["title"] == "三镜重逢"
    assert env.drafts.get(env.session_id, revision=2) == second

    with pytest.raises(StoryDraftError) as conflict:
        env.drafts.save(
            env.session_id,
            _content("过期版本"),
            base_revision=1,
            client_request_id="stale-1",
        )
    assert conflict.value.code == "E_STORY_REVISION_CONFLICT"
    assert env.drafts.get(env.session_id)["revision"] == 2

    other_id = env.sessions.create_session("agent")["session"]["session_id"]
    with pytest.raises(StoryDraftError) as missing:
        env.drafts.get(other_id, revision=1)
    assert missing.value.code == "E_STORY_NOT_FOUND"
    assert missing.value.status == 404


def test_readonly_get_and_validate_do_not_begin_write_transactions(draft_env):
    env = draft_env
    saved = env.drafts.save(
        env.session_id,
        _content(),
        base_revision=0,
        client_request_id="readonly-source",
    )

    current, current_sql = _trace_sql(
        env.db,
        lambda: env.drafts.get(env.session_id),
    )
    historical, historical_sql = _trace_sql(
        env.db,
        lambda: env.drafts.get(env.session_id, revision=1),
    )
    validated, validate_sql = _trace_sql(
        env.db,
        lambda: env.drafts.validate(env.session_id, saved["content"]),
    )

    assert current == saved
    assert historical == saved
    assert validated["valid"] is True
    statements = [*current_sql, *historical_sql, *validate_sql]
    normalized = [statement.strip().upper() for statement in statements]
    assert not any(statement.startswith(("BEGIN", "COMMIT", "ROLLBACK"))
                   for statement in normalized)
    assert any("JOIN AGENT_SESSION_STORY_REVISIONS" in statement
               for statement in normalized)


def test_idempotent_replay_returns_original_revision_without_duplicate_event(draft_env):
    env = draft_env
    content = _content()
    first = env.drafts.save(
        env.session_id,
        content,
        base_revision=0,
        client_request_id="same-request",
        source_text="原始梗概",
    )
    replay = env.drafts.save(
        env.session_id,
        content,
        base_revision=0,
        client_request_id="same-request",
        source_text="原始梗概",
    )
    assert replay == first
    assert len(_story_events(env)) == 1

    env.drafts.save(
        env.session_id,
        _content("新版"),
        base_revision=1,
        client_request_id="newer-request",
    )
    old_replay = env.drafts.save(
        env.session_id,
        content,
        base_revision=0,
        client_request_id="same-request",
        source_text="原始梗概",
    )
    assert old_replay == first
    assert old_replay["revision"] == 1
    assert env.drafts.get(env.session_id)["revision"] == 2
    assert len(_story_events(env)) == 2

    with pytest.raises(StoryDraftError) as conflict:
        env.drafts.save(
            env.session_id,
            _content("不同内容"),
            base_revision=0,
            client_request_id="same-request",
            source_text="原始梗概",
        )
    assert conflict.value.code == "E_STORY_IDEMPOTENCY"
    assert len(_story_events(env)) == 2


def test_event_failure_rolls_back_revision_and_head(draft_env, monkeypatch):
    env = draft_env

    def fail_event(*_args, **_kwargs):
        raise RuntimeError("event write failed")

    monkeypatch.setattr(env.sessions, "append_event", fail_event)
    with pytest.raises(RuntimeError, match="event write failed"):
        env.drafts.save(
            env.session_id,
            _content(),
            base_revision=0,
            client_request_id="atomic-1",
        )

    assert env.db.query_one(
        "SELECT 1 AS found FROM agent_session_story_heads WHERE session_id = ?",
        (env.session_id,),
    ) is None
    assert env.db.query_one(
        "SELECT 1 AS found FROM agent_session_story_revisions WHERE session_id = ?",
        (env.session_id,),
    ) is None
    assert _story_events(env) == []


def test_concurrent_same_base_has_one_winner_and_sessions_are_isolated(draft_env):
    env = draft_env
    barrier = Barrier(2)

    def create(request_id: str, title: str):
        barrier.wait()
        try:
            return env.drafts.save(
                env.session_id,
                _content(title),
                base_revision=0,
                client_request_id=request_id,
            )
        except StoryDraftError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            pool.submit(create, "parallel-a", "并发 A"),
            pool.submit(create, "parallel-b", "并发 B"),
        ]
        values = [future.result() for future in results]
    assert sum(isinstance(value, dict) for value in values) == 1
    assert values.count("E_STORY_REVISION_CONFLICT") == 1
    assert env.db.query_one(
        "SELECT COUNT(*) AS count FROM agent_session_story_revisions WHERE session_id = ?",
        (env.session_id,),
    )["count"] == 1

    other_id = env.sessions.create_session("agent")["session"]["session_id"]
    env.db.execute(
        "UPDATE agent_sessions SET asset_manifest = ?, asset_manifest_revision = 1"
        " WHERE session_id = ?",
        (
            json.dumps({
                "revision": 1,
                "assets": [
                    {"asset_id": "asset-a", "name": "A", "path": "a.mp4"},
                    {"asset_id": "asset-b", "name": "B", "path": "b.mp4"},
                ],
                "errors": [],
            }, ensure_ascii=False),
            other_id,
        ),
    )
    other = env.drafts.save(
        other_id,
        _content("隔离会话"),
        base_revision=0,
        client_request_id="parallel-a",
    )
    assert other["session_id"] == other_id
    assert other["revision"] == 1


def test_asset_validation_and_request_limits(draft_env):
    env = draft_env
    valid_result = env.drafts.validate(env.session_id, _content())
    assert valid_result["valid"] is True
    assert valid_result["issues"] == []

    invalid = _content()
    invalid["shots"][0]["source_asset_ids"] = ["asset-outside"]

    with pytest.raises(StoryDraftError) as invalid_validate:
        env.drafts.validate(env.session_id, invalid)
    assert invalid_validate.value.code == "E_STORY_ASSET"
    with pytest.raises(StoryDraftError) as bad_asset:
        env.drafts.save(
            env.session_id,
            invalid,
            base_revision=0,
            client_request_id="asset-bad",
        )
    assert bad_asset.value.code == "E_STORY_ASSET"

    malformed = _content()
    malformed["shots"][0]["asset_id"] = "unexpected-field"
    with pytest.raises(StoryDraftError) as invalid_schema:
        env.drafts.validate(env.session_id, malformed)
    assert invalid_schema.value.code == "E_STORY_SCHEMA"

    with pytest.raises(StoryDraftError) as empty_request:
        env.drafts.save(
            env.session_id,
            _content(),
            base_revision=0,
            client_request_id="  ",
        )
    assert empty_request.value.code == "E_STORY_CLIENT_REQUEST_ID"

    with pytest.raises(StoryDraftError) as long_request:
        env.drafts.save(
            env.session_id,
            _content(),
            base_revision=0,
            client_request_id="x" * 129,
        )
    assert long_request.value.code == "E_STORY_CLIENT_REQUEST_ID"

    with pytest.raises(StoryDraftError) as long_source:
        env.drafts.save(
            env.session_id,
            _content(),
            base_revision=0,
            client_request_id="source-too-long",
            source_text="x" * 100_001,
        )
    assert long_source.value.code == "E_STORY_SOURCE_TOO_LONG"

    for invalid_base in (True, -1, 2**53):
        with pytest.raises(StoryDraftError) as bad_base:
            env.drafts.save(
                env.session_id,
                _content(),
                base_revision=invalid_base,
                client_request_id=f"bad-base-{invalid_base}",
            )
        assert bad_base.value.code == "E_STORY_BASE_REVISION"


def test_missing_session_is_rejected(draft_env):
    env = draft_env
    with pytest.raises(SessionError) as missing_get:
        env.drafts.get("sess_missing")
    assert missing_get.value.code == "E_SESSION_NOT_FOUND"
    with pytest.raises(SessionError) as missing_save:
        env.drafts.save(
            "sess_missing",
            _content(),
            base_revision=0,
            client_request_id="missing-session",
        )
    assert missing_save.value.code == "E_SESSION_NOT_FOUND"
