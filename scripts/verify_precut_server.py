"""Isolated real-HTTP precut lab with deterministic six-second media."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
LAB_VALUE = os.environ.get("JIURI_PRECUT_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_PRECUT_LAB must point to a new artifact lab directory")
LAB = Path(LAB_VALUE).resolve()
ARTIFACTS = (ROOT / "artifacts").resolve()
if not LAB.is_relative_to(ARTIFACTS):
    raise SystemExit("JIURI_PRECUT_LAB must be inside project artifacts")
if LAB.exists():
    raise SystemExit("JIURI_PRECUT_LAB must not already exist")

LAB.mkdir(parents=True)
for name in ("data", "materials", "outputs"):
    (LAB / name).mkdir()
STOP_FILE = LAB / "stop"
TOKEN = "precut-local-only"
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
        raise OSError("Precut verification permits only loopback network access")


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
from jiuri.server import JiuriService  # noqa: E402
from jiuri.subtitle_document import SubtitleDocumentService  # noqa: E402


def make_precut_fixture(path: Path, ffmpeg: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    filters = (
        "[1:a]aformat=sample_rates=48000:channel_layouts=mono,"
        "asplit=3[t0][t1][t2];"
        "[2:a]aformat=sample_rates=48000:channel_layouts=mono,"
        "asplit=2[n0][n1];"
        "[t0]atrim=start=0:end=1.5,asetpts=PTS-STARTPTS[a0];"
        "[n0]atrim=start=0:end=1.0,asetpts=PTS-STARTPTS[s0];"
        "[t1]atrim=start=0:end=1.5,asetpts=PTS-STARTPTS[a1];"
        "[n1]atrim=start=0:end=0.6,asetpts=PTS-STARTPTS[s1];"
        "[t2]atrim=start=0:end=1.4,asetpts=PTS-STARTPTS[a2];"
        "[a0][s0][a1][s1][a2]concat=n=5:v=0:a=1[aout]"
    )
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-f", "lavfi",
        "-i", "testsrc=duration=6:size=640x360:rate=30",
        "-f", "lavfi",
        "-i", "sine=frequency=880:sample_rate=48000:duration=6",
        "-f", "lavfi",
        "-i", "anullsrc=r=48000:cl=mono",
        "-filter_complex", filters,
        "-map", "0:v:0",
        "-map", "[aout]",
        "-t", "6",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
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


ffmpeg, ffprobe = find_tools()
if not ffmpeg or not ffprobe:
    raise SystemExit("ffmpeg and ffprobe are required")
source = make_precut_fixture(LAB / "materials" / "停顿 精剪素材 六秒.mp4", ffmpeg)
source_sha256 = hashlib.sha256(source.read_bytes()).hexdigest().upper()
write_json("model-load-attempts.json", [])

browser_candidates = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
browser = next((item for item in browser_candidates if Path(item).is_file()), "")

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
    created = sessions.create_session(
        "agent",
        material_root=str(LAB / "materials"),
        output_dir=str(LAB / "outputs"),
    )
    session_id = created["session"]["session_id"]
    selection = sessions.select_session("agent", session_id, 0)
    imported = service.ctx.assets.import_paths([str(source)])["assets"][0]
    sessions._store_manifest(session_id, {
        "normalized_root": str(LAB / "materials"),
        "files": [imported],
        "errors": [],
        "scanned": 1,
        "valid": 1,
        "failed": 0,
        "total_duration": imported["duration"],
    })
    seeded_cues = [
        {
            "cue_id": "reading-cross-cut",
            "start": 1.0,
            "end": 3.0,
            "text": "家长和孩子一起阅读",
        },
        {
            "cue_id": "reading-whole",
            "start": 4.7,
            "end": 5.5,
            "text": "每天留出亲子共读时间",
        },
    ]
    subtitle_document = SubtitleDocumentService(sessions).save(
        session_id,
        imported["asset_id"],
        seeded_cues,
        0,
        "precut-lab-subtitle-v1",
        run_id="precut-lab",
    )
    snapshot = sessions.get_session(session_id)
    state = {
        "lab": str(LAB),
        "base": service.base_url,
        "token": TOKEN,
        "sessionId": session_id,
        "selectionRevision": selection["revision"],
        "assetId": imported["asset_id"],
        "sourcePath": str(source),
        "sourceDuration": imported["duration"],
        "sourceHasAudio": imported["has_audio"],
        "sourceSha256": source_sha256,
        "outputDir": str(LAB / "outputs"),
        "sessionOutputDir": snapshot["session"]["output_dir"],
        "materialsDir": str(LAB / "materials"),
        "browser": browser,
        "browserCandidates": browser_candidates,
        "stopFile": str(STOP_FILE),
        "pid": os.getpid(),
        "port": service.port,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "audioTimeline": [
            {"start": 0.0, "end": 1.5, "kind": "tone"},
            {"start": 1.5, "end": 2.5, "kind": "silence"},
            {"start": 2.5, "end": 4.0, "kind": "tone"},
            {"start": 4.0, "end": 4.6, "kind": "silence"},
            {"start": 4.6, "end": 6.0, "kind": "tone"},
        ],
        "subtitleDocumentId": subtitle_document["document_id"],
        "subtitleRevision": subtitle_document["revision"],
        "subtitleCues": subtitle_document["cues"],
    }
    write_json("server.json", state)
    print(json.dumps({
        "base": service.base_url,
        "sessionId": session_id,
        "assetId": imported["asset_id"],
        "pid": os.getpid(),
    }, ensure_ascii=False), flush=True)
    if os.environ.get("JIURI_PRECUT_VERIFY_ONCE") == "1":
        STOP_FILE.write_text("server-ready\n", encoding="utf-8")
    while not STOP_FILE.exists():
        write_json("provider-state.json", {
            "modelLoadAttempts": [],
            "networkBlocks": NETWORK_BLOCKS,
            "paidCalls": 0,
        })
        time.sleep(0.3)
finally:
    if service is not None:
        service.stop()
    write_json("server-complete.json", {
        "stopped": True,
        "networkBlocks": NETWORK_BLOCKS,
        "modelLoadAttempts": [],
        "paidCalls": 0,
    })
