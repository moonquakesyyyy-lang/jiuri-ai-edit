# -*- coding: utf-8 -*-
"""会话确认/提交测试用的确定性夹具（FIX-03/04/05）。

原则：
* 不用 sleep 猜时序：并发用 Barrier 同时起跑，交错点用「钩子」精确插入；
* 只验证「提交了什么」时用 Recorder 接管 ``manager.create``，不跑真实渲染；
* 需要「上游已落库」时用 store 直接写任务行，模拟响应丢失但任务已存在。
"""
from __future__ import annotations

import threading
import time

from jiuri.events import now_iso


def wait_run(api, session_id: str, timeout: float = 90.0, run_id: str = "") -> list[dict]:
    """等这一轮跑完，返回全部事件（服务端唯一权威序列）。

    多轮测试要传 run_id：否则上一轮的 run_finished 会让这里立刻返回，下一句撞上 E_SESSION_BUSY。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, body, _ = api.get("/api/v1/agent/sessions/%s/events?after_seq=0" % session_id)
        assert status == 200, body
        events = body["events"]
        if any(event["type"] in ("run_finished", "run_failed")
               and (not run_id or event.get("run_id") == run_id) for event in events):
            return events
        time.sleep(0.2)
    raise AssertionError("会话运行超时：%s" % session_id)


# ---------------------------------------------------------------- 会话 / 方案
def new_session(api, **kwargs) -> str:
    body = {"workspace": "agent"}
    body.update(kwargs)
    status, payload, _ = api.post("/api/v1/agent/sessions", body)
    assert status == 200, payload
    return payload["session"]["session_id"]


def tool(api, session_id: str, name: str, args: dict | None = None):
    return api.post("/api/v1/agent/sessions/%s/tools/%s" % (session_id, name),
                    {"args": args or {}})


def session_with_plan(api, media) -> tuple[str, dict]:
    sid = new_session(api, material_root=str(media["a"].parent))
    status, body, _ = tool(api, sid, "inspect_materials",
                           {"root": str(media["a"].parent), "max_depth": 0})
    assert status == 200, body
    status, body, _ = tool(api, sid, "propose_plan", {"mode": "shots"})
    assert status == 200, body
    return sid, body["result"]["plan"]


def ask_confirmation(api, sid: str, name: str = "start_render",
                     args: dict | None = None) -> dict:
    status, body, _ = tool(api, sid, name, args or {})
    assert status == 200, body
    result = body["result"]
    assert result.get("requires_confirmation") is True, result
    return result["confirmation"]


# ---------------------------------------------------------------- 提交记录器
class Recorder:
    """替代 ``manager.create``：记录请求、可选地在创建前插入动作、可选地抛错。"""

    def __init__(self, error: BaseException | None = None, before_create=None):
        self.calls: list[dict] = []
        self.error = error
        self.before_create = before_create
        self._lock = threading.Lock()

    def __call__(self, request: dict):
        with self._lock:
            self.calls.append(request)
            index = len(self.calls)
        if self.before_create is not None:
            self.before_create(request)
        if self.error is not None:
            raise self.error
        return ({"task_id": "task_fake_%d" % index, "state": "queued",
                 "stage": "queued", "progress": 0.0, "request": request,
                 "output_dir": request.get("output_dir", "")}, True)


def persist_task(manager, request: dict, task_id: str = "task_persisted_1") -> str:
    """把任务真实写进账本（模拟上游已建任务、只是响应没回来）。"""
    manager.store.create({
        "task_id": task_id,
        "client_request_id": request.get("client_request_id", ""),
        "type": request.get("type", ""),
        "state": "queued",
        "stage": "queued",
        "progress": 0.0,
        "message": "已进入队列",
        "request": request,
        "result": None,
        "error": None,
        "output_dir": request.get("output_dir", ""),
        "created_at": now_iso(),
        "started_at": None,
        "finished_at": None,
        "seq": 0,
    })
    return task_id


# ---------------------------------------------------------------- 直接读库
def confirmation_row(service, session_id: str, confirmation_id: str) -> dict:
    row = service.ctx.db.query_one(
        "SELECT * FROM agent_session_confirmations WHERE session_id = ?"
        " AND confirmation_id = ?", (session_id, confirmation_id))
    assert row is not None, "确认记录不存在"
    return dict(row)


def intent_rows(service, session_id: str) -> list[dict]:
    return [dict(row) for row in service.ctx.db.query(
        "SELECT * FROM agent_submission_intents WHERE session_id = ?"
        " ORDER BY created_at", (session_id,))]


def task_rows(service, client_request_id: str) -> list[dict]:
    return [dict(row) for row in service.ctx.db.query(
        "SELECT * FROM tasks WHERE client_request_id = ?", (client_request_id,))]


# ---------------------------------------------------------------- 并发跑
def run_concurrently(workers, timeout: float = 60.0) -> list:
    """让一组 worker 同时起跑（Barrier），返回各自的返回值/异常码。"""
    barrier = threading.Barrier(len(workers))
    results: list = [None] * len(workers)

    def wrap(index, fn):
        barrier.wait(timeout)
        try:
            results[index] = ("ok", fn())
        except BaseException as exc:  # noqa: BLE001 - 测试里要区分成功/失败
            results[index] = ("error", getattr(exc, "code", type(exc).__name__), str(exc))

    threads = [threading.Thread(target=wrap, args=(i, fn), daemon=True)
               for i, fn in enumerate(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout)
    assert all(result is not None for result in results), "并发线程没有全部返回"
    return results
