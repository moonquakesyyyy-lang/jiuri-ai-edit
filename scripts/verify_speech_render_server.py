"""Run isolated speech rendering with real adopted TTS audio and source video."""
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
LAB = Path(os.environ["JIURI_SPEECH_RENDER_LAB"]).resolve()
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
    return result


LegacyGateway.request = request_with_response_loss
service = JiuriService(data_dir=str(LAB / "data"), token="speech-render-local-only")
service.settings.update({"output_dir": str(LAB / "outputs")})


class Attached:
    token = legacy._ACCESS_TOKEN.get()

    def info(self):
        return {"ready": True, "baseUrl": f"http://127.0.0.1:{legacy_port}", "sourceVersion": "source-local"}


service.ctx.legacy = Attached()
try:
    sessions = service.ctx.agent_sessions
    sid = sessions.create_session("agent", material_root=str(LAB / "materials"), output_dir=str(LAB / "outputs"))["session"]["session_id"]
    from tests.backend.conftest import make_clip
    source = make_clip(LAB / "materials" / "reading-source-six-seconds.mp4", 6, "640x360", pattern="testsrc2", audio=False)
    short_source = make_clip(LAB / "materials" / "short-one-second.mp4", 1, "640x360", pattern="smptebars", audio=False)
    imported = service.ctx.assets.import_paths([str(source), str(short_source)])["assets"]
    sessions._store_manifest(sid, {"normalized_root": str(LAB / "materials"), "files": imported, "errors": []})

    def tool(name, args):
        response = sessions.call_tool(sid, name, args, origin="ui")
        if not response["ok"]:
            raise RuntimeError(name + ": " + str(response.get("result")))
        return response["result"]

    content = {"schema_version": 1, "title": "家庭阅读配音成片", "script": "一起翻开绘本。每天共读十分钟。",
        "character_source": "本机受控验收", "segments": [
            {"segment_id": "b-first", "order": 0, "text": "一起翻开绘本。"},
            {"segment_id": "a-second", "order": 1, "text": "每天共读十分钟。"}]}
    document = tool("prepare_speech_draft", {"content": content, "base_revision": 0, "client_request_id": "render-lab-draft"})["speech_draft"]
    generation = tool("prepare_speech_generation", {"base_revision": 1, "scope": "whole_script", "client_request_id": "render-lab-tts"})["generation_draft"]
    confirmation = tool("confirm_speech_generation", {"generation_id": generation["generation_id"], "draft_digest": generation["draft_digest"],
        "cost_confirmed": True, "client_request_id": "render-lab-confirm"})["confirmation"]
    submitted = sessions.confirm(sid, confirmation["confirmation_id"], "approve", confirmation["digest"])
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        current = tool("observe_speech_generation", {"generation_id": generation["generation_id"]})["generation"]
        if current["status"] == "done":
            break
        if current["status"] in ("error", "failed", "unknown"):
            raise RuntimeError("Seed TTS failed: " + str(current.get("error")))
        time.sleep(.1)
    if current["status"] != "done":
        raise RuntimeError("Seed TTS timeout")
    audio_assets = []
    for index, segment in enumerate(content["segments"]):
        adopted = tool("adopt_speech_generation", {"generation_id": generation["generation_id"], "output_index": index,
            "base_revision": 1, "segment_id": segment["segment_id"], "client_request_id": "render-lab-adopt-" + str(index)})
        audio_assets.append(adopted["asset"])
    manager = service.ctx.manager
    original_create = manager.create
    render_requests = []

    def lose_first_render_response(request):
        result = original_create(request)
        if request.get("type") == "speech_render":
            render_requests.append({"client_request_id": request["client_request_id"], "task_id": result[0]["task_id"], "created": result[1]})
            write_json("render-requests.json", render_requests)
            if len(render_requests) == 1:
                write_json("render-lost-response.json", render_requests[-1])
                raise TimeoutError("Local fixture lost the render response after the task was created")
        return result

    retry_mode = os.environ.get("JIURI_SPEECH_RENDER_RETRY_MODE") == "1"
    interrupted_task = None
    interrupted_request = None
    if retry_mode:
        pending = tool("prepare_speech_render", {
            "base_revision": 1, "video_asset_id": imported[0]["asset_id"],
            "audio_asset_ids": [item["asset_id"] for item in audio_assets],
            "burn_subtitles": True, "client_request_id": "render-interruption-seed",
        })["confirmation"]
        started = sessions.confirm(sid, pending["confirmation_id"], "approve", pending["digest"])
        interrupted_task = started["result"]["task_id"]
        interrupted_request = manager.store.get(interrupted_task)["request"]
    manager.create = lose_first_render_response if not retry_mode else original_create
    sessions.select_session("agent", sid, 0)
    service.start()
    state = {
        "base": service.base_url, "token": service.token, "sessionId": sid,
        "outputs": str(LAB / "outputs"), "ffmpeg": runner.ffmpeg, "ffprobe": runner.ffprobe,
        "videoAssetId": imported[0]["asset_id"], "shortVideoAssetId": imported[1]["asset_id"],
        "sourcePath": str(source), "sourceSha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "speechId": document["speech_id"], "speechRevision": 1, "audioAssetIds": [item["asset_id"] for item in audio_assets],
        "audioAssets": audio_assets, "ttsSeedProviderPosts": len(provider_hits),
        "retryMode": retry_mode, "interruptedTaskId": interrupted_task,
        "interruptedRequest": interrupted_request,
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
