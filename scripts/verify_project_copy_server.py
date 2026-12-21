"""Loopback-only Jiuri HTTP lab for project-copy browser acceptance."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB_VALUE = os.environ.get("JIURI_COPY_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_COPY_LAB must point to a new artifact lab directory")
LAB = Path(LAB_VALUE).resolve()
ARTIFACTS = (ROOT / "artifacts").resolve()
if not LAB.is_relative_to(ARTIFACTS):
    raise SystemExit("JIURI_COPY_LAB must be inside project artifacts")
if LAB.exists():
    raise SystemExit("JIURI_COPY_LAB must not already exist")

LAB.mkdir(parents=True)
for name in ("data", "materials", "outputs"):
    (LAB / name).mkdir()

STOP_FILE = LAB / "stop"
TOKEN = os.environ.get("JIURI_LAB_TOKEN", "project-copy-local-only")
NETWORK_BLOCKS: list[dict] = []


def write_json(name: str, value) -> None:
    (LAB / name).write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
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
        raise OSError("Project-copy verification permits only loopback network access")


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


def tool(sessions, session_id: str, name: str, args: dict) -> dict:
    response = sessions.call_tool(session_id, name, args, run_id=f"copy-lab-{name}")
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

source = make_source(LAB / "materials" / "复制验收 三秒素材.mp4", ffmpeg)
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
        data_dir=str(LAB / "data"), token=TOKEN, start_worker=True
    )
    service.settings.update({"output_dir": str(LAB / "outputs")})
    service.start()
    sessions = service.ctx.agent_sessions
    projects = ProjectSpaceService(service.ctx)

    source_id = sessions.create_session(
        "agent",
        material_root=str(LAB / "materials"),
        output_dir=str(LAB / "outputs"),
    )["session"]["session_id"]
    archived_id = sessions.create_session(
        "agent",
        material_root=str(LAB / "materials"),
        output_dir=str(LAB / "outputs"),
    )["session"]["session_id"]

    asset = service.ctx.assets.import_paths([str(source)])["assets"][0]
    manifest(sessions, source_id, asset)
    sessions._add_message(source_id, "user", "复制这条带字幕和精剪的作品", "", "")
    sessions._story_drafts().save(
        source_id,
        {
            "schema_version": 1,
            "title": "复制验收故事",
            "synopsis": "一段可复制的短剧草稿。",
            "episodes": [],
            "characters": [],
            "scenes": [],
            "shots": [],
        },
        0,
        "copy-lab-story",
        "复制验收故事",
    )
    sessions._speech_drafts().save(
        source_id,
        {
            "schema_version": 1,
            "title": "复制验收口播",
            "script": "每天睡前读一页，让故事陪孩子长大。",
            "segments": [
                {
                    "segment_id": "segment-copy-1",
                    "order": 0,
                    "text": "每天睡前读一页，让故事陪孩子长大。",
                }
            ],
        },
        0,
        "copy-lab-speech",
        "复制验收口播",
    )
    subtitle = SubtitleDocumentService(sessions).save(
        source_id,
        asset["asset_id"],
        [
            {"cue_id": "cue-copy-open", "start": 0.45, "end": 1.35, "text": "翻开第一页"},
            {"cue_id": "cue-copy-close", "start": 1.8, "end": 2.7, "text": "把故事带回家"},
        ],
        0,
        "copy-lab-subtitle",
        run_id="copy-lab",
    )
    detected = tool(
        sessions,
        source_id,
        "inspect_silence_candidates",
        {
            "asset_id": asset["asset_id"],
            "noise_db": -35,
            "min_silence": 0.35,
            "padding_seconds": 0.05,
            "base_revision": 0,
            "client_request_id": "copy-lab-detect",
        },
    )["precut_draft"]
    if not detected["candidates"]:
        raise RuntimeError("fixture did not produce a silence candidate")
    decided = tool(
        sessions,
        source_id,
        "decide_precut_candidates",
        {
            "base_revision": detected["revision"],
            "decisions": [
                {
                    "candidate_id": detected["candidates"][0]["candidate_id"],
                    "decision": "accept",
                }
            ],
            "client_request_id": "copy-lab-decide",
        },
    )["precut_draft"]
    mapping = tool(
        sessions,
        source_id,
        "preview_precut_mapping",
        {"revision": decided["revision"], "subtitle_revision": subtitle["revision"]},
    )
    reviewed = [
        {key: cue[key] for key in ("cue_id", "start", "end", "text")}
        for cue in mapping["subtitle_review"]["cues"]
    ]
    prepared = tool(
        sessions,
        source_id,
        "prepare_precut_plan",
        {
            "base_revision": decided["revision"],
            "base_plan_revision": 0,
            "subtitle_revision": subtitle["revision"],
            "replace_existing_plan": False,
            "confirm_subtitle_review": True,
            "reviewed_cues": reviewed,
            "client_request_id": "copy-lab-plan",
        },
    )

    sessions._add_message(archived_id, "user", "写一条不会参与复制的作品", "", "")
    sessions._speech_drafts().save(
        archived_id,
        {
            "schema_version": 1,
            "title": "已归档口播",
            "script": "归档作品不参与复制。",
            "segments": [
                {"segment_id": "segment-archived", "order": 0, "text": "归档作品不参与复制。"}
            ],
        },
        0,
        "copy-lab-archived",
        "",
    )
    titled = projects.rename(source_id, "待复制的精剪作品", 1)
    archived = projects.rename(archived_id, "已归档作品", 1)
    archived = projects.archive(archived_id, True, archived["index_revision"])
    sessions.select_session("agent", source_id, 0)

    state = {
        "lab": str(LAB),
        "base": service.base_url,
        "token": TOKEN,
        "sourceSessionId": source_id,
        "archivedSessionId": archived_id,
        "sourceTitle": titled["title"],
        "indexRevision": titled["index_revision"],
        "archivedRevision": archived["index_revision"],
        "asset": asset,
        "assetId": asset["asset_id"],
        "sourcePath": str(source),
        "sourceSha256": source_sha256,
        "subtitleRevision": subtitle["revision"],
        "planRevision": prepared["plan"]["revision"],
        "materialsDir": str(LAB / "materials"),
        "outputDir": str(LAB / "outputs"),
        "chrome": chrome,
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
                "sourceSessionId": source_id,
                "pid": os.getpid(),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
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
