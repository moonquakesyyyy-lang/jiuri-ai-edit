"""v2 统一入口：把所有 legacy 能力适配层挂到同一个 FastAPI 应用。

`create_app()` 只调用 `mount_legacy_routers(app, ctx)` 一处，
新增域只需在 `FACTORIES` 里登记，避免 `api.py` 反复膨胀。
"""
from __future__ import annotations

from typing import Callable

from fastapi import FastAPI

from .legacy_agent import create_agent_router
from .legacy_ai import create_ai_router
from .legacy_fs import create_fs_router
from .legacy_hypit import create_hypit_router
from .legacy_modules import create_modules_router
from .legacy_orchestrator import create_orchestrator_router
from .legacy_tools import create_tools_router

# 顺序即注册顺序；路径互不重叠，顺序只影响 OpenAPI 展示。
FACTORIES: tuple[Callable[[object], object], ...] = (
    create_modules_router,
    create_ai_router,
    create_agent_router,
    create_tools_router,
    create_orchestrator_router,
    create_fs_router,
    create_hypit_router,
)


def mount_legacy_routers(app: FastAPI, ctx) -> list[str]:
    """挂载全部适配路由，返回已挂载的域数量用于启动日志。"""
    for factory in FACTORIES:
        app.include_router(factory(ctx))
    return [factory.__name__ for factory in FACTORIES]
