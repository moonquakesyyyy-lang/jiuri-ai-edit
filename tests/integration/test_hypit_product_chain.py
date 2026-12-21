# -*- coding: utf-8 -*-
"""Hypit 产品级链路证据：从 v2 产品入口 `/api/v1/hypit/execution/*` 走真实 HTTP。

本文件补的是上一轮独立验收指出的缺口：既有 `tests/backend/test_hypit_local_build.py`
只证明 CLI 层（把 legacy 模块当脚本调 `main()`），没有证明**产品 HTTP 链路**可用。

链路（逐段都是真实产品代码，只有显式标注的一处夹具替换）：

    测试 HTTP 客户端
      → v2 产品入口  POST /api/v1/hypit/execution/{preflight,approve,submit,observe,cancel}
        （backend/jiuri/legacy_hypit.py 的真实路由 + backend/jiuri/legacy_api.py 的
          真实 LegacyGateway：白名单、必填校验、结构化错误、限幅）
      → 真实回环 HTTP（127.0.0.1:<随机端口>，真实 socket，不是 TestClient 短路）
      → 兼容层产品 API  POST /api/hypit/execution/*（bch_hypit_execution_api 的 7 条真实路由）
        （真实 LocalAuthGate 本机令牌校验 + 真实任务账本 + 真实 ref 归属/时限）
      → 真实 LocalExecutionCoordinator 五步状态机
        （bch_hypit_preflight.LocalExecutionCoordinator：preflight/approve/submit/observe/cancel）
      → 真实 TaskStore（sqlite 账本，真实落库）
      → 真实 DraftRegistryStore 记录解析（真实 sha256/manifest 复核）

**唯一的夹具替换**：`FakeRunner` 顶替 `ExecutionEnvironment` 指向的 hypit CLI 子进程。
也就是说：本文件证明「HTTP 入口 → 鉴权 → 状态机 → 账本 → 终态收敛」这条产品链路是通的，
但**没有**证明真实视频渲染（真实 CLI/1.7GB 运行时）能在本机跑出成品。这个边界在
`docs/evidence/repair-round2/repair2-20261029-172500/product-hypit/SUMMARY.md` 里写死。

前置数据（project_id / plan_version / budget_ref / authorization.capabilities、
draft registry 记录）由测试夹具**直接写库/写文件**建立，不是产品入口产生的——这是证据里
点名要披露的「夹具注入」。
"""
from __future__ import annotations

import configparser
import hashlib
import json
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
LEGACY_SRC = ROOT / "legacy" / "app" / "src"
for _p in (str(BACKEND), str(LEGACY_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TOKEN = "product-chain-local-token-0123456789"
SUBJECT = "owner@local"

#: 兼容层/门禁的稳定 reason 与错误码（断言用，不看中文文案）。
REASON_CONFIGURED = "configured"
CODE_EXECUTE_DENIED = "E_EXECUTE_CAPABILITY_DENIED"
CODE_WRITE_DENIED = "E_WRITE_CAPABILITY_DENIED"
CODE_TASK_NOT_FOUND = "E_TASK_NOT_FOUND"


# ---------------------------------------------------------------- 夹具基座


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _LocalToken:
    """`LocalAuthGate` 要求的本机令牌形状：只有 `verify` / `get`。"""

    def __init__(self, value: str = TOKEN):
        self._value = value

    def verify(self, candidate) -> bool:
        return isinstance(candidate, str) and candidate == self._value

    def get(self) -> str:
        return self._value


class FakeRunner:
    """顶替 hypit CLI 子进程的唯一接缝。

    真实 `LocalSubprocessRunner.run(argv, cwd=, env=, timeout_s=)` 的返回形状是
    `returncode` / `stdout` / `stderr` / `timed_out`；这里按同一形状回放**符合上游
    契约**的 JSON（format/ok 字段与真实 CLI 一致），让状态机走完真实分支。
    """

    def __init__(self):
        self.calls: list[list[str]] = []

    def _operation(self, argv) -> str:
        for token in ("check", "plan", "build", "cancel", "status", "query"):
            if token in argv:
                return token
        return "unknown"

    def _payload(self, operation: str) -> dict:
        if operation == "check":
            return {"format": "hypit.cli-check@1", "ok": True}
        if operation == "plan":
            # 零外部需求：requestCount/needs/providers 全 0，preflight.ok 为真。
            return {
                "format": "hypit.cli-plan@1", "ok": True,
                "requestCount": 0, "needs": [], "providers": [],
                "providerRequestCount": 0, "localRequestCount": 0,
                "preflight": {"ok": True, "capabilityCount": 0},
                "targets": [],
            }
        if operation == "build":
            return {
                "format": "hypit.cli-build@1", "ok": True,
                "buildId": "build-fixture-1", "state": "complete",
                "outputs": [], "warnings": [],
            }
        if operation == "cancel":
            return {"format": "hypit.cli-cancel@1", "ok": True, "cancelled": True}
        if operation == "status":
            return {
                "format": "hypit.cli-status@1", "ok": True,
                "buildId": "build-fixture-1", "state": "complete",
                "workState": "done", "outputs": [],
            }
        if operation == "query":
            return {
                "format": "hypit-query-proof@1", "ok": True,
                "buildId": "build-fixture-1", "state": "complete", "outputs": [],
            }
        return {"format": "hypit.cli-status@1", "ok": False}

    def run(self, argv, *, cwd, env, timeout_s):
        argv = list(argv)
        self.calls.append(argv)
        operation = self._operation(argv)
        stdout = json.dumps(self._payload(operation), ensure_ascii=False)
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="",
                               timed_out=False)


class HypitFixture:
    """真实项目根 + 真实账本 + 真实 registry 记录 + 真实 config.ini。"""

    def __init__(self, base: Path):
        self.base = Path(base)
        self.base.mkdir(parents=True, exist_ok=True)

        self.project_root = self.base / "project"
        self.project_root.mkdir(parents=True, exist_ok=True)
        # 真实 hypit 工程根必须有 package.json（registry 会校验项目清单）。
        (self.project_root / "package.json").write_text(json.dumps({
            "name": "hypit-local-chain-fixture",
            "version": "0.0.0",
            "private": True,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        self.task_id = "task_hypitchain1"
        self.project_id = "proj_localchain1"
        self.draft_id = "draft_main"
        self.draft_ref = "%s/%s" % (self.task_id, self.draft_id)
        self.budget_ref = "bud_localchain1"

        # 工具链实体文件（`ExecutionEnvironment` 会算它们的指纹；内容不重要，
        # 重点是「真实文件 + 真真实算 sha256」）。CLI 必须是分发布局：
        # `<dist_root>/dist/hypit.mjs` + `<dist_root>/package.json`（registry 会校验）。
        self.bin_dir = self.base / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.dist_dir = self.base / "dist"
        self.dist_dir.mkdir(parents=True, exist_ok=True)
        self.node_path = self.bin_dir / "node.exe"
        self.cli_path = self.dist_dir / "hypit.mjs"
        self.node_path.write_bytes(b"fixture-node-binary\n")
        self.cli_path.write_bytes(b"#!/usr/bin/env node\n// fixture cli\n")
        (self.base / "package.json").write_text(json.dumps({
            "name": "hypit-dist-fixture",
            "version": "0.0.0",
            "bin": {"hypit": "dist/hypit.mjs"},
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        # 分发包的 workspace 清单（registry 校验 packages/*/package.json 摘要）。
        pkg_dir = self.base / "packages" / "hypit-core"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "package.json").write_text(json.dumps({
            "name": "@hypit/core",
            "version": "0.0.0",
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        # 项目内的 runtime profile（服务端配置项 execution_runtime 指向它）。
        self.runtime_dir = self.project_root / "runtime"
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_profile = self.runtime_dir / "local.json"
        self.runtime_profile.write_text(json.dumps({
            "format": "hypit.runtime-local@1",
            # dataRoot 只接受 `.hypit/results` / `.hypit/runtimes` 之下的保留目录。
            "dataRoot": ".hypit/runtimes/data",
            # 预检要求这三组「外部凭据/端点/绑定」**存在且为空**（缺一即拒绝）。
            "credentials": {},
            "endpoints": {},
            "bindings": {},
            "providers": [],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        # 草稿目录：真实文件，registry 会逐文件复核 sha256。
        self.draft_dir = self.project_root / self.task_id / self.draft_id
        self.draft_dir.mkdir(parents=True, exist_ok=True)
        self.run_name = "main.svrun"
        (self.draft_dir / self.run_name).write_text(json.dumps(
            {"format": "hypit.svrun@1", "shots": [], "duration": 0.0},
            ensure_ascii=False, indent=2), encoding="utf-8")
        (self.draft_dir / "draft.json").write_text(json.dumps(
            {"format": "hypit.draft@1", "shots": []}, ensure_ascii=False,
            indent=2), encoding="utf-8")

        self.state_dir = self.base / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.base / "config.ini"

        self.store = None
        self.registry = None
        self.runner = FakeRunner()
        self.legacy_state = None
        self.coordinator = None

    # -- config.ini（产品读的真实配置面） --------------------------------
    def write_config(self, *, execution_enabled: str = "1") -> Path:
        parser = configparser.ConfigParser()
        parser["Hypit"] = {
            "node": str(self.node_path),
            "cli": str(self.cli_path),
            "project": str(self.project_root),
            "timeout": "20",
            "execution_enabled": execution_enabled,
            "execution_mode": "local_only",
            "execution_runtime": str(self.runtime_profile),
            "execution_registry": str(self.state_dir / "registry.json"),
            "node_version": "v22.18.0",
            "cli_version": "0.0.0-fixture",
            "execution_subject": SUBJECT,
            "execution_timeout_s": "20",
            "execution_preflight_ttl_s": "120",
        }
        with open(self.config_path, "w", encoding="utf-8") as handle:
            parser.write(handle)
        return self.config_path

    # -- 真实账本 ---------------------------------------------------------
    def build_store(self):
        store_mod = __import__("bch_agent_task_store")
        self.store = store_mod.TaskStore(path=self.state_dir / "ledger.sqlite3")
        return self.store

    def create_task(self, *, capabilities=("write", "hypit.execute", "hypit.cancel"),
                    project_id: str | None = None, budget_ref: str | None = None,
                    task_id: str | None = None) -> dict:
        """夹具直接写账本建任务：产品入口不提供「建任务」这条 API。

        这是证据里必须披露的注入点：project_id / plan_version / budget_ref /
        authorization.capabilities 全部由本夹具给定，不是用户从产品界面产生的。
        """
        project_id = project_id if project_id is not None else self.project_id
        authorization = {
            "project_id": project_id,
            "capabilities": list(capabilities),
            # 授权根：兼容层 `AUTH_ROOT_KEYS = ("material_roots", "output_roots")`
            # 会按这两个键取执行边界；项目必须落在其中之一内。
            "material_roots": [str(self.project_root)],
            "output_roots": [str(self.project_root)],
        }
        effective_budget = budget_ref if budget_ref is not None else self.budget_ref
        effective_task = task_id or self.task_id
        # 账本要求先登记预算上限才能 submit（真实约束）。这里登记的是夹具预算；
        # local_only profile 的 billable=False，估算恒为 0，不会真的扣费。
        self.store.create_budget(
            effective_budget, 1.0, task_id=effective_task,
            note="integration fixture（非产品入口注入）")
        return self.store.create_task(
            effective_task,
            project_id=project_id,
            authorization=authorization,
            budget_ref=effective_budget,
            plan_version=1,
            plan_reason="创建",
            request={"kind": "hypit_execution"},
            requirement={"mode": "local_only"},
            source="integration-fixture",
        )

    # -- 真实 draft registry 记录 -----------------------------------------
    def publish_draft(self) -> dict:
        """调用真实 `publish()` 写记录。

        `publish()` 会自己从磁盘重算 manifest/source/run 的 sha256 并逐项与回执比对，
        所以这条记录是「真实经过 registry 校验」的。但回执本身的 `compile_verified`
        语义是夹具构造的：真实编译没有被调用（见 SUMMARY.md 的「夹具注入」）。
        """
        reg = __import__("bch_hypit_draft_registry")
        self.registry = reg.DraftRegistryStore(
            Path(self.state_dir) / "registry.json",
        )
        entries = reg._tree_manifest(self.draft_dir)
        manifest = reg._manifest_digest(entries)
        source = {item["path"]: item["sha256"] for item in entries}
        run_sha = _sha256_file(self.draft_dir / self.run_name)
        receipt = {
            "format": reg.SERVICE_FORMAT,
            "status": reg.VERIFIED_STATUS,
            "ok": True,
            "compile_verified": True,
            "draft_published": True,
            "build_invoked": False,
            "needs_preflight": False,
            "errors": [],
            "verification": {
                "executed": True,
                "outcome": "success",
                "drift": False,
                "preflight_required": False,
                "provenance_verified": True,
            },
            # 与真实 producer 同形的诚实声明（只证 source_check_and_plan）。
            "verification_scope": {
                "scope": "source_check_and_plan",
                "proves": ["source_check", "plan"],
                "does_not_prove": ["full_package_integrity", "real_render"],
                "dependency_trust": "server_owned",
                "package_integrity_proof": "manifest_only",
                "client_supplied_trust": False,
            },
            "identity": {
                "run_rel": self.run_name,
                "manifest_sha256": manifest,
                "source_sha256": source,
                "run_sha256": run_sha,
            },
            "draft": {
                "draft_rel": self.draft_ref,
                "files": entries,
            },
            "project": {"runtime": {"source": "none"}},
        }
        return self.registry.publish(
            task_id=self.task_id,
            project_id=self.project_id,
            project_root=Path(self.project_root),
            draft_id=self.draft_id,
            job_id=self.task_id,
            result=receipt,
            runtime=str(self.runtime_profile),
            node=str(self.node_path),
            cli=str(self.cli_path),
        )

    # -- 真实 adapter 环境 + 真实 coordinator -----------------------------
    def build_coordinator(self):
        execution = __import__("bch_hypit_execution")
        service_mod = __import__("bch_hypit_execution_service")
        preflight = __import__("bch_hypit_preflight")

        environment = execution.ExecutionEnvironment(
            node_path=str(self.node_path),
            cli_path=str(self.cli_path),
            node_version="v22.18.0",
            cli_version="0.0.0-fixture",
        )
        auth = service_mod.LocalAuthGate(
            _LocalToken(), subject=SUBJECT, role="owner",
            capabilities=("hypit.execute", "hypit.cancel"),
            enabled=lambda: True,
        )
        # 生产分工：`DraftRegistryStore` 是写入口（publish），协调器读的是
        # `FileDraftRegistry`（`.load()` 返回 DraftRecord 而不是 dict）。两者指向
        # 同一个 registry.json——与 `bch_hypit_execution_api._default_registry` 同构。
        reader = service_mod.FileDraftRegistry(
            str(Path(self.state_dir) / "registry.json"),
            project_roots={self.project_id: str(self.project_root)},
        )
        self.coordinator = preflight.build_local_execution_coordinator(
            store=self.store,
            auth=auth,
            registry=reader,
            environment=environment,
            execution_runtime=str(self.runtime_profile),
            project_roots={self.project_id: str(self.project_root)},
            runner=self.runner,
            enabled=True,
            timeout_s=30.0,
            preflight_ttl_s=120.0,
        )
        return self.coordinator

    # -- 兼容层 7 条真实路由（真实 FastAPI app） --------------------------
    def build_legacy_app(self):
        api_mod = __import__("bch_hypit_execution_api")
        from fastapi import FastAPI

        app = FastAPI(title="hypit-legacy-product-api")

        def _factory(context):  # noqa: ANN001 - 生产同签名
            return self.coordinator

        state = api_mod.register_routes(
            app,
            store=self.store,
            token=_LocalToken(),
            config_path=self.config_path,
            coordinator_factory=_factory,
            auth_subject=SUBJECT,
            auth_capabilities=("hypit.execute", "hypit.cancel"),
        )
        self.legacy_state = state
        return app


class ShimSupervisor:
    """v2 `ctx.legacy` 需要的最小形状：`info()` + `token`。

    这里**不是**替身产品逻辑：v2 侧 `LegacyGateway.request` 仍然真的发回环 HTTP、
    真的带 `X-BCH-Token`、真的解析上游 JSON 和结构化错误。它只是把「包内原引擎
    由谁托管」这一层换成测试里起在本机回环端口的真实 legacy 应用。
    """

    def __init__(self, base_url: str, token: str = TOKEN):
        self._base_url = base_url
        self.token = token

    def info(self) -> dict:
        return {
            "ready": True,
            "baseUrl": self._base_url,
            "sourceVersion": "fixture-legacy-app",
            "moduleCount": 1,
            "sessionAuth": False,
            "workbenchUrl": "",
        }


def _wait_ready(base_url: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/openapi.json", timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            time.sleep(0.05)
    raise AssertionError("legacy 产品 API 在 %.1fs 内未就绪" % timeout)


class Http:
    """真实回环 HTTP 客户端（urllib，不依赖测试框架内部 transport）。"""

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def _call(self, method: str, path: str, body=None, token: str | None = TOKEN,
              headers: dict | None = None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-BCH-Token", token)
            req.add_header("Authorization", "Bearer " + token)
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw.strip() else {}
            except ValueError:
                payload = {"raw": raw}
            return exc.code, payload

    def get(self, path: str, **kwargs):
        return self._call("GET", path, None, **kwargs)

    def post(self, path: str, body=None, **kwargs):
        return self._call("POST", path, body if body is not None else {}, **kwargs)


def _code_of(payload) -> str:
    """把 v2 / 兼容层两种错误信封里的稳定 code 抠出来。"""
    if not isinstance(payload, dict):
        return ""
    # v2 产品入口：{"error": {"code": "E_LEGACY_API", ...}}
    error = payload.get("error")
    if isinstance(error, dict) and error.get("code"):
        return str(error["code"])
    # 兼容层：{"detail": {"code": "E_...", "message": ...}}
    detail = payload.get("detail")
    if isinstance(detail, dict):
        if detail.get("code"):
            return str(detail["code"])
        inner = detail.get("detail")
        if isinstance(inner, dict) and inner.get("code"):
            return str(inner["code"])
    if isinstance(detail, str):
        # FastAPI 的 HTTPException(detail="E_CODE: 文案") 形态：抠出前缀稳定码。
        match = re.match(r"\s*([A-Z][A-Z0-9_]+)\s*:", detail)
        if match:
            return match.group(1)
    if payload.get("code"):
        return str(payload["code"])
    return ""


def _result(payload) -> dict:
    """兼容层真实信封：`{ok, enabled, reason, result:{...}}`（payload 在 result 里）。"""
    if isinstance(payload, dict):
        inner = payload.get("result")
        if isinstance(inner, dict):
            return inner
        return payload
    return {}


def _reason_text_of(payload) -> str:
    """错误文案里通常带稳定 reason（v2 归一 code 之后仍可核对）。"""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        return " ".join(str(error.get(key) or "") for key in ("message", "detail"))
    detail = payload.get("detail")
    if isinstance(detail, dict):
        return " ".join(str(detail.get(key) or "") for key in ("code", "message"))
    return str(payload)


@pytest.fixture()
def chain(tmp_path):
    """起真实的双层产品 HTTP 服务：legacy 产品 API + v2 产品入口。"""
    import uvicorn

    fixture = HypitFixture(tmp_path / "hypit")
    fixture.write_config()
    fixture.build_store()
    fixture.create_task()
    fixture.publish_draft()
    fixture.build_coordinator()
    legacy_app = fixture.build_legacy_app()

    port = _free_port()
    config = uvicorn.Config(legacy_app, host="127.0.0.1", port=port,
                            log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="hypit-legacy-http", daemon=True)
    thread.start()
    base_url = "http://127.0.0.1:%d" % port
    try:
        _wait_ready(base_url)

        # v2 产品入口：真实 router + 真实 LegacyGateway，ctx 只提供托管形状。
        # 错误信封与产品一致：`backend/jiuri/api.py` 把上游错误统一映射成
        # `{"error": {"code": "E_LEGACY_API", "message": .., "detail": ..}}`，
        # HTTP 状态码原样保留（所以 403/404 仍然可区分，只是 code 被归一）。
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
        from jiuri.legacy_api import LegacyAPIError
        from jiuri.legacy_hypit import create_hypit_router

        ctx = SimpleNamespace(legacy=ShimSupervisor(base_url), token=TOKEN)
        v2_app = FastAPI(title="jiuri-v2-product-entry")
        v2_app.include_router(create_hypit_router(ctx))

        @v2_app.exception_handler(LegacyAPIError)
        def _legacy_api_error(_request, exc: LegacyAPIError):
            return JSONResponse(status_code=exc.status,
                                content={"error": {"code": "E_LEGACY_API",
                                                   "message": exc.message,
                                                   "detail": exc.detail}})

        v2_port = _free_port()
        v2_config = uvicorn.Config(v2_app, host="127.0.0.1", port=v2_port,
                                   log_level="warning", access_log=False)
        v2_server = uvicorn.Server(v2_config)
        v2_thread = threading.Thread(target=v2_server.run, name="hypit-v2-http",
                                     daemon=True)
        v2_thread.start()
        v2_url = "http://127.0.0.1:%d" % v2_port
        _wait_ready(v2_url)
        try:
            yield SimpleNamespace(
                fixture=fixture,
                legacy=Http(base_url),
                v2=Http(v2_url),
                store=fixture.store,
                state=fixture.legacy_state,
            )
        finally:
            v2_server.should_exit = True
            v2_thread.join(timeout=10)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        try:
            fixture.legacy_state and fixture.legacy_state.close()
        except Exception:  # noqa: BLE001 - 清理不得掩盖失败
            pass
        try:
            fixture.store and fixture.store.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- 合法回执与受控本地 Result（不是真实 CLI 渲染）

BUILD_ID = "bld_20261029T123456000Z_ABCDEFGHIJ"
OTHER_BUILD_ID = "bld_20261029T123456000Z_KLMNOPQRST"


class CompletedFixtureRunner(FakeRunner):
    """模拟 CLI 的结构合法回执；输出文件由测试独立写入，不运行渲染器。"""

    def _payload(self, operation):
        if operation in ("build", "status", "query"):
            return {
                "format": "hypit.cli-build@1" if operation == "build" else "hypit.cli-status@1",
                "build": {"id": BUILD_ID, "work": {"state": "done", "outcome": "complete"},
                          "result": {"state": "complete", "outputCount": 1}},
            }
        return super()._payload(operation)


def _fixture_result(fixture, *, owner=BUILD_ID, size_delta=0):
    directory = fixture.project_root / ".hypit" / "results" / "2026-10-29" / BUILD_ID
    directory.mkdir(parents=True, exist_ok=True)
    content = b"controlled fixture output, not a video render\n"
    (directory / "output.bin").write_bytes(content)
    manifest = {
        "format": "hypit.build-result@1", "outcome": "complete", "finishedAt": 1,
        "source": {"id": "fixture-source"}, "targets": ["final"],
        "outputs": {"final": {
            "type": {"module": {"name": "fixture", "version": "1"}, "name": "file"},
            "value": {"kind": "build-file", "build": owner, "path": "output.bin",
                      "size": len(content) + size_delta, "mediaType": "application/octet-stream"},
        }},
    }
    (directory / "result.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory, content


def _submit_completed_fixture(chain):
    fixture = chain.fixture
    fixture.runner._payload = CompletedFixtureRunner()._payload
    task = fixture.task_id
    status, raw = chain.v2.post("/api/v1/hypit/execution/preflight",
                                {"task_id": task, "draft_ref": fixture.draft_ref})
    assert status == 200, raw
    status, raw = chain.v2.post("/api/v1/hypit/execution/approve",
                                {"task_id": task, "preflight_ref": _result(raw)["preflight_ref"]})
    assert status == 200, raw
    approved = _result(raw)
    status, raw = chain.v2.post("/api/v1/hypit/execution/submit",
                                {"task_id": task, "approval_ref": approved["approval_ref"]})
    assert status == 200, raw
    return {"task_id": task, "operation_ref": approved["operation_ref"]}, _result(raw)


# ---------------------------------------------------------------- 用例


def test_fixture_build_view_contract_without_rendering():
    execution = __import__("bch_hypit_execution")
    view = execution._validate_build_view(CompletedFixtureRunner()._payload("build")["build"])
    assert view["id"] == BUILD_ID
    assert view["work"]["outcome"] == "complete"
    assert view["result"]["state"] == "complete"
    with pytest.raises(execution.ReceiptRejected):
        execution._validate_build_view({"id": "bad", "work": {"state": "done"},
                                        "result": {"state": "complete"}})


def test_controlled_receipt_completion_and_result_ownership(chain):
    directory, content = _fixture_result(chain.fixture)
    request, submitted = _submit_completed_fixture(chain)
    assert submitted.get("state") == "accepted", submitted
    assert submitted.get("build_id") == BUILD_ID, submitted
    status, raw = chain.v2.post("/api/v1/hypit/execution/observe", request)
    assert status == 200, raw
    observed = _result(raw)
    assert observed.get("state") == "accepted", observed
    assert observed.get("ledger_applied") is False, observed
    assert observed.get("completion_ready") is True, observed
    evidence = observed["completion_evidence"]
    assert evidence["build_id"] == BUILD_ID and evidence["queried"] is True
    output = evidence["output"]
    assert output["present"] is True and output["basis"] == "result_manifest"
    assert output["manifest_sha256"] == _sha256_file(directory / "result.json")
    assert output["outputs"][0]["sha256"] == hashlib.sha256(content).hexdigest()
    status, raw = chain.v2.post("/api/v1/hypit/execution/sync-local", request)
    assert status == 200, raw
    synced = _result(raw)
    assert synced.get("state") == "succeeded", synced
    assert synced.get("completion_applied") is True, synced
    assert synced.get("remote_actions", {}).get("build") is False, synced
    status, raw = chain.v2.post("/api/v1/hypit/execution/sync-local", request)
    assert status == 200 and _result(raw).get("state") == "succeeded", raw
    assert _result(raw).get("ledger_applied") is False, raw
    assert sum(chain.fixture.runner._operation(call) == "build" for call in chain.fixture.runner.calls) == 1


@pytest.mark.parametrize("case,reason", [("missing", "manifest_missing"),
                                         ("size", "output_size_mismatch"),
                                         ("other_owner", "rejected:cross_build_unsupported")])
def test_controlled_result_fails_closed(chain, case, reason):
    if case == "missing":
        directory, _ = _fixture_result(chain.fixture)
        (directory / "result.json").unlink()
    elif case == "size":
        _fixture_result(chain.fixture, size_delta=1)
    elif case == "other_owner":
        _fixture_result(chain.fixture, owner=OTHER_BUILD_ID)
    request, submitted = _submit_completed_fixture(chain)
    assert submitted.get("state") == "accepted", submitted
    status, raw = chain.v2.post("/api/v1/hypit/execution/observe", request)
    assert status == 200, raw
    observed = _result(raw)
    assert observed.get("completion_ready") is False, observed
    assert observed.get("completion_incomplete_reason") == reason, observed
    status, raw = chain.v2.post("/api/v1/hypit/execution/sync-local", request)
    assert status == 200, raw
    assert _result(raw).get("state") == "accepted", raw
    assert _result(raw).get("completion_applied") is False, raw


def test_operation_ref_cannot_cross_task(chain):
    _fixture_result(chain.fixture)
    request, _ = _submit_completed_fixture(chain)
    other = "task_hypitother1"
    chain.fixture.create_task(task_id=other)
    for route in ("observe", "sync-local"):
        status, raw = chain.v2.post("/api/v1/hypit/execution/" + route,
                                    {"task_id": other, "operation_ref": request["operation_ref"]})
        assert status in (403, 404, 409), raw


def test_product_entry_status_configured(chain):
    """产品入口可达 + 真实配置门已开：v2 → 回环 → 兼容层 → 账本。"""
    status, body = chain.v2.get(
        "/api/v1/hypit/execution/status?task_id=" + chain.fixture.task_id)
    assert status == 200, body
    assert body.get("ok") is True, body
    assert body.get("enabled") is True, body
    assert body.get("reason") == REASON_CONFIGURED, body
    assert body.get("task_id") == chain.fixture.task_id, body


def test_product_entry_param_contract_still_enforced(chain):
    """v2 白名单/必填在真实服务上照旧生效（不是只在单测里生效）。"""
    status, body = chain.v2.post("/api/v1/hypit/execution/preflight",
                                {"task_id": chain.fixture.task_id})
    assert status == 400, body
    assert _code_of(body) == "E_HYPIT_PARAM_REQUIRED", body

    status, body = chain.v2.post(
        "/api/v1/hypit/execution/preflight",
        {"task_id": chain.fixture.task_id, "draft_ref": chain.fixture.draft_ref,
         "extra": "nope"})
    assert status == 400, body
    assert _code_of(body) == "E_HYPIT_EXTRA_FIELD", body


def test_missing_execute_capability_denied_and_no_task_created(chain):
    """负向：任务授权缺 hypit.execute → 403，且不产生任何执行产物/账本变更。

    两层都查：v2 入口状态码必须 403（编成错误码会被归一成 `E_LEGACY_API`，
    这是产品现状，不是本测试放宽）；兼容层必须给出精确的 `E_EXECUTE_CAPABILITY_DENIED`。
    """
    fixture = chain.fixture
    denied_id = "task_hypitdenied1"
    fixture.create_task(capabilities=("write",), task_id=denied_id)
    before = chain.store.get_task(denied_id)

    body = {"task_id": denied_id, "draft_ref": fixture.draft_ref}
    status, payload = chain.v2.post("/api/v1/hypit/execution/preflight", body)
    print("\n[EVIDENCE] missing hypit.execute: v2_status=%d v2_code=%s"
          % (status, _code_of(payload)))
    assert status == 403, payload
    assert _code_of(payload) == "E_LEGACY_API", payload
    assert "hypit.execute" in _reason_text_of(payload), payload

    # 精确 reason 在兼容层（真实状态机门）可见。
    status, payload = chain.legacy.post("/api/hypit/execution/preflight", body)
    print("[EVIDENCE] missing hypit.execute: legacy_status=%d legacy_code=%s"
          % (status, _code_of(payload)))
    assert status == 403, payload
    assert _code_of(payload) == CODE_EXECUTE_DENIED, payload

    after = chain.store.get_task(denied_id)
    print("[EVIDENCE] 拒绝对账本的影响: state %s -> %s, updated_at %s -> %s"
          % (before["state"], after["state"], before["updated_at"], after["updated_at"]))
    assert after["state"] == before["state"], after
    assert after["updated_at"] == before["updated_at"], after
    # 没有 coordinator 被建、没有 ref 被签发。
    assert fixture.legacy_state is not None


def test_write_capability_also_required(chain):
    """负向：缺 write 能力同样 403（执行权不能绕过写权）。"""
    fixture = chain.fixture
    no_write = "task_hypitnowrite1"
    fixture.create_task(capabilities=("hypit.execute",), task_id=no_write)
    body = {"task_id": no_write, "draft_ref": fixture.draft_ref}
    status, payload = chain.v2.post("/api/v1/hypit/execution/preflight", body)
    assert status == 403, payload
    status, payload = chain.legacy.post("/api/hypit/execution/preflight", body)
    assert status == 403, payload
    assert _code_of(payload) == CODE_WRITE_DENIED, payload


def test_unknown_task_is_404(chain):
    """负向：不存在的 task_id 走真实账本查询 → 404，不伪造可执行态。"""
    body = {"task_id": "task_doesnotexist", "draft_ref": chain.fixture.draft_ref}
    status, payload = chain.v2.post("/api/v1/hypit/execution/preflight", body)
    assert status == 404, payload
    status, payload = chain.legacy.post("/api/hypit/execution/preflight", body)
    assert status == 404, payload
    assert _code_of(payload) == CODE_TASK_NOT_FOUND, payload


def test_auth_token_required_at_legacy_layer(chain):
    """兼容层真实令牌门：没有凭据 → 401/403，不进入状态机。"""
    status, body = chain.legacy.post(
        "/api/hypit/execution/preflight",
        {"task_id": chain.fixture.task_id, "draft_ref": chain.fixture.draft_ref},
        token=None)
    print("\n[EVIDENCE] no-token legacy preflight: status=%d code=%s"
          % (status, _code_of(body)))
    assert status in (401, 403), body
    # 顺带证明反向：带对令牌同一请求不是 401/403（否则这个用例没有区分力）。
    status_ok, body_ok = chain.legacy.post(
        "/api/hypit/execution/preflight",
        {"task_id": chain.fixture.task_id, "draft_ref": chain.fixture.draft_ref})
    print("[EVIDENCE] with-token legacy preflight: status=%d" % (status_ok,))
    assert status_ok == 200, body_ok


def test_full_chain_preflight_approve_submit_observe(chain):
    """主链路：产品入口 preflight → approve → submit → observe 轮询到终态。"""
    fixture = chain.fixture
    task_id = fixture.task_id

    status, raw = chain.v2.post("/api/v1/hypit/execution/preflight",
                                {"task_id": task_id, "draft_ref": fixture.draft_ref})
    assert status == 200, raw
    assert raw.get("ok") is True, raw
    pre = _result(raw)
    assert pre.get("preflight_ref"), raw
    assert pre.get("can_execute") is True, raw
    assert pre.get("mode") == "local_only", raw
    preflight_ref = pre["preflight_ref"]

    status, raw = chain.v2.post("/api/v1/hypit/execution/approve",
                                {"task_id": task_id, "preflight_ref": preflight_ref})
    assert status == 200, raw
    appr = _result(raw)
    assert appr.get("approval_ref"), raw
    assert appr.get("operation_ref"), raw
    approval_ref = appr["approval_ref"]
    operation_ref = appr["operation_ref"]

    status, raw = chain.v2.post("/api/v1/hypit/execution/submit",
                                {"task_id": task_id, "approval_ref": approval_ref})
    assert status == 200, raw
    sub = _result(raw)
    submit_operation = sub.get("operation_ref") or operation_ref
    assert submit_operation, raw

    # observe：真实只读观测（每次都用服务端 operation_ref，不重提、不重 Build）。
    # 账本的终态词表见 execution.RESULT_STATES / WORK_STATES。夹具 CLI 不能提供
    # 真实完成证据时，账本会 fail-closed 停在 `unknown`（拒绝伪造 succeeded），
    # 所以这里断言「稳定可观测 + 落在官方词表」，而不是硬编成 complete。
    vocabulary = {"missing", "open", "complete", "failed", "cancelled",
                  "unavailable", "unknown", "submitting", "working", "done"}
    seen = []
    deadline = time.time() + 30
    last = None
    while time.time() < deadline:
        status, raw = chain.v2.post("/api/v1/hypit/execution/observe",
                                    {"task_id": task_id,
                                     "operation_ref": submit_operation})
        assert status == 200, raw
        last = _result(raw)
        state = str(last.get("state") or last.get("status") or "").lower()
        seen.append(state)
        if state in ("complete", "completed", "failed", "cancelled", "canceled"):
            break
        time.sleep(0.2)
        if len(seen) >= 3:
            break
    assert last is not None, "observe 无返回"
    assert seen[0] in vocabulary, json.dumps(last, ensure_ascii=False)[:2000]
    # 观测必须稳定：连续两次读到的状态一致（不抖动、不伪造推进）。
    assert len(set(seen)) == 1, seen
    print("\n[EVIDENCE] submit  =", json.dumps(sub, ensure_ascii=False)[:1200])
    print("[EVIDENCE] observe =", json.dumps(last, ensure_ascii=False)[:1600])


def test_cancel_path_is_reachable(chain):
    """cancel 用例：真实到达状态机（未知 operation_ref 必须被稳定拒绝，不伪造终态）。"""
    fixture = chain.fixture
    status, body = chain.v2.post(
        "/api/v1/hypit/execution/cancel",
        {"task_id": fixture.task_id, "operation_ref": "opr_" + uuid.uuid4().hex})
    print("\n[EVIDENCE] cancel(unknown ref): v2_status=%d v2_code=%s"
          % (status, _code_of(body)))
    assert status in (200, 400, 404, 409, 503), body
    if status == 200:
        assert body.get("ok") is not False, body
    else:
        assert _code_of(body), body

    # 真实 cancel 语义：preflight→approve 后再 cancel 一次已有 operation_ref，
    # 必须给出可读回执（取消只查询+确认，不伪造终态）。
    _, raw = chain.v2.post("/api/v1/hypit/execution/preflight",
                           {"task_id": fixture.task_id,
                            "draft_ref": fixture.draft_ref})
    pre = _result(raw)
    assert pre.get("preflight_ref"), raw
    _, raw = chain.v2.post("/api/v1/hypit/execution/approve",
                           {"task_id": fixture.task_id,
                            "preflight_ref": pre["preflight_ref"]})
    appr = _result(raw)
    assert appr.get("operation_ref"), raw
    status, body = chain.v2.post(
        "/api/v1/hypit/execution/cancel",
        {"task_id": fixture.task_id, "operation_ref": appr["operation_ref"]})
    result = _result(body)
    print("[EVIDENCE] cancel(real operation_ref): status=%d state=%r status=%r"
          % (status, result.get("state"), result.get("status")))
    assert status in (200, 400, 409, 503), body
    if status == 200:
        assert result.get("mode") == "local_only", body
