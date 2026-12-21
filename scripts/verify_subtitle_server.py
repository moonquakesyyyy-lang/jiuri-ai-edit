"""Isolated real-HTTP subtitle lab with deterministic Whisper segments."""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
LAB_VALUE = os.environ.get("JIURI_SUBTITLE_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_SUBTITLE_LAB must point to a new artifact lab directory")
LAB = Path(LAB_VALUE).resolve()
ARTIFACTS = (ROOT / "artifacts").resolve()
if not LAB.is_relative_to(ARTIFACTS):
    raise SystemExit("JIURI_SUBTITLE_LAB must be inside project artifacts")
if LAB.exists():
    raise SystemExit("JIURI_SUBTITLE_LAB must not already exist")

LAB.mkdir(parents=True)
(LAB / "data").mkdir()
(LAB / "materials").mkdir()
(LAB / "outputs").mkdir()
STOP_FILE = LAB / "stop"
TOKEN = "subtitle-local-only"
NETWORK_BLOCKS: list[dict] = []
MODEL_LOAD_ATTEMPTS: list[str] = []


def write_json(name: str, value) -> None:
    (LAB / name).write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _host_from_socket_args(args) -> str:
    address = args[1] if len(args) > 1 else ""
    if isinstance(address, tuple) and address:
        return str(address[0])
    return str(address or "")


def loopback_only(event: str, args) -> None:
    hosts: list[str] = []
    if event in ("socket.connect", "socket.sendto"):
        hosts.append(_host_from_socket_args(args))
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        hosts.append(str(args[0] if args else ""))
    for host in hosts:
        if host in ("127.0.0.1", "localhost", "::1"):
            continue
        block = {"event": event, "host": host}
        NETWORK_BLOCKS.append(block)
        write_json("network-blocks.json", NETWORK_BLOCKS)
        raise OSError("Subtitle verification permits only loopback network access")


sys.addaudithook(loopback_only)
os.environ.update(
    BCH_STORE_DIR=str(LAB / "legacy-data"),
    JIURI_DATA_DIR=str(LAB / "data"),
    JIURI_UPDATE_DISABLE="1",
    BCH_AUTO_BROWSER="0",
    JR_NO_BROWSER="1",
)
sys.path[:0] = [
    str(ROOT / "backend"),
    str(ROOT / "legacy" / "app" / "src"),
    str(ROOT),
]

from desktop.proxy_env import sanitize_no_proxy_env  # noqa: E402
sanitize_no_proxy_env(os.environ)

import bch_license  # noqa: E402
import bch_portable  # noqa: E402

bch_portable.material_root = lambda: str(LAB / "materials")
bch_portable.output_root = lambda: str(LAB / "outputs")
bch_license.startup_renew = lambda: None
bch_license.block_new_tasks = lambda: (False, "")

import web_server as ws  # noqa: E402


def fixed_segments(audio_path, lang="zh", model_size="base", log=print):
    source = Path(audio_path)
    assert source.is_file(), source
    log("local fixed Whisper fixture: %s" % source.name)
    return [
        {"start": 0.5, "end": 2.0, "text": "一起读一页"},
        {"start": 2.4, "end": 4.8, "text": "从今天开始"},
    ]


def forbidden_model_load(model_size="base", log=print):
    MODEL_LOAD_ATTEMPTS.append(str(model_size))
    write_json("model-load-attempts.json", MODEL_LOAD_ATTEMPTS)
    raise AssertionError("Subtitle verification must not load or download Whisper")


ws.bch_whisper.transcribe_audio = fixed_segments
ws.bch_whisper._load_model = forbidden_model_load

from jiuri.legacy_api import LegacyGateway  # noqa: E402
from jiuri.server import JiuriService  # noqa: E402
from tests.backend.conftest import make_clip  # noqa: E402
import uvicorn  # noqa: E402


source = make_clip(
    LAB / "materials" / "中文口播素材_六秒.mp4",
    6,
    "640x360",
    pattern="testsrc2",
    audio=True,
)
assert not source.with_suffix(".srt").exists()

legacy_sock = socket.socket()
legacy_sock.bind(("127.0.0.1", 0))
legacy_sock.listen(128)
legacy_port = legacy_sock.getsockname()[1]
legacy_server = uvicorn.Server(uvicorn.Config(
    ws.app,
    log_level="warning",
    access_log=False,
))
legacy_thread = threading.Thread(
    target=lambda: legacy_server.run(sockets=[legacy_sock]),
    name="subtitle-legacy-http",
    daemon=True,
)
legacy_thread.start()
legacy_deadline = time.time() + 15
while True:
    probe = socket.socket()
    try:
        if probe.connect_ex(("127.0.0.1", legacy_port)) == 0:
            break
    finally:
        probe.close()
    if time.time() >= legacy_deadline:
        raise RuntimeError("legacy subtitle HTTP service did not become ready")
    time.sleep(0.05)


class Attached:
    token = ws._ACCESS_TOKEN.get()

    def info(self):
        return {
            "ready": True,
            "baseUrl": f"http://127.0.0.1:{legacy_port}",
            "sourceVersion": "source-subtitle-lab",
        }


service = None
try:
    service = JiuriService(
        data_dir=str(LAB / "data"),
        token=TOKEN,
        start_worker=True,
    )
    service.settings.update({"output_dir": str(LAB / "outputs")})
    service.ctx.legacy = Attached()
    service.ctx.manager.attach_gateway(LegacyGateway(service.ctx))
    service.start()
    sessions = service.ctx.agent_sessions
    session_id = sessions.create_session(
        "agent",
        material_root=str(LAB / "materials"),
        output_dir=str(LAB / "outputs"),
    )["session"]["session_id"]
    session_token = sessions.select_session("agent", session_id, 0)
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
    assert not source.with_suffix(".srt").exists()

    state = {
        "base": service.base_url,
        "token": TOKEN,
        "legacyBase": f"http://127.0.0.1:{legacy_port}",
        "legacyToken": Attached.token,
        "sessionId": session_id,
        "selectionRevision": session_token["revision"],
        "assetId": imported["asset_id"],
        "sourcePath": str(source),
        "sourceDuration": imported["duration"],
        "sourceHasAudio": imported["has_audio"],
        "outputDir": str(LAB / "outputs"),
        "existingSrt": str(source.with_suffix(".srt")),
        "transcribeRoute": "/api/v1/whisper/transcribe",
        "fixtureSegments": fixed_segments(source),
        "modelLoadAttempts": len(MODEL_LOAD_ATTEMPTS),
        "browser": str(ROOT / "legacy/vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe"),
        "stopFile": str(STOP_FILE),
        "pid": os.getpid(),
        "port": service.port,
    }
    write_json("server.json", state)
    print(json.dumps({
        "base": service.base_url,
        "sessionId": session_id,
        "assetId": imported["asset_id"],
        "pid": os.getpid(),
    }, ensure_ascii=False), flush=True)
    if os.environ.get("JIURI_SUBTITLE_VERIFY_ONCE") == "1":
        STOP_FILE.write_text("verified\n", encoding="utf-8")
    while not STOP_FILE.exists():
        write_json("provider-state.json", {
            "modelLoadAttempts": MODEL_LOAD_ATTEMPTS,
            "networkBlocks": NETWORK_BLOCKS,
            "paidCalls": 0,
        })
        time.sleep(0.3)
finally:
    if service is not None:
        service.stop()
    legacy_server.should_exit = True
    ws.JM.pool.shutdown(wait=True)
    legacy_thread.join(timeout=10)
    legacy_sock.close()
    write_json("server-complete.json", {
        "stopped": True,
        "modelLoadAttempts": MODEL_LOAD_ATTEMPTS,
        "networkBlocks": NETWORK_BLOCKS,
        "paidCalls": 0,
    })
