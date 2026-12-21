"""Verify two generated clips and the composed reference video."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.engine.ffmpeg import FFmpegRunner

lab = Path(os.environ["JIURI_VERIFY_LAB"])
report = json.loads((lab / "agent-reference-flow.json").read_text(encoding="utf-8"))
assert report["ok"] and not report["errors"] and report["paidCalls"] == 0
runner = FFmpegRunner()
rendered = Path(report["task"]["result"]["output_files"][0])
files = [Path(request["out"]) for request in report["requests"]] + [rendered]
assert len(files) == 3
verified = []
for path in files:
    assert path.resolve().is_relative_to(lab.resolve())
    decoded = subprocess.run([runner.ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
    meta = runner.probe(path)
    verified.append({"path": str(path), "duration": meta.duration, "width": meta.width,
                     "height": meta.height, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     "full_decode": True})

def sample(path, seconds, normalize=False):
    filters = "scale=64:64"
    if normalize:
        width, height = report["taskRequest"]["options"]["width"], report["taskRequest"]["options"]["height"]
        filters = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}," + filters
    data = subprocess.run([runner.ffmpeg, "-v", "error", "-ss", str(seconds), "-i", str(path),
        "-vf", filters, "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
        capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert data.returncode == 0 and len(data.stdout) == 64 * 64 * 3, data.stderr
    return np.frombuffer(data.stdout, dtype=np.uint8).astype(float)

checks = []
elapsed = 0
mappings = report["taskRequest"]["inputs"]["shot_mapping"]
assert [item["source_asset_id"] for item in mappings] == report["generatedAssets"]
for index, mapping in enumerate(mappings):
    length = mapping["reference_end_seconds"] - mapping["reference_start_seconds"]
    seconds = mapping["source_start_seconds"] + length / 2
    actual = sample(rendered, elapsed + length / 2)
    difference = float(np.abs(actual - sample(files[index], seconds, True)).mean())
    other = float(np.abs(actual - sample(files[1 - index], seconds, True)).mean())
    assert difference < 8 and other > difference + 5, (difference, other)
    checks.append({"shot_id": mapping["shot_id"], "difference": difference, "other_shot_difference": other})
    elapsed += length
assert abs(verified[-1]["duration"] - elapsed) < .15
result = {"ok": True, "paidCalls": 0, "files": verified, "shotChecks": checks}
(lab / "artifacts-verified.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": 3, "shotChecks": 2}))
