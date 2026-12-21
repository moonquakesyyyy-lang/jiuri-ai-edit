# -*- coding: utf-8 -*-
"""事件总线：单任务内 seq 严格递增，内存有界缓存，SSE 订阅按 seq 续订。

设计要点：
- 事件信封全项目统一（日志/状态/进度/结果都用它），前端只解析一种结构。
- 缓存有界：超出上限丢最旧的，前端拿到的 after_seq 落在窗口外时收到 resync 事件，
  由前端重新拉快照恢复——不假装能补发无限历史。
- 发布先同步持久化再投递；每个订阅者一个 Queue，满了丢最旧的一条
  （实时性优先于完整性，完整性由快照兜底）。
"""
from __future__ import annotations

import json
import queue
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any

from .db import Database

EVENT_STATE = "state"
EVENT_PROGRESS = "progress"
EVENT_LOG = "log"
EVENT_RESULT = "result"
EVENT_ERROR = "error"
EVENT_RESYNC = "resync"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


class EventBus:
    def __init__(self, db: Database, buffer_size: int = 2000):
        self.db = db
        self.buffer_size = max(5, int(buffer_size))
        self._lock = threading.RLock()
        self._buffers: dict[str, deque[dict]] = {}
        self._seq: dict[str, int] = {}
        self._subs: dict[str, list[queue.Queue]] = {}
        self._closed = False

    # ---------------- 发布 ----------------
    def publish(self, task_id: str, event_type: str, *, state: str,
                stage: str = "", progress: float | None = None,
                message: str = "", result: Any = None, error: Any = None,
                **meta: Any) -> dict:
        # 全局锁顺序：数据库锁在前，总线锁在后。先检查调用者的事务，
        # 避免外层事务持有数据库锁等待总线锁时，与发布线程互相等待。
        with self.db._lock:
            if self.db.in_transaction or self.db._conn.in_transaction:
                raise RuntimeError("EventBus.publish cannot run inside a database transaction")
            return self._publish_locked(task_id, event_type, state=state, stage=stage,
                                        progress=progress, message=message, result=result,
                                        error=error, meta=meta)

    def _publish_locked(self, task_id: str, event_type: str, *, state: str,
                        stage: str, progress: float | None, message: str,
                        result: Any, error: Any, meta: dict[str, Any] | None = None) -> dict:
        with self._lock:
            # 序号分配、插入和剪裁必须在同一写事务中；不能依赖进程内缓存，
            # 也不能覆盖同一 task/seq 的已有事件。失败时不向订阅者发布。
            with self.db.transaction():
                row = self.db.query_one(
                    "SELECT MAX(seq) AS m FROM events WHERE task_id=?", (task_id,))
                task = self.db.query_one("SELECT seq FROM tasks WHERE task_id=?", (task_id,))
                seq = max(int(row["m"] or 0), int(task["seq"] or 0) if task else 0,
                          self._seq.get(task_id, 0)) + 1
                event = {
                    "task_id": task_id,
                    "seq": seq,
                    "timestamp": now_iso(),
                    "event_type": event_type,
                    "state": state,
                    "stage": stage or "",
                    "progress": None if progress is None else round(float(progress), 2),
                    "message": message or "",
                    "result": result,
                    "error": error,
                }
                if meta:
                    event.update(meta)
                self.db.execute("INSERT INTO events(task_id,seq,payload) VALUES(?,?,?)",
                                (task_id, seq, json.dumps(event, ensure_ascii=False)))
                if seq > self.buffer_size:
                    self.db.execute("DELETE FROM events WHERE task_id=? AND seq<=?",
                                    (task_id, seq - self.buffer_size))
            self._seq[task_id] = seq
            buf = self._buffers.setdefault(task_id, deque(maxlen=self.buffer_size))
            buf.append(event)
            # 在同一锁内投递，避免并发发布时订阅者收到乱序事件。
            for q in self._subs.get(task_id, []):
                try:
                    q.put_nowait(event)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(event)
                    except (queue.Empty, queue.Full):
                        pass
            return event

    # ---------------- 查询 ----------------
    def history(self, task_id: str, after_seq: int = 0) -> list[dict]:
        rows = self.db.query("SELECT payload FROM events WHERE task_id=? AND seq>? ORDER BY seq",
                             (task_id, after_seq))
        return [json.loads(r["payload"]) for r in rows]

    def oldest_seq(self, task_id: str) -> int:
        row = self.db.query_one("SELECT MIN(seq) AS m FROM events WHERE task_id=?", (task_id,))
        return int(row["m"]) if row and row["m"] is not None else 0

    def latest_seq(self, task_id: str) -> int:
        with self.db._lock:
            with self._lock:
                row = self.db.query_one("SELECT MAX(seq) AS m FROM events WHERE task_id=?", (task_id,))
                return max(self._seq.get(task_id, 0), int(row["m"] or 0))

    def has_gap(self, task_id: str, after_seq: int) -> bool:
        """after_seq 落在缓存窗口之前 = 有缺口，需要 resync。"""
        if after_seq <= 0:
            return False
        oldest = self.oldest_seq(task_id)
        return oldest > 1 and after_seq < oldest - 1

    # ---------------- 订阅 ----------------
    def subscribe(self, task_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=1000)
        with self._lock:
            self._subs.setdefault(task_id, []).append(q)
        return q

    def unsubscribe(self, task_id: str, q: queue.Queue) -> None:
        with self._lock:
            lst = self._subs.get(task_id) or []
            if q in lst:
                lst.remove(q)
            if not lst:
                self._subs.pop(task_id, None)

    def drop_task(self, task_id: str) -> None:
        with self._lock:
            self._buffers.pop(task_id, None)
            self._seq.pop(task_id, None)
