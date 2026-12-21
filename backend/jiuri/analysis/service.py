# -*- coding: utf-8 -*-
"""分析任务编排：单 worker 队列、进度、取消、失败收尾、重启中断识别。

为什么不用现有 `TaskManager`
现有任务控制器把"任务"定义成**产出视频文件**的过程：它会在执行前 `check_output_dir`，
执行后 `verify_video(output_files[0])`。分析任务的产出是 JSON 报告与故事板，套进去要么
要给它开一堆特例分支（风险转嫁到 828 条既有测试上），要么把"没有成片"伪装成成功。
所以分析链路独立成服务，但**语义对齐**：同样是 单 worker 串行 / 可取消 / 状态可查 /
重启标中断。出片链路一行没动。
"""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from typing import Callable

from .. import errors
from ..events import now_iso
from . import adapter, runner, schema, store, summary as summary_mod

#: 分析状态机（与 schema.STATES 一致，写在这里方便阅读）。
QUEUED = "queued"
RUNNING = "running"
CANCELLING = "cancelling"
SUCCEEDED = "succeeded"
PARTIAL = "partial"
FAILED = "failed"
CANCELLED = "cancelled"
TERMINAL = (SUCCEEDED, PARTIAL, FAILED, CANCELLED)

#: 进度映射（上游只给日志，进度是估算值，宁可保守也不假装精确）。
P_START = 2.0
P_PROBE = 6.0
P_ADAPT = 96.0
P_DONE = 100.0
#: 依赖探测缓存秒数（每次探测要起子进程 import cv2，不能每次点都跑）。
CAPABILITY_CACHE_SECONDS = 60.0
#: "不可用"结论的缓存秒数。不可用往往是瞬时的（刚装好首次执行被杀毒软件扫、解释器还在落盘），
#: 跟着可用结论一起缓存 60 秒，用户会看到"明明修好了还一直显示不可用"。
CAPABILITY_NEGATIVE_TTL_SECONDS = 3.0
#: 配置自检的硬超时。`resolve_config` 会做 ffmpeg 抽帧写盘自检（建目录 + 起子进程），
#: 在个别机器上会长时间不返回（临时目录不可写、被杀毒软件拦住等）。health 被前端每秒轮询，
#: 绝不能被它拖住，所以整段放到后台线程里跑，并在这里设一个上界。
CONFIG_DEADLINE_SECONDS = 20.0
#: 探测卡住/抛错后的冷却秒数：这期间 health 直接回"不可用"，不反复付一次超时的代价。
CONFIG_RETRY_SECONDS = 5.0
#: 依赖探测的整体上界（比配置自检宽，因为探测里还要问一次解释器版本）。
CAPABILITY_PROBE_DEADLINE_SECONDS = 45.0


def _bounded(call, seconds: float, name: str) -> tuple[bool, object]:
    """在后台线程里跑 `call`，最多等 `seconds` 秒。返回 `(是否按时完成, 结果或错误文本)`。

    接口层要的是"一定有答复"，不是"一定探测成功"：探测卡住时宁可立刻回不可用并给出原因，
    也不能让请求挂在这里。
    """
    box: dict[str, object] = {}

    def work() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - 探测失败不能传染给接口
            box["error"] = "%s: %s" % (type(exc).__name__, exc)

    thread = threading.Thread(target=work, name=name, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        return False, "超过 %.0f 秒没有完成" % seconds
    if "error" in box:
        return False, str(box["error"])
    return True, box.get("value")


class AnalysisService:
    def __init__(self, assets, settings=None, on_event: Callable[[str, dict], None] | None = None):
        self.assets = assets
        self.settings = settings
        self._on_event = on_event
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._current: dict | None = None     # {"analysis_id", "cancel_event"}
        self._config_cache: runner.RunnerConfig | None | bool = False
        self._config_retry_at: float = 0.0
        self._capability_cache: tuple[float, dict] | None = None

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        # 只清掉上次 shutdown 留下的唤醒哨兵，已排队分析必须继续执行。
        with self._queue.mutex:
            pending = [item for item in self._queue.queue if item is not None]
            self._queue.queue.clear()
            self._queue.queue.extend(pending)
        self._stop.clear()
        self._worker = threading.Thread(target=self._loop, name="jiuri-analysis", daemon=True)
        self._worker.start()

    def shutdown(self, timeout: float = 10.0) -> None:
        self._stop.set()
        with self._lock:
            current = self._current
        if current:
            current["cancel_event"].set()
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        if self._worker:
            self._worker.join(timeout=timeout)

    def recover_interrupted(self) -> list[str]:
        """服务重启：把仍标 running 的分析记成中断失败。不自动续跑（中途状态无从恢复）。"""
        ids: list[str] = []
        # 这里不能复用列表接口的 200 条展示上限；批量分析超过 200 条时，
        # 后面的 running/queued 记录也必须被收口，不能留下僵尸状态。
        for item in store.list_analyses(limit=10_000):
            if item["state"] not in (QUEUED, RUNNING, CANCELLING):
                continue
            analysis_id = item["analysis_id"]
            meta = store.read_meta(analysis_id)
            meta.update(state=FAILED, stage="interrupted", progress=meta.get("progress") or 0.0,
                        message="服务重启导致分析中断，未自动恢复",
                        finished_at=now_iso(),
                        error={"code": errors.E_INTERRUPTED,
                               "message": "服务重启导致分析中断，未自动恢复",
                               "detail": "该分析在服务重启时仍在执行"})
            store.write_meta(analysis_id, meta)
            ids.append(analysis_id)
        return ids

    # ---------------- 创建/查询 ----------------
    def create(self, reference_asset_id: str, mode: runner.AnalysisMode | None = None,
               client_request_id: str = "") -> dict:
        """建一次分析任务。返回 meta。

        幂等：同一个 `client_request_id` 已有记录时直接返回旧的（前端重试不会跑两遍）。
        """
        asset_id = str(reference_asset_id or "").strip()
        if not asset_id:
            raise store.StoreError("E_VALIDATION", "必须指定参考素材")
        client_request_id = str(client_request_id or "").strip()
        if client_request_id:
            existing = store.find_by_client_request(client_request_id)
            if existing:
                return store.read_meta(existing["analysis_id"])
        asset = self.assets.require(asset_id)
        mode = mode or runner.AnalysisMode.from_dict({})

        analysis_id = store.new_analysis_id()
        meta = {
            "analysis_id": analysis_id,
            "client_request_id": client_request_id,
            "reference_asset_id": asset_id,
            "reference_name": asset.get("name") or "",
            "reference_duration": float(asset.get("duration") or 0),
            "state": QUEUED,
            "stage": "queued",
            "progress": 0.0,
            "message": "已进入分析队列",
            "mode": mode.to_dict(),
            "created_at": now_iso(),
            "started_at": None,
            "finished_at": None,
            "error": None,
            "queue_position": self._queue.qsize() + 1,
            "degradations": [],
            "summary_brief": {},
        }
        store.write_meta(analysis_id, meta)
        self._emit("queued", meta)
        self._queue.put(analysis_id)
        return meta

    def snapshot(self, analysis_id: str, with_result: bool = False) -> dict:
        store.validate_analysis_id(analysis_id)
        meta = store.read_meta(analysis_id)
        out = dict(meta)
        # 字段集合要稳定：老记录可能没有 summary_brief（早期版本写 meta 时漏了），
        # 前端不该因为一条历史记录而要多写一层判空。
        out.setdefault("summary_brief", {})
        out.setdefault("degradations", [])
        out.setdefault("stage", "")
        out.setdefault("progress", 0.0)
        # 队列位置以当前 FIFO 队列为准；meta 中创建时的位置只用于兼容旧记录。
        out["queue_position"] = self._queue_position(analysis_id) \
            if out.get("state") == QUEUED else 0
        out.setdefault("message", "")
        if with_result and meta.get("state") in TERMINAL:
            try:
                analysis = store.read_analysis(analysis_id)
            except schema.AnalysisError:
                analysis = None
            if analysis is not None:
                confirmation = store.read_confirmation(analysis_id)
                if confirmation:
                    analysis = dict(analysis)
                    analysis["confirmation"] = dict(analysis.get("confirmation") or {},
                                                    confirmed_shot_ids=confirmation.get("confirmed_shot_ids") or [],
                                                    adopted_count=len(confirmation.get("adopted_shots") or []),
                                                    confirmed=True)
                out["analysis"] = analysis
        return out

    def list(self, limit: int = 50, reference_asset_id: str = "", state: str = "") -> list[dict]:
        items = store.list_analyses(limit=limit, reference_asset_id=reference_asset_id,
                                    state=state)
        for item in items:
            item["queue_position"] = self._queue_position(item["analysis_id"]) \
                if item.get("state") == QUEUED else 0
        return items

    def cancel(self, analysis_id: str) -> dict:
        store.validate_analysis_id(analysis_id)
        with self._lock:
            meta = store.read_meta(analysis_id)
            if meta.get("state") in TERMINAL:
                raise store.StoreError("E_CONFLICT", "分析已结束（%s），不能取消"
                                       % meta.get("state"))
            if meta.get("state") == CANCELLING:
                return meta
            if meta.get("state") == QUEUED:
                meta.update(state=CANCELLED, stage="cancelled", message="排队中被取消",
                            finished_at=now_iso(), queue_position=0)
                store.write_meta(analysis_id, meta)
                self._emit("cancelled", meta)
                return meta
            meta.update(state=CANCELLING, stage="cancelling", message="正在取消…")
            store.write_meta(analysis_id, meta)
            self._emit("cancelling", meta)
            current = self._current
        if current and current["analysis_id"] == analysis_id:
            current["cancel_event"].set()
        return meta

    def confirm(self, analysis_id: str, payload: dict) -> dict:
        """写确认记录，并把摘要里的待确认数同步更新。

        不同步的话，前端确认完再去读列表，`pending_shots` 还是旧值，看起来像"点了没生效"。
        """
        record = store.write_confirmation(analysis_id, payload or {})
        try:
            analysis = store.read_analysis(analysis_id)
            meta = store.read_meta(analysis_id)
            meta["summary_brief"] = summary_mod.summarize(analysis)
            meta["updated_at"] = now_iso()
            store.write_meta(analysis_id, meta)
        except schema.AnalysisError:
            pass                      # 结果文件已不在：确认记录本身仍有效，不因此失败
        return record

    def digest(self, analysis_id: str) -> dict:
        """参考片摘要（给文案/分镜规划）。纯读取，不触发重算。"""
        analysis = store.read_analysis(analysis_id)
        return summary_mod.build_digest(analysis)

    def capability(self) -> dict:
        """依赖探测结果。带进程内缓存：一次要起 1–2 个子进程，不能每次点都跑。

        只有**可用**结论缓存 60 秒；不可用只缓存几秒 —— 否则一次瞬时失败（首次执行被杀毒
        软件扫盘、刚装好还没落盘）会让界面在接下来一分钟里一直显示"分析器不可用"。
        """
        key = time.time()
        cached = self._capability_cache
        if cached:
            ttl = (CAPABILITY_CACHE_SECONDS if cached[1].get("available")
                   else CAPABILITY_NEGATIVE_TTL_SECONDS)
            if key - cached[0] < ttl:
                return dict(cached[1])
        ok, value = _bounded(lambda: runner.probe_environment(self.configured()),
                             CAPABILITY_PROBE_DEADLINE_SECONDS, "jiuri-analysis-probe")
        if ok and isinstance(value, dict):
            report = value
        else:
            # 探测卡住/抛错：立刻给一个说得清原因的"不可用"，绝不把请求挂在这里。
            report = {
                "available": False,
                "reason": "分析器自检没有完成：%s" % value,
                "python": "",
                "source": "",
                "models_prepared": False,
                "python_error": str(value),
            }
        self._capability_cache = (key, report)
        return dict(report)

    def configured(self) -> runner.RunnerConfig | None:
        """只看"分析器配没配"，不起子进程。给 health 用。"""
        return self._config()

    def invalidate_config(self) -> None:
        """设置页改了视觉模型后调用：下一次探测重新组装配置与子进程环境。"""
        self._config_cache = False
        self._config_retry_at = 0.0
        self._capability_cache = None

    # ---------------- 内部 ----------------
    def _config(self) -> runner.RunnerConfig | None:
        if self._config_cache is not False:
            return self._config_cache or None
        now = time.time()
        if self._config_retry_at and now < self._config_retry_at:
            return None
        ok, value = _bounded(self._build_config, CONFIG_DEADLINE_SECONDS, "jiuri-analysis-config")
        if not ok:
            # 自检没按时完成（或抛错）：短期不再重试，接口立刻回"不可用"而不是跟着挂住。
            self._config_retry_at = now + CONFIG_RETRY_SECONDS
            return None
        self._config_cache = value  # type: ignore[assignment]
        return self._config_cache or None

    def _build_config(self) -> runner.RunnerConfig | None:
        timeout = 1800.0
        try:
            limits = (self.settings.get("limits") if self.settings else None) or {}
            timeout = float(limits.get("analysis_timeout_seconds") or 1800.0)
        except Exception:
            timeout = 1800.0
        config = runner.resolve_config(timeout=timeout)
        if config is not None and self.settings is not None:
            # 视觉模型（视频大模型）从设置页来：翻译成上游认的 REA_VLM_*，
            # 直接灌进分析器子进程。用户在界面上填的，优先级高于系统环境变量。
            try:
                extra = self.settings.vlm_env()
            except Exception:
                extra = {}
            if extra:
                merged = dict(config.env_extra or {})
                merged.update(extra)
                config.env_extra = merged
        return config

    def _emit(self, event: str, meta: dict) -> None:
        if not self._on_event:
            return
        try:
            self._on_event(event, self._public(meta))
        except Exception:
            pass

    def _queue_position(self, analysis_id: str) -> int:
        """返回分析任务在 FIFO 队列中的当前展示位置。"""
        with self._queue.mutex:
            pending = list(self._queue.queue)
        try:
            return pending.index(analysis_id) + 1
        except ValueError:
            return 0

    @staticmethod
    def _public(meta: dict) -> dict:
        """对外视图：**不含任何真实物理路径**。"""
        return {k: v for k, v in meta.items() if k not in ("analysis_dir", "work_dir")}

    def _update(self, analysis_id: str, **patch) -> dict:
        # 读-改-写必须与取消互斥。两边都走 store 的原子替换，而原子替换靠"写临时文件
        # 再 rename"：并发时先完成的一方把临时文件改名走了，后一方 rename 就失败，
        # 于是取消写不进去、`cancel_event` 没置位，分析会一路跑到底——用户点了取消但
        # 进程还在跑。`_lock` 是 RLock，`_run_one` 持锁时再进这里不会自锁。
        with self._lock:
            meta = store.read_meta(analysis_id)
            meta.update(patch)
            meta["updated_at"] = now_iso()
            store.write_meta(analysis_id, meta)
        return meta

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                analysis_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if analysis_id is None:
                break
            try:
                self._run_one(analysis_id)
            except Exception:
                # 兜底：单次分析的任何未预期异常都不能杀死 worker
                try:
                    self._update(analysis_id, state=FAILED, stage="failed",
                                 message="内部错误", finished_at=now_iso(),
                                 error={"code": errors.E_INTERNAL, "message": "内部错误",
                                        "detail": "分析 worker 异常，详见日志"})
                    self._emit("failed", store.read_meta(analysis_id))
                except Exception:
                    pass

    def _run_one(self, analysis_id: str) -> None:
        with self._lock:
            meta = store.read_meta(analysis_id)
            if meta.get("state") != QUEUED:
                return                     # 排队中被取消
            cancel_event = threading.Event()
            self._current = {"analysis_id": analysis_id, "cancel_event": cancel_event}
            self._update(analysis_id, state=RUNNING, stage="starting",
                         started_at=now_iso(), message="开始分析", progress=P_START,
                         queue_position=0)
        store.append_log(analysis_id, "=== 开始分析 ===")
        self._emit("running", store.read_meta(analysis_id))

        work_dir: Path | None = None
        try:
            meta = store.read_meta(analysis_id)
            asset = self.assets.require(meta["reference_asset_id"])
            video_path = Path(asset["path"])
            config = self._config()
            if config is None:
                raise store.StoreError("E_ANALYZER_MISSING",
                                       "本机没有可用的参考片分析器",
                                       "vendor/rea-video 缺失，或 JIURI_REA_VIDEO_ROOT 未设置")

            mode = runner.AnalysisMode.from_dict(meta.get("mode"))
            self._update(analysis_id, stage="probing", progress=P_PROBE,
                         message="读取视频信息")

            last = {"t": 0.0}

            def on_line(line: str) -> None:
                store.append_log(analysis_id, line)

            def on_progress(pct: float, message: str) -> None:
                # 上游日志可能很密：最快 0.5 秒刷一次，避免 SQLite/磁盘写爆
                now = time.time()
                if now - last["t"] < 0.5:
                    return
                last["t"] = now
                try:
                    self._update(analysis_id, stage="analyzing",
                                 progress=round(min(95.0, pct), 1), message=message)
                except Exception:
                    pass

            outcome = runner.run(config, str(video_path), mode, cancel_event=cancel_event,
                                 on_line=on_line, on_progress=on_progress)
            work_dir = outcome.work_dir
            if outcome.breakdown is None:
                raise runner.RunnerError("E_ANALYSIS_INVALID", "分析器没有产出可解析结果",
                                         outcome.stdout_tail[-800:])

            self._update(analysis_id, stage="adapting", progress=P_ADAPT,
                         message="整理为标准分析结果")
            result = adapter.adapt(outcome.breakdown, analysis_id=analysis_id,
                                   reference_asset_id=asset["asset_id"], asset=asset,
                                   mode=mode.to_dict(), elapsed_seconds=outcome.elapsed)

            # 上游产物搬进分析目录（诊断用），并把"联网下载过模型"如实记进降级
            harvested = runner.harvest(work_dir, store.raw_dir(analysis_id))
            store.append_log(analysis_id, "产物归档：%d 个文件 / %.1f MB"
                             % (harvested["files"], harvested["bytes"] / 1024 / 1024))
            unavailable = set(getattr(outcome, "unavailable_components", []))
            if getattr(outcome, "failed_downloads", []):
                unavailable.add("FACE_MODEL_UNAVAILABLE")
            codes = {item["code"] for item in result["degradations"]}
            for code in sorted(unavailable - codes):
                result["degradations"].append({
                    "code": code, "message": schema.DEGRADATION_MESSAGES[code],
                    "detail": ("、".join(getattr(outcome, "failed_downloads", []))[:200]
                               if code == "FACE_MODEL_UNAVAILABLE" else "")})
                if result["state"] == SUCCEEDED:
                    result["state"] = PARTIAL
            if outcome.downloads:
                codes = [d["code"] for d in result["degradations"]]
                if "FACE_MODEL_DOWNLOADED" not in codes:
                    result["degradations"].append({
                        "code": "FACE_MODEL_DOWNLOADED",
                        "message": schema.DEGRADATION_MESSAGES["FACE_MODEL_DOWNLOADED"],
                        "detail": "、".join(outcome.downloads)[:200]})
                    # 下载过模型 ⇒ 本次是联网运行的，状态不该说"完全成功"
                    if result["state"] == SUCCEEDED:
                        result["state"] = PARTIAL

            store.write_analysis(analysis_id, result)
            brief = summary_mod.summarize(result)
            state = result["state"] if result["state"] in (SUCCEEDED, PARTIAL) else FAILED
            meta = self._update(
                analysis_id, state=state, stage="done", progress=P_DONE,
                message=("分析完成" if state == SUCCEEDED else
                         "分析完成，但有降级或待确认项"),
                finished_at=now_iso(), summary_brief=brief,
                degradations=result["degradations"],
                elapsed_seconds=outcome.elapsed,
                raw_archived=harvested["files"])
            store.append_log(analysis_id, "=== 完成：%s ===" % state)
            self._emit(state, meta)

        except runner._Cancelled:
            self._update(analysis_id, state=CANCELLED, stage="cancelled",
                         message="分析已取消", finished_at=now_iso(),
                         error={"code": errors.E_CANCELLED, "message": "分析已取消", "detail": ""})
            store.append_log(analysis_id, "=== 已取消 ===")
            self._emit("cancelled", store.read_meta(analysis_id))
        except runner.RunnerError as exc:
            self._fail(analysis_id, exc.code, exc.message, exc.detail)
        except store.StoreError as exc:
            self._fail(analysis_id, exc.code, exc.message, exc.detail)
        except Exception as exc:  # 未预期：仍要留下可读失败，不留半个"成功"
            self._fail(analysis_id, errors.E_INTERNAL, "分析失败",
                       "%s: %s" % (type(exc).__name__, exc))
        finally:
            runner.cleanup(work_dir)
            with self._lock:
                self._current = None

    def _fail(self, analysis_id: str, code: str, message: str, detail: str = "") -> None:
        store.append_log(analysis_id, "!!! %s %s" % (code, message))
        meta = self._update(analysis_id, state=FAILED, stage="failed", message=message,
                            finished_at=now_iso(),
                            error={"code": code, "message": message,
                                   "detail": (detail or "")[:4000]})
        self._emit("failed", meta)
