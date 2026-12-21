"""Loopback-only Jiuri HTTP lab for project move and permanent-delete acceptance."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB_VALUE = os.environ.get("JIURI_MOVE_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_MOVE_LAB must point to a new artifact lab directory")
LAB = Path(LAB_VALUE).resolve()
ARTIFACTS = (ROOT / "artifacts").resolve()
if not LAB.is_relative_to(ARTIFACTS):
    raise SystemExit("JIURI_MOVE_LAB must be inside project artifacts")
if LAB.exists():
    raise SystemExit("JIURI_MOVE_LAB must not already exist")

LAB.mkdir(parents=True)
for name in ("data", "materials", "outputs"):
    (LAB / name).mkdir()

STOP_FILE = LAB / "stop"
TOKEN = "project-move-local-only"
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
        raise OSError("Project move verification permits only loopback network access")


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

from jiuri.engine.ffmpeg import find_tools  # noqa: E402
from jiuri.project_space_service import ProjectSpaceService  # noqa: E402
from jiuri.server import JiuriService  # noqa: E402
from jiuri.subtitle_document import SubtitleDocumentService  # noqa: E402


def make_source(path: Path, ffmpeg: str) -> Path:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15",
        "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=48000:duration=2",
        "-t", "2", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart", str(path),
    ]
    completed = subprocess.run(
        command, capture_output=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise RuntimeError(
            completed.stderr.decode("utf-8", "replace")[-4000:]
            or f"fixture ffmpeg failed: {completed.returncode}"
        )
    return path


def tool(sessions, session_id: str, name: str, args: dict) -> dict:
    response = sessions.call_tool(session_id, name, args, run_id=f"move-lab-{name}")
    if not response.get("ok"):
        raise RuntimeError(json.dumps(response, ensure_ascii=False))
    return response["result"]


ffmpeg, ffprobe = find_tools()
if not ffmpeg or not ffprobe:
    raise SystemExit("ffmpeg and ffprobe are required")

source = make_source(LAB / "materials" / "移动验收 两秒素材.mp4", ffmpeg)
source_sha256 = hashlib.sha256(source.read_bytes()).hexdigest().upper()
browser_candidates = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    str(ROOT / "legacy/vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe"),
]
chrome = next((item for item in browser_candidates if Path(item).is_file()), "")

service = None
try:
    service = JiuriService(data_dir=str(LAB / "data"), token=TOKEN, start_worker=True)
    service.settings.update({"output_dir": str(LAB / "outputs")})
    service.start()
    sessions = service.ctx.agent_sessions
    projects = ProjectSpaceService(service.ctx)

    movable_id = sessions.create_session(
        "agent", material_root=str(LAB / "materials"), output_dir=str(LAB / "outputs")
    )["session"]["session_id"]
    deletable_id = sessions.create_session(
        "agent", material_root=str(LAB / "materials"), output_dir=str(LAB / "outputs")
    )["session"]["session_id"]
    keeper_id = sessions.create_session(
        "agent", material_root=str(LAB / "materials"), output_dir=str(LAB / "outputs")
    )["session"]["session_id"]

    asset = service.ctx.assets.import_paths([str(source)])["assets"][0]
    for sid in (movable_id, deletable_id, keeper_id):
        sessions._store_manifest(sid, {
            "normalized_root": str(LAB / "materials"), "files": [asset], "errors": [],
            "scanned": 1, "valid": 1, "failed": 0, "total_duration": asset["duration"]})

    sessions._add_message(movable_id, "user", "这条作品要移动到批量混剪", "", "")
    sessions._story_drafts().save(movable_id, {
        "schema_version": 1, "title": "移动测试故事", "synopsis": "移动后内容保持不变。",
        "episodes": [], "characters": [], "scenes": [], "shots": []},
        0, "move-lab-story", "移动测试故事")
    SubtitleDocumentService(sessions).save(
        movable_id, asset["asset_id"],
        [{"cue_id": "cue-move", "start": 0.3, "end": 1.4, "text": "移动前字幕"}],
        0, "move-lab-subtitle", run_id="move-lab")

    sessions._add_message(deletable_id, "user", "这条作品将被永久删除", "", "")
    sessions._story_drafts().save(deletable_id, {
        "schema_version": 1, "title": "待删除故事", "synopsis": "删除后会话数据清空。",
        "episodes": [], "characters": [], "scenes": [], "shots": []},
        0, "move-lab-delete-story", "待删除故事")
    SubtitleDocumentService(sessions).save(
        deletable_id, asset["asset_id"],
        [{"cue_id": "cue-del", "start": 0.2, "end": 1.2, "text": "待删除字幕"}],
        0, "move-lab-delete-subtitle", run_id="move-lab")

    sessions._add_message(keeper_id, "user", "保留作品用于对照", "", "")
    sessions._speech_drafts().save(keeper_id, {
        "schema_version": 1, "title": "对照口播", "script": "保留作品不受影响。",
        "segments": [{"segment_id": "segment-keeper", "order": 0, "text": "保留作品不受影响。"}]},
        0, "move-lab-keeper", "对照口播")

    moved_title = projects.rename(movable_id, "移动前作品", 1)
    delete_title = projects.rename(deletable_id, "待删除作品", 1)
    keeper_title = projects.rename(keeper_id, "保留作品", 1)
    archived = projects.archive(keeper_id, True, keeper_title["index_revision"])
    sessions.select_session("agent", movable_id, 0)

    deletable_detail = projects.detail(deletable_id)
    state = {
        "lab": str(LAB),
        "base": service.base_url,
        "token": TOKEN,
        "movableId": movable_id,
        "deletableId": deletable_id,
        "keeperId": keeper_id,
        "movableTitle": moved_title["title"],
        "deletableTitle": delete_title["title"],
        "deletableRevision": deletable_detail["index_revision"],
        "movableRevision": moved_title["index_revision"],
        "archivedRevision": archived["index_revision"],
        "assetId": asset["asset_id"],
        "sourcePath": str(source),
        "sourceSha256": source_sha256,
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
    print(json.dumps({
        "base": service.base_url, "movableId": movable_id,
        "deletableId": deletable_id, "pid": os.getpid()}, ensure_ascii=False), flush=True)
    while not STOP_FILE.exists():
        write_json("provider-state.json",
                   {"networkBlocks": NETWORK_BLOCKS, "paidCalls": 0, "modelLoadAttempts": []})
        time.sleep(0.3)
finally:
    if service is not None:
        service.stop()
    write_json("server-complete.json",
               {"stopped": True, "networkBlocks": NETWORK_BLOCKS,
                "paidCalls": 0, "modelLoadAttempts": []})
