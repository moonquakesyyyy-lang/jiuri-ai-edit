import json
import threading

from agent_harness import new_session
from jiuri.agent_tool_registry import TOOLS


REPORT = {
    "summary": "现有证据足以支持先做短开场。",
    "findings": [{"point": "开场需要先给场景", "evidence": "资料提到先展示问题",
                  "source_ids": [], "severity": "info"}],
    "next_actions": ["补充一个开场镜头"], "confidence": "medium", "limitations": "未做真实成片评测",
}


class Gateway:
    def __init__(self, fail_role=""):
        self.calls = []
        self.fail_role = fail_role
        self.lock = threading.Lock()

    def agent_status(self):
        return {"ready": True, "configured": True}

    def request(self, path, method="POST", body=None, **kwargs):
        with self.lock:
            self.calls.append(body)
        if self.fail_role and self.fail_role in str((body or {}).get("system", "")):
            raise RuntimeError("synthetic role failure")
        return {"reply": json.dumps(REPORT, ensure_ascii=False)}


def payload(**overrides):
    body = {"roles": ["research", "script"], "objective": "检查开场与资料证据",
            "client_request_id": "spec-one", "confirm_model_calls": True}
    body.update(overrides)
    return body


def test_specialists_require_explicit_model_billing_confirmation(service, api, monkeypatch):
    gateway = Gateway()
    sessions = service.ctx.agent_sessions
    monkeypatch.setattr(sessions, "_intent_gateway", lambda: gateway)
    sid = new_session(api)
    try:
        sessions._specialists().run(sid, payload(confirm_model_calls=False))
    except Exception as exc:
        assert getattr(exc, "code", "") == "E_SPECIALIST_COST_CONFIRM"
    else:
        raise AssertionError("billing confirmation was not required")
    assert gateway.calls == []


def test_specialists_run_parallel_roles_and_are_available_to_main_context(service, api, monkeypatch):
    gateway = Gateway()
    sessions = service.ctx.agent_sessions
    monkeypatch.setattr(sessions, "_intent_gateway", lambda: gateway)
    sid = new_session(api)
    result = sessions._specialists().run(sid, payload())
    assert result["all_failed"] is False and len(result["reports"]) == 2
    assert {item["role"] for item in result["reports"]} == {"research", "script"}
    assert len(gateway.calls) == 2
    assert all(item["ok"] for item in result["reports"])
    listed = sessions._specialists().list(sid)
    assert listed[0]["subtask_id"] == result["subtask_id"]
    _, context = sessions._model_context(sid, "查看专家意见", "next")
    assert context["specialists"][0]["subtask_id"] == result["subtask_id"]
    assert context["specialists"][0]["reports"][0]["summary"]
    assert "run_specialists" not in TOOLS


def test_specialist_replay_reuses_one_result_and_rejects_changed_body(service, api, monkeypatch):
    gateway = Gateway()
    sessions = service.ctx.agent_sessions
    monkeypatch.setattr(sessions, "_intent_gateway", lambda: gateway)
    sid = new_session(api)
    first = sessions._specialists().run(sid, payload(client_request_id="replay"))
    second = sessions._specialists().run(sid, payload(client_request_id="replay"))
    assert first == second and len(gateway.calls) == 2
    try:
        sessions._specialists().run(sid, payload(client_request_id="replay", objective="换了目标"))
    except Exception as exc:
        assert getattr(exc, "code", "") == "E_SPECIALIST_IDEMPOTENCY"
    else:
        raise AssertionError("changed replay body was accepted")


def test_partial_role_failure_is_visible_and_does_not_fake_success(service, api, monkeypatch):
    gateway = Gateway("脚本策划")
    sessions = service.ctx.agent_sessions
    monkeypatch.setattr(sessions, "_intent_gateway", lambda: gateway)
    sid = new_session(api)
    result = sessions._specialists().run(sid, payload(client_request_id="partial"))
    assert result["partial"] is True and result["failed_roles"] == ["script"]
    by_role = {item["role"]: item for item in result["reports"]}
    assert by_role["research"]["ok"] is True
    assert by_role["script"]["ok"] is False
    assert "synthetic role failure" in by_role["script"]["error"]["message"]


def test_invented_source_citation_fails_the_role(service, api, monkeypatch):
    gateway = Gateway()
    sessions = service.ctx.agent_sessions
    monkeypatch.setattr(sessions, "_intent_gateway", lambda: gateway)
    sid = new_session(api)
    fake = dict(REPORT)
    fake["findings"] = [{"point": "引用不存在", "evidence": "伪造来源",
                         "source_ids": ["source_not_in_project"], "severity": "warning"}]
    gateway.request = lambda *args, **kwargs: {"reply": json.dumps(fake, ensure_ascii=False)}
    result = sessions._specialists().run(sid, payload(roles=["research"], client_request_id="fake-source"))
    assert result["all_failed"] is True
    assert result["reports"][0]["ok"] is False
    assert "来源编号" in result["reports"][0]["error"]["message"]


def test_specialist_routes_are_session_scoped(service, api, monkeypatch):
    gateway = Gateway()
    sessions = service.ctx.agent_sessions
    monkeypatch.setattr(sessions, "_intent_gateway", lambda: gateway)
    sid = new_session(api)
    result = sessions._specialists().run(sid, payload(roles=["research"], client_request_id="route-one"))
    status, body, _ = api.get(f"/api/v1/agent/sessions/{sid}/specialists")
    assert status == 200 and body["runs"][0]["subtask_id"] == result["subtask_id"]
    status, body, _ = api.get(f"/api/v1/agent/sessions/{sid}/specialists/{result['subtask_id']}")
    assert status == 200 and body["objective"] == result["objective"]
    other = new_session(api)
    status, _, _ = api.get(f"/api/v1/agent/sessions/{other}/specialists/{result['subtask_id']}")
    assert status == 404
