"""核验刷新恢复后的原镜映射、请求数与实际成片。"""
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
report = json.loads((lab / "recovery-ui.json").read_text(encoding="utf-8"))
assert report["ok"] and not report["errors"]
assert report["recovered"]["job_id"] == report["original"]["job_id"]
assert report["recovered"]["duplicate"] is True
assert report["browserSubmissions"][0] == report["browserSubmissions"][1]
hits = json.loads((lab / "provider-hits.json").read_text(encoding="utf-8"))
submissions = [hit for hit in hits if hit["method"] == "POST" and hit["path"] == "/video_generation"]
assert len(submissions) == 1
task = report["replicate"]
assert task["state"] == "succeeded"
if report.get("importBinding"):
    binding = report["importBinding"]
    assert binding["nextShotDisabled"] and binding["nextShotEnabledAfterImport"]
    assert binding["beforeImport"] == {key: binding["duringImport"][key] for key in ("target", "job")}
    assert binding["originalTargetClearedAfterApply"]
    generated = next(asset for asset in task["result"]["summary"]["mapping"]
                     if asset["shot_id"] == binding["beforeImport"]["target"]["shot"]["shot_id"])
    assert binding["afterImport"]["shots"][0]["source_asset_id"] == generated["asset_id"]
    assert not binding["afterImport"]["shots"][1]["source_asset_id"]
shots = task["request"]["inputs"]["shot_mapping"]
assert shots == report["restoredDraft"]["shots"]
assert len(shots) == 2
expected_duration = sum(shot["source_end_seconds"] - shot["source_start_seconds"] for shot in shots)
runner = FFmpegRunner()
checks = []
for output in task["result"]["output_files"]:
    output_path = Path(output)
    info = runner.probe(output_path)
    assert abs(info.duration - expected_duration) < 0.15
    decoded = subprocess.run([runner.ffmpeg, "-v", "error", "-i", str(output_path), "-f", "null", "-"],
                             capture_output=True, timeout=45,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
    checks.append({"path": str(output_path), "duration": info.duration, "decode_exit": 0,
                   "sha256": hashlib.sha256(output_path.read_bytes()).hexdigest()})
result = {"ok": True, "files": checks, "browser_submissions": 2, "model_submissions": 1,
          "original_job_id": report["original"]["job_id"], "mapping_preserved": True, "paid_calls": 0}
if report.get("importBinding"):
    result["import_binding_preserved"] = True
(lab / "artifacts-verified.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": len(checks), "model_submissions": 1, "paid_calls": 0}))
