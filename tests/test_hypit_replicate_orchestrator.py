"""原引擎侧一键出片编排（`bch_hypit_replicate`）的单测。

重点不是「跑通」，而是**证明它一步都不跳**：
预检失败就绝不能提交、提交失败就绝不 observe、审批 ref 必须是上游回执里那一串，
以及没有模板时必须明说「模板未就绪」而不是拿假方案去骗门禁。
"""
from __future__ import annotations

import hashlib
import importlib.util
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
LEGACY_SRC = ROOT / "legacy" / "app" / "src"
TOKEN = "test-local-token"


def _load(name: str):
    """按文件路径加载原引擎模块（不把整个 legacy/app/src 塞进 sys.path）。"""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, LEGACY_SRC / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


rep = _load("bch_hypit_replicate")


@pytest.fixture(autouse=True)
def _clean_jobs():
    with rep._JOBS_LOCK:
        rep._JOBS.clear()
    rep._TEMPLATE_BUILDERS.clear()
    # 默认给一套 koubo，让「一键出片」的主干可测；专项用例再覆盖。
    rep.register_template("koubo", lambda payload: {"scene": "koubo-default"})
    yield
    with rep._JOBS_LOCK:
        rep._JOBS.clear()
    rep._TEMPLATE_BUILDERS.clear()


def test_registered_route_retains_zero_argument_store_provider(monkeypatch):
    from threading import Event
    seen = []
    done = Event()
    expected = object()
    def pipeline(caller, payload, **kwargs):
        seen.append(kwargs.get('store'))
        done.set()
        return {'ok': True}
    monkeypatch.setattr(rep, 'run_pipeline', pipeline)
    app = FastAPI()
    rep.register_routes(app, store_provider=lambda: expected, token=TOKEN)
    with TestClient(app) as client:
        response = client.post('/api/hypit/replicate/run', json={'task_id': 'provider-test'}, headers={'X-BCH-Token': TOKEN})
        assert response.status_code == 200
        assert done.wait(2)
    assert seen == [expected]


# ------------------------------------------------------------------ 假上游
class FakeUpstream:
    """记录调用顺序，按路径回放脚本。任何一个未预期的调用都会立刻炸。"""

    def __init__(self, script: dict):
        self.script = script
        self.calls: list[tuple[str, str, dict]] = []

    def call(self, method, path, body=None, query=None):
        self.calls.append((method, path, dict(body or {})))
        handler = self.script.get(path)
        if handler is None:
            raise AssertionError("未预期的上游调用: %s %s" % (method, path))
        outcome = handler(body or {})
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def paths(self) -> list[str]:
        return [path for _method, path, _body in self.calls]


def _ok_step(result: dict | None = None, **extra) -> dict:
    payload = {"ok": True, "enabled": True, "reason": "configured",
               "result": result if result is not None else {}}
    payload.update(extra)
    return payload


_WORK = Path(tempfile.mkdtemp(prefix="hypit-orch-test-"))
_OUT = _WORK / "out"


@pytest.fixture(autouse=True)
def _fresh_out_dir():
    """每个用例都从空的输出目录开始。

    `_OUT` 是模块级共享目录，十几个 `run_pipeline` 都往它里面放 `file-0001.mp4`。
    不清就会累积：从第二个用例起首份产物已存在，发布步骤自动改名成
    `<task_id>__file-0001.mp4`，于是「产物就在 out 根下」这类断言只因为跑得早才过。
    """
    shutil.rmtree(_OUT, ignore_errors=True)
    _OUT.mkdir(parents=True, exist_ok=True)
    yield


def _evidence() -> dict:
    """造一份真实的 Build 完成证据：产物文件必须真的落盘，发布步骤才会照抄。"""
    files = _WORK / "build" / "files"
    files.mkdir(parents=True, exist_ok=True)
    artifact = files / "file-0001.mp4"
    artifact.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 48)
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    return {"output": {
        "result_rel": str(_WORK / "build" / "result.json"),
        "outputs": [{"path": "files/file-0001.mp4", "name": "final.video",
                      "kind": "build-file", "media_type": "video/mp4",
                      "bytes": artifact.stat().st_size, "sha256": digest}]}}


def _full_script(final: dict | None = None) -> dict:
    # 终态由 sync-local（内部 converge）给出：observe 严格只读、永远返回 accepted，
    # 编排口靠它等终态会一直等到超时，所以这里 mock 的必须是 sync-local。
    synced = {"state": "succeeded", "resync_allowed": False,
              "completion_evidence": _evidence()}
    synced.update(final or {})
    return {
        rep.VALIDATE_PATH: lambda body: _ok_step({"draft_ref": "draft-ref-1"}),
        rep.PREFLIGHT_PATH: lambda body: _ok_step({"preflight_ref": "pf-ref-1",
                                                   "can_execute": True,
                                                   "requires_approval": True,
                                                   "mode": "local_only"}),
        rep.APPROVE_PATH: lambda body: _ok_step({"approval_ref": "ap-ref-1",
                                                 "mode": "local_only"}),
        rep.SUBMIT_PATH: lambda body: _ok_step({"operation_ref": "op-ref-1"}),
        rep.SYNC_LOCAL_PATH: lambda body: _ok_step(synced),
    }


PAYLOAD = {"task_id": "task-1", "template_id": "koubo", "output_dir": str(_OUT),
           "replace": {"姓名": "老大"}, "asset_paths": [r"D:\a.mp4"]}


# ------------------------------------------------------------------ 快乐路径
def test_pipeline_runs_seven_steps_in_contract_order() -> None:
    upstream = FakeUpstream(_full_script())
    receipt = rep.run_pipeline(upstream, PAYLOAD, run_timeout=5, poll_seconds=0.01)

    assert upstream.paths() == [
        rep.VALIDATE_PATH, rep.PREFLIGHT_PATH, rep.APPROVE_PATH,
        rep.SUBMIT_PATH, rep.SYNC_LOCAL_PATH]
    assert receipt["ok"] is True
    assert receipt["state"] == "complete"
    assert receipt["artifact_path"] == str(_OUT / "file-0001.mp4")
    assert receipt["draft_ref"] == "draft-ref-1"
    assert receipt["operation_ref"] == "op-ref-1"


def test_pipeline_forwards_server_minted_refs_unchanged() -> None:
    """ref 必须原样往下一步传：谁都不许自己造 ref、改名或缓存复用。"""
    upstream = FakeUpstream(_full_script())
    rep.run_pipeline(upstream, PAYLOAD, run_timeout=5, poll_seconds=0.01)
    bodies = {path: body for _method, path, body in upstream.calls}
    assert bodies[rep.PREFLIGHT_PATH]["draft_ref"] == "draft-ref-1"
    assert bodies[rep.APPROVE_PATH]["preflight_ref"] == "pf-ref-1"
    assert bodies[rep.SUBMIT_PATH]["approval_ref"] == "ap-ref-1"
    assert bodies[rep.SYNC_LOCAL_PATH]["operation_ref"] == "op-ref-1"


def test_pipeline_emits_every_stage_with_progress_inside_its_range() -> None:
    upstream = FakeUpstream(_full_script())
    rep.run_pipeline(upstream, PAYLOAD, run_timeout=5, poll_seconds=0.01)
    job = rep._job_get("task-1")
    stages = [item["stage"] for item in job["stages"]]
    for expected in ("hypit-validate", "hypit-preflight", "hypit-approve",
                     "hypit-submit", "hypit-observe", "hypit-sync", "publishing"):
        assert expected in stages
    for item in job["stages"]:
        low, high = rep.STAGE_RANGES[item["stage"]]
        assert low <= item["progress"] <= high


def test_pipeline_uses_caller_supplied_bundle_without_touching_templates() -> None:
    upstream = FakeUpstream(_full_script())
    payload = dict(PAYLOAD, draft_bundle={"scene": "given"})
    rep.run_pipeline(upstream, payload, run_timeout=5, poll_seconds=0.01)
    sent = [body for _m, path, body in upstream.calls if path == rep.VALIDATE_PATH][0]
    assert sent["bundle"] == {"scene": "given"}


# ------------------------------------------------------------------ 不跳步
@pytest.mark.parametrize("failing_path", [
    rep.VALIDATE_PATH, rep.PREFLIGHT_PATH, rep.APPROVE_PATH, rep.SUBMIT_PATH])
def test_pipeline_stops_immediately_on_step_failure(failing_path: str) -> None:
    from fastapi import HTTPException

    script = _full_script()
    script[failing_path] = lambda body: HTTPException(400, "E_TEST: 这一步失败了")
    upstream = FakeUpstream(script)
    with pytest.raises(HTTPException) as exc:
        rep.run_pipeline(upstream, PAYLOAD, run_timeout=5, poll_seconds=0.01)
    assert "E_TEST" in str(exc.value.detail)
    # 关键：失败之后不能再有任何上游调用（尤其不能偷偷 submit / observe）
    assert upstream.paths()[-1] == failing_path
    assert upstream.paths().count(rep.SUBMIT_PATH) <= (
        1 if failing_path == rep.SUBMIT_PATH else 0)


def test_pipeline_never_retries_submit() -> None:
    from fastapi import HTTPException

    calls = {"submit": 0}

    def submit(body):
        calls["submit"] += 1
        return HTTPException(500, "E_SUBMIT: 上游炸了")

    script = _full_script()
    script[rep.SUBMIT_PATH] = submit
    upstream = FakeUpstream(script)
    with pytest.raises(HTTPException):
        rep.run_pipeline(upstream, PAYLOAD, run_timeout=5, poll_seconds=0.01)
    assert calls["submit"] == 1


def test_pipeline_reports_missing_ref_as_contract_violation() -> None:
    from fastapi import HTTPException

    script = _full_script()
    script[rep.PREFLIGHT_PATH] = lambda body: _ok_step({})  # 上游没给 preflight_ref
    upstream = FakeUpstream(script)
    with pytest.raises(HTTPException) as exc:
        rep.run_pipeline(upstream, PAYLOAD, run_timeout=5, poll_seconds=0.01)
    assert "E_REF_MISSING" in str(exc.value.detail)
    assert rep.PREFLIGHT_PATH not in upstream.paths() or \
        upstream.paths()[-1] == rep.PREFLIGHT_PATH


# ------------------------------------------------------------------ 观察
def test_observe_stops_on_terminal_success() -> None:
    upstream = FakeUpstream({rep.SYNC_LOCAL_PATH: lambda body: _ok_step({"state": "succeeded"})})
    result = rep._observe_until_terminal(upstream, "t", "op", deadline=1e12, poll_seconds=0.01)
    assert result["result"]["state"] == "succeeded"
    assert upstream.paths() == [rep.SYNC_LOCAL_PATH]


def test_observe_raises_on_terminal_failure() -> None:
    from fastapi import HTTPException

    upstream = FakeUpstream({rep.SYNC_LOCAL_PATH: lambda body: _ok_step(
        {"state": "failed", "reason": "chrome 崩了"})})
    with pytest.raises(HTTPException) as exc:
        rep._observe_until_terminal(upstream, "t", "op", deadline=1e12, poll_seconds=0.01)
    assert "E_HYPIT_OBSERVE" in str(exc.value.detail)
    assert "chrome 崩了" in str(exc.value.detail)


def test_observe_fails_fast_on_permanent_verification_rejection() -> None:
    """门禁明确拒绝的复验失败不会自己好转，别把 1800 秒白等完。

    典型场景：成片超过校验上限被 validator 判 `rejected:*`。以前这种情况被当成
    「还没到终态」，编排口一路轮询到超时，用户既拿不到片子也不知道为什么。
    """
    from fastapi import HTTPException

    polls: list[dict] = []

    def _rejected(body):
        polls.append(dict(body))
        return _ok_step({
            "state": "accepted",
            "closure": "completion_evidence_incomplete",
            "completion_incomplete_reason": "rejected:output_too_large",
            "reconciliation_detail": "outputs[0] 超过 16777216 字节",
        })

    upstream = FakeUpstream({rep.SYNC_LOCAL_PATH: _rejected})
    with pytest.raises(HTTPException) as exc:
        rep._observe_until_terminal(upstream, "t", "op", deadline=1e12, poll_seconds=0.01)

    assert "E_HYPIT_ARTIFACT" in str(exc.value.detail)
    assert "超过 16777216 字节" in str(exc.value.detail), "门禁的 detail 要原样带给用户"
    assert len(polls) == 1, "已经明确拒绝就不该再轮询第二次"


def test_observe_times_out_without_claiming_success() -> None:
    from fastapi import HTTPException

    upstream = FakeUpstream({rep.SYNC_LOCAL_PATH: lambda body: _ok_step({"state": "running"})})
    with pytest.raises(HTTPException) as exc:
        rep._observe_until_terminal(upstream, "t", "op",
                                    deadline=__import__("time").time() + 0.05,
                                    poll_seconds=0.01)
    assert "E_HYPIT_OBSERVE" in str(exc.value.detail)
    assert "超时" in str(exc.value.detail)


# ------------------------------------------------------------------ 模板
def test_missing_template_reports_draft_invalid_not_a_fake_bundle() -> None:
    from fastapi import HTTPException

    payload = {"task_id": "t", "template_id": "ranking"}
    with pytest.raises(HTTPException) as exc:
        rep._bundle_for(payload)
    assert "E_HYPIT_DRAFT_INVALID" in str(exc.value.detail)
    assert "ranking" in str(exc.value.detail)


def test_registered_template_builder_is_used() -> None:
    rep.register_template("street", lambda payload: {"scene": payload["template_id"]})
    assert rep._bundle_for({"task_id": "t", "template_id": "street"}) == {"scene": "street"}
    assert "street" in rep.template_ids()


def test_empty_builder_output_is_an_internal_error_not_silent_success() -> None:
    from fastapi import HTTPException

    rep.register_template("koubo", lambda payload: {})
    with pytest.raises(HTTPException) as exc:
        rep._bundle_for({"task_id": "t", "template_id": "koubo"})
    assert "E_TEMPLATE_BUILDER" in str(exc.value.detail)


# ------------------------------------------------------------------ 异步提交
@pytest.mark.parametrize("failure", [False, True])
def test_async_run_returns_before_pipeline_and_deduplicates(monkeypatch, failure):
    import threading
    import time
    from fastapi import HTTPException

    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []
    detail = "E_HYPIT_OBSERVE: 原始失败原因"

    def pipeline(upstream, payload, **kwargs):
        calls.append(payload["task_id"])
        entered.set()
        try:
            assert release.wait(5)
            if failure:
                raise HTTPException(504, detail)
            return {"ok": True, "state": "complete", "artifact_path": "test.mp4"}
        finally:
            finished.set()

    monkeypatch.setattr(rep, "run_pipeline", pipeline)
    client = _client(monkeypatch, {})
    try:
        start = time.monotonic()
        response = client.post(rep.RUN_PATH, json=PAYLOAD, headers={"X-BCH-Token": TOKEN})
        assert time.monotonic() - start < 2
        assert response.status_code == 200
        assert entered.wait(1)
        assert response.json()["state"] == "running"
        assert not finished.is_set()
        assert client.post(rep.RUN_PATH, json=PAYLOAD,
                           headers={"X-BCH-Token": TOKEN}).status_code == 200
        assert len(calls) == 1
    finally:
        release.set()
        assert finished.wait(2)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        status = client.get(rep.STATUS_PATH, params={"task_id": PAYLOAD["task_id"]}).json()
        if status["state"] != "running":
            break
        time.sleep(0.01)
    assert status["state"] == ("failed" if failure else "complete")
    if failure:
        assert status["error"] == detail
    else:
        assert status["receipt"]["artifact_path"] == "test.mp4"
    repeated = client.post(rep.RUN_PATH, json=PAYLOAD,
                           headers={"X-BCH-Token": TOKEN}).json()
    assert repeated["state"] == status["state"]
    assert repeated["error"] == status["error"]
    assert repeated["receipt"] == status["receipt"]
    assert len(calls) == 1


def test_async_thread_start_failure_is_recorded(monkeypatch):
    client = _client(monkeypatch, {})
    original = rep.threading.Thread.start

    def start(thread):
        if thread.name.startswith("hypit-pipeline-"):
            raise RuntimeError("cannot start thread")
        return original(thread)

    monkeypatch.setattr(rep.threading.Thread, "start", start)
    response = client.post(rep.RUN_PATH, json=PAYLOAD, headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 503
    job = rep._job_get(PAYLOAD["task_id"])
    assert job["state"] == "failed"
    assert job["error"] == "E_HYPIT_SUBMIT: 后台线程启动失败"


def test_job_limit_does_not_evict_running_jobs():
    for index in range(rep._MAX_JOBS + 2):
        rep._job_set(str(index), state="running")
    assert rep._job_get("0")["state"] == "running"
    rep._job_set("0", state="complete", receipt={"artifact_path": "test.mp4"})
    assert rep._job_get("0")["receipt"]["artifact_path"] == "test.mp4"


# ------------------------------------------------------------------ 路由层
def _client(monkeypatch, script: dict | None = None) -> TestClient:
    app = FastAPI()
    app.include_router(rep.build_router(None, app=app, token=TOKEN))
    if script is not None:
        monkeypatch.setattr(rep, "_Upstream", lambda _app, _token: FakeUpstream(script))
    return TestClient(app)


def test_routes_are_registered_exactly_three() -> None:
    app = FastAPI()
    router = rep.build_router(None, app=app, token=TOKEN)
    paths = {route.path for route in router.routes}
    assert paths == {rep.RUN_PATH, rep.STATUS_PATH, rep.CANCEL_PATH}


def test_run_requires_local_token(monkeypatch) -> None:
    client = _client(monkeypatch, _full_script())
    assert client.post(rep.RUN_PATH, json=PAYLOAD).status_code == 401
    assert client.post(rep.RUN_PATH, json=PAYLOAD,
                       headers={"X-BCH-Token": "wrong"}).status_code == 401


def test_run_with_token_runs_pipeline(monkeypatch) -> None:
    client = _client(monkeypatch, _full_script())
    response = client.post(rep.RUN_PATH, json=PAYLOAD,
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True and data["state"] == "running"
    import time
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        status = client.get(rep.STATUS_PATH, params={"task_id": PAYLOAD["task_id"]}).json()
        if status["state"] != "running":
            break
        time.sleep(0.01)
    assert status["state"] == "complete", status
    assert status["progress"] == 100
    assert Path(status["receipt"]["artifact_path"]).is_file()


def test_run_rejects_extra_fields_fail_closed(monkeypatch) -> None:
    client = _client(monkeypatch, _full_script())
    response = client.post(rep.RUN_PATH, json=dict(PAYLOAD, token="偷塞的令牌"),
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 400
    assert "E_FIELD_FORBIDDEN" in response.text


def test_run_requires_task_id(monkeypatch) -> None:
    client = _client(monkeypatch, _full_script())
    response = client.post(rep.RUN_PATH, json={"template_id": "koubo"},
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 400
    assert "TASK_ID" in response.text


def test_status_of_unknown_task_is_empty_not_500() -> None:
    app = FastAPI()
    app.include_router(rep.build_router(None, app=app, token=TOKEN))
    data = TestClient(app).get(rep.STATUS_PATH, params={"task_id": "nope"}).json()
    assert data["ok"] is True and data["state"] == "unknown"


def test_status_reports_recorded_progress() -> None:
    app = FastAPI()
    app.include_router(rep.build_router(None, app=app, token=TOKEN))
    rep._stage("t2", "hypit-observe", 72.0, "Build 执行中")
    data = TestClient(app).get(rep.STATUS_PATH, params={"task_id": "t2"}).json()
    assert data["stage"] == "hypit-observe"
    assert data["progress"] == 72.0


def test_cancel_before_operation_ref_records_flag_and_pends(monkeypatch) -> None:
    """预提交阶段（validate/preflight/approve）取消：不能 400 拒绝。

    那时候 operation_ref 还不存在，门禁的 cancel 必然拒绝；唯一的取消途径是记下
    cancel_requested 让流水线自己在下一个检查点停住。所以这里必须 200 + pending，
    而且不能提前伪造 cancelled 终态。
    """
    client = _client(monkeypatch, _full_script())
    rep._job_set("pre-submit", state="running", operation_ref="")
    response = client.post(rep.CANCEL_PATH, json={"task_id": "pre-submit"},
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 200, response.text
    assert response.json()["pending"] is True
    job = rep._job_get("pre-submit")
    assert job["cancel_requested"] is True
    assert job["state"] == "running"


def test_cancel_accepts_operation_ref_in_body(monkeypatch) -> None:
    """operation_ref 是 cancel 的合法字段：别用 run 的白名单把它一起拒了。"""
    script = {rep.CANCEL_UPSTREAM_PATH: lambda body: _ok_step({"status": "cancelled"})}
    client = _client(monkeypatch, script)
    rep._job_set("t4", state="running")
    response = client.post(rep.CANCEL_PATH,
                           json={"task_id": "t4", "operation_ref": "op-body"},
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 200, response.text
    assert response.json()["operation_ref"] == "op-body"


def test_cancel_rejects_extra_fields(monkeypatch) -> None:
    client = _client(monkeypatch, _full_script())
    response = client.post(rep.CANCEL_PATH,
                           json={"task_id": "t5", "operation_ref": "op", "force": True},
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 400
    assert "E_FIELD_FORBIDDEN" in response.text


def test_cancel_forwards_to_gate_and_never_fakes_terminal(monkeypatch) -> None:
    script = {rep.CANCEL_UPSTREAM_PATH: lambda body: _ok_step({"status": "cancelling"})}
    client = _client(monkeypatch, script)
    rep._job_set("t3", state="running", operation_ref="op-9")
    response = client.post(rep.CANCEL_PATH, json={"task_id": "t3"},
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 200
    assert response.json()["operation_ref"] == "op-9"
    assert rep._job_get("t3")["state"] == "cancelled"


def test_pipeline_stops_before_submit_when_cancelled_early() -> None:
    """在 validate 阶段就把取消标志立起来：submit 一次都不能被调用。

    这是预提交取消的真实路径——用户点取消时还没有 operation_ref，门禁的 cancel 必然
    拒绝，只能靠 cancel_requested 让流水线自己停。不测这条，那道闸门就是死代码。
    """
    def _validate_then_cancel(body):
        rep._job_set(str(body["task_id"]), cancel_requested=True)
        return _ok_step({"draft_ref": "draft-ref-1"})

    script = _full_script()
    script[rep.VALIDATE_PATH] = _validate_then_cancel
    upstream = FakeUpstream(script)

    with pytest.raises(rep._Cancelled):
        rep.run_pipeline(upstream, dict(PAYLOAD))

    assert rep.SUBMIT_PATH not in upstream.paths(), "已取消的任务绝不能提交 build"
    assert upstream.paths() == [rep.VALIDATE_PATH], "应该在 validate 之后的下一个检查点就停"


def test_early_cancel_survives_pipeline_startup() -> None:
    """取消在 /run 之后、流水线起步之前到达：启动时不能把标志清零。

    这是用户最早能点取消的窗口——prepare_task_context 可能很慢，这期间点取消
    拿到的是 pending。以前 run_pipeline 会把标志重置掉，于是取消被悄悄抹掉，
    任务照常提交 build。
    """
    rep._job_set("task-1", state="running", cancel_requested=True)
    upstream = FakeUpstream(_full_script())

    with pytest.raises(rep._Cancelled):
        rep.run_pipeline(upstream, dict(PAYLOAD))

    assert upstream.paths() == [], "标志还立着，validate 都不该发出去"


def test_cancel_unknown_task_is_rejected_without_creating_a_record(monkeypatch) -> None:
    """取消不存在的任务：404 拒绝，且不能留下一条僵尸记录。

    `_job_set` 是 setdefault，随手记一条没有 state 的记录会永远清不掉，
    还会挡住同 id 的下一次 /run。
    """
    client = _client(monkeypatch, _full_script())
    response = client.post(rep.CANCEL_PATH, json={"task_id": "never-seen"},
                           headers={"X-BCH-Token": TOKEN})
    assert response.status_code == 404
    assert "E_TASK_NOT_FOUND" in response.text
    assert rep._job_get("never-seen") is None


def test_cancel_during_submit_is_forwarded_and_never_publishes() -> None:
    """submit 那几秒里点取消：拿到 operation_ref 后必须转发门禁 cancel，且绝不发布。

    这是 cancel 端点唯一没法立刻转发的时间窗（那时还没有 operation_ref，只能记标志）。
    如果不在这里兑现，任务对外报「已取消」而门禁接着渲染，最后还会发布产物。
    """
    cancelled: list[dict] = []

    def _submit_while_cancelled(body):
        # 用户正好卡在 submit 阻塞期间点了取消：cancel 端点只能记标志
        rep._job_set(str(body["task_id"]), cancel_requested=True)
        return _ok_step({"operation_ref": "op-ref-1"})

    script = _full_script()
    script[rep.SUBMIT_PATH] = _submit_while_cancelled
    script[rep.CANCEL_UPSTREAM_PATH] = lambda body: (
        cancelled.append(dict(body)), _ok_step({"status": "cancelled"}))[1]
    upstream = FakeUpstream(script)

    with pytest.raises(rep._Cancelled):
        rep.run_pipeline(upstream, dict(PAYLOAD))

    assert cancelled == [{"task_id": "task-1", "operation_ref": "op-ref-1"}], \
        "取消必须转给门禁，不能只在本地停下"
    assert rep.SYNC_LOCAL_PATH not in upstream.paths(), "已取消的任务不许走到发布"
