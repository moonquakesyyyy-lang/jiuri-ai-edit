"""v2 适配层路由契约测试。

不依赖原引擎进程：只验证路由注册结果（路径存在、无重复、前缀正确）。
真实转发行为由 `test_legacy_api.py` 的网关测试覆盖。
"""
from __future__ import annotations

from collections import Counter

import pytest
from fastapi import APIRouter

from jiuri.legacy_agent import create_agent_router
from jiuri.legacy_ai import create_ai_router
from jiuri.legacy_fs import create_fs_router
from jiuri.legacy_hypit import create_hypit_router
from jiuri.legacy_modules import create_modules_router
from jiuri.legacy_orchestrator import create_orchestrator_router
from jiuri.legacy_routers import FACTORIES, mount_legacy_routers
from jiuri.legacy_tools import create_tools_router


class _FakeCtx:
    """路由构造只需要一个 ctx 占位；网关在真正发请求时才读 ctx.legacy。"""

    legacy = None


def _routes(router: APIRouter) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for route in router.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None) or set()
        if not path:
            continue
        for method in methods:
            if method in {"HEAD", "OPTIONS"}:
                continue
            pairs.append((method, path))
    return pairs


@pytest.fixture(scope="module")
def all_routes() -> list[tuple[str, str]]:
    collected: list[tuple[str, str]] = []
    for factory in FACTORIES:
        collected.extend(_routes(factory(_FakeCtx())))
    return collected


def test_every_factory_builds_a_router() -> None:
    for factory in FACTORIES:
        router = factory(_FakeCtx())
        assert isinstance(router, APIRouter)
        assert len(router.routes) > 0


def test_all_paths_use_v1_prefix(all_routes: list[tuple[str, str]]) -> None:
    for _method, path in all_routes:
        assert path.startswith("/api/v1/"), f"路径未走统一前缀: {path}"


def test_no_duplicate_method_path_pairs(all_routes: list[tuple[str, str]]) -> None:
    duplicates = [pair for pair, count in Counter(all_routes).items() if count > 1]
    assert duplicates == [], f"存在重复注册: {duplicates}"


def test_mount_legacy_routers_registers_all_factories() -> None:
    """挂载后所有路由都应出现在 OpenAPI 描述里。

    注意：FastAPI 0.141 / Starlette 1.6 起 `include_router` 会包成
    `_IncludedRouter` 懒对象，`app.routes` 不再逐个列出子路由，
    因此这里以 `app.openapi()` 为准（与版本无关）。
    """
    from fastapi import FastAPI

    app = FastAPI()
    mounted = mount_legacy_routers(app, _FakeCtx())
    assert len(mounted) == len(FACTORIES)

    documented = set(app.openapi().get("paths", {}).keys())
    for _method, path in _routes(create_modules_router(_FakeCtx())):
        assert path in documented, f"挂载后缺失路径: {path}"
    for _method, path in _routes(create_hypit_router(_FakeCtx())):
        assert path in documented, f"挂载后缺失路径: {path}"


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/modules"),
        ("GET", "/api/v1/modules/{module_id}"),
        ("POST", "/api/v1/modules/{module_id}/run"),
        ("GET", "/api/v1/legacy/jobs"),
        ("GET", "/api/v1/legacy/jobs/{job_id}/log"),
        ("GET", "/api/v1/legacy/jobs/stream"),
        ("POST", "/api/v1/legacy/jobs/{job_id}/cancel"),
        ("DELETE", "/api/v1/legacy/jobs/{job_id}"),
        ("GET", "/api/v1/stores"),
        ("PUT", "/api/v1/stores/{name}/{item}"),
        ("GET", "/api/v1/stores/{name}/{item}/history"),
        ("POST", "/api/v1/stores/{name}/{item}/restore"),
        ("GET", "/api/v1/settings/ai"),
        ("PUT", "/api/v1/settings/ai"),
        ("POST", "/api/v1/ai/test"),
        ("POST", "/api/v1/ai/chat"),
        ("GET", "/api/v1/agent/plans"),
        ("GET", "/api/v1/agent/plans/{plan_id}"),
        ("POST", "/api/v1/agent/plans/{plan_id}/review"),
        ("GET", "/api/v1/agent/tasks"),
        ("POST", "/api/v1/agent/tasks/{task_id}/cancel"),
        ("GET", "/api/v1/stock/status"),
        ("POST", "/api/v1/stock/search"),
        ("POST", "/api/v1/whisper/transcribe"),
        ("GET", "/api/v1/video/capability"),
        ("POST", "/api/v1/quality/check"),
        ("GET", "/api/v1/skills"),
        ("GET", "/api/v1/orchestrator/tools"),
        ("GET", "/api/v1/license/status"),
        ("GET", "/api/v1/fs/list"),
        ("GET", "/api/v1/fs/defaults"),
        ("POST", "/api/v1/fs/pick"),
        ("GET", "/api/v1/hypit/execution/status"),
        ("POST", "/api/v1/hypit/execution/preflight"),
        ("POST", "/api/v1/hypit/execution/submit"),
        ("POST", "/api/v1/hypit/execution/sync-local"),
        ("GET", "/api/v1/hypit/project/files"),
        ("GET", "/api/v1/hypit/execution/artifacts"),
    ],
)
def test_expected_route_registered(
    all_routes: list[tuple[str, str]], method: str, path: str
) -> None:
    assert (method, path) in all_routes, f"缺少路由: {method} {path}"


def test_fs_raw_is_not_exposed(all_routes: list[tuple[str, str]]) -> None:
    """按任意路径直出字节的接口必须不存在（媒体统一走签名出口）。"""
    paths = {path for _method, path in all_routes}
    assert "/api/v1/fs/raw" not in paths


def test_router_factories_are_independent() -> None:
    """每个工厂各自构造，互不共享状态（避免路由串味）。"""
    first = _routes(create_modules_router(_FakeCtx()))
    second = _routes(create_modules_router(_FakeCtx()))
    assert first == second
    assert _routes(create_ai_router(_FakeCtx())) != first
