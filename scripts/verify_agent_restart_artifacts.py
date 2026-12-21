"""核验 Agent 两次服务重启后的结果、请求与真实媒体。"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.engine.ffmpeg import FFmpegRunner

lab = Path(os.environ["JIURI_VERIFY_LAB"]).resolve()
report = json.loads((lab / "agent-restart-ui.json").read_text(encoding="utf-8"))
assert report["ok"] and not report["errors"]
assert report["paidCalls"] == report["observedRequests"] == 0
tasks = {task["task_id"]: task for task in report["before"]["tasks"]}
assert len(tasks) == 2 and all(task["state"] == "succeeded" for task in tasks.values())
assert len({task["client_request_id"] for task in tasks.values()}) == 2
assert not any(event["type"] == "execution_result" for event in report["before"]["events"])
first = report["restart1"]["results"]
second = report["restart2"]["results"]
assert first == second and len(first) == 2
assert {event["payload"]["task_id"] for event in first} == set(tasks)
assert {event["payload"]["kind"] for event in first} == {"preview", "render"}
runner = FFmpegRunner()
checks = []
for event in first:
    payload = event["payload"]
    assert event["session_id"] == report["sessionId"] and payload["state"] == "succeeded"
    task = tasks[payload["task_id"]]
    assert len(payload["files"]) == len(task["result"]["output_files"]) == 1
    output = payload["files"][0]
    target = Path(output["path"]).resolve(strict=True)
    assert target.is_relative_to(lab)
    assert target == Path(task["result"]["output_files"][0]).resolve(strict=True)
    assert output["exists"] and target.stat().st_size == output["size_bytes"] > 0
    info = runner.probe(target)
    assert (info.width, info.height) == (320, 256) and abs(info.duration - 2) < 0.15
    decoded = subprocess.run([runner.ffmpeg, "-v", "error", "-i", str(target), "-f", "null", "-"],
                             capture_output=True, timeout=45,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
    checks.append({"task_id": payload["task_id"], "kind": payload["kind"], "path": str(target),
                   "bytes": target.stat().st_size, "duration": info.duration, "decode_exit": 0,
                   "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
for generation in (1, 2):
    state = report[f"restart{generation}"]["state"]
    assert state["generation"] == generation and state["paid_calls"] == 0
    assert {item["task_id"] for item in state["tasks_before"]} == set(tasks)
    assert {item["task_id"] for item in state["tasks_after"]} == set(tasks)
result = {"ok": True, "service_restarts": 2, "tasks": 2, "result_events": 2,
          "manual_observe_requests": 0, "paid_calls": 0, "files": checks}
(lab / "artifacts-verified.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": len(checks), "restarts": 2, "paid_calls": 0}))
