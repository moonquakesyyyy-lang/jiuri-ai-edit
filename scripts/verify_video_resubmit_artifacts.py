"""核验再次提交期间的分镜绑定、独立生成任务与实际媒体。"""
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.engine.ffmpeg import FFmpegRunner

lab = Path(os.environ["JIURI_VERIFY_LAB"]).resolve()
report = json.loads((lab / "video-resubmit-ui.json").read_text(encoding="utf-8"))
assert report["ok"] and not report["errors"] and report["paidCalls"] == 0
assert report["before"] == report["during"]
before = report["before"]
after_submit = report["afterSubmit"]
after_apply = report["afterApply"]
assert before["target"] and len(before["draft"]["shots"]) == 2
assert after_submit["target"] == before["target"]
assert after_submit["draft"] == before["draft"]
assert after_apply["target"] is None
if report.get("storageFailure"):
    assert after_apply["job"] is None and after_submit["job"] is None
    assert report["storageFailure"]["savedJob"] is None
    assert report["storageFailure"]["savedPending"] is None
    assert report["storageWarning"]
    assert "提交结果待核查" not in report["storageFailure"]["text"]
else:
    assert after_apply["job"] == after_submit["job"] == report["second"]["job_id"]
assert before["job"] == report["first"]["job_id"]
assert report["first"]["job_id"] != report["second"]["job_id"]
assert report["first"]["duplicate"] is False and report["second"]["duplicate"] is False

requests = report["submissions"]
assert len(requests) == 2
for key in ("client_request_id", "out", "prompt"):
    assert len({request[key] for request in requests}) == 2, key
assert all(request["kind"] == "t2v" and request["duration"] == 2 for request in requests)
assert requests[0]["provider_signature"] == requests[1]["provider_signature"]
assert re.fullmatch(r"[a-f0-9]{64}", requests[0]["provider_signature"])

generated = report["generatedAsset"]
assert Path(generated["path"]).resolve() == Path(requests[1]["out"]).resolve()
assert (generated["width"], generated["height"]) == (320, 256)
assert abs(generated["duration"] - 2) < 0.15
shots = after_apply["draft"]["shots"]
assert shots[0]["shot_id"] == before["target"]["shot"]["shot_id"]
assert shots[0]["source_asset_id"] == generated["asset_id"]
assert shots[0]["source_start_seconds"] == 0 and shots[0]["source_end_seconds"] == 2
assert shots[1] == before["draft"]["shots"][1]
assert not shots[1]["source_asset_id"]
for key, value in before["draft"].items():
    if key != "shots":
        assert after_apply["draft"][key] == value, key

hits = json.loads((lab / "provider-hits.json").read_text(encoding="utf-8"))
posts = [hit for hit in hits if hit["method"] == "POST" and hit["path"] == "/video_generation"]
assert len(posts) == 2
provider_ids = {urllib.parse.parse_qs(urllib.parse.urlparse(hit["path"]).query)["task_id"][0]
                for hit in hits if hit["method"] == "GET"
                and urllib.parse.urlparse(hit["path"]).path == "/query/video_generation"}
assert provider_ids == {"local_1", "local_2"}
media_ids = [Path(urllib.parse.urlparse(hit["path"]).path).stem for hit in hits
             if hit["method"] == "GET" and hit["path"].startswith("/media/")]
assert media_ids == ["local_1", "local_2"]

history = json.loads((lab / "legacy-data/任务历史.json").read_text(encoding="utf-8"))
ledger = json.loads((lab / "legacy-data/任务历史.json.video-requests.json").read_text(encoding="utf-8"))
runner = FFmpegRunner()
checks = []
for index, (request, post) in enumerate(zip(requests, posts)):
    job_id = report["first" if index == 0 else "second"]["job_id"]
    job = history[job_id]
    assert job["status"] == "done" and not job["error"]
    assert job["submission"]["client_request_id"] == request["client_request_id"]
    assert sum(item.get("submission", {}).get("client_request_id") == request["client_request_id"]
               for item in history.values()) == 1
    assert ledger[request["client_request_id"]]["job_id"] == job_id
    assert ledger[request["client_request_id"]]["digest"] == job["submission"]["digest"]
    assert post["body"]["prompt"] == request["prompt"]
    assert post["body"]["duration"] == request["duration"]
    provider_id = "local_%s" % (index + 1)
    assert any("task_id=" + provider_id in line for line in job["log_tail"])
    target = Path(request["out"]).resolve(strict=True)
    assert target.is_relative_to(lab) and target.is_file()
    assert [Path(value).resolve() for value in job["outputs"]] == [target]
    info = runner.probe(target)
    expected_seconds = 3 if index == 0 else 2
    assert info.is_video and (info.width, info.height) == (320, 256), info.as_dict()
    assert abs(info.duration - expected_seconds) < 0.15, info.duration
    decoded = subprocess.run(
        [runner.ffmpeg, "-v", "error", "-i", str(target), "-f", "null", "-"],
        capture_output=True, timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
    checks.append({"job_id": job_id, "client_request_id": request["client_request_id"],
                   "provider_task_id": provider_id, "path": str(target),
                   "duration": info.duration, "width": info.width, "height": info.height,
                   "bytes": target.stat().st_size, "decode_exit": 0,
                   "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
assert checks[0]["sha256"] != checks[1]["sha256"]
assert checks[1]["bytes"] == generated["size_bytes"]
result = {"ok": True, "target_preserved_during_submit": True,
          "draft_preserved_during_submit": True, "only_original_shot_filled": True,
          "target_cleared_after_apply": True, "browser_submissions": 2,
          "provider_submissions": 2, "independent_jobs": 2, "independent_provider_tasks": 2,
          "files": checks, "paid_calls": 0}
if report.get("storageFailure"):
    result["accepted_job_preserved_after_storage_failure"] = True
    result["stale_pending_cleared"] = True
(lab / "artifacts-verified.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "files": len(checks), "provider_submissions": len(posts),
                  "target_preserved": True, "paid_calls": 0}))
