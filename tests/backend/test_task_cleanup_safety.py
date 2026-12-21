"""任务历史清理的持久化、路径边界与媒体引用回归。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuri.db import Database
from jiuri.assets import AssetStore
from jiuri.engine.ffmpeg import EngineError
from jiuri.tasks.history_cleanup import checked_path, UnsafeCleanupPath
from jiuri.tasks.manager import TaskConflict, TaskManager


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    database = Database(tmp_path / "tasks.db")
    controller = TaskManager(database, SimpleNamespace(ffmpeg_dir=lambda: None), None)
    yield controller
    controller.shutdown()
    database.close()


def finished(manager, tmp_path, name="render", state="succeeded", request_patch=None):
    root = tmp_path / name
    root.mkdir(exist_ok=True)
    output = root / "成片.mp4"
    output.write_bytes(b"owned render output")
    request = {"type": "mix", "output_dir": str(root), "client_request_id": name,
               **(request_patch or {})}
    task = manager.create(request)[0]
    manager.store.update(task["task_id"], state=state, result={"output_files": [str(output)]})
    return task["task_id"], output, request


def retained(result, output):
    return next(item["reason"] for item in result["retained_files"] if item["path"] == str(output))


def test_default_cleanup_keeps_outputs_ledger_intents_and_replays_after_restart(manager, tmp_path):
    task_id, output, request = finished(manager, tmp_path)
    manager.db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,"
        "confirmation_id,request_digest,state,task_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("session", "submission", "render", 1, "", "digest", "submitted", task_id, "now", "now"))
    log = tmp_path / "data" / "logs" / f"{task_id}.log"
    log.parent.mkdir(parents=True)
    log.write_text("terminal log")
    cache = tmp_path / "data" / "work" / task_id / "nested" / "chunk.mp4"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"cache")
    ledger_before = dict(manager.db.query_one("SELECT * FROM tasks WHERE task_id=?", (task_id,)))
    intent_before = dict(manager.db.query_one("SELECT * FROM agent_submission_intents"))
    result = manager.delete(task_id)
    assert output.exists() and retained(result, output) == "保留成片"
    assert result["cleanup_errors"] == [] and not log.exists() and not cache.exists()
    assert manager.store.get(task_id)["state"] == "succeeded"
    assert manager.events.history(task_id) == []
    assert manager.list() == [] and manager.list(state="succeeded") == []
    assert manager.db.query_one("SELECT task_id FROM agent_submission_intents")["task_id"] == task_id
    assert dict(manager.db.query_one("SELECT * FROM tasks WHERE task_id=?", (task_id,))) == ledger_before
    assert dict(manager.db.query_one("SELECT * FROM agent_submission_intents")) == intent_before
    receipt = dict(manager.db.query_one("SELECT * FROM task_history WHERE task_id=?", (task_id,)))
    assert json.loads(receipt["cleanup_json"]) == result
    assert manager.create(request)[1] is False
    assert manager.find_by_client_request(request["client_request_id"])["task_id"] == task_id
    fresh_db = Database(manager.db.path)
    try:
        restarted = TaskManager(fresh_db, manager.settings, None)
        assert restarted.delete(task_id, True) == result
        assert output.exists()
        assert dict(fresh_db.query_one("SELECT * FROM task_history WHERE task_id=?", (task_id,))) == receipt
        assert dict(fresh_db.query_one("SELECT * FROM tasks WHERE task_id=?", (task_id,))) == ledger_before
    finally:
        fresh_db.close()


def test_explicit_cleanup_deletes_unique_output_and_replay_cannot_delete_replacement(manager, tmp_path):
    task_id, output, _request = finished(manager, tmp_path)
    result = manager.delete(task_id, True)
    assert result["removed_files"] == [str(output)] and not output.exists()
    assert result["cleanup_errors"] == []
    output.write_bytes(b"replacement")
    assert manager.delete(task_id, True) == result
    assert output.read_bytes() == b"replacement"


@pytest.mark.parametrize("reference", ["asset", "manifest", "story", "speech", "sentence", "other_request",
                                      "other_output", "copy", "source", "hardlink"])
def test_shared_media_is_protected(manager, tmp_path, reference):
    task_id, output, _request = finished(manager, tmp_path)
    database = manager.db
    if reference == "asset":
        database.execute("INSERT INTO assets(asset_id,path,name,created_at) VALUES(?,?,?,?)",
                         ("asset", str(output), "shared", "now"))
    elif reference == "manifest":
        database.execute("INSERT INTO agent_sessions(session_id,workspace,asset_manifest,created_at,updated_at) "
                         "VALUES(?,?,?,?,?)", ("session", "workspace", json.dumps({"assets": [
                             {"path": str(output)}]}), "now", "now"))
    elif reference == "story":
        database.execute("INSERT INTO agent_story_media_assets VALUES(?,?,?,?,?,?,?,?)",
                         ("asset", "session", "story", "shot", "generation", 0,
                          json.dumps({"path": str(output)}), "now"))
    elif reference == "speech":
        database.execute("INSERT INTO agent_speech_audio_assets VALUES(?,?,?,?,?,?,?,?)",
                         ("asset", "session", "speech", "generation", "segment", 0,
                          json.dumps({"path": str(output)}), "now"))
    elif reference == 'sentence':
        database.execute('INSERT INTO agent_sentence_documents VALUES(?,?,?,?)',
            ('session', 'shared-source', 1, json.dumps({'source_fingerprint': {'path': str(output)}})))
    elif reference.startswith("other_"):
        other_id, _other, _body = finished(manager, tmp_path, "other")
        if reference == "other_output":
            manager.store.update(other_id, result={"output_files": [str(output)]})
        else:
            manager.store.update(other_id, request={"inputs": {"source": str(output)}})
    elif reference == "copy":
        database.execute("INSERT INTO project_task_references VALUES(?,?,?,?,?)",
                         ("copy", "source", task_id, "render", "now"))
    elif reference == "source":
        manager.store.update(task_id, request={"source": str(output)})
    else:
        os.link(output, tmp_path / "shared.mp4")
    result = manager.delete(task_id, True)
    assert output.exists() and retained(result, output)
    assert result["removed_files"] == [] and result["cleanup_errors"] == []


@pytest.mark.parametrize("kind", ["outside", "relative", "symlink", "parent_symlink", "reparse"])
def test_output_path_scope(manager, tmp_path, monkeypatch, kind):
    task_id, original, _request = finished(manager, tmp_path)
    outside = tmp_path / "source.mp4"
    outside.write_bytes(b"source")
    selected = outside
    if kind == "relative":
        selected = Path("relative.mp4")
    elif kind == "symlink":
        selected = original.parent / "link.mp4"
        try:
            selected.symlink_to(outside)
        except OSError as exc:
            pytest.skip(f"系统未开放符号链接权限: {exc}")
    elif kind == "parent_symlink":
        link = original.parent / "linked"
        try:
            link.symlink_to(tmp_path, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"系统未开放符号链接权限: {exc}")
        selected = link / outside.name
    elif kind == "reparse":
        selected = original
        original_lstat = Path.lstat

        def reparse_lstat(path, *args, **kwargs):
            result = original_lstat(path, *args, **kwargs)
            if path == original.parent:
                return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=0x400)
            return result

        monkeypatch.setattr(Path, "lstat", reparse_lstat)
    manager.store.update(task_id, result={"output_files": [str(selected)]})
    result = manager.delete(task_id, True)
    assert result["removed_files"] == [] and retained(result, selected)
    assert original.exists() and outside.exists()


@pytest.mark.parametrize("state", ["queued", "running", "cancelling", "succeeded"])
def test_busy_and_finishing_rejected(manager, tmp_path, state):
    task_id, output, _request = finished(manager, tmp_path, state=state)
    if state == "succeeded":
        manager._current = {"task_id": task_id}
    try:
        with pytest.raises(TaskConflict):
            manager.delete(task_id, True)
        assert output.exists() and manager.store.deletion_result(task_id) is None
        assert manager.events.history(task_id)
    finally:
        manager._current = None


@pytest.mark.parametrize("operation", ["hide", "events"])
def test_transaction_failure_preserves_visible_history_and_files(manager, tmp_path, monkeypatch, operation):
    task_id, output, _request = finished(manager, tmp_path)
    before = manager.events.history(task_id)
    original = manager.db.execute

    def fail(sql, params=()):
        if (operation == "hide" and sql.startswith("INSERT INTO task_history")) or (
                operation == "events" and sql.startswith("DELETE FROM events")):
            raise OSError("disk failure")
        return original(sql, params)

    monkeypatch.setattr(manager.db, "execute", fail)
    with pytest.raises(OSError, match="disk failure"):
        manager.delete(task_id, True)
    assert output.exists() and manager.store.deletion_result(task_id) is None
    assert manager.events.history(task_id) == before
    assert manager.list()[0]["task_id"] == task_id
    assert manager.store.get(task_id)


def test_unlink_failure_returns_persisted_feedback(manager, tmp_path, monkeypatch):
    task_id, output, _request = finished(manager, tmp_path)
    original = Path.unlink

    def fail(path, *args, **kwargs):
        if path == output:
            raise PermissionError("file locked")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail)
    result = manager.delete(task_id, True)
    assert output.exists() and retained(result, output)
    assert "file locked" in result["cleanup_errors"][0]["message"]
    assert manager.delete(task_id, True) == result


def test_large_file_cleanup_releases_database_lock(manager, tmp_path, monkeypatch):
    task_id, output, _request = finished(manager, tmp_path)
    original = Path.unlink
    observed = []

    def inspect(path, *args, **kwargs):
        if path == output:
            done = threading.Event()

            def read():
                observed.append(manager.db.query_one("SELECT hidden FROM task_history WHERE task_id=?",
                                                      (task_id,))["hidden"])
                done.set()

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            assert done.wait(2), "删除文件期间数据库锁被占用"
            reader.join(1)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", inspect)
    assert manager.delete(task_id, True)["removed_files"] == [str(output)]
    assert observed == [1]


def test_checked_path_requires_frozen_absolute_root(tmp_path):
    with pytest.raises(UnsafeCleanupPath):
        checked_path(str(tmp_path / "video.mp4"), Path("relative"))


def test_hidden_without_cleanup_result_never_deletes_files(manager, tmp_path):
    task_id, output, _request = finished(manager, tmp_path)
    manager.db.execute("INSERT INTO task_history(task_id,hidden,updated_at) VALUES(?,1,?)",
                       (task_id, "now"))
    result = manager.delete(task_id, True)
    assert result["deleted"] is True and result["removed_files"] == []
    assert output.exists()


def test_cleanup_result_save_failure_is_reported_and_replay_is_safe(manager, tmp_path, monkeypatch):
    task_id, output, _request = finished(manager, tmp_path)

    def fail(*args):
        raise OSError("receipt disk failure")

    monkeypatch.setattr(manager.store, "save_deletion_result", fail)
    result = manager.delete(task_id, True)
    assert not output.exists() and result["removed_files"] == [str(output)]
    assert "receipt disk failure" in result["cleanup_errors"][0]["message"]
    output.write_bytes(b"replacement")
    replay = manager.delete(task_id, True)
    assert replay["cleanup_errors"] and output.read_bytes() == b"replacement"
    assert manager.store.get(task_id)


def test_shared_work_file_and_unknown_cache_are_retained(manager, tmp_path):
    task_id, _output, _request = finished(manager, tmp_path)
    root = tmp_path / "data" / "work"
    shared = root / task_id / "source.mp4"
    shared.parent.mkdir(parents=True)
    shared.write_bytes(b"shared cache media")
    other = root / f"{task_id}_other" / "data.mp4"
    other.parent.mkdir()
    other.write_bytes(b"other owner")
    speech = root / f"speech_{task_id}_1234abcd" / "cache.mp4"
    speech.parent.mkdir()
    speech.write_bytes(b"speech cache")
    manager.db.execute("INSERT INTO assets(asset_id,path,name,created_at) VALUES(?,?,?,?)",
                       ("shared", str(shared), "source", "now"))
    result = manager.delete(task_id)
    assert shared.exists() and retained(result, shared)
    assert other.exists() and not speech.exists()
    assert result["cleanup_errors"] == []


def test_log_cleanup_failure_is_reported(manager, tmp_path, monkeypatch):
    task_id, _output, _request = finished(manager, tmp_path)
    log = tmp_path / "data" / "logs" / f"{task_id}.log"
    log.parent.mkdir(parents=True)
    log.write_text("terminal log")
    original = Path.unlink

    def fail(path, *args, **kwargs):
        if path == log:
            raise PermissionError("log locked")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail)
    result = manager.delete(task_id)
    assert log.exists() and retained(result, log)
    assert any(item["path"] == str(log) and "log locked" in item["message"]
               for item in result["cleanup_errors"])


def test_category_assignment_is_preserved_when_hidden(manager, tmp_path):
    task_id, _output, _request = finished(manager, tmp_path)
    manager.db.execute("INSERT INTO task_history(task_id,category_id,revision,updated_at) VALUES(?,?,?,?)",
                       (task_id, "category", 7, "old"))
    result = manager.delete(task_id)
    row = manager.db.query_one("SELECT * FROM task_history WHERE task_id=?", (task_id,))
    assert row["category_id"] == "category" and row["revision"] == 8 and row["hidden"] == 1
    assert json.loads(row["cleanup_json"]) == result


def test_deletion_commit_failure_keeps_events_memory_ledger_and_outputs(manager, tmp_path):
    task_id, output, _request = finished(manager, tmp_path)
    before = manager.events.history(task_id)
    ledger = dict(manager.db.query_one("SELECT * FROM tasks WHERE task_id=?", (task_id,)))
    manager.db.execute("PRAGMA foreign_keys=ON")
    manager.db.execute("CREATE TABLE cleanup_parent(id INTEGER PRIMARY KEY)")
    manager.db.execute("CREATE TABLE cleanup_child(id INTEGER REFERENCES cleanup_parent(id) "
                       "DEFERRABLE INITIALLY DEFERRED)")
    manager.db.execute("CREATE TRIGGER fail_cleanup AFTER INSERT ON task_history BEGIN "
                       "INSERT INTO cleanup_child VALUES(42); END")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        manager.delete(task_id, True)
    assert manager.events.history(task_id) == before
    assert task_id in manager.events._buffers
    assert manager.store.deletion_result(task_id) is None and output.exists()
    assert dict(manager.db.query_one("SELECT * FROM tasks WHERE task_id=?", (task_id,))) == ledger


def test_reference_check_failure_retains_file_and_reports_error(manager, tmp_path, monkeypatch):
    task_id, output, _request = finished(manager, tmp_path)
    original = manager.db.query

    def fail(sql, params=()):
        if sql.startswith("SELECT path,thumb FROM assets"):
            raise OSError("reference read failure")
        return original(sql, params)

    monkeypatch.setattr(manager.db, "query", fail)
    result = manager.delete(task_id, True)
    assert output.exists() and result["removed_files"] == []
    assert "reference read failure" in result["cleanup_errors"][0]["message"]


def test_prose_starting_with_bracket_does_not_block_cleanup(manager, tmp_path):
    task_id, output, _request = finished(manager, tmp_path)
    manager.store.update(task_id, request={"prose": "[场景说明", "script": "{开场文案"})
    result = manager.delete(task_id, True)
    assert result["removed_files"] == [str(output)] and result["cleanup_errors"] == []


def import_runner(output):
    return SimpleNamespace(probe=lambda path: SimpleNamespace(
        is_video=True, readable=True, duration=1.0, width=640, height=360, fps=30.0,
        has_audio=False, video_codec="h264", size_bytes=output.stat().st_size))


def spawn_operation(operation):
    results, failures = [], []

    def run():
        try:
            results.append(operation())
        except BaseException as exc:
            failures.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    return worker, results, failures


def test_import_cannot_register_between_cleanup_reference_check_and_unlink(manager, tmp_path, monkeypatch):
    from jiuri.tasks.history_cleanup import MediaReferences

    task_id, output, _request = finished(manager, tmp_path)
    assets = manager.assets = AssetStore(manager.db, manager.settings)
    probe_ready = threading.Event()
    reference_checked = threading.Event()
    registration_attempted = threading.Event()
    original_lock = assets._lock
    original_reason = MediaReferences.reason

    class ObservedLock:
        def __enter__(self):
            if reference_checked.is_set():
                registration_attempted.set()
            return original_lock.__enter__()

        def __exit__(self, *args):
            return original_lock.__exit__(*args)

    def make_thumb(*args):
        probe_ready.set()
        assert reference_checked.wait(3)
        return ""

    def reference_reason(references, path):
        reason = original_reason(references, path)
        if path == output:
            reference_checked.set()
            assert registration_attempted.wait(3)
        return reason

    assets._lock = ObservedLock()
    monkeypatch.setattr(assets, "_make_thumb", make_thumb)
    monkeypatch.setattr(MediaReferences, "reason", reference_reason)
    importer, imported, import_failures = spawn_operation(lambda: assets._import_one(output, import_runner(output)))
    assert probe_ready.wait(3)
    deleter, deleted, delete_failures = spawn_operation(lambda: manager.delete(task_id, True))
    importer.join(5)
    deleter.join(5)
    assert not importer.is_alive() and not deleter.is_alive(), "导入与清理发生死锁"
    assert delete_failures == [] and deleted[0]["removed_files"] == [str(output)]
    assert imported == [] and len(import_failures) == 1
    assert isinstance(import_failures[0], EngineError) and import_failures[0].code == "E_ASSET_MISSING"
    assert manager.db.query("SELECT * FROM assets WHERE path=?", (str(output),)) == []
    assert not output.exists()


def test_asset_registration_wins_and_cleanup_retains_media(manager, tmp_path, monkeypatch):
    task_id, output, _request = finished(manager, tmp_path)
    assets = manager.assets = AssetStore(manager.db, manager.settings)
    registration_entered = threading.Event()
    cleanup_attempted = threading.Event()
    release_registration = threading.Event()
    original_lock = assets._lock
    original_execute = manager.db.execute

    class ObservedLock:
        def __enter__(self):
            if registration_entered.is_set():
                cleanup_attempted.set()
            return original_lock.__enter__()

        def __exit__(self, *args):
            return original_lock.__exit__(*args)

    def register(sql, params=()):
        if sql.startswith("INSERT INTO assets"):
            registration_entered.set()
            assert release_registration.wait(3)
        return original_execute(sql, params)

    assets._lock = ObservedLock()
    monkeypatch.setattr(assets, "_make_thumb", lambda *args: "")
    monkeypatch.setattr(manager.db, "execute", register)
    importer, imported, import_failures = spawn_operation(lambda: assets._import_one(output, import_runner(output)))
    assert registration_entered.wait(3)
    deleter, deleted, delete_failures = spawn_operation(lambda: manager.delete(task_id, True))
    try:
        assert cleanup_attempted.wait(3)
    finally:
        release_registration.set()
    importer.join(5)
    deleter.join(5)
    assert not importer.is_alive() and not deleter.is_alive(), "资产登记与清理发生死锁"
    assert import_failures == delete_failures == [] and imported
    assert deleted[0]["removed_files"] == [] and retained(deleted[0], output)
    assert output.exists() and assets.require(imported[0]["asset_id"])["path"] == str(output)


def test_import_rechecks_replaced_file_after_probe(manager, tmp_path, monkeypatch):
    _task_id, output, _request = finished(manager, tmp_path)
    assets = AssetStore(manager.db, manager.settings)
    probe_ready = threading.Event()
    resume = threading.Event()

    def make_thumb(*args):
        probe_ready.set()
        assert resume.wait(3)
        return ""

    monkeypatch.setattr(assets, "_make_thumb", make_thumb)
    importer, imported, failures = spawn_operation(lambda: assets._import_one(output, import_runner(output)))
    try:
        assert probe_ready.wait(3)
        output.write_bytes(b"replacement media with a different size")
    finally:
        resume.set()
    importer.join(5)
    assert not importer.is_alive() and imported == []
    assert len(failures) == 1 and isinstance(failures[0], EngineError)
    assert failures[0].code == "E_ASSET_UNREADABLE"
    assert manager.db.query("SELECT * FROM assets WHERE path=?", (str(output),)) == []
