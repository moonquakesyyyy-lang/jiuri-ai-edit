"""Verify the 900-second precut boundary with generated local media."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = (ROOT / "artifacts").resolve()
LAB_VALUE = os.environ.get("JIURI_PRECUT_LONG_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_PRECUT_LONG_LAB must point to a new evidence run directory")
LAB = Path(LAB_VALUE).resolve()
if not LAB.is_relative_to(ARTIFACTS):
    raise SystemExit("JIURI_PRECUT_LONG_LAB must be inside project artifacts")
if LAB.exists():
    raise SystemExit("JIURI_PRECUT_LONG_LAB must not already exist")
TOKEN = "precut-long-source-local-only"
NETWORK_BLOCKS: list[dict] = []
SCRIPT_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest().upper()

sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]


def write_json(name: str, value) -> None:
    (LAB / name).write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _socket_host(args) -> str:
    address = args[1] if len(args) > 1 else ""
    if isinstance(address, tuple) and address:
        return str(address[0])
    return str(address or "")


def loopback_only(event: str, args) -> None:
    hosts: list[str] = []
    if event in ("socket.connect", "socket.sendto"):
        hosts.append(_socket_host(args))
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        hosts.append(str(args[0] if args else ""))
    for host in hosts:
        if host in ("127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1") or host.startswith("127."):
            continue
        NETWORK_BLOCKS.append({"event": event, "host": host})
        raise OSError("Precut verification permits only loopback network access")


sys.addaudithook(loopback_only)
os.environ.update(
    JIURI_DATA_DIR=str(LAB / "data"),
    JIURI_UPDATE_DISABLE="1",
    BCH_AUTO_BROWSER="0",
    JR_NO_BROWSER="1",
)

from desktop.proxy_env import sanitize_no_proxy_env  # noqa: E402

sanitize_no_proxy_env(os.environ)

from jiuri.engine.ffmpeg import FFmpegRunner, find_tools  # noqa: E402
from jiuri.server import JiuriService  # noqa: E402
from jiuri.subtitle_document import SubtitleDocumentService  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def run_ffmpeg(command: list[str], timeout: int) -> dict:
    started = time.monotonic()
    completed = subprocess.run(
        command,
        capture_output=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    elapsed = round(time.monotonic() - started, 3)
    if completed.returncode != 0:
        raise RuntimeError(
            completed.stderr.decode("utf-8", "replace")[-4000:]
            or f"ffmpeg failed: {completed.returncode}"
        )
    return {"seconds": elapsed, "returncode": completed.returncode}


def decode_video(path: Path, ffmpeg: str) -> dict:
    started = time.monotonic()
    completed = subprocess.run(
        [ffmpeg, "-hide_banner", "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {
        "command": "ffmpeg -v error -i <output> -f null -",
        "returncode": completed.returncode,
        "seconds": round(time.monotonic() - started, 3),
        "stderr": completed.stderr.decode("utf-8", "replace")[-2000:],
    }


def make_source(path: Path, seconds: int, ffmpeg: str) -> dict:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=256x144:rate=1",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=8000:duration={seconds}",
        "-af", "volume=0:enable='between(t,100,110)+between(t,300,310)'",
        "-map", "0:v:0", "-map", "1:a:0", "-t", str(seconds),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "16k",
        "-movflags", "+faststart", str(path),
    ]
    timing = run_ffmpeg(command, timeout=900)
    return {
        "path": str(path),
        "duration_requested": seconds,
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
        **timing,
    }


def wait_task(manager, task_id: str, timeout: float = 600) -> dict:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        task = manager.store.get(task_id)
        if task and task["state"] in ("succeeded", "failed", "cancelled"):
            return {**task, "elapsed_seconds": round(time.monotonic() - started, 3)}
        time.sleep(0.5)
    task = manager.store.get(task_id) or {}
    return {**task, "elapsed_seconds": round(time.monotonic() - started, 3), "timeout": True}


def wait_running(manager, task_id: str, timeout: float = 120) -> dict:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        task = manager.store.get(task_id)
        if task and task["state"] in ("succeeded", "failed", "cancelled"):
            return {**task, "wait_seconds": round(time.monotonic() - started, 3)}
        current = manager._current or {}
        runner = current.get("runner")
        if (task and task["state"] == "running" and current.get("task_id") == task_id
                and runner is not None):
            with runner._lock:
                if runner._procs:
                    return {**task, "wait_seconds": round(time.monotonic() - started, 3)}
        time.sleep(0.05)
    return {**(manager.store.get(task_id) or {}),
            "wait_seconds": round(time.monotonic() - started, 3), "timeout": True}


def main() -> int:
    started_at = time.monotonic()
    run_dir = LAB
    run_dir.mkdir(parents=True)
    for name in ("data", "materials", "outputs"):
        (run_dir / name).mkdir()

    ffmpeg, ffprobe = find_tools()
    if not ffmpeg or not ffprobe:
        raise SystemExit("ffmpeg and ffprobe are required")

    source = run_dir / "materials" / "受控精剪_900秒_1fps.mp4"
    rejected_source = run_dir / "materials" / "受控精剪_901秒_1fps.mp4"
    fixture_started = time.monotonic()
    fixture_900 = make_source(source, 900, ffmpeg)
    fixture_901 = make_source(rejected_source, 901, ffmpeg)
    fixture_seconds = round(time.monotonic() - fixture_started, 3)

    service = None
    result = {
        "date": "2026-11-13",
        "status": "running",
        "verification_transport": "local service and generated controlled media",
        "paid_provider_requests": 0,
        "network_blocks": NETWORK_BLOCKS,
        "fixture": {
            "source_900": fixture_900,
            "source_901": fixture_901,
            "generation_seconds": fixture_seconds,
            "video": "256x144, 1 fps, testsrc",
            "audio": "tone muted at 100-110 and 300-310 seconds, controlled signal",
        },
        "cancellation": {
            "task_type": "precut_render full 890.22 second output",
            "method": "real TaskManager.cancel after running FFmpeg process",
        },
        "checks": [],
    }
    try:
        service = JiuriService(
            data_dir=str(run_dir / "data"),
            token=TOKEN,
            start_worker=True,
        )
        service.settings.update({"output_dir": str(run_dir / "outputs")})
        service.start()
        sessions = service.ctx.agent_sessions
        documents = sessions._precut_documents()

        def create_lab(name: str, path: Path, select: bool = False):
            lab_dir = run_dir / name
            material_dir = lab_dir / "materials"
            material_dir.mkdir(parents=True)
            target = material_dir / path.name
            target.write_bytes(path.read_bytes())
            created = sessions.create_session(
                "agent",
                material_root=str(material_dir),
                output_dir=str(run_dir / "outputs"),
            )
            session_id = created["session"]["session_id"]
            if select:
                sessions.select_session("agent", session_id, 0)
            imported = service.ctx.assets.import_paths([str(target)])["assets"][0]
            sessions._store_manifest(session_id, {
                "normalized_root": str(material_dir),
                "files": [imported],
                "errors": [],
                "scanned": 1,
                "valid": 1,
                "failed": 0,
                "total_duration": imported["duration"],
            })
            return session_id, imported, target

        boundary_id, boundary_asset, boundary_path = create_lab("boundary-900", source, select=True)
        rejected_id, rejected_asset, rejected_path = create_lab("boundary-901", rejected_source)

        boundary_probe = FFmpegRunner().probe(boundary_path)
        rejected_probe = FFmpegRunner().probe(rejected_path)
        result["checks"].append({
            "name": "实际时长与源哈希",
            "ok": abs(boundary_probe.duration - 900) <= 0.1
                and rejected_probe.duration > 900,
            "detail": {
                "source_900": {
                    "duration": boundary_probe.duration,
                    "fps": boundary_probe.fps,
                    "width": boundary_probe.width,
                    "height": boundary_probe.height,
                    "sha256": sha256(boundary_path),
                },
                "source_901": {
                    "duration": rejected_probe.duration,
                    "fps": rejected_probe.fps,
                    "width": rejected_probe.width,
                    "height": rejected_probe.height,
                    "sha256": sha256(rejected_path),
                },
            },
        })

        cues = [
            {"cue_id": "long-start", "start": 0.0, "end": 120.0, "text": "长素材开头"},
            {"cue_id": "long-middle", "start": 300.0, "end": 600.0, "text": "长素材中段"},
            {"cue_id": "long-end", "start": 780.0, "end": 899.0, "text": "长素材结尾"},
        ]
        subtitle = SubtitleDocumentService(sessions).save(
            boundary_id,
            boundary_asset["asset_id"],
            cues,
            0,
            "precut-long-source-subtitle",
            run_id="precut-long-source",
        )
        subtitle_revision = subtitle["revision"]

        detect_started = time.monotonic()
        document = documents.detect(
            boundary_id,
            boundary_asset["asset_id"],
            -35,
            0.4,
            0.1,
            0,
            "precut-long-detect",
            run_id="precut-long-source",
        )
        detect_seconds = round(time.monotonic() - detect_started, 3)
        candidates = document.get("candidates") or []
        result["checks"].append({
            "name": "900 秒 silencedetect 与候选保存",
            "ok": document["source_duration"] == 900 and bool(candidates),
            "detail": {
                "seconds": detect_seconds,
                "revision": document["revision"],
                "source_duration": document["source_duration"],
                "candidate_count": len(candidates),
                "candidates": candidates,
            },
        })

        selected = candidates[:1]
        document = documents.decide(
            boundary_id,
            document["revision"],
            [{"candidate_id": item["candidate_id"], "decision": "accept"} for item in selected],
            "precut-long-decide",
            run_id="precut-long-source",
        )
        result["checks"].append({
            "name": "候选选择保存",
            "ok": document["revision"] > 1
                and any(item["decision"] == "accept" for item in document["candidates"]),
            "detail": {
                "revision": document["revision"],
                "accepted": [
                    {"candidate_id": item["candidate_id"], "start": item["start"], "end": item["end"]}
                    for item in document["candidates"] if item["decision"] == "accept"
                ],
            },
        })

        from jiuri.precut_plan import prepare_precut_plan, preview_precut_mapping

        mapping_started = time.monotonic()
        mapping = preview_precut_mapping(sessions, boundary_id, {
            "revision": document["revision"],
            "subtitle_revision": subtitle_revision,
        })
        mapping_seconds = round(time.monotonic() - mapping_started, 3)
        result["checks"].append({
            "name": "长素材 mapping",
            "ok": mapping["duration_seconds"] < 900 and bool(mapping["keep_ranges"]),
            "detail": {**mapping, "seconds": mapping_seconds},
        })

        plan = prepare_precut_plan(sessions, boundary_id, {
            "base_revision": document["revision"],
            "subtitle_revision": subtitle_revision,
            "base_plan_revision": 0,
            "confirm_subtitle_review": True,
            "client_request_id": "precut-long-plan",
        }, run_id="precut-long-source")
        plan_revision = plan["plan"]["revision"]
        render_plan = sessions.call_tool(
            boundary_id,
            "apply_plan_patch",
            {"base_plan_revision": plan_revision, "options_patch": {"fps": 30}},
            "precut-long-source",
        )["result"]
        render_plan_revision = render_plan["plan"]["revision"]
        result["checks"].append({
            "name": "长素材精剪方案保存",
            "ok": plan.get("ready") is True and plan_revision > 0
                and render_plan["plan"]["options"]["fps"] == 30,
            "detail": {
                "plan_revision": plan_revision,
                "render_plan_revision": render_plan_revision,
                "render_fps": render_plan["plan"]["options"]["fps"],
                "shot_count": len(plan["plan"]["shots"]),
                "target_duration_seconds": plan["plan"]["options"]["target_duration_seconds"],
            },
        })

        preview_call = sessions.call_tool(
            boundary_id,
            "render_preview",
            {"plan_revision": render_plan_revision, "seconds": 5, "explicit": True},
            "precut-long-source",
        )
        preview = preview_call["result"]
        preview_task = wait_task(service.ctx.manager, preview["task_id"])
        preview_files = (preview_task.get("result") or {}).get("output_files") or []
        preview_path = Path(preview_files[0]) if preview_files else None
        preview_decode = None
        if preview_path and preview_path.is_file():
            preview_decode = decode_video(preview_path, ffmpeg)
        result["checks"].append({
            "name": "真实 preview 任务与完整解码",
            "ok": preview_task["state"] == "succeeded"
                and bool(preview_decode and preview_decode["returncode"] == 0),
            "detail": {
                "task_id": preview_task["task_id"],
                "state": preview_task["state"],
                "seconds": preview_task["elapsed_seconds"],
                "output": str(preview_path) if preview_path else "",
                "output_sha256": sha256(preview_path) if preview_path and preview_path.is_file() else "",
                "decode": preview_decode,
                "error": preview_task.get("error"),
            },
        })

        outputs_before_cancel = {
            item.name for item in (run_dir / "outputs").iterdir() if item.is_file()
        }
        started_call = sessions.call_tool(
            boundary_id,
            "start_render",
            {"plan_revision": render_plan_revision},
            "precut-long-source",
        )
        confirmation = started_call["result"]["confirmation"]
        approved_call = sessions.confirm(
            boundary_id,
            confirmation["confirmation_id"],
            "approve",
            confirmation["digest"],
        )
        approved = approved_call.get("result") or approved_call
        render_task_id = approved["task_id"]
        running = wait_running(service.ctx.manager, render_task_id)
        cancel_started = time.monotonic()
        cancel_error = ""
        try:
            cancelled_snapshot = service.ctx.manager.cancel(render_task_id)
        except Exception as exc:
            cancel_error = f"{type(exc).__name__}: {exc}"
            cancelled_snapshot = service.ctx.manager.store.get(render_task_id) or {}
        settled = wait_task(service.ctx.manager, render_task_id, timeout=120)
        cancel_latency = round(time.monotonic() - cancel_started, 3)
        task_work = run_dir / "data" / "work" / render_task_id
        outputs_after_cancel = {
            item.name for item in (run_dir / "outputs").iterdir() if item.is_file()
        }
        source_sha_after_cancel = sha256(boundary_path)
        source_sha_before_cancel = result["checks"][0]["detail"]["source_900"]["sha256"]
        result["checks"].append({
            "name": "真实整片任务取消与清理",
            "ok": running.get("state") == "running"
                and not running.get("timeout")
                and settled.get("state") == "cancelled"
                and not cancel_error
                and outputs_after_cancel == outputs_before_cancel
                and not task_work.exists()
                and source_sha_after_cancel == source_sha_before_cancel,
            "detail": {
                "task_id": render_task_id,
                "running_state": running.get("state"),
                "running_stage": running.get("stage"),
                "running_wait_seconds": running.get("wait_seconds"),
                "cancel_call_state": cancelled_snapshot.get("state"),
                "final_state": settled.get("state"),
                "final_stage": settled.get("stage"),
                "cancel_latency_seconds": cancel_latency,
                "task_elapsed_seconds": settled.get("elapsed_seconds"),
                "cancel_error": cancel_error,
                "outputs_before_cancel": sorted(outputs_before_cancel),
                "outputs_after_cancel": sorted(outputs_after_cancel),
                "final_output_created": outputs_after_cancel != outputs_before_cancel,
                "task_work_path": str(task_work),
                "task_work_exists": task_work.exists(),
                "source_sha256_before": source_sha_before_cancel,
                "source_sha256_after": source_sha_after_cancel,
            },
        })

        rejected_started = time.monotonic()
        try:
            documents.detect(
                rejected_id,
                rejected_asset["asset_id"],
                -35,
                0.4,
                0.1,
                0,
                "precut-long-rejected",
                run_id="precut-long-source",
            )
            rejected = {"rejected": False}
        except Exception as exc:
            rejected = {
                "rejected": True,
                "code": str(getattr(exc, "code", type(exc).__name__)),
                "message": str(getattr(exc, "message", exc)),
            }
        rejected_seconds = round(time.monotonic() - rejected_started, 3)
        result["checks"].append({
            "name": "901 秒输入拒绝",
            "ok": rejected.get("rejected") is True
                and rejected.get("code") == "E_PRECUT_DURATION",
            "detail": {
                **rejected,
                "seconds": rejected_seconds,
                "source_duration": rejected_probe.duration,
                "sha256": sha256(rejected_path),
            },
        })

        result.update({
            "status": "passed" if all(item["ok"] for item in result["checks"]) else "failed",
            "run_id": run_dir.name,
            "script_sha256": SCRIPT_SHA256,
            "session_id": boundary_id,
            "source_sha256": sha256(boundary_path),
            "elapsed_seconds": round(time.monotonic() - started_at, 3),
            "exit_code": 0 if all(item["ok"] for item in result["checks"]) else 1,
        })
    except Exception as exc:
        result.update({
            "status": "failed",
            "error": {
                "type": type(exc).__name__,
                "message": str(getattr(exc, "message", exc)),
                "detail": str(getattr(exc, "detail", "")),
            },
            "elapsed_seconds": round(time.monotonic() - started_at, 3),
            "exit_code": 1,
        })
    finally:
        if service is not None:
            service.stop()
        result["network_blocks"] = NETWORK_BLOCKS
        result["paid_provider_requests"] = 0
        (run_dir / "verification.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(json.dumps({
        "status": result["status"],
        "exit_code": result["exit_code"],
        "elapsed_seconds": result["elapsed_seconds"],
        "source_sha256": result.get("source_sha256", ""),
        "checks": [
            {"name": item["name"], "ok": item["ok"]}
            for item in result["checks"]
        ],
    }, ensure_ascii=False))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
