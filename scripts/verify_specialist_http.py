"""Exercise specialist routes over isolated loopback HTTP.

python scripts/verify_specialist_http.py --lab artifacts/specialist-http-new
Use --exe PATH for a Worker with empty model settings. --serve keeps the
restarted service available until lab/STOP exists or --serve-seconds expires.
server.json contains the current token, URL and sid for isolated UI checks.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from verify_creation_flow_http import Backend, install_network_guard, require, sha256, write_json
from verify_release_alignment import http


ROOT = Path(__file__).resolve().parents[1]
SOURCE_FILES = ("specialist_runs.py", "agent_session_api.py", "agent_session_service.py")


class FakeGateway:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.barrier = threading.Barrier(2, timeout=5)
        self.source_id = ""
        self.foreign_source_id = ""

    def agent_status(self):
        return {"ready": True, "configured": True}

    def request(self, path, method="POST", body=None, **kwargs):
        identifier = body["logical_request_id"]
        role = identifier.rsplit(":", 1)[-1]
        entry = {"logical_request_id": identifier, "role": role,
                 "started": time.perf_counter(), "thread": threading.get_ident()}
        with self.lock:
            self.calls.append(entry)
        try:
            require(path == "/api/ai/chat" and method == "POST", "Unexpected gateway endpoint")
            if ":parallel:" in identifier:
                self.barrier.wait()
            if ":partial:" in identifier and role == "script":
                raise RuntimeError("controlled script role failure")
            source_id = self.source_id
            if ":forged:" in identifier:
                source_id = "source_invented"
            if ":foreign:" in identifier:
                source_id = self.foreign_source_id
            result = {"summary": "受控验收：先确认共读目标，再组织开场。",
                      "findings": [{"point": "共读安排", "evidence": "每天共读十分钟。",
                                    "source_ids": [source_id], "severity": "info"}],
                      "next_actions": ["围绕已确认资料编排开场"], "confidence": "medium",
                      "limitations": "本报告来自验收测试网关。"}
            return {"reply": json.dumps(result, ensure_ascii=False)}
        finally:
            entry["finished"] = time.perf_counter()


class ModelSentinel:
    def __init__(self):
        self.calls = []
        calls = self.calls

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append({"method": self.command, "path": self.path})
                self.send_response(503)
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_port

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def payload(request_id, **overrides):
    return {"roles": ["research", "script"], "objective": "核对共读资料与开场",
            "client_request_id": request_id, "confirm_model_calls": True, **overrides}


class Verification:
    def __init__(self, backend, lab, report, sentinel):
        self.backend, self.lab, self.report, self.sentinel = backend, lab, report, sentinel
        self.gateway = FakeGateway() if not backend.executable else None
        self.sid = self.other = ""
        self.prefix = ""

    def check(self, name, condition, **facts):
        self.report["checks"].append({"name": name, "ok": bool(condition), **facts})
        write_json(self.lab / "report.json", self.report)
        require(condition, name)

    def request(self, method, path, body=None, expected=200, code=None):
        status, result = http(method, self.backend.base + "/api/v1" + path,
                              self.backend.token, body, self.backend.timeout)
        record = {"method": method, "path": path, "body": body, "status": status, "response": result}
        self.report["requests"].append(record)
        write_json(self.lab / "report.json", self.report)
        require(status == expected, f"{method} {path}: expected {expected}, got {status}: {result}")
        if code:
            require(result.get("detail", {}).get("code") == code, f"Expected error {code}: {result}")
        return result

    def session(self):
        return self.request("POST", "/agent/sessions", {"workspace": "agent",
                            "output_dir": str(self.lab / "outputs")})["session"]["session_id"]

    def seed(self, sid):
        sessions = self.backend.instance.ctx.agent_sessions
        article = {"url": "https://specialist-fixture.invalid/reading", "title": "受控共读资料",
                   "text": "每天共读十分钟。", "retrieved_at": "2026-11-15T00:00:00Z",
                   "extraction_method": "offline_fixture"}
        source = sessions._project_knowledge().save_source(sid, article)
        self.request("PUT", f"/agent/sessions/{sid}/knowledge", {
            "content": {"entries": [{"id": "reading", "claim": "安排共读",
                                     "source_id": source["source_id"], "quote": article["text"]}],
                        "notes": "HTTP 专业协作验收资料"},
            "base_revision": 0, "client_request_id": "knowledge"})
        return source["source_id"]

    def events(self):
        return self.request("GET", f"/agent/sessions/{self.sid}/events?after_seq=0")["events"]

    def run(self):
        initial = self.request("GET", "/agent/sessions")
        self.check("fresh_session_store", initial.get("sessions") == [])
        self.sid, self.other = self.session(), self.session()
        self.prefix = f"/agent/sessions/{self.sid}/specialists"
        if self.gateway:
            self.backend.instance.ctx.legacy = self.gateway
            self.gateway.source_id = self.seed(self.sid)
            self.gateway.foreign_source_id = self.seed(self.other)
        self.request("POST", self.prefix, payload("denied", confirm_model_calls=False),
                     expected=409, code="E_SPECIALIST_COST_CONFIRM")
        self.request("POST", self.prefix, payload("unknown", roles=["unknown"]),
                     expected=422, code="E_SPECIALIST_ROLES")
        self.request("POST", self.prefix, payload("bad-source", source_id="invented"),
                     expected=422, code="E_SPECIALIST_ARGS")
        self.check("rejected_inputs_zero_calls", not self.sentinel.calls
                   and (not self.gateway or not self.gateway.calls))
        if self.gateway:
            self.source_checks()
        else:
            self.worker_checks()
        before = self.request("GET", self.prefix)
        before_events = self.events()
        self.backend.stop()
        self.backend.start()
        self.check("restart_list_persisted", self.request("GET", self.prefix) == before)
        self.check("restart_events_persisted", self.events() == before_events)
        if self.gateway:
            self.backend.instance.ctx.legacy = self.gateway
            replay = self.request("POST", self.prefix, payload("parallel"))
            self.check("restart_replay_zero_calls", replay == self.report["parallel_response"]
                       and len(self.gateway.calls) == 6)
            for run in before["runs"]:
                detail = self.request("GET", self.prefix + "/" + run["subtask_id"])
                self.check("restart_detail_" + run["subtask_id"], detail == run)
        selection = self.request("GET", "/agent/selection/agent")
        self.request("PUT", "/agent/selection/agent", {"session_id": self.sid,
                     "expected_revision": selection["revision"]})
        with sqlite3.connect(f"file:{(self.lab / 'data/tasks.db').as_posix()}?mode=ro", uri=True) as database:
            tasks = database.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            records = database.execute("SELECT COUNT(*) FROM agent_session_events "
                                       "WHERE event_type='specialist_result'").fetchone()[0]
        self.check("isolated_database_no_render_tasks", tasks == 0)
        self.check("persisted_report_count", records == (4 if self.gateway else 0), count=records)
        self.check("model_endpoint_zero_requests", not self.sentinel.calls)
        return {"sid": self.sid, "sessionId": self.sid, "other_sid": self.other}

    def source_checks(self):
        result = self.request("POST", self.prefix, payload("parallel"))
        self.report["parallel_response"] = result
        calls = self.gateway.calls
        overlap = min(entry["finished"] for entry in calls) - max(entry["started"] for entry in calls)
        self.check("two_roles_parallel", len(calls) == 2 and overlap > 0
                   and len({entry["thread"] for entry in calls}) == 2, overlap_seconds=overlap)
        self.check("two_valid_reports", result["ok"] and not result["all_failed"]
                   and result["roles"] == ["research", "script"]
                   and len(result["reports"]) == 2 and result["model_calls"] == 2
                   and all(item["ok"] and item["report"]["findings"][0]["source_ids"]
                           == [self.gateway.source_id] for item in result["reports"]))
        replay = self.request("POST", self.prefix, payload("parallel"))
        self.check("idempotent_replay_zero_calls", replay == result and len(calls) == 2)
        for override in ({"objective": "改为审核其他目标"}, {"roles": ["research"]}):
            self.request("POST", self.prefix, payload("parallel", **override),
                         expected=409, code="E_SPECIALIST_IDEMPOTENCY")
        self.request("POST", self.prefix, payload("parallel", confirm_model_calls=False),
                     expected=409, code="E_SPECIALIST_COST_CONFIRM")
        self.check("conflicts_and_unconfirmed_replay_zero_calls", len(calls) == 2)
        partial = self.request("POST", self.prefix, payload("partial"))
        by_role = {item["role"]: item for item in partial["reports"]}
        self.check("partial_failure_preserves_success", partial["partial"] and partial["ok"]
                   and partial["failed_roles"] == ["script"] and by_role["research"]["ok"]
                   and not by_role["script"]["ok"] and "report" not in by_role["script"]
                   and by_role["script"]["error"]["code"] == "E_SPECIALIST_ROLE")
        for name in ("forged", "foreign"):
            invalid = self.request("POST", self.prefix, payload(name, roles=["research"]))
            failure = invalid["reports"][0]
            self.check(name + "_source_role_failed", invalid["all_failed"] and not invalid["ok"]
                       and not failure["ok"] and "report" not in failure
                       and failure["error"]["code"] == "E_SPECIALIST_ROLE")
        listed = self.request("GET", self.prefix)
        detail = self.request("GET", self.prefix + "/" + result["subtask_id"])
        other_prefix = f"/agent/sessions/{self.other}/specialists"
        self.check("list_and_detail_owned", listed["count"] == 4
                   and {key: value for key, value in detail.items() if key != "seq"}
                   == {key: value for key, value in result.items() if key != "ok"})
        self.check("other_session_list_empty", self.request("GET", other_prefix)["runs"] == [])
        self.request("GET", other_prefix + "/" + result["subtask_id"],
                     expected=404, code="E_SPECIALIST_NOT_FOUND")
        self.check("other_session_detail_denied", True)
        events = [event for event in self.events() if event["type"] == "specialist_result"]
        self.check("four_real_specialist_events", len(events) == 4)

    def worker_checks(self):
        status, result = http("POST", self.backend.base + "/api/v1" + self.prefix,
                              self.backend.token, payload("missing-model"), self.backend.timeout)
        self.report["requests"].append({"method": "POST", "path": self.prefix,
            "body": payload("missing-model"), "status": status, "response": result})
        self.report["model_limitation"] = {"http_status": status, "response": result,
            "gateway": "disabled by Worker --no-legacy and legacyEnabled=false",
            "zero_call_evidence": "empty credentials, disabled gateway, zero loopback sentinel requests"}
        detail = result.get("detail", {}) if isinstance(result, dict) else {}
        self.check("worker_structured_model_missing", (status, detail.get("code")) in {
            (409, "E_MODEL_NOT_CONFIGURED"), (503, "E_MODEL_UNAVAILABLE")}
            and bool(detail.get("message")) and "reports" not in result)
        self.check("worker_no_fabricated_reports", self.request("GET", self.prefix)["runs"] == []
                   and not any(event["type"] == "specialist_result" for event in self.events()))
        self.request("GET", f"/agent/sessions/{self.other}/specialists/invented",
                     expected=404, code="E_SPECIALIST_NOT_FOUND")
        self.check("worker_other_session_empty", self.request("GET",
                   f"/agent/sessions/{self.other}/specialists")["runs"] == [])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--serve-seconds", type=float, default=0)
    parser.add_argument("--timeout", type=float, default=45)
    args = parser.parse_args(argv)
    lab = args.lab.resolve()
    require(lab.is_relative_to((ROOT / "artifacts").resolve())
            and lab != (ROOT / "artifacts").resolve() and not lab.exists(),
            "--lab must be a fresh directory under repository artifacts")
    require(args.timeout >= 10 and args.serve_seconds >= 0, "Invalid timeout or serve duration")
    executable = args.exe.resolve() if args.exe else None
    if executable:
        require(executable.is_file() and executable.name.lower() == "jiuri-backend.exe", "Expected Worker exe")
    for directory in ("data", "outputs", "temp", "cache"):
        (lab / directory).mkdir(parents=True)
    os.environ.update(JIURI_DATA_DIR=str(lab / "data"), TEMP=str(lab / "temp"), TMP=str(lab / "temp"),
                      JIURI_UPDATE_DISABLE="1", HF_HOME=str(lab / "cache"), HF_HUB_OFFLINE="1",
                      TRANSFORMERS_OFFLINE="1", NO_PROXY="127.0.0.1,localhost,::1")
    for key in ("JIURI_SHELL_GATE", "JIURI_BOOTSTRAP_SECRET"):
        os.environ.pop(key, None)
    blocked = []
    install_network_guard(blocked)
    sentinel = ModelSentinel()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ[key] = sentinel.url
    config = {"output_dir": str(lab / "outputs")}
    for provider in ("llm", "vlm", "tts", "video"):
        config[provider] = {"api_key": "", "api_key2": "", "base_url": sentinel.url, "model": ""}
    write_json(lab / "data/config.json", config)
    report = {"ok": False, "status": "running", "mode": "worker" if executable else "source",
              "checks": [], "requests": [], "paid_calls": 0, "real_model_quality_verified": False,
              "public": {"attempted": False, "reason": "loopback-only acceptance; offline source fixture"},
              "network": {"python_audit_guard": True, "blocked": blocked,
                          "worker_os_egress_guard": False, "model_sentinel_requests": sentinel.calls,
                          "worker_controls": "no legacy, empty models, loopback endpoints and proxies"},
              "source_sha256": {name: sha256(ROOT / "backend/jiuri" / name) for name in SOURCE_FILES},
              "script_sha256": sha256(Path(__file__))}
    if executable:
        report["executable"] = {"path": str(executable), "sha256": sha256(executable)}
    backend = Backend(lab, executable, args.timeout)
    server = {"state": "starting", "lab": str(lab), "pid": os.getpid(), "sid": ""}
    verification = Verification(backend, lab, report, sentinel)
    try:
        backend.start()
        report["health"] = backend.call("GET", "/health")
        identifiers = verification.run()
        report["source_changed_during_run"] = [name for name, digest in report["source_sha256"].items()
            if sha256(ROOT / "backend/jiuri" / name) != digest]
        verification.check("source_stable_during_run", not report["source_changed_during_run"])
        verification.check("external_network_attempts_zero", not blocked)
        report.update(ok=True, status="passed", identifiers=identifiers)
        if verification.gateway:
            report["fake_gateway_calls"] = verification.gateway.calls
        server.update(state="running", base=backend.base, baseUrl=backend.base, token=backend.token,
                      dataDir=str(lab / "data"), stopFile=str(lab / "STOP"), **identifiers)
        write_json(lab / "report.json", report)
        write_json(lab / "server.json", server)
        if args.serve:
            print(json.dumps({"state": "serving", "serverFile": str(lab / "server.json")}), flush=True)
            deadline = time.monotonic() + args.serve_seconds if args.serve_seconds else float("inf")
            while not (lab / "STOP").exists() and time.monotonic() < deadline:
                time.sleep(.25)
    except Exception as error:
        report.update(ok=False, status="failed", error=f"{type(error).__name__}: {error}")
    finally:
        try:
            backend.stop()
        except Exception as error:
            report.update(ok=False, status="failed", shutdown_error=str(error))
        sentinel.stop()
        if verification.gateway:
            report["fake_gateway_calls"] = verification.gateway.calls
        server.update(state="stopped", sid=verification.sid)
        write_json(lab / "server.json", server)
        write_json(lab / "report.json", report)
    print(json.dumps({"ok": report["ok"], "checks": len(report["checks"]),
                      "report": str(lab / "report.json"), "error": report.get("error")}), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
