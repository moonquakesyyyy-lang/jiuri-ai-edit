"""Exercise bundled Chinese OCR and the production offline analysis adapter."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.analysis import adapter, runner, summary
from jiuri.engine.ffmpeg import FFmpegRunner

lab = Path(os.environ.get("JIURI_VERIFY_LAB") or ROOT / "docs/evidence/agent-ocr-20261111/source")
lab.mkdir(parents=True, exist_ok=True)
resource = Path(os.environ.get("JIURI_VERIFY_RESOURCE_ROOT") or ROOT)
font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 46)
texts = ["每天读书十分钟", "让孩子爱上阅读"]
ff = FFmpegRunner()
for index, text in enumerate(texts):
    image = Image.new("RGB", (720, 1280), (35, 65, 95))
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 1030, 670, 1160), fill="black")
    draw.text((360, 1090), text, font=font, anchor="mm", fill="white")
    image.save(lab / f"字幕{index}.png")
video = lab / "中文阅读参考片.mp4"
ff.run(["-loop", "1", "-i", str(lab / "字幕0.png"), "-loop", "1", "-i", str(lab / "字幕1.png"),
        "-filter_complex", "[0:v]trim=duration=2,setpts=PTS-STARTPTS[a];[1:v]trim=duration=2,setpts=PTS-STARTPTS[b];[a][b]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)])
python = resource / "vendor/rea-video-python/python.exe"
config = runner.RunnerConfig(str(python), resource / "vendor/rea-video", ffmpeg_bin=ff.ffmpeg,
    ffmpeg_dir=str(Path(ff.ffmpeg).parent), ffmpeg_write_ok=True,
    models_dir=str(resource / "vendor/rea-video/models"), timeout=180,
    env_extra={"REA_VIDEO_HOME": str(lab / "preferences")})
mode = runner.AnalysisMode.from_dict({"offline_only": True})
lines = []
outcome = runner.run(config, str(video), mode, on_line=lines.append, work_base=str(lab / "work"))
(lab / "analysis.log").write_text("\n".join(lines), encoding="utf8")
assert outcome.ok, outcome
assert "OCR_UNAVAILABLE" not in outcome.unavailable_components, outcome.unavailable_components
assert not outcome.downloads and not outcome.failed_downloads
raw = outcome.breakdown
(lab / "breakdown.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf8")
result = adapter.adapt(raw, analysis_id="ana_ocr_offline", reference_asset_id="asset_ocr",
    asset={"name": video.name, "duration": 4}, mode=mode.to_dict(), elapsed_seconds=outcome.elapsed)
cues = result["packaging"]["text_cues"]
for index, text in enumerate(texts):
    matches = [cue for cue in cues if cue["text"] == text]
    assert len(matches) == 1, cues
    cue = matches[0]
    assert abs(cue["start"] - index * 2) <= .55 and abs(cue["end"] - (index + 1) * 2) <= .55, cue
    assert cue["end"] > cue["start"]
digest = summary.build_digest(result)
(lab / "analysis.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
(lab / "digest.json").write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf8")
report = {"ok": True, "paidCalls": 0, "offline": True, "elapsed": outcome.elapsed,
    "python": str(python), "resourceRoot": str(resource), "cues": cues,
    "inputSha256": hashlib.sha256(video.read_bytes()).hexdigest(),
    "unavailableComponents": outcome.unavailable_components, "workDirectory": str(outcome.work_dir)}
(lab / "ocr-verified.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
print(json.dumps(report, ensure_ascii=True))
