"""Isolated semantic precut lab with real HTTP model transport and local media."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
LAB_VALUE = os.environ.get("JIURI_SEMANTIC_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_SEMANTIC_LAB must point to a new artifact lab directory")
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
TOKEN = "semantic-precut-local-only"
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
    BCH_STORE_DIR=str(LAB / "legacy-data"),
    JIURI_UPDATE_DISABLE="1",
    BCH_AUTO_BROWSER="0",
    JR_NO_BROWSER="1",
)
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "legacy/app/src"), str(ROOT)]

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
source = make_precut_fixture(LAB / "materials" / "语义 精剪素材 六秒.mp4", ffmpeg)
source_sha256 = hashlib.sha256(source.read_bytes()).hexdigest().upper()
write_json("model-load-attempts.json", [])

browser_candidates = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
browser = next((item for item in browser_candidates if Path(item).is_file()), "")

provider_hits = []
provider_mode = os.environ.get("JIURI_SEMANTIC_PROVIDER_MODE", "valid")
fixed_candidates = [
    {"cue_ids": ["filler"], "exact_quotes": ["嗯"], "category": "filler",
     "explanation": "独立语气词，核对原片后决定是否删除。", "kept_cue_ids": [], "kept_exact_quotes": []},
    {"cue_ids": ["repeat-first"], "exact_quotes": ["一起读书"], "category": "repetition",
     "explanation": "紧邻重复表达，后一句保留。", "kept_cue_ids": ["repeat-keep"], "kept_exact_quotes": ["一起读书"]},
    {"cue_ids": ["false-start"], "exact_quotes": ["读五分钟"], "category": "false_start",
     "explanation": "后一句明确改为十分钟，需人工核对。", "kept_cue_ids": ["correction-keep"], "kept_exact_quotes": ["不，读十分钟"]},
]


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        provider_hits.append({"method": "POST", "path": self.path, "model": body.get("model"),
            "messages_digest": hashlib.sha256(json.dumps(body.get("messages", []), sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            "response_format": body.get("response_format", {}).get("type"), "message_count": len(body.get("messages", []))})
        write_json("provider-hits.json", provider_hits)
        time.sleep(.2)
        candidates = json.loads(json.dumps(fixed_candidates, ensure_ascii=False))
        if provider_mode == "bad-quote":
            candidates[0]["exact_quotes"] = ["模型编造的原文"]
        elif provider_mode == "keep-deleted":
            candidates[1]["kept_cue_ids"] = ["filler"]
            candidates[1]["kept_exact_quotes"] = ["嗯"]
        elif provider_mode == "extra-time":
            candidates[0]["start"] = 0
        elif provider_mode == "error":
            data = json.dumps({"error": {"message": "Local controlled provider failed", "type": "server_error"}}).encode()
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        value = {"id": "semantic-local-" + str(len(provider_hits)), "object": "chat.completion", "created": int(time.time()),
            "model": "semantic-fixture", "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps({"candidates": candidates}, ensure_ascii=False)},
                "finish_reason": "stop"}], "usage": {"prompt_tokens": 200, "completion_tokens": 200, "total_tokens": 400}}
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
threading.Thread(target=provider.serve_forever, daemon=True).start()
import bch_portable
import bch_license
bch_portable.material_root = lambda: str(LAB / "materials")
bch_portable.output_root = lambda: str(LAB / "outputs")
bch_license.startup_renew = lambda: None
bch_license.block_new_tasks = lambda: (False, "")
import bch_ai
bch_ai.save_profiles({"semantic-fixture": {"provider": "custom", "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
    "api_path": "/chat/completions", "model": "semantic-fixture", "key": "local-semantic-fixture"}},
    roles={key: "semantic-fixture" for key, _ in bch_ai.AI_ROLES})
import web_server as legacy
import uvicorn
legacy_socket = socket.socket()
legacy_socket.bind(("127.0.0.1", 0))
legacy_socket.listen(128)
legacy_port = legacy_socket.getsockname()[1]
legacy_server = uvicorn.Server(uvicorn.Config(legacy.app, log_level="error", access_log=False))
threading.Thread(target=lambda: legacy_server.run(sockets=[legacy_socket]), daemon=True).start()

service = None
try:
    service = JiuriService(
        data_dir=str(LAB / "data"),
        token=TOKEN,
        start_worker=True,
    )
    service.settings.update({"output_dir": str(LAB / "outputs")})

    class Attached:
        token = legacy._ACCESS_TOKEN.get()
        def info(self):
            return {"ready": True, "baseUrl": f"http://127.0.0.1:{legacy_port}", "sourceVersion": "source-local"}

    service.ctx.legacy = Attached()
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
        {"cue_id": "filler", "start": .2, "end": .5, "text": "嗯"},
        {"cue_id": "repeat-first", "start": .6, "end": 1.2, "text": "一起读书"},
        {"cue_id": "repeat-keep", "start": 2.6, "end": 3.2, "text": "一起读书"},
        {"cue_id": "false-start", "start": 3.3, "end": 3.7, "text": "读五分钟"},
        {"cue_id": "correction-keep", "start": 4.7, "end": 5.5, "text": "不，读十分钟"},
    ]
    subtitle_document = SubtitleDocumentService(sessions).save(
        session_id,
        imported["asset_id"],
        seeded_cues,
        0,
        "precut-lab-subtitle-v1",
        run_id="precut-lab",
    )
    detected = sessions.call_tool(session_id, "inspect_silence_candidates", {
        "asset_id": imported["asset_id"], "noise_db": -35, "min_silence": .4, "padding_seconds": .1,
        "base_revision": 0, "client_request_id": "semantic-seed-silence"}, origin="ui")
    if not detected["ok"]:
        raise RuntimeError("Silence seed failed")
    precut = detected["result"]["precut_draft"]
    preserved = sessions.call_tool(session_id, "decide_precut_candidates", {"base_revision": precut["revision"],
        "decisions": [{"candidate_id": precut["candidates"][-1]["candidate_id"], "decision": "reject"}],
        "client_request_id": "semantic-seed-keep-silence"}, origin="ui")
    if not preserved["ok"]:
        raise RuntimeError("Silence decision seed failed")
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
        "precutRevision": preserved["result"]["precut_draft"]["revision"],
        "providerBase": f"http://127.0.0.1:{provider.server_port}",
        "legacyBase": f"http://127.0.0.1:{legacy_port}",
        "expectedSemanticCandidates": fixed_candidates,
        "paidCalls": 0,
        "providerMode": provider_mode,
    }
    write_json("server.json", state)
    write_json("provider-hits.json", provider_hits)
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
    legacy_server.should_exit = True
    legacy.JM.pool.shutdown(wait=True)
    provider.shutdown()
    write_json("provider-hits.json", provider_hits)
    write_json("server-complete.json", {
        "stopped": True,
        "networkBlocks": NETWORK_BLOCKS,
        "modelLoadAttempts": [],
        "paidCalls": 0,
    })
