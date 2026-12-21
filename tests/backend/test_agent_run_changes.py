# -*- coding: utf-8 -*-
"""按轮次预览并撤销 Agent 修订。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jiuri.agent_run_changes import AgentRunChangesService
from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database


@pytest.fixture
def env(tmp_path):
    db = Database(tmp_path / "run-changes.sqlite")
    settings = Settings(tmp_path / "settings.json")
    context = SimpleNamespace(db=db, settings=settings,
                              assets=AssetStore(db, settings))
    sessions = AgentSessionService(context)
    context.agent_sessions = sessions
    sid = sessions.create_session(
        "agent", output_dir=str(tmp_path / "outputs"))["session"]["session_id"]
    sessions._store_manifest(sid, {"files": [{
        "asset_id": "asset-local", "name": "local.mp4", "duration": 8,
        "width": 320, "height": 256, "fps": 15, "has_audio": False,
    }]})
    service = AgentRunChangesService(context, sessions)
    try:
        yield SimpleNamespace(ctx=context, db=db, ss=sessions, sid=sid,
                              changes=service, tmp=tmp_path)
    finally:
        db.close()


def propose(env, run_id="run_plan"):
    result = env.ss.call_tool(
        env.sid, "propose_plan",
        {"mode": "shots", "options": {"target_duration_seconds": 3}},
        run_id=run_id, origin="ui")
    assert result["ok"], result
    return result["result"]["plan"]


def retime(env, run_id, base):
    result = env.ss.call_tool(
        env.sid, "edit_shots",
        {"base_plan_revision": base, "operations": [{
            "op": "retime", "shot_index": 0,
            "source_start_seconds": 1, "source_end_seconds": 4,
        }]},
        run_id=run_id, origin="ui")
    assert result["ok"], result
    return result["result"]["plan"]


def story_content(title):
    return {"schema_version": 1, "title": title, "synopsis": "测试梗概"}


def speech_content(title):
    return {"schema_version": 1, "title": title, "script": "第一句。",
            "segments": [{"segment_id": "s1", "order": 0, "text": "第一句。"}]}


def keep_rows(env):
    env.db.execute(
        "INSERT INTO tasks(task_id,client_request_id,type,state,request,created_at)"
        " VALUES(?,?,?,?,?,?)",
        ("task_keep", "client_keep", "mix", "succeeded",
         json.dumps({"type": "mix"}), "2026-11-18T00:00:00+08:00"))
    env.db.execute(
        "INSERT INTO agent_session_confirmations(session_id,confirmation_id,run_id,"
        "action,args,digest,state,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (env.sid, "conf_keep", "run_plan", "start_render", "{}", "digest",
         "approved", "2026-11-18T00:00:00+08:00"))
    env.db.execute(
        "INSERT INTO agent_story_generations(generation_id,session_id,"
        "prepare_request_id,prepare_digest,status,record_json,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        ("gen_keep", env.sid, "prepare_keep", "d", "succeeded", "{}",
         "2026-11-18T00:00:00+08:00", "2026-11-18T00:00:00+08:00"))
    env.db.execute(
        "INSERT INTO agent_story_media_assets(asset_id,session_id,story_id,shot_id,"
        "generation_id,output_index,record_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
        ("media_keep", env.sid, "story_keep", "shot_keep", "gen_keep", 0, "{}",
         "2026-11-18T00:00:00+08:00"))


def rows(env):
    return {
        "task": dict(env.db.query_one("SELECT * FROM tasks WHERE task_id='task_keep'")),
        "confirmation": dict(env.db.query_one(
            "SELECT * FROM agent_session_confirmations WHERE confirmation_id='conf_keep'")),
        "generation": dict(env.db.query_one(
            "SELECT * FROM agent_story_generations WHERE generation_id='gen_keep'")),
        "media": dict(env.db.query_one(
            "SELECT * FROM agent_story_media_assets WHERE asset_id='media_keep'")),
    }


def test_plan_changes_require_proof_and_undo_appends_revision(env):
    first = propose(env)
    assert first["revision"] == 1
    keep_rows(env)
    before = rows(env)
    second = retime(env, "run_plan", 1)
    assert second["revision"] == 2

    listing = env.changes.list_changes(env.sid, "run_plan")
    assert [item["after_revision"] for item in listing["changes"]] == [1, 2]
    assert listing["changes"][0]["reversible"] is False
    assert listing["changes"][0]["undo_blocked_code"] == "E_RUN_CHANGE_NO_BASE"
    assert listing["changes"][1]["reversible"] is True
    assert listing["undoable_count"] == 1
    change = listing["changes"][1]
    assert change["evidence"]["event_type"] == "plan_diff"
    assert change["evidence"]["tool"] == "edit_shots"
    assert change["evidence"]["tool_call_id"]

    result = env.changes.undo_change(
        env.sid, "run_plan", change["change_id"], 2, "undo_plan_1", True)
    assert result["restored_revision"] == 3
    restored = env.ss.current_plan(env.sid)
    assert restored["revision"] == 3
    assert restored["generated_by"] == "undo"
    assert restored["shots"] == first["shots"]
    assert restored["options"] == first["options"]
    history = env.ss.plan_history(env.sid, 10)
    assert [item["plan_revision"] for item in history] == [3, 2, 1]
    assert rows(env) == before
    undo_event = [event for event in env.ss.events(env.sid)
                  if event["type"] == "plan_diff"
                  and event["payload"].get("undo_of") == change["change_id"]]
    assert len(undo_event) == 1

    replay = env.changes.undo_change(
        env.sid, "run_plan", change["change_id"], 2, "undo_plan_1", True)
    assert replay["duplicate"] is True
    assert replay["restored_revision"] == 3
    assert env.ss.current_plan(env.sid)["revision"] == 3

    with pytest.raises(SessionError) as conflict:
        env.changes.undo_change(
            env.sid, "run_plan", change["change_id"], 1, "undo_plan_1", True)
    assert conflict.value.code == "E_IDEMPOTENCY_CONFLICT"

    with pytest.raises(SessionError) as stale:
        env.changes.undo_change(
            env.sid, "run_plan", change["change_id"], 2, "undo_plan_2", True)
    assert stale.value.code == "E_RUN_CHANGE_CONFLICT"


def test_later_manual_edit_blocks_undo(env):
    propose(env, "run_base")
    propose(env, "run_target")
    change = env.changes.list_changes(env.sid, "run_target")["changes"][0]
    assert change["reversible"] is True
    result = env.ss.call_tool(
        env.sid, "apply_plan_patch",
        {"base_plan_revision": 2, "options_patch": {"fps": 15}},
        run_id="run_manual", origin="ui")
    assert result["ok"], result
    assert env.ss.current_plan(env.sid)["revision"] == 3

    with pytest.raises(SessionError) as caught:
        env.changes.undo_change(
            env.sid, "run_target", change["change_id"], 2, "undo_after_manual", True)
    assert caught.value.code == "E_RUN_CHANGE_CONFLICT"
    assert env.ss.current_plan(env.sid)["revision"] == 3


def test_cross_session_run_is_rejected(env):
    propose(env, "run_a")
    other = env.ss.create_session(
        "agent", output_dir=str(env.tmp / "other"))["session"]["session_id"]
    env.ss._store_manifest(other, {"files": [{
        "asset_id": "asset-other", "name": "other.mp4", "duration": 8,
        "width": 320, "height": 256, "fps": 15, "has_audio": False,
    }]})
    result = env.ss.call_tool(
        other, "propose_plan",
        {"mode": "shots", "options": {"target_duration_seconds": 3}},
        run_id="run_b", origin="ui")
    assert result["ok"], result
    change = env.changes.list_changes(env.sid, "run_a")["changes"][0]

    with pytest.raises(SessionError) as listed:
        env.changes.list_changes(other, "run_a")
    assert listed.value.code == "E_RUN_NOT_FOUND"
    with pytest.raises(SessionError) as undone:
        env.changes.undo_change(
            other, "run_a", change["change_id"], 1, "undo_cross", True)
    assert undone.value.code == "E_RUN_NOT_FOUND"


def test_unprovable_plan_event_is_not_listed(env):
    env.ss.append_event(env.sid, "run_orphan", "run_started", {})
    env.ss.build_plan(env.sid, "shots", {"target_duration_seconds": 3})
    assert env.ss.plan_history(env.sid)[0]["plan_revision"] == 1
    listing = env.changes.list_changes(env.sid, "run_orphan")
    assert listing["changes"] == []
    assert listing["undoable_count"] == 0


def test_busy_archived_and_confirmation_checks(env):
    propose(env)
    change = env.changes.list_changes(env.sid, "run_plan")["changes"][0]
    env.ss._active[env.sid] = "run_busy"
    try:
        with pytest.raises(SessionError) as busy:
            env.changes.undo_change(
                env.sid, "run_plan", change["change_id"], 1, "undo_busy", True)
        assert busy.value.code == "E_PROJECT_BUSY"
    finally:
        env.ss._active.pop(env.sid, None)

    env.db.execute("UPDATE project_space_index SET archived=1 WHERE session_id=?", (env.sid,))
    with pytest.raises(SessionError) as archived:
        env.changes.undo_change(
            env.sid, "run_plan", change["change_id"], 1, "undo_archived", True)
    assert archived.value.code == "E_PROJECT_ARCHIVED"
    env.db.execute("UPDATE project_space_index SET archived=0 WHERE session_id=?", (env.sid,))

    with pytest.raises(SessionError) as unconfirmed:
        env.changes.undo_change(
            env.sid, "run_plan", change["change_id"], 1, "undo_no_confirm", False)
    assert unconfirmed.value.code == "E_UNDO_NOT_CONFIRMED"
    assert env.ss.current_plan(env.sid)["revision"] == 1


def test_story_revision_undo_keeps_media(env):
    first = env.ss.call_tool(
        env.sid, "prepare_story_draft",
        {"content": story_content("第一版"), "base_revision": 0,
         "client_request_id": "story_create"},
        run_id="run_story")
    assert first["ok"], first
    second = env.ss.call_tool(
        env.sid, "update_story_draft",
        {"content": story_content("第二版"), "base_revision": 1,
         "client_request_id": "story_update"},
        run_id="run_story")
    assert second["ok"], second
    keep_rows(env)
    before = rows(env)

    listing = env.changes.list_changes(env.sid, "run_story")
    assert [item["kind"] for item in listing["changes"]] == ["story_draft", "story_draft"]
    assert listing["changes"][0]["undo_blocked_code"] == "E_RUN_CHANGE_NO_BASE"
    change = listing["changes"][1]
    assert change["reversible"] is True
    assert change["evidence"]["tool"] == "update_story_draft"

    result = env.changes.undo_change(
        env.sid, "run_story", change["change_id"], 2, "undo_story", True)
    assert result["restored_revision"] == 3
    current = env.ss._story_drafts().get(env.sid)
    assert current["revision"] == 3
    assert current["content"]["title"] == "第一版"
    assert env.db.query_one(
        "SELECT COUNT(*) AS n FROM agent_session_story_revisions"
        " WHERE session_id=?", (env.sid,))["n"] == 3
    assert rows(env) == before


def test_speech_revision_undo_keeps_generation(env):
    first = env.ss.call_tool(
        env.sid, "prepare_speech_draft",
        {"content": speech_content("第一版"), "base_revision": 0,
         "client_request_id": "speech_create"},
        run_id="run_speech")
    assert first["ok"], first
    second = env.ss.call_tool(
        env.sid, "update_speech_draft",
        {"content": speech_content("第二版"), "base_revision": 1,
         "client_request_id": "speech_update"},
        run_id="run_speech")
    assert second["ok"], second
    keep_rows(env)
    before = rows(env)

    change = env.changes.list_changes(env.sid, "run_speech")["changes"][1]
    assert change["kind"] == "speech_draft"
    assert change["reversible"] is True
    result = env.changes.undo_change(
        env.sid, "run_speech", change["change_id"], 2, "undo_speech", True)
    assert result["restored_revision"] == 3
    current = env.ss._speech_drafts().get(env.sid)
    assert current["revision"] == 3
    assert current["title"] == "第一版"
    assert rows(env) == before
