"""Verified, allow-listed user-data snapshots for desktop upgrades."""
from __future__ import annotations

import hashlib
import json
import os
import ntpath
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

FORMAT = "jiuri-upgrade-backup/1"
BACKUP_DIR = "upgrade-backups"
ALLOWED_FILES = ("config.json", "legacy-config.ini")
PENDING_FILE = "upgrade-pending.json"
_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()
_HELD_LOCKS: set[str] = set()


def _lock_key(root: Path) -> str:
    return str(root).casefold()


def _lock_is_held(root: Path) -> bool:
    with _THREAD_LOCKS_GUARD:
        return _lock_key(root) in _HELD_LOCKS


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _reject_links(path: Path, root: Path) -> None:
    current = path
    while _inside(current, root):
        if current.exists() or current.is_symlink():
            if current.is_symlink() or getattr(current.lstat(), "st_file_attributes", 0) & 0x400:
                raise ValueError("数据路径包含 reparse/symlink 项")
        if current == root:
            break
        current = current.parent


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _check_database(path: Path) -> None:
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise ValueError("SQLite integrity_check 未通过")
    finally:
        connection.close()


def _legacy_target(path: str | Path | None) -> Path | None:
    if path is None:
        return None
    target = Path(os.path.abspath(path))
    if ntpath.basename(str(target)).casefold() != "config.ini" or ntpath.basename(str(target.parent)).casefold() != "legacy":
        raise ValueError("legacy config.ini 目标路径不符合安装布局")
    _reject_existing_ancestors(target)
    return target


def _manifest(backup: Path, data_root: Path, backup_id: str) -> dict:
    files = {}
    for relative in ("tasks.db", *ALLOWED_FILES):
        source = backup / relative
        if source.exists():
            _reject_links(source, backup)
            if not source.is_file():
                raise ValueError("备份对象不是普通文件")
            files[relative] = {"size": source.stat().st_size, "sha256": _sha(source)}
    if "tasks.db" not in files:
        raise ValueError("备份中缺少 tasks.db")
    _check_database(backup / "tasks.db")
    return {"format": FORMAT, "backup_id": backup_id,
            "data_root": str(data_root), "created_at": time.time(), "files": files}


def create_backup(data_root: str | Path, connection: sqlite3.Connection,
                  legacy_config: str | Path | None = None) -> dict:
    requested_root = Path(os.path.abspath(data_root))
    _reject_existing_ancestors(requested_root)
    root = requested_root.resolve(strict=True)
    _reject_links(root, root)
    legacy_config = _legacy_target(legacy_config)
    backup_root = root / BACKUP_DIR
    backup_root.mkdir(exist_ok=True)
    _reject_links(backup_root, root)
    backup_id = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:12]}"
    staging = Path(tempfile.mkdtemp(prefix=".pending-", dir=backup_root))
    destination = backup_root / backup_id
    try:
        target_db = sqlite3.connect(str(staging / "tasks.db"))
        try:
            connection.backup(target_db)
        finally:
            target_db.close()
        for relative in ALLOWED_FILES:
            source = root / relative if relative == "config.json" else Path(legacy_config) if legacy_config else None
            if source is not None and source.exists():
                source_root = root if relative == "config.json" else source.parent.resolve(strict=True)
                _reject_existing_ancestors(Path(os.path.abspath(source)))
                _reject_links(source, source_root)
                if not source.is_file():
                    raise ValueError("配置路径不是普通文件")
                target = staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        manifest = _manifest(staging, root, backup_id)
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        _reject_links(staging, backup_root)
        staging.rename(destination)
        return {"backup_id": backup_id, "manifest_sha256": _sha(destination / "manifest.json"),
                "files": len(manifest["files"]), "verified": True}
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def validate_backup(data_root: str | Path, backup_id: str,
                    legacy_config: str | Path | None = None) -> tuple[Path, dict]:
    if not isinstance(backup_id, str) or not backup_id or Path(backup_id).name != backup_id:
        raise ValueError("backup_id 格式非法")
    requested_root = Path(os.path.abspath(data_root))
    _reject_existing_ancestors(requested_root)
    root = requested_root.resolve(strict=True)
    backup_root = root / BACKUP_DIR
    _reject_links(backup_root, root)
    backup = backup_root / backup_id
    _reject_links(backup, backup_root)
    manifest_path = backup / "manifest.json"
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw.decode("utf-8"))
    if manifest.get("format") != FORMAT or manifest.get("backup_id") != backup_id:
        raise ValueError("备份清单版本或编号不匹配")
    manifest_root = Path(os.path.abspath(manifest.get("data_root", "")))
    _reject_existing_ancestors(manifest_root)
    if manifest_root.resolve(strict=True) != root:
        raise ValueError("备份数据根与当前数据根不一致")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) - {"tasks.db", *ALLOWED_FILES} or "tasks.db" not in files:
        raise ValueError("备份清单文件列表非法")
    for relative, entry in files.items():
        path = backup / relative
        _reject_links(path, backup)
        if not path.is_file() or path.stat().st_size != entry.get("size") or _sha(path) != entry.get("sha256"):
            raise ValueError(f"备份文件校验失败: {relative}")
    _check_database(backup / "tasks.db")
    return backup, manifest


def _reject_existing_ancestors(path: Path) -> None:
    for item in (path, *path.parents):
        if item.exists() and (item.is_symlink()
                              or getattr(item.lstat(), "st_file_attributes", 0) & 0x400):
            raise ValueError("路径祖先包含 reparse/symlink 项")


@contextmanager
def acquire_runtime_lock(data_root: str | Path):
    requested = Path(os.path.abspath(data_root))
    _reject_existing_ancestors(requested)
    requested.mkdir(parents=True, exist_ok=True)
    root = requested.resolve(strict=True)
    _reject_links(root, root)
    key = _lock_key(root)
    lock_path = root / ".jiuri-runtime.lock"
    stream = lock_path.open("a+b")
    with _THREAD_LOCKS_GUARD:
        thread_lock = _THREAD_LOCKS.setdefault(key, threading.Lock())
    if not thread_lock.acquire(blocking=False):
        stream.close()
        raise ValueError("数据目录已有运行实例或正在恢复")
    try:
        stream.seek(0)
        acquired = False
        if os.name == "nt":
            import msvcrt
            if lock_path.stat().st_size == 0:
                stream.write(b"\0")
                stream.flush()
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            acquired = True
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
    except (OSError, BlockingIOError) as exc:
        thread_lock.release()
        stream.close()
        raise ValueError("数据目录已有运行实例或正在恢复") from exc
    with _THREAD_LOCKS_GUARD:
        _HELD_LOCKS.add(key)
    try:
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        stream.close()
        with _THREAD_LOCKS_GUARD:
            _HELD_LOCKS.discard(key)
        thread_lock.release()


@contextmanager
def _runtime_guard(root: Path, runtime_locked: bool):
    if runtime_locked:
        if not _lock_is_held(root):
            raise ValueError("运行锁未由当前进程持有")
        yield
        return
    with acquire_runtime_lock(root):
        yield


def restore_backup(data_root: str | Path, backup_id: str, expected_manifest_sha256: str = "",
                   legacy_config: str | Path | None = None, runtime_locked: bool = False) -> dict:
    requested_root = Path(os.path.abspath(data_root))
    _reject_existing_ancestors(requested_root)
    root = requested_root.resolve(strict=True)
    legacy_config = _legacy_target(legacy_config)
    if runtime_locked and not _lock_is_held(root):
        raise ValueError("运行锁未由当前进程持有，拒绝恢复")
    runtime = acquire_runtime_lock(root) if not runtime_locked else None
    if runtime:
        try:
            runtime.__enter__()
        except ValueError as exc:
            raise ValueError("后端运行锁已占用，拒绝恢复") from exc
    lock_path = root / ".upgrade-recovery.lock"
    lock_fd: int | None = None
    rollback: Path | None = None
    staged: Path | None = None
    try:
        backup, manifest = validate_backup(root, backup_id)
        if expected_manifest_sha256 and _sha(backup / "manifest.json") != expected_manifest_sha256:
            raise ValueError("恢复清单 SHA256 与升级回执不一致")
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise ValueError("数据目录已有恢复锁，拒绝覆盖") from exc
        rollback = Path(tempfile.mkdtemp(prefix=".restore-rollback-", dir=root))
        staged = Path(tempfile.mkdtemp(prefix=".restore-stage-", dir=root))
    except BaseException:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
        if rollback is not None:
            shutil.rmtree(rollback, ignore_errors=True)
        if lock_fd is not None:
            os.close(lock_fd)
            lock_path.unlink(missing_ok=True)
        if runtime:
            runtime.__exit__(None, None, None)
        raise
    touched: set[str] = set()
    committed = False
    try:
        for relative in manifest["files"]:
            source = backup / relative
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        _check_database(staged / "tasks.db")
        targets = ["tasks.db", "tasks.db-wal", "tasks.db-shm", "config.json"]
        legacy_target = Path(legacy_config) if legacy_config else None
        if legacy_target:
            targets.append("legacy-config.ini")
        for relative in targets:
            target = legacy_target if relative == "legacy-config.ini" else root / relative
            if target.exists():
                if relative == "legacy-config.ini":
                    _reject_existing_ancestors(target)
                else:
                    _reject_links(target, root)
                saved = rollback / relative
                saved.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, saved)
            if relative in manifest["files"]:
                target.parent.mkdir(parents=True, exist_ok=True)
                touched.add(relative)
                os.replace(staged / relative, target)
            elif relative in ("tasks.db-wal", "tasks.db-shm"):
                touched.add(relative)
                target.unlink(missing_ok=True)
        committed = True
        return {"restored": True, "backup_id": backup_id, "files": len(manifest["files"])}
    except BaseException:
        try:
            for relative in ("tasks.db", "tasks.db-wal", "tasks.db-shm", "config.json", "legacy-config.ini"):
                target = Path(legacy_config) if relative == "legacy-config.ini" and legacy_config else root / relative
                saved = rollback / relative
                if saved.exists():
                    if target.exists():
                        target.unlink()
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(saved, target)
                elif relative in touched:
                    target.unlink(missing_ok=True)
        except BaseException:
            committed = False
            raise
        raise
    finally:
        shutil.rmtree(staged, ignore_errors=True)
        if committed or not any(rollback.rglob("*")):
            shutil.rmtree(rollback, ignore_errors=True)
        os.close(lock_fd)
        lock_path.unlink(missing_ok=True)
        if runtime:
            runtime.__exit__(None, None, None)


def recover_pending_upgrade(data_root: str | Path, current_version: str,
                            legacy_config: str | Path | None = None,
                            runtime_locked: bool = False) -> dict | None:
    requested_root = Path(os.path.abspath(data_root))
    _reject_existing_ancestors(requested_root)
    root = requested_root.resolve(strict=True)
    marker = root / PENDING_FILE
    if not marker.exists():
        return None
    _reject_links(marker, root)
    with _runtime_guard(root, runtime_locked):
        if not marker.exists():
            return None
        state = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or not all(isinstance(state.get(key), str) and state[key]
                                                  for key in ("backup_id", "manifest_sha256", "from", "to")):
            raise ValueError("升级恢复标记字段不完整")
        marker_root = Path(os.path.abspath(state.get("data_root", "")))
        _reject_existing_ancestors(marker_root)
        if marker_root.resolve(strict=True) != root:
            raise ValueError("升级恢复标记的数据根不匹配")
        if state.get("to") == current_version:
            if not state.get("attempted"):
                state["attempted"] = True
                marker.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
                return {"pending_health_check": True, "backup_id": state["backup_id"]}
            result = restore_backup(root, state.get("backup_id", ""), state.get("manifest_sha256", ""),
                                    state.get("legacy_config_path") or legacy_config,
                                    runtime_locked=True)
            marker.unlink()
            return result
        result = restore_backup(root, state.get("backup_id", ""), state.get("manifest_sha256", ""),
                                state.get("legacy_config_path") or legacy_config,
                                runtime_locked=True)
        marker.unlink()
        return result


def cancel_pending_upgrade(data_root: str | Path, runtime_locked: bool = False) -> dict:
    requested_root = Path(os.path.abspath(data_root))
    _reject_existing_ancestors(requested_root)
    root = requested_root.resolve(strict=True)
    marker = root / PENDING_FILE
    present = marker.exists()
    if present:
        _reject_links(marker, root)
        with _runtime_guard(root, runtime_locked):
            marker.unlink(missing_ok=True)
    return {"cancelled": True, "marker_present": present}


def complete_pending_upgrade(data_root: str | Path, current_version: str,
                             runtime_locked: bool = False) -> dict:
    requested_root = Path(os.path.abspath(data_root))
    _reject_existing_ancestors(requested_root)
    root = requested_root.resolve(strict=True)
    marker = root / PENDING_FILE
    if not marker.exists():
        return {"completed": True, "pending": False}
    _reject_links(marker, root)
    with _runtime_guard(root, runtime_locked):
        if not marker.exists():
            return {"completed": True, "pending": False}
        state = json.loads(marker.read_text(encoding="utf-8"))
        marker_root = Path(os.path.abspath(state.get("data_root", "")))
        _reject_existing_ancestors(marker_root)
        if marker_root.resolve(strict=True) != root:
            raise ValueError("升级恢复标记的数据根不匹配")
        if state.get("to") != current_version:
            raise ValueError("升级恢复标记目标版本与当前运行版本不一致，拒绝提交健康回执")
        if state.get("attempted") is not True:
            raise ValueError("升级恢复标记尚未经过启动恢复检查，拒绝提交健康回执")
        backup, _manifest_data = validate_backup(root, state.get("backup_id", ""))
        if _sha(backup / "manifest.json") != state.get("manifest_sha256"):
            raise ValueError("健康回执对应的备份清单 SHA256 不匹配")
        marker.unlink()
        return {"completed": True, "pending": True, "backup_id": state["backup_id"]}
