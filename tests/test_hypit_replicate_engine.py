"""`hypit_replicate` 引擎（`backend/jiuri/engine/hypit.py`）的单测。

覆盖：
- 正常路径（五步编排 → 产物落盘 → output_files）；
- 取消路径（`ctx.check_cancel()` → 上游 cancel 端点 → `Cancelled`）；
- 施工契约 2.3 表**每一行**失败分支的映射。

全部用假 gateway / 假 ctx：不启 Node、不启 Chrome、不连包内原引擎进程。
"""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuri import errors
from jiuri.engine import hypit
from jiuri.engine.ffmpeg import Cancelled, EngineError
from jiuri.legacy_api import LegacyAPIError


# ---------------------------------------------------------------- 替身
class FakeRunner:
    """只实现引擎真正调用的 verify_video。"""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.verified: list[str] = []

    def verify_video(self, path, min_duration: float = 0.2):
        self.verified.append(str(path))
        if self.fail:
            raise EngineError(errors.E_OUTPUT_INVALID, "不是可解码的视频",
                              str(path))
        return SimpleNamespace(duration=12.5, width=1080, height=1920, fps=30.0,
                               has_video=True, exists=True, readable=True)


class FakeAssets:
    def __init__(self, mapping: dict[str, Path]):
        self.mapping = mapping

    def require(self, asset_id: str) -> dict:
        if asset_id not in self.mapping:
            raise EngineError(errors.E_ASSET_MISSING, f"素材不存在: {asset_id}")
        path = self.mapping[asset_id]
        return {"asset_id": asset_id, "path": str(path), "name": path.name,
                "duration": 10.0}


class FakeCtx:
    """`Ctx` 的最小替身：emit / log / stage / check_cancel / assets / runner。"""

    def __init__(self, tmp_path: Path, *, cancel_immediately: bool = False,
                 verify_fail: bool = False):
        self.task_id = "task_hypit001"
        self.events: list[tuple[str, float | None, str]] = []
        self.logs: list[str] = []
        self.cancel_checks = 0
        self.cancel_immediately = cancel_immediately
        self.runner = FakeRunner(fail=verify_fail)
        self.assets = FakeAssets({
            "asset_a": tmp_path / "assets" / "a.mp4",
            "asset_ref": tmp_path / "assets" / "ref.mp4",
        })

    def emit(self, stage: str, progress: float | None, message: str) -> None:
        self.events.append((stage, progress, message))

    def log(self, message: str) -> None:
        self.logs.append(message)

    def stage(self, name: str, progress: float | None, message: str) -> None:
        self.emit(name, progress, message)

    def check_cancel(self) -> None:
        self.cancel_checks += 1
        if self.cancel_immediately:
            raise Cancelled()


class FakeSettings:
    def __init__(self, data: dict | None = None):
        self.data = data or {}

    def get(self, key: str, default=None):
        return self.data.get(key, default)


class FakeGateway:
    """假网关：按路径分发，记录每一次调用的方法/请求体/查询串/超时。"""

    def __init__(self, *, execution=None, run=None, status=None, cancel=None):
        self.execution = {"enabled": False, "reason": "task_required"} \
            if execution is None else execution
        self.run_handler = run
        self.status_handler = status
        self.cancel_handler = cancel
        self.calls: list[dict] = []

    def request(self, path, method="GET", body=None, timeout=30, query=None):
        self.calls.append({"path": path, "method": method, "body": body,
                           "timeout": timeout, "query": query})
        if path == hypit.EXECUTION_STATUS_PATH:
            value = self.execution
        elif path == hypit.RUN_PATH:
            value = self.run_handler(body) if self.run_handler else {}
        elif path == hypit.STATUS_PATH:
            value = self.status_handler() if self.status_handler else {}
        elif path == hypit.CANCEL_PATH:
            value = self.cancel_handler() if self.cancel_handler else {"ok": True}
        else:
            raise LegacyAPIError(404, "不认识的上游路径: " + path)
        if isinstance(value, BaseException):
            raise value
        return value

    # ---- 断言辅助 ----
    def paths(self) -> list[str]:
        return [call["path"] for call in self.calls]

    def call(self, path: str) -> dict:
        for item in self.calls:
            if item["path"] == path:
                return item
        raise AssertionError("没有调用上游路径: " + path)


def _request(tmp_path: Path, *, template: str = "koubo",
             replace: dict | None = None, draft=None,
             reference: str | None = None) -> dict:
    return {
        "schema_version": 1,
        "client_request_id": "hypit_test",
        "type": "hypit_replicate",
        "inputs": {
            "asset_ids": ["asset_a"],
            "reference_asset_id": reference,
            "shot_mapping": [],
            "hypit": {"template_id": template, "replace": replace or {},
                      "draft_bundle": draft},
        },
        "options": {},
        "output_dir": str(tmp_path / "out"),
    }


def _artifact(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"hypit-mp4-bytes" * 100)
    return path


@pytest.fixture(autouse=True)
def _isolate_native_preparation(monkeypatch):
    from jiuri.engine import hypit_native
    # 这里测HTTP协议与产物发布；原生准备层另有规划与实机验收。
    monkeypatch.setattr(hypit_native, 'prepare', lambda ctx, request, payload: (payload, None))


def _run(ctx, request, gateway, settings=None, poll_seconds: float = 0.01):
    return hypit.run_hypit_replicate(ctx, request, settings, gateway,
                                     poll_seconds=poll_seconds)


# ---------------------------------------------------------------- 异步协议

def test_async_acceptance_is_polled_until_artifact(tmp_path):
    artifact = _artifact(tmp_path / "out" / "async.mp4")
    snapshots = iter([
        {"ok": True, "state": "running", "stage": "hypit-validate", "progress": 20},
        {"ok": True, "state": "complete", "stage": "publishing", "progress": 100,
         "receipt": {"ok": True, "state": "complete", "artifact_path": str(artifact)}},
    ])
    gateway = FakeGateway(run=lambda body: {"ok": True, "state": "running"},
                          status=lambda: next(snapshots))
    ctx = FakeCtx(tmp_path)
    result = _run(ctx, _request(tmp_path), gateway)
    assert result["output_files"] == [str(artifact)]
    assert gateway.paths().count(hypit.RUN_PATH) == 1
    assert gateway.paths().count(hypit.STATUS_PATH) == 2
    assert any(stage == "hypit-validate" for stage, _, _ in ctx.events)


@pytest.mark.parametrize("snapshot, text", [
    ({"ok": True, "state": "failed", "error": "E_HYPIT_OBSERVE: 原始超时"}, "原始超时"),
    ({"ok": True, "state": "unknown", "message": "没有该任务的编排记录"}, "没有该任务"),
])
def test_async_failure_preserves_reason(tmp_path, snapshot, text):
    gateway = FakeGateway(run=lambda body: {"ok": True, "state": "running"},
                          status=lambda: snapshot)
    with pytest.raises(EngineError) as exc:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert text in str(exc.value.detail)
    assert gateway.paths().count(hypit.RUN_PATH) == 1


def test_async_timeout_does_not_resubmit(tmp_path):
    gateway = FakeGateway(run=lambda body: {"ok": True, "state": "running"},
                          status=lambda: {"ok": True, "state": "running"})
    ctx = FakeCtx(tmp_path)
    with pytest.raises(EngineError) as exc:
        hypit._run_blocking(ctx, hypit._ReplicateClient(gateway, ctx.task_id),
                            {}, timeout=0.02, poll_seconds=0.005)
    assert exc.value.code == errors.E_HYPIT_OBSERVE
    assert "未自动重试" in exc.value.detail
    assert gateway.paths().count(hypit.RUN_PATH) == 1


def test_async_cancel_still_forwards_operation_ref(tmp_path):
    gateway = FakeGateway(run=lambda body: {"ok": True, "state": "running"},
                          status=lambda: {"ok": True, "state": "running", "operation_ref": "op-async"})
    ctx = FakeCtx(tmp_path)

    def check_cancel():
        ctx.cancel_checks += 1
        if ctx.cancel_checks >= 3:
            raise Cancelled()

    ctx.check_cancel = check_cancel
    with pytest.raises(Cancelled):
        _run(ctx, _request(tmp_path), gateway)
    assert gateway.call(hypit.CANCEL_PATH)["body"]["operation_ref"] == "op-async"
    assert gateway.paths().count(hypit.RUN_PATH) == 1


# ---------------------------------------------------------------- 正常路径
def test_normal_path_writes_output_files(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True, "task_id": "legacy-op-1",
                                            "artifact": {"path": str(artifact)}})
    ctx = FakeCtx(tmp_path)

    result = _run(ctx, _request(tmp_path), gateway)

    assert result["output_files"] == [str(artifact)]
    output = result["outputs"][0]
    assert output["name"] == "final.mp4"
    assert output["duration"] == 12.5
    assert output["width"] == 1080 and output["height"] == 1920
    assert output["fps"] == 30.0
    assert output["size_bytes"] == artifact.stat().st_size
    assert result["summary"]["engine"] == "hypit"
    assert result["summary"]["template_id"] == "koubo"
    assert result["summary"]["legacy_task_id"] == "legacy-op-1"
    assert ctx.runner.verified == [str(artifact)]
    stages = [event[0] for event in ctx.events]
    assert stages[0] == "starting"
    assert "hypit-sync" in stages and "publishing" in stages
    # 门禁视图先查，然后是编排调用
    assert gateway.paths()[0] == hypit.EXECUTION_STATUS_PATH


def test_run_payload_matches_contract_2_4(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifact": {"path": str(artifact)}})
    ctx = FakeCtx(tmp_path)

    _run(ctx, _request(tmp_path, template="ranking",
                       replace={"host_name": "小美"}, reference="asset_ref"),
         gateway)

    body = gateway.call(hypit.RUN_PATH)["body"]
    assert set(body) == {"task_id", "template_id", "replace", "asset_paths",
                         "reference_path", "output_dir"}
    assert body["task_id"] == "task_hypit001"
    assert body["template_id"] == "ranking"
    assert body["replace"] == {"host_name": "小美"}
    assert body["asset_paths"] == [str(tmp_path / "assets" / "a.mp4")]
    assert body["reference_path"] == str(tmp_path / "assets" / "ref.mp4")
    assert body["output_dir"] == str(tmp_path / "out")


def test_draft_bundle_only_present_when_supplied(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifact": {"path": str(artifact)}})
    ctx = FakeCtx(tmp_path)
    _run(ctx, _request(tmp_path), gateway)
    assert "draft_bundle" not in gateway.call(hypit.RUN_PATH)["body"]

    gateway2 = FakeGateway(run=lambda body: {"ok": True,
                                             "artifact": {"path": str(artifact)}})
    _run(FakeCtx(tmp_path), _request(tmp_path, draft={"svml": {"v": 1}}), gateway2)
    assert gateway2.call(hypit.RUN_PATH)["body"]["draft_bundle"] == {"svml": {"v": 1}}


def test_artifact_outside_output_dir_is_exported(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "elsewhere" / "raw.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True, "artifact_path": str(artifact)})
    ctx = FakeCtx(tmp_path)

    result = _run(ctx, _request(tmp_path), gateway)

    exported = Path(result["output_files"][0])
    assert exported.parent == (tmp_path / "out")
    assert exported.name.startswith("九日AI剪辑_Hypit")
    assert exported.is_file()
    assert exported.read_bytes() == artifact.read_bytes()
    # 源产物保留（上游账本还认它），只做复制不移除
    assert artifact.is_file()


def test_run_timeout_can_be_configured(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifact": {"path": str(artifact)}})
    _run(FakeCtx(tmp_path), _request(tmp_path), gateway,
         settings=FakeSettings({"limits": {"hypit_run_timeout_seconds": 120}}))
    assert gateway.call(hypit.RUN_PATH)["timeout"] == 120.0

    gateway2 = FakeGateway(run=lambda body: {"ok": True,
                                             "artifact": {"path": str(artifact)}})
    _run(FakeCtx(tmp_path), _request(tmp_path), gateway2)
    assert gateway2.call(hypit.RUN_PATH)["timeout"] == hypit.RUN_TIMEOUT_SECONDS


# ---------------------------------------------------------------- 门禁 / 环境
def test_missing_gateway_is_runtime_missing(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as info:
        hypit.run_hypit_replicate(FakeCtx(tmp_path), _request(tmp_path))
    assert info.value.code == errors.E_HYPIT_RUNTIME_MISSING


@pytest.mark.parametrize("reason", ["execution_disabled",
                                    "execution_mode_unsupported",
                                    "unconfigured"])
def test_gate_disabled_reasons(tmp_path: Path, reason: str) -> None:
    gateway = FakeGateway(execution={"enabled": False, "reason": reason},
                          run=lambda body: pytest.fail("门禁未过不应调用 run"))
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_DISABLED
    assert reason in info.value.detail


@pytest.mark.parametrize("reason", ["execution_runtime_unset",
                                    "execution_runtime_invalid",
                                    "toolchain_unavailable"])
def test_gate_runtime_reasons(tmp_path: Path, reason: str) -> None:
    gateway = FakeGateway(execution={"enabled": False, "reason": reason})
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_RUNTIME_MISSING


def test_legacy_not_ready_maps_to_runtime_missing(tmp_path: Path) -> None:
    gateway = FakeGateway(execution=LegacyAPIError(503, "包内原引擎尚未就绪"))
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_RUNTIME_MISSING
    assert "包内原引擎尚未就绪" in info.value.detail


def test_task_required_reason_does_not_block(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(execution={"enabled": False, "reason": "task_required"},
                          run=lambda body: {"ok": True,
                                            "artifact": {"path": str(artifact)}})
    result = _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert result["output_files"]


def test_enabled_gate_reason_is_accepted(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(execution={"enabled": True, "reason": "configured"},
                          run=lambda body: {"ok": True,
                                            "artifact": {"path": str(artifact)}})
    assert _run(FakeCtx(tmp_path), _request(tmp_path), gateway)["output_files"]


# ---------------------------------------------------------------- 2.3 失败表
@pytest.mark.parametrize("upstream,expected", [
    ("E_HYPIT_RUNTIME_MISSING", errors.E_HYPIT_RUNTIME_MISSING),
    ("E_HYPIT_BROWSER_ACL", errors.E_HYPIT_BROWSER_ACL),
    ("E_HYPIT_LOCAL_ONLY", errors.E_HYPIT_DISABLED),
    ("E_EXECUTION_DISABLED", errors.E_HYPIT_DISABLED),
    ("E_HYPIT_DRAFT_INVALID", errors.E_HYPIT_DRAFT_INVALID),
    ("E_DRAFT_VALIDATE_FAILED", errors.E_HYPIT_DRAFT_INVALID),
    ("E_HYPIT_PREFLIGHT_REJECTED", errors.E_HYPIT_PREFLIGHT),
    ("E_PREFLIGHT_STALE", errors.E_HYPIT_PREFLIGHT),
    ("E_HYPIT_APPROVAL_REF", errors.E_HYPIT_PREFLIGHT),
    ("E_HYPIT_SUBMIT_FAILED", errors.E_HYPIT_SUBMIT),
    ("E_HYPIT_OBSERVE_TIMEOUT", errors.E_HYPIT_OBSERVE),
    ("E_OPERATION_REF_REJECTED", errors.E_HYPIT_OBSERVE),
    ("E_HYPIT_SYNC_FAILED", errors.E_HYPIT_SYNC),
    ("E_HYPIT_ARTIFACT_INVALID", errors.E_HYPIT_ARTIFACT),
])
def test_contract_2_3_rows_map_to_stable_codes(tmp_path: Path, upstream: str,
                                               expected: str) -> None:
    failure = LegacyAPIError(422, upstream,
                             payload={"ok": False, "code": upstream,
                                      "reason": "gate", "detail": "门禁拒绝"})
    gateway = FakeGateway(run=lambda body: failure)
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == expected
    assert upstream in info.value.detail
    assert "HTTP 422" in info.value.detail


def test_contract_2_3_rows_via_ok_false_body(tmp_path: Path) -> None:
    """上游 HTTP 200 + ok=false 也必须变成失败，不能当成功。"""
    gateway = FakeGateway(run=lambda body: {"ok": False, "code": "E_HYPIT_DRAFT_INVALID",
                                            "message": "草稿 3 轮自修仍未通过"})
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_DRAFT_INVALID


def test_run_failed_state_without_code_uses_observe(tmp_path: Path) -> None:
    gateway = FakeGateway(run=lambda body: {"ok": True, "state": "failed"})
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_OBSERVE


def test_unmapped_run_failure_falls_back_to_submit(tmp_path: Path) -> None:
    gateway = FakeGateway(run=lambda body: LegacyAPIError(500, "boom"))
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_SUBMIT
    assert "boom" in info.value.detail and "HTTP 500" in info.value.detail


def test_run_without_result_is_observe_error(tmp_path: Path) -> None:
    gateway = FakeGateway(run=lambda body: None)
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_OBSERVE


# ---------------------------------------------------------------- 产物分支
def test_missing_artifact_path_is_artifact_error(tmp_path: Path) -> None:
    gateway = FakeGateway(run=lambda body: {"ok": True, "task_id": "op-1"})
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_ARTIFACT
    assert "产物路径" in info.value.detail


def test_nonexistent_artifact_is_artifact_error(tmp_path: Path) -> None:
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifact": {"path": str(tmp_path / "nope.mp4")}})
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_ARTIFACT


def test_empty_artifact_is_artifact_error(tmp_path: Path) -> None:
    empty = tmp_path / "out" / "empty.mp4"
    empty.parent.mkdir(parents=True, exist_ok=True)
    empty.write_bytes(b"")
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifact": {"path": str(empty)}})
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_ARTIFACT


def test_missing_output_dir_is_rejected(tmp_path: Path) -> None:
    """空 output_dir 会让 `Path("")` 落到进程 cwd：必须在落盘前拒绝。"""
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifact": {"path": str(artifact)}})
    request = _request(tmp_path)
    request["output_dir"] = "   "
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), request, gateway)
    assert info.value.code == errors.E_HYPIT_ARTIFACT
    assert "output_dir" in info.value.detail


def test_artifact_verify_failure_is_artifact_error(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifact": {"path": str(artifact)}})
    ctx = FakeCtx(tmp_path, verify_fail=True)
    with pytest.raises(EngineError) as info:
        _run(ctx, _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_ARTIFACT
    assert "校验失败" in info.value.detail


def test_artifact_accepts_string_and_artifact_list(tmp_path: Path) -> None:
    first = _artifact(tmp_path / "out" / "first.mp4")
    gateway = FakeGateway(run=lambda body: {"ok": True,
                                            "artifacts": [{"file": str(first)}]})
    assert _run(FakeCtx(tmp_path), _request(tmp_path), gateway)["output_files"] == [str(first)]

    gateway2 = FakeGateway(run=lambda body: {"ok": True, "output_path": str(first)})
    assert _run(FakeCtx(tmp_path), _request(tmp_path), gateway2)["output_files"] == [str(first)]


def test_legacy_run_receipt_shape_is_understood(tmp_path: Path) -> None:
    """Lead 的 legacy 侧回执形状（施工契约 2.4 落地版）必须能直接吃下。"""
    artifact = _artifact(tmp_path / "out" / "final.mp4")
    receipt = {
        "ok": True, "state": "complete", "task_id": "task_hypit001",
        "template_id": "koubo", "draft_ref": "draft_ref_1",
        "operation_ref": "op_ref_1", "artifact_path": str(artifact),
        "artifacts": [{"path": str(artifact)}],
        "result": {"state": "complete"}, "job": {"id": "job_1"},
    }
    gateway = FakeGateway(run=lambda body: receipt)
    result = _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert result["output_files"] == [str(artifact)]
    assert result["summary"]["legacy_task_id"] == "task_hypit001"


def test_pure_string_detail_codes_are_parsed(tmp_path: Path) -> None:
    """legacy 失败时 detail 是 `E_HYPIT_XXX: 中文说明` 纯字符串，也要能抠出码。"""
    gateway = FakeGateway(run=lambda body: LegacyAPIError(
        422, "E_HYPIT_DRAFT_INVALID: 模板 koubo 尚未就绪"))
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), _request(tmp_path), gateway)
    assert info.value.code == errors.E_HYPIT_DRAFT_INVALID
    assert "模板 koubo 尚未就绪" in info.value.detail


def test_missing_asset_propagates_asset_error(tmp_path: Path) -> None:
    request = _request(tmp_path)
    request["inputs"]["asset_ids"] = ["asset_missing"]
    gateway = FakeGateway(run=lambda body: pytest.fail("素材解析失败不应调用 run"))
    with pytest.raises(EngineError) as info:
        _run(FakeCtx(tmp_path), request, gateway)
    assert info.value.code == errors.E_ASSET_MISSING


# ---------------------------------------------------------------- 取消
def test_cancel_calls_upstream_cancel_then_raises(tmp_path: Path) -> None:
    def slow_run(body):
        time.sleep(0.2)
        return {"ok": True, "artifact": {"path": str(tmp_path / "out" / "never.mp4")}}

    # 上游 cancel 需要 {task_id, operation_ref}；ref 从最新进度快照里取（契约 2.4）。
    gateway = FakeGateway(run=slow_run,
                          status=lambda: {"ok": True, "state": "running",
                                          "operation_ref": "op-ref-123"},
                          cancel=lambda: {"ok": True, "state": "cancelled"})
    ctx = FakeCtx(tmp_path, cancel_immediately=True)

    with pytest.raises(Cancelled):
        _run(ctx, _request(tmp_path), gateway)

    assert hypit.CANCEL_PATH in gateway.paths()
    cancel_call = gateway.call(hypit.CANCEL_PATH)
    assert cancel_call["method"] == "POST"
    assert cancel_call["body"] == {"task_id": "task_hypit001",
                                   "operation_ref": "op-ref-123"}
    assert any("已请求上游取消构建" in line for line in ctx.logs)
    assert ctx.runner.verified == []


def test_cancel_without_operation_ref_still_requests_cancel(tmp_path: Path) -> None:
    def slow_run(body):
        time.sleep(0.2)
        return {"ok": True, "artifact": {"path": str(tmp_path / "out" / "never.mp4")}}

    gateway = FakeGateway(run=slow_run, status=lambda: {}, cancel=lambda: {"ok": True})
    ctx = FakeCtx(tmp_path, cancel_immediately=True)

    with pytest.raises(Cancelled):
        _run(ctx, _request(tmp_path), gateway)
    # 没有 ref 也照发（上游回 400 E_OPERATION_REF_REQUIRED 由日志记录，不影响收尾）
    assert gateway.call(hypit.CANCEL_PATH)["body"] == {"task_id": "task_hypit001"}
    assert any("未取到 operation_ref" in line for line in ctx.logs)


def test_cancel_endpoint_failure_does_not_swallow_cancel(tmp_path: Path) -> None:
    def slow_run(body):
        time.sleep(0.2)
        return {"ok": True, "artifact": {"path": str(tmp_path / "out" / "never.mp4")}}

    gateway = FakeGateway(run=slow_run,
                          status=lambda: {"operation_ref": "op-ref-123"},
                          cancel=lambda: LegacyAPIError(500, "取消失败"))
    ctx = FakeCtx(tmp_path, cancel_immediately=True)

    with pytest.raises(Cancelled):
        _run(ctx, _request(tmp_path), gateway)
    assert any("取消失败" in line for line in ctx.logs)


# ---------------------------------------------------------------- 进度快照
def test_progress_snapshot_is_emitted_while_running(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")

    def slow_run(body):
        time.sleep(0.15)
        return {"ok": True, "artifact": {"path": str(artifact)}}

    gateway = FakeGateway(run=slow_run,
                          status=lambda: {"stage": "hypit-observe", "progress": 60.0,
                                          "message": "编码中"})
    ctx = FakeCtx(tmp_path)

    _run(ctx, _request(tmp_path), gateway)

    observes = [event for event in ctx.events if event[0] == "hypit-observe"]
    assert observes, "运行期间应当有进度事件"
    assert observes[0][1] == 60.0
    assert observes[0][2] == "编码中"
    status_call = gateway.call(hypit.STATUS_PATH)
    assert status_call["query"] == {"task_id": "task_hypit001"}


def test_progress_query_failure_is_not_fatal(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "out" / "final.mp4")

    def slow_run(body):
        time.sleep(0.15)
        return {"ok": True, "artifact": {"path": str(artifact)}}

    gateway = FakeGateway(run=slow_run,
                          status=lambda: LegacyAPIError(500, "status 炸了"))
    ctx = FakeCtx(tmp_path)

    result = _run(ctx, _request(tmp_path), gateway)
    assert result["output_files"] == [str(artifact)]
    assert any("进度查询失败" in line for line in ctx.logs)


@pytest.mark.parametrize("snapshot,expected", [
    ({"stage": "hypit-observe", "progress": 77.5}, ("hypit-observe", 77.5)),
    # 下面三条的 stage 名不是规范名：靠 progress 落在哪个区间兜底得出，不是靠别名表。
    ({"stage": "observe", "progress": 60}, ("hypit-observe", 60.0)),
    ({"stage": "validate", "progress": 15}, ("hypit-validate", 15.0)),
    ({"stage": "export", "progress": 97}, ("publishing", 97.0)),
    # legacy 唯一会报的非规范 stage（进校验前那一步），显式映射到 starting
    ({"stage": "hypit-context"}, ("starting", 0.0)),
    ({"stage": "hypit-observe", "progress": 200}, ("hypit-observe", 90.0)),
    ({"stage": "hypit-validate", "progress": 1}, ("hypit-validate", 10.0)),
    ({"progress": 30}, ("hypit-preflight", 30.0)),
    ({"progress": 50}, ("hypit-submit", 50.0)),
    ({}, None),
    (None, None),
    ("not-a-dict", None),
])
def test_map_status_snapshot(snapshot, expected) -> None:
    mapped = hypit.map_status_snapshot(snapshot)
    if expected is None:
        assert mapped is None
        return
    assert mapped is not None
    assert mapped[0] == expected[0]
    assert mapped[1] == pytest.approx(expected[1])
    assert mapped[2]


def test_stage_ranges_match_contract_2_2() -> None:
    assert hypit.STAGE_RANGES == {
        "starting": (0.0, 0.0),
        "hypit-validate": (10.0, 20.0),
        "hypit-preflight": (25.0, 35.0),
        "hypit-approve": (40.0, 40.0),
        "hypit-submit": (45.0, 55.0),
        "hypit-observe": (55.0, 90.0),
        "hypit-sync": (95.0, 95.0),
        "publishing": (96.0, 100.0),
    }


def test_error_code_hints_are_exported() -> None:
    for code in (errors.E_HYPIT_RUNTIME_MISSING, errors.E_HYPIT_BROWSER_ACL,
                 errors.E_HYPIT_DISABLED, errors.E_HYPIT_DRAFT_INVALID,
                 errors.E_HYPIT_PREFLIGHT, errors.E_HYPIT_SUBMIT,
                 errors.E_HYPIT_OBSERVE, errors.E_HYPIT_SYNC,
                 errors.E_HYPIT_ARTIFACT):
        assert code in errors.MESSAGES, code
