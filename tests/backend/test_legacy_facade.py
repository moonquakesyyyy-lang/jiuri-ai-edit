"""Contract regressions over two REAL local HTTP servers (no model/provider traffic).
The miniature legacy server implements the original profile keep/delete semantics.
It is a protocol fixture, not proof of FFmpeg or cloud-model execution.
"""
import copy
import json
import threading
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from conftest import Api
from jiuri.legacy_api import normalize_legacy_job
from jiuri.server import JiuriService


def test_gateway_reports_response_timeout_separately_from_connection_failure():
    from jiuri.legacy_api import LegacyGateway, LegacyAPIError

    entered = threading.Event()
    release = threading.Event()

    class SlowHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            entered.set()
            release.wait(5)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ready = {"ready": True, "baseUrl": f"http://127.0.0.1:{server.server_port}"}
    gateway = LegacyGateway(SimpleNamespace(legacy=SimpleNamespace(
        info=lambda: ready, token="local-timeout-test")))
    try:
        with pytest.raises(LegacyAPIError) as raised:
            gateway.request("/api/ai/chat", "POST", {"prompt": "hello"}, timeout=.1)
        assert entered.is_set()
        assert raised.value.status == 504
        assert raised.value.message == "等待包内原引擎响应超时（0.1 秒）"
        assert "连接失败" not in raised.value.message
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def legacy_facade(tmp_path):
    state = {"profiles": [{"name": "主模型", "provider": "custom", "base_url": "http://127.0.0.1:9/v1",
                            "model": "sample", "key": "existing-main-secret"},
                           {"name": "保留图像", "provider": "custom", "model": "image", "key": "untouched-image-secret"}],
             # 与原引擎 _agent_precheck 一致：出方案用到的文字角色都要映射到有密钥的档案
             "roles": {"copy": "主模型", "titles": "主模型", "storyboard": "主模型", "chat": "主模型",
                       "analyze": "主模型", "hunjian": "主模型", "image": "保留图像"}, "calls": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, code, payload):
            data = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def dispatch(self):
            assert self.headers.get("X-BCH-Token") == "legacy-control-token"
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            state["calls"].append((self.command, self.path, body))
            if self.path.startswith("/api/video/capability?"):
                return self.answer(200, {"query": parse_qs(urlsplit(self.path).query)})
            if self.path == "/api/settings/ai":
                if self.command == "PUT":
                    old = {p["name"]: p for p in state["profiles"] if p["name"] not in body.get("delete", [])}
                    updated = []
                    for p in body["profiles"]:
                        p = dict(p)
                        if p.get("key") in ("", "***", None):
                            p["key"] = old.get(p["name"], {}).get("key", "")
                        updated.append(p)
                    state["profiles"] = updated
                    state["roles"] = body["roles"]
                    return self.answer(200, {"ok": True})
                public = []
                for p in state["profiles"]:
                    item = {k: v for k, v in p.items() if k != "key"}
                    item.update(has_key=bool(p["key"]), key_masked="***" if p["key"] else "", needs_key=True)
                    public.append(item)
                return self.answer(200, {"profiles": public, "roles": state["roles"]})
            if self.path == "/api/agent/plan":
                return self.answer(200, {"job_id": "job-real-contract"})
            if self.path == "/api/jobs/job-real-contract":
                return self.answer(200, {"id": "job-real-contract", "status": "done", "result": {"plan_id": "plan-1"}})
            if self.path == "/api/jobs/job-shape":
                # 旧引擎 web_server.job_detail：brief() + log_tail 覆盖为字符串数组
                return self.answer(200, {"id": "job-shape", "module": "remix", "title": "样例",
                                         "status": "done", "progress": 1.0,
                                         "log_tail": ["开始渲染", "完成"],
                                         "outputs": ["/out/a.mp4"], "result": {"plan_id": "plan-1"}})
            if self.path == "/api/jobs/job-interrupted":
                # 旧账本里 error 为空的中断任务：门面必须补出可读原因
                return self.answer(200, {"id": "job-interrupted", "status": "interrupted", "error": ""})
            if self.path == "/api/jobs/job-interrupted-text":
                # web_server.Job.from_record 真实写法：状态和原因一起固化
                return self.answer(200, {"id": "job-interrupted-text", "status": "interrupted",
                                         "error": "进程重启，任务中断（旧账本）"})
            if self.path == "/api/jobs/job-odd-status":
                return self.answer(200, {"id": "job-odd-status", "status": "some-new-state", "error": ""})
            if self.path == "/api/agent/plans/plan-1":
                return self.answer(200, {"plan": {"plan_id": "plan-1", "scenes": [{"voiceover": "example"}]}})
            if self.path == "/api/agent/plans":
                return self.answer(200, {"plans": [{"plan_id": "plan-1"}]})
            if self.path == "/api/agent/execute":
                return self.answer(409, {"detail": "需要显式确认重复付费执行"})
            if self.path == "/api/ai/test":
                return self.answer(200, {"ok": False, "error": "fixture upstream failure"})
            if self.path == "/api/hypit/status":
                return self.answer(200, {"enabled": False, "reason": "project not initialized"})
            return self.answer(404, {"detail": "not found"})

        do_GET = dispatch
        do_POST = dispatch
        do_PUT = dispatch

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ready = {"ready": True, "baseUrl": f"http://127.0.0.1:{server.server_port}",
             "moduleCount": 21, "sourceVersion": "3.2.19", "error": ""}
    service = JiuriService(data_dir=str(tmp_path / "facade"), start_worker=False)
    service.ctx.legacy = SimpleNamespace(info=lambda: dict(ready), token="legacy-control-token")
    service.start()
    try:
        yield Api(service.base_url, service.token), state, ready
    finally:
        service.stop()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_status_uses_frozen_supervisor_fields(legacy_facade):
    api, _, _ = legacy_facade
    code, data, _ = api.get("/api/v1/legacy/status")
    assert code == 200
    assert data["ready"] is True and data["available"] is True
    assert data["url"] == data["baseUrl"]
    assert data["module_count"] == 21 and data["version"] == "3.2.19"


def test_facade_requires_v2_credential(legacy_facade):
    api, state, _ = legacy_facade
    assert api.get("/api/v1/legacy/status", token="")[0] == 401
    assert state["calls"] == []


def test_video_capability_preserves_selected_resolution_query(legacy_facade):
    api, _, _ = legacy_facade
    code, body, _ = api.get('/api/v1/video/capability?kind=i2v&resolution=1080P')
    assert code == 200
    assert body['query'] == {'kind': ['i2v'], 'resolution': ['1080P']}
    code, body, _ = api.get('/api/v1/video/capability?kind=r2v')
    assert code == 200
    assert body['query'] == {'kind': ['r2v']}


def test_profile_reads_same_source_without_secret(legacy_facade):
    api, _, _ = legacy_facade
    code, data, _ = api.get("/api/v1/settings")
    assert code == 200 and data["llm"]["source"] == "legacy"
    assert data["llm"]["api_key_set"] is True
    assert data["llm"]["api_key"] == ""
    assert "existing-main-secret" not in json.dumps(data)


def test_save_preserves_other_profiles_and_roles(legacy_facade):
    api, state, _ = legacy_facade
    roles = copy.deepcopy(state["roles"])
    code, result, _ = api.put("/api/v1/settings", {"llm": {"model": "changed", "api_key": "new-realistic-secret"}})
    assert code == 200, result
    assert state["profiles"][0]["key"] == "new-realistic-secret"
    assert state["profiles"][1]["key"] == "untouched-image-secret"
    assert state["roles"] == roles
    assert "new-realistic-secret" not in json.dumps(result)


def test_clear_key_really_clears_original_profile(legacy_facade):
    api, state, _ = legacy_facade
    code, data, _ = api.put("/api/v1/settings", {"llm": {"clear_api_key": True}})
    assert code == 200, data
    assert state["profiles"][0]["key"] == ""
    assert state["profiles"][1]["key"] == "untouched-image-secret"
    assert data["llm"]["api_key_set"] is False
    assert api.get("/api/v1/agent/status")[1]["configured"] is False
    assert api.post("/api/v1/agent/plan", {"idea": "sample"})[0] == 400


def test_agent_proxy_job_plan_and_error_status(legacy_facade):
    api, _, _ = legacy_facade
    code, data, _ = api.post("/api/v1/agent/plan", {"idea": "sample", "video_dir": "sample-dir"})
    assert code == 200, data
    # 上游只回 {"job_id": ...}；v2 门面在此之上补「这个入口读哪个角色/档案」的来源字段
    # （P0-3：`generated_by` 此刻只能是 pending，产物要等方案落盘后再标注）。
    assert data["job_id"] == "job-real-contract"
    assert data["generated_by"] == "pending"
    assert data["entry"]["entry"] == "plan" and data["entry"]["role"] == "storyboard"
    assert "role_map" in data
    code, job, _ = api.get("/api/v1/agent/jobs/job-real-contract")
    assert code == 200, job
    assert job["id"] == "job-real-contract" and job["status"] == "done"
    assert job["result"] == {"plan_id": "plan-1"}
    # done 是成功终态：上游没有 error 时门面要保持空串，不得补「任务未成功完成」。
    assert job["error"] == ""
    # 任务快照同样带来源标注：任务入口不读「今天谁挂着角色」，读任务自己的字段。
    assert job["entry"]["entry"] == "task"
    plan_body = api.get("/api/v1/agent/plans/plan-1")[1]
    assert plan_body["plan"]["scenes"]
    assert plan_body["plan"]["generated_by"] in {"model", "fallback", "unknown"}
    code, error, _ = api.post("/api/v1/agent/execute", {"plan_id": "plan-1"})
    assert code == 409 and "重复付费" in error["error"]["message"]


def test_job_detail_keeps_contract_shapes(legacy_facade):
    """锁定 jobs 合同形状，避免前端依赖的字段被上游改动悄悄改掉。

    依据旧引擎源码 web_server.py:771-778（job_detail = brief() + log_tail 覆写）：
    id 必须等于请求里的 job_id（brief() 取的就是 self.id，而 self.id 是 store 的键），
    log_tail 是字符串数组，outputs 是字符串数组，done 的 result 带 plan_id。
    """
    api, _, _ = legacy_facade
    code, data, _ = api.get("/api/v1/agent/jobs/job-shape")
    assert code == 200, data
    assert data["id"] == "job-shape"
    assert data["status"] == "done" and data["result"]["plan_id"] == "plan-1"
    assert data["error"] == ""
    assert isinstance(data["log_tail"], list) and all(isinstance(x, str) for x in data["log_tail"])
    assert isinstance(data["outputs"], list) and all(isinstance(x, str) for x in data["outputs"])


def test_interrupted_legacy_job_is_terminal_with_reason(legacy_facade):
    """重启遗留的 queued/running 会被旧引擎固化成 interrupted。

    前端已按失败展示（agent-store 里判 error/cancelled/interrupted），但空原因会让
    「为什么失败」丢掉，所以门面必须补一句可读说明，且不得改写状态语义。
    """
    api, _, _ = legacy_facade
    code, data, _ = api.get("/api/v1/agent/jobs/job-interrupted")
    assert code == 200, data
    assert data["status"] == "interrupted"
    assert data["error"] == "进程重启，任务中断"


def test_interrupted_legacy_job_keeps_original_reason(legacy_facade):
    api, _, _ = legacy_facade
    code, data, _ = api.get("/api/v1/agent/jobs/job-interrupted-text")
    assert code == 200, data
    assert data["status"] == "interrupted"
    assert data["error"] == "进程重启，任务中断（旧账本）"


def test_unknown_legacy_status_is_not_silently_rewritten(legacy_facade):
    api, _, _ = legacy_facade
    code, data, _ = api.get("/api/v1/agent/jobs/job-odd-status")
    assert code == 200, data
    assert data["status"] == "some-new-state"
    assert data["error"] == ""


def test_offline_does_not_report_a_successful_local_save(legacy_facade):
    api, state, ready = legacy_facade
    ready.update(ready=False, error="boot failure")
    code, data, _ = api.put("/api/v1/settings", {"llm": {"model": "not-saved"}})
    assert code == 503 and "boot failure" in data["error"]["message"]
    assert state["profiles"][0]["model"] == "sample"


def test_connection_test_is_not_a_fake_success(legacy_facade):
    """连不通就是连不通，而且必须留下可诊断信息。

    v2.2.2 起 `/api/v1/ai/test` 返回的是**探测响应本体**（`docs/ai-probe-contract.md`）：
    `ok/code/message/http_status/request_url/attempts`，不再有旧的
    `status_code/response_text/error_message` 三件套。这里断言新契约里
    「不是假成功」的那部分：ok=False、错误码明确、且不谎报 HTTP 状态。
    """
    api, _, _ = legacy_facade
    code, data, _ = api.post("/api/v1/ai/test", {"base_url": "http://127.0.0.1:9/v1", "model": "sample"})
    assert code == 200 and data["ok"] is False
    assert data["code"] in {"E_DNS", "E_TIMEOUT", "E_SDK", "E_ENGINE"}, data
    assert data["message"], "失败必须给可读原因，不许只说类名"
    assert data["request_url"].endswith("/chat/completions") or data["request_url"] == ""
    # 失败时不许给出「看起来能用」的规范地址
    assert data["resolved_base_url"] == ""
    assert api.get("/api/v1/hypit/status")[1]["enabled"] is False


def test_done_job_without_error_is_successful_over_http(legacy_facade):
    """真实 GET 出口：done 且上游没写 error 时，error 必须为空串而不是失败说明。

    回归依据：normalize_legacy_job 早先把 done 也算作「需要失败原因」的终态，
    成功任务在快照里长出「任务未成功完成」，前端因此把成功当失败展示。
    """
    api, state, _ = legacy_facade
    code, data, _ = api.get("/api/v1/agent/jobs/job-real-contract")
    assert code == 200, data
    assert data["id"] == "job-real-contract" and data["status"] == "done"
    assert data["result"] == {"plan_id": "plan-1"}
    assert data["error"] == ""
    assert state["calls"][-1][1] == "/api/jobs/job-real-contract"


_DONE_ERROR_ABSENT = "absent"


@pytest.mark.parametrize("error_value", [_DONE_ERROR_ABSENT, None, "", "   ", "\t\n "])
def test_done_terminal_job_without_error_stays_successful(error_value):
    """纯函数：done 的 error 缺失/None/空白都归一为空串，不制造失败原因。"""
    job = {"id": "job-done-pure", "status": "done", "result": {"plan_id": "plan-1"}}
    if error_value != _DONE_ERROR_ABSENT:
        job["error"] = error_value
    out = normalize_legacy_job(job)
    assert out is not job
    assert out["status"] == "done"
    assert out["error"] == ""
    assert out["result"] == {"plan_id": "plan-1"} and out["id"] == "job-done-pure"


@pytest.mark.parametrize("status", ["error", "cancelled", "interrupted"])
def test_failed_terminal_status_keeps_a_readable_reason(status):
    """真失败/被中断的终态仍然补默认原因，默认文案不回归成空串。"""
    out = normalize_legacy_job({"id": "job-failed", "status": status, "error": "  "})
    expected = "进程重启，任务中断" if status == "interrupted" else "任务未成功完成"
    assert out["status"] == status
    assert out["error"] == expected


def test_terminal_job_keeps_upstream_reason_trimmed():
    """上游写了诊断就保留（只去首尾空白），不擅自清除也不改写。"""
    failed = normalize_legacy_job({"status": "error", "error": "  上游真实报错  "})
    assert failed["error"] == "上游真实报错"
    done = normalize_legacy_job({"status": "done", "error": "\n 渲染完成但有告警 \t"})
    assert done["error"] == "渲染完成但有告警"


def test_normalize_does_not_touch_the_incoming_job():
    """返回浅拷贝：调用方的 job（含 error=None）不被改写，缺键也不被补键。"""
    job = {"id": "job-immutable", "status": "done", "error": None, "result": {"plan_id": "plan-1"}}
    before = copy.deepcopy(job)
    out = normalize_legacy_job(job)
    assert job == before and job["error"] is None
    assert out is not job and out["error"] == ""
    interrupted = {"id": "job-interrupted-pure", "status": "interrupted"}
    normalize_legacy_job(interrupted)
    assert "error" not in interrupted


def test_non_terminal_and_unknown_status_pass_through_unchanged():
    """非终态与未知状态原样返回：不补 error、不改写 status。"""
    running = {"id": "job-running", "status": "running", "error": None}
    assert normalize_legacy_job(running) is running
    odd = {"id": "job-odd-pure", "status": "some-new-state", "error": ""}
    out = normalize_legacy_job(odd)
    assert out["status"] == "some-new-state" and out["error"] == ""
    assert normalize_legacy_job("not-a-dict") == "not-a-dict"
