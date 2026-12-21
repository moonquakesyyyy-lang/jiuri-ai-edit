"""Run isolated creation-flow HTTP checks with real local FFmpeg outputs.

Examples:
    python scripts/verify_creation_flow_http.py --lab artifacts/creation-http-new
    python scripts/verify_creation_flow_http.py --lab artifacts/creation-browser-new --serve
    python scripts/verify_creation_flow_http.py --lab artifacts/creation-worker-new --exe PATH

Worker mode uses fresh data, empty provider credentials and legacyEnabled=False.
Source mode blocks non-loopback sockets in this process.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from verify_release_alignment import Worker, http


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def sha256(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def install_network_guard(blocked):
    def guard(event, arguments):
        if event == "socket.connect":
            address = arguments[1]
        elif event == "socket.sendto":
            address = arguments[-1]
        elif event == "socket.getaddrinfo":
            address = (arguments[0],)
        else:
            return
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        if host == "localhost":
            return
        try:
            allowed = ipaddress.ip_address(str(host)).is_loopback
        except ValueError:
            allowed = False
        if not allowed:
            blocked.append({"event": event, "host": str(host)})
            raise PermissionError("Creation HTTP lab permits loopback networking only")

    sys.addaudithook(guard)
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))


class Backend:
    def __init__(self, lab, executable, timeout):
        self.lab, self.executable, self.timeout = lab, executable, timeout
        self.instance = None
        self.generation = 0
        self.base = self.token = ""

    def start(self):
        self.generation += 1
        if self.executable:
            self.instance = Worker(self.executable, self.lab / "data",
                                   self.lab / f"worker-{self.generation}.log", self.timeout)
            ready = self.instance.start()
            self.base, self.token = ready["baseUrl"].rstrip("/"), ready["sessionToken"]
        else:
            from jiuri.server import JiuriService

            self.instance = JiuriService(data_dir=str(self.lab / "data"), token=secrets.token_urlsafe(32))
            self.instance.start()
            self.base, self.token = self.instance.base_url, self.instance.token
        require(urllib.parse.urlparse(self.base).hostname == "127.0.0.1", "Backend must bind loopback")

    def stop(self):
        if self.instance is not None:
            instance, self.instance = self.instance, None
            instance.stop()

    def call(self, method, path, body=None):
        status, payload = http(method, self.base + "/api/v1" + path, self.token, body, self.timeout)
        require(status == 200, f"{method} {path}: HTTP {status}: {str(payload)[:1000]}")
        require(isinstance(payload, dict), f"Expected JSON object at {path}")
        return payload


class Journey:
    def __init__(self, backend, lab, ffmpeg, ffprobe, timeout, report):
        self.backend, self.lab = backend, lab
        self.ffmpeg, self.ffprobe, self.timeout = ffmpeg, ffprobe, timeout
        self.report = report
        self.sid = self.prefix = ""

    def checked(self, name, condition, **facts):
        self.report["checks"].append({"name": name, "ok": bool(condition), **facts})
        write_json(self.lab / "verification.json", self.report)
        print(json.dumps({"check": name, "ok": bool(condition)}, ensure_ascii=False), flush=True)
        require(condition, name)

    def command(self, arguments, label):
        result = subprocess.run(arguments, capture_output=True, timeout=self.timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        (self.lab / f"{label}.log").write_bytes(result.stdout + result.stderr)
        require(result.returncode == 0, f"{label} failed; see {label}.log")
        return result.stdout

    def fixture(self):
        source = self.lab / "materials" / "lavfi-fixture.mp4"
        self.command([self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                      "-f", "lavfi", "-i", "testsrc2=size=320x256:rate=15",
                      "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                      "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                      "-c:a", "aac", "-shortest", str(source)], "fixture-generation")
        self.checked("lavfi_fixture", source.is_file() and source.stat().st_size > 0,
                     sha256=sha256(source), path=str(source))

    def task_ids(self):
        payload = self.backend.call("GET", "/tasks?limit=200")
        require(payload["total"] == len(payload["tasks"]), "Unexpected task pagination in isolated lab")
        return sorted(item["task_id"] for item in payload["tasks"])

    def creation(self):
        return self.backend.call("GET", self.prefix + "/creation")

    def continue_step(self, expected, request_id):
        state = self.creation()
        self.checked(request_id + "_next_action", state["flow"]["next_action"]["kind"] == expected,
                     actual=state["flow"]["next_action"])
        body = {"source_version": state["flow"]["source_version"], "client_request_id": request_id}
        response = self.backend.call("POST", self.prefix + "/creation/continue", body)
        require(response.get("result", {}).get("ok") is True, f"{request_id}: {response}")
        before = self.task_ids()
        replay = self.backend.call("POST", self.prefix + "/creation/continue", body)
        self.checked(request_id + "_replay", replay["result"] == response["result"] and self.task_ids() == before)
        return response

    def wait_task(self, task_id):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            snapshot = self.backend.call("GET", "/tasks/" + task_id)
            if snapshot["state"] in ("succeeded", "failed", "cancelled"):
                write_json(self.lab / (task_id + ".json"), snapshot)
                self.checked(task_id + "_succeeded", snapshot["state"] == "succeeded",
                             state=snapshot["state"], error=snapshot.get("error"))
                return snapshot
            time.sleep(0.25)
        raise TimeoutError(f"Task {task_id} did not finish within {self.timeout}s")

    def wait_result_events(self, task_ids):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            session = self.backend.call("GET", self.prefix)
            events = self.backend.call("GET", self.prefix + "/events?after_seq=0")["events"]
            reported = {event["payload"].get("task_id") for event in events
                        if event["type"] == "execution_result"}
            if not session["watching_tasks"] and set(task_ids).issubset(reported):
                self.checked("task_result_events_persisted", True, task_ids=task_ids)
                return
            time.sleep(0.25)
        raise TimeoutError("Completed task results did not settle in the session ledger")

    def decode(self, snapshot, kind):
        result = snapshot.get("result") or {}
        files = result.get("output_files") or result.get("outputs") or []
        require(files, f"{kind}: task reports no outputs")
        for index, entry in enumerate(files):
            raw_path = entry.get("path") if isinstance(entry, dict) else entry
            require(isinstance(raw_path, str) and raw_path, "Missing output path")
            path = Path(raw_path).resolve()
            require(path.is_relative_to(self.lab) and path.is_file(), "Output must be an existing lab file")
            label = f"{kind}-{index}"
            raw = self.command([self.ffprobe, "-v", "error", "-show_format", "-show_streams",
                                "-of", "json", str(path)], label + "-probe")
            probe = json.loads(raw)
            video = next(item for item in probe["streams"] if item["codec_type"] == "video")
            duration = float(probe["format"]["duration"])
            require(1.4 <= duration <= 2.6, f"Unexpected {kind} duration: {duration}")
            require(video["width"] == 320 and video["height"] == 256, f"Unexpected {kind} frame size")
            require(any(item["codec_type"] == "audio" for item in probe["streams"]), f"Missing {kind} audio")
            self.command([self.ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                          "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"], label + "-decode")
            self.checked(label + "_full_decode", True, path=str(path), duration=duration,
                         width=video["width"], height=video["height"], sha256=sha256(path))

    def confirmed_task(self, kind, action):
        before = self.task_ids()
        response = self.continue_step(action, "prepare-" + kind)
        result = response["result"]["result"]
        require(result.get("requires_confirmation") is True, f"{kind}: missing confirmation gate")
        confirmation = result["confirmation"]
        self.checked(kind + "_not_submitted_before_approval", self.task_ids() == before)
        current = self.creation()
        waiting = self.backend.call("POST", self.prefix + "/creation/continue", {
            "source_version": current["flow"]["source_version"], "client_request_id": "pending-" + kind,
        })
        self.checked(kind + "_fresh_continue_waits", waiting["action"] == "confirm" and self.task_ids() == before)
        path = self.prefix + "/confirmations/" + confirmation["confirmation_id"]
        body = {"decision": "approve", "digest": confirmation["digest"]}
        approved = self.backend.call("POST", path, body)
        require(approved.get("ok") is True, f"{kind}: approval failed")
        task_id = approved["result"]["task_id"]
        require(task_id not in before, "Approval reused unrelated task")
        self.approval_replay(path, body, task_id, sorted([*before, task_id]), kind + "_approval_replay")
        snapshot = self.wait_task(task_id)
        self.decode(snapshot, kind)
        self.approval_replay(path, body, task_id, sorted([*before, task_id]), kind + "_completed_replay")
        return task_id

    def approval_replay(self, path, body, task_id, expected_ids, label):
        status, replay = http("POST", self.backend.base + "/api/v1" + path,
                              self.backend.token, body, self.timeout)
        original = status == 200 and replay.get("result", {}).get("task_id") == task_id
        refused = status == 409 and replay.get("detail", {}).get("code") == "E_CONFIRMATION_USED"
        self.checked(label, (original or refused) and self.task_ids() == expected_ids, http_status=status)

    def recover_fixtures(self):
        fixtures = []
        for kind in ("persisted-tool", "known-analysis", "unknown-analysis"):
            session = self.backend.call("POST", "/agent/sessions", {
                "workspace": "agent", "output_dir": str(self.lab / "outputs"),
            })
            sid = session["session"]["session_id"]
            prefix = "/agent/sessions/" + sid
            self.backend.call("PUT", prefix + "/creation/brief", {
                "content": {"objective": "本地恢复账本测试"}, "base_revision": 0,
                "client_request_id": "recovery-fixture-brief",
            })
            fixtures.append({"kind": kind, "sid": sid, "run_id": "fixture-" + kind})
        expected_tasks = self.task_ids()
        self.backend.stop()
        stamp = "2026-11-15T00:00:00+08:00"
        analysis_id = "ana_" + secrets.token_hex(6)
        metadata_path = self.lab / "data" / "analyses" / analysis_id / "meta.json"
        metadata_path.parent.mkdir(parents=True)
        known = next(item for item in fixtures if item["kind"] == "known-analysis")
        write_json(metadata_path, {
            "analysis_id": analysis_id, "reference_asset_id": "fixture-reference",
            "client_request_id": f"agent:{known['sid']}:{known['run_id']}:fixture-reference",
            "state": "failed", "stage": "fixture", "progress": 0, "message": "受控恢复记录",
            "created_at": stamp, "updated_at": stamp, "finished_at": stamp,
            "mode": {"offline_only": True}, "error": {"code": "E_FIXTURE", "message": "受控记录"},
        })
        with sqlite3.connect(self.lab / "data" / "tasks.db") as database:
            for item in fixtures:
                receipt = {"state": "pending", "action": "analyze_reference",
                           "run_id": item["run_id"], "reference_asset_id": "fixture-reference"}
                if item["kind"] == "persisted-tool":
                    receipt["action"] = "inspect_materials"
                    sequence = database.execute(
                        "SELECT COALESCE(MAX(seq),0)+1 FROM agent_session_events WHERE session_id=?",
                        (item["sid"],),
                    ).fetchone()[0]
                    item["tool_result"] = {"tool": "inspect_materials", "ok": True,
                                           "result": {"fixture_marker": "persisted-recovery-result"}}
                    database.execute(
                        "INSERT INTO agent_session_events(session_id,seq,run_id,event_type,payload,ts) VALUES(?,?,?,?,?,?)",
                        (item["sid"], sequence, item["run_id"], "tool_result", json.dumps(item["tool_result"]), stamp),
                    )
                database.execute(
                    "INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) VALUES(?,?,?,?,?)",
                    (item["sid"], "creation:lost-fixture", hashlib.sha256(json.dumps(
                        {"source_version": "a" * 64}, sort_keys=True, separators=(",", ":")
                    ).encode()).hexdigest(), json.dumps(receipt), stamp),
                )
        self.backend.start()
        analysis_before = {str(path.relative_to(self.lab)): sha256(path)
                           for path in (self.lab / "data" / "analyses").rglob("meta.json")}
        for item in fixtures:
            prefix = "/agent/sessions/" + item["sid"]
            before = self.backend.call("GET", prefix + "/events")["events"]
            flow = self.backend.call("GET", prefix + "/creation")["flow"]
            self.checked(item["kind"] + "_recover_available", flow["next_action"]["kind"] == "recover")
            response = self.backend.call("POST", prefix + "/creation/continue", {
                "source_version": flow["source_version"], "client_request_id": "recover-fixture",
            })
            recovered = item["kind"] != "unknown-analysis"
            result = response["result"]
            self.checked(item["kind"] + "_recovery", response["action"] == "recover"
                         and result["ok"] is recovered
                         and (result["result"].get("recovered") == 1 if recovered
                              else result["result"].get("code") == "E_CREATION_UNKNOWN"))
            if recovered:
                replay = self.backend.call("POST", prefix + "/creation/continue", {
                    "source_version": "a" * 64, "client_request_id": "lost-fixture",
                })
                expected = item.get("tool_result")
                self.checked(item["kind"] + "_original_receipt_replay",
                             replay["result"] == expected if expected else
                             replay["result"]["result"]["analysis"]["analysis_id"] == analysis_id)
            else:
                current = response["flow"]
                retry = self.backend.call("POST", prefix + "/creation/continue", {
                    "source_version": current["source_version"], "client_request_id": "recover-again",
                })
                self.checked("unknown_analysis_remains_unknown", retry["result"]["ok"] is False
                             and retry["flow"]["next_action"]["kind"] == "recover")
            after = self.backend.call("GET", prefix + "/events")["events"]
            self.checked(item["kind"] + "_no_tool_dispatch",
                         sum(event["type"] == "tool_started" for event in after)
                         == sum(event["type"] == "tool_started" for event in before))
        analysis_after = {str(path.relative_to(self.lab)): sha256(path)
                          for path in (self.lab / "data" / "analyses").rglob("meta.json")}
        self.checked("recovery_keeps_analysis_records", analysis_after == analysis_before)
        self.checked("recovery_creates_no_tasks", self.task_ids() == expected_tasks)
        self.backend.stop()
        with sqlite3.connect(self.lab / "data" / "tasks.db") as database:
            for item in fixtures:
                receipt = json.loads(database.execute(
                    "SELECT result FROM agent_session_idempotency WHERE session_id=? AND key=?",
                    (item["sid"], "creation:lost-fixture"),
                ).fetchone()[0])
                self.checked(item["kind"] + "_receipt_persisted",
                             receipt["state"] == ("pending" if item["kind"] == "unknown-analysis" else "done"))
        self.backend.start()

    def run(self):
        self.fixture()
        self.checked("empty_task_ledger", self.task_ids() == [])
        created = self.backend.call("POST", "/agent/sessions", {
            "workspace": "agent", "material_root": str(self.lab / "materials"),
            "output_dir": str(self.lab / "outputs"),
        })
        self.sid = created["session"]["session_id"]
        self.prefix = "/agent/sessions/" + self.sid
        self.report["session_id"] = self.sid
        brief = self.backend.call("PUT", self.prefix + "/creation/brief", {
            "content": {"schema_version": 1, "workflow": "mix", "title": "本地合成素材验收",
                        "objective": "生成两秒测试成片", "output_count": 1, "target_duration_seconds": 2.0},
            "base_revision": 0, "client_request_id": "fixture-brief",
        })
        self.checked("brief_saved", brief["revision"] == 1)
        self.continue_step("inspect_materials", "inspect-fixture")
        proposed = self.continue_step("propose_plan", "propose-fixture")
        plan = proposed["result"]["result"]["plan"]
        patched = self.backend.call("POST", self.prefix + "/tools/apply_plan_patch", {"args": {
            "base_plan_revision": plan["revision"], "options_patch": {
                "width": 320, "height": 256, "fps": 15, "golden_three_seconds": False,
                "shuffle_shots": False, "micro_zoom": False,
            },
        }})
        self.checked("small_local_render_options", patched.get("ok") is True)
        preview = self.confirmed_task("preview", "preview")
        rendered = self.confirmed_task("render", "prepare_render")
        self.wait_result_events([preview, rendered])
        before = self.creation()
        self.checked("flow_complete", before["flow"]["state"] == "complete")
        ids = self.task_ids()
        self.checked("exactly_two_tasks", ids == sorted([preview, rendered]))
        self.backend.stop()
        self.backend.start()
        after = self.creation()
        self.checked("restart_brief", after["brief"] == before["brief"])
        self.checked("restart_flow", after["flow"] == before["flow"])
        self.checked("restart_tasks", self.task_ids() == ids)
        for task_id in ids:
            self.checked("restart_" + task_id, self.backend.call("GET", "/tasks/" + task_id)["state"] == "succeeded")
        write_json(self.lab / "creation-final.json", after)
        self.recover_fixtures()
        selected = self.backend.call("GET", "/agent/selection/agent")
        self.backend.call("PUT", "/agent/selection/agent", {
            "session_id": self.sid, "expected_revision": selected["revision"],
        })

    def checkpoint_journey(self):
        created = self.backend.call('POST', '/agent/sessions', {
            'workspace': 'agent', 'material_root': str(self.lab / 'materials'),
            'output_dir': str(self.lab / 'outputs')})
        sid = created['session']['session_id']
        prefix = '/agent/sessions/' + sid
        self.backend.call('PUT', prefix + '/creation/brief', {
            'content': {'objective': '连续准备图书混剪', 'output_count': 1, 'target_duration_seconds': 2},
            'base_revision': 0, 'client_request_id': 'chain-brief'})
        initial = self.backend.call('GET', prefix + '/creation')['flow']
        body = {'source_version': initial['source_version'], 'client_request_id': 'chain-original'}
        before = self.task_ids()
        response = self.backend.call('POST', prefix + '/creation/advance', body)
        self.checked('checkpoint_three_steps', response['actions'] == ['inspect_materials', 'propose_plan', 'preview'])
        self.checked('checkpoint_confirmation', response['flow']['state'] == 'waiting_confirmation')
        self.checked('checkpoint_no_task_before_approval', self.task_ids() == before)
        confirmation_ids = response['flow']['pending_confirmation_ids']
        self.checked('checkpoint_single_confirmation', len(confirmation_ids) == 1)
        replay = self.backend.call('POST', prefix + '/creation/advance', body)
        self.checked('checkpoint_replay_same_confirmation', replay['flow']['pending_confirmation_ids'] == confirmation_ids)
        self.backend.stop()
        self.backend.start()
        resumed = self.backend.call('POST', prefix + '/creation/advance', body)
        self.checked('checkpoint_restart_same_confirmation', resumed['flow']['pending_confirmation_ids'] == confirmation_ids)
        self.checked('checkpoint_restart_no_new_tasks', self.task_ids() == before)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lab", required=True, type=Path, help="New directory strictly under repository artifacts")
    parser.add_argument("--exe", type=Path, help="Exact packaged jiuri-backend.exe; fresh data and legacy disabled")
    parser.add_argument("--ffmpeg-dir", type=Path, help="Directory containing FFmpeg and FFprobe")
    parser.add_argument("--timeout", type=float, default=180, help="Per task/process timeout in seconds")
    parser.add_argument("--serve", action="store_true", help="Keep restarted backend for browser inspection after E2E")
    parser.add_argument('--checkpoint', action='store_true', help='Also verify continuous preparation and restart replay')
    parser.add_argument("--serve-seconds", type=float, default=0, help="Browser inspection lifetime; 0 waits for STOP")
    args = parser.parse_args(argv)
    lab = args.lab.resolve()
    require(lab.is_relative_to((ROOT / "artifacts").resolve()) and lab != (ROOT / "artifacts").resolve()
            and not lab.exists(), "--lab must be a new subdirectory of repository artifacts")
    require(args.timeout > 0 and args.serve_seconds >= 0, "Timeout must be positive; serve lifetime must be nonnegative")
    executable = args.exe.resolve() if args.exe else None
    if executable:
        require(executable.is_file() and executable.name.lower() == "jiuri-backend.exe", "Use the backend Worker executable")
    lab.mkdir(parents=True)
    for directory in ("data", "materials", "outputs", "temp", "cache"):
        (lab / directory).mkdir()
    os.environ.update(JIURI_DATA_DIR=str(lab / "data"), TEMP=str(lab / "temp"), TMP=str(lab / "temp"),
                      HF_HOME=str(lab / "cache"), XDG_CACHE_HOME=str(lab / "cache"),
                      HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", JIURI_UPDATE_DISABLE="1",
                      NO_PROXY="127.0.0.1,localhost,::1")
    for key in ("JIURI_SHELL_GATE", "JIURI_BOOTSTRAP_SECRET"):
        os.environ.pop(key, None)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ[key] = "http://127.0.0.1:9"
    blocked = []
    install_network_guard(blocked)
    report = {"ok": False, "status": "running", "checks": [], "mode": "worker" if executable else "source",
              "script_sha256": sha256(Path(__file__)), "blocked_network_attempts": blocked}
    report["source_sha256"] = {name: sha256(ROOT / "backend" / "jiuri" / name)
                               for name in ("creation_flow.py", "agent_session_service.py", "creation_brief.py")}
    backend = Backend(lab, executable, args.timeout)
    try:
        if executable:
            report["executable_sha256"] = sha256(executable)
            report["worker_controls"] = {"legacy_enabled": False, "fresh_data": True,
                                         "provider_credentials": "empty", "updater_disabled": True,
                                         "network_layer_block_verified": False}
        from jiuri.engine.ffmpeg import find_tools

        ffmpeg, ffprobe = find_tools(str(args.ffmpeg_dir) if args.ffmpeg_dir else None)
        require(ffmpeg and ffprobe, "FFmpeg/FFprobe not found; pass --ffmpeg-dir")
        os.environ["JIURI_FFMPEG_DIR"] = str(Path(ffmpeg).parent)
        config = {"output_dir": str(lab / "outputs"), "ffmpeg_dir": str(Path(ffmpeg).parent)}
        for section in ("llm", "vlm", "tts", "video"):
            config[section] = {"api_key": "", "api_key2": "", "base_url": "http://127.0.0.1:9", "model": ""}
        write_json(lab / "data" / "config.json", config)
        backend.start()
        report["health"] = backend.call("GET", "/health")
        journey = Journey(backend, lab, ffmpeg, ffprobe, args.timeout, report)
        journey.run()
        if args.checkpoint:
            journey.checkpoint_journey()
        journey.checked("no_external_socket_attempts_in_harness_process", not blocked)
        report.update(ok=True, status="passed", paid_calls=0)
        write_json(lab / "verification.json", report)
        if args.serve:
            stop_file = lab / "STOP"
            write_json(lab / "server.json", {"state": "running", "base": backend.base, "token": backend.token,
                       "sessionId": journey.sid, "pid": os.getpid(), "stopFile": str(stop_file),
                       "workerPid": backend.instance.proc.pid if executable else None,
                       "dataDir": str(lab / "data"), "lab": str(lab),
                       "materials": str(lab / "materials"), "outputDir": str(lab / "outputs"),
                       "expiresAt": time.time() + args.serve_seconds if args.serve_seconds else None})
            print(json.dumps({"state": "serving", "base": backend.base, "serverFile": str(lab / "server.json"),
                              "stopFile": str(stop_file)}, ensure_ascii=False), flush=True)
            deadline = time.monotonic() + args.serve_seconds if args.serve_seconds else float("inf")
            while not stop_file.exists() and time.monotonic() < deadline:
                time.sleep(0.5)
    except Exception as error:
        report.update(ok=False, status="failed", error=f"{type(error).__name__}: {error}")
        print(report["error"], file=sys.stderr, flush=True)
    finally:
        try:
            backend.stop()
        except Exception as error:
            report.update(ok=False, status="failed", shutdown_error=f"{type(error).__name__}: {error}")
        if blocked:
            report.update(ok=False, status="failed", network_guard_triggered=True)
        if (lab / "server.json").exists():
            write_json(lab / "server.json", {"state": "stopped", "pid": os.getpid(), "lab": str(lab)})
        write_json(lab / "verification.json", report)
    print(json.dumps({"ok": report["ok"], "checks": len(report["checks"]), "report": str(lab / "verification.json")},
                     ensure_ascii=False), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
