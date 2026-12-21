"""Run isolated speech HTTP jobs against a local audio provider."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ["JIURI_SPEECH_LAB"]).resolve()
if not LAB.is_relative_to((ROOT / "artifacts").resolve()) or LAB.exists():
    raise SystemExit("Use a new lab directory inside project artifacts")
LAB.mkdir(parents=True)
for name in ("data", "outputs", "materials", "provider-media"):
    (LAB / name).mkdir()
os.environ.update(
    JIURI_DATA_DIR=str(LAB / "data"), BCH_STORE_DIR=str(LAB / "legacy-data"),
    JIURI_UPDATE_DISABLE="1", BCH_AUTO_BROWSER="0", JR_NO_BROWSER="1",
)
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "legacy/app/src"), str(ROOT)]


def write_json(name, value):
    (LAB / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


network_blocks = []


def loopback_only(event, args):
    address = None
    if event in ("socket.connect", "socket.sendto"):
        address = args[1] if len(args) > 1 else None
        address = address[0] if isinstance(address, tuple) else address
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        address = args[0] if args else None
    if address is not None and str(address) not in ("localhost", "127.0.0.1", "::1", "::ffff:127.0.0.1"):
        network_blocks.append({"event": event, "host": str(address)})
        write_json("network-blocks.json", network_blocks)
        raise OSError("Speech verification only permits loopback access")


sys.addaudithook(loopback_only)
from desktop.proxy_env import sanitize_no_proxy_env
sanitize_no_proxy_env(os.environ)
from jiuri.engine.ffmpeg import FFmpegRunner

runner = FFmpegRunner()
audio_paths = [LAB / "provider-media" / "segment-one.mp3", LAB / "provider-media" / "segment-two.wav"]
for index, output in enumerate(audio_paths):
    subprocess.run([
        runner.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
        f"sine=frequency={440 + index * 220}:sample_rate=44100:duration=2", str(output),
    ], capture_output=True, check=True)
provider_hits = []
job_requests = []
lost_response = None


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/audio/speech":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        index = len(provider_hits) % 2
        raw = audio_paths[index].read_bytes()
        provider_hits.append({
            "method": "POST", "path": self.path, "model": body.get("model"),
            "voice": body.get("voice"), "inputDigest": hashlib.sha256(str(body.get("input", "")).encode()).hexdigest(),
            "bytes": len(raw), "format": "mp3" if index == 0 else "wav",
        })
        write_json("provider-hits.json", provider_hits)
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg" if index == 0 else "audio/wav")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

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
import web_server as legacy
import bch_profiles
bch_profiles.save_profiles("tts", {"speech-fixture": {
    "provider": "openai", "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
    "key": "local-speech-fixture", "model": "speech-local-model", "voice": "local-voice",
}}, {"default": "speech-fixture"})
import uvicorn
legacy_socket = socket.socket()
legacy_socket.bind(("127.0.0.1", 0))
legacy_socket.listen(128)
legacy_port = legacy_socket.getsockname()[1]
legacy_server = uvicorn.Server(uvicorn.Config(legacy.app, log_level="error", access_log=False))
threading.Thread(target=lambda: legacy_server.run(sockets=[legacy_socket]), daemon=True).start()
from jiuri.server import JiuriService
from jiuri.legacy_api import LegacyGateway

original_request = LegacyGateway.request


def request_with_response_loss(self, path, method="GET", body=None, **kwargs):
    global lost_response
    result = original_request(self, path, method, body, **kwargs)
    if path == "/api/tts/jobs" and method == "POST":
        job_requests.append({
            "client_request_id": body["client_request_id"], "job_id": result.get("job_id"),
            "duplicate": result.get("duplicate", False), "out_dir": body.get("out_dir"),
        })
        write_json("tts-requests.json", job_requests)
        if lost_response is None:
            lost_response = {"client_request_id": body["client_request_id"], "job_id": result.get("job_id")}
            write_json("lost-response.json", lost_response)
            raise TimeoutError("Local fixture lost the TTS response after the real job was created")
    return result


LegacyGateway.request = request_with_response_loss
service = JiuriService(data_dir=str(LAB / "data"), token="speech-local-only")
service.settings.update({"output_dir": str(LAB / "outputs")})


class Attached:
    token = legacy._ACCESS_TOKEN.get()

    def info(self):
        return {"ready": True, "baseUrl": f"http://127.0.0.1:{legacy_port}", "sourceVersion": "source-local"}


service.ctx.legacy = Attached()
try:
    sessions = service.ctx.agent_sessions
    sid = sessions.create_session("agent", output_dir=str(LAB / "outputs"))["session"]["session_id"]
    sessions.select_session("agent", sid, 0)
    service.start()
    state = {
        "base": service.base_url, "token": service.token, "sessionId": sid,
        "outputs": str(LAB / "outputs"), "ffmpeg": runner.ffmpeg, "ffprobe": runner.ffprobe,
        "providerBase": f"http://127.0.0.1:{provider.server_port}",
        "legacyBase": f"http://127.0.0.1:{legacy_port}", "paidCalls": 0,
    }
    write_json("server.json", state)
    write_json("provider-hits.json", provider_hits)
    write_json("network-blocks.json", network_blocks)
    print(json.dumps(state, ensure_ascii=True), flush=True)
    while not (LAB / "stop").exists():
        time.sleep(.25)
finally:
    service.stop()
    legacy_server.should_exit = True
    legacy.JM.pool.shutdown(wait=True)
    provider.shutdown()
    write_json("provider-hits.json", provider_hits)
    write_json("tts-requests.json", job_requests)
    write_json("network-blocks.json", network_blocks)
