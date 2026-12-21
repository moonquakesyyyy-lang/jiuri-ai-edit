"""Loopback-only Jiuri HTTP lab for project-space browser acceptance."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB_VALUE = os.environ.get("JIURI_PROJECT_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_PROJECT_LAB must point to a new artifact lab directory")
LAB = Path(LAB_VALUE).resolve()
ARTIFACTS = (ROOT / "artifacts").resolve()
if not LAB.is_relative_to(ARTIFACTS):
    raise SystemExit("JIURI_PROJECT_LAB must be inside project artifacts")
if LAB.exists():
    raise SystemExit("JIURI_PROJECT_LAB must not already exist")

LAB.mkdir(parents=True)
for name in ("data", "materials", "outputs"):
    (LAB / name).mkdir()

STOP_FILE = LAB / "stop"
TOKEN = "project-space-local-only"
NETWORK_BLOCKS: list[dict] = []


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
        if (
            host in ("127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1")
            or host.startswith("127.")
        ):
            continue
        NETWORK_BLOCKS.append({"event": event, "host": host})
        write_json("network-blocks.json", NETWORK_BLOCKS)
        raise OSError("Project-space verification permits only loopback network access")


sys.addaudithook(loopback_only)
os.environ.update(
    JIURI_DATA_DIR=str(LAB / "data"),
    JIURI_UPDATE_DISABLE="1",
    BCH_AUTO_BROWSER="0",
    JR_NO_BROWSER="1",
)
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from desktop.proxy_env import sanitize_no_proxy_env  # noqa: E402

sanitize_no_proxy_env(os.environ)

from jiuri.engine.ffmpeg import FFmpegRunner, find_tools  # noqa: E402
from jiuri.project_space_service import ProjectSpaceService  # noqa: E402
from jiuri.server import JiuriService  # noqa: E402
from jiuri.subtitle_document import SubtitleDocumentService  # noqa: E402


def make_source(path: Path, ffmpeg: str) -> Path:
    filters = (
        "[1:a]aformat=sample_rates=48000:channel_layouts=mono,"
        "asplit=2[tone0][tone1];"
        "[2:a]aformat=sample_rates=48000:channel_layouts=mono[silence];"
        "[tone0]atrim=start=0:end=0.8,asetpts=PTS-STARTPTS[a0];"
        "[silence]atrim=start=0:end=0.6,asetpts=PTS-STARTPTS[a1];"
        "[tone1]atrim=start=0.8:end=2.4,asetpts=PTS-STARTPTS[a2];"
        "[a0][a1][a2]concat=n=3:v=0:a=1[aout]"
    )
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=3:size=320x240:rate=15",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=660:sample_rate=48000:duration=3",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=mono",
        "-filter_complex",
        filters,
        "-map",
        "0:v:0",
        "-map",
        "[aout]",
        "-t",
        "3",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-movflags",
        "+faststart",
        str(path),
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise RuntimeError(
            completed.stderr.decode("utf-8", "replace")[-4000:]
            or f"fixture ffmpeg failed: {completed.returncode}"
        )
    return path


def wait_task(manager, task_id: str, timeout: float = 180.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        task = manager.snapshot(task_id)
        if task["state"] == "succeeded":
            return task
        if task["state"] in ("failed", "cancelled"):
            raise RuntimeError(json.dumps(task, ensure_ascii=False))
        if time.monotonic() >= deadline:
            raise TimeoutError(f"task did not finish: {task_id}")
        time.sleep(0.15)


def tool(sessions, session_id: str, name: str, args: dict) -> dict:
    response = sessions.call_tool(session_id, name, args, run_id=f"project-lab-{name}")
    if not response.get("ok"):
        raise RuntimeError(json.dumps(response, ensure_ascii=False))
    return response["result"]


def manifest(sessions, session_id: str, asset: dict) -> None:
    sessions._store_manifest(
        session_id,
        {
            "normalized_root": str(LAB / "materials"),
            "files": [asset],
            "errors": [],
            "scanned": 1,
            "valid": 1,
            "failed": 0,
            "total_duration": asset["duration"],
        },
    )


ffmpeg, ffprobe = find_tools()
if not ffmpeg or not ffprobe:
    raise SystemExit("ffmpeg and ffprobe are required")

source = make_source(LAB / "materials" / "作品空间 三秒素材.mp4", ffmpeg)
source_sha256 = hashlib.sha256(source.read_bytes()).hexdigest().upper()
browser_candidates = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    str(ROOT / "legacy/vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe"),
]
chrome = next((item for item in browser_candidates if Path(item).is_file()), "")

service = None
try:
    service = JiuriService(
        data_dir=str(LAB / "data"),
        token=TOKEN,
        start_worker=True,
    )
    service.settings.update({"output_dir": str(LAB / "outputs")})
    service.start()
    sessions = service.ctx.agent_sessions
    projects = ProjectSpaceService(service.ctx)

    a_id = sessions.create_session(
        "agent",
        material_root=str(LAB / "materials"),
        output_dir=str(LAB / "outputs"),
    )["session"]["session_id"]
    b_id = sessions.create_session(
        "agent",
        material_root=str(LAB / "materials"),
        output_dir=str(LAB / "outputs"),
    )["session"]["session_id"]
    c_id = sessions.create_session(
        "agent",
        material_root=str(LAB / "materials"),
        output_dir=str(LAB / "outputs"),
    )["session"]["session_id"]

    asset = service.ctx.assets.import_paths([str(source)])["assets"][0]
    manifest(sessions, a_id, asset)
    sessions._add_message(a_id, "user", "制作一条带停顿精剪和字幕的作品", "", "")
    subtitle = SubtitleDocumentService(sessions).save(
        a_id,
        asset["asset_id"],
        [
            {"cue_id": "cue-open", "start": 0.45, "end": 1.35, "text": "翻开第一页"},
            {"cue_id": "cue-close", "start": 1.8, "end": 2.7, "text": "把故事带回家"},
        ],
        0,
        "project-space-lab-subtitle",
        run_id="project-space-lab",
    )

    detected = tool(
        sessions,
        a_id,
        "inspect_silence_candidates",
        {
            "asset_id": asset["asset_id"],
            "noise_db": -35,
            "min_silence": 0.35,
            "padding_seconds": 0.05,
            "base_revision": 0,
            "client_request_id": "project-space-detect",
        },
    )["precut_draft"]
    if not detected["candidates"]:
        raise RuntimeError("fixture did not produce a silence candidate")
    decided = tool(
        sessions,
        a_id,
        "decide_precut_candidates",
        {
            "base_revision": detected["revision"],
            "decisions": [
                {
                    "candidate_id": detected["candidates"][0]["candidate_id"],
                    "decision": "accept",
                }
            ],
            "client_request_id": "project-space-decide",
        },
    )["precut_draft"]
    mapping = tool(
        sessions,
        a_id,
        "preview_precut_mapping",
        {"revision": decided["revision"], "subtitle_revision": subtitle["revision"]},
    )
    reviewed = [
        {key: cue[key] for key in ("cue_id", "start", "end", "text")}
        for cue in mapping["subtitle_review"]["cues"]
    ]
    prepared = tool(
        sessions,
        a_id,
        "prepare_precut_plan",
        {
            "base_revision": decided["revision"],
            "base_plan_revision": 0,
            "subtitle_revision": subtitle["revision"],
            "replace_existing_plan": False,
            "confirm_subtitle_review": True,
            "reviewed_cues": reviewed,
            "client_request_id": "project-space-plan",
        },
    )
    preview_started = tool(
        sessions,
        a_id,
        "render_preview",
        {
            "plan_revision": prepared["plan"]["revision"],
            "seconds": 5.0,
            "explicit": True,
        },
    )
    preview_task = wait_task(service.ctx.manager, preview_started["task_id"])

    render_started = tool(
        sessions,
        a_id,
        "start_render",
        {"plan_revision": prepared["plan"]["revision"]},
    )
    confirmation = render_started["confirmation"]
    approved = sessions.confirm(
        a_id,
        confirmation["confirmation_id"],
        "approve",
        confirmation["digest"],
    )
    render_task = wait_task(service.ctx.manager, approved["result"]["task_id"])

    sessions._add_message(b_id, "user", "写一个亲子阅读故事", "", "")
    sessions._story_drafts().save(
        b_id,
        {
            "schema_version": 1,
            "title": "月光书签",
            "synopsis": "孩子用一枚书签记住每晚共读的约定。",
        },
        0,
        "project-space-story",
        "月光书签故事",
    )
    sessions._add_message(c_id, "user", "写一段图书口播", "", "")
    sessions._speech_drafts().save(
        c_id,
        {
            "schema_version": 1,
            "title": "睡前阅读口播",
            "script": "每天睡前读一页，让故事陪孩子长大。",
            "segments": [
                {
                    "segment_id": "segment-1",
                    "order": 0,
                    "text": "每天睡前读一页，让故事陪孩子长大。",
                }
            ],
        },
        0,
        "project-space-speech",
        "睡前阅读口播",
    )

    title_a = projects.rename(a_id, "精剪与字幕成片", 1)
    title_b = projects.rename(b_id, "月光书签故事", 1)
    title_c = projects.rename(c_id, "睡前阅读口播", 1)
    archived_c = projects.archive(c_id, True, title_c["index_revision"])
    selected_a = sessions.select_session("agent", a_id, 0)

    preview_files = preview_task["result"]["output_files"]
    render_files = render_task["result"]["output_files"]
    media = {
        "preview": preview_files[0]["path"] if isinstance(preview_files[0], dict) else str(preview_files[0]),
        "render": render_files[0]["path"] if isinstance(render_files[0], dict) else str(render_files[0]),
    }
    for path in media.values():
        info = FFmpegRunner().verify_video(path)
        if not info.has_audio:
            raise RuntimeError(f"generated media has no audio: {path}")

    state = {
        "lab": str(LAB),
        "base": service.base_url,
        "token": TOKEN,
        "sessionIds": {"a": a_id, "b": b_id, "c": c_id},
        "sessionId": a_id,
        "selectedSessionId": selected_a["session_id"],
        "selectionRevision": selected_a["revision"],
        "switchSessionId": b_id,
        "archivedSessionId": c_id,
        "titles": {
            "a": title_a["title"],
            "b": title_b["title"],
            "c": archived_c["title"],
        },
        "indexRevisions": {
            "a": title_a["index_revision"],
            "b": title_b["index_revision"],
            "c": archived_c["index_revision"],
        },
        "asset": asset,
        "assetId": asset["asset_id"],
        "sourcePath": str(source),
        "sourceSha": source_sha256,
        "sourceSha256": source_sha256,
        "sourceDuration": asset["duration"],
        "sourceHasAudio": asset["has_audio"],
        "subtitleDocumentId": subtitle["document_id"],
        "subtitleRevision": subtitle["revision"],
        "planRevision": prepared["plan"]["revision"],
        "task": {
            "preview": preview_started["task_id"],
            "render": approved["result"]["task_id"],
        },
        "previewTaskId": preview_started["task_id"],
        "renderTaskId": approved["result"]["task_id"],
        "media": media,
        "previewMedia": media["preview"],
        "renderMedia": media["render"],
        "outputDir": str(LAB / "outputs"),
        "materialsDir": str(LAB / "materials"),
        "chrome": chrome,
        "browser": chrome,
        "browserCandidates": browser_candidates,
        "stopFile": str(STOP_FILE),
        "pid": os.getpid(),
        "port": service.port,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
    }
    write_json("server.json", state)
    print(
        json.dumps(
            {
                "base": service.base_url,
                "sessionIds": state["sessionIds"],
                "previewTaskId": preview_started["task_id"],
                "renderTaskId": approved["result"]["task_id"],
                "pid": os.getpid(),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if os.environ.get("JIURI_PROJECT_VERIFY_ONCE") == "1":
        STOP_FILE.write_text("server-ready\n", encoding="utf-8")
    while not STOP_FILE.exists():
        write_json(
            "provider-state.json",
            {"networkBlocks": NETWORK_BLOCKS, "paidCalls": 0, "modelLoadAttempts": []},
        )
        time.sleep(0.3)
finally:
    if service is not None:
        service.stop()
    write_json(
        "server-complete.json",
        {
            "stopped": True,
            "networkBlocks": NETWORK_BLOCKS,
            "paidCalls": 0,
            "modelLoadAttempts": [],
        },
    )
