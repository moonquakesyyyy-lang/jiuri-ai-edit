# -*- coding: utf-8 -*-
"""Hypit 主力化：一键出片（复刻）任务的 v2 侧编排。

分工写清楚，避免重复实现：
- 五步门禁（validate → preflight → approve → submit → observe → sync-local）**不在 v2 复制**，
  由包内原引擎的编排端点 `POST /api/hypit/replicate/run` 后台执行，status 返回终态回执。
- v2 只做四件事：
  1. 把 `inputs.hypit` 翻译成上游请求体（2.4 的字段集，一个不多一个不少）；
  2. 跑的同时轮询 `GET /api/hypit/replicate/status`，把进度快照映射成 2.2 的
     `stage` / `progress` 事件（前端按 stage 映射文案，进度必须落在区间里）；
  3. 取消时调用 `POST /api/hypit/replicate/cancel`，再抛 `Cancelled` 让任务账本收尾；
  4. 上游失败按 2.3 表映射成稳定的 `E_HYPIT_*` 错误码。

所有 HTTP 调用集中在 `_ReplicateClient` 里，**唯一出口**：单测换成假 gateway 即可覆盖
全部分支，不需要 Node / Chrome / 真原引擎。

红线：不删门禁、不删审批记录、不改 `--no-sandbox`、不在日志里写密钥——这里只转发
业务参数（task_id / 模板 / 替换项 / 素材路径 / 输出目录），不碰任何令牌。
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

from .. import errors
from ..engine.ffmpeg import Cancelled, EngineError
from ..legacy_api import LegacyAPIError
from .base import Ctx, unique_output

#: 施工契约 2.2：stage → (最小进度, 最大进度)。事件里的 progress 必须落在区间内。
STAGE_RANGES: dict[str, tuple[float, float]] = {
    "starting": (0.0, 0.0),
    "hypit-validate": (10.0, 20.0),
    "hypit-preflight": (25.0, 35.0),
    "hypit-approve": (40.0, 40.0),
    "hypit-submit": (45.0, 55.0),
    "hypit-observe": (55.0, 90.0),
    "hypit-sync": (95.0, 95.0),
    "publishing": (96.0, 100.0),
}

#: 唯一需要收敛的 stage：legacy 编排器进校验前会报一个 `hypit-context`（5%），
#: 契约 2.2 的 8 个 stage 里没有它，但它是真实跑过的一步（见 bch_hypit_replicate.py
#: 的 `_stage(task_id, "hypit-context", 5.0, ...)`）。归到 `starting` 展示，不新增 stage。
#: 除这一条之外不再维护别名表——上游只发规范名，靠猜的映射只会让进度说谎。
_STAGE_ALIASES: dict[str, str] = {"hypit-context": "starting"}

#: 前端没有文案兜底时的中文进度说明（stage 已定，这里只补人话）。
STAGE_MESSAGES: dict[str, str] = {
    "starting": "已入队，准备 Hypit 出片",
    "hypit-validate": "Hypit 草稿校验中",
    "hypit-preflight": "Hypit 预检门禁校验中",
    "hypit-approve": "本地模式自动审批",
    "hypit-submit": "提交 Hypit Build",
    "hypit-observe": "Hypit Build 执行中",
    "hypit-sync": "Hypit 本地账本同步",
    "publishing": "导出产物到输出目录",
}

#: 上游端点（施工契约 2.4，内部服务，仅 v2 适配层调用）。
#:
#: ⚠ 已知阻塞，别以为调大超时能解决：legacy 的 `run` 是**同步**接口，要等整条 Build
#: 跑完才返回。实测走到 HTTP 层就 `httpx.ReadTimeout`——即使超时设到 900s 也等不到
#: 响应，而同期 Build 40 秒就把 mp4 产出来了；同进程直接调 `run_pipeline` 是通的，
#: 说明问题在"一次请求阻塞到底"这个形态本身。所以下面 `RUN_TIMEOUT_SECONDS` 拉到
#: 1800s 仍然只是"尽量等"，不是解法。要真对外可用，得把 legacy 侧改成
#: 「提交即返回 + 轮询 status」，v2 这边跟着改成先拿回执、再轮询到终态。
RUN_PATH = "/api/hypit/replicate/run"
STATUS_PATH = "/api/hypit/replicate/status"
CANCEL_PATH = "/api/hypit/replicate/cancel"
EXECUTION_STATUS_PATH = "/api/hypit/execution/status"

RUN_TIMEOUT_SECONDS = 1800.0
STATUS_TIMEOUT_SECONDS = 10.0
CANCEL_TIMEOUT_SECONDS = 30.0
#: 轮询进度间隔。测试用 `poll_seconds` 参数压到毫秒级，不影响生产节奏。
POLL_SECONDS = 1.5

#: 上游错误码/文案里的关键字 → 2.3 表的稳定错误码。顺序敏感：先具体后宽泛。
_CODE_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("CONTEXT",), errors.E_HYPIT_CONTEXT),
    (("BROWSER", "ACL"), errors.E_HYPIT_BROWSER_ACL),
    (("DRAFT", "VALIDATE"), errors.E_HYPIT_DRAFT_INVALID),
    (("PREFLIGHT", "APPROVAL"), errors.E_HYPIT_PREFLIGHT),
    (("LOCAL_ONLY", "EXECUTION_DISABLED", "EXECUTION_MODE", "DISABLED"), errors.E_HYPIT_DISABLED),
    (("SUBMIT",), errors.E_HYPIT_SUBMIT),
    (("OBSERVE", "OPERATION", "TIMEOUT"), errors.E_HYPIT_OBSERVE),
    (("SYNC", "LEDGER"), errors.E_HYPIT_SYNC),
    (("ARTIFACT", "EXPORT"), errors.E_HYPIT_ARTIFACT),
    (("RUNTIME", "TOOLCHAIN", "COORDINATOR"), errors.E_HYPIT_RUNTIME_MISSING),
)

#: 每个调用路径的兜底错误码（上游没给可识别码时用）。
STAGE_ERROR_CODES: dict[str, str] = {
    "hypit-validate": errors.E_HYPIT_DRAFT_INVALID,
    "hypit-preflight": errors.E_HYPIT_PREFLIGHT,
    "hypit-approve": errors.E_HYPIT_PREFLIGHT,
    "hypit-submit": errors.E_HYPIT_SUBMIT,
    "hypit-observe": errors.E_HYPIT_OBSERVE,
    "hypit-sync": errors.E_HYPIT_SYNC,
    "publishing": errors.E_HYPIT_ARTIFACT,
}

#: 配置级门禁 reason（原引擎 bch_hypit_execution_api.py 的 REASON_* 常量）。
_GATE_ALLOWED_REASONS = ("task_required", "configured", "preflight_ready")
_GATE_DISABLED_REASONS = ("execution_disabled", "execution_mode_unsupported",
                          "unconfigured", "local_only")
_GATE_RUNTIME_REASONS = ("execution_runtime_unset", "execution_runtime_invalid",
                         "toolchain_unavailable", "registry_unavailable",
                         "preflight_unavailable", "coordinator_failed",
                         "coordinator_contract_mismatch")

#: 单次 `run` 调用失败但上游没给可识别码时归到哪一类：它覆盖 submit+observe 全程，
#: 拿不到更细粒度证据就不假装知道断在哪一步。
_RUN_DEFAULT_CODE = errors.E_HYPIT_SUBMIT


class _ReplicateClient:
    """唯一 HTTP 出口。单测替换 gateway 就能覆盖全部分支。"""

    def __init__(self, gateway, task_id: str):
        self.gateway = gateway
        self.task_id = task_id

    # ---- 三个编排端点 + 一个只读门禁视图 ----
    def execution_status(self) -> dict:
        raw = self.gateway.request(EXECUTION_STATUS_PATH,
                                   timeout=STATUS_TIMEOUT_SECONDS,
                                   query={"task_id": None})
        return raw if isinstance(raw, dict) else {}

    def run(self, payload: dict, timeout: float = RUN_TIMEOUT_SECONDS) -> object:
        # 原样返回：调用方要能区分「上游给了非对象响应」这种协议故障，不在这里吞掉。
        return self.gateway.request(RUN_PATH, "POST", payload, timeout=timeout)

    def progress(self) -> dict:
        raw = self.gateway.request(STATUS_PATH, timeout=STATUS_TIMEOUT_SECONDS,
                                   query={"task_id": self.task_id})
        return raw if isinstance(raw, dict) else {}

    def operation_ref(self) -> str:
        """取消要带 `operation_ref`（上游没 ref 会 400）；从最新进度快照里取。

        取不到就返回空串——取消请求照样发，上游拒绝只记日志，不改变本地收尾。
        """
        try:
            snapshot = self.progress()
        except Exception:  # noqa: BLE001 - 拿 ref 失败不该让取消路径再炸一次
            return ""
        return str(snapshot.get("operation_ref") or "").strip()

    def cancel(self, operation_ref: str = "") -> dict:
        body: dict = {"task_id": self.task_id}
        if operation_ref:
            body["operation_ref"] = operation_ref
        raw = self.gateway.request(CANCEL_PATH, "POST", body,
                                   timeout=CANCEL_TIMEOUT_SECONDS)
        return raw if isinstance(raw, dict) else {}


# ---------------------------------------------------------------- 错误映射
def _error_text(exc: BaseException) -> str:
    """把上游错误压成一段可搜索的原文（code / message / payload 都算候选）。"""
    parts: list[str] = [str(getattr(exc, "message", "") or "")]
    payload = getattr(exc, "payload", None)
    if isinstance(payload, dict):
        for key in ("code", "error", "reason", "message", "detail", "status"):
            value = payload.get(key)
            if isinstance(value, dict):
                parts.extend(str(value.get(k) or "") for k in ("code", "reason", "message"))
            elif value is not None:
                parts.append(str(value))
        parts.append(json.dumps(payload, ensure_ascii=False, default=str)[:2000])
    elif payload is not None:
        parts.append(str(payload))
    parts.append(getattr(exc, "detail", "") or "")
    return " ".join(part for part in parts if part)


def code_from_text(text: str, fallback: str) -> str:
    """按 2.3 表把上游错误原文映射成稳定错误码；认不出来就用 fallback。"""
    upper = (text or "").upper()
    for needles, code in _CODE_HINTS:
        if any(needle in upper for needle in needles):
            return code
    return fallback


def map_legacy_error(exc: BaseException, stage: str) -> EngineError:
    """上游异常 → `EngineError`（2.3 表）。已识别的信息原样保留在 detail 里。"""
    fallback = STAGE_ERROR_CODES.get(stage, _RUN_DEFAULT_CODE)
    if isinstance(exc, EngineError):
        # 已经是稳定码的不要再包一层（例如 ctx.check_cancel 抛的 Cancelled）。
        return exc
    status = int(getattr(exc, "status", 0) or 0)
    text = _error_text(exc)
    if status == 503:
        code = errors.E_HYPIT_RUNTIME_MISSING
    elif status in (401, 403):
        code = errors.E_HYPIT_DISABLED
    else:
        code = code_from_text(text, fallback)
    message = errors.MESSAGES.get(code) or "Hypit 出片失败"
    detail = text.strip()[:4000] or f"{type(exc).__name__}"
    if status:
        detail = f"HTTP {status}｜{detail}"
    return EngineError(code, message, detail)


def _error_from_payload(payload: dict, stage: str) -> EngineError | None:
    """上游 HTTP 200 但 `ok=false`（或带 error 字段）时也要变成失败，不能当成功。"""
    if not isinstance(payload, dict):
        return None
    ok = payload.get("ok")
    error = payload.get("error")
    code_text = str(payload.get("code") or "")
    failed = ok is False or bool(error) or (code_text.upper().startswith("E_")
                                            and ok is not True)
    if failed:
        code = code_from_text(_error_text_of_payload(payload),
                              STAGE_ERROR_CODES.get(stage, _RUN_DEFAULT_CODE))
        message = errors.MESSAGES.get(code) or "Hypit 出片失败"
        return EngineError(code, message, _error_text_of_payload(payload)[:4000])
    state = str(payload.get("state") or payload.get("status") or "").lower()
    if state in ("failed", "error", "cancelled", "canceled"):
        code = STAGE_ERROR_CODES.get(stage, _RUN_DEFAULT_CODE)
        return EngineError(code, errors.MESSAGES.get(code) or "Hypit 出片失败",
                           _error_text_of_payload(payload)[:4000])
    return None


def _error_text_of_payload(payload: dict) -> str:
    bits = [str(payload.get(key) or "") for key in
            ("code", "error", "reason", "reason_text", "message", "detail", "state")]
    return " ".join(bit for bit in bits if bit)


# ---------------------------------------------------------------- 进度映射
def stage_for_progress(progress: float) -> str:
    """只给百分比没给 stage 时，按 2.2 的区间反推阶段（取能覆盖它的最低阶段）。"""
    value = max(0.0, min(100.0, float(progress)))
    chosen = "starting"
    for stage, (low, _high) in STAGE_RANGES.items():
        if value >= low:
            chosen = stage
    return chosen


def map_status_snapshot(snapshot: dict) -> tuple[str, float, str] | None:
    """进度快照 → (stage, progress, message)；认不出阶段就返回 None（不 emit 噪声）。"""
    if not isinstance(snapshot, dict):
        return None
    raw_stage = str(snapshot.get("stage") or "").strip().lower()
    stage = raw_stage if raw_stage in STAGE_RANGES else _STAGE_ALIASES.get(raw_stage, "")
    raw_progress = snapshot.get("progress")
    try:
        value = float(raw_progress)
    except (TypeError, ValueError):
        value = None
    if not stage:
        if value is None:
            return None
        stage = stage_for_progress(value)
    low, high = STAGE_RANGES[stage]
    progress = low if value is None else max(low, min(high, value))
    message = str(snapshot.get("message") or "").strip() or STAGE_MESSAGES[stage]
    return stage, float(progress), message


# ---------------------------------------------------------------- 输入翻译
def _run_timeout(settings) -> float:
    """允许 settings.limits.hypit_run_timeout_seconds 覆盖默认 30 分钟（60~7200 秒）。"""
    default = RUN_TIMEOUT_SECONDS
    if settings is None:
        return default
    try:
        limits = settings.get("limits") or {}
    except Exception:  # noqa: BLE001 - 配置对象异常不该阻断出片
        return default
    try:
        value = float(limits.get("hypit_run_timeout_seconds") or default)
    except (TypeError, ValueError):
        return default
    return max(60.0, min(7200.0, value))


def _require_gateway(ctx: Ctx, gateway):
    if gateway is not None:
        return gateway
    attached = getattr(ctx, "gateway", None)
    if attached is not None:
        return attached
    raise EngineError(
        errors.E_HYPIT_RUNTIME_MISSING,
        errors.MESSAGES[errors.E_HYPIT_RUNTIME_MISSING],
        "v2 侧没有拿到包内原引擎网关（TaskManager 未 attach_gateway）")


def _check_execution_gate(client: _ReplicateClient) -> None:
    """快速失败：开关关闭 / 非 local_only / 运行时缺失，别等 5 分钟 Build 才报。

    无 task_id 时上游必然回 `task_required`（配置级门禁已全部通过，只缺具体任务），
    这种情况必须放行——真正的任务级授权由上游 `run` 内部创建。
    """
    try:
        status = client.execution_status()
    except LegacyAPIError as exc:
        raise map_legacy_error(exc, "hypit-preflight") from exc
    except Exception as exc:  # noqa: BLE001 - 连不上原引擎就是运行时不可用
        raise EngineError(errors.E_HYPIT_RUNTIME_MISSING,
                          errors.MESSAGES[errors.E_HYPIT_RUNTIME_MISSING],
                          f"{type(exc).__name__}: {exc}") from exc
    if bool(status.get("enabled")):
        return
    reason = str(status.get("reason") or "").strip()
    if reason in _GATE_ALLOWED_REASONS:
        return
    if reason in _GATE_RUNTIME_REASONS:
        code = errors.E_HYPIT_RUNTIME_MISSING
    elif reason in _GATE_DISABLED_REASONS or not reason:
        code = errors.E_HYPIT_DISABLED
    else:
        code = code_from_text(reason, errors.E_HYPIT_DISABLED)
    raise EngineError(code, errors.MESSAGES.get(code) or "Hypit 执行门禁未通过",
                      f"reason={reason}" if reason else "")


def build_run_payload(ctx: Ctx, request: dict) -> dict:
    """施工契约 2.4 的请求体：字段集固定，`draft_bundle` 只在给了的时候出现。"""
    hypit = (request.get("inputs") or {}).get("hypit") or {}
    inputs = request.get("inputs") or {}
    asset_paths: list[str] = []
    for asset_id in inputs.get("asset_ids") or []:
        asset = ctx.assets.require(asset_id)
        asset_paths.append(str(asset["path"]))
    reference_id = inputs.get("reference_asset_id")
    reference_path = ""
    if reference_id:
        reference_path = str(ctx.assets.require(reference_id)["path"])
    payload: dict = {
        "task_id": ctx.task_id,
        "template_id": str(hypit.get("template_id") or "koubo"),
        "replace": dict(hypit.get("replace") or {}),
        "asset_paths": asset_paths,
        "reference_path": reference_path,
        "output_dir": str(request.get("output_dir") or ""),
    }
    bundle = hypit.get("draft_bundle")
    if bundle is not None:
        payload["draft_bundle"] = bundle
    return payload


# ---------------------------------------------------------------- 产物落盘
def _extract_artifact_path(result: dict) -> str:
    """上游产物路径的容错解析（优先显式字段，其次 artifact(s)）。"""
    for key in ("artifact_path", "output_path", "final_path", "path"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    artifact = result.get("artifact")
    if isinstance(artifact, str) and artifact.strip():
        return artifact.strip()
    if isinstance(artifact, dict):
        for key in ("path", "file", "output_path", "final_path"):
            value = artifact.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    artifacts = result.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts:
            if isinstance(item, dict):
                for key in ("path", "file", "output_path", "final_path"):
                    value = item.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
            elif isinstance(item, str) and item.strip():
                return item.strip()
    return ""


def _same_dir(src: Path, out_dir: Path) -> bool:
    try:
        return src.parent.resolve() == out_dir.resolve()
    except OSError:
        return False


def publish_artifact(ctx: Ctx, request: dict, result: dict) -> tuple[Path, dict]:
    """产物校验 + 必要时搬进输出目录。任何一步不成立都是 E_HYPIT_ARTIFACT。"""
    raw_path = _extract_artifact_path(result)
    if not raw_path:
        raise EngineError(errors.E_HYPIT_ARTIFACT,
                          errors.MESSAGES[errors.E_HYPIT_ARTIFACT],
                          "上游编排结果里没有产物路径，字段：" +
                          "、".join(sorted(str(key) for key in result)[:20]))
    src = Path(raw_path)
    if not src.is_file() or src.stat().st_size <= 0:
        raise EngineError(errors.E_HYPIT_ARTIFACT,
                          errors.MESSAGES[errors.E_HYPIT_ARTIFACT],
                          f"产物不存在或为空文件: {src}")
    # 防御：`Path("")` 是 cwd，空 output_dir 会把产物写进进程工作目录（validation 已
    # 强制 required，但引擎层可能被别处直接调用）。
    raw_out = str(request.get("output_dir") or "").strip()
    if not raw_out:
        raise EngineError(errors.E_HYPIT_ARTIFACT,
                          errors.MESSAGES[errors.E_HYPIT_ARTIFACT],
                          "请求缺少 output_dir，拒绝把产物写到进程工作目录")
    out_dir = Path(raw_out)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise EngineError(errors.E_OUTPUT_UNWRITABLE, "输出目录不可写",
                          f"{out_dir}: {type(exc).__name__}: {exc}") from exc
    ctx.emit("publishing", 96.0, "导出产物到输出目录")
    if _same_dir(src, out_dir):
        dst = src
    else:
        dst = unique_output(out_dir, "九日AI剪辑_Hypit", 1)
        try:
            shutil.copy2(src, dst)
        except OSError as exc:
            raise EngineError(errors.E_HYPIT_ARTIFACT,
                              errors.MESSAGES[errors.E_HYPIT_ARTIFACT],
                              f"产物导出失败: {type(exc).__name__}: {exc}") from exc
    try:
        info = ctx.runner.verify_video(str(dst), min_duration=0.2)
    except EngineError as exc:
        raise EngineError(errors.E_HYPIT_ARTIFACT,
                          errors.MESSAGES[errors.E_HYPIT_ARTIFACT],
                          f"产物校验失败: {exc.message}") from exc
    ctx.emit("publishing", 99.0, "产物校验通过")
    attrs = {
        "duration": round(float(getattr(info, "duration", 0.0) or 0.0), 3),
        "width": int(getattr(info, "width", 0) or 0),
        "height": int(getattr(info, "height", 0) or 0),
        "fps": round(float(getattr(info, "fps", 0.0) or 0.0), 3),
    }
    return dst, attrs


# ---------------------------------------------------------------- 阻塞执行 + 取消
def _cancel_quietly(ctx: Ctx, client: _ReplicateClient) -> dict:
    """取消是「请求 + 查证」，不是伪造终态：上游拒绝也不影响本地收尾。"""
    ref = client.operation_ref()
    try:
        reply = client.cancel(ref)
        ctx.log("[Hypit] 已请求上游取消构建" + (f"（operation_ref={ref[:12]}…）" if ref
                                                else "（未取到 operation_ref）"))
        return reply
    except Exception as exc:  # noqa: BLE001 - 取消链路失败不能变成新的任务失败
        ctx.log(f"[Hypit] 上游取消失败（本地照常收尾）：{type(exc).__name__}: {exc}")
        return {}


def _poll_progress(ctx: Ctx, client: _ReplicateClient) -> None:
    try:
        snapshot = client.progress()
    except Exception as exc:  # noqa: BLE001 - 进度查询失败不改变任务成败
        ctx.log(f"[Hypit] 进度查询失败（继续等待）：{type(exc).__name__}: {exc}")
        return
    mapped = map_status_snapshot(snapshot)
    if mapped is None:
        return
    stage, progress, message = mapped
    ctx.emit(stage, progress, message)


def _run_blocking(ctx: Ctx, client: _ReplicateClient, payload: dict,
                  timeout: float, poll_seconds: float) -> dict:
    """提交后轮询终态；兼容旧版阻塞 run，受理回执绝不当成产物。"""
    deadline = time.monotonic() + timeout
    box: dict = {}

    def _worker() -> None:
        try:
            box["result"] = client.run(payload, timeout=timeout)
        except BaseException as exc:  # noqa: BLE001 - 原样带回主线程再分类
            box["error"] = exc

    thread = threading.Thread(target=_worker, name=f"hypit-run-{ctx.task_id}", daemon=True)
    thread.start()
    while True:
        try:
            ctx.check_cancel()
        except Cancelled:
            _cancel_quietly(ctx, client)
            raise
        thread.join(max(0.01, float(poll_seconds)))
        if not thread.is_alive():
            break
        _poll_progress(ctx, client)
    if "error" in box:
        exc = box["error"]
        if isinstance(exc, EngineError):
            raise exc
        raise map_legacy_error(exc, "hypit-submit")
    result = box.get("result")
    if not isinstance(result, dict):
        raise EngineError(errors.E_HYPIT_OBSERVE, errors.MESSAGES[errors.E_HYPIT_OBSERVE],
                          "上游编排端点没有返回 JSON 对象")
    while True:
        failed = _error_from_payload(result, "hypit-observe")
        if failed is not None:
            raise failed
        state = str(result.get("state") or "").lower()
        if state in ("complete", "completed", "succeeded", "success"):
            receipt = result.get("receipt")
            return receipt if isinstance(receipt, dict) else result
        # 旧阻塞端点可能没有 state；交给产物发布层严格校验路径及可解码性。
        if not state:
            return result
        if state not in ("running", "queued", "starting"):
            raise EngineError(errors.E_HYPIT_OBSERVE, errors.MESSAGES[errors.E_HYPIT_OBSERVE],
                              str(result.get("message") or "上游编排状态未知，未自动重试"))
        try:
            ctx.check_cancel()
        except Cancelled:
            _cancel_quietly(ctx, client)
            raise
        if time.monotonic() >= deadline:
            raise EngineError(errors.E_HYPIT_OBSERVE, errors.MESSAGES[errors.E_HYPIT_OBSERVE],
                              "等待编排终态超时（状态未知，未自动重试）")
        time.sleep(max(0.005, float(poll_seconds)))
        try:
            result = client.progress()
        except Exception as exc:
            raise map_legacy_error(exc, "hypit-observe") from exc
        mapped = map_status_snapshot(result)
        if mapped is not None:
            ctx.emit(*mapped)


# ---------------------------------------------------------------- 入口
def run_hypit_replicate(ctx: Ctx, request: dict, settings=None, gateway=None,
                        poll_seconds: float | None = None) -> dict:
    """`hypit_replicate` 适配器：一次调用完成「参考片 + 素材 → mp4」。

    返回的 dict 与 `run_mix` / `run_replicate` 同构，必须含 `output_files: list[str]`
    与 `outputs`（任务监视器与成片预览都读这两个字段）。
    """
    client = _ReplicateClient(_require_gateway(ctx, gateway), task_id=ctx.task_id)
    interval = POLL_SECONDS if poll_seconds is None else max(0.005, float(poll_seconds))
    ctx.stage("starting", 0.0, STAGE_MESSAGES["starting"])
    _check_execution_gate(client)
    payload = build_run_payload(ctx, request)
    ctx.log(f"[Hypit] 提交编排：模板={payload['template_id']} "
            f"素材={len(payload['asset_paths'])} 参考片={'有' if payload['reference_path'] else '无'} "
            f"草稿={'自带' if 'draft_bundle' in payload else '由内置 Agent 生成'}")
    native_evidence = None
    if 'draft_bundle' not in payload:
        from .hypit_native import prepare
        payload, native_evidence = prepare(ctx, request, payload)
    result = _run_blocking(ctx, client, payload, _run_timeout(settings), interval)
    # 上游 run 已包含 sync-local，这里只补阶段事件让前端进度收口。
    ctx.emit("hypit-sync", 95.0, STAGE_MESSAGES["hypit-sync"])
    dst, attrs = publish_artifact(ctx, request, result)
    summary = {
        "engine": "hypit",
        "template_id": payload["template_id"],
        "replace_keys": sorted(payload["replace"]),
        "asset_count": len(payload["asset_paths"]),
        "draft_supplied": "draft_bundle" in payload,
        "legacy_task_id": str(result.get("task_id") or ctx.task_id),
    }
    if native_evidence is not None:
        summary['native_video'] = native_evidence
    ledger = result.get("ledger")
    if isinstance(ledger, dict):
        summary["ledger"] = {key: ledger[key] for key in ("state", "status", "cost_state",
                                                          "ledger_applied")
                             if key in ledger}
    ctx.log(f"Hypit 出片成功: {dst}")
    return {
        "output_files": [str(dst)],
        "outputs": [{
            "path": str(dst), "name": dst.name,
            "duration": attrs["duration"], "width": attrs["width"],
            "height": attrs["height"], "fps": attrs["fps"],
            "size_bytes": dst.stat().st_size,
        }],
        "summary": summary,
    }


#: 与 `run_mix` / `run_replicate` 对齐的短名，便于 `_adapters` 直接取用。
run = run_hypit_replicate
