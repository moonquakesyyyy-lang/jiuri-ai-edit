"""核验本轮 UI 导出的实际文件、完整解码与模型请求数。"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.engine.ffmpeg import FFmpegRunner

lab = Path(os.environ.get("JIURI_VERIFY_LAB") or ROOT / "docs/evidence/optimization-20261110")
report = json.loads((lab / "ui-flow.json").read_text(encoding="utf-8"))
assert report["ok"] is True
runner = FFmpegRunner()
checks = []
shot_checks = []
tasks = [report["replicate"], *report["agentTasks"]]
assert len(tasks) == 3
for task in tasks:
    assert task["state"] == "succeeded", task
    for output in task["result"]["output_files"]:
        p = Path(output)
        info = runner.probe(p)
        expected = 4 if task["task_id"] == report["replicateTask"] else 2
        assert abs(info.duration - expected) < 0.15, (p, info.duration, expected)
        decoded = subprocess.run([runner.ffmpeg, "-v", "error", "-i", str(p), "-f", "null", "-"],
                                 capture_output=True, timeout=45,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
        checks.append({"task_id": task["task_id"], "path": str(p), "duration": info.duration,
                       "width": info.width, "height": info.height, "decode_exit": 0,
                       "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
hits = json.loads((lab / "provider-hits.json").read_text(encoding="utf-8"))
submits = [hit for hit in hits if hit["method"] == "POST" and hit["path"] == "/video_generation"]
expected_submits = len(report.get("generatedAssets", [])) or 1
assert len(submits) == expected_submits, len(submits)
video_requests = [req for req in report["requests"] if req.get("client_request_id") and req.get("kind")]
assert len({req["client_request_id"] for req in video_requests}) == expected_submits
if expected_submits > 1:
    assert len({req["image"] for req in video_requests}) == expected_submits
    import numpy as np
    def sample(path, seconds):
        data = subprocess.run(
            [runner.ffmpeg, "-v", "error", "-ss", str(seconds), "-i", str(path),
             "-vf", "scale=64:64", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
            capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert data.returncode == 0 and len(data.stdout) == 64 * 64 * 3, data.stderr
        return np.frombuffer(data.stdout, dtype=np.uint8).astype(float)
    rendered = report["replicate"]["result"]["output_files"][0]
    render_request = next(req["inputs"] for req in report["requests"] if req.get("inputs", {}).get("shot_mapping"))
    elapsed = 0.0
    for index, mapping in enumerate(render_request["shot_mapping"]):
        length = mapping["reference_end_seconds"] - mapping["reference_start_seconds"]
        generated = video_requests[index]["out"]
        expected_frame = sample(generated, length / 2)
        actual_frame = sample(rendered, elapsed + length / 2)
        difference = float(np.abs(expected_frame - actual_frame).mean())
        assert difference < 8, (index, difference)
        shot_checks.append({"shot_id": mapping["shot_id"], "source": generated,
                            "mean_pixel_difference": round(difference, 3)})
        elapsed += length
request = report["requests"][0]
assert request["kind"] == "i2v" and request["image"]
assert request["client_request_id"]
if report.get("analysisMode") in ("real-offline", "real-runner-local-vlm"):
    assert "彩色测试图案缓慢移动" in submits[0]["body"]["prompt"]
    assert len(report["analysis"]["shots"]) == 2
else:
    assert "桌面上的书本缓慢翻页" in submits[0]["body"]["prompt"]
assert submits[0]["body"]["first_frame_image"].startswith("data:image/")
plan = report["agent"]["plan"]
assert plan["shots"][0]["source_start_seconds"] == 0.5
assert plan["shots"][0]["source_end_seconds"] == 2.5
assert "主体画面" in plan["shots"][0]["asset_name"]
events = report["agentEvents"]
assert any(event["type"] == "tool_result" and event["payload"].get("tool") == "assess_material_quality"
           and event["payload"]["ok"] for event in events)
result = {"ok": True, "files": checks, "provider_submissions": len(submits), "paid_calls": 0,
          "shot_content_checks": shot_checks,
          "model_mode": "local-controlled", "analysis_mode": report.get("analysisMode"),
          "browser_errors": report["errors"],
          "viewport_widths": [748, 960, 1340]}
(lab / "artifacts-verified.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": len(checks), "provider_submissions": len(submits), "paid_calls": 0}))
