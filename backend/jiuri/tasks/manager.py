# -*- coding: utf-8 -*-
"""任务控制器：单重执行、其余排队、幂等提交、取消、异常传播、重启中断识别。

并发模型（写清楚，后面改的人不会踩）：
- API 线程只做校验/落库/入队，立即返回，不跑渲染。
- 一个 worker 线程按 FIFO 取任务执行；同一时刻只有一个重任务（FFmpeg 吃满 CPU/GPU）。
- 每个任务一个 FFmpegRunner；取消 = 置事件 + 杀进程树，worker 收到 Cancelled 收尾。
- 状态迁移在锁内做「读-判-写」，取消与开跑不会互相覆盖。
"""
from __future__ import annotations

import logging
import queue
import sqlite3
import shutil
import threading
import uuid
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Callable

from .. import errors
from ..assets import AssetStore
from ..config import Settings
from ..db import Database
from ..engine import agent as agent_engine
from ..engine import hypit as hypit_engine
from ..engine import mix as mix_engine
from ..engine import replicate as replicate_engine
from ..engine.base import Ctx
from ..engine.ffmpeg import Cancelled, EngineError, FFmpegRunner, check_output_dir
from ..events import (EVENT_ERROR, EVENT_LOG, EVENT_PROGRESS, EVENT_RESULT, EVENT_STATE,
                      EventBus, now_iso)
from ..paths import logs_dir, work_dir
from .store import TaskStore
from .history_cleanup import cleanup_files, output_paths

logger = logging.getLogger(__name__)
TERMINAL = ("succeeded", "failed", "cancelled")


class TaskNotFound(EngineError):
    def __init__(self, task_id: str):
        super().__init__(errors.E_NOT_FOUND, f"任务不存在: {task_id}")


class TaskConflict(EngineError):
    def __init__(self, message: str, detail: str = ""):
        super().__init__(errors.E_CONFLICT, message, detail)


class TaskManager:
    def __init__(self, db: Database, settings: Settings, assets: AssetStore,
                 event_buffer: int = 2000, gateway=None):
        self.db = db
        self.settings = settings
        self.assets = assets
        self.store = TaskStore(db)
        self.events = EventBus(db, event_buffer)
        #: 包内原引擎网关。构造 TaskManager 时 `AppContext` 还不存在（ctx 在 server.py 里
        #: 后建），所以真正的网关注入在 `create_app` 里用 `attach_gateway` 完成；
        #: 这里留构造参数只是为了单测能直接给一个假网关。
        self._gateway = gateway
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._current: dict | None = None
        self._progress_seen: dict[str, float] = {}
        self._adapters: dict[str, Callable[[Ctx, dict], dict]] = {
            "mix": mix_engine.run_mix,
            "replicate": replicate_engine.run_replicate,
            "agent_plan": lambda ctx, req: agent_engine.run_agent_plan(ctx, req, self.settings),
            "hypit_replicate": lambda ctx, req: hypit_engine.run_hypit_replicate(
                ctx, req, self.settings, self._gateway),
        }
        from ..engine.subtitle import run_subtitle
        self._adapters["subtitle_export"] = run_subtitle
        from ..engine.precut import run_precut
        self._adapters["precut_render"] = run_precut
        from ..engine.speech import run_speech
        self._adapters["speech_render"] = run_speech

    def attach_gateway(self, gateway) -> None:
        """注入包内原引擎网关（`create_app` 调用；已有网关时以最新为准）。"""
        self._gateway = gateway

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        # 只清掉上次 shutdown 留下的唤醒哨兵，已排队任务必须继续执行。
        with self._queue.mutex:
            pending = [item for item in self._queue.queue if item is not None]
            self._queue.queue.clear()
            self._queue.queue.extend(pending)
        self._stop.clear()
        self._worker = threading.Thread(target=self._loop, name="jiuri-worker", daemon=True)
        self._worker.start()

    def recover_interrupted(self) -> list[str]:
        ids = self.store.mark_interrupted()
        for task_id in ids:
            task = self.store.get(task_id) or {}
            self._publish(task_id, EVENT_ERROR, state="failed", stage="interrupted",
                                progress=task.get("progress"),
                                message="服务重启导致任务中断，未自动恢复",
                                error={"code": errors.E_INTERRUPTED,
                                       "message": "服务重启导致任务中断，未自动恢复",
                                       "detail": "该任务在服务重启时仍未完成"})
        return ids

    def shutdown(self, timeout: float = 15.0) -> None:
        self._stop.set()
        with self._lock:
            current = self._current
        if current:
            current["cancel_event"].set()
            current["runner"].kill_all()
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        if self._worker:
            self._worker.join(timeout=timeout)

    # ---------------- 事件 ----------------
    def _publish(self, task_id: str, event_type: str, **kwargs) -> dict | None:
        # 事件是状态的通知，而非状态真值；不得把发布故障伪装成成功。
        try:
            return self.events.publish(task_id, event_type, **kwargs)
        except Exception:
            logger.exception("任务事件发布失败，通知可能缺失 task_id=%s event_type=%s state=%s stage=%s",
                             task_id, event_type, kwargs.get("state"), kwargs.get("stage"))
            return None

    def _log(self, task_id: str, message: str) -> None:
        event = self._publish(task_id, EVENT_LOG, state="running", message=message,
                                    stage="")
        self.store.update(task_id, message=message, **({"seq": event["seq"]} if event else {}))
        try:
            path = Path(logs_dir()) / f"{task_id}.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{event['timestamp'] if event else now_iso()}] {message}\n")
        except OSError:
            pass

    def _state(self, task_id: str, state: str, stage: str, message: str,
               progress: float | None = None, result=None, error=None, **meta) -> dict:
        event = self._publish(task_id, EVENT_STATE, state=state, stage=stage,
                                    progress=progress, message=message,
                                    result=result, error=error, **meta)
        if event:
            self.store.update(task_id, seq=event["seq"], **meta)
        return event

    def _progress(self, task_id: str, stage: str, progress: float | None, message: str) -> None:
        if progress is not None:
            last = self._progress_seen.get(task_id, -1.0)
            progress = max(last, min(100.0, float(progress)))
            self._progress_seen[task_id] = progress
        event = self._publish(task_id, EVENT_PROGRESS, state="running", stage=stage,
                                    progress=progress, message=message)
        self.store.update(task_id, stage=stage, progress=progress, message=message,
                          **({"seq": event["seq"]} if event else {}))

    def _report_partial_result(self, task_id: str, result: dict) -> None:
        task = self.store.get(task_id) or {}
        if task.get('type') == 'mix' and task.get('state') == 'running':
            from ..partial_mix import capture_resume_proof
            resume = capture_resume_proof(task, result)
            if resume:
                result = {**result, 'partial_resume': resume}
        self.store.update(task_id, result=result)
        task = self.store.get(task_id) or {}
        outputs = result.get("output_files") or []
        requested = int((result.get("summary") or {}).get("requested_outputs") or 0)
        self._publish(task_id, EVENT_PROGRESS, state=task.get("state") or "running",
                      stage=task.get("stage") or "rendering",
                      progress=task.get("progress"),
                      message="已完成 %d/%d 条成片" % (len(outputs), requested),
                      result=result)

    @staticmethod
    def _with_completion_state(result: dict | None) -> dict | None:
        if not result:
            return result
        completed = len(result.get("output_files") or [])
        requested = int((result.get("summary") or {}).get("requested_outputs") or 0)
        updated = dict(result)
        updated["partial"] = completed < requested if requested else True
        return updated

    def _cleanup_task_work(self, task_id: str) -> None:
        root = Path(work_dir())
        try:
            root = root.resolve()
            target = (root / task_id).resolve()
            if target.parent != root or not target.is_dir():
                return
            shutil.rmtree(target)
        except OSError:
            logger.warning("任务临时目录清理失败 task_id=%s", task_id, exc_info=True)

    # ---------------- 创建/查询 ----------------
    def create(self, request: dict) -> tuple[dict, bool]:
        """返回 (task, created)。client_request_id 命中已有任务时 created=False。"""
        existing = self.store.get_by_client_request(request.get("client_request_id") or "")
        if existing:
            return self.snapshot(existing["task_id"]), False
        task_id = "task_" + uuid.uuid4().hex[:12]
        task = {
            "task_id": task_id,
            "client_request_id": request.get("client_request_id") or "",
            "type": request["type"],
            "state": "queued",
            "stage": "queued",
            "progress": 0.0,
            "message": "已进入队列",
            "request": request,
            "result": None,
            "error": None,
            "output_dir": request["output_dir"],
            "created_at": now_iso(),
            "started_at": None,
            "finished_at": None,
            "seq": 0,
            # 入队事件和首次快照都要有可解释的排队位；后续查询再按内存队列实时修正。
            "queue_position": 0,
        }
        with self._lock:
            # 锁内复查：锁外那次按键查询只用于快路径，两个同键请求可能同时走到这里。
            existing = self.store.get_by_client_request(task["client_request_id"])
            if existing:
                return self.snapshot(existing["task_id"]), False
            try:
                self.store.create(task)
            except sqlite3.IntegrityError:
                # 唯一索引兜底（唯一键竞争）：返回已有任务，绝不把约束冲突报成新的未知执行。
                existing = self.store.get_by_client_request(task["client_request_id"])
                if existing:
                    return self.snapshot(existing["task_id"]), False
                raise
            self._progress_seen[task_id] = 0.0
            queue_position = self._queue.qsize() + 1
            self.store.update(task_id, queue_position=queue_position)
            event = self._publish(task_id, EVENT_STATE, state="queued", stage="queued",
                                        progress=0.0, message="已进入队列",
                                        queue_position=queue_position)
            self._queue.put(task_id)
            if event:
                self.store.update(task_id, seq=event["seq"])
        return self.snapshot(task_id), True

    def find_by_client_request(self, client_request_id: str) -> dict | None:
        """只查询：按幂等键找已落库任务，**不创建**任何东西。

        FIX-05 的恢复路径靠它：提交结果未知时，先查账本，不重提。
        """
        key = str(client_request_id or "").strip()
        if not key:
            return None
        existing = self.store.get_by_client_request(key)
        if not existing:
            return None
        try:
            return self.snapshot(existing["task_id"])
        except TaskNotFound:
            return None

    def snapshot(self, task_id: str) -> dict:
        task = self.store.get(task_id)
        if not task:
            raise TaskNotFound(task_id)
        if task.get('type') == 'mix' and task.get('state') == 'failed':
            from ..partial_mix import resume_from_task
            resume = resume_from_task(task)
            task['partial_resume'] = resume
        task["last_event_seq"] = self.events.latest_seq(task_id) or int(task.get("seq") or 0)
        task["events_available_from"] = self.events.oldest_seq(task_id)
        task["queue_position"] = self._queue_position(task_id) if task["state"] == "queued" else 0
        return task

    def list(self, limit: int = 50, state: str | None = None) -> list[dict]:
        tasks = self.store.list(limit=limit, state=state)
        for t in tasks:
            t["last_event_seq"] = int(t.get("seq") or 0)
            t["queue_position"] = self._queue_position(t["task_id"]) \
                if t.get("state") == "queued" else 0
        return tasks

    def _queue_position(self, task_id: str) -> int:
        # queue.Queue 无索引，用内部 deque 快照估算（只用于展示，不参与调度）
        with self._queue.mutex:
            pending = list(self._queue.queue)
        try:
            return pending.index(task_id) + 1
        except ValueError:
            return 0

    def cancel(self, task_id: str) -> dict:
        with self._lock:
            task = self.store.get(task_id)
            if not task:
                raise TaskNotFound(task_id)
            if task["state"] in TERMINAL:
                raise TaskConflict(f"任务已结束（{task['state']}），不能取消")
            if task["state"] == "cancelling":
                return self.snapshot(task_id)
            if task["state"] == "queued":
                self.store.update(task_id, state="cancelled", stage="cancelled",
                                  message="排队中被取消（未启动渲染）",
                                  finished_at=now_iso())
                self._publish(task_id, EVENT_STATE, state="cancelled",
                                    stage="cancelled", progress=task.get("progress"),
                                    message="排队中被取消（未启动渲染）")
                return self.snapshot(task_id)
            self.store.update(task_id, state="cancelling", stage="cancelling",
                              message="正在取消…")
            self._publish(task_id, EVENT_STATE, state="cancelling", stage="cancelling",
                                progress=task.get("progress"), message="正在取消…")
            current = self._current
        if current and current["task_id"] == task_id:
            current["cancel_event"].set()
            current["runner"].kill_all()
        return self.snapshot(task_id)

    def delete(self, task_id: str, remove_outputs: bool = False) -> dict:
        """隐藏终态历史记录，保留执行账本与可重放的清理结果。"""
        with self._lock:
            with self.db.transaction():
                task = self.store.get(task_id)
                if not task:
                    raise TaskNotFound(task_id)
                if task["state"] not in TERMINAL:
                    raise TaskConflict(f"任务尚未结束（{task['state']}），请先取消或等待完成")
                if self._current and self._current["task_id"] == task_id:
                    raise TaskConflict("任务正在收尾，请稍后移除记录")
                previous = self.store.deletion_result(task_id)
                if previous is not None:
                    return previous
                pending = {"task_id": task_id, "deleted": True, "removed_files": [],
                           "retained_files": [{"path": path, "reason": "清理尚未完成"}
                                              for path in output_paths(task)],
                           "cleanup_errors": [{"path": "", "message": "清理尚未完成，可查询文件状态"}]}
                self.store.hide(task_id, pending)
                self.db.execute("DELETE FROM events WHERE task_id=?", (task_id,))
            self.events.drop_task(task_id)
            self._progress_seen.pop(task_id, None)
            try:
                with self.assets._lock if self.assets is not None else nullcontext():
                    result = cleanup_files(self.db, task, remove_outputs, Path(logs_dir()), Path(work_dir()))
            except Exception as exc:
                result = pending
                result["cleanup_errors"] = [{"path": "", "message": f"清理中止: {exc}"}]
            try:
                with self.db.transaction():
                    self.store.save_deletion_result(task_id, result)
            except Exception as exc:
                result["cleanup_errors"].append({"path": "", "message": f"清理结果保存失败: {exc}"})
            return result

    # ---------------- 执行 ----------------
    def _claim(self, task_id: str) -> dict | None:
        with self._lock:
            task = self.store.get(task_id)
            if not task or task["state"] != "queued":
                return None
            self.store.update(task_id, state="running", stage="starting",
                              started_at=now_iso(), message="开始执行", queue_position=0)
            return self.store.get(task_id)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                task_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if task_id is None:
                break
            try:
                task = self._claim(task_id)
                if task:
                    self._run(task)
            except Exception:
                # 存储等非事件故障仍需暴露；不能让单个任务杀死 worker。
                logger.exception("任务 worker 执行异常 task_id=%s", task_id)

    def _run(self, task: dict) -> None:
        task_id = task["task_id"]
        request = task["request"]
        cancel_event = threading.Event()
        runner = FFmpegRunner(cancel_event=cancel_event,
                              log=lambda m: self._log(task_id, m))
        try:
            with self._lock:
                self._current = {"task_id": task_id, "runner": runner,
                                 "cancel_event": cancel_event}
                latest = self.store.get(task_id)
                if latest and latest["state"] == "cancelling":
                    cancel_event.set()
            if cancel_event.is_set():
                raise Cancelled()
            self._state(task_id, "running", "starting", "开始执行", progress=0.0)
            ctx = Ctx(task_id=task_id, runner=runner, assets=self.assets,
                      emit=lambda stage, pct, msg: self._progress(task_id, stage, pct, msg),
                      log=lambda m: self._log(task_id, m),
                      work_dir=Path(work_dir()),
                      report_result=lambda result: self._report_partial_result(task_id, result))
            # 能力预检先于素材/目录：缺 FFmpeg 是根因，不该被「素材不存在」这种下游错误掩盖
            from ..engine import ffmpeg as ffmpeg_mod
            ffmpeg_bin, ffprobe_bin = ffmpeg_mod.find_tools(self.settings.ffmpeg_dir() or None)
            if not ffmpeg_bin:
                raise EngineError(errors.E_FFMPEG_MISSING,
                                  "未找到 ffmpeg，无法执行剪辑任务",
                                  "请在设置中指定 FFmpeg 目录，或安装 ffmpeg 到 PATH")
            if not ffprobe_bin:
                raise EngineError(errors.E_FFPROBE_MISSING,
                                  "未找到 ffprobe，无法校验素材与输出",
                                  "ffprobe 通常与 ffmpeg 同目录")
            out_dir = check_output_dir(request["output_dir"])
            adapter = self._adapters.get(request["type"])
            if adapter is None:
                raise EngineError(errors.E_VALIDATION, f"未知任务类型: {request['type']}")
            result = adapter(ctx, request)
            if request["type"] == 'speech_render':
                from ..engine.speech import verify_speech_result
                verify_speech_result(runner, result, result['summary']['video_duration_seconds'])
                result['verified'] = True
            elif request["type"] == "subtitle_export" and request["subtitle"]["format"] == "srt":
                from ..subtitle_document import parse_srt
                files = result.get("output_files") or []
                if len(files) != 1 or Path(files[0]).suffix.lower() != ".srt":
                    raise EngineError(errors.E_VALIDATION, "字幕任务未返回有效 SRT 文件")
                parse_srt(Path(files[0]).read_text(encoding="utf-8-sig"), request["options"]["target_duration_seconds"])
                result["verified"] = True
            else:
                info = runner.verify_video(result["output_files"][0], min_duration=0.2) \
                    if result.get("output_files") else None
                result["verified"] = bool(info)
            result["output_dir"] = str(out_dir)
            self.store.update(task_id, state="succeeded", stage="done", progress=100.0,
                              message="任务完成", result=result, finished_at=now_iso())
            self._publish(task_id, EVENT_RESULT, state="succeeded", stage="done",
                                progress=100.0, message="任务完成", result=result)
        except Cancelled:
            task = self.store.get(task_id) or {}
            result = self._with_completion_state(task.get("result"))
            self.store.update(task_id, state="cancelled", stage="cancelled",
                              message="任务已取消", finished_at=now_iso(),
                              result=result,
                              error={"code": errors.E_CANCELLED, "message": "任务已取消",
                                     "detail": ""})
            self._publish(task_id, EVENT_STATE, state="cancelled", stage="cancelled",
                                progress=self._progress_seen.get(task_id),
                                message="任务已取消",
                                result=result,
                                error={"code": errors.E_CANCELLED, "message": "任务已取消",
                                       "detail": ""})
        except EngineError as exc:
            self._fail(task_id, exc.code, exc.message, exc.detail)
        except Exception as exc:  # 兜底：任何未预期异常都要变成可读失败
            self._fail(task_id, errors.E_INTERNAL, "内部错误", f"{type(exc).__name__}: {exc}")
        finally:
            try:
                runner.kill_all()
            finally:
                self._cleanup_task_work(task_id)
                with self._lock:
                    self._current = None

    def _fail(self, task_id: str, code: str, message: str, detail: str = "") -> None:
        error = {"code": code, "message": message, "detail": (detail or "")[:4000]}
        task = self.store.get(task_id) or {}
        result = self._with_completion_state(task.get("result"))
        self.store.update(task_id, state="failed", stage="failed", message=message,
                          result=result,
                          error=error, finished_at=now_iso())
        self._publish(task_id, EVENT_ERROR, state="failed", stage="failed",
                            progress=self._progress_seen.get(task_id),
                            message=message, result=result, error=error)
