"""用现有分析器实测离线分析、确认与采用；网络由子进程审计钩子拦截。"""
import hashlib
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ.get("JIURI_VERIFY_LAB") or ROOT / "docs/evidence/optimization-20261110/real-analysis")
LAB.mkdir(parents=True, exist_ok=True)
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
from desktop.proxy_env import sanitize_no_proxy_env
sanitize_no_proxy_env(os.environ)
os.environ["JIURI_DATA_DIR"] = str(LAB / "data")
from jiuri.server import JiuriService
from jiuri.engine.ffmpeg import FFmpegRunner
from jiuri.analysis.runner import RunnerConfig
from jiuri.analysis.runner import pick_ffmpeg

reference = ROOT / "docs/evidence/optimization-20261110/参考 视频.mp4"
before = hashlib.sha256(reference.read_bytes()).hexdigest()
ffmpeg = FFmpegRunner()
analysis_ffmpeg, analysis_write_ok = pick_ffmpeg()
assert analysis_write_ok
config = RunnerConfig(
    python=os.environ.get("JIURI_VERIFY_ANALYSIS_PYTHON") or sys.executable,
    source_root=ROOT / "vendor/rea-video",
    ffmpeg_dir=str(Path(analysis_ffmpeg).parent), ffmpeg_bin=analysis_ffmpeg,
    ffmpeg_write_ok=analysis_write_ok, models_dir=str(LAB / "models"), timeout=120,
    env_extra={"REA_VIDEO_HOME": str(LAB / "preferences")})
svc = JiuriService(data_dir=str(LAB / "data"), token="real-analysis-local")
svc.analysis._config = lambda: config
report = {"ok": False, "paid_calls": 0, "model_mode": "offline-deterministic", "network": "production subprocess audit blocked"}


def api(route, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(svc.base_url + "/api/v1" + route, data=data,
                                 headers={"Authorization": "Bearer real-analysis-local", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


try:
    svc.start()
    asset = api("/assets/import", {"paths": [str(reference)]})["assets"][0]
    created = api("/analyses", {"reference_asset_id": asset["asset_id"], "offline_only": True,
                                "mode": {"vlm": False, "ocr": False, "stems": False, "packaging": False, "workers": 1}})
    aid = created["analysis"]["analysis_id"]
    report["analysis_id"] = aid
    end = time.monotonic() + 130
    while time.monotonic() < end:
        snapshot = api("/analyses/" + aid)["analysis"]
        if snapshot["state"] in ("succeeded", "partial", "failed", "cancelled"):
            break
        time.sleep(0.5)
    report["snapshot"] = snapshot
    report["log"] = api("/analyses/" + aid + "/log")
    assert snapshot["state"] in ("succeeded", "partial"), snapshot
    result = api("/analyses/" + aid + "/result")
    report["result"] = result
    codes = {item["code"] for item in result["degradations"]}
    assert "FACE_MODEL_DOWNLOADED" not in codes
    assert "FACE_MODEL_UNAVAILABLE" in codes
    assert "Offline analysis: network access disabled" in report["log"]["log"]
    shots = result["shots"]
    assert shots and all(s["end"] > s["start"] for s in shots)
    api("/analyses/" + aid + "/confirm", {"confirmed_shot_ids": [shot["shot_id"] for shot in shots]})
    plan = api("/analyses/" + aid + "/adopt-plan")
    report["adopt_plan"] = plan
    assert plan["ready"] and len(plan["shot_mapping"]) == len(shots)
    previews = [shot.get("preview", {}).get("urls", {}).get("first") for shot in shots]
    report["readable_previews"] = 0
    for preview in previews:
        if preview:
            with urllib.request.urlopen(svc.base_url + preview, timeout=10) as response:
                assert response.read().startswith(b"\xff\xd8")
            report["readable_previews"] += 1
    assert report["readable_previews"] == len(shots)
    assert hashlib.sha256(reference.read_bytes()).hexdigest() == before
    report["source_sha256"] = before
    report["ok"] = True
finally:
    svc.stop()
    (LAB / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "shots": len(shots), "previews": report["readable_previews"], "state": snapshot["state"]}))
