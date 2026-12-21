"""Exercise the creation canvas execution contract over authenticated local HTTP.

Run an isolated source fixture:
    python scripts/verify_creation_canvas_execution_http.py

Exercise a separately launched isolated loopback server:
    python scripts/verify_creation_canvas_execution_http.py --base-url http://127.0.0.1:8765 \
        --token TOKEN --isolation-root C:\\Temp\\jiuri-isolated-data

An optional local preview render requires the explicit --approve-local-preview flag.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
CANVAS_ID = "canvas-http-smoke"
CANVAS_PATH = f"/api/v1/projects/{{session_id}}/canvases/{CANVAS_ID}"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def install_network_guard(blocked):
    def guard(event, arguments):
        if event == "socket.connect":
            address = arguments[1]
        elif event == "socket.sendto":
            address = arguments[-1]
        elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
            address = (arguments[0],)
        else:
            return
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        if str(host).lower() == "localhost":
            return
        try:
            allowed = ipaddress.ip_address(str(host)).is_loopback
        except ValueError:
            allowed = False
        if not allowed:
            blocked.append({"event": event, "host": str(host)})
            raise PermissionError("Canvas HTTP acceptance permits loopback networking only")

    sys.addaudithook(guard)
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))


class Http:
    def __init__(self, base_url, token, timeout):
        parsed = urllib.parse.urlparse(base_url)
        require(parsed.scheme == "http" and parsed.hostname, "Use an HTTP loopback base URL")
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = parsed.hostname.lower() == "localhost"
        require(loopback, "The HTTP harness only connects to loopback servers")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def request(self, method, path, body=None, *, expected=(200,)):
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=payload, method=method)
        request.add_header("Authorization", "Bearer " + self.token)
        if payload is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        try:
            value = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeError, ValueError):
            value = {"raw": raw.decode("utf-8", "replace")}
        require(status in expected, f"{method} {path}: HTTP {status}: {str(value)[:900]}")
        return status, value

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body, *, expected=(200,)):
        return self.request("POST", path, body, expected=expected)

    def put(self, path, body):
        return self.request("PUT", path, body)


class FixtureServer:
    def __init__(self, data_dir, token):
        self.data_dir = data_dir
        self.token = token
        self.service = None

    def start(self):
        from jiuri.server import JiuriService

        self.service = JiuriService(data_dir=str(self.data_dir), token=self.token, start_worker=False)
        self.service.start()
        return self.service.base_url

    def stop(self):
        if self.service is not None:
            service, self.service = self.service, None
            service.stop()

    def restart(self):
        self.stop()
        return self.start()


class Journey:
    def __init__(self, http, workspace, report, fixture_server, approve_preview):
        self.http = http
        self.workspace = workspace
        self.report = report
        self.fixture_server = fixture_server
        self.approve_preview = approve_preview
        self.session_id = ""
        self.canvas_path = ""
        self.execution_path = ""
        self.document = None

    def check(self, name, passed, **details):
        self.report["checks"].append({"name": name, "ok": bool(passed), **details})
        print(json.dumps({"check": name, "ok": bool(passed)}, ensure_ascii=False), flush=True)
        require(passed, name)

    def make_clip(self):
        ffmpeg = shutil.which("ffmpeg")
        require(ffmpeg, "FFmpeg is required to create a disposable local video fixture")
        path = self.workspace / "materials" / "canvas-source.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=size=320x256:rate=15",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
             "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(path)], capture_output=True, timeout=90,
            cwd=self.workspace, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        require(result.returncode == 0 and path.is_file(),
                "FFmpeg could not create the local disposable fixture: "
                + result.stderr.decode("utf-8", "replace")[-800:])
        self.check("local_fixture_is_in_scratch", path.is_relative_to(self.workspace) and path.stat().st_size > 0,
                   sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        return path

    def tasks(self):
        return sorted(item["task_id"] for item in self.http.get("/api/v1/tasks?limit=200")[1]["tasks"])

    def flow(self):
        return self.http.get(f"/api/v1/agent/sessions/{self.session_id}/creation")[1]["flow"]

    def node(self, node_id):
        return next(item for item in self.document["nodes"] if item["id"] == node_id)

    def payload(self, flow, node_id, action, request_id, **changes):
        node = self.node(node_id)
        return {"project_id": self.session_id, "expected_revision": self.document["revision"],
                "node_id": node_id, "node_revision": node["data"]["revision"], "action": action,
                "source_version": flow["source_version"], "client_request_id": request_id, **changes}

    def assert_error(self, path, payload, code, name):
        status, body = self.http.post(path, payload, expected=(409, 422))
        detail = body.get("detail", {})
        self.check(name, status == (409 if code != "E_CANVAS_EXECUTION_ARGS" else 422)
                   and detail.get("code") == code, status=status, code=detail.get("code"))

    def create_project_and_canvas(self, material_path):
        created = self.http.post("/api/v1/agent/sessions", {
            "workspace": "agent", "material_root": str(material_path.parent),
            "output_dir": str(self.workspace / "outputs")})[1]
        self.session_id = created["session"]["session_id"]
        self.canvas_path = CANVAS_PATH.format(session_id=self.session_id)
        self.execution_path = self.canvas_path + "/execute"
        self.report["session_id"] = self.session_id
        self.http.put(f"/api/v1/agent/sessions/{self.session_id}/creation/brief", {
            "content": {"schema_version": 1, "workflow": "mix", "title": "画布 HTTP 验收",
                        "objective": "检查素材并准备本地预览", "output_count": 1,
                        "target_duration_seconds": 2.0, "aspect_ratio": "16:9"},
            "base_revision": 0, "client_request_id": "canvas-http-brief"})
        self.document = {
            "schema_version": 1, "canvas_id": CANVAS_ID, "project_id": self.session_id,
            "session_id": self.session_id, "revision": 0, "owner_scope": "single-user-local",
            "nodes": [
                {"id": "asset-fixture", "type": "asset", "position": {"x": 20, "y": 30},
                 "data": {"title": "测试素材", "description": "临时目录中的测试视频", "revision": 1,
                          "status": "ready", "refs": []}},
                {"id": "storyboard-plan", "type": "storyboard", "position": {"x": 260, "y": 30},
                 "data": {"title": "创作方案", "description": "现有创作流程方案", "revision": 1,
                          "status": "ready", "refs": []}},
                {"id": "generation-preview", "type": "generation", "position": {"x": 500, "y": 30},
                 "data": {"title": "预览", "description": "现有本地预览流程", "revision": 1,
                          "status": "ready", "refs": []}},
                {"id": "review-render", "type": "review", "position": {"x": 740, "y": 30},
                 "data": {"title": "成片确认", "description": "现有制作确认流程", "revision": 1,
                          "status": "pending", "refs": []}},
            ],
            "edges": [
                {"id": "edge-material-plan", "source": "asset-fixture", "target": "storyboard-plan", "type": "smoothstep"},
                {"id": "edge-plan-preview", "source": "storyboard-plan", "target": "generation-preview", "type": "smoothstep"},
                {"id": "edge-preview-review", "source": "generation-preview", "target": "review-render", "type": "smoothstep"},
            ],
        }
        self.document = self.http.put(self.canvas_path, {"project_id": self.session_id,
            "owner_scope": "single-user-local", "expected_revision": 0, "document": self.document})[1]
        self.check("canvas_saved_over_http", self.document["revision"] == 1)

    def execute_once(self, flow, node_id, action, request_id):
        body = self.payload(flow, node_id, action, request_id)
        before = self.tasks()
        result = self.http.post(self.execution_path, body)[1]
        self.check(action + "_flow_action_matches", result["result"]["action"] == action
                   and result["flow"]["next_action"]["kind"] == self.flow()["next_action"]["kind"],
                   next_action=result["flow"]["next_action"]["kind"])
        receipt_path = self.canvas_path + f"/executions/{request_id}?project_id={self.session_id}"
        stored = self.http.get(receipt_path)[1]
        self.check(request_id + "_receipt_query", stored["receipt_state"] == "done"
                   and stored["result"] == result["result"] and stored["action"] == action)
        replay = self.http.post(self.execution_path, body)[1]
        self.check(request_id + "_exact_replay", replay["result"] == result["result"]
                   and replay["run_id"] == result["run_id"] and self.tasks() == before)
        recovered = self.http.post(self.canvas_path + f"/executions/{request_id}/recover",
                                   {"project_id": self.session_id})[1]
        self.check(request_id + "_recover_readback", recovered == stored)
        return result, body, receipt_path, before

    def check_preconditions(self, flow):
        path = self.execution_path
        stale = self.payload(flow, "asset-fixture", "inspect_materials", "bad-source-version",
                             source_version="0" * 64)
        self.assert_error(path, stale, "E_CANVAS_ACTION_STALE", "stale_flow_version_rejected")
        stale = self.payload(flow, "asset-fixture", "inspect_materials", "stale-canvas-revision",
                             expected_revision=self.document["revision"] + 1)
        self.assert_error(path, stale, "E_CANVAS_REVISION_CONFLICT", "stale_canvas_revision_rejected")
        stale = self.payload(flow, "asset-fixture", "inspect_materials", "stale-node-revision",
                             node_revision=2)
        self.assert_error(path, stale, "E_CANVAS_NODE_REVISION_CONFLICT", "stale_node_revision_rejected")
        stale = self.payload(flow, "asset-fixture", "propose_plan", "wrong-next-action")
        self.assert_error(path, stale, "E_CANVAS_ACTION_STALE", "next_action_constraint_enforced")
        self.check("rejected_requests_leave_task_ledger_empty", self.tasks() == [])

    def approve_and_poll_local_preview(self, execution):
        preview = execution[0]["result"]["result"]["result"]
        confirmation = preview["confirmation"]
        before = self.tasks()
        self.check("preview_waits_at_confirmation", execution[0]["flow"]["next_action"]["kind"] == "confirm"
                   and preview["requires_confirmation"] and self.tasks() == before,
                   confirmation_action=confirmation["action"])
        if not self.approve_preview:
            return False
        require(confirmation["action"] == "render_preview", "Preview used an unexpected confirmation action")
        approved = self.http.post(f"/api/v1/agent/sessions/{self.session_id}/confirmations/"
                                  f"{confirmation['confirmation_id']}",
                                  {"decision": "approve", "digest": confirmation["digest"]})[1]
        require(approved["ok"] is True and approved["result"].get("task_id"),
                "The explicitly authorized local preview did not create its local task")
        task_id = approved["result"]["task_id"]
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            task = self.http.get(f"/api/v1/tasks/{task_id}")[1]
            if task["state"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.2)
        require(task["state"] == "succeeded", f"Approved local preview failed: {task.get('error')}")
        self.check("approved_preview_completed_locally", True, task_id=task_id,
                   output_dir=str(self.workspace / "outputs"))
        self.document = self.http.get(self.canvas_path + f"?project_id={self.session_id}")[1]
        flow = self.flow()
        self.check("completed_preview_returns_to_prepare_render", flow["next_action"]["kind"] == "prepare_render",
                   next_action=flow["next_action"]["kind"])
        render = self.payload(flow, "review-render", "prepare_render", "canvas-render-confirmation")
        existing_tasks = self.tasks()
        prepared = self.http.post(self.execution_path, render)[1]
        details = prepared["result"]["result"]["result"]
        confirmation = details["confirmation"]
        self.check("prepare_render_returns_to_system_confirmation",
                   details["requires_confirmation"] and confirmation["action"] == "start_render"
                   and prepared["flow"]["next_action"]["kind"] == "confirm"
                   and self.tasks() == existing_tasks,
                   pending_confirmation=confirmation["confirmation_id"])
        pending = self.http.get(f"/api/v1/agent/sessions/{self.session_id}")[1]["pending_confirmations"]
        self.check("existing_confirmation_api_exposes_pending_render",
                   any(item["confirmation_id"] == confirmation["confirmation_id"] for item in pending))
        return True

    def run(self, source_path):
        self.create_project_and_canvas(source_path)
        initial = self.flow()
        self.check("flow_starts_at_inspect_materials", initial["next_action"] == {
            **initial["next_action"], "kind": "inspect_materials", "enabled": True})
        self.check_preconditions(initial)
        first = self.execute_once(initial, "asset-fixture", "inspect_materials", "canvas-inspect-original")
        if self.fixture_server:
            self.fixture_server.stop()
            self.fixture_server.start()
            self.http.base_url = self.fixture_server.service.base_url
        self.check("receipt_survives_server_restart",
                   self.http.get(first[2])[1] == self.http.post(
                       self.canvas_path + f"/executions/{first[1]['client_request_id']}/recover",
                       {"project_id": self.session_id})[1])
        current = self.flow()
        self.check("inspect_materials_advances_to_plan", current["next_action"]["kind"] == "propose_plan")
        planned = self.execute_once(current, "storyboard-plan", "propose_plan", "canvas-plan-original")
        plan = planned[0]["result"]["result"]["result"]["plan"]
        self.check("existing_plan_service_created_plan", plan["revision"] == 1)
        current = self.flow()
        self.check("plan_advances_to_preview", current["next_action"]["kind"] == "preview")
        preview = self.execute_once(current, "generation-preview", "preview", "canvas-preview-original")
        self.check("preview_confirmation_did_not_submit_task", preview[3] == self.tasks())
        rendered = self.approve_and_poll_local_preview(preview)
        self.report["checks"].append({"name": "prepare_render_confirmation_path",
                                      "ok": rendered, "status": "verified" if rendered else "requires --approve-local-preview"})
        self.check("no_external_socket_attempts", not self.report["blocked_network_attempts"],
                   blocked_attempts=len(self.report["blocked_network_attempts"]))


def isolate_environment(workspace):
    for name in ("TEMP", "TMP", "TMPDIR", "JIURI_DATA_DIR", "BCH_STORE_DIR", "XDG_CACHE_HOME",
                 "HF_HOME", "HF_HUB_CACHE"):
        value = workspace / name.lower()
        value.mkdir(parents=True, exist_ok=True)
        os.environ[name] = str(value)
    os.environ.update(JIURI_UPDATE_DISABLE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      NO_PROXY="127.0.0.1,localhost,::1", no_proxy="127.0.0.1,localhost,::1")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ[name] = "http://127.0.0.1:9"
    for name in ("JIURI_SHELL_GATE", "JIURI_BOOTSTRAP_SECRET"):
        os.environ.pop(name, None)
    return workspace


def assert_isolated_server(http, root):
    info = http.get("/api/v1/system/info")[1]
    data_dir = Path(info["paths"]["user_data_dir"]).resolve()
    root = root.resolve()
    require(data_dir.is_relative_to(root),
            "Server data path must be inside the caller-provided temporary --isolation-root")
    return info


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", help="Existing loopback Jiuri API URL")
    parser.add_argument("--token", help="Bearer token for --base-url")
    parser.add_argument("--isolation-root", type=Path,
                        help="Existing scratch root containing the external server's data directory")
    parser.add_argument("--timeout", type=float, default=30, help="Per HTTP request timeout in seconds")
    parser.add_argument("--approve-local-preview", action="store_true",
                        help="Approve one locally rendered fixture preview and inspect the render confirmation gate")
    args = parser.parse_args(argv)
    external = bool(args.base_url or args.token or args.isolation_root)
    require(args.timeout > 0, "Timeout must be positive")
    if external:
        require(args.base_url and args.token and args.isolation_root,
                "External mode requires --base-url, --token, and --isolation-root")
        isolation_root = args.isolation_root.resolve()
        require(isolation_root.is_dir(), "--isolation-root must be an existing scratch directory")
        workspace = Path(tempfile.mkdtemp(prefix="creation-canvas-http-", dir=isolation_root))
    else:
        workspace = Path(tempfile.mkdtemp(prefix="creation-canvas-http-"))
    workspace = isolate_environment(workspace)
    previous_directory = Path.cwd()
    os.chdir(workspace)
    install_network_guard(blocked := [])
    report = {"ok": False, "status": "running", "checks": [], "paid_calls": 0,
              "workspace": str(workspace), "blocked_network_attempts": blocked,
              "mode": "http" if external else "source-fixture"}
    fixture_server = None
    try:
        if external:
            http = Http(args.base_url, args.token, args.timeout)
            report["server"] = assert_isolated_server(http, isolation_root)
        else:
            sys.path.insert(0, str(ROOT / "backend"))
            fixture_server = FixtureServer(workspace / "jiuri-data", secrets.token_urlsafe(32))
            http = Http(fixture_server.start(), fixture_server.token, args.timeout)
            report["server"] = {"base_url": http.base_url, "data_dir": str(workspace / "jiuri-data")}
        media = Journey(http, workspace, report, fixture_server, args.approve_local_preview)
        media.run(media.make_clip())
        report.update(ok=True, status="passed")
    except Exception as error:
        report.update(ok=False, status="failed", error=f"{type(error).__name__}: {error}")
        print(report["error"], file=sys.stderr, flush=True)
    finally:
        if fixture_server:
            try:
                fixture_server.stop()
            except Exception as error:
                report.update(ok=False, status="failed", shutdown_error=f"{type(error).__name__}: {error}")
        if blocked:
            report.update(ok=False, status="failed", network_guard_triggered=True)
        report["report"] = str(workspace / "verification.json")
        (workspace / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                      encoding="utf-8")
        os.chdir(previous_directory)
    print(json.dumps({"ok": report["ok"], "checks": len(report["checks"]), "report": report["report"]},
                     ensure_ascii=False), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
