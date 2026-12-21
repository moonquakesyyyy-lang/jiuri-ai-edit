"""复核原方案重试的任务链、重启恢复、真实媒体及独立数据保护。"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.engine.ffmpeg import FFmpegRunner

LAB = Path(os.environ["JIURI_VERIFY_LAB"]).resolve(strict=True)
ui = json.loads((LAB / "agent-retry-ui.json").read_text(encoding="utf-8"))
prepared = json.loads((LAB / "prepared.json").read_text(encoding="utf-8"))
server = json.loads((LAB / "server-complete.json").read_text(encoding="utf-8"))
assert ui["ok"] and not ui["errors"] and not ui["externalRequests"] and not ui["modelRequests"]
assert ui["paidCalls"] == server["paidCalls"] == 0
assert server["sourcePreserved"] and server["portReleased"]
assert not server["modelCalls"] and not server["networkBlocks"]
source = Path(prepared["sourceDatabase"]).resolve(strict=True)
source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
assert source_hash == prepared["sourceSha256"] == server["sourceSha256Before"] == server["sourceSha256After"]
ports = [launch["port"] for launch in server["launches"]] if ui.get("executionMode") == "package" else [server["port"]]
pids = server["processIds"] if ui.get("executionMode") == "package" else [server["pid"]]
for port in ports:
    check = socket.socket()
    assert check.connect_ex(("127.0.0.1", port)) != 0
    check.close()
for pid in pids:
    process_check = subprocess.run(
        ["tasklist", "/FI", "PID eq %s" % pid, "/FO", "CSV", "/NH"],
        capture_output=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert process_check.returncode == 0
    assert b'"%d"' % pid not in process_check.stdout, "Verification process remains active"
if ui.get("executionMode") == "package":
    assert len(server["launches"]) == 3
    assert len({launch["workerPid"] for launch in server["launches"]}) == 3
    assert all(launch["initialized"] and launch["processesEnded"] and launch["portReleased"] and launch["legacyDisabled"]
               for launch in server["launches"])
assert len(prepared["removedEvents"]) == len(prepared["removedMessages"]) == 2
assert prepared["modelConfigurationClearedInCopy"]
assert len(ui["parents"]) == len(ui["actions"]) == len(ui["restarts"]) == len(server["restarts"]) == 2
assert len(ui["repeatClickChecks"]) == 4
assert all(check["postRequests"] == 1 and check["disabled"] for check in ui["repeatClickChecks"])
assert ui["sessionId"] == prepared["sessionId"]
assert ui["before"]["snapshot"]["plan"] == prepared["plan"]
assert prepared["plan"]["revision"] == 3
parents = {task["task_id"]: task for task in ui["parents"]}
children = {action["childId"]: action for action in ui["actions"]}
assert not set(parents) & set(children)
assert {action["kind"] for action in children.values()} == {"preview", "render"}
assert ui["before"]["snapshot"]["session"]["output_dir"] == prepared["sessionOutputDir"]


def result_events(state):
    return [event for event in state["events"] if event["type"] == "execution_result"]


def stable(state):
    assert state["snapshot"]["plan"] == ui["before"]["snapshot"]["plan"]
    assert state["snapshot"]["manifest"] == ui["before"]["snapshot"]["manifest"]
    assert state["snapshot"]["session"]["output_dir"] == prepared["sessionOutputDir"]
    assert len(state["tasks"]) == prepared["totalTasks"] + 2
    tasks = {task["task_id"]: task for task in state["tasks"]}
    for task_id, parent in parents.items():
        task = tasks[task_id]
        assert task["state"] == "failed" and task["stage"] == "interrupted"
        assert task["error"]["code"] == "E_INTERRUPTED"
        assert task["request"] == parent["request"]
        assert task["result"] is None and task["error"] == parent["error"]
    events = result_events(state)
    assert len(events) == 4 and {event["payload"]["task_id"] for event in events} == set(parents) | set(children)
    assert len({event["seq"] for event in events}) == 4
    for event in events:
        assert event["session_id"] == ui["sessionId"]
        assert sum(message["role"] == "assistant" and message["text"] == event["payload"]["text"]
                   for message in state["messages"]) == 1


for state in (ui["afterRetries"], ui["afterReload"], ui["final"]):
    stable(state)
for restart in ui["restarts"]:
    stable(restart["after"])
    assert restart["server"]["tasksBefore"] == restart["server"]["tasksAfter"]
    assert restart["server"]["paidCalls"] == restart["server"]["modelCalls"] == 0
    assert result_events(restart["after"]) == result_events(ui["afterRetries"])
    assert restart["after"]["messages"] == ui["afterRetries"]["messages"]
assert {restart["generation"] for restart in ui["restarts"]} == {1, 2}
assert len(ui["playback"]) == 6
for media in ui["playback"]:
    assert media["taskId"] in children
    assert (media["width"], media["height"]) == (320, 256)
    assert abs(media["duration"] - 2) < 0.15
    assert "/tasks/%s/outputs/0/media" % media["taskId"] in media["src"]

conn = sqlite3.connect(LAB / "data/tasks.db")
conn.row_factory = sqlite3.Row
assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == prepared["totalTasks"] + 2
runner = FFmpegRunner()
checks = []
paths = set()
for child_id, action in children.items():
    parent = parents[action["parentId"]]
    task = next(item for item in ui["final"]["tasks"] if item["task_id"] == child_id)
    assert task["state"] == "succeeded"
    key = "agsess:%s:retry:%s" % (ui["sessionId"], parent["task_id"])
    assert task["client_request_id"] == key
    assert task["request"] == {**parent["request"], "client_request_id": key}
    assert task["request"].get("seed") == parent["request"].get("seed")
    assert action["retry"]["result"]["requires_confirmation"]
    assert action["confirmation"]["action"] == "retry_execution"
    assert action["confirmation"]["args"]["source_task_id"] == parent["task_id"]
    assert action["confirmation"]["args"]["source_request"] == parent["request"]
    assert action["approved"]["result"]["source_task_id"] == parent["task_id"]
    assert action["approved"]["result"]["task_id"] == child_id
    assert action["repeated"]["result"]["task_id"] == child_id
    assert action["repeated"]["result"]["created"] is False
    rows = list(conn.execute("SELECT * FROM tasks WHERE client_request_id=?", (key,)))
    assert len(rows) == 1 and rows[0]["task_id"] == child_id
    assert json.loads(rows[0]["request"]) == task["request"]
    intent = dict(conn.execute("SELECT * FROM agent_submission_intents WHERE session_id=? AND client_request_id=?",
                               (ui["sessionId"], key)).fetchone())
    assert intent["task_id"] == child_id and intent["plan_revision"] == 3
    confirmation = dict(conn.execute("SELECT * FROM agent_session_confirmations WHERE session_id=? AND confirmation_id=?",
                                     (ui["sessionId"], action["confirmation"]["confirmation_id"])).fetchone())
    assert confirmation["state"] == "approved" and confirmation["client_request_id"] == key
    assert json.loads(confirmation["request_body"]) == task["request"]
    event = next(event for event in result_events(ui["final"]) if event["payload"]["task_id"] == child_id)
    assert event["payload"]["state"] == "succeeded" and event["payload"]["kind"] == action["kind"]
    outputs = task["result"]["output_files"]
    assert len(outputs) == len(event["payload"]["files"]) == 1
    for index, output in enumerate(outputs):
        target = Path(output).resolve(strict=True)
        assert target.is_relative_to(LAB / "outputs") and target not in paths
        paths.add(target)
        item = event["payload"]["files"][index]
        assert Path(item["path"]).resolve(strict=True) == target
        assert item["exists"] and item["size_bytes"] == target.stat().st_size > 0
        info = runner.probe(target)
        assert info.is_video and (info.width, info.height) == (320, 256) and abs(info.duration - 2) < 0.15
        decoded = subprocess.run([runner.ffmpeg, "-v", "error", "-i", str(target), "-f", "null", "-"],
            capture_output=True, timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
        checks.append({"taskId": child_id, "parentTaskId": parent["task_id"], "kind": action["kind"],
            "path": str(target), "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "bytes": target.stat().st_size, "width": info.width, "height": info.height,
            "duration": info.duration, "fullDecode": True})
conn.close()
assert len(checks) == 2
result = {"ok": True, "retriedTasks": 2, "parentTasksPreserved": True, "planRevision": 3,
    "originalRequestPreserved": True, "serviceRestarts": 2, "resultEvents": 4,
    "sourceDatabasePreserved": True, "sourceSha256": source_hash,
    "serverProcessEnded": True, "portReleased": True, "modelCalls": 0, "paidCalls": 0,
    "executionMode": ui.get("executionMode", "source"), "files": checks}
(LAB / "artifacts-verified.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": len(checks), "serviceRestarts": 2, "modelCalls": 0, "paidCalls": 0}))
