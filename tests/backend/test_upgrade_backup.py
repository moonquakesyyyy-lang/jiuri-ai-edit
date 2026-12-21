from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from jiuri import upgrade_backup as recovery


def seed(root: Path, version: str = "old"):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "tasks.db")
    db.execute("CREATE TABLE records(value TEXT)")
    db.execute("INSERT INTO records VALUES (?)", (version,))
    db.commit()
    (root / "config.json").write_text('{"theme":"light"}', encoding="utf-8")
    legacy = root / "install" / "legacy"
    legacy.mkdir(parents=True)
    (legacy / "config.ini").write_text("[user]\nmode=old\n", encoding="utf-8")
    return db


def marker(root: Path, receipt: dict, target: str = "2.0.0", **extra):
    (root / recovery.PENDING_FILE).write_text(json.dumps({
        "backup_id": receipt["backup_id"], "manifest_sha256": receipt["manifest_sha256"],
        "data_root": str(root.resolve()), "from": "1.0.0", "to": target, "attempted": False,
        **extra,
    }), encoding="utf-8")


def test_backup_uses_final_id_and_restore_recovers_db_config_and_media(tmp_path):
    root = tmp_path / "中文 data"
    db = seed(root)
    (root / "素材").mkdir()
    (root / "素材" / "keep.mp4").write_bytes(b"fixture media")
    legacy_config = root / "install" / "legacy" / "config.ini"
    receipt = recovery.create_backup(root, db, legacy_config)
    backup, manifest = recovery.validate_backup(root, receipt["backup_id"])
    assert manifest["backup_id"] == backup.name == receipt["backup_id"]
    db.execute("UPDATE records SET value='new'")
    db.commit()
    db.close()
    (root / "config.json").write_text('{"theme":"dark"}', encoding="utf-8")
    legacy_config.write_text("[user]\nmode=new\n", encoding="utf-8")
    assert recovery.restore_backup(root, receipt["backup_id"], receipt["manifest_sha256"],
                                   legacy_config)["restored"]
    assert sqlite3.connect(root / "tasks.db").execute("SELECT value FROM records").fetchone() == ("old",)
    assert (root / "config.json").read_text(encoding="utf-8") == '{"theme":"light"}'
    assert "mode=old" in legacy_config.read_text(encoding="utf-8")
    assert (root / "素材" / "keep.mp4").read_bytes() == b"fixture media"


def test_runtime_lock_blocks_backup_and_restore_while_service_is_running(tmp_path):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    with recovery.acquire_runtime_lock(root):
        with pytest.raises(ValueError, match="运行实例"):
            with recovery.acquire_runtime_lock(root):
                pass
        with pytest.raises(ValueError, match="运行锁"):
            recovery.restore_backup(root, receipt["backup_id"])
    db.close()


def test_failed_restore_keeps_rollback_files_and_removes_partial_new_file(tmp_path, monkeypatch):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    db.close()
    original_replace = recovery.os.replace
    calls = 0

    def injected(source, target):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("injected replace failure")
        return original_replace(source, target)

    monkeypatch.setattr(recovery.os, "replace", injected)
    with pytest.raises(OSError, match="injected"):
        recovery.restore_backup(root, receipt["backup_id"])
    assert sqlite3.connect(root / "tasks.db").execute("SELECT value FROM records").fetchone() == ("old",)
    assert (root / "config.json").read_text(encoding="utf-8") == '{"theme":"light"}'
    assert list(root.glob(".restore-rollback-*")) == []


def test_pending_upgrade_health_commit_prevents_later_restore_and_failed_attempt_restores(tmp_path):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    marker(root, receipt)
    assert recovery.recover_pending_upgrade(root, "2.0.0")["pending_health_check"]
    db.execute("UPDATE records SET value='new'")
    db.commit()
    db.close()
    recovery.complete_pending_upgrade(root, "2.0.0")
    assert not (root / recovery.PENDING_FILE).exists()
    check = sqlite3.connect(root / "tasks.db")
    assert check.execute("SELECT value FROM records").fetchone() == ("new",)
    check.close()

    db = sqlite3.connect(root / "tasks.db")
    legacy_config = root / "install" / "legacy" / "config.ini"
    receipt = recovery.create_backup(root, db, legacy_config)
    db.close()
    marker(root, receipt, legacy_config_path=str(legacy_config))
    assert recovery.recover_pending_upgrade(root, "2.0.0")["pending_health_check"]
    db = sqlite3.connect(root / "tasks.db")
    db.close()
    result = recovery.recover_pending_upgrade(root, "2.0.0", root / "install" / "legacy" / "config.ini")
    assert result["restored"]


def test_recovery_rejects_data_root_symlink_before_resolving(tmp_path):
    root = tmp_path / "actual"
    root.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("环境不支持创建目录 symlink")
    db = seed(root)
    with pytest.raises(ValueError, match="reparse/symlink"):
        recovery.create_backup(alias, db)
    db.close()


def test_runtime_locked_restore_requires_lock_held_by_current_process(tmp_path):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    db.close()
    with pytest.raises(ValueError, match="运行锁未由当前进程持有"):
        recovery.restore_backup(root, receipt["backup_id"], receipt["manifest_sha256"],
                                runtime_locked=True)
    check = sqlite3.connect(root / "tasks.db")
    assert check.execute("SELECT value FROM records").fetchone() == ("old",)
    check.close()


def test_health_commit_requires_current_version_and_prior_recovery_attempt(tmp_path):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    db.close()
    marker(root, receipt)
    with pytest.raises(ValueError, match="目标版本"):
        recovery.complete_pending_upgrade(root, "1.0.0")
    with pytest.raises(ValueError, match="尚未经过启动恢复检查"):
        recovery.complete_pending_upgrade(root, "2.0.0")
    assert recovery.recover_pending_upgrade(root, "2.0.0")["pending_health_check"]
    assert recovery.complete_pending_upgrade(root, "2.0.0")["completed"] is True
    assert not (root / recovery.PENDING_FILE).exists()


def test_recovery_and_health_commit_work_under_service_runtime_lock(tmp_path):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    db.close()
    marker(root, receipt)
    with recovery.acquire_runtime_lock(root):
        assert recovery.recover_pending_upgrade(root, "2.0.0",
                                                runtime_locked=True)["pending_health_check"]
        assert recovery.complete_pending_upgrade(root, "2.0.0",
                                                 runtime_locked=True)["completed"] is True
    assert not (root / recovery.PENDING_FILE).exists()


def test_failed_restore_keeps_marker_and_retry_restores(tmp_path, monkeypatch):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    db.execute("UPDATE records SET value='new'")
    db.commit()
    db.close()
    marker(root, receipt, target="1.0.0")
    original_replace = recovery.os.replace
    calls = 0

    def injected(source, target):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("injected restore failure")
        return original_replace(source, target)

    monkeypatch.setattr(recovery.os, "replace", injected)
    with pytest.raises(OSError, match="injected"):
        recovery.recover_pending_upgrade(root, "2.0.0")
    assert (root / recovery.PENDING_FILE).exists()
    check = sqlite3.connect(root / "tasks.db")
    # 失败恢复必须回到尝试前的状态（'new'），不能把半套备份留在用户目录里。
    assert check.execute("SELECT value FROM records").fetchone() == ("new",)
    check.close()
    monkeypatch.setattr(recovery.os, "replace", original_replace)
    result = recovery.recover_pending_upgrade(root, "2.0.0")
    assert result["restored"] is True
    assert not (root / recovery.PENDING_FILE).exists()
    check = sqlite3.connect(root / "tasks.db")
    assert check.execute("SELECT value FROM records").fetchone() == ("old",)
    check.close()


def test_restore_setup_failure_releases_lock_and_temp_dirs(tmp_path, monkeypatch):
    root = tmp_path / "data"
    db = seed(root)
    receipt = recovery.create_backup(root, db)
    db.close()
    real_mkdtemp = recovery.tempfile.mkdtemp
    calls = 0

    def injected(prefix=None, dir=None):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("fixture staging mkdtemp failure")
        return real_mkdtemp(prefix=prefix, dir=dir)

    monkeypatch.setattr(recovery.tempfile, "mkdtemp", injected)
    with pytest.raises(OSError, match="mkdtemp"):
        recovery.restore_backup(root, receipt["backup_id"], receipt["manifest_sha256"])
    assert not (root / ".upgrade-recovery.lock").exists()
    assert list(root.glob(".restore-*")) == []
    monkeypatch.setattr(recovery.tempfile, "mkdtemp", real_mkdtemp)
    assert recovery.restore_backup(root, receipt["backup_id"],
                                   receipt["manifest_sha256"])["restored"] is True
