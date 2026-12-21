"""核验 Agent 提交恢复的任务去重、结果事件与实际媒体。"""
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
report = json.loads((lab / "agent-recovery-ui.json").read_text(encoding="utf-8"))
assert report["ok"] and report["reloadRecovered"] and not report["errors"]
assert report["paidCalls"] == 0
assert report["confirmationResponse"]["body"]["detail"]["code"] == "E_EXECUTION_UNKNOWN"

lost = report["lost"]
task = report["task"]
observed = report["observed"]
assert lost["created"] is True
assert observed["ok"] and observed["result"]["observed"] == "recovered"
assert observed["result"]["recovered"] is True
assert observed["result"]["task_id"] == task["task_id"] == lost["task_id"]
assert observed["result"]["client_request_id"] == task["client_request_id"] == lost["client_request_id"]
assert task["state"] == "succeeded"
assert len(report["tasksWithRequest"]) == 1
assert report["tasksWithRequest"][0]["task_id"] == lost["task_id"]
assert report["tasksWithRequest"][0]["client_request_id"] == lost["client_request_id"]

events = report["resultEvents"]
assert len(events) == 2
assert all(event["type"] == "execution_result" and event["session_id"] == report["sessionId"]
           for event in events)
assert len({event["seq"] for event in events}) == 2
payloads = [event["payload"] for event in events]
assert len({payload["task_id"] for payload in payloads}) == 2
assert sorted(payload["kind"] for payload in payloads) == ["preview", "render"]
assert all(payload["state"] == "succeeded" for payload in payloads)
render = next(payload for payload in payloads if payload["kind"] == "render")
assert render["task_id"] == lost["task_id"]
assert sum(payload["task_id"] == lost["task_id"] for payload in payloads) == 1

request = task["request"]
assert request["options"]["width"] == 320 and request["options"]["height"] == 256
mapping = request["inputs"]["shot_mapping"]
assert mapping
expected_duration = sum(item["reference_end_seconds"] - item["reference_start_seconds"]
                        for item in mapping)
assert abs(expected_duration - 2.0) < 0.001
assert mapping[0]["source_start_seconds"] == 0.5
assert mapping[0]["source_end_seconds"] == 2.5
playback = report["playback"]
assert (playback["width"], playback["height"]) == (320, 256)
assert abs(playback["duration"] - 2.0) < 0.15


def output_path(value):
    target = Path(value).resolve(strict=True)
    assert target.is_relative_to(lab) and target.is_file(), target
    assert target.stat().st_size > 0, target
    return target


registered_outputs = {
    output_path(item["path"] if isinstance(item, dict) else item)
    for item in task["result"]["output_files"]
}
assert registered_outputs
assert {output_path(item["path"]) for item in render["files"]} == registered_outputs

runner = FFmpegRunner()
checks = []
paths_by_kind = {}
for payload in payloads:
    assert payload["files"]
    paths_by_kind[payload["kind"]] = set()
    for item in payload["files"]:
        target = output_path(item["path"])
        assert item["exists"] is True and item["size_bytes"] == target.stat().st_size
        assert target not in paths_by_kind[payload["kind"]], target
        paths_by_kind[payload["kind"]].add(target)
        info = runner.probe(target)
        assert info.is_video and (info.width, info.height) == (320, 256), info.as_dict()
        assert abs(info.duration - 2.0) < 0.15, (target, info.duration)
        decoded = subprocess.run(
            [runner.ffmpeg, "-v", "error", "-i", str(target), "-f", "null", "-"],
            capture_output=True, timeout=45,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
        checks.append({"task_id": payload["task_id"], "kind": payload["kind"],
                       "path": str(target), "bytes": target.stat().st_size,
                       "duration": info.duration, "width": info.width, "height": info.height,
                       "decode_exit": decoded.returncode,
                       "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
assert paths_by_kind["preview"].isdisjoint(paths_by_kind["render"])

result = {"ok": True, "session_id": report["sessionId"], "recovered_task_id": lost["task_id"],
          "client_request_id": lost["client_request_id"], "tasks_with_request": 1,
          "recovered_execution_results": 1, "result_events": 2,
          "reload_recovered": True, "files": checks, "paid_calls": 0}
(lab / "artifacts-verified.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": len(checks), "tasks_with_request": 1,
                  "recovered_execution_results": 1, "paid_calls": 0}))
