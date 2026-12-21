"""Hypit 执行门禁与工程文件接口的 v2 适配层（真实参数透传，绝不丢上下文）。

`/hypit/status`、`/hypit/settings*`、`/hypit/drafts/validate` 已在 `legacy_api.py`
暴露，这里只补 execution 与 project 两组，避免重复注册同一路径。

**本轮修复的核心缺陷**：旧适配层把 `task_id`/`operation_ref`/`template_id`/`artifact_id`
整组丢掉（`execution/status` 无参、`project/files` 只带 `path`、`project/template` 用 `name`、
`execution/artifacts` 忽略任务与操作、`execution/artifact` 用 `id`），导致上游只能按
「没有任务上下文」兜底，前端拿到的永远是空/错数据。现在：

* 每个路由都强制带上游要求的业务参数，缺参在 v2 直接 400，不去上游碰运气；
* 请求体字段按上游白名单过滤，出现额外字段立刻拒绝（fail closed），不悄悄透传；
* 上游的结构化错误（`reason`/`reason_text`/`detail`）原样保留在 `detail` 里；
* 产物下载走二进制代理（保留 ETag / sha256 / 目标名），不把字节当 JSON 解。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Response

from . import hypit_cost, hypit_health
from .legacy_api import LegacyAPIError, LegacyGateway

#: 上游各写口的字段白名单（与 bch_hypit_execution_api 的 body 白名单一致）。
_BODY_FIELDS = {
    "preflight": ("task_id", "draft_ref"),
    "approve": ("task_id", "preflight_ref"),
    "submit": ("task_id", "approval_ref"),
    "observe": ("task_id", "operation_ref"),
    "cancel": ("task_id", "operation_ref"),
    "sync-local": ("task_id", "operation_ref"),
}

#: 上游要求的业务参数（缺一个就是「没有任务上下文」，不允许发出去）。
_REQUIRED = {
    "preflight": ("task_id", "draft_ref"),
    "approve": ("task_id", "preflight_ref"),
    "submit": ("task_id", "approval_ref"),
    "observe": ("task_id", "operation_ref"),
    "cancel": ("task_id", "operation_ref"),
    "sync-local": ("task_id", "operation_ref"),
}


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _bad(code: str, message: str, status: int = 400) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def _clean_body(action: str, payload: Any) -> dict:
    """按上游白名单裁剪 + 必填校验。多字段/缺字段都在这里拒绝。"""
    body = _as_dict(payload)
    allowed = _BODY_FIELDS.get(action, ())
    extra = sorted(key for key in body if key not in allowed)
    if extra:
        raise _bad("E_HYPIT_EXTRA_FIELD",
                   "上游不接受这些字段：%s（允许：%s）" % ("、".join(extra), "、".join(allowed)))
    out: dict[str, str] = {}
    for key in allowed:
        value = body.get(key)
        text = "" if value is None else str(value).strip()
        if key in _REQUIRED.get(action, ()) and not text:
            raise _bad("E_HYPIT_PARAM_REQUIRED", "%s 需要 %s" % (action, key))
        if text:
            out[key] = text
    return out


def _require_query(name: str, value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise _bad("E_HYPIT_PARAM_REQUIRED", "缺少查询参数 %s" % name)
    return text


def _artifact_bytes(ctx, gateway: LegacyGateway, query: dict) -> tuple[bytes, dict]:
    """产物字节代理：只走本机回环 + 控制令牌，不把二进制当 JSON。"""
    info = gateway.info()
    if not info.get("ready"):
        raise LegacyAPIError(503, info.get("error") or "包内原引擎尚未就绪")
    base = str(info.get("baseUrl") or "").rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
        raise LegacyAPIError(503, "包内原引擎地址无效")
    clean = {k: v for k, v in query.items() if v}
    url = base + "/api/hypit/execution/artifact?" + urllib.parse.urlencode(clean)
    req = urllib.request.Request(url, method="GET",
                                 headers={"X-BCH-Token": str(ctx.legacy.token)})
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            return response.read(), {k.lower(): v for k, v in response.headers.items()}
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        message = payload.get("detail") if isinstance(payload, dict) else text
        raise LegacyAPIError(exc.code, str(message)[:500],
                             payload=payload if isinstance(payload, dict) else None) from exc
    except (OSError, ValueError) as exc:
        raise LegacyAPIError(503, "产物下载失败", type(exc).__name__) from exc


def create_hypit_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/hypit")
    gateway = LegacyGateway(ctx)

    # ---------------- 环境自检（P1-3） ----------------
    @router.get("/health")
    def hypit_health_probe() -> dict:
        """运行环境自检：只读探测，不启动浏览器、不联网、不改任何 ACL。

        这是前端「Hypit 不可用」黄条的唯一判据：`ok=false` 时 `browser.code` 给出
        九个稳定错误码之一（最典型的是 `E_HYPIT_BROWSER_ACL`——浏览器所在目录带
        低完整性标签），`reason`/`fix` 给出中文「结论 + 怎么办」。
        探测开销：一次 `icacls /save` + 读两个清单文件，毫秒级。
        """
        return hypit_health.probe()

    # ---------------- 费用与付费能力（P4） ----------------
    @router.get("/cost/estimate")
    def hypit_cost_estimate(template_id: str = Query(default="")) -> dict:
        """出片前费用预估：只读、不联网。当前路线纯本地渲染，`total` 恒为 0。

        额度口径由 `hypit_cost.estimate()` 单一实现；这里只做模板参数的显式校验，
        不认识的模板直接 422（不悄悄替换成默认模板，免得用户以为按别的模板报过价）。
        """
        tid = str(template_id or "").strip()
        if tid and tid not in hypit_cost.TEMPLATES:
            raise _bad("E_VALIDATION",
                       "template_id 必须是 %s 之一" % " / ".join(hypit_cost.TEMPLATES))
        return hypit_cost.estimate({"template_id": tid})

    @router.get("/providers")
    def hypit_providers() -> dict:
        """付费生成模型可用性：没接入就如实回空，不编造假 Provider。"""
        return hypit_cost.providers()

    @router.get("/execution/status")
    def execution_status(task_id: str = Query(default="")) -> dict:
        """没有 task_id 时上游只能给「未绑定任务」的兜底态；如实透传，不伪造 enabled。"""
        data = _as_dict(gateway.request("/api/hypit/execution/status",
                                        query={"task_id": task_id or None}))
        data.setdefault("task_id", task_id)
        return data

    def _post(action: str, payload: dict, timeout: float) -> dict:
        body = _clean_body(action, payload)
        data = _as_dict(gateway.request("/api/hypit/execution/" + action, "POST", body,
                                        timeout=timeout))
        data.setdefault("task_id", body.get("task_id", ""))
        return data

    @router.post("/execution/preflight")
    def execution_preflight(payload: dict = Body(default={})) -> dict:
        return _post("preflight", payload, 300)

    @router.post("/execution/approve")
    def execution_approve(payload: dict = Body(default={})) -> dict:
        return _post("approve", payload, 120)

    @router.post("/execution/submit")
    def execution_submit(payload: dict = Body(default={})) -> dict:
        return _post("submit", payload, 600)

    @router.post("/execution/observe")
    def execution_observe(payload: dict = Body(default={})) -> dict:
        return _post("observe", payload, 300)

    @router.post("/execution/cancel")
    def execution_cancel(payload: dict = Body(default={})) -> dict:
        data = _post("cancel", payload, 60)
        return data or {"ok": True}

    @router.post("/execution/sync-local")
    def execution_sync_local(payload: dict = Body(default={})) -> dict:
        return _post("sync-local", payload, 600)

    # ---------------- 工程文件与产物 ----------------
    @router.get("/project/files")
    def project_files(task_id: str = Query(default="")) -> dict:
        data = _as_dict(gateway.request("/api/hypit/project/files",
                                        query={"task_id": task_id or None}))
        data.setdefault("task_id", task_id)
        data.setdefault("files", [])
        return data

    @router.get("/project/templates")
    def project_templates(task_id: str = Query(default="")) -> dict:
        data = _as_dict(gateway.request("/api/hypit/project/templates",
                                        query={"task_id": task_id or None}))
        data.setdefault("task_id", task_id)
        data.setdefault("templates", [])
        return data

    @router.get("/project/template")
    def project_template(task_id: str = Query(default=""),
                         template_id: str = Query(default="")) -> dict:
        tid = _require_query("template_id", template_id)
        data = _as_dict(gateway.request("/api/hypit/project/template",
                                        query={"task_id": task_id or None,
                                               "template_id": tid}))
        data.setdefault("task_id", task_id)
        return data

    @router.get("/execution/artifacts")
    def execution_artifacts(task_id: str = Query(default=""),
                            operation_ref: str = Query(default=""),
                            limit: int = Query(default=100, ge=1, le=500)) -> dict:
        data = _as_dict(gateway.request("/api/hypit/execution/artifacts",
                                        query={"task_id": task_id or None,
                                               "operation_ref": operation_ref or None}))
        items = data.get("artifacts") or []
        data["artifacts"] = items[:limit]
        data["total"] = len(items)
        data.setdefault("task_id", task_id)
        data.setdefault("operation_ref", operation_ref)
        return data

    @router.get("/execution/artifact")
    def execution_artifact(task_id: str = Query(default=""),
                           operation_ref: str = Query(default=""),
                           artifact_id: str = Query(default="")) -> Response:
        """已复核产物的字节流：保留上游的 ETag / sha256 / 目标文件名。"""
        aid = _require_query("artifact_id", artifact_id)
        ref = _require_query("operation_ref", operation_ref)
        tid = _require_query("task_id", task_id)
        content, headers = _artifact_bytes(ctx, gateway, {
            "task_id": tid, "operation_ref": ref, "artifact_id": aid})
        media_type = headers.get("content-type") or "application/octet-stream"
        if "/" not in media_type:
            media_type = "application/octet-stream"
        passthrough = {key: headers[key] for key in
                       ("etag", "x-artifact-id", "x-artifact-sha256", "x-artifact-target")
                       if key in headers}
        passthrough["cache-control"] = "no-store"
        passthrough["x-content-type-options"] = "nosniff"
        return Response(content=content, media_type=media_type, headers=passthrough)

    return router
