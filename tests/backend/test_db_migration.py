# -*- coding: utf-8 -*-
"""数据库向前迁移与短事务（FIX-03/04/05 的底座）。

规矩：
* 旧库就地升级：只加列、加表，不改旧数据、不猜用户意图；
* 迁移可重复执行（第二次打开不能再 ALTER 一遍，也不能报错）；
* `transaction()` 必须真的「要么全成要么全回滚」，否则原子认领只是说法。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from jiuri import db as db_module  # noqa: E402
from jiuri import upgrade_backup as recovery  # noqa: E402
from jiuri.db import DB_SCHEMA_VERSION, Database  # noqa: E402

#: 迁移前的确认表结构（FIX-03 之前的形态）
LEGACY_CONFIRMATIONS = """
CREATE TABLE agent_session_confirmations (
    session_id      TEXT NOT NULL,
    confirmation_id TEXT NOT NULL,
    run_id          TEXT NOT NULL DEFAULT '',
    action          TEXT NOT NULL,
    args            TEXT NOT NULL,
    digest          TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'pending',
    created_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL DEFAULT '',
    decided_at      TEXT NOT NULL DEFAULT '',
    result          TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_id, confirmation_id)
);
"""

V23_CONFIG = b'{"fixture":"p4-v23-synthetic","theme":"synthetic"}'
V24_CANVAS_TABLES = ("creation_canvases", "creation_canvas_revisions")


def _legacy_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(LEGACY_CONFIRMATIONS)
        conn.execute(
            "INSERT INTO agent_session_confirmations(session_id, confirmation_id, run_id,"
            " action, args, digest, state, created_at, expires_at)"
            " VALUES('s1','cfm_old','','start_render','{}','d1','pending',"
            "'2026-10-29T10:00:00+08:00','2026-10-29T10:30:00+08:00')")
        conn.commit()
    finally:
        conn.close()


def _columns(db: Database, table: str) -> set[str]:
    return {row["name"] for row in db.query("PRAGMA table_info(%s)" % table)}


def _v23_fixture(root: Path, version: int = 23) -> Path:
    """Build a profile with the tables available at the requested historical version."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "tasks.db"
    Database(path).close()
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.executescript("""
            DROP TABLE IF EXISTS generation_request_receipts;
            DROP TABLE ops_failure_annotations;
            DROP TABLE generation_plugin_jobs;
            DROP TABLE generation_records;
            DROP TABLE generation_conversations;
            DROP TABLE generation_media_files;
        """)
        if version == 23:
            conn.executescript('DROP TABLE creation_canvas_revisions; DROP TABLE creation_canvases;')
        conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (str(version),))
        conn.execute(
            "INSERT INTO agent_sessions(session_id, workspace, state, created_at, updated_at)"
            " VALUES('session-p4','agent','idle','2026-11-22T09:00:00+08:00',"
            "'2026-11-22T09:05:00+08:00')")
        conn.execute(
            "INSERT INTO tasks(task_id, client_request_id, type, state, stage, progress,"
            " message, request, result, output_dir, created_at, started_at, finished_at,"
            " seq, queue_position, estimated_wait_seconds, rate_limited, next_attempt_at,"
            " physical_attempts, last_http_status)"
            " VALUES('task-p4','request-p4','mix','succeeded','done',1.0,'synthetic',"
            "'{\"fixture\":\"task\"}','{\"outputs\":[]}','','2026-11-22T09:10:00+08:00',"
            "'2026-11-22T09:10:01+08:00','2026-11-22T09:10:02+08:00',7,3,0,0,NULL,2,200)")
        conn.execute(
            "INSERT INTO events(task_id, seq, payload) VALUES"
            "('task-p4',1,'{\"event\":\"synthetic\"}')")
        conn.execute(
            "INSERT INTO task_history(task_id, category_id, hidden, revision, updated_at)"
            " VALUES('task-p4','',0,1,'2026-11-22T09:10:02+08:00')")
        conn.execute(
            "INSERT INTO agent_session_events(session_id, seq, run_id, event_type, payload, ts)"
            " VALUES('session-p4',1,'run-p4','synthetic','{}',"
            "'2026-11-22T09:00:00+08:00')")
        conn.execute(
            "INSERT INTO agent_session_messages(session_id, message_id, role, text,"
            " client_message_id, run_id, ts) VALUES('session-p4','message-p4','user',"
            "'synthetic','client-message-p4','run-p4','2026-11-22T09:00:00+08:00')")
        conn.execute(
            "INSERT INTO agent_session_confirmations(session_id, confirmation_id, run_id,"
            " action, args, digest, state, created_at, expires_at, client_request_id,"
            " request_body, request_digest, snapshot, updated_at)"
            " VALUES('session-p4','cfm_old','run-p4','start_render','{}','d1','pending',"
            "'2026-11-22T09:00:00+08:00','2026-11-22T09:30:00+08:00','request-p4',"
            "'{}','d1','','')")
        conn.execute(
            "INSERT INTO project_space_index(session_id,title,archived,revision,created_at,"
            "updated_at) VALUES('session-p4','Synthetic Project',0,1,"
            "'2026-11-22T09:00:00+08:00','2026-11-22T09:05:00+08:00')")
        conn.commit()
        assert conn.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == str(version)
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'creation_canvas%'"
        ).fetchone()[0] == (0 if version == 23 else 2)
    finally:
        conn.close()
    (root / "config.json").write_bytes(V23_CONFIG)
    return path


def _table_fingerprints(path: Path) -> dict[str, tuple]:
    conn = sqlite3.connect(str(path))
    try:
        tables = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' AND name <> 'schema_meta' ORDER BY name")
        ]
        fingerprints = {}
        for table in tables:
            quoted = table.replace('"', '""')
            info = conn.execute(f'PRAGMA table_info("{quoted}")').fetchall()
            columns = tuple(
                (row[1], row[2], row[3], row[4], row[5]) for row in info)
            rows = sorted(
                json.dumps(list(row), ensure_ascii=False, separators=(",", ":"), default=repr)
                for row in conn.execute(f'SELECT * FROM "{quoted}"'))
            digest = hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()
            fingerprints[table] = (columns, len(rows), digest)
        return fingerprints
    finally:
        conn.close()


def _schema_version(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0])
    finally:
        conn.close()


def _schema_objects(path: Path) -> tuple[tuple[str, str, str], ...]:
    conn = sqlite3.connect(str(path))
    try:
        return tuple(conn.execute(
            "SELECT type, name, tbl_name FROM sqlite_master"
            " WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall())
    finally:
        conn.close()


def _assert_healthy(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def _assert_task_and_config_evidence(root: Path, path: Path) -> None:
    assert (root / "config.json").read_bytes() == V23_CONFIG
    conn = sqlite3.connect(str(path))
    try:
        task = conn.execute(
            "SELECT state, request, result, seq, physical_attempts FROM tasks"
            " WHERE task_id='task-p4'").fetchone()
        assert task == ("succeeded", '{"fixture":"task"}', '{"outputs":[]}', 7, 2)
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
        assert conn.execute(
            "SELECT state FROM agent_session_confirmations"
            " WHERE confirmation_id='cfm_old'").fetchone()[0] == "pending"
    finally:
        conn.close()


def test_legacy_database_is_upgraded_in_place(tmp_path):
    path = tmp_path / "legacy.db"
    _legacy_db(path)

    db = Database(path)

    columns = _columns(db, "agent_session_confirmations")
    for name in ("client_request_id", "request_body", "request_digest", "snapshot",
                 "updated_at"):
        assert name in columns, name
    assert "agent_submission_intents" in {
        row["name"] for row in db.query(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"agent_session_story_heads", "agent_session_story_revisions"} <= {
        row["name"] for row in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"agent_session_subtitle_heads", "agent_session_subtitle_revisions", "agent_session_subtitle_jobs"} <= {
        row["name"] for row in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"creation_canvases", "creation_canvas_revisions"} <= {
        row["name"] for row in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
    row = db.query_one("SELECT * FROM agent_session_confirmations WHERE confirmation_id = ?",
                       ("cfm_old",))
    assert row is not None, "迁移不许丢掉旧确认"
    assert row["state"] == "pending", "迁移不许替用户决定旧确认的去向"
    assert row["snapshot"] == "" and row["updated_at"] == "", \
        "旧行没有冻结负载：留空标记，等重新确认"
    assert db.query_one("SELECT value FROM schema_meta WHERE key = 'schema_version'"
                        )["value"] == str(DB_SCHEMA_VERSION)
    db.close()


def test_reopening_an_upgraded_database_is_idempotent(tmp_path):
    path = tmp_path / "legacy.db"
    _legacy_db(path)
    Database(path).close()
    again = Database(path)          # 第二次打开：current 已经是 v2，不能再 ALTER/报错
    assert "snapshot" in _columns(again, "agent_session_confirmations")
    assert again.query_one("SELECT COUNT(*) AS n FROM agent_session_confirmations")["n"] == 1
    assert again.query_one("SELECT COUNT(*) AS n FROM agent_session_story_heads")["n"] == 0
    assert again.query_one("SELECT COUNT(*) AS n FROM creation_canvas_revisions")["n"] == 0
    again.close()


def test_v23_database_migrates_to_v24_and_backup_is_restorable(tmp_path):
    root = tmp_path / "profile"
    path = _v23_fixture(root)
    before = _table_fingerprints(path)
    config_sha = hashlib.sha256(V23_CONFIG).hexdigest()

    connection = sqlite3.connect(str(path))
    try:
        receipt = recovery.create_backup(root, connection)
    finally:
        connection.close()

    assert receipt["verified"] is True
    backup, manifest = recovery.validate_backup(root, receipt["backup_id"])
    assert manifest["files"]["config.json"]["sha256"] == config_sha
    assert _schema_version(backup / "tasks.db") == 23
    assert _table_fingerprints(backup / "tasks.db") == before

    db = Database(path)
    db.close()

    assert _schema_version(path) == DB_SCHEMA_VERSION
    after = _table_fingerprints(path)
    for table, fingerprint in before.items():
        assert after[table] == fingerprint, table
    conn = sqlite3.connect(str(path))
    try:
        assert {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name IN (?, ?)", V24_CANVAS_TABLES)
        } == set(V24_CANVAS_TABLES)
        assert conn.execute("SELECT COUNT(*) FROM creation_canvases").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM creation_canvas_revisions").fetchone()[0] == 0
    finally:
        conn.close()
    _assert_healthy(path)
    _assert_task_and_config_evidence(root, path)

    assert recovery.restore_backup(
        root, receipt["backup_id"], receipt["manifest_sha256"])["restored"] is True
    assert _schema_version(path) == 23
    assert _table_fingerprints(path) == before
    assert (root / "config.json").read_bytes() == V23_CONFIG
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'creation_canvas%'"
        ).fetchone()[0] == 0
    finally:
        conn.close()
    _assert_healthy(path)
    _assert_task_and_config_evidence(root, path)


def test_v24_reopen_is_idempotent_and_preserves_compatible_rows(tmp_path):
    root = tmp_path / "profile"
    path = _v23_fixture(root, version=24)
    before = _table_fingerprints(path)

    Database(path).close()
    first = _table_fingerprints(path)
    first_objects = _schema_objects(path)
    Database(path).close()
    second = _table_fingerprints(path)

    assert first == second
    assert _schema_objects(path) == first_objects
    for table, fingerprint in before.items():
        assert second[table] == fingerprint, table
    assert _schema_version(path) == DB_SCHEMA_VERSION
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM creation_canvases").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM creation_canvas_revisions").fetchone()[0] == 0
    finally:
        conn.close()
    _assert_healthy(path)
    _assert_task_and_config_evidence(root, path)


def test_v24_canvas_migration_ddl_failure_rolls_back_partial_schema(
        tmp_path, monkeypatch):
    root = tmp_path / "profile"
    path = _v23_fixture(root)
    before = _table_fingerprints(path)
    ddl_seen = []
    real_connect = db_module.sqlite3.connect

    class FailingConnection(sqlite3.Connection):
        def execute(self, sql, parameters=(), /):
            normalized = " ".join(str(sql).split())
            if normalized.startswith("CREATE TABLE") and "creation_canvas_revisions" in normalized:
                raise sqlite3.OperationalError("injected v24 DDL failure")
            if normalized.startswith("CREATE TABLE IF NOT EXISTS creation_canvases"):
                ddl_seen.append("creation_canvases")
            return super().execute(sql, parameters)

    def connect_with_injected_failure(*args, **kwargs):
        kwargs["factory"] = FailingConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(db_module.sqlite3, "connect", connect_with_injected_failure)
    with pytest.raises(sqlite3.OperationalError, match="injected v24 DDL failure"):
        Database(path)

    assert ddl_seen == ["creation_canvases"]
    verify = real_connect(str(path))
    try:
        assert verify.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == "23"
        assert verify.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'creation_canvas%'"
        ).fetchone()[0] == 0
    finally:
        verify.close()
    assert _schema_version(path) == 23
    assert _table_fingerprints(path) == before
    _assert_healthy(path)
    _assert_task_and_config_evidence(root, path)


def test_future_profile_refused_before_any_schema_or_journal_change(tmp_path):
    path = tmp_path / 'future.db'
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE schema_meta(key TEXT PRIMARY KEY,value TEXT); CREATE TABLE future_data(v TEXT);")
    conn.execute("INSERT INTO schema_meta VALUES('schema_version',?)", (str(DB_SCHEMA_VERSION + 1),))
    conn.execute("INSERT INTO future_data VALUES('user edit')")
    conn.commit()
    conn.close()
    original = path.read_bytes()
    with pytest.raises(RuntimeError, match='数据库版本'):
        Database(path)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_transaction_rolls_back_everything(tmp_path):
    db = Database(tmp_path / "tx.db")
    db.execute("INSERT INTO agent_sessions(session_id, workspace, created_at, updated_at)"
               " VALUES('s1','agent','t','t')")
    with pytest.raises(RuntimeError):
        with db.transaction() as tx:
            tx.execute("UPDATE agent_sessions SET workspace = 'changed' WHERE session_id = 's1'")
            raise RuntimeError("模拟事务中途失败")
    assert db.query_one("SELECT workspace FROM agent_sessions WHERE session_id = 's1'"
                        )["workspace"] == "agent"
    db.close()


def test_nested_transaction_commits_once(tmp_path):
    db = Database(tmp_path / "tx.db")
    db.execute("INSERT INTO agent_sessions(session_id, workspace, created_at, updated_at)"
               " VALUES('s1','agent','t','t')")
    with db.transaction() as outer:
        outer.execute("UPDATE agent_sessions SET workspace = 'outer' WHERE session_id = 's1'")
        with db.transaction() as inner:
            inner.execute("UPDATE agent_sessions SET updated_at = 'inner'"
                          " WHERE session_id = 's1'")
        assert db.in_transaction is True, "内层结束不能提前提交外层事务"
    assert db.in_transaction is False
    row = db.query_one("SELECT workspace, updated_at FROM agent_sessions WHERE session_id = 's1'")
    assert row["workspace"] == "outer" and row["updated_at"] == "inner"
    db.close()
