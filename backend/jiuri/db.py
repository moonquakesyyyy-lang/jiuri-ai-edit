# -*- coding: utf-8 -*-
"""SQLite 持久化：素材、任务、事件。

单连接 + 锁：任务写入都是短事务，避免多线程连接池带来的锁竞争与测试复杂度。
WAL 模式让「查询任务列表」不被「写入进度」阻塞。
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

#: 数据库 schema 的增量迁移版本。旧库只做**向前加列/建表**，不重写既有行。
#: 注意：这与 `jiuri.version.SCHEMA_VERSION`（对外契约/方案 JSON 的 schema 版本，
#: 由 `/api/health` 与 `validation.py` 使用）**不是同一个东西**，所以刻意不同名，
#: 避免有人把库版本当成契约版本用。
DB_SCHEMA_VERSION = 27

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    asset_id     TEXT PRIMARY KEY,
    path         TEXT NOT NULL,
    name         TEXT NOT NULL,
    duration     REAL NOT NULL DEFAULT 0,
    width        INTEGER NOT NULL DEFAULT 0,
    height       INTEGER NOT NULL DEFAULT 0,
    fps          REAL NOT NULL DEFAULT 0,
    has_audio    INTEGER NOT NULL DEFAULT 0,
    video_codec  TEXT NOT NULL DEFAULT '',
    size_bytes   INTEGER NOT NULL DEFAULT 0,
    mtime        REAL NOT NULL DEFAULT 0,
    thumb        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assets_path ON assets(path);

CREATE TABLE IF NOT EXISTS asset_quality (
    asset_id TEXT PRIMARY KEY,
    cache_key TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id            TEXT PRIMARY KEY,
    client_request_id  TEXT,
    type               TEXT NOT NULL,
    state              TEXT NOT NULL,
    stage              TEXT NOT NULL DEFAULT '',
    progress           REAL,
    message            TEXT NOT NULL DEFAULT '',
    request            TEXT NOT NULL,
    result             TEXT,
    error              TEXT,
    output_dir         TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    started_at         TEXT,
    finished_at        TEXT,
    seq                INTEGER NOT NULL DEFAULT 0,
    queue_position     INTEGER NOT NULL DEFAULT 0,
    estimated_wait_seconds REAL,
    rate_limited       INTEGER NOT NULL DEFAULT 0,
    next_attempt_at    TEXT,
    physical_attempts  INTEGER NOT NULL DEFAULT 0,
    last_http_status   INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_client_request
    ON tasks(client_request_id) WHERE client_request_id IS NOT NULL AND client_request_id <> '';

CREATE TABLE IF NOT EXISTS events (
    task_id  TEXT NOT NULL,
    seq      INTEGER NOT NULL,
    payload  TEXT NOT NULL,
    PRIMARY KEY (task_id, seq)
);

-- ---------------------------------------------------------------------------
-- 透明对话 Agent：会话 / 消息 / 事件 / 方案版本 / 确认 / 幂等键
--
-- 纪律：这些表只保存「会话过程」与「方案版本」，**不**保存可写任务状态机。
-- 执行事实唯一来源仍然是 tasks 表（v2 账本）与原引擎任务账本；这里只记 task_id 关联。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agent_session_selection (
    workspace TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS agent_sessions (
    session_id             TEXT PRIMARY KEY,
    workspace              TEXT NOT NULL,
    state                  TEXT NOT NULL DEFAULT 'idle',
    material_root          TEXT NOT NULL DEFAULT '',
    output_dir             TEXT NOT NULL DEFAULT '',
    task_binding           TEXT NOT NULL DEFAULT '',   -- JSON: {"system":"v2|legacy","task_id":...}
    plan_id                TEXT NOT NULL DEFAULT '',
    plan_revision          INTEGER NOT NULL DEFAULT 0,
    asset_manifest         TEXT NOT NULL DEFAULT '',   -- JSON: 不可变素材清单快照
    asset_manifest_revision INTEGER NOT NULL DEFAULT 0,
    operation_ref          TEXT NOT NULL DEFAULT '',
    last_run_id            TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_session_events (
    session_id TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    run_id     TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL,
    payload    TEXT NOT NULL,
    ts         TEXT NOT NULL,
    PRIMARY KEY (session_id, seq)
);

CREATE TABLE IF NOT EXISTS agent_session_messages (
    session_id        TEXT NOT NULL,
    message_id        TEXT NOT NULL,
    role              TEXT NOT NULL,
    text              TEXT NOT NULL,
    client_message_id TEXT NOT NULL DEFAULT '',
    run_id            TEXT NOT NULL DEFAULT '',
    ts                TEXT NOT NULL,
    PRIMARY KEY (session_id, message_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_asm_client_message
    ON agent_session_messages(session_id, client_message_id)
    WHERE client_message_id IS NOT NULL AND client_message_id <> '';

CREATE TABLE IF NOT EXISTS agent_session_plans (
    session_id   TEXT NOT NULL,
    plan_revision INTEGER NOT NULL,
    plan         TEXT NOT NULL,
    rationale    TEXT NOT NULL DEFAULT '',
    generated_by TEXT NOT NULL DEFAULT 'unknown',
    source_text  TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    PRIMARY KEY (session_id, plan_revision)
);

CREATE TABLE IF NOT EXISTS agent_session_confirmations (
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
    -- FIX-03/FIX-04：认领时刻冻结的执行负载；空表示旧记录，需要重新确认。
    client_request_id TEXT NOT NULL DEFAULT '',
    request_body    TEXT NOT NULL DEFAULT '',
    request_digest  TEXT NOT NULL DEFAULT '',
    snapshot        TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_id, confirmation_id)
);

CREATE TABLE IF NOT EXISTS agent_session_idempotency (
    session_id  TEXT NOT NULL,
    key         TEXT NOT NULL,
    body_digest TEXT NOT NULL,
    result      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (session_id, key)
);

-- FIX-05：提交意图。写 manager.create 之前先记账；超时/崩溃后只按这个键查询恢复，
-- 不自动重提，也不退回旧绑定。
CREATE TABLE IF NOT EXISTS agent_submission_intents (
    session_id        TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    kind              TEXT NOT NULL DEFAULT '',
    plan_revision     INTEGER NOT NULL DEFAULT 0,
    confirmation_id   TEXT NOT NULL DEFAULT '',
    request_digest    TEXT NOT NULL DEFAULT '',
    state             TEXT NOT NULL DEFAULT 'pending',   -- pending|submitted|unknown|resolved
    task_id           TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (session_id, client_request_id)
);
CREATE INDEX IF NOT EXISTS idx_agent_intent_state
    ON agent_submission_intents(session_id, state, created_at);

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_session_story_heads (
    session_id TEXT PRIMARY KEY,
    story_id TEXT NOT NULL,
    current_revision INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_session_story_revisions (
    session_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    story_id TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    document_json TEXT NOT NULL,
    source_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, revision),
    UNIQUE (session_id, client_request_id)
);

CREATE TABLE IF NOT EXISTS agent_session_subtitle_jobs (
    session_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    input_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, job_id)
);

CREATE TABLE IF NOT EXISTS agent_story_generations (
    generation_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    prepare_request_id TEXT NOT NULL,
    prepare_digest TEXT NOT NULL,
    status TEXT NOT NULL,
    record_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(session_id, prepare_request_id)
);
CREATE INDEX IF NOT EXISTS idx_story_generations_session
    ON agent_story_generations(session_id, created_at);

CREATE TABLE IF NOT EXISTS agent_story_generation_adoptions (
    session_id TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    output_index INTEGER NOT NULL,
    body_digest TEXT NOT NULL,
    result_json TEXT NOT NULL,
    base_revision INTEGER NOT NULL,
    adopted_revision INTEGER NOT NULL,
    PRIMARY KEY(session_id, client_request_id),
    UNIQUE(session_id, generation_id, output_index)
);

CREATE TABLE IF NOT EXISTS agent_story_media_assets (
    asset_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    story_id TEXT NOT NULL,
    shot_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    output_index INTEGER NOT NULL,
    record_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(session_id,generation_id,output_index)
);
CREATE INDEX IF NOT EXISTS idx_story_media_session
    ON agent_story_media_assets(session_id,created_at);

CREATE TABLE IF NOT EXISTS agent_session_speech_heads (
    session_id TEXT PRIMARY KEY,
    speech_id TEXT NOT NULL,
    current_revision INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_session_speech_revisions (
    session_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    speech_id TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    document_json TEXT NOT NULL,
    source_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY(session_id,revision),
    UNIQUE(session_id,client_request_id)
);
CREATE TABLE IF NOT EXISTS agent_speech_generations (
    generation_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    prepare_request_id TEXT NOT NULL,
    prepare_digest TEXT NOT NULL,
    status TEXT NOT NULL,
    record_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(session_id,prepare_request_id)
);
CREATE INDEX IF NOT EXISTS idx_speech_generations_session
    ON agent_speech_generations(session_id,created_at);
CREATE TABLE IF NOT EXISTS agent_speech_generation_adoptions (
    session_id TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    output_index INTEGER NOT NULL,
    body_digest TEXT NOT NULL,
    result_json TEXT NOT NULL,
    speech_revision INTEGER NOT NULL,
    PRIMARY KEY(session_id,client_request_id),
    UNIQUE(session_id,generation_id,output_index)
);
CREATE TABLE IF NOT EXISTS agent_speech_audio_assets (
    asset_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    speech_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    segment_id TEXT NOT NULL,
    output_index INTEGER NOT NULL,
    record_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(session_id,generation_id,output_index)
);
CREATE INDEX IF NOT EXISTS idx_speech_audio_assets_session
    ON agent_speech_audio_assets(session_id,created_at);

CREATE TABLE IF NOT EXISTS agent_session_subtitle_heads (
    session_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    current_revision INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_session_subtitle_revisions (
    session_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    document_id TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    document_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, revision),
    UNIQUE (session_id, client_request_id)
);

CREATE TABLE IF NOT EXISTS agent_session_precut_heads (
    session_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    current_revision INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_session_precut_revisions (
    session_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    document_id TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    document_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, revision),
    UNIQUE (session_id, client_request_id)
);

CREATE TABLE IF NOT EXISTS agent_precut_semantic_reviews (
    session_id TEXT NOT NULL,
    review_id TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    state TEXT NOT NULL,
    record_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, review_id),
    UNIQUE (session_id, client_request_id)
);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._reject_future_schema()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._closed = False
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                # WAL 模式需要在 db 旁边建 -wal/-shm 文件;若目录受限,降级到 DELETE
                try:
                    self._conn.execute("PRAGMA journal_mode=DELETE")
                except sqlite3.OperationalError as exc:
                    raise RuntimeError(
                        f"无法初始化数据库 {self.path}:\n"
                        f"WAL 与 DELETE 日志模式均失败,请检查目录 {self.path.parent} 的写权限。\n"
                        f"原始错误: {exc}"
                    ) from exc
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            self._conn.commit()
            try:
                self._migrate()
            except BaseException:
                self._conn.close()
                self._closed = True
                raise

    def _reject_future_schema(self) -> None:
        if not self.path.is_file():
            return
        database_uri = "file:" + quote(self.path.resolve().as_posix(), safe="/:\\") + "?mode=ro"
        probe = sqlite3.connect(database_uri, uri=True, timeout=5)
        try:
            exists = probe.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone()
            if not exists:
                return
            row = probe.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
            if row is None:
                return
            try:
                current = int(row[0])
            except (TypeError, ValueError):
                return
            if current > DB_SCHEMA_VERSION:
                raise RuntimeError(
                    f"数据库版本 {current} 高于当前版本 {DB_SCHEMA_VERSION}，请使用新版客户端打开。")
        finally:
            probe.close()

    # ---------------- 增量迁移 ----------------
    def _migrate(self) -> None:
        """向前加列 + 记录 schema 版本。旧行保持原样，不猜用户意图。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            current = int(row["value"]) if row else 0
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if current < 2:
                    self._add_missing_columns(
                        "agent_session_confirmations",
                        {
                            "client_request_id": "TEXT NOT NULL DEFAULT ''",
                            "request_body": "TEXT NOT NULL DEFAULT ''",
                            "request_digest": "TEXT NOT NULL DEFAULT ''",
                            "snapshot": "TEXT NOT NULL DEFAULT ''",
                            "updated_at": "TEXT NOT NULL DEFAULT ''",
                        })
                if current < 3:
                    self._add_missing_columns("agent_session_selection", {
                        "revision": "INTEGER NOT NULL DEFAULT 0",
                    })
                if current < 4:
                    self._add_missing_columns("tasks", {
                        "queue_position": "INTEGER NOT NULL DEFAULT 0",
                        "estimated_wait_seconds": "REAL",
                        "rate_limited": "INTEGER NOT NULL DEFAULT 0",
                        "next_attempt_at": "TEXT",
                        "physical_attempts": "INTEGER NOT NULL DEFAULT 0",
                        "last_http_status": "INTEGER",
                    })
                if current < 12:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS project_space_index (
        session_id TEXT PRIMARY KEY REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
        title TEXT NOT NULL DEFAULT '',
        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
                    self._conn.execute("CREATE INDEX IF NOT EXISTS idx_project_space_archive_updated ON project_space_index(archived, updated_at DESC)")
                    self._conn.execute(
                        "INSERT OR IGNORE INTO project_space_index"
                        "(session_id,title,archived,revision,created_at,updated_at)"
                        " SELECT session_id,'',0,1,created_at,updated_at FROM agent_sessions")
                if current < 13:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS project_copy_receipts (
                        source_session_id TEXT NOT NULL, client_request_id TEXT NOT NULL,
                        request_digest TEXT NOT NULL, target_session_id TEXT NOT NULL,
                        source_version TEXT NOT NULL, mapping_json TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY(source_session_id,client_request_id))""")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS project_task_references (
                        session_id TEXT NOT NULL, source_session_id TEXT NOT NULL, task_id TEXT NOT NULL,
                        kind TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY(session_id,task_id))""")
                if current < 14:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS project_copy_resource_maps (
                        source_session_id TEXT NOT NULL, target_session_id TEXT NOT NULL,
                        source_asset_id TEXT NOT NULL, target_asset_id TEXT NOT NULL,
                        media_kind TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY(target_session_id,source_asset_id), UNIQUE(target_session_id,target_asset_id))""")
                if current < 15:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS project_copy_versions (
                        source_session_id TEXT NOT NULL, client_request_id TEXT NOT NULL,
                        version TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY(source_session_id,client_request_id))""")
                if current < 16:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS project_delete_receipts (
                        session_id TEXT PRIMARY KEY, client_request_id TEXT NOT NULL,
                        source_revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL,
                        created_at TEXT NOT NULL)""")
                if current < 17:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS task_categories (
                        category_id TEXT PRIMARY KEY, name TEXT NOT NULL,
                        name_key TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL DEFAULT 1,
                        client_request_id TEXT NOT NULL UNIQUE,
                        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS task_history (
                        task_id TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
                        category_id TEXT NOT NULL DEFAULT '',
                        hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)),
                        revision INTEGER NOT NULL DEFAULT 1,
                        updated_at TEXT NOT NULL,
                        cleanup_json TEXT NOT NULL DEFAULT '')""")
                    self._conn.execute("CREATE INDEX IF NOT EXISTS idx_task_history_category ON task_history(category_id,hidden)")
                if current < 18:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS agent_session_brief_heads (
                        session_id TEXT PRIMARY KEY, brief_id TEXT NOT NULL,
                        current_revision INTEGER NOT NULL CHECK(current_revision > 0),
                        updated_at TEXT NOT NULL)""")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS agent_session_brief_revisions (
                        session_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
                        brief_id TEXT NOT NULL, client_request_id TEXT NOT NULL,
                        request_digest TEXT NOT NULL, document_json TEXT NOT NULL,
                        created_at TEXT NOT NULL, PRIMARY KEY(session_id,revision),
                        UNIQUE(session_id,client_request_id))""")
                if current < 19:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS project_evidence_sources (
                        source_id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                        url TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
                        content_hash TEXT NOT NULL, snapshot_hash TEXT NOT NULL,
                        article_json TEXT NOT NULL, created_at TEXT NOT NULL,
                        UNIQUE(session_id,url,revision))""")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS agent_session_knowledge_heads (
                        session_id TEXT PRIMARY KEY, knowledge_id TEXT NOT NULL,
                        current_revision INTEGER NOT NULL CHECK(current_revision > 0),
                        updated_at TEXT NOT NULL)""")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS agent_session_knowledge_revisions (
                        session_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
                        knowledge_id TEXT NOT NULL, client_request_id TEXT NOT NULL,
                        request_digest TEXT NOT NULL, content_hash TEXT NOT NULL,
                        document_json TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY(session_id,revision), UNIQUE(session_id,client_request_id))""")
                    for table in ('project_evidence_sources', 'agent_session_knowledge_revisions'):
                        self._conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_immutable "
                                           f"BEFORE UPDATE ON {table} BEGIN "
                                           "SELECT RAISE(ABORT, 'immutable evidence revision'); END")
                if current < 20:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS agent_sentence_documents (
                        session_id TEXT NOT NULL, asset_id TEXT NOT NULL,
                        revision INTEGER NOT NULL CHECK(revision > 0), document_json TEXT NOT NULL,
                        PRIMARY KEY(session_id,asset_id,revision))""")
                if current < 21:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS output_quality_reports (
                        task_id TEXT NOT NULL, output_index INTEGER NOT NULL,
                        path TEXT NOT NULL, sha256 TEXT NOT NULL,
                        report_json TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY(task_id,output_index))""")
                if current < 22:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS skill_heads (
                        skill_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('builtin','text')),
                        active_revision INTEGER NOT NULL CHECK(active_revision > 0),
                        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                        state_revision INTEGER NOT NULL DEFAULT 1 CHECK(state_revision > 0))""")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS skill_revisions (
                        skill_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
                        title TEXT NOT NULL, content TEXT NOT NULL, content_sha TEXT NOT NULL,
                        created_at TEXT NOT NULL, PRIMARY KEY(skill_id,revision))""")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS skill_run_snapshots (
                        session_id TEXT NOT NULL, run_id TEXT NOT NULL,
                        snapshot_json TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY(session_id,run_id))""")
                    self._conn.execute("CREATE TRIGGER IF NOT EXISTS skill_revisions_update_immutable "
                        "BEFORE UPDATE ON skill_revisions BEGIN "
                        "SELECT RAISE(ABORT, 'immutable skill version'); END")
                    self._conn.execute("CREATE TRIGGER IF NOT EXISTS skill_revisions_delete_immutable "
                        "BEFORE DELETE ON skill_revisions BEGIN "
                        "SELECT RAISE(ABORT, 'immutable skill version'); END")
                    self._conn.execute("CREATE TRIGGER IF NOT EXISTS skill_run_snapshots_update_immutable "
                        "BEFORE UPDATE ON skill_run_snapshots BEGIN "
                        "SELECT RAISE(ABORT, 'immutable skill run snapshot'); END")
                if current < 23:
                    self._conn.execute("DROP INDEX IF EXISTS idx_story_media_session")
                    self._conn.execute("ALTER TABLE agent_story_generation_adoptions RENAME TO agent_story_generation_adoptions_v22")
                    self._conn.execute("""CREATE TABLE agent_story_generation_adoptions (
                        session_id TEXT NOT NULL, client_request_id TEXT NOT NULL,
                        generation_id TEXT NOT NULL, output_index INTEGER NOT NULL,
                        body_digest TEXT NOT NULL, result_json TEXT NOT NULL,
                        base_revision INTEGER NOT NULL, adopted_revision INTEGER NOT NULL,
                        PRIMARY KEY(session_id,client_request_id))""")
                    self._conn.execute("INSERT INTO agent_story_generation_adoptions SELECT * FROM agent_story_generation_adoptions_v22")
                    self._conn.execute("DROP TABLE agent_story_generation_adoptions_v22")
                    self._conn.execute("ALTER TABLE agent_story_media_assets RENAME TO agent_story_media_assets_v22")
                    self._conn.execute("""CREATE TABLE agent_story_media_assets (
                        asset_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, story_id TEXT NOT NULL,
                        shot_id TEXT NOT NULL, generation_id TEXT NOT NULL, output_index INTEGER NOT NULL,
                        record_json TEXT NOT NULL, created_at TEXT NOT NULL)""")
                    self._conn.execute("INSERT INTO agent_story_media_assets SELECT * FROM agent_story_media_assets_v22")
                    self._conn.execute("DROP TABLE agent_story_media_assets_v22")
                    self._conn.execute("CREATE INDEX idx_story_media_session ON agent_story_media_assets(session_id,created_at)")
                if current < 24:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS creation_canvases (
                        canvas_id TEXT NOT NULL,
                        session_id TEXT NOT NULL REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
                        project_id TEXT NOT NULL,
                        owner_scope TEXT NOT NULL CHECK(owner_scope='single-user-local'),
                        revision INTEGER NOT NULL CHECK(revision > 0),
                        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
                        document_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(session_id,canvas_id)
                    )""")
                    self._conn.execute("CREATE INDEX IF NOT EXISTS idx_creation_canvases_session ON creation_canvases(session_id)")
                    self._conn.execute("CREATE INDEX IF NOT EXISTS idx_creation_canvases_project ON creation_canvases(project_id,updated_at DESC)")
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS creation_canvas_revisions (
                        canvas_id TEXT NOT NULL,
                        revision INTEGER NOT NULL CHECK(revision > 0),
                        session_id TEXT NOT NULL REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
                        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
                        document_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY(session_id,canvas_id,revision),
                        FOREIGN KEY(session_id,canvas_id) REFERENCES creation_canvases(session_id,canvas_id) ON DELETE CASCADE
                    )""")
                    self._conn.execute("""CREATE TRIGGER IF NOT EXISTS creation_canvas_revisions_update_immutable
                        BEFORE UPDATE ON creation_canvas_revisions
                        WHEN NEW.canvas_id != OLD.canvas_id OR NEW.revision != OLD.revision
                          OR NEW.session_id != OLD.session_id OR NEW.document_json != OLD.document_json
                          OR NEW.created_at != OLD.created_at BEGIN
                            SELECT RAISE(ABORT, 'immutable creation canvas revision');
                        END""")
                    self._conn.execute("""CREATE TRIGGER IF NOT EXISTS creation_canvas_revisions_delete_immutable
                        BEFORE DELETE ON creation_canvas_revisions
                        WHEN NOT EXISTS (
                            SELECT 1 FROM creation_canvases
                            WHERE creation_canvases.session_id=OLD.session_id
                              AND creation_canvases.canvas_id=OLD.canvas_id
                              AND creation_canvases.archived=1
                        ) BEGIN
                            SELECT RAISE(ABORT, 'immutable creation canvas revision');
                        END""")
                if current < 25:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS generation_conversations (
                        conversation_id TEXT PRIMARY KEY,
                        title           TEXT NOT NULL,
                        record_count    INTEGER NOT NULL DEFAULT 0,
                        last_record_at  TEXT NOT NULL DEFAULT '',
                        created_at      TEXT NOT NULL,
                        updated_at      TEXT NOT NULL,
                        deleted_at      TEXT NOT NULL DEFAULT ''
                    )""")
                    self._conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_gen_conv_updated ON generation_conversations(deleted_at, last_record_at DESC)"
                    )
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS generation_records (
                        record_id       TEXT PRIMARY KEY,
                        conversation_id TEXT NOT NULL,
                        kind            TEXT NOT NULL,
                        channel_key     TEXT NOT NULL,
                        model_key       TEXT NOT NULL,
                        model_label     TEXT NOT NULL DEFAULT '',
                        vendor          TEXT NOT NULL DEFAULT '',
                        prompt          TEXT NOT NULL DEFAULT '',
                        input_json      TEXT NOT NULL,
                        count           INTEGER NOT NULL DEFAULT 1,
                        idempotency_key TEXT NOT NULL DEFAULT '',
                        estimated_cost  REAL NOT NULL DEFAULT 0,
                        currency        TEXT NOT NULL DEFAULT 'CNY',
                        created_at      TEXT NOT NULL,
                        deleted_at      TEXT NOT NULL DEFAULT ''
                    )""")
                    self._conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_gen_records_conv ON generation_records(conversation_id, created_at)"
                    )
                    self._conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_gen_records_idem ON generation_records(conversation_id, idempotency_key)"
                    )
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS generation_plugin_jobs (
                        job_id            TEXT PRIMARY KEY,
                        record_id         TEXT NOT NULL,
                        slot_index        INTEGER NOT NULL DEFAULT 0,
                        channel_key       TEXT NOT NULL,
                        model_key         TEXT NOT NULL,
                        plugin_key        TEXT NOT NULL,
                        plugin_version    TEXT NOT NULL DEFAULT '',
                        kind              TEXT NOT NULL,
                        status            TEXT NOT NULL,
                        progress          INTEGER NOT NULL DEFAULT 0,
                        provider_task_id  TEXT NOT NULL DEFAULT '',
                        plugin_state_json TEXT NOT NULL DEFAULT '',
                        outputs_json      TEXT NOT NULL DEFAULT '[]',
                        error_class       TEXT NOT NULL DEFAULT '',
                        error_message     TEXT NOT NULL DEFAULT '',
                        started_at        TEXT NOT NULL DEFAULT '',
                        updated_at        TEXT NOT NULL,
                        finished_at       TEXT NOT NULL DEFAULT ''
                    )""")
                    self._conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_gen_jobs_record ON generation_plugin_jobs(record_id, slot_index)"
                    )
                    self._conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_gen_jobs_status ON generation_plugin_jobs(status)"
                    )
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS generation_media_files (
                        media_id    TEXT PRIMARY KEY,
                        role        TEXT NOT NULL,
                        media_type  TEXT NOT NULL,
                        mime        TEXT NOT NULL,
                        file_name   TEXT NOT NULL,
                        path        TEXT NOT NULL,
                        size_bytes  INTEGER NOT NULL DEFAULT 0,
                        source_url  TEXT NOT NULL DEFAULT '',
                        created_at  TEXT NOT NULL
                    )""")
                if current < 26:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS ops_failure_annotations (
                        annotation_id TEXT PRIMARY KEY,
                        category      TEXT NOT NULL,
                        target_type   TEXT NOT NULL DEFAULT 'agent_session',
                        target_id     TEXT NOT NULL DEFAULT '',
                        summary       TEXT NOT NULL DEFAULT '',
                        note          TEXT NOT NULL DEFAULT '',
                        created_at    TEXT NOT NULL
                    )""")
                    self._conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_ops_fail_cat ON ops_failure_annotations(category, created_at DESC)"
                    )
                if current < 27:
                    self._conn.execute("""CREATE TABLE IF NOT EXISTS generation_idempotency_claims (
                        idempotency_key TEXT PRIMARY KEY,
                        request_hash     TEXT NOT NULL,
                        conversation_id TEXT NOT NULL,
                        record_id        TEXT NOT NULL,
                        status           TEXT NOT NULL,
                        created_at       TEXT NOT NULL
                    )""")
                    self._add_missing_columns("generation_plugin_jobs", {
                        "submit_phase": "TEXT NOT NULL DEFAULT 'queued'",
                        "remote_task_id": "TEXT",
                        "plugin_state_json": "TEXT NOT NULL DEFAULT ''",
                        "submitted_at": "TEXT",
                    })
                self._conn.execute(
                    "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('schema_version', ?)",
                    (str(DB_SCHEMA_VERSION),))
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def _add_missing_columns(self, table: str, columns: dict[str, str]) -> None:
        existing = {r["name"] for r in
                    self._conn.execute("PRAGMA table_info(%s)" % table).fetchall()}
        for name, ddl in columns.items():
            if name in existing:
                continue
            self._conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))

    # ---------------- 短事务 ----------------
    @property
    def in_transaction(self) -> bool:
        return self._tx_depth > 0

    @contextmanager
    def transaction(self):
        """显式短事务：同一连接、同一把锁下统一提交/回滚。

        现有 ``execute()`` 每次自动 commit，所以**不能**在它外面套 BEGIN/COMMIT
        就以为形成了事务（中间语句已经各自提交了）。需要跨多条语句原子时用：

            with db.transaction() as tx:
                tx.execute(...)      # 期间不 commit
                tx.query_one(...)
            # 正常退出统一 commit；抛异常统一 rollback

        事务体内不要再调用 ``manager.create`` 之类可能反向取锁的重活，避免锁顺序倒置。
        """
        with self._lock:
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield self
                finally:
                    self._tx_depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield self
                self._conn.commit()
            except BaseException:
                try:
                    self._conn.rollback()
                except BaseException as rollback_error:
                    # Preserve the original failure, but expose rollback failure too.
                    import logging
                    logging.getLogger(__name__).exception("Transaction rollback failed: %s", rollback_error)
                raise
            finally:
                self._tx_depth = 0

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            if not self._tx_depth:
                self._conn.commit()
            return cur

    def executemany(self, sql: str, rows) -> None:
        with self._lock:
            self._conn.executemany(sql, rows)
            if not self._tx_depth:
                self._conn.commit()

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    @property
    def closed(self) -> bool:
        """后台线程（如出片结果回写）用它判断进程是否在收尾，收尾后不再写库。"""
        return self._closed

    def close(self) -> None:
        with self._lock:
            self._closed = True
            try:
                self._conn.close()
            except Exception:
                pass
