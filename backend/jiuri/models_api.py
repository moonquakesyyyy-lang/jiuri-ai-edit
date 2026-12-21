# -*- coding: utf-8 -*-
"""模型（大模型档案）接口。

为什么单独一个模块而不塞进 `legacy_api.py`：原引擎的 `/api/settings/ai` 是
「整表覆盖」语义（PUT 一次把全部档案连同角色映射一起落库），界面要做的是
「读列表 → 选一个 → 改一条」，这中间的名字去重、密钥保留、角色切换都该由
v2 这一侧算清楚，再一次性写回去。把这层逻辑放在路由里，`LegacyGateway`
继续只做「转发 + 密钥不落前端」这一件事。

密钥纪律：读出来的档案永远带 `key: "***"`，明文只在用户当次输入时透传一次。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from .legacy_api import PLAN_ROLE_KEYS, LegacyAPIError, LegacyGateway

#: 常见供应商预填（前端「自定义大模型」对话框用它做默认值）。
PROVIDER_PRESETS: list[dict] = [
    {"id": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com/v1",
     "model": "deepseek-chat", "api_path": "/chat/completions"},
    {"id": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1",
     "model": "gpt-4o-mini", "api_path": "/chat/completions"},
    {"id": "dashscope", "label": "阿里云百炼（通义）",
     "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus", "api_path": "/chat/completions"},
    {"id": "glm", "label": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4",
     "model": "glm-4-plus", "api_path": "/chat/completions"},
    {"id": "kimi", "label": "月之暗面 Kimi", "base_url": "https://api.moonshot.cn/v1",
     "model": "moonshot-v1-8k", "api_path": "/chat/completions"},
    {"id": "ollama", "label": "本地 Ollama", "base_url": "http://127.0.0.1:11434/v1",
     "model": "qwen2.5:7b", "api_path": "/chat/completions"},
    {"id": "custom", "label": "自定义兼容 OpenAI 协议", "base_url": "", "model": "",
     "api_path": "/chat/completions"},
]

#: 写回原引擎时允许透传的字段（其余一律丢弃，避免把 key / 派生字段写回）。
_PROFILE_FIELDS = ("name", "provider", "base_url", "api_path", "model", "image_model",
                   "temperature", "max_tokens")
#: 原引擎的角色键；`roles_all` 才整表覆盖。
_ROLE_KEYS = ("copy", "titles", "storyboard", "chat", "image", "analyze", "hunjian")
#: 「启用」时一起切过去的角色 = 出方案/执行方案实际会调用的全部文字角色。
#: 以前只切 storyboard/chat，原引擎 `_agent_precheck` 还要 copy/titles，结果「选好了模型
#: 仍报未配置 AI Key」。生图（image）用的是 image_model，单独配置，不跟着切。
_ACTIVE_ROLE_KEYS = PLAN_ROLE_KEYS


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _public_profile(raw: dict) -> dict:
    """把原引擎档案拍平成前端要的形状（密钥只有掩码与 has_key）。"""
    return {
        "name": str(raw.get("name") or ""),
        "provider": str(raw.get("provider") or "custom"),
        "base_url": str(raw.get("base_url") or ""),
        "api_path": str(raw.get("api_path") or ""),
        "model": str(raw.get("model") or ""),
        "image_model": str(raw.get("image_model") or ""),
        "has_key": bool(raw.get("has_key")),
        "key_masked": str(raw.get("key_masked") or ""),
        "key_url": str(raw.get("key_url") or ""),
        "needs_key": raw.get("needs_key", True) is not False,
    }


def _active_name(raw: dict) -> str:
    roles = _as_dict(raw.get("roles"))
    name = roles.get("storyboard") or roles.get("chat") or ""
    if name:
        return str(name)
    profiles = raw.get("profiles") or []
    return str((profiles[0] or {}).get("name") or "") if profiles else ""


def _snapshot(gateway: LegacyGateway) -> dict:
    raw = _as_dict(gateway.request("/api/settings/ai"))
    profiles = [_public_profile(p) for p in (raw.get("profiles") or []) if isinstance(p, dict)]
    return {
        "ok": True,
        "attached": True,
        "profiles": profiles,
        "active": _active_name(raw),
        "roles": _as_dict(raw.get("roles")),
        "role_labels": _as_dict(raw.get("role_labels")),
        "presets": PROVIDER_PRESETS,
    }


def _detached_snapshot(reason: str) -> dict:
    return {"ok": False, "attached": False, "reason": reason, "profiles": [],
            "active": "", "roles": {}, "role_labels": {}, "presets": PROVIDER_PRESETS}


def create_models_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1/models")
    gateway = LegacyGateway(ctx)

    @router.get("/list")
    def models_list() -> dict:
        if not gateway.attached:
            return _detached_snapshot(gateway.info().get("error") or "原引擎启动中，模型列表暂不可读")
        try:
            return _snapshot(gateway)
        except LegacyAPIError as exc:
            return _detached_snapshot(exc.message)

    @router.post("/save")
    def models_save(payload: dict = Body(default={})) -> dict:
        body = _as_dict(payload)
        name = str(body.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "模型名称不能为空")
        if len(name) > 60:
            raise HTTPException(400, "模型名称最长 60 个字符")
        base_url = str(body.get("base_url") or "").strip().rstrip("/")
        if base_url and not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise HTTPException(400, "API 端点必须是 http:// 或 https:// 开头")
        api_key = str(body.get("api_key") or "").strip()
        provider = str(body.get("provider") or "").strip()
        model = str(body.get("model") or "").strip()
        api_path = str(body.get("api_path") or "").strip()
        activate = bool(body.get("activate", True))

        if not gateway.attached:
            raise HTTPException(503, "原引擎未就绪，暂时无法保存模型档案")

        overwrite = body.get("overwrite") is True
        roles_arg = body.get("roles") if isinstance(body.get("roles"), dict) else None
        roles_all = body.get("roles_all") is True

        current = _as_dict(gateway.request("/api/settings/ai"))
        existing = [p for p in (current.get("profiles") or []) if isinstance(p, dict)]
        original = next((p for p in existing if str(p.get("name") or "") == name), None)
        if original is not None and not overwrite:
            # 同名静默覆盖会让「新建 A」把「原来的 A」整条换掉，用户没法察觉。
            raise HTTPException(409, "模型档案「%s」已存在：改名新建，或带 overwrite=true 覆盖" % name)
        if original is None and len(existing) >= 20:
            raise HTTPException(400, "模型档案最多 20 个，请先复用或覆盖已有档案")

        merged: list[dict] = []
        touched = False
        for prof in existing:
            item = {k: prof.get(k) for k in _PROFILE_FIELDS if k in prof}
            item["name"] = str(prof.get("name") or "")
            # 关键：明文不回传，统一送 *** 让原引擎保留旧密钥。
            item["key"] = "***"
            if item["name"] == name:
                touched = True
                if base_url:
                    item["base_url"] = base_url
                if provider:
                    item["provider"] = provider
                if model:
                    item["model"] = model
                if api_path:
                    item["api_path"] = api_path
                if api_key:
                    item["key"] = api_key
            merged.append(item)

        if not touched:
            if not base_url:
                raise HTTPException(400, "新建模型必须填写 API 端点")
            merged.append({
                "name": name,
                "provider": provider or "custom",
                "base_url": base_url,
                "api_path": api_path or "/chat/completions",
                "model": model,
                "key": api_key,
            })

        roles = {k: str(v) for k, v in _as_dict(current.get("roles")).items() if v}
        names = {p["name"] for p in merged}
        if roles_all:
            # 显式「全部角色都用这条」：前端必须二次确认后才发这个字段。
            roles = {k: name for k in _ROLE_KEYS}
        elif roles_arg is not None:
            for key, value in roles_arg.items():
                if key not in _ROLE_KEYS:
                    continue
                target = str(value or "").strip()
                if not target:
                    continue
                if target not in names:
                    raise HTTPException(400, "角色 %s 指向不存在的模型档案: %s" % (key, target))
                roles[key] = target
        elif activate or not roles:
            for key in _ACTIVE_ROLE_KEYS:
                roles[key] = name
        else:
            # 角色指向已不存在的档案时要回落，否则原引擎会 400。
            for key, value in list(roles.items()):
                if value not in names:
                    roles[key] = name if name in names else next(iter(names))
        if not roles:
            roles = {k: name for k in _ACTIVE_ROLE_KEYS}

        try:
            gateway.request("/api/settings/ai", "PUT",
                            {"profiles": merged, "roles": roles, "delete": []}, timeout=60)
        except LegacyAPIError as exc:
            raise HTTPException(exc.status if 400 <= exc.status < 600 else 502, exc.message) from exc

        snapshot = _snapshot(gateway)
        snapshot["saved"] = name
        return snapshot

    @router.post("/activate")
    def models_activate(payload: dict = Body(default={})) -> dict:
        """只切换激活档案（改角色映射），不改任何档案内容，也不会 409。

        下拉框切换以前复用 `save(name, activate)`，对已存在的档案一律 409，切不过去。
        `roles` 可选：给了就只切这些角色；不给就切出方案用到的全部角色；
        `roles_all=true` 时 7 个角色（含生图）全部指向这条。
        """
        body = _as_dict(payload)
        name = str(body.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "模型名称不能为空")
        if not gateway.attached:
            raise HTTPException(503, "原引擎未就绪，暂时无法切换模型")
        current = _as_dict(gateway.request("/api/settings/ai"))
        existing = [p for p in (current.get("profiles") or []) if isinstance(p, dict)]
        if not any(str(p.get("name") or "") == name for p in existing):
            raise HTTPException(404, "模型档案不存在: " + name)
        if body.get("roles_all") is True:
            keys: tuple = _ROLE_KEYS
        elif isinstance(body.get("roles"), list):
            keys = tuple(k for k in body["roles"] if k in _ROLE_KEYS)
            if not keys:
                raise HTTPException(400, "roles 里没有可识别的角色")
        else:
            keys = _ACTIVE_ROLE_KEYS
        roles = {k: str(v) for k, v in _as_dict(current.get("roles")).items() if v}
        for key in keys:
            roles[key] = name
        merged = []
        for prof in existing:
            item = {k: prof.get(k) for k in _PROFILE_FIELDS if k in prof}
            item["name"] = str(prof.get("name") or "")
            item["key"] = "***"            # 明文不回传，原引擎保留旧密钥
            merged.append(item)
        try:
            gateway.request("/api/settings/ai", "PUT",
                            {"profiles": merged, "roles": roles, "delete": []}, timeout=60)
        except LegacyAPIError as exc:
            raise HTTPException(exc.status if 400 <= exc.status < 600 else 502, exc.message) from exc
        snapshot = _snapshot(gateway)
        snapshot["activated"] = name
        snapshot["activated_roles"] = list(keys)
        return snapshot

    @router.post("/test")
    def models_test(payload: dict = Body(default={})) -> dict:
        """连通测试：表单值优先，密钥永远不回前端。

        契约 §8：请求里带了 `base_url` / `model` / `api_path` 就用表单值（即使没填密钥），
        密钥为空或 `***` 时把 `profile` 交给原引擎取**已存**密钥。
        旧实现在「编辑旧档案留空密钥」时拿盘上的旧地址去测，测通了也不是用户眼前这套配置。
        """
        body = _as_dict(payload)
        name = str(body.get("name") or "").strip()
        profile_name = str(body.get("profile") or name or "").strip()
        form_base = str(body.get("base_url") or "").strip()
        form_model = str(body.get("model") or "").strip()
        form_path = str(body.get("api_path") or "").strip()
        api_key = str(body.get("api_key") or "").strip()
        # "***" 是掩码，不是密钥；空白也一样。
        use_key = bool(api_key) and bool(api_key.strip("*").strip())

        if not form_base and not profile_name:
            raise HTTPException(400, "连通测试需要提供 API 端点（Base URL），或选择已保存的模型档案")

        prof: dict | None = None
        if gateway.attached and form_base and not use_key:
            # 界面只回传服务商标签，不一定等于原引擎档案名；缺密钥时用本地已存的
            # 对话密钥测用户眼前这套地址，避免「明明配过却报没密钥」。
            local = _as_dict(getattr(gateway, "local_llm", lambda: {})())
            local_base = str(local.get("base_url") or "").strip().rstrip("/")
            local_key = str(local.get("api_key") or "").strip()
            if local_base == form_base.rstrip("/") and local_key:
                api_key = local_key
                use_key = True
                profile_name = ""
        if gateway.attached and profile_name:
            current = _as_dict(gateway.request("/api/settings/ai"))
            prof = next((p for p in (current.get("profiles") or [])
                         if isinstance(p, dict) and str(p.get("name") or "") == profile_name), None)
            if prof is None and (not form_base or not use_key):
                # 只有「真要借这条档案的地址或密钥」时才 404；
                # 表单已给全地址+密钥时，测的是还没保存的新配置，不该被档案挡住。
                raise HTTPException(404, "模型档案不存在: " + profile_name)
            if prof is not None and not use_key and not form_base:
                if not prof.get("has_key") and prof.get("needs_key", True) is not False:
                    raise HTTPException(400, "该模型档案还没有 API 密钥（E_NO_KEY），请先填写密钥")

        incoming: dict = {}
        if form_base:
            incoming["base_url"] = form_base
        elif prof is not None:
            incoming["base_url"] = str(prof.get("base_url") or "")
        if form_model:
            incoming["model"] = form_model
        elif prof is not None:
            incoming["model"] = str(prof.get("model") or "")
        if form_path:
            incoming["api_path"] = form_path
        elif prof is not None and prof.get("api_path"):
            incoming["api_path"] = str(prof.get("api_path"))
        if use_key:
            incoming["api_key"] = api_key
        if prof is not None:
            incoming["profile"] = profile_name
        incoming["prompt"] = str(body.get("prompt") or "Reply only OK")
        # 与 bch_ai.probe 的钳制一致（[5,120]），并把**实际使用**的值回给前端：
        # 用户填 2 秒实际等 5 秒，不能只让前端自己猜。
        try:
            timeout_seconds = int(body.get("timeout_seconds") or 30)
        except (TypeError, ValueError):
            timeout_seconds = 30
        timeout_seconds = max(5, min(120, timeout_seconds))
        incoming["timeout_seconds"] = timeout_seconds
        incoming["resolve_path"] = bool(body.get("resolve_path", True))
        incoming["probe_capabilities"] = bool(body.get("probe_capabilities", False))

        result = gateway.test_model(incoming)      # 兼容壳 == probe_model（唯一供应商调用点）
        out = dict(result) if isinstance(result, dict) else {}
        out["ok"] = bool(out.get("ok"))
        out["probed"] = True                       # 真的发出过探测（区别于「已配置」）
        out["tested"] = out["ok"]                  # 真的调通才算已测试
        out["code"] = str(out.get("code") or ("ok" if out["ok"] else "E_SDK"))
        out["message"] = str(out.get("message") or "")
        out["profile"] = str(out.get("profile") or profile_name)
        out["model"] = str(out.get("model") or incoming.get("model") or "")
        out.setdefault("resolved_base_url", "")
        out.setdefault("request_url", "")
        out.setdefault("attempts", [])
        out.setdefault("latency_ms", 0)
        # 原引擎回的实际超时优先；网关骨架没透传该字段时用本侧钳制值兜底。
        out["timeout_seconds"] = int(out.get("timeout_seconds") or timeout_seconds)
        return out

    return router
