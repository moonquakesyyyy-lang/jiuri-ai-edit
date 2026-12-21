from concurrent.futures import ThreadPoolExecutor

import pytest

from jiuri.db import Database
from jiuri.events import EventBus


def publish(bus, message="event"):
    return bus.publish("task", "log", state="running", message=message)


def test_restart_history_and_retention(tmp_path):
    db = Database(tmp_path / "events.db")
    try:
        first = EventBus(db, buffer_size=5)
        for i in range(4):
            publish(first, str(i))
        restarted = EventBus(db, buffer_size=5)
        assert restarted.latest_seq("task") == 4
        assert publish(restarted, "new")["seq"] == 5
        assert [e["message"] for e in restarted.history("task")] == ["0", "1", "2", "3", "new"]
        restarted.drop_task("task")
        assert publish(restarted)["seq"] == 6
        assert [e["seq"] for e in restarted.history("task")] == [2, 3, 4, 5, 6]
        assert restarted.oldest_seq("task") == 2
        assert restarted.has_gap("task", 1) is False
        assert restarted.has_gap("task", 0) is False
        publish(restarted)
        assert restarted.has_gap("task", 1) is True
    finally:
        db.close()


def test_concurrent_publish_and_delivery(tmp_path):
    db = Database(tmp_path / "events.db")
    try:
        bus = EventBus(db, buffer_size=100)
        q = bus.subscribe("task")
        with ThreadPoolExecutor(max_workers=8) as pool:
            events = list(pool.map(lambda i: publish(bus, str(i)), range(80)))
        assert sorted(e["seq"] for e in events) == list(range(1, 81))
        assert [q.get_nowait()["seq"] for _ in range(80)] == list(range(1, 81))
        assert [e["seq"] for e in bus.history("task")] == list(range(1, 81))
    finally:
        db.close()


def test_two_connections_do_not_overwrite(tmp_path):
    path = tmp_path / "events.db"
    db1, db2 = Database(path), Database(path)
    try:
        a, b = EventBus(db1, 100), EventBus(db2, 100)
        with ThreadPoolExecutor(max_workers=8) as pool:
            events = list(pool.map(lambda i: publish(a if i % 2 else b, str(i)), range(60)))
        assert sorted(e["seq"] for e in events) == list(range(1, 61))
        assert len({e["message"] for e in a.history("task")}) == 60
        assert a.latest_seq("task") == 60
    finally:
        db1.close()
        db2.close()


def test_failed_persistence_does_not_publish_or_consume_seq(tmp_path, monkeypatch):
    db = Database(tmp_path / "events.db")
    try:
        bus = EventBus(db, 5)
        q = bus.subscribe("task")
        for _ in range(5):
            publish(bus)
            q.get_nowait()
        original = db.execute

        def fail_delete(sql, params=()):
            if sql.startswith("DELETE FROM events"):
                raise OSError("disk failure")
            return original(sql, params)

        monkeypatch.setattr(db, "execute", fail_delete)
        with pytest.raises(OSError, match="disk failure"):
            publish(bus)
        assert q.empty()
        assert bus.latest_seq("task") == 5
        assert [e["seq"] for e in bus.history("task")] == [1, 2, 3, 4, 5]
        monkeypatch.setattr(db, "execute", original)
        assert publish(bus)["seq"] == 6
    finally:
        db.close()


def test_publish_inside_transaction_rejected(tmp_path):
    db = Database(tmp_path / "events.db")
    try:
        bus = EventBus(db)
        q = bus.subscribe("task")
        with db.transaction():
            with pytest.raises(RuntimeError, match="inside a database transaction"):
                publish(bus)
        assert q.empty()
        assert bus.history("task") == []
    finally:
        db.close()


def test_transaction_calls_do_not_deadlock_with_waiting_publisher(tmp_path):
    import threading

    db = Database(tmp_path / "events.db")
    bus = EventBus(db)
    q = bus.subscribe("task")
    attempting = threading.Event()
    done = threading.Event()
    errors = []
    original_lock = db._lock

    class ObservedLock:
        def __enter__(self):
            if threading.current_thread().name == "publisher":
                attempting.set()
            return original_lock.__enter__()

        def __exit__(self, *args):
            return original_lock.__exit__(*args)

    db._lock = ObservedLock()

    def worker():
        try:
            publish(bus)
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=worker, name="publisher", daemon=True)
    transaction_done = threading.Event()

    def transaction_worker():
        try:
            with db.transaction():
                thread.start()
                assert attempting.wait(2)
                assert bus.history("task") == []
                assert bus.oldest_seq("task") == 0
                assert bus.latest_seq("task") == 0
                with pytest.raises(RuntimeError, match="inside a database transaction"):
                    publish(bus)
                assert q.empty()
        except BaseException as exc:
            errors.append(exc)
        finally:
            transaction_done.set()

    owner = threading.Thread(target=transaction_worker, daemon=True)
    owner.start()
    try:
        assert transaction_done.wait(3), "transaction thread deadlocked"
        assert done.wait(3), "publisher thread deadlocked"
        assert not errors
        assert q.get_nowait()["seq"] == 1
    finally:
        # Never block the test process indefinitely if a regression deadlocks.
        if transaction_done.is_set() and done.is_set():
            owner.join(1)
            thread.join(1)
            db.close()


def test_commit_failure_rolls_back_and_does_not_deliver(tmp_path):
    import sqlite3

    db = Database(tmp_path / "events.db")
    try:
        # Deferred foreign-key enforcement makes SQLite itself fail at COMMIT.
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE child (id INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)")
        db.execute("CREATE TRIGGER fail_event_commit AFTER INSERT ON events BEGIN INSERT INTO child VALUES (42); END")
        bus = EventBus(db)
        q = bus.subscribe("task")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            publish(bus)
        assert not db.in_transaction
        assert not db._conn.in_transaction
        assert q.empty()
        assert bus.history("task") == []
        assert db.query("SELECT * FROM child") == []
        db.execute("DROP TRIGGER fail_event_commit")
        assert publish(bus)["seq"] == 1
        assert q.get_nowait()["seq"] == 1
    finally:
        db.close()
