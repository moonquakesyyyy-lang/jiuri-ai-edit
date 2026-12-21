# -*- coding: utf-8 -*-
"""渠道—模型—协议插件配置中心 REST 接口（/api/v1/channel-hub/*）。"""
from __future__ import annotations

import copy
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException

from . import channel_hub, model_hub
from .plugin_sandbox import PluginRegistry, probe_plugin_model


def _raise(exc: channel_hub.ChannelHubError) -> None:
    raise HTTPException(status_code=exc.status, detail={"code": "E_CHANNEL_HUB", "message": str(exc)})


def create_channel_hub_router(
    ctx,
    gateway,
    registry: PluginRegistry,
    apply_model_hub_fn: Callable[[Any, Any, dict[str, Any]], dict[str, Any]],
    legacy_image_fn: Callable[[Any], dict | None],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/channel-hub")

    def _load() -> dict[str, Any]:
        return channel_hub.load_channel_hub(ctx.settings, registry, legacy_image_fn(gateway))

    def _commit(next_hub: dict[str, Any]) -> dict[str, Any]:
        channel_hub.save_channel_hub_state(ctx.settings, next_hub)
        # 反向兼容投影到旧 model_hub 与原引擎，确保老工作流无缝同步
        try:
            old_legacy = model_hub.load(ctx.settings, legacy_image_fn(gateway))
            projected = channel_hub.build_legacy_model_hub_projection(next_hub, old_legacy)
            apply_model_hub_fn(ctx, gateway, projected)
        except Exception:  # noqa: BLE001 - 旧引擎未就绪不阻断新渠道与插件保存
            pass
        return channel_hub.public_state(next_hub, registry)

    @router.get("/state")
    def get_state() -> dict[str, Any]:
        return channel_hub.public_state(_load(), registry)

    @router.post("/channels")
    def create_channel(payload: dict = Body(default={})) -> dict[str, Any]:
        try:
            next_hub, item = channel_hub.upsert_channel(_load(), payload)
        except channel_hub.ChannelHubError as exc:
            _raise(exc)
        state = _commit(next_hub)
        return {**state, "saved_channel": item["key"]}

    @router.put("/channels/sort")
    def sort_channels(payload: dict = Body(default={})) -> dict[str, Any]:
        keys = payload.get("keys") if isinstance(payload, dict) else None
        hub = _load()
        channels = hub.get("channels") or []
        if not isinstance(keys, list) or set(keys) != {c["key"] for c in channels} or len(keys) != len(channels):
            raise HTTPException(400, detail={"code": "E_CHANNEL_HUB", "message": "排序列表必须包含全部渠道标识"})
        order = {k: (idx + 1) * 10 for idx, k in enumerate(keys)}
        for c in channels:
            c["sort"] = order[c["key"]]
        return _commit(hub)

    @router.put("/channels/{channel_key}")
    def update_channel(channel_key: str, payload: dict = Body(default={})) -> dict[str, Any]:
        try:
            next_hub, item = channel_hub.upsert_channel(_load(), payload, existing_key=channel_key)
        except channel_hub.ChannelHubError as exc:
            _raise(exc)
        state = _commit(next_hub)
        return {**state, "saved_channel": item["key"]}

    @router.delete("/channels/{channel_key}")
    def remove_channel(channel_key: str, force: bool = False) -> dict[str, Any]:
        try:
            next_hub = channel_hub.delete_channel(_load(), channel_key, force=force)
        except channel_hub.ChannelHubError as exc:
            _raise(exc)
        return _commit(next_hub)

    @router.post("/channels/{channel_key}/pull-models")
    def pull_models(channel_key: str) -> dict[str, Any]:
        hub = _load()
        ch = next((c for c in hub.get("channels") or [] if c["key"] == channel_key), None)
        if ch is None:
            raise HTTPException(404, detail={"code": "E_CHANNEL_HUB", "message": f"渠道不存在：{channel_key}"})
        return channel_hub.pull_channel_models(ch, hub.get("models") or [])

    @router.post("/channels/{channel_key}/models/import")
    def import_models(channel_key: str, payload: dict = Body(default={})) -> dict[str, Any]:
        ids = payload.get("ids") if isinstance(payload, dict) else None
        try:
            next_hub, summary = channel_hub.import_pulled_models(_load(), channel_key, ids or [], registry)
        except channel_hub.ChannelHubError as exc:
            _raise(exc)
        state = _commit(next_hub)
        return {**state, **summary}

    @router.post("/models")
    def create_model(payload: dict = Body(default={})) -> dict[str, Any]:
        try:
            next_hub, item = channel_hub.upsert_model(_load(), payload, registry)
        except channel_hub.ChannelHubError as exc:
            _raise(exc)
        state = _commit(next_hub)
        return {**state, "saved_model": item["key"]}

    @router.post("/models/test-draft")
    def test_model_draft(payload: dict = Body(default={})) -> dict[str, Any]:
        """在弹窗尚未点保存时直接测试当前表单草稿（支持干跑或真实探测）。"""
        body = payload if isinstance(payload, dict) else {}
        hub = _load()
        ch = next((c for c in hub.get("channels") or [] if c["key"] == body.get("channel_key")), None)
        if ch is None:
            raise HTTPException(404, detail={"code": "E_CHANNEL_HUB", "message": "所属渠道不存在"})
        kind = str(body.get("kind") or "")
        dry_run = bool(body.get("dry_run", kind in ("video", "image", "audio")))
        prompt = str(body.get("prompt") or "Hello, reply OK.")
        if kind == "agent":
            # Agent 模型直连 OpenAI 兼容网关，用 openai 插件构造请求
            plugin_key, plugin_ver = "openai", ""
        else:
            proto = body.get("protocol") if isinstance(body.get("protocol"), dict) else {}
            plugin_key = str(proto.get("plugin") or "")
            plugin_ver = str(proto.get("version") or "")
            if not plugin_key:
                raise HTTPException(400, detail={"code": "E_CHANNEL_HUB", "message": "请先选择调用协议插件"})
        return probe_plugin_model(
            registry,
            plugin_key=plugin_key,
            plugin_version=plugin_ver,
            channel=ch,
            model=body,
            sample_prompt=prompt,
            dry_run=dry_run,
        )

    @router.put("/models/{model_key:path}")
    def update_model(model_key: str, payload: dict = Body(default={})) -> dict[str, Any]:
        try:
            next_hub, item = channel_hub.upsert_model(_load(), payload, registry, existing_key=model_key)
        except channel_hub.ChannelHubError as exc:
            _raise(exc)
        state = _commit(next_hub)
        return {**state, "saved_model": item["key"]}

    @router.delete("/models/{model_key:path}")
    def remove_model(model_key: str) -> dict[str, Any]:
        try:
            next_hub = channel_hub.delete_model(_load(), model_key)
        except channel_hub.ChannelHubError as exc:
            _raise(exc)
        return _commit(next_hub)

    @router.put("/assignments")
    def update_assignments(payload: dict = Body(default={})) -> dict[str, Any]:
        raw = payload.get("assignments") if isinstance(payload, dict) else None
        if not isinstance(raw, dict):
            raise HTTPException(400, detail={"code": "E_CHANNEL_HUB", "message": "assignments 必须是对象"})
        hub = _load()
        next_assign = copy.deepcopy(hub.get("assignments") or {})
        for use in model_hub.USE_IDS:
            if use in raw and isinstance(raw[use], dict):
                entry = {
                    "channel_key": str(raw[use].get("channel_key") or ""),
                    "model_key": str(raw[use].get("model_key") or ""),
                }
                if use == "tts":
                    entry["voice"] = str(raw[use].get("voice") or "")
                next_assign[use] = entry
        hub["assignments"] = next_assign
        return _commit(hub)

    # ---------------- 协议插件管理 ----------------
    @router.get("/plugins")
    def list_plugins() -> dict[str, Any]:
        return {"plugins": registry.list_public(), "runtime": registry.sandbox.status()}

    @router.post("/plugins/inspect")
    def inspect_plugin(payload: dict = Body(default={})) -> dict[str, Any]:
        code = str((payload or {}).get("code") or "") if isinstance(payload, dict) else ""
        return registry.inspect_code(code)

    @router.post("/plugins")
    def upload_plugin(payload: dict = Body(default={})) -> dict[str, Any]:
        code = str((payload or {}).get("code") or "") if isinstance(payload, dict) else ""
        res = registry.upload(code)
        if not res.get("ok"):
            raise HTTPException(400, detail={"code": "E_PLUGIN_INVALID", "message": "插件预检未通过", "issues": res.get("issues") or []})
        return {**res, **channel_hub.public_state(_load(), registry)}

    @router.put("/plugins/{plugin_key}/toggle")
    def toggle_plugin(plugin_key: str, payload: dict = Body(default={})) -> dict[str, Any]:
        enabled = bool((payload or {}).get("enabled", True)) if isinstance(payload, dict) else True
        try:
            registry.set_enabled(plugin_key, enabled)
        except KeyError as exc:
            raise HTTPException(404, detail={"code": "E_PLUGIN_NOT_FOUND", "message": str(exc)}) from None
        return channel_hub.public_state(_load(), registry)

    @router.delete("/plugins/{plugin_key}")
    def delete_plugin(plugin_key: str) -> dict[str, Any]:
        hub = _load()
        in_use = [m["label"] for m in hub.get("models") or [] if ((m.get("protocol") or {}).get("plugin") == plugin_key)]
        if in_use:
            raise HTTPException(409, detail={"code": "E_PLUGIN_IN_USE", "message": f"以下模型正在使用该插件，不能删除：{'、'.join(in_use[:5])}"})
        try:
            registry.delete_custom(plugin_key)
        except ValueError as exc:
            raise HTTPException(400, detail={"code": "E_PLUGIN_BUILTIN", "message": str(exc)}) from None
        except KeyError as exc:
            raise HTTPException(404, detail={"code": "E_PLUGIN_NOT_FOUND", "message": str(exc)}) from None
        return channel_hub.public_state(hub, registry)

    return router
