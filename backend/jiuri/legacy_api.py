"""Authenticated v2 facade for the bundled original engine.

No original algorithms are copied here. Requests go to the supervised package-local
service, with its control credential; the browser never calls providers directly.
"""
from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import Response


class LegacyAPIError(RuntimeError):
    def __init__(self, status: int, message: str, detail: str = "",
                 payload: dict | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.detail = detail
        # 上游错误体的原始 JSON（若可解析）。原引擎的 409 冲突把结构化字段平铺在
        # body 里（conflict/current_revision/server_value），只有留住原文才能还原契约。
        self.payload = payload


def _masked(value: str) -> str:
    return (value[:3] + "..." + value[-4:]) if len(value) > 8 else ("***" if value else "")


def _provider(base: str) -> str:
    parsed = urllib.parse.urlparse(base)
    host = (parsed.hostname or "").lower()
    known = {"api.deepseek.com": "deepseek", "api.openai.com": "openai",
             "dashscope.aliyuncs.com": "dashscope", "open.bigmodel.cn": "glm",
             "api.moonshot.cn": "kimi"}
    if host in ("localhost", "127.0.0.1", "::1") and parsed.port == 11434:
        return "ollama"
    return known.get(host, "custom")


#: 对话档案的默认名与「对话：不使用」时挂的空档案名。停用后再启用要能回到正常名字，
#: 否则角色一直挂着一个叫「已停用」的档案，用户会以为关掉的功能还开着。
ACTIVE_PROFILE = "九日桌面默认"
DISABLED_PROFILE = "九日桌面默认（已停用）"

#: 允许透传给原引擎 `/api/ai/probe` 的字段（其余一律丢弃，避免把前端内部状态带过去）。
_PROBE_FIELDS = ("base_url", "api_path", "model", "api_key", "profile", "prompt",
                 "timeout_seconds", "resolve_path", "probe_capabilities")

#: 探测响应的契约骨架（docs/ai-probe-contract.md §3）。缺字段补齐，前端不因半成品实现崩。
_PROBE_SKELETON = {"ok": False, "code": "E_ENGINE", "message": "", "http_status": 0,
                   "request_url": "", "resolved_base_url": "", "content_type": "",
                   "request_id": "", "latency_ms": 0, "model": "", "profile": "",
                   "reply": "", "attempts": [],
                   "capabilities": {"chat": None, "json": None, "tools": None}}


def _probe_error(code: str, message: str, status: int = 0) -> dict:
    out = dict(_PROBE_SKELETON)
    out["capabilities"] = dict(_PROBE_SKELETON["capabilities"])
    out.update(code=code, message=message, http_status=status)
    return out


def _probe_shape(raw: dict) -> dict:
    """按契约补齐字段。`ok` 只认真正解析出回复的那一次调用。"""
    out = dict(_PROBE_SKELETON)
    caps = raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}
    out["capabilities"] = {"chat": caps.get("chat"), "json": caps.get("json"),
                           "tools": caps.get("tools")}
    for key in ("ok", "code", "message", "http_status", "request_url", "resolved_base_url",
                "content_type", "request_id", "latency_ms", "model", "profile", "reply"):
        if key in raw and raw[key] is not None:
            out[key] = raw[key]
    attempts = raw.get("attempts")
    out["attempts"] = [a for a in attempts if isinstance(a, dict)] if isinstance(attempts, list) else []
    return out


class LegacyGateway:
    def __init__(self, ctx):
        self.ctx = ctx

    @property
    def attached(self) -> bool:
        return getattr(self.ctx, "legacy", None) is not None

    def info(self) -> dict:
        sup = getattr(self.ctx, "legacy", None)
        if sup is None:
            return {"ready": False, "error": "本次启动未启用包内原引擎"}
        raw = dict(sup.info())
        ready = bool(raw.get("ready"))
        raw.update(available=ready, status="running" if ready else "idle",
                   url=raw.get("baseUrl", ""), version=raw.get("sourceVersion", ""),
                   module_count=raw.get("moduleCount", 0),
                   # The original UI needs the derived-session entry; the bare
                   # origin returns 401 to its own fetches.
                   workbench_url=raw.get("workbenchUrl", "") if ready else "",
                   session_auth=bool(raw.get("sessionAuth")))
        return raw

    def request(self, path: str, method: str = "GET", body: Any = None,
                timeout: float = 30, query: dict | None = None) -> Any:
        if not path.startswith("/api/") or ".." in path or "?" in path:
            raise LegacyAPIError(400, "原引擎请求路径无效")
        # 查询串由调用方以 dict 给出，统一编码；路径本身仍禁止自带 "?"，
        # 避免把未校验的原始串拼进上游地址。
        if query:
            clean = {k: v for k, v in query.items() if v is not None and v != ""}
            if clean:
                path = path + "?" + urllib.parse.urlencode(clean)
        # 原引擎的存储名/条目名是中文（如「混剪项目」），而 urllib 只接受 ASCII URL，
        # 非 ASCII 会抛 UnicodeEncodeError（ValueError 子类）被下面误判成「连接失败」503。
        # 这里只对含非 ASCII 的路径做百分号编码，纯 ASCII 路径原样通过，
        # 不影响调用方已经 quote 过的片段（safe 保留 % 与 +）。
        try:
            path.encode("ascii")
        except UnicodeEncodeError:
            path = urllib.parse.quote(path, safe="/?=&%+")
        info = self.info()
        if not info.get("ready"):
            raise LegacyAPIError(503, info.get("error") or "包内原引擎尚未就绪")
        base = str(info.get("baseUrl") or "").rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
            raise LegacyAPIError(503, "包内原引擎地址无效")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json",
                                              "X-BCH-Token": str(self.ctx.legacy.token)})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
                return result
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            payload: dict | None = None
            try:
                raw = json.loads(text)
                if isinstance(raw, dict):
                    payload = raw
                message = raw.get("detail") or raw.get("error") or text
                if isinstance(message, dict):
                    message = message.get("message") or json.dumps(message, ensure_ascii=False)
                elif not isinstance(message, str):
                    message = json.dumps(message, ensure_ascii=False)
            except (ValueError, AttributeError):
                message = text
            raise LegacyAPIError(exc.code, str(message)[:1000], payload=payload) from exc
        except TimeoutError as exc:
            raise LegacyAPIError(504, "等待包内原引擎响应超时（%g 秒）" % timeout,
                                 type(exc).__name__) from exc
        except (OSError, ValueError) as exc:
            raise LegacyAPIError(503, "包内原引擎连接失败", type(exc).__name__) from exc
    def image_bytes(self, job_id: str, index: int) -> tuple[bytes, str]:
        """Read a registered image output through the supervised engine's credential."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id) or index < 0:
            raise LegacyAPIError(422, "图片产物编号无效")
        info = self.info()
        if not info.get("ready"):
            raise LegacyAPIError(503, info.get("error") or "包内原引擎尚未就绪")
        base = str(info.get("baseUrl") or "").rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
            raise LegacyAPIError(503, "包内原引擎地址无效")
        path = f"/api/image/jobs/{job_id}/media/{index}"
        req = urllib.request.Request(base + path, headers={"X-BCH-Token": str(self.ctx.legacy.token)})

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
                mime_type = response.headers.get_content_type()
                if mime_type not in ("image/png", "image/jpeg"):
                    raise LegacyAPIError(502, "图片产物响应类型无效")
                content = response.read(20 * 1024 * 1024 + 1)
                if not content or len(content) > 20 * 1024 * 1024:
                    raise LegacyAPIError(502, "图片产物响应大小无效")
                return content, mime_type
        except urllib.error.HTTPError as exc:
            status = exc.code if exc.code in (401, 403, 404, 410, 422) else 502
            raise LegacyAPIError(status, "图片产物读取失败") from exc
        except TimeoutError as exc:
            raise LegacyAPIError(504, "等待图片产物响应超时") from exc
        except (OSError, ValueError) as exc:
            raise LegacyAPIError(503, "图片产物连接失败") from exc

    def model_settings(self) -> tuple[dict, dict]:
        raw = self.request("/api/settings/ai")
        profiles = raw.get("profiles") or []
        roles = raw.get("roles") or {}
        name = roles.get("storyboard") or roles.get("chat")
        profile = next((p for p in profiles if p.get("name") == name), None)
        if profile is None:
            profile = profiles[0] if profiles else {}
        return raw, profile

    def settings(self) -> dict:
        data = self.ctx.settings.public()
        if not self.attached:
            return data
        _, profile = self.model_settings()
        data["llm"] = {
            "base_url": profile.get("base_url") or "",
            "model": profile.get("model") or "",
            "api_key": "", "api_key_set": bool(profile.get("has_key")),
            "api_key_masked": profile.get("key_masked") or "",
            "timeout_seconds": self.ctx.settings.get("llm", {}).get("timeout_seconds", 60),
            "profile": profile.get("name") or "", "source": "legacy",
            "needs_key": profile.get("needs_key", True),
        }
        return data

    def local_llm(self) -> dict:
        """本地已保存的对话配置（含明文密钥），只供后端内部探测兜底使用。"""
        try:
            return dict(self.ctx.settings.get("llm", {}) or {})
        except Exception:
            return {}

    def save_model(self, incoming: dict) -> None:
        """Keep original profiles/roles and clear credentials using the old API semantics."""
        raw, selected = self.model_settings()
        name = selected.get("name") or ACTIVE_PROFILE
        profiles = []
        allowed = ("name", "provider", "base_url", "api_path", "model", "image_model",
                   "temperature", "max_tokens")
        for p in raw.get("profiles") or []:
            item = {k: p[k] for k in allowed if k in p}
            item["key"] = "***"  # old API retains existing secrets; never round-trip plaintext
            profiles.append(item)
        # 只有「显式把地址和模型都清空」才是停用；旧设置页只发 clear_api_key、
        # 不带这两个键，那是「清掉密钥、保留地址」，不能把角色整体摘掉。
        if (incoming.get("clear_api_key")
                and "base_url" in incoming and not incoming.get("base_url")
                and "model" in incoming and not incoming.get("model")):
            # 「对话：不使用」：原引擎会按角色分别找档案，只清当前这条，别的角色仍能计费。
            # 保留用户档案内容，把所有受管角色统一指到一条空密钥的停用档案。
            name = DISABLED_PROFILE
            target = next((p for p in profiles if p["name"] == name), None)
            if target is None:
                target = {"name": name, "provider": "custom", "key": ""}
                profiles.append(target)
            target.update(base_url="", model="", api_path="/chat/completions", key="")
            roles = dict(raw.get("roles") or {})
            roles = {k: name for k in (roles or ("copy", "titles", "storyboard", "chat",
                                                 "image", "analyze", "hunjian"))}
            self.request("/api/settings/ai", "PUT",
                         {"profiles": profiles, "roles": roles, "delete": [name]})
            return
        delete = []
        target = next((p for p in profiles if p["name"] == name), None)
        reenabled = False
        if (name == DISABLED_PROFILE and not incoming.get("clear_api_key")
                and (incoming.get("base_url") or incoming.get("model"))):
            # 停用后再启用：档案改回正常名字，角色也指回它，别让界面继续显示「已停用」。
            existing = next((p for p in profiles if p["name"] == ACTIVE_PROFILE), None)
            if existing is None:
                if target is None:
                    target = {"name": DISABLED_PROFILE, "provider": "custom", "key": ""}
                    profiles.append(target)
                target["name"] = ACTIVE_PROFILE
            else:
                profiles = [p for p in profiles if p["name"] != DISABLED_PROFILE]
                target = existing
                delete.append(DISABLED_PROFILE)
            name = ACTIVE_PROFILE
            reenabled = True
        if target is None:
            target = {"name": name, "provider": "custom", "key": ""}
            profiles.append(target)
        if "base_url" in incoming:
            target["base_url"] = str(incoming["base_url"] or "").rstrip("/")
            target["provider"] = _provider(target["base_url"])
            target["api_path"] = "/chat/completions"
        if "model" in incoming:
            target["model"] = str(incoming["model"] or "")
        if incoming.get("clear_api_key"):
            # An empty key alone means 'keep' in the old API. Delete/recreate the selected
            # profile in ONE atomic settings request to genuinely clear its stored key.
            delete = [name]
            target["key"] = ""
        elif incoming.get("api_key"):
            target["key"] = str(incoming["api_key"]).strip()
        roles = dict(raw.get("roles") or {})
        if not roles:
            roles = {k: name for k in ("copy", "titles", "storyboard", "chat", "image", "analyze", "hunjian")}
        elif reenabled:
            roles = {k: (name if v == DISABLED_PROFILE else v) for k, v in roles.items()}
        self.request("/api/settings/ai", "PUT", {"profiles": profiles, "roles": roles, "delete": delete})

    def save_image_model(self, incoming: dict) -> None:
        """Merge the isolated image generation profile while retaining all other AI roles."""
        raw = self.request("/api/settings/ai")
        profiles = []
        for profile in raw.get("profiles") or []:
            if str(profile.get("name") or "") == "九日图像（模型设置）":
                continue
            item = {key: profile[key] for key in (
                "name", "provider", "base_url", "api_path", "model", "image_model",
                "temperature", "max_tokens") if key in profile}
            item["key"] = "***" if profile.get("has_key") else ""
            profiles.append(item)
        for raw_profile in incoming.get("profiles") or []:
            profile = dict(raw_profile)
            profiles.append(profile)
        for profile in profiles:
            if profile.get("name") != "九日图像（模型设置）":
                continue
            profile["base_url"] = str(profile.get("base_url") or "")
            profile["api_path"] = "/chat/completions"
            profile["model"] = ""
            profile["temperature"] = 1.0
            profile["max_tokens"] = 2048
            profile["provider"] = "custom"
        roles = dict(raw.get("roles") or {})
        roles.update(incoming.get("roles") or {})
        self.request("/api/settings/ai", "PUT", {
            "profiles": profiles,
            "roles": roles,
            "delete": list(incoming.get("delete") or []),
        })

    def agent_status(self) -> dict:
        """门禁必须和原引擎实际调用一致：出方案要用到的每个角色都要有可用档案。

        原引擎 `_agent_precheck` 检查 copy/titles/storyboard，`gen_plan` 带参考片时
        用 analyze，执行剪辑参数决策用 hunjian（legacy/app/src/web_server.py、bch_agent.py）。
        只看 storyboard 会出现「门禁放行、出方案报未配置 AI Key」。
        """
        info = self.info()
        if not info.get("ready"):
            return {"ready": False, "configured": False, "reason": info.get("error") or "原引擎启动中"}
        raw, profile = self.model_settings()
        profiles = {str(p.get("name") or ""): p for p in (raw.get("profiles") or []) if isinstance(p, dict)}
        roles = raw.get("roles") or {}
        labels = raw.get("role_labels") or {}
        missing: list[dict] = []
        for key in PLAN_ROLE_KEYS:
            target = str(roles.get(key) or "")
            prof = profiles.get(target)
            usable = prof is not None and (bool(prof.get("has_key")) or prof.get("needs_key") is False)
            if not usable:
                missing.append({"role": key, "label": str(labels.get(key) or ROLE_LABELS.get(key, key)),
                                "profile": target,
                                "problem": "未指定模型" if not target else
                                           ("档案不存在" if prof is None else "档案没有密钥")})
        configured = bool(profile) and not missing
        if configured:
            reason = ""
        elif missing:
            reason = "；".join(
                "「%s」%s" % (m["label"], "还没有指定模型" if not m["profile"]
                              else "用的是「%s」档案，%s" % (m["profile"], m["problem"]))
                for m in missing) + "。请在「设置 → AI 模型」里给这些用途选一个有密钥的模型"
        else:
            reason = "还没有可用的模型档案，请在「设置 → AI 模型」里添加"
        return {"ready": True, "configured": configured, "reason": reason,
                "missing_roles": missing,
                "profile": profile.get("name", ""), "model": profile.get("model", "")}

    def chat_status(self) -> dict:
        """只看「对话」用途：原引擎 /api/ai/chat 用 role=chat 取档案（Agent 理解需求走这里）。"""
        info = self.info()
        if not info.get("ready"):
            return {"ready": False, "configured": False,
                    "reason": info.get("error") or "原引擎启动中"}
        raw, _profile = self.model_settings()
        profiles = {str(p.get("name") or ""): p for p in (raw.get("profiles") or [])
                    if isinstance(p, dict)}
        target = str((raw.get("roles") or {}).get("chat") or "")
        prof = profiles.get(target)
        if not target:
            return {"ready": True, "configured": False, "profile": "",
                    "reason": "「对话」用途还没有指定模型，请在「设置 → AI 模型」里选一个"}
        if prof is None:
            return {"ready": True, "configured": False, "profile": target,
                    "reason": "「对话」用途指向的档案「%s」不存在" % target}
        if not (bool(prof.get("has_key")) or prof.get("needs_key") is False):
            return {"ready": True, "configured": False, "profile": target,
                    "reason": "「对话」用途用的是「%s」档案，档案没有密钥" % target}
        return {"ready": True, "configured": True, "reason": "", "profile": target,
                "model": prof.get("model", "")}

    def probe_model(self, incoming: dict) -> dict:
        """把模型探测整体交给原引擎 `/api/ai/probe`（唯一供应商调用点）。

        契约：`docs/ai-probe-contract.md`。v2 侧不再保留任何「自己拼 URL 直连供应商」
        的代码——那套 urllib 手搓实现既是「测试能通 ≠ Agent 能用」的物理来源，也是
        截图里 `JSONDecodeError` 被压成异常类名、失去状态码/最终地址的原因。

        原引擎进程自带 openai SDK（`legacy/runtime/python`，openai 3.16.2），v2 进程没有，
        所以请求必须回到引擎进程内发生一次，这里是纯转发。
        """
        info = self.info()
        if not info.get("ready"):
            return _probe_error("E_ENGINE", info.get("error") or "包内原引擎尚未就绪")
        if not str(incoming.get("base_url") or "").strip() and not str(incoming.get("profile") or "").strip():
            return _probe_error("E_BAD_URL", "连通测试需要提供 API 端点或已保存的档案名")
        payload = {k: incoming[k] for k in _PROBE_FIELDS if incoming.get(k) not in (None, "")}
        try:
            timeout = float(payload.get("timeout_seconds") or 30)
        except (TypeError, ValueError):
            timeout = 30.0
        try:
            raw = self.request("/api/ai/probe", "POST", payload,
                               timeout=min(180.0, max(10.0, timeout + 15.0)))
        except LegacyAPIError as exc:
            return _probe_error("E_ENGINE", exc.message, status=exc.status)
        if not isinstance(raw, dict):
            return _probe_error("E_ENGINE", "原引擎探测接口返回了非对象响应")
        return _probe_shape(raw)

    def test_model(self, incoming: dict) -> dict:
        """兼容壳：旧调用方给扁平字段，这里只做字段收敛后交给 probe_model。

        保留这个名字是因为 `/api/v1/ai/test` 与 `models_api` 仍在用；实现已经只有一份。
        """
        return self.probe_model(incoming)


#: 出方案 / 执行方案时原引擎实际解析的文字模型角色（image 生图单独配置，不在此列）。
PLAN_ROLE_KEYS = ("copy", "titles", "storyboard", "chat", "analyze", "hunjian")
ROLE_LABELS = {"copy": "文案", "titles": "标题", "storyboard": "分镜", "chat": "对话",
               "analyze": "素材拆解", "hunjian": "剪辑参数决策", "image": "生图"}


LEGACY_INTERRUPTED = "interrupted"
LEGACY_INTERRUPTED_ERROR = "进程重启，任务中断"
LEGACY_TERMINAL_STATUSES = ("done", "error", "cancelled", LEGACY_INTERRUPTED)


def normalize_legacy_job(job):
    """终态 ``error`` 归一化为字符串，但绝不把成功的 done 说成失败。

    web_server.Job.from_record 会把上次进程遗留的 queued/running 固化成
    ``status = "interrupted"``（error 记为「进程重启，任务中断」）。它不在最早的
    前后端合同枚举里，前端按失败展示，但消费方若只认 queued/running/done/error/cancelled
    就会拿到一个未定义状态。这里只做不改语义的补全：

    * ``status`` 原样透传，不把 interrupted 改写成 error（那会丢掉「可重试/被中断」）；
    * 入参字典浅拷贝，调用方的 job 不被改动；
    * 真失败的终态（error/cancelled）与 interrupted 原因缺失时补可读说明；
    * ``done`` 是成功终态：上游没有 error（缺失/None/空白）时归一化为空字符串，
      不制造「任务未成功完成」这类假的失败说明；上游确实写了 error 时保留去空白后的原文，
      不擅自清除上游诊断；
    * 非终态与未知状态完全原样返回。

    旧实现把 done 也算进「需要失败原因」的集合，会让成功的任务在快照里长出失败文案，
    这里按终态语义分开处理，其余分支保持原行为。
    """
    if not isinstance(job, dict):
        return job
    status = str(job.get("status") or "").strip()
    key = status.lower()
    if key not in LEGACY_TERMINAL_STATUSES:
        return job
    data = dict(job)
    reason = str(data.get("error") or "").strip()
    if reason:
        data["error"] = reason
    elif key == "done":
        # 成功终态不给失败说明：没有错误就保持空串。
        data["error"] = ""
    elif key == LEGACY_INTERRUPTED:
        data["error"] = LEGACY_INTERRUPTED_ERROR
    else:
        data["error"] = "任务未成功完成"
    return data


def create_legacy_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    gateway = LegacyGateway(ctx)

    @router.get("/legacy/status")
    def legacy_status():
        return gateway.info()

    def image_job_readback(raw):
        job = normalize_legacy_job(raw)
        if not isinstance(job, dict):
            raise LegacyAPIError(502, "图片任务响应无效")
        job = dict(job)
        job_id = str(job.get("job_id") or job.get("id") or "")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id)
                or job.get("module") != "image_gen"
                or job.get("status") not in ("queued", "running", "done", "error", "cancelled", "interrupted")
                or not isinstance(job.get("outputs"), list)):
            raise LegacyAPIError(502, "图片任务响应无效")
        job["media_urls"] = [f"/api/v1/image/jobs/{urllib.parse.quote(job_id, safe='')}/media/{index}"
                             for index in range(len(job.get("outputs") or []))
                             ] if job.get("status") == "done" else []
        return job

    @router.get("/image/jobs/{job_id}")
    def image_job(job_id: str):
        raw = gateway.request("/api/image/jobs/" + urllib.parse.quote(job_id, safe=""))
        result = image_job_readback(raw)
        if (result.get("job_id") or result.get("id")) != job_id:
            raise LegacyAPIError(502, "图片任务编号不符")
        return result

    @router.get("/image/requests/{client_request_id}")
    def image_request(client_request_id: str):
        raw = gateway.request("/api/image/requests/" + urllib.parse.quote(client_request_id, safe=""))
        if not isinstance(raw, dict):
            raise LegacyAPIError(502, "图片请求响应无效")
        result = dict(raw)
        if (result.get("client_request_id") != client_request_id
                or result.get("state") not in ("known", "unknown", "missing")):
            raise LegacyAPIError(502, "图片请求响应无效")
        if result.get("state") == "known":
            result["job"] = image_job_readback(result.get("job"))
            if ((result["job"].get("job_id") or result["job"].get("id")) != result.get("job_id")
                    or result["job"].get("client_request_id") != client_request_id):
                raise LegacyAPIError(502, "图片请求与任务编号不符")
        return result

    @router.get("/image/jobs/{job_id}/media/{index}")
    def image_media(job_id: str, index: int):
        content, mime_type = gateway.image_bytes(job_id, index)
        return Response(content=content, media_type=mime_type,
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @router.get("/agent/status")
    def agent_status():
        return gateway.agent_status()

    @router.post("/ai/test")
    def ai_test(payload: dict = Body(default={})):
        return gateway.test_model(payload)

    @router.post("/agent/plan")
    def agent_plan(payload: dict = Body(default={})):
        status = gateway.agent_status()
        if not status["configured"]:
            raise LegacyAPIError(503 if not status["ready"] else 400, status["reason"])
        # 本路由比 `legacy_agent.create_agent_router` 先注册，同名路径由这里命中；
        # 所以 P0-3 的来源标注必须在这里补，否则 legacy_agent 里那套 annotate_* 被遮住。
        # 先读设置、再发真实请求、最后标注：最后一次上游调用仍是用户要的那个动作。
        # 函数内 import：legacy_agent 依赖 legacy_api，顶部导入会成环。
        from .legacy_agent import annotate_plan_entry, read_saved_settings
        saved, err = read_saved_settings(gateway)
        raw = gateway.request("/api/agent/plan", "POST", payload, timeout=60)
        return annotate_plan_entry(raw, gateway, entry="plan", saved=saved, error=err)

    @router.post("/agent/execute")
    def agent_execute(payload: dict = Body(default={})):
        from .legacy_agent import annotate_plan_entry, read_saved_settings
        saved, err = read_saved_settings(gateway)
        raw = gateway.request("/api/agent/execute", "POST", payload)
        return annotate_plan_entry(raw, gateway, entry="execute", saved=saved, error=err)

    @router.get("/agent/jobs/{job_id}")
    def agent_job(job_id: str):
        # 任务快照要能回答「这个任务当时用的是哪个档案/角色」，取任务自己的字段。
        from .legacy_agent import annotate_task, read_saved_settings
        saved, _err = read_saved_settings(gateway)
        raw = gateway.request("/api/jobs/" + urllib.parse.quote(job_id, safe=""))
        normalized = normalize_legacy_job(raw)
        if not isinstance(normalized, dict):
            return normalized
        return annotate_task(normalized, saved if saved else None)

    @router.get("/agent/plans")
    def agent_plans():
        return gateway.request("/api/agent/plans")

    @router.get("/agent/plans/{plan_id}")
    def agent_plan_get(plan_id: str):
        raw = gateway.request("/api/agent/plans/" + urllib.parse.quote(plan_id, safe=""))
        # 方案快照的「谁产的」标注同样在本路由落地（理由同 agent_plan）。
        from .legacy_agent import annotate_plan, read_saved_settings
        if not isinstance(raw, dict):
            return raw
        saved, err = read_saved_settings(gateway)
        plan = raw.get("plan") if isinstance(raw.get("plan"), dict) else raw
        annotated = annotate_plan(plan, saved if saved else None, err if not saved else None)
        if isinstance(raw.get("plan"), dict):
            return {**raw, "plan": annotated}
        return annotated

    @router.get("/hypit/status")
    def hypit_status():
        return gateway.request("/api/hypit/status")

    @router.get("/hypit/settings/status")
    def hypit_settings_status():
        return gateway.request("/api/hypit/settings/status")

    @router.put("/hypit/settings")
    def hypit_settings_put(payload: dict = Body(default={})):
        # The original provisioning API accepts business IDs and explicit flags,
        # never client-selected executables, arbitrary roots, or shell arguments.
        return gateway.request("/api/hypit/settings", "PUT", payload, timeout=120)

    @router.post("/hypit/drafts/validate")
    def hypit_validate(payload: dict = Body(default={})):
        return gateway.request("/api/hypit/drafts/validate", "POST", payload, timeout=120)

    return router
