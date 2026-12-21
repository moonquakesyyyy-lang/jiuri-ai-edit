"""Agent 规划、方案库与 Agent 任务的 v2 适配层。

规划/执行三个入口已在 `legacy_api.py` 暴露，这里补齐方案库与任务动作，
使前端不再需要 iframe 才能操作 Agent。

v2.2.2（P0-3）：入口 → 角色 → 已保存档案 的**单一读取点**在这里落地，并且只读
原引擎 `/api/settings/ai` 里已保存的 `profiles` / `roles`（就是 `语音参数.json`），
不新增任何平行状态机：

    计划 POST /agent/plan        → role=storyboard
    执行 POST /agent/execute     → role=storyboard（复用同一份分镜档案）
    任务 GET  /agent/tasks/{id}  → role=storyboard（只读快照，不发模型调用）
    对话 POST /ai/chat           → role=chat

`GET /agent/runtime/entries` 把这张表连实际解析出的 profile/model/endpoint(脱敏)
一起回给前端与验收证据；`GET /agent/runtime/capabilities` 分开报 chat / json / tools
（True/False/null=未测）。探测会产生额外计费调用，必须 `?probe=true` 显式开启。

`generated_by` 的标注纪律：只有真由模型产出才标 `"model"`；本地规则/静态模板标
`"fallback"`；旧方案没有来源事件时标 `"unknown"`——绝不把模板伪装成模型产物。
"""
from __future__ import annotations

import re
import time
import urllib.parse
from typing import Any

from fastapi import APIRouter, Body, Query

from .legacy_api import LegacyAPIError, LegacyGateway

# 入口 → 角色。与 legacy/app/src/bch_agent_runtime.py 的 ENTRY_ROLES 同一口径。
ENTRY_ROLES = {
    "plan": "storyboard",
    "execute": "storyboard",
    "task": "storyboard",
    "replan": "storyboard",
    "chat": "chat",
}

ENTRY_PATHS = {
    "plan": "POST /api/v1/agent/plan",
    "execute": "POST /api/v1/agent/execute",
    "task": "GET /api/v1/agent/tasks/{task_id}",
    "replan": "POST /api/v1/agent/plans/{plan_id}/replan-scene",
    "chat": "POST /api/v1/ai/chat",
}

ENTRY_HINTS = {
    "plan": "分镜规划：文案 + 分镜两次模型调用，产出非空分镜表",
    "execute": "成片执行：按已保存方案跑 TTS/渲染，不再规划新的分镜",
    "task": "任务状态：只读任务账本快照，不调用模型",
    "replan": "拒镜重排：只重算被拒的那一镜",
    "chat": "对话/连通测试：普通聊天，不要求 JSON",
}

# 这个入口本身会不会发模型调用。`execute` 复用 storyboard 角色已产出的方案，
# 但它自己不再规划分镜（bch_agent.run_execute_job:4055）；写 True 会把「复用」
# 说成「重新调用」，验收就成了假的。
ENTRY_USES_MODEL = {"plan": True, "execute": False, "task": False,
                    "replan": True, "chat": True}

ENTRY_ROLE_NOTES = {
    "plan": "分镜由 storyboard 角色产出（文案 copy / 标题 titles 另行解析，bch_agent.py:2768-2770）",
    "execute": "执行阶段不调模型做分镜；分镜来自 storyboard 角色的已保存方案，"
               "剪辑参数另走 hunjian 角色（bch_agent.py:3431）",
    "task": "任务快照只读；是否用过模型看任务自己的 request.planner_profile",
    "replan": "单镜重排读 storyboard 角色（bch_agent.py:4337）",
    "chat": "普通聊天/连通测试读 chat 角色（web_server.py:1108）",
}

CAP_KEYS = ("chat", "json", "tools")
_SECRET_PARAM_HINTS = ("key", "token", "sig", "signature", "secret", "password", "auth")


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def mask_endpoint(url) -> str:
    """端点脱敏：去 userinfo、抹掉疑似密钥的 query 值（探测契约 §3 同一口径）。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return re.sub(r"([?&][^=]*=)[^&]*", r"\1***", raw)
    host = parts.hostname or ""
    if ":" in host:
        host = "[%s]" % host
    netloc = host + (":%d" % parts.port if parts.port else "")
    kept = [(k, "***" if any(h in k.lower() for h in _SECRET_PARAM_HINTS) else v)
            for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)]
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path,
                                    urllib.parse.urlencode(kept, safe="*"), ""))


def _blank_capabilities() -> dict:
    """三项能力：null = 未测（不是 false，避免把未测当不支持）。"""
    return {"chat": None, "json": None, "tools": None, "probed": False}


def entry_binding(raw_settings: dict, entry: str) -> dict:
    """从一个已保存的设置快照里解析某入口实际读的角色/档案（纯函数、不联网）。

    只读 `roles[role]` → `profiles[name]`；找不到就说找不到，不猜、不回落到别的角色。
    """
    role = ENTRY_ROLES.get(entry, "storyboard")
    roles = _as_dict(raw_settings.get("roles"))
    profiles = raw_settings.get("profiles")
    name = str(roles.get(role) or "")
    saved = next((p for p in (profiles or []) if isinstance(p, dict)
                  and str(p.get("name") or "") == name), None) if name else None
    out = {"entry": entry, "role": role, "path": ENTRY_PATHS.get(entry, ""),
           "hint": ENTRY_HINTS.get(entry, ""),
           "uses_model": bool(ENTRY_USES_MODEL.get(entry, False)),
           "role_note": ENTRY_ROLE_NOTES.get(entry, ""),
           "profile": name, "model": "",
           "provider": "", "endpoint": "", "needs_key": True, "has_key": False,
           "resolved": False, "source": "legacy saved profiles", "code": "", "message": ""}
    if saved is None:
        if not name:
            out.update(code="E_PROFILE",
                       message="角色「%s」还没有映射到任何已保存档案" % role)
        else:
            out.update(code="E_PROFILE",
                       message="角色「%s」指向的档案「%s」已不存在" % (role, name))
        return out
    base = str(saved.get("base_url") or "").rstrip("/")
    path = str(saved.get("api_path") or "/chat/completions")
    if path and not path.startswith("/"):
        path = "/" + path
    out.update(model=str(saved.get("model") or ""), provider=str(saved.get("provider") or ""),
               endpoint=mask_endpoint(base + path) if base else "",
               needs_key=bool(saved.get("needs_key", True)),
               has_key=bool(saved.get("has_key")),
               resolved=bool(saved.get("model")))
    if not out["resolved"]:
        out.update(code="E_PROFILE", message="档案「%s」没有填模型名" % name)
    elif out["needs_key"] and not out["has_key"]:
        out.update(code="E_NO_KEY", message="档案「%s」还没填 API Key" % name)
    return out


def _plan_provenance(plan: dict) -> dict:
    """从方案自己的事件链里读「这份分镜是谁产的」。

    来源只有一处：`plan_created` 事件的 `runtime` 字段
    （bch_agent.py:3219 写入，值形如 `openai-agents 0.22.3` / `chat_json`）。
    读不到就标 unknown —— 旧方案没有这条事件，不能凭空说是模型产的。
    """
    runtime = ""
    for ev in plan.get("events") or []:
        if isinstance(ev, dict) and ev.get("kind") == "plan_created":
            runtime = str(_as_dict(ev.get("data")).get("runtime") or "")
    if runtime.startswith("openai-agents"):
        generated_by, mode = "model", "json_schema"
    elif runtime in ("chat_json", "chat"):
        generated_by, mode = "model", "prompt_json"
    elif runtime:
        generated_by, mode = "unknown", runtime
    else:
        generated_by, mode = "unknown", ""
    return {"generated_by": generated_by, "planner_runtime": runtime, "plan_mode": mode}


def _task_provenance(task: dict) -> dict:
    """从任务快照里读「这次执行是谁在规划」。

    `execution.mode` 是原引擎写进事件链的执行模式（local_rules / deepagents），
    缺省 unreported；`request.planner_profile` 是显式选的规划档案名。
    """
    request = _as_dict(task.get("request"))
    execution = _as_dict(task.get("execution"))
    mode = str(execution.get("mode") or "unreported")
    profile = str(request.get("planner_profile") or "")
    if mode == "deepagents":
        generated_by = "model"
    elif mode == "local_rules":
        generated_by = "fallback"
    else:
        generated_by = "unknown"
    return {"generated_by": generated_by, "planner_runtime": mode,
            "planner_profile": profile,
            "reason": str(execution.get("reason") or "")}


def role_map(saved_settings: dict | None = None, error: dict | None = None) -> dict:
    """一次读档后的紧凑映射：{入口: {role, profile 名, model, uses_model}}。

    直接塞进任何返回体即可回答「这个入口读哪个角色、最终落到哪条已保存档案」，
    调用方不需要再问一次角色表。形状恒定：读不到档案时也返回同样的键，
    只是 `profile` 为空、`code/message` 说明原因（前端不必写两套分支）。"""
    err = error or {}
    out = {}
    for name in ENTRY_ROLES:
        binding = entry_binding(saved_settings or {}, name)
        if err:
            binding = {**binding, "code": err.get("code") or binding["code"],
                       "message": err.get("message") or binding["message"]}
        out[name] = {"role": binding["role"], "profile": binding["profile"],
                     "model": binding["model"], "uses_model": binding["uses_model"],
                     "code": binding["code"], "message": binding["message"]}
    return out


def read_saved_settings(gateway) -> tuple[dict, dict]:
    """读一次已保存的模型设置（唯一读取点）。返回 (raw, error)。

    `legacy_api.py` 里注册更早的路由也可以直接调用它（函数内局部 import 即可）。"""
    try:
        return _as_dict(gateway.request("/api/settings/ai")), {}
    except LegacyAPIError as exc:
        return {}, {"code": "E_ENGINE_SESSION" if exc.status == 401 else "E_ENGINE",
                    "message": exc.message}


def annotate_plan_entry(payload, gateway, entry: str = "plan",
                        saved: dict | None = None, error: dict | None = None) -> dict:
    """给「计划/执行」这类**刚受理、还没有模型产物**的响应补入口契约。

    `/api/agent/plan` 与 `/api/agent/execute` 返回的是 `{"job_id": ...}`：
    此刻模型可能还没跑完，所以 `generated_by` 只能是 `"pending"`（不猜）。
    真正的来源要等方案落盘后从 `plan_created` 事件读（见 annotate_plan）。

    `saved`/`error` 可由调用方预先读好传入：`legacy_api` 的 `/agent/plan` 比本模块的
    同名路由先注册，它先读设置、再发真实请求、最后标注，这样「最后一次上游调用」
    仍然是用户要的那次动作，不会被一次附带读设置顶掉。
    """
    out = dict(payload) if isinstance(payload, dict) else {"result": payload}
    if saved is None:
        saved, err = read_saved_settings(gateway)
        error = error or err or None
    error = error or {}
    out["role_map"] = role_map(saved, error or None)
    if saved:
        out["entry"] = {**entry_binding(saved, entry), "profile_source": "saved-now"}
    else:
        out["entry"] = {"entry": entry, "role": ENTRY_ROLES.get(entry, "storyboard"),
                        "path": ENTRY_PATHS.get(entry, ""),
                        "hint": ENTRY_HINTS.get(entry, ""),
                        "uses_model": bool(ENTRY_USES_MODEL.get(entry, False)),
                        "role_note": ENTRY_ROLE_NOTES.get(entry, ""), "profile": "",
                        "source": "unavailable",
                        "code": err.get("code", "E_ENGINE"),
                        "message": err.get("message", "读不到已保存的模型设置")}
    out["generated_by"] = "pending"
    return out


def annotate_plan(plan: dict, saved_settings: dict | None = None,
                  error: dict | None = None) -> dict:
    """给方案快照补上「哪个入口、哪个角色/档案、这份分镜谁产的」。

    纯函数、只读入参：不联网、不写盘、不改平面方案字段（只加键）。
    `legacy_api.py` 里注册更早的 `/agent/plans/{id}` 也可以直接复用：
        from .legacy_agent import annotate_plan   # 函数内局部 import，避免循环依赖
        return annotate_plan(raw["plan"], saved)
    """
    if not isinstance(plan, dict):
        return plan
    out = dict(plan)
    saved = saved_settings or {}
    err = error or {}
    out["role_map"] = role_map(saved, err or None)
    if saved:
        out["entry"] = {**entry_binding(saved, "plan"), "profile_source": "saved-now"}
    else:
        out["entry"] = {"entry": "plan", "role": ENTRY_ROLES["plan"],
                        "path": ENTRY_PATHS["plan"], "hint": ENTRY_HINTS["plan"],
                        "profile": "", "source": "unavailable",
                        "code": err.get("code", "E_ENGINE"),
                        "message": err.get("message", "读不到已保存的模型设置")}
    prov = _plan_provenance(plan)
    out["provenance"] = prov
    out["generated_by"] = prov["generated_by"]
    return out


def annotate_task(task: dict, saved_settings: dict | None = None) -> dict:
    """给任务快照补上「任务入口取的是谁」与「谁在规划」。

    任务入口**不读当前档案**：这次任务实际用的是它自己请求里记下的规划档案
    （`request.planner_profile`）。读现在的存档只能说明「今天谁挂着这个角色」，
    说明不了这个任务当时是谁跑的 —— 证据要取任务自己的字段。
    传入 `saved_settings` 时额外附一份 `role_map`，方便前端一次拿到入口→角色→档案名。
    """
    if not isinstance(task, dict):
        return task
    out = dict(task)
    prov = _task_provenance(task)
    out["entry"] = {"entry": "task", "role": ENTRY_ROLES["task"],
                    "path": ENTRY_PATHS["task"], "hint": ENTRY_HINTS["task"],
                    "uses_model": bool(ENTRY_USES_MODEL["task"]),
                    "role_note": ENTRY_ROLE_NOTES["task"],
                    "profile": prov["planner_profile"], "source": "task.request",
                    "code": "" if prov["planner_profile"] else "E_NO_PLANNER_PROFILE",
                    "message": "" if prov["planner_profile"]
                    else "该任务没有用模型规划（本地规则），因此没有规划档案"}
    if saved_settings:
        out["role_map"] = role_map(saved_settings)
    out["provenance"] = prov
    out["generated_by"] = prov["generated_by"]
    return out


def create_agent_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    gateway = LegacyGateway(ctx)

    def _saved_settings() -> tuple[dict, dict]:
        """读一次已保存的模型设置（唯一读取点）。"""
        return read_saved_settings(gateway)

    # ---------------- 方案库 ----------------
    @router.get("/agent/plans")
    def plans(limit: int = Query(default=100, ge=1, le=500)) -> dict:
        raw = gateway.request("/api/agent/plans")
        data = _as_dict(raw)
        items = data.get("plans") or []
        return {"plans": items[:limit], "total": len(items)}

    @router.get("/agent/plans/{plan_id}")
    def plan_get(plan_id: str) -> dict:
        raw = gateway.request(f"/api/agent/plans/{plan_id}")
        data = _as_dict(raw)
        plan = data.get("plan") or data
        if not isinstance(plan, dict):
            return data
        saved, err = _saved_settings()
        return annotate_plan(plan, saved, err)

    @router.put("/agent/plans/{plan_id}")
    def plan_put(plan_id: str, payload: dict = Body(default={})) -> dict:
        raw = gateway.request(f"/api/agent/plans/{plan_id}", "PUT", _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    @router.post("/agent/plans/{plan_id}/patch")
    def plan_patch(plan_id: str, payload: dict = Body(default={})) -> dict:
        raw = gateway.request(f"/api/agent/plans/{plan_id}/patch", "POST", _as_dict(payload))
        return _as_dict(raw) or {"ok": True}

    @router.post("/agent/plans/{plan_id}/review")
    def plan_review(plan_id: str, payload: dict = Body(default={})) -> dict:
        raw = gateway.request(f"/api/agent/plans/{plan_id}/review", "POST", _as_dict(payload),
                              timeout=180)
        return _as_dict(raw)

    @router.post("/agent/plans/{plan_id}/replan-scene")
    def plan_replan_scene(plan_id: str, payload: dict = Body(default={})) -> dict:
        raw = gateway.request(f"/api/agent/plans/{plan_id}/replan-scene", "POST",
                              _as_dict(payload), timeout=180)
        return _as_dict(raw)

    @router.get("/agent/plans/{plan_id}/output/{index}")
    def plan_output(plan_id: str, index: int) -> dict:
        raw = gateway.request(f"/api/agent/plans/{plan_id}/output/{index}")
        return _as_dict(raw)

    @router.get("/agent/runtime/status")
    def runtime_status() -> dict:
        return _as_dict(gateway.request("/api/agent/runtime/status"))

    # ---------------- 单一读取点：入口契约 / 能力分级 ----------------
    @router.get("/agent/runtime/entries")
    def runtime_entries() -> dict:
        """三个入口 + 对话各自读哪个角色/档案（只读已保存档案，不联网发单）。

        `role_map` 是紧凑版（入口 → role → profile 名），前端不需要再问一次角色表。"""
        saved, err = _saved_settings()
        entries = {name: entry_binding(saved, name) for name in ENTRY_ROLES}
        out = {"source": "legacy /api/settings/ai（已保存的 profiles+roles）",
               "read_at": time.time(), "entries": entries,
               "role_map": role_map(saved, err or None)}
        if err:
            out.update(code=err.get("code"), message=err.get("message"),
                       entries={name: {**entries[name], "code": err.get("code"),
                                       "message": err.get("message")} for name in entries})
        return out

    @router.get("/agent/runtime/capabilities")
    def runtime_capabilities(entry: str = Query(default="plan"),
                             probe: bool = Query(default=False)) -> dict:
        """能力分级：chat / json / tools 分开报，null = 未测。

        `probe` 默认 **false**：探测会请原引擎多发调用（**额外计费**），
        只有调用方显式传 true 才发生，并在返回体里标 `billed_calls` + 中文 `billing_note`。
        原引擎没有 /api/ai/probe 时如实报 E_PROBE_ROUTE，不假装测过。
        """
        saved, err = _saved_settings()
        binding = entry_binding(saved, entry) if saved else {
            "entry": entry, "role": ENTRY_ROLES.get(entry, "storyboard"),
            "code": err.get("code", ""), "message": err.get("message", "")}
        caps = _blank_capabilities()
        out = {"entry": binding.get("entry"), "role": binding.get("role"),
               "profile": binding.get("profile", ""), "model": binding.get("model", ""),
               "endpoint": binding.get("endpoint", ""),
               "has_key": binding.get("has_key"), "needs_key": binding.get("needs_key"),
               "capabilities": caps, "probed": False,
               "billed_calls": 0, "billing_note": "本次没有额外计费调用（probe=false）",
               "role_map": role_map(saved, err or None),
               "runtime": _safe_runtime_status(gateway),
               "code": binding.get("code", ""), "message": binding.get("message", "")}
        if not probe:
            return out
        try:
            probed = _as_dict(gateway.request(
                "/api/ai/probe", "POST",
                {"profile": binding.get("profile") or "", "prompt": "Reply only OK",
                 "probe_capabilities": True}, timeout=125))
        except LegacyAPIError as exc:
            out.update(probed=False, probe_calls=0, billed_calls=0,
                       billing_note="探测没有发出去，本次 0 次计费调用",
                       code="E_PROBE_ROUTE" if exc.status == 404 else "E_ENGINE",
                       message=("原引擎还没有提供 /api/ai/probe（能力探测口），"
                                "无法实测这项能力" if exc.status == 404 else exc.message))
            return out
        caps_raw = _as_dict(probed.get("capabilities"))
        via = "legacy /api/ai/probe → bch_ai.probe(probe_capabilities=True)"
        out["capabilities"] = {k: caps_raw.get(k) for k in CAP_KEYS} | {
            "probed": True,
            "billed_calls": len(probed.get("attempts") or []) + 2,
            "evidence": {k: {"verified": caps_raw.get(k), "via": via,
                             "detail": "对话探测 1 次" if k == "chat" else "%s 探测 1 次" % k}
                         for k in CAP_KEYS},
        }
        out["probed"] = True
        # 对话 1 次 + json/tools 各 1 次（attempts 多于 1 时按实际候选数算）
        out["probe_calls"] = out["capabilities"]["billed_calls"]
        out["billed_calls"] = out["probe_calls"]
        out["billing_note"] = "本次含 %d 次计费调用（能力探测）" % out["probe_calls"]
        out["endpoint"] = str(probed.get("request_url") or out["endpoint"])
        out["code"] = str(probed.get("code") or "")
        out["message"] = str(probed.get("message") or "")
        return out

    # ---------------- Agent 任务 ----------------
    @router.post("/agent/tasks")
    def task_create(payload: dict = Body(default={})) -> dict:
        raw = gateway.request("/api/agent/tasks", "POST", _as_dict(payload))
        return _as_dict(raw)

    @router.get("/agent/tasks")
    def task_list(limit: int = Query(default=100, ge=1, le=500)) -> dict:
        raw = gateway.request("/api/agent/tasks")
        data = _as_dict(raw)
        items = data.get("tasks") or []
        return {"tasks": items[:limit], "total": len(items)}

    @router.get("/agent/tasks/{task_id}")
    def task_get(task_id: str) -> dict:
        raw = gateway.request(f"/api/agent/tasks/{task_id}")
        data = _as_dict(raw)
        task = data.get("task") or data
        if not isinstance(task, dict):
            return data
        saved, _err = _saved_settings()
        return annotate_task(task, saved)

    def _action(task_id: str, action: str, payload: dict) -> dict:
        raw = gateway.request(f"/api/agent/tasks/{task_id}/{action}", "POST",
                              _as_dict(payload), timeout=120)
        return _as_dict(raw) or {"ok": True}

    @router.post("/agent/tasks/{task_id}/start")
    def task_start(task_id: str, payload: dict = Body(default={})) -> dict:
        return _action(task_id, "start", payload)

    @router.post("/agent/tasks/{task_id}/pause")
    def task_pause(task_id: str, payload: dict = Body(default={})) -> dict:
        return _action(task_id, "pause", payload)

    @router.post("/agent/tasks/{task_id}/resume")
    def task_resume(task_id: str, payload: dict = Body(default={})) -> dict:
        return _action(task_id, "resume", payload)

    @router.post("/agent/tasks/{task_id}/cancel")
    def task_cancel(task_id: str, payload: dict = Body(default={})) -> dict:
        return _action(task_id, "cancel", payload)

    @router.post("/agent/tasks/{task_id}/retry-failed")
    def task_retry(task_id: str, payload: dict = Body(default={})) -> dict:
        return _action(task_id, "retry-failed", payload)

    @router.post("/agent/tasks/{task_id}/resolve-unknown")
    def task_resolve(task_id: str, payload: dict = Body(default={})) -> dict:
        return _action(task_id, "resolve-unknown", payload)

    return router


def _safe_runtime_status(gateway) -> dict:
    """运行时开关/SDK 自检：拿不到就返回带原因的占位，不让整个诊断口 500。"""
    try:
        return _as_dict(gateway.request("/api/agent/runtime/status"))
    except LegacyAPIError as exc:
        return {"code": "E_ENGINE", "message": exc.message}
