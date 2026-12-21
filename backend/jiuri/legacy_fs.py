"""文件系统浏览与原生选择对话框的 v2 适配层。

`/api/fs/raw`（原版按路径直出文件字节）**不迁移**：v2 的媒体出口是带签名的
`/api/v1/assets/{id}/media`，再开一条任意路径直读会绕过素材登记与签名校验。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query

from .legacy_api import LegacyAPIError, LegacyGateway


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def create_fs_router(ctx) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    gateway = LegacyGateway(ctx)

    @router.get("/fs/validate")
    def fs_validate(path: str = Query(default=""), kind: str = Query(default="dir")) -> dict:
        raw = gateway.request("/api/fs/validate", query={"path": path, "kind": kind})
        return _as_dict(raw)

    @router.get("/fs/list")
    def fs_list(path: str = Query(default=""), kind: str = Query(default="dir"),
                limit: int = Query(default=500, ge=1, le=2000)) -> dict:
        raw = gateway.request("/api/fs/list", query={"path": path, "kind": kind})
        data = _as_dict(raw)
        entries = data.get("entries") or data.get("items") or []
        return {
            "path": data.get("path") or path,
            "parent": data.get("parent") or "",
            "entries": entries[:limit],
            "total": len(entries),
            "truncated": len(entries) > limit,
        }

    @router.get("/fs/defaults")
    def fs_defaults() -> dict:
        return _as_dict(gateway.request("/api/fs/defaults"))

    @router.post("/fs/pick")
    def fs_pick(payload: dict = Body(default={})) -> dict:
        """原生选择对话框。

        仅在桌面宿主（本机 sidecar）下有意义；浏览器直连时上游会如实报错，
        前端据此降级为手填路径。
        """
        raw = gateway.request("/api/fs/pick", "POST", _as_dict(payload), timeout=300)
        return _as_dict(raw)

    return router
