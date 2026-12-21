"""终态任务的文件清理与持久媒体引用保护。"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from ..agent_session_service import SessionError
from ..speech_generation import _no_reparse


class UnsafeCleanupPath(ValueError):
    pass


def checked_path(raw: str, root: Path) -> Path:
    path = Path(raw)
    if not path.is_absolute() or not root.is_absolute():
        raise UnsafeCleanupPath("路径须为绝对路径")
    try:
        _no_reparse(root)
        _no_reparse(path)
        resolved_root = root.resolve()
        resolved = path.resolve()
    except (OSError, RuntimeError, SessionError) as exc:
        raise UnsafeCleanupPath(f"路径校验失败: {exc}") from exc
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise UnsafeCleanupPath("路径超出任务冻结目录")
    return resolved


def output_paths(task: dict) -> list[str]:
    return list(dict.fromkeys(
        str(item.get("path") or "") if isinstance(item, dict) else str(item or "")
        for item in (task.get("result") or {}).get("output_files") or []))


def _strings(value):
    if isinstance(value, dict):
        for key, nested in value.items():
            if key not in ("output_dir", "cleanup_json"):
                yield from _strings(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _strings(nested)
    elif isinstance(value, str):
        text = value.strip()
        if text.startswith(("{", "[")):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                yield value
            else:
                yield from _strings(parsed)
        else:
            yield value


class MediaReferences:
    TABLES = (
        ("assets", ("path", "thumb")),
        ("agent_sessions", ("asset_manifest", "material_root")),
        ("agent_session_plans", ("plan",)),
        ("agent_session_story_revisions", ("document_json",)),
        ("agent_session_speech_revisions", ("document_json",)),
        ("agent_session_subtitle_revisions", ("document_json",)),
        ("agent_sentence_documents", ("document_json",)),
        ("agent_session_precut_revisions", ("document_json",)),
        ("agent_session_subtitle_jobs", ("input_path",)),
        ("agent_story_generations", ("record_json",)),
        ("agent_story_media_assets", ("record_json",)),
        ("agent_story_generation_adoptions", ("result_json",)),
        ("agent_speech_generations", ("record_json",)),
        ("agent_speech_audio_assets", ("record_json",)),
        ("agent_speech_generation_adoptions", ("result_json",)),
        ("agent_session_confirmations", ("request_body", "snapshot")),
    )

    def __init__(self, db, task: dict):
        self.db = db
        self.task = task

    def reason(self, path: Path) -> str:
        if self.db.query_one("SELECT 1 FROM project_task_references WHERE task_id=? LIMIT 1",
                             (self.task["task_id"],)):
            return "复制作品仍引用该任务产物"
        if self._matches(path, self.task.get("request")):
            return "任务原素材仍引用该文件"
        for row in self.db.query("SELECT request,result FROM tasks WHERE task_id<>?",
                                 (self.task["task_id"],)):
            if any(self._matches(path, row[column]) for column in ("request", "result")):
                return "其他任务仍引用该文件"
        for table, wanted in self.TABLES:
            columns = {row["name"] for row in self.db.query(f"PRAGMA table_info({table})")}
            selected = [column for column in wanted if column in columns]
            if not selected:
                continue
            for row in self.db.query(f"SELECT {','.join(selected)} FROM {table}"):
                if any(self._matches(path, row[column]) for column in selected):
                    return "素材库或作品仍引用此文件"
        return ""

    @staticmethod
    def _matches(path: Path, value) -> bool:
        for raw in _strings(value):
            candidate = Path(raw)
            if not candidate.is_absolute():
                continue
            if candidate.resolve() == path or (candidate.is_dir() and path.is_relative_to(candidate.resolve())):
                return True
            if candidate.is_file() and path.exists() and os.path.samefile(candidate, path):
                return True
        return False


def cleanup_files(db, task: dict, remove_outputs: bool, log_root: Path, work_root: Path) -> dict:
    result = {"task_id": task["task_id"], "deleted": True, "removed_files": [],
              "retained_files": [], "cleanup_errors": []}
    references = MediaReferences(db, task)
    outputs = output_paths(task)
    output_root = Path(task.get("output_dir") or "")

    def retain(raw, reason):
        result["retained_files"].append({"path": str(raw), "reason": reason})

    def fail(raw, exc):
        result["cleanup_errors"].append({"path": str(raw), "message": str(exc)})

    def remove(raw, root, is_output=False):
        try:
            path = checked_path(str(raw), root)
            if not path.exists():
                retain(raw, "文件已不存在")
                return
            if not path.is_file() or path.stat().st_nlink > 1:
                retain(raw, "文件类型或硬链接需要保留")
                return
            reason = references.reason(path)
            if reason:
                retain(raw, reason)
                return
            before = path.stat()
            checked_path(str(raw), root)
            current = path.stat()
            if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) != (
                    current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size):
                retain(raw, "文件已发生变化")
                return
            path.unlink()
            if is_output:
                result["removed_files"].append(str(raw))
        except UnsafeCleanupPath as exc:
            retain(raw, str(exc))
        except Exception as exc:
            retain(raw, "清理失败，已保留")
            fail(raw, exc)

    for raw in outputs:
        if remove_outputs:
            remove(raw, output_root, True)
        else:
            retain(raw, "保留成片")

    task_id = task["task_id"]
    if not re.fullmatch(r"task_[A-Za-z0-9_-]+", task_id):
        fail(task_id, "任务编号无法用于专属缓存清理")
        return result
    log_path = log_root / f"{task_id}.log"
    if log_path.exists() or log_path.is_symlink():
        remove(log_path, log_root)
    try:
        _no_reparse(work_root)
        if not work_root.exists():
            return result
        roots = [child for child in work_root.iterdir() if child.name == task_id or
                 re.fullmatch(rf"(?:subtitle|speech)_{re.escape(task_id)}_[0-9a-f]{{8}}", child.name)]
        protected_outputs = {Path(raw).resolve() for raw in outputs}

        def clean_directory(directory):
            try:
                directory = checked_path(str(directory), work_root)
                for child in directory.iterdir():
                    checked_path(str(child), work_root)
                    if child.is_dir():
                        clean_directory(child)
                    elif child.absolute() in protected_outputs:
                        retain(child, "成片清理已单独处理")
                    elif stat.S_ISREG(child.lstat().st_mode):
                        remove(child, work_root)
                    else:
                        retain(child, "缓存文件类型需要保留")
                if not any(directory.iterdir()):
                    directory.rmdir()
            except UnsafeCleanupPath as exc:
                retain(directory, str(exc))
            except Exception as exc:
                fail(directory, exc)

        for root in roots:
            clean_directory(root)
    except Exception as exc:
        fail(work_root, exc)
    return result
