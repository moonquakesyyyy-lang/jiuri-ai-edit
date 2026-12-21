"""模块工作台 / 任务 / 存储的 v2 适配层。

原版业务逻辑（`bch_web_modules`、`bch_pipelines`、JobManager、Store）全部留在包内原引擎，
这里只做**契约归一**：把 `/api/*` 的响应整理成 v2 前端可直接消费的形状，
并把上游错误映射成 v2 错误码。不复制任何算法。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, Body, Query
from fastapi.responses import StreamingResponse

from .legacy_api import LegacyAPIError, LegacyGateway


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _module_brief(raw: dict) -> dict:
    """模块摘要：列表页只需要能渲染卡片与分类的字段。"""
    groups = raw.get("groups") or []
    field_count = sum(len(_as_dict(g).get("fields") or []) for g in groups)
    return {
        "id": raw.get("id") or "",
        "name": raw.get("name") or "",
        "desc": raw.get("desc") or "",
        "cat": raw.get("cat") or "",
        "icon": raw.get("icon") or "",
        "order": raw.get("order") or 0,
        "oneof": raw.get("oneof") or "",
        "tags": raw.get("tags") or [],
        "group_count": len(groups),
        "field_count": field_count,
        "groups": groups,
    }


def _job_brief(raw: dict) -> dict:
    """任务摘要：兼容原版 brief() 的字段名，同时补 v2 侧统一命名。"""
    job = _as_dict(raw)
    status = str(job.get("status") or "")
    return {
        "id": job.get("id") or job.get("job_id") or "",
        "module_id": job.get("mid") or job.get("module_id") or "",
        "name": job.get("name") or "",
        "status": status,
        "state": status,
        "progress": job.get("progress"),
        "message": job.get("message") or "",
        "created_at": job.get("created_at") or job.get("ts") or "",
        "started_at": job.get("started_at") or "",
        "finished_at": job.get("finished_at") or "",
        "outputs": job.get("outputs") or [],
        "result": job.get("result"),
        "error": job.get("error") or "",
        "interrupted": job.get("interrupted"),
        "log_tail": job.get("log_tail") or [],
    }


def create_modules_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    gateway = LegacyGateway(ctx)

    # ---------------- 模块 ----------------
    @router.get("/modules")
    def list_modules() -> dict:
        raw = gateway.request("/api/modules")
        items = [_module_brief(_as_dict(m)) for m in (_as_dict(raw).get("modules") or [])]
        items.sort(key=lambda m: (m["order"], m["id"]))
        cats: dict[str, int] = {}
        for item in items:
            cats[item["cat"]] = cats.get(item["cat"], 0) + 1
        return {"modules": items, "total": len(items), "categories": cats}

    @router.get("/modules/{module_id}")
    def module_detail(module_id: str) -> dict:
        raw = gateway.request(f"/api/modules/{module_id}")
        return _module_brief(_as_dict(raw))

    @router.post("/modules/{module_id}/run")
    def run_module(module_id: str, payload: dict = Body(default={})) -> dict:
        body = _as_dict(payload)
        params = body.get("params")
        if params is None:
            # 允许前端直接提交扁平参数，减少一次包装
            params = {k: v for k, v in body.items() if k != "params"}
        if not isinstance(params, dict):
            raise LegacyAPIError(400, "params 必须是 JSON 对象")
        raw = gateway.request(f"/api/modules/{module_id}/run", "POST", {"params": params})
        out = _as_dict(raw)
        job_id = out.get("job_id") or out.get("id") or ""
        return {"job_id": job_id, "queued": bool(out.get("queued", True)), "module_id": module_id}

    # ---------------- 任务 ----------------
    @router.get("/legacy/jobs")
    def jobs_list(limit: int = Query(default=200, ge=1, le=1000)) -> dict:
        raw = gateway.request("/api/jobs")
        jobs = [_job_brief(j) for j in (_as_dict(raw).get("jobs") or [])]
        return {"jobs": jobs[:limit], "total": len(jobs)}

    @router.get("/legacy/jobs/{job_id}")
    def job_detail(job_id: str) -> dict:
        raw = gateway.request(f"/api/jobs/{job_id}")
        return _job_brief(_as_dict(raw))

    @router.get("/legacy/jobs/{job_id}/log")
    def job_log(job_id: str, after: int = Query(default=0, ge=0)) -> dict:
        raw = gateway.request(f"/api/jobs/{job_id}/log", query={"after": after})
        data = _as_dict(raw)
        lines = data.get("lines") or data.get("log") or []
        return {
            "job_id": job_id,
            "after": after,
            "next": data.get("next", after + len(lines)),
            "lines": lines,
            "eof": bool(data.get("eof", False)),
        }

    @router.post("/legacy/jobs/{job_id}/cancel")
    def job_cancel(job_id: str) -> dict:
        raw = gateway.request(f"/api/jobs/{job_id}/cancel", "POST", {})
        return {"ok": bool(_as_dict(raw).get("ok")), "job_id": job_id}

    @router.delete("/legacy/jobs/{job_id}")
    def job_delete(job_id: str) -> dict:
        raw = gateway.request(f"/api/jobs/{job_id}", "DELETE")
        return {"ok": bool(_as_dict(raw).get("ok", True)), "job_id": job_id}

    @router.get("/legacy/jobs/stream")
    async def jobs_stream(interval: float = Query(default=1.5, ge=0.5, le=10.0)):
        """任务进度 SSE。

        原引擎没有事件总线，这里用**服务端轮询适配**成 SSE：只在快照变化时推送，
        客户端断线重连后靠 `snapshot` 事件自愈。前端另有轮询降级路径。
        """

        async def gen():
            last = ""
            started = time.time()
            yield "event: open\ndata: {}\n\n"
            while True:
                if await _client_gone():
                    break
                try:
                    raw = await asyncio.to_thread(gateway.request, "/api/jobs")
                    jobs = [_job_brief(j) for j in (_as_dict(raw).get("jobs") or [])]
                    payload = json.dumps(
                        {"jobs": jobs, "total": len(jobs), "ts": time.time()},
                        ensure_ascii=False,
                    )
                    if payload != last:
                        last = payload
                        yield f"event: snapshot\ndata: {payload}\n\n"
                    else:
                        yield ": keep-alive\n\n"
                except LegacyAPIError as exc:
                    body = json.dumps({"message": exc.message, "status": exc.status},
                                      ensure_ascii=False)
                    yield f"event: error\ndata: {body}\n\n"
                except Exception as exc:  # noqa: BLE001 - 流内异常不能打断连接
                    body = json.dumps({"message": f"{type(exc).__name__}: {exc}"},
                                      ensure_ascii=False)
                    yield f"event: error\ndata: {body}\n\n"
                # 长连接上限 30 分钟，避免客户端消失后线程常驻
                if time.time() - started > 1800:
                    yield "event: close\ndata: {}\n\n"
                    break
                await asyncio.sleep(interval)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    # ---------------- 存储 ----------------
    @router.get("/stores")
    def stores_index() -> dict:
        raw = gateway.request("/api/stores")
        return {"stores": _as_dict(raw).get("stores") or {}}

    @router.get("/stores/{name}")
    def store_names(name: str) -> dict:
        raw = gateway.request(f"/api/stores/{name}")
        data = _as_dict(raw)
        return {"store": name, "names": data.get("names") or []}

    @router.get("/stores/{name}/{item}")
    def store_get(name: str, item: str) -> dict:
        raw = gateway.request(f"/api/stores/{name}/{item}")
        data = _as_dict(raw)
        revision = data.get("revision")
        versioned = bool(data.get("versioned", False))
        if not isinstance(revision, int):
            # 原引擎 store_get 只回 {store,name,value}，不带版本号。它的 revision 就是
            # 历史栈顶 v（store_put 比对 expected_revision 用的正是 cur[-1]["v"]），
            # 所以回读历史取栈顶即可还原同一口径，前端才能做真正的乐观并发。
            try:
                hist = _as_dict(gateway.request(f"/api/stores/{name}/{item}/history"))
                tops = [
                    row.get("v")
                    for row in (hist.get("versions") or [])
                    if isinstance(row, dict) and isinstance(row.get("v"), int)
                ]
                if tops:
                    revision = max(tops)
                    versioned = True
            except LegacyAPIError:
                # 非版本化存储没有历史端点，保持 revision=None（前端按盲写处理）
                revision = None
        return {
            "store": name,
            "name": item,
            "value": data.get("value"),
            "revision": revision,
            "versioned": versioned,
        }

    @router.put("/stores/{name}/{item}")
    def store_put(name: str, item: str, payload: dict = Body(default={})) -> dict:
        body = _as_dict(payload)
        upstream: dict[str, Any] = {"value": body.get("value") if "value" in body else body}
        if body.get("expected_revision") is not None:
            upstream["expected_revision"] = body["expected_revision"]
        try:
            raw = gateway.request(f"/api/stores/{name}/{item}", "PUT", upstream)
        except LegacyAPIError as exc:
            # 原引擎冲突以 409 + 扁平 body（conflict/current_revision/server_value）返回。
            # 按本适配层声明的契约转成 200 结构化结果，前端直接渲染冲突面板，
            # 不必再去匹配错误文案。
            conflict = exc.payload if (exc.status == 409 and isinstance(exc.payload, dict)) else None
            if not conflict or not conflict.get("conflict"):
                raise
            return {
                "ok": False,
                "versioned": True,
                "version": None,
                "conflict": True,
                "current_revision": conflict.get("current_revision"),
                "server_value": conflict.get("server_value"),
            }
        data = _as_dict(raw)
        return {
            "ok": bool(data.get("ok", True)),
            "versioned": bool(data.get("versioned", False)),
            "version": data.get("version"),
            "conflict": bool(data.get("conflict", False)),
            "current_revision": data.get("current_revision"),
            "server_value": data.get("server_value"),
        }

    @router.get("/stores/{name}/{item}/history")
    def store_history(name: str, item: str) -> dict:
        raw = gateway.request(f"/api/stores/{name}/{item}/history")
        data = _as_dict(raw)
        return {"store": name, "name": item, "versions": data.get("versions") or []}

    @router.post("/stores/{name}/{item}/restore")
    def store_restore(name: str, item: str, payload: dict = Body(default={})) -> dict:
        version = _as_dict(payload).get("version")
        raw = gateway.request(f"/api/stores/{name}/{item}/restore", "POST", {"version": version})
        data = _as_dict(raw)
        return {
            "ok": bool(data.get("ok", True)),
            "restored_version": data.get("restored_version"),
            "versions": data.get("versions") or [],
        }

    @router.delete("/stores/{name}/{item}")
    def store_delete(name: str, item: str) -> dict:
        raw = gateway.request(f"/api/stores/{name}/{item}", "DELETE")
        return {"ok": bool(_as_dict(raw).get("ok", True))}

    return router


async def _client_gone() -> bool:
    """占位钩子：Starlette 在客户端断开时取消生成器，这里保持可测试的纯函数形态。"""
    return False
