import json
import sqlite3
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.db import DB_SCHEMA_VERSION, Database
from jiuri.project_space_service import ProjectSpaceService


READ_TABLES = (
    "agent_sessions",
    "project_space_index",
    "agent_session_events",
    "agent_session_messages",
    "agent_session_plans",
    "agent_session_confirmations",
    "agent_submission_intents",
    "agent_session_story_heads",
    "agent_session_story_revisions",
    "agent_session_speech_heads",
    "agent_session_speech_revisions",
)


def make_service(path):
    db = Database(path)
    sessions = AgentSessionService(SimpleNamespace(db=db, settings={}))
    ctx = SimpleNamespace(db=db, agent_sessions=sessions,
                          assets=AssetStore(db, SimpleNamespace()))
    return ProjectSpaceService(ctx), sessions, db


def story_content(title):
    return {
        "schema_version": 1,
        "title": title,
        "synopsis": "用于作品空间搜索的故事。",
    }


def speech_content(title):
    return {
        "schema_version": 1,
        "title": title,
        "script": "这是一段口播测试文稿。",
        "segments": [{"segment_id": "segment-1", "order": 0, "text": "这是一段口播测试文稿。"}],
    }


def set_manifest(db, session_id, names):
    manifest = {
        "revision": 1,
        "assets": [
            {"asset_id": "asset-%d" % index, "name": name, "path": "/tmp/%s" % name}
            for index, name in enumerate(names, 1)
        ],
    }
    db.execute(
        "UPDATE agent_sessions SET asset_manifest=?,asset_manifest_revision=1 WHERE session_id=?",
        (json.dumps(manifest, ensure_ascii=False), session_id),
    )


def table_rows(db):
    return {
        table: [tuple(row) for row in db.query("SELECT * FROM %s ORDER BY rowid" % table)]
        for table in READ_TABLES
    }


def test_project_list_is_read_only_and_uses_latest_user_text(tmp_path, monkeypatch):
    projects, sessions, db = make_service(tmp_path / "projects.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    sessions._add_message(sid, "user", "较早的需求", "", "")
    sessions._add_message(sid, "user", "最新需求：搜索春天的绘本", "", "")
    before = table_rows(db)

    def unexpected_recovery():
        raise AssertionError("作品列表不能触发任务恢复")

    monkeypatch.setattr(sessions, "recover_task_results", unexpected_recovery)

    listing = projects.list(query="春天的绘本")
    detail = projects.detail(sid)
    assert [item["session_id"] for item in listing["projects"]] == [sid]
    assert listing["projects"][0]["summary"]["excerpt"] == "最新需求：搜索春天的绘本"
    assert detail["snapshot"]["session"]["session_id"] == sid
    assert table_rows(db) == before
    db.close()


def test_search_matches_story_content_title_speech_title_and_asset_name(tmp_path):
    projects, sessions, db = make_service(tmp_path / "search.sqlite")
    story_sid = sessions.create_session("agent")["session"]["session_id"]
    speech_sid = sessions.create_session("agent")["session"]["session_id"]
    asset_sid = sessions.create_session("mix")["session"]["session_id"]

    sessions._story_drafts().save(
        story_sid, story_content("海底邮局的秘密"), 0, "story-search", "故事来源"
    )
    sessions._speech_drafts().save(
        speech_sid, speech_content("春天绘本口播"), 0, "speech-search", "口播来源"
    )
    set_manifest(db, asset_sid, ["亲子阅读素材.mp4"])

    story_hits = projects.list(query="海底邮局")["projects"]
    speech_hits = projects.list(query="春天绘本口播")["projects"]
    asset_hits = projects.list(query="亲子阅读素材")["projects"]

    assert [item["session_id"] for item in story_hits] == [story_sid]
    assert story_hits[0]["summary"]["story_title"] == "海底邮局的秘密"
    assert [item["session_id"] for item in speech_hits] == [speech_sid]
    assert speech_hits[0]["summary"]["speech_title"] == "春天绘本口播"
    assert [item["session_id"] for item in asset_hits] == [asset_sid]
    assert asset_hits[0]["summary"]["asset_names"] == ["亲子阅读素材.mp4"]
    db.close()


def test_search_applies_to_projects_outside_initial_list_limit(tmp_path):
    projects, sessions, db = make_service(tmp_path / "search-limit.sqlite")
    target = sessions.create_session("agent")["session"]["session_id"]
    db.execute(
        "UPDATE agent_sessions SET updated_at=? WHERE session_id=?",
        ("2026-01-01T00:00:00+08:00", target),
    )
    sessions._add_message(target, "user", "只在第一百条之后的旧作品", "", "")
    for index in range(100):
        sid = sessions.create_session("agent")["session"]["session_id"]
        db.execute(
            "UPDATE agent_sessions SET updated_at=? WHERE session_id=?",
            ("2026-02-%02dT00:00:00+08:00" % (index % 28 + 1), sid),
        )

    hits = projects.list(query="第一百条之后")["projects"]
    assert [item["session_id"] for item in hits] == [target]
    db.close()


def test_title_cas_rejects_stale_and_invalid_writes_without_mutation(tmp_path):
    projects, sessions, db = make_service(tmp_path / "title-cas.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]

    titled = projects.rename(sid, "家庭阅读", 1)
    assert (titled["title"], titled["index_revision"]) == ("家庭阅读", 2)

    with pytest.raises(SessionError) as conflict:
        projects.rename(sid, "旧窗口覆盖", 1)
    assert conflict.value.code == "E_PROJECT_REVISION_CONFLICT"
    with pytest.raises(SessionError) as invalid:
        projects.rename(sid, "x" * 121, 2)
    assert invalid.value.code == "E_PROJECT_TITLE"

    unchanged = projects.detail(sid)
    assert (unchanged["title"], unchanged["index_revision"]) == ("家庭阅读", 2)
    db.close()


def _insert_busy_state(db, sid, kind):
    stamp = "2026-11-13T12:00:00+08:00"
    if kind == "pending_confirmation":
        db.execute(
            "INSERT INTO agent_session_confirmations(session_id,confirmation_id,action,args,digest,"
            "state,created_at,expires_at,decided_at,result,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (sid, "cfm_busy", "start_render", "{}", "digest", "pending",
             stamp, "2026-11-13T13:00:00+08:00", "", "", stamp),
        )
    elif kind in ("pending_intent", "unknown_intent"):
        state = "pending" if kind == "pending_intent" else "unknown"
        db.execute(
            "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,state,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (sid, "request-busy", "render", state, stamp, stamp),
        )
    elif kind == "active_task":
        task_id = "task_busy"
        db.execute(
            "INSERT INTO tasks(task_id,type,state,request,created_at) VALUES(?,?,?,?,?)",
            (task_id, "mix", "running", "{}", stamp),
        )
        db.execute(
            "UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
            (json.dumps({"system": "v2", "task_id": task_id}), sid),
        )
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind",
    ["pending_confirmation", "pending_intent", "unknown_intent", "active_task"],
)
def test_archive_rejects_busy_work_without_hiding_or_mutating_project(tmp_path, kind):
    projects, sessions, db = make_service(tmp_path / ("busy-" + kind + ".sqlite"))
    sid = sessions.create_session("agent")["session"]["session_id"]
    _insert_busy_state(db, sid, kind)

    with pytest.raises(SessionError) as blocked:
        projects.archive(sid, True, 1)
    assert blocked.value.code == "E_PROJECT_BUSY"
    record = db.query_one(
        "SELECT archived,revision FROM project_space_index WHERE session_id=?", (sid,)
    )
    assert tuple(record) == (0, 1)
    assert sid in {item["session_id"] for item in projects.list()["projects"]}
    db.close()


def test_archived_project_restores_without_losing_session_content(tmp_path):
    projects, sessions, db = make_service(tmp_path / "restore.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    sessions._add_message(sid, "user", "恢复后仍可继续", "", "")
    set_manifest(db, sid, ["恢复素材.mp4"])
    sessions.select_session("agent", sid, 0)

    archived = projects.archive(sid, True, 1)
    assert (archived["archived"], archived["index_revision"]) == (1, 2)
    assert sessions.selected_session("agent") == {"session_id": "", "revision": 2}
    assert sid not in {item["session_id"] for item in projects.list()["projects"]}
    assert sid in {
        item["session_id"] for item in projects.list(archived=True)["projects"]
    }

    restored = projects.archive(sid, False, 2)
    assert (restored["archived"], restored["index_revision"]) == (0, 3)
    assert sessions.selected_session("agent") == {"session_id": "", "revision": 2}
    detail = projects.detail(sid)
    assert detail["snapshot"]["manifest"]["assets"][0]["name"] == "恢复素材.mp4"
    assert detail["snapshot"]["session"]["session_id"] == sid
    assert sid in {item["session_id"] for item in projects.list()["projects"]}
    db.close()


def test_open_allows_same_busy_project_and_rejects_busy_switch(tmp_path):
    projects, sessions, db = make_service(tmp_path / "open-busy.sqlite")
    current = sessions.create_session("agent")["session"]["session_id"]
    target = sessions.create_session("agent")["session"]["session_id"]
    sessions.select_session("agent", current, 0)
    _insert_busy_state(db, current, "pending_confirmation")

    same = projects.open(current, 1)
    assert same == {"session_id": current, "revision": 1}

    with pytest.raises(SessionError) as blocked:
        projects.open(target, 1)
    assert blocked.value.code == "E_PROJECT_BUSY"
    assert sessions.selected_session("agent") == {"session_id": current, "revision": 1}
    db.close()


def test_open_rejects_archived_and_stale_selection_without_switching(tmp_path):
    projects, sessions, db = make_service(tmp_path / "open-cas.sqlite")
    current = sessions.create_session("agent")["session"]["session_id"]
    archived = sessions.create_session("agent")["session"]["session_id"]
    sessions.select_session("agent", current, 0)
    projects.archive(archived, True, 1)

    with pytest.raises(SessionError) as archived_error:
        projects.open(archived, 1)
    assert archived_error.value.code == "E_PROJECT_ARCHIVED"

    with pytest.raises(SessionError) as stale:
        projects.open(current, 0)
    assert stale.value.code == "E_SELECTION_CONFLICT"
    assert sessions.selected_session("agent") == {"session_id": current, "revision": 1}
    db.close()


def test_subtitle_unknown_is_busy_while_generation_draft_is_not(tmp_path):
    projects, sessions, db = make_service(tmp_path / "busy-boundaries.sqlite")
    subtitle = sessions.create_session("agent")["session"]["session_id"]
    draft = sessions.create_session("agent")["session"]["session_id"]
    stamp = "2026-11-13T12:00:00+08:00"
    db.execute(
        "INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at)"
        " VALUES(?,?,?,?,?)",
        (
            subtitle,
            "subtitle:job-unknown",
            "digest",
            json.dumps({"state": "unknown"}),
            stamp,
        ),
    )
    db.execute(
        "INSERT INTO agent_story_generations(generation_id,session_id,prepare_request_id,"
        "prepare_digest,status,record_json,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        ("generation-draft", draft, "request-draft", "digest", "draft", "{}", stamp, stamp),
    )

    assert projects.detail(subtitle)["busy"] is True
    assert projects.detail(draft)["busy"] is False
    listed = {item["session_id"]: item for item in projects.list()["projects"]}
    assert listed[subtitle]["busy"] is True
    assert listed[draft]["busy"] is False
    with pytest.raises(SessionError) as blocked:
        projects.archive(subtitle, True, 1)
    assert blocked.value.code == "E_PROJECT_BUSY"
    assert projects.archive(draft, True, 1)["archived"] == 1
    db.close()


def test_asset_and_task_lookup_do_not_leak_across_sessions(tmp_path):
    projects, sessions, db = make_service(tmp_path / "isolation.sqlite")
    owner = sessions.create_session("agent")["session"]["session_id"]
    other = sessions.create_session("agent")["session"]["session_id"]
    set_manifest(db, owner, ["只属于当前作品.mp4"])
    media = tmp_path / "只属于当前作品.mp4"
    media.write_bytes(b"fixture")
    db.execute(
        "INSERT INTO assets(asset_id,path,name,created_at) VALUES(?,?,?,?)",
        ("asset-1", str(media), media.name, "2026-11-13T12:00:00+08:00"),
    )
    sessions.append_event(
        owner,
        "",
        "execution_result",
        {
            "task_id": "task-owner",
            "kind": "私有任务类型",
            "state": "succeeded",
            "files": [],
        },
    )

    assert projects.asset(owner, "asset-1")["name"] == "只属于当前作品.mp4"
    with pytest.raises(SessionError) as asset_error:
        projects.asset(other, "asset-1")
    assert asset_error.value.code == "E_PROJECT_ASSET_NOT_FOUND"

    with pytest.raises(SessionError) as task_error:
        projects.task(other, "task-owner")
    assert task_error.value.code == "E_PROJECT_TASK_NOT_FOUND"

    assert [item["session_id"] for item in projects.list(query="私有任务类型")["projects"]] == [
        owner
    ]
    db.close()


def test_schema11_migration_preserves_selection_session_and_original_documents(tmp_path):
    path = tmp_path / "legacy.sqlite"
    db = Database(path)
    sessions = AgentSessionService(SimpleNamespace(db=db, settings={}))
    sid = sessions.create_session("agent")["session"]["session_id"]
    set_manifest(db, sid, ["旧版素材.mp4"])
    sessions._add_message(sid, "user", "旧版会话消息", "", "")
    story = sessions._story_drafts().save(
        sid, story_content("旧版故事标题"), 0, "legacy-story", "旧版故事来源"
    )
    speech = sessions._speech_drafts().save(
        sid, speech_content("旧版口播标题"), 0, "legacy-speech", "旧版口播来源"
    )
    sessions.select_session("agent", sid, 0)
    original_story = db.query_one(
        "SELECT * FROM agent_session_story_revisions WHERE session_id=? AND revision=1", (sid,)
    )
    original_speech = db.query_one(
        "SELECT * FROM agent_session_speech_revisions WHERE session_id=? AND revision=1", (sid,)
    )
    original_session = db.query_one("SELECT * FROM agent_sessions WHERE session_id=?", (sid,))
    db.execute("UPDATE schema_meta SET value='11' WHERE key='schema_version'")
    db.execute("DROP TABLE project_space_index")
    db.close()

    migrated = Database(path)
    reopened = AgentSessionService(SimpleNamespace(db=migrated, settings={}))
    row = migrated.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")
    selected = migrated.query_one(
        "SELECT session_id,revision FROM agent_session_selection WHERE workspace='agent'"
    )
    record = migrated.query_one(
        "SELECT session_id,title,archived,revision FROM project_space_index WHERE session_id=?",
        (sid,),
    )
    migrated_story = migrated.query_one(
        "SELECT * FROM agent_session_story_revisions WHERE session_id=? AND revision=1", (sid,)
    )
    migrated_speech = migrated.query_one(
        "SELECT * FROM agent_session_speech_revisions WHERE session_id=? AND revision=1", (sid,)
    )
    migrated_session = migrated.query_one(
        "SELECT * FROM agent_sessions WHERE session_id=?", (sid,)
    )

    assert row["value"] == str(DB_SCHEMA_VERSION)
    assert tuple(selected) == (sid, 1)
    assert tuple(record) == (sid, "", 0, 1)
    assert tuple(migrated_story) == tuple(original_story)
    assert tuple(migrated_speech) == tuple(original_speech)
    assert tuple(migrated_session) == tuple(original_session)
    assert reopened.get_session(sid)["story_draft"]["content"]["title"] == story["content"]["title"]
    assert reopened.get_session(sid)["speech_draft"]["title"] == speech["title"]
    migrated.close()


def test_schema11_to_12_migration_rolls_back_ddl_backfill_and_version_on_abort(tmp_path):
    path = tmp_path / "migration-abort.sqlite"
    db = Database(path)
    sessions = AgentSessionService(SimpleNamespace(db=db, settings={}))
    sid = sessions.create_session("agent")["session"]["session_id"]
    sessions._add_message(sid, "user", "迁移失败仍需保留的会话", "", "")
    sessions.select_session("agent", sid, 0)
    original_selection = db.query_one(
        "SELECT session_id,revision FROM agent_session_selection WHERE workspace='agent'"
    )
    db.execute("UPDATE schema_meta SET value='11' WHERE key='schema_version'")
    db.execute("DROP TABLE project_space_index")
    db.execute(
        "CREATE TRIGGER abort_schema12 BEFORE INSERT ON schema_meta"
        f" WHEN NEW.key='schema_version' AND NEW.value='{DB_SCHEMA_VERSION}'"
        " BEGIN SELECT RAISE(ABORT,'schema12 abort'); END"
    )
    db.close()

    with pytest.raises(sqlite3.DatabaseError, match="schema12 abort"):
        Database(path)

    raw = sqlite3.connect(path)
    try:
        assert raw.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone() == ("11",)
        assert raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='project_space_index'"
        ).fetchone() is None
        assert raw.execute(
            "SELECT session_id,revision FROM agent_session_selection WHERE workspace='agent'"
        ).fetchone() == tuple(original_selection)
        assert raw.execute(
            "SELECT text FROM agent_session_messages WHERE session_id=?", (sid,)
        ).fetchone() == ("迁移失败仍需保留的会话",)
    finally:
        raw.close()


def test_move_changes_workspace_and_clears_selection(tmp_path):
    projects, sessions, db = make_service(tmp_path / "move.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    sessions._add_message(sid, "user", "移动前的作品需求", "", "")
    sessions._story_drafts().save(sid, story_content("移动测试故事"), 0, "move-story", "")
    set_manifest(db, sid, ["移动素材.mp4"])
    sessions.select_session("agent", sid, 0)
    detail = projects.detail(sid)
    revision = detail["index_revision"]

    moved = projects.move(sid, "mix", revision, "move-request-1")

    assert moved["workspace"] == "mix"
    assert moved["index_revision"] == revision + 1
    assert moved["title"] == detail["title"]
    assert moved["snapshot"]["story_draft"]["content"]["title"] == "移动测试故事"
    assert moved["snapshot"]["manifest"]["assets"][0]["name"] == "移动素材.mp4"
    assert sessions.selected_session("agent")["session_id"] == ""
    assert [item["session_id"] for item in projects.list()["projects"]] == [sid]
    event = db.query_one(
        "SELECT payload FROM agent_session_events WHERE session_id=? AND event_type='session_moved'",
        (sid,),
    )
    assert json.loads(event["payload"]) == {
        "from": "agent", "to": "mix", "client_request_id": "move-request-1"}
    db.close()


def test_move_rejects_stale_revision_busy_and_invalid_workspace(tmp_path):
    projects, sessions, db = make_service(tmp_path / "move-reject.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    revision = projects.detail(sid)["index_revision"]

    with pytest.raises(SessionError) as stale:
        projects.move(sid, "mix", revision + 5, "move-stale")
    assert stale.value.code == "E_PROJECT_REVISION_CONFLICT"
    with pytest.raises(SessionError) as workspace:
        projects.move(sid, "unknown", revision, "move-workspace")
    assert workspace.value.code == "E_WORKSPACE"
    with pytest.raises(SessionError) as request:
        projects.move(sid, "mix", revision, "bad request id")
    assert request.value.code == "E_PROJECT_REQUEST_ID"

    sessions._active[sid] = "move-busy-run"
    with pytest.raises(SessionError) as busy:
        projects.move(sid, "mix", revision, "move-busy")
    assert busy.value.code == "E_PROJECT_BUSY"
    sessions._active.pop(sid, None)

    current = projects.detail(sid)
    assert (current["workspace"], current["index_revision"]) == ("agent", revision)
    db.close()


def _seed_deletable(db, sid):
    stamp = "2026-11-13T12:00:00+08:00"
    db.execute(
        "INSERT INTO agent_session_events(session_id,seq,run_id,event_type,payload,ts)"
        " SELECT ?,COALESCE(MAX(seq),0)+1,'','execution_result','{}',?"
        " FROM agent_session_events WHERE session_id=?", (sid, stamp, sid))
    db.execute(
        "INSERT INTO agent_session_plans(session_id,plan_revision,plan,rationale,generated_by,"
        "source_text,created_at) VALUES(?,1,'{}','','test','',?)", (sid, stamp))
    db.execute(
        "INSERT INTO agent_session_story_revisions(session_id,revision,story_id,client_request_id,"
        "request_digest,document_json,source_text,created_at)"
        " VALUES(?,1,'story_del','req','digest','{}','',?)", (sid, stamp))
    db.execute(
        "INSERT INTO agent_session_story_heads(session_id,story_id,current_revision,updated_at)"
        " VALUES(?,'story_del',1,?)", (sid, stamp))
    db.execute(
        "INSERT INTO project_task_references(session_id,source_session_id,task_id,kind,created_at)"
        " VALUES(?,?,'task_del','render',?)", (sid, sid, stamp))
    db.execute(
        "INSERT INTO project_delete_receipts(session_id,client_request_id,source_revision,"
        "snapshot_json,created_at) VALUES(?,?,1,'{}',?)", ("sess_receiptprobe", "probe", stamp))
    db.execute("DELETE FROM project_delete_receipts WHERE session_id='sess_receiptprobe'")


def test_delete_removes_session_rows_and_keeps_shared_assets(tmp_path):
    projects, sessions, db = make_service(tmp_path / "delete.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    other = sessions.create_session("agent")["session"]["session_id"]
    set_manifest(db, sid, ["共享素材.mp4"])
    set_manifest(db, other, ["共享素材.mp4"])
    _seed_deletable(db, sid)
    db.execute(
        "INSERT INTO project_copy_receipts(source_session_id,client_request_id,request_digest,"
        "target_session_id,source_version,mapping_json,created_at)"
        " VALUES(?,?,?,?,?,?,?)", (other, "copy-del", "digest", sid, "v", "{}", "2026-11-13T12:00:00+08:00"))
    revision = projects.detail(sid)["index_revision"]

    result = projects.delete(sid, revision, "delete-request-1")

    assert result["deleted"] is True
    assert db.query_one("SELECT 1 FROM agent_sessions WHERE session_id=?", (sid,)) is None
    assert db.query_one("SELECT 1 FROM project_space_index WHERE session_id=?", (sid,)) is None
    for table in ("agent_session_events", "agent_session_plans", "agent_session_story_revisions",
                  "agent_session_story_heads", "project_task_references"):
        assert db.query_one(f"SELECT 1 FROM {table} WHERE session_id=?", (sid,)) is None
    assert db.query_one(
        "SELECT 1 FROM project_copy_receipts WHERE source_session_id=? OR target_session_id=?",
        (sid, sid)) is None
    receipt = db.query_one(
        "SELECT snapshot_json FROM project_delete_receipts WHERE session_id=?", (sid,))
    snapshot = json.loads(receipt["snapshot_json"])
    assert snapshot["asset_ids"] == ["asset-1"]
    assert snapshot["copied_from"] == other
    assert projects.detail(other)["snapshot"]["manifest"]["assets"][0]["name"] == "共享素材.mp4"
    assert db.query_one("SELECT 1 FROM assets") is None
    db.close()


def test_delete_rejects_selected_busy_and_stale_and_replays_receipt(tmp_path):
    projects, sessions, db = make_service(tmp_path / "delete-reject.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    revision = projects.detail(sid)["index_revision"]
    sessions.select_session("agent", sid, 0)

    with pytest.raises(SessionError) as selected:
        projects.delete(sid, revision, "delete-selected")
    assert selected.value.code == "E_PROJECT_SELECTED"
    sessions.clear_selected_session("agent", 1)

    with pytest.raises(SessionError) as stale:
        projects.delete(sid, revision + 4, "delete-stale")
    assert stale.value.code == "E_PROJECT_REVISION_CONFLICT"

    sessions._active[sid] = "delete-busy-run"
    with pytest.raises(SessionError) as busy:
        projects.delete(sid, revision, "delete-busy")
    assert busy.value.code == "E_PROJECT_BUSY"
    sessions._active.pop(sid, None)

    projects.delete(sid, revision, "delete-once")
    replay = projects.delete(sid, revision, "delete-once")
    assert replay["deleted"] is True and replay["replay"] is True
    with pytest.raises(SessionError) as other_request:
        projects.delete(sid, revision, "delete-other")
    assert other_request.value.code == "E_PROJECT_DELETED"
    assert other_request.value.status == 410
    db.close()
