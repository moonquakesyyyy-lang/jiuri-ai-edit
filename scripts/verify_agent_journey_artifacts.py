"""Decode journey outputs and check source interval and frozen candidate identity."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.engine.ffmpeg import FFmpegRunner

lab = Path(os.environ["JIURI_VERIFY_LAB"])
report = json.loads((lab / "agent-journey.json").read_text(encoding="utf-8"))
assert report["ok"] and report["paidCalls"] == 0 and not report["errors"]
if report.get("toolScope"):
    scope = report["toolScope"]
    assert scope["proposalApplied"] is False
    assert set(scope["rejected"]) == {"observe_execution", "open_result", "cancel_execution"}
    assert scope["cancelledTask"]["state"] == "cancelled"
    assert scope["cancelledTask"]["error"]["code"] == "E_CANCELLED"
runner = FFmpegRunner()
checks = []
tasks = report["tasks"] + ([report["longRender"]] if report.get("longRender") else [])
batch = report.get("batch", False)
if batch:
    assert len(tasks) == 2
    assert report["recovered"]["plan"]["options"]["output_count"] == 2
    assert report["recovered"]["plan"]["options"]["target_duration_seconds"] == 4
    assert report["restarted"]["plan"] == report["recovered"]["plan"]
for task in tasks:
    assert task["state"] == "succeeded"
    long = task is report.get("longRender")
    expected = (1080, 1920, 60) if long else (320, 256, 2)
    if batch:
        assert task["type"] == "mix"
        options = task["request"]["options"]
        assert options["shuffle_shots"] and options["micro_zoom"]
        preview = ":preview:" in task["client_request_id"]
        count, duration = (1, 2) if preview else (2, 4)
        assert options["output_count"] == count
        assert options["target_duration_seconds"] == duration
        assert len(task["result"]["output_files"]) == count
        snapshots = task["result"]["plan_snapshot"]
        assert len(snapshots) == count
        for item in snapshots:
            assert abs(item["planned_duration"] - duration) < .01
            assert all(shot["zoom"] and shot["asset_id"] in task["request"]["inputs"]["asset_ids"]
                       for shot in item["shots"])
        if not preview:
            assert snapshots[0]["shots"] != snapshots[1]["shots"]
            if report.get("mappedBatch"):
                mapping = task["request"]["inputs"]["shot_mapping"]
                expected_shots = [(s["source_asset_id"], s["source_start_seconds"],
                    s["source_end_seconds"] - s["source_start_seconds"]) for s in mapping]
                assert expected_shots[0][1:] == (.5, 2)
                for index, snapshot in enumerate(snapshots):
                    actual = [(s["asset_id"], s["start"], s["duration"]) for s in snapshot["shots"]]
                    assert sorted(actual) == sorted(expected_shots)
                    if index == 0:
                        assert actual == expected_shots
        expected = (320, 256, duration)
    for filename in task["result"]["output_files"]:
        target = Path(filename)
        assert target.resolve().is_relative_to(lab.resolve())
        info = runner.probe(target)
        assert (info.width, info.height) == expected[:2]
        assert abs(info.duration - expected[2]) < .15
        decoded = subprocess.run([runner.ffmpeg, "-v", "error", "-i", filename,
                                  "-f", "null", "-"], capture_output=True, timeout=120,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
        mapping = task["request"]["inputs"].get("shot_mapping", [])
        if not batch:
            assert all(item["source_start_seconds"] == .5 and item["source_end_seconds"] == 2.5
                       for item in mapping)
        checks.append({"path": filename, "task_id": task["task_id"], "duration": info.duration,
                       "width": info.width, "height": info.height, "decode_exit": 0,
                       "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                       "mapped_intervals": len(mapping)})

if batch:
    render_checks = [check for check in checks if abs(check["duration"] - 4) < .15]
    assert len(render_checks) == 2
    assert len({check["sha256"] for check in render_checks}) == 2
    frame_hashes = []
    for check in render_checks:
        frame = subprocess.run([runner.ffmpeg, "-v", "error", "-ss", "0.5", "-i", check["path"],
                                "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                               capture_output=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert frame.returncode == 0 and len(frame.stdout) == 320 * 256 * 3
        frame_hashes.append(hashlib.sha256(frame.stdout).hexdigest())
    assert len(set(frame_hashes)) == 2
    prefix_checks = []
    if report.get("previewPrefix"):
        preview_task = next(t for t in tasks if ":preview:" in t["client_request_id"])
        render_task = next(t for t in tasks if t["client_request_id"].endswith(":render"))
        assert preview_task["request"]["seed"] == render_task["request"]["seed"]
        assert preview_task["request"]["mix_preview"] == {"plan_duration_seconds": 4}
        preview_shots = preview_task["result"]["plan_snapshot"][0]["shots"]
        full_shots = render_task["result"]["plan_snapshot"][0]["shots"]
        for short, full in zip(preview_shots, full_shots):
            assert short["asset_id"] == full["asset_id"] and short["start"] == full["start"]
            assert short["duration"] <= full["duration"]
            assert short["zoom_duration"] == full["duration"]
        for seconds in (.2, .8, 1.6):
            pixels = []
            for task in (preview_task, render_task):
                frame = subprocess.run([runner.ffmpeg, "-v", "error", "-ss", str(seconds), "-i",
                    task["result"]["output_files"][0], "-frames:v", "1", "-f", "rawvideo",
                    "-pix_fmt", "rgb24", "-"], capture_output=True, check=True, timeout=30,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                assert len(frame.stdout) == 320 * 256 * 3
                pixels.append(frame.stdout)
            mean_error = sum(abs(a-b) for a, b in zip(*pixels)) / len(pixels[0])
            assert mean_error < 3, (seconds, mean_error)
            prefix_checks.append({"seconds": seconds, "meanPixelError": mean_error})

freeze_path = Path(os.environ.get("JIURI_VERIFY_SOURCE_FREEZE") or ROOT / "docs/evidence/agent-visual-20261111/source-freeze.json")
freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
drift = [item["path"] for item in freeze["files"] if item["path"].startswith(("backend/", "frontend/", "desktop/"))
         and hashlib.sha256((ROOT / item["path"]).read_bytes()).hexdigest() != item["sha256"]]
assert not drift, drift
measured = report["responsiveness"]
summary = {"ok": True, "batch": batch, "paidCalls": 0, "videos": checks, "frozenProductDrift": drift,
           "turns": [{key: turn[key] for key in ("text", "acceptedMs", "completedMs")}
                     for turn in report["turns"]],
           "inputMsRange": [min(m["inputMs"] for m in measured), max(m["inputMs"] for m in measured)],
           "inputAndPanelMsRange": [min(m["inputAndPanelMs"] for m in measured), max(m["inputAndPanelMs"] for m in measured)],
           "longRenderMeasurement": next((m for m in measured if m["stage"] == "long-render-running"), None),
           "sourceCount": len(report["sources"]), "recoveredPlanRevision": report["recovered"]["plan"]["revision"]}
if report.get("turnOutcomes"):
    summary["turnOutcomes"] = report["turnOutcomes"]
if report.get("followupTimeoutRecovery"):
    recovery = report["followupTimeoutRecovery"]
    assert recovery["timeoutSeconds"] == 90 and recovery["sourcesRecovered"] > 0
    assert recovery["repeatedSearch"] is False and recovery["tasksBeforeConfirmation"] == 0
    summary["followupTimeoutRecovery"] = recovery
if report.get("structuredOutput"):
    structured = report["structuredOutput"]
    assert structured["mode"] in ("json_object", "json_schema", "prompt_json")
    assert structured["fallback"] is (structured["mode"] == "prompt_json")
    assert structured["verifiedDecisions"] >= len(report["turns"])
    summary["structuredOutput"] = structured
if report.get("actionAuthorization"):
    assert len(report["actionAuthorization"]) == 3
    assert all(item["tasks"] == 0 and item["planPreserved"] for item in report["actionAuthorization"])
    summary["actionAuthorization"] = report["actionAuthorization"]
if report.get("historyWindow"):
    assert report["historyWindow"] == {"messages": 520, "events": 520}
    summary["historyWindow"] = report["historyWindow"]
if batch:
    summary["batchVariation"] = {"distinctFiles": 2, "firstFrameSha256": frame_hashes,
                                 "differentPlans": True}
    summary["restartRecovered"] = True
    if report.get("mappedBatch"):
        summary["editedSourceIntervalsPreserved"] = True
    if report.get("previewPrefix"):
        summary["previewPrefix"] = {"sameSeed": True, "frameChecks": prefix_checks}
if report.get("toolScope"):
    summary["toolScope"] = {"rejectedCrossSession": report["toolScope"]["rejected"],
                            "runningTaskCancelled": True, "proposalKeptPlan": True}
(lab / "artifacts-verified.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "decodedVideos": len(checks), "productDrift": len(drift)}))
