"""核验独立候选包产生的三份成片及修改后的参数。"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.engine.ffmpeg import FFmpegRunner

lab = Path(os.environ["JIURI_VERIFY_LAB"])
report = json.loads((lab / "package-flow.json").read_text(encoding="utf-8"))
assert report["ok"] and report["agentRecovered"]
assert report["paidCalls"] == 0 and not report["errors"] and not report["network"]
runner = FFmpegRunner()
checks = []
shot_checks = []
explicit_video_parameters = []
provider_submissions = 0
tasks = [report["completedTask"], *report["agentTasks"]]
assert len(tasks) == 3
for task in tasks:
    assert task["state"] == "succeeded", task
    expected = 3.967 if task["task_id"] == tasks[0]["task_id"] else 2.0
    assert task["request"]["options"]["width"] == 320
    assert task["request"]["options"]["height"] == 256
    for output in task["result"]["output_files"]:
        path = Path(output)
        assert path.resolve().is_relative_to(lab.resolve()), path
        info = runner.probe(path)
        assert abs(info.duration - expected) < 0.15, (path, info.duration)
        assert (info.width, info.height) == (320, 256)
        decoded = subprocess.run(
            [runner.ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"],
            capture_output=True, timeout=45,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
        checks.append({"task_id": task["task_id"], "path": str(path),
                       "duration": info.duration, "width": info.width, "height": info.height,
                       "decode_exit": 0, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
if report.get("modelMode"):
    import numpy as np

    provider_file = Path(os.environ["JIURI_VERIFY_PROVIDER"])
    hits = json.loads((provider_file.parent / "provider-hits.json").read_text(encoding="utf-8"))
    submits = [hit for hit in hits if hit["method"] == "POST" and hit["path"] == "/video_generation"]
    requests = report["videoRequests"]
    assert len(submits) == len(requests) == len(report["generatedAssets"]) == 2
    for key in ("client_request_id", "image", "out"):
        assert len({request[key] for request in requests}) == 2, key
    assert len({hit["task_id"] for hit in submits}) == 2
    assert len({hit["first_frame_sha256"] for hit in submits}) == 2
    assert all(request["kind"] == "i2v" and request["image"] for request in requests)
    if report.get("explicitResolutionPresent"):
        parameters = report["explicitVideoParameters"]
        assert len(parameters) == 2
        assert [item["shot_id"] for item in parameters] == ["shot_001", "shot_002"]
        for index, (parameter, request, submitted) in enumerate(zip(parameters, requests, submits)):
            assert parameter["resolution"] == request["resolution"] == submitted["resolution"] == "1080P"
            assert parameter["duration"] == request["duration"] == submitted["duration"] == 6
            signature = request.get("provider_signature")
            assert isinstance(signature, str) and len(signature) == 64
            assert all(character in "0123456789abcdef" for character in signature)
            assert parameter["provider_signature"] == signature
            assert parameter["resolution_control"] in ("select", "input")
            explicit_video_parameters.append({
                "shot_id": parameter["shot_id"], "client_request_id": request["client_request_id"],
                "asset_id": report["generatedAssets"][index], "provider_task_id": submitted["task_id"],
                "resolution": submitted["resolution"], "duration": submitted["duration"],
                "provider_signature": signature, "output": request["out"]})
    assert "书页翻动" in submits[0]["prompt"]
    assert "分镜二" in submits[1]["prompt"]
    assert report["mappingAfterImport"] == report["generatedAssets"]
    assert report["modelPlan"]["generated_by"] == "model"
    assert "主体画面" in report["modelPlan"]["shots"][0]["asset_name"]
    assert any(event["type"] == "tool_result" and event["payload"].get("tool") == "assess_material_quality"
               and event["payload"]["ok"] for event in report["agentEvents"])
    assert any(hit["path"] == "/v1/chat/completions" and hit.get("feedback_count") == 1 for hit in hits)

    def sample(file, seconds):
        data = subprocess.run(
            [runner.ffmpeg, "-v", "error", "-ss", str(seconds), "-i", str(file),
             "-vf", "scale=64:64", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
            capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert data.returncode == 0 and len(data.stdout) == 64 * 64 * 3, data.stderr
        return np.frombuffer(data.stdout, dtype=np.uint8).astype(float)

    mappings = report["completedTask"]["request"]["inputs"]["shot_mapping"]
    rendered = report["completedTask"]["result"]["output_files"][0]
    elapsed = 0.0
    assert len(mappings) == 2
    assert len({hashlib.sha256(Path(request["out"]).read_bytes()).hexdigest() for request in requests}) == 2
    for index, mapping in enumerate(mappings):
        assert mapping["source_asset_id"] == report["generatedAssets"][index]
        generated = Path(requests[index]["out"])
        assert generated.resolve().is_relative_to(lab.resolve())
        length = mapping["reference_end_seconds"] - mapping["reference_start_seconds"]
        source_time = mapping["source_start_seconds"] + length / 2
        actual = sample(rendered, elapsed + length / 2)
        difference = float(np.abs(sample(generated, source_time) - actual).mean())
        swapped_difference = float(np.abs(sample(requests[1 - index]["out"], source_time) - actual).mean())
        assert difference < 8 and swapped_difference > difference + 15, (index, difference, swapped_difference)
        shot_checks.append({"shot_id": mapping["shot_id"], "source": str(generated),
                            "mean_pixel_difference": round(difference, 3),
                            "other_shot_difference": round(swapped_difference, 3)})
        if report.get("explicitResolutionPresent"):
            assert mapping["shot_id"] == explicit_video_parameters[index]["shot_id"]
            explicit_video_parameters[index]["output_sha256"] = hashlib.sha256(generated.read_bytes()).hexdigest()
        elapsed += length
    provider_submissions = len(submits)
plan = report["agent"]["plan"]
assert plan["shots"][0]["source_start_seconds"] == 0.5
assert plan["shots"][0]["source_end_seconds"] == 2.5
if report.get("importBinding"):
    binding = report["importBinding"]
    assert binding["nextShotDisabled"] and binding["nextShotEnabledAfterImport"]
    assert binding["originalTargetClearedAfterApply"]
    assert binding["beforeImport"] == {key: binding["duringImport"][key] for key in ("target", "job")}
    assert binding["afterImport"]["shots"][0]["source_asset_id"] == report["generatedAssets"][0]
    assert not binding["afterImport"]["shots"][1]["source_asset_id"]
if report.get("agentQuery"):
    query = report["agentQuery"]
    assert query["bindingBefore"] == query["bindingAfter"]
    assert query["response"]["result"]["task_id"] == query["bindingBefore"]["task_id"]
    assert query["resultEventCount"] == query["reloadResultEventCount"] == 1
    assert query["reloadPlayback"]["width"] == 320 and query["reloadPlayback"]["height"] == 256
    assert abs(query["reloadPlayback"]["duration"] - 2) < 0.15
result = {"ok": True, "paid_calls": 0, "files": checks, "launch_mode": report["mode"],
          "executable": report["executablePath"], "agent_mode": plan["generated_by"],
          "initial_agent_mode": report.get("modelPlan", {}).get("generated_by", plan["generated_by"]),
          "model_mode": report.get("modelMode", "local-rules"),
          "provider_submissions": provider_submissions, "shot_content_checks": shot_checks,
          "explicit_video_parameters": explicit_video_parameters,
          "analysis_mode": "bundled-offline", "source_import": report["sourceImport"]}
if report.get("importBinding"):
    result["import_binding_preserved"] = True
if report.get("agentQuery"):
    result["agent_query_same_task"] = True
    result["agent_query_result_events"] = 1
(lab / "artifacts-verified.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": len(checks), "paid_calls": 0}))
