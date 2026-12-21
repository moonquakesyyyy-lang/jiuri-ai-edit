# -*- coding: utf-8 -*-
"""任务持久化：SQLite 为唯一事实源，内存只做运行期加速。"""
from __future__ import annotations

import json
from typing import Any

from ..db import Database
from ..events import now_iso

FIELDS = ("task_id", "client_request_id", "type", "state", "stage", "progress", "message",
          "request", "result", "error", "output_dir", "created_at", "started_at",
          "finished_at", "seq", "queue_position")

JSON_FIELDS = ("request", "result", "error")


class TaskStore:
    def __init__(self, db: Database):
        self.db = db

    def _row_to_task(self, row) -> dict:
        task = {k: row[k] for k in FIELDS}
        for key in JSON_FIELDS:
            raw = task.get(key)
            if raw in (None, ""):
                task[key] = None
            else:
                try:
                    task[key] = json.loads(raw)
                except (TypeError, ValueError):
                    task[key] = None
        task["progress"] = None if task["progress"] is None else float(task["progress"])
        return task

    def create(self, task: dict) -> dict:
        self.db.execute(
            "INSERT INTO tasks(task_id,client_request_id,type,state,stage,progress,message,"
            "request,result,error,output_dir,created_at,started_at,finished_at,seq,"
            "queue_position) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task["task_id"], task.get("client_request_id"), task["type"], task["state"],
             task.get("stage") or "", task.get("progress"), task.get("message") or "",
             json.dumps(task["request"], ensure_ascii=False),
             json.dumps(task["result"], ensure_ascii=False) if task.get("result") else None,
             json.dumps(task["error"], ensure_ascii=False) if task.get("error") else None,
             task.get("output_dir") or "", task["created_at"], task.get("started_at"),
             task.get("finished_at"), int(task.get("seq") or 0),
             int(task.get("queue_position") or 0)))
        return task

    def update(self, task_id: str, **fields: Any) -> None:
        cols, params = [], []
        for key, value in fields.items():
            if key not in FIELDS:
                continue
            if key in JSON_FIELDS:
                value = json.dumps(value, ensure_ascii=False) if value is not None else None
            cols.append(f"{key}=?")
            params.append(value)
        if not cols:
            return
        params.append(task_id)
        self.db.execute(f"UPDATE tasks SET {', '.join(cols)} WHERE task_id=?", tuple(params))

    def get(self, task_id: str) -> dict | None:
        row = self.db.query_one("SELECT * FROM tasks WHERE task_id=?", (task_id,))
        return self._row_to_task(row) if row else None

    def get_by_client_request(self, client_request_id: str) -> dict | None:
        if not client_request_id:
            return None
        row = self.db.query_one("SELECT * FROM tasks WHERE client_request_id=?",
                                (client_request_id,))
        return self._row_to_task(row) if row else None

    def list(self, limit: int = 50, state: str | None = None) -> list[dict]:
        limit = max(1, min(200, int(limit)))
        if state:
            rows = self.db.query(
                "SELECT * FROM tasks WHERE state=? AND NOT EXISTS "
                "(SELECT 1 FROM task_history h WHERE h.task_id=tasks.task_id AND h.hidden=1) "
                "ORDER BY created_at DESC LIMIT ?",
                (state, limit))
        else:
            rows = self.db.query("SELECT * FROM tasks WHERE NOT EXISTS "
                                 "(SELECT 1 FROM task_history h WHERE h.task_id=tasks.task_id AND h.hidden=1) "
                                 "ORDER BY created_at DESC LIMIT ?",
                                 (limit,))
        return [self._row_to_task(r) for r in rows]

    def mark_interrupted(self) -> list[str]:
        """重启后把未完成任务标为失败：不假装恢复执行，保留诊断。"""
        rows = self.db.query("SELECT task_id,state FROM tasks WHERE state IN "
                             "('queued','running','cancelling')")
        ids = [r["task_id"] for r in rows]
        if ids:
            for task_id in ids:
                self.update(task_id, state="failed", stage="interrupted",
                            message="服务重启导致任务中断，未自动恢复",
                            finished_at=now_iso(),
                            error={"code": "E_INTERRUPTED",
                                   "message": "服务重启导致任务中断，未自动恢复",
                                   "detail": "重启时该任务处于未完成状态"})
        return ids

    def deletion_result(self, task_id: str) -> dict | None:
        row = self.db.query_one(
            "SELECT hidden,cleanup_json FROM task_history WHERE task_id=?", (task_id,))
        if not row or not row["hidden"]:
            return None
        if row["cleanup_json"]:
            return json.loads(row["cleanup_json"])
        return {"task_id": task_id, "deleted": True, "removed_files": [],
                "retained_files": [], "cleanup_errors": []}

    def hide(self, task_id: str, result: dict) -> None:
        self.db.execute(
            "INSERT INTO task_history(task_id,hidden,revision,updated_at,cleanup_json) "
            "VALUES(?,1,1,?,?) ON CONFLICT(task_id) DO UPDATE SET "
            "hidden=1,revision=task_history.revision+1,updated_at=excluded.updated_at,"
            "cleanup_json=excluded.cleanup_json",
            (task_id, now_iso(), json.dumps(result, ensure_ascii=False)))

    def save_deletion_result(self, task_id: str, result: dict) -> None:
        self.db.execute("UPDATE task_history SET cleanup_json=?,updated_at=? WHERE task_id=? AND hidden=1",
                        (json.dumps(result, ensure_ascii=False), now_iso(), task_id))
