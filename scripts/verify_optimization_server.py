"""隔离验收服务：受控模型响应，真实 HTTP、素材库、任务与 FFmpeg。"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ.get("JIURI_VERIFY_LAB") or ROOT / "docs/evidence/optimization-20261110")
REAL_ANALYSIS = os.environ.get("JIURI_VERIFY_REAL_ANALYSIS") == "1"
ALL_SHOTS = os.environ.get("JIURI_VERIFY_ALL_SHOTS") == "1"
VLM_PROMPTS = os.environ.get("JIURI_VERIFY_VLM_PROMPTS") == "1"
LOCAL_VLM = os.environ.get("JIURI_VERIFY_LOCAL_VLM") == "1"
LOCAL_VLM_PARTIAL = os.environ.get("JIURI_VERIFY_LOCAL_VLM_PARTIAL") == "1"
visual_media = []
DURATION_CONSTRAINTS = os.environ.get("JIURI_VERIFY_DURATION_CONSTRAINTS") == "1"
RESOLUTION_CONSTRAINTS = os.environ.get("JIURI_VERIFY_RESOLUTION_CONSTRAINTS") == "1"
AGENT_RESPONSE_LOSS = os.environ.get("JIURI_VERIFY_AGENT_RESPONSE_LOSS") == "1"
AGENT_RESTART = os.environ.get("JIURI_VERIFY_AGENT_RESTART") == "1"
AGENT_REFERENCE = os.environ.get("JIURI_VERIFY_AGENT_REFERENCE") == "1"
LAB.mkdir(parents=True, exist_ok=True)
os.environ.update(BCH_STORE_DIR=str(LAB / "legacy-data"), JIURI_UPDATE_DISABLE="1",
                  BCH_AUTO_BROWSER="0", JR_NO_BROWSER="1", JIURI_DATA_DIR=str(LAB / "data"))
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "legacy" / "app" / "src"), str(ROOT)]
from desktop.proxy_env import sanitize_no_proxy_env
sanitize_no_proxy_env(os.environ)
from jiuri.engine.ffmpeg import FFmpegRunner
from tests.backend.conftest import make_clip

runner = FFmpegRunner()
materials = LAB / "materials"
first = make_clip(materials / "主体画面.mp4", 3, "320x256", pattern="testsrc2")
second = make_clip(LAB / "second.mp4", 2, "320x256", pattern="smptebars")
black = materials / "黑场.mp4"
runner.run(["-f", "lavfi", "-i", "color=c=black:size=320x256:rate=30", "-t", "3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(black)])
reference = LAB / "参考 视频.mp4"
runner.run(["-i", str(first), "-i", str(second), "-filter_complex",
            "[0:v]trim=duration=2,setpts=PTS-STARTPTS[a];[1:v]setpts=PTS-STARTPTS[b];[a][b]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(reference)])
hits = []
polls = {}


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        if self.path == "/chat/completions":
            content = body["messages"][0]["content"]
            prompt = next(item["text"] for item in content if item["type"] == "text")
            is_shot = "判断这个镜头" in prompt
            media_key = next((item["image_url"]["url"] for item in content if item["type"] == "image_url"), "")
            if is_shot and media_key not in visual_media:
                visual_media.append(media_key)
            if LOCAL_VLM_PARTIAL and is_shot and visual_media.index(media_key) > 0:
                hits.append({"stage": "shot", "failure": "controlled-503", "media_count": sum(item["type"] == "image_url" for item in content)})
                self.send_error(503, "Controlled unavailable shot")
                return
            hits.append({"method": "POST", "path": self.path, "model": body.get("model"),
                         "media_count": sum(item["type"] == "image_url" for item in content),
                         "stage": "shot" if is_shot else "whole"})
            result = ({"label_probs": {"ai_video": 0.95, "live_action": 0.05},
                       "description": "彩色测试图案缓慢移动，桌面上的书本缓慢翻页为受控模型描述",
                       "replication": {"video_prompt": "彩色测试图案缓慢移动，镜头保持构图"},
                       "evidence": ["本地受控视觉服务回复"], "material_origin": "ai_generated"}
                      if is_shot else {"overall_production": "AI生成视频", "warnings": []})
            return self.reply({"choices": [{"message": {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)}}]})
        hits.append({"method": "POST", "path": self.path, "body": body})
        assert self.path == "/video_generation", self.path
        tid = f"local_{len(polls) + 1}"
        polls[tid] = 0
        self.reply({"task_id": tid, "base_resp": {"status_code": 0}})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        hits.append({"method": "GET", "path": self.path})
        if parsed.path == "/query/video_generation":
            tid = urllib.parse.parse_qs(parsed.query)["task_id"][0]
            polls[tid] += 1
            self.reply({"status": "Processing" if polls[tid] == 1 else "Success",
                        "file_id": tid, "video_width": 320, "video_height": 256})
        elif parsed.path == "/files/retrieve":
            tid = urllib.parse.parse_qs(parsed.query)["file_id"][0]
            self.reply({"file": {"download_url": f"http://127.0.0.1:{self.server.server_port}/media/{tid}.mp4"}})
        elif parsed.path.startswith("/media/"):
            data = (second if parsed.path.endswith("local_2.mp4") else first).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_error(404)

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
threading.Thread(target=provider.serve_forever, daemon=True).start()
real_urlopen = urllib.request.urlopen


def local_only(req, *args, **kwargs):
    url = getattr(req, "full_url", str(req))
    assert urllib.parse.urlparse(url).hostname in ("127.0.0.1", "localhost"), url
    return real_urlopen(req, *args, **kwargs)


urllib.request.urlopen = local_only
import bch_portable
import bch_license
bch_portable.material_root = lambda: str(materials)
bch_portable.output_root = lambda: str(LAB / "outputs")
bch_license.startup_renew = lambda: None
bch_license.block_new_tasks = lambda: (False, "")
import web_server as ws
import bch_profiles
if DURATION_CONSTRAINTS:
    original_capability = ws.bch_video.capability
    ws.bch_video.duration_constraints = lambda *a, **k: {
        "duration_values": [6, 10], "duration_note": "当前验收模型支持 6 / 10 秒；分镜回填时按目标长度裁切"}
    ws.bch_video.capability = lambda *a, **k: {
        **original_capability(*a, **k), **ws.bch_video.duration_constraints()}
if RESOLUTION_CONSTRAINTS:
    original_capability = ws.bch_video.capability

    def resolution_constraints(kind=None, model=None, resolution="", **kwargs):
        endpoint = {"minimax": True}
        return ws.bch_video._duration_constraints(endpoint, kind or "i2v", "MiniMax-Hailuo-2.3", resolution)

    def resolution_capability(*args, **kwargs):
        result = original_capability(*args, **kwargs)
        result.update(resolution_values=["768P", "1080P"], default_resolution="768P", resolution_error="")
        try:
            result.update(resolution_constraints(kwargs.get("kind"), resolution=kwargs.get("resolution", "")))
        except ws.bch_video.VideoError as exc:
            result["resolution_error"] = str(exc)
        return result

    ws.bch_video.duration_constraints = resolution_constraints
    ws.bch_video.capability = resolution_capability
real_profiles = bch_profiles.list_profiles


def profiles(domain):
    if domain == "video":
        return ({"本地验收": {"provider": "minimax", "base_url": f"http://127.0.0.1:{provider.server_port}",
                              "key": "", "model": "local-video"}},
                {kind: "本地验收" for kind in ("t2v", "i2v", "r2v")})
    return real_profiles(domain)


bch_profiles.list_profiles = profiles
import uvicorn
legacy_sock = socket.socket()
legacy_sock.bind(("127.0.0.1", 0))
legacy_sock.listen(128)
legacy_port = legacy_sock.getsockname()[1]
legacy_server = uvicorn.Server(uvicorn.Config(ws.app, log_level="error", access_log=False))
threading.Thread(target=lambda: legacy_server.run(sockets=[legacy_sock]), daemon=True).start()

from jiuri.server import JiuriService
from jiuri import agent_session_service
from jiuri.analysis import runner as analysis_runner
from tests.backend.test_reference_analysis import _shot, _breakdown
svc = JiuriService(data_dir=str(LAB / "data"), token="optimization-local-only")
if AGENT_RESTART:
    agent_session_service.TASK_WATCH_INTERVAL_SECONDS = 60
svc.settings.update({"output_dir": str(LAB / "outputs")})
if AGENT_RESPONSE_LOSS:
    original_create = svc.ctx.manager.create
    lost_render_response = False

    def create_with_lost_response(request):
        global lost_render_response
        task, created = original_create(request)
        if not lost_render_response and str(request.get("client_request_id", "")).endswith(":render"):
            lost_render_response = True
            (LAB / "agent-lost-response.json").write_text(json.dumps({
                "task_id": task["task_id"], "client_request_id": request["client_request_id"],
                "created": created}, ensure_ascii=False), encoding="utf-8")
            raise TimeoutError("本机验收：制作任务已落库，提交响应丢失")
        return task, created

    svc.ctx.manager.create = create_with_lost_response


class Attached:
    token = ws._ACCESS_TOKEN.get()

    def info(self):
        return {"ready": True, "baseUrl": f"http://127.0.0.1:{legacy_port}", "sourceVersion": "source"}


svc.ctx.legacy = Attached()
if REAL_ANALYSIS:
    analysis_ffmpeg, write_ok = analysis_runner.pick_ffmpeg()
    assert write_ok
    config = analysis_runner.RunnerConfig(
        os.environ.get("JIURI_VERIFY_ANALYSIS_PYTHON") or sys.executable, ROOT / "vendor/rea-video",
        ffmpeg_dir=str(Path(analysis_ffmpeg).parent), ffmpeg_bin=analysis_ffmpeg,
        ffmpeg_write_ok=write_ok, models_dir=str(LAB / "models"), timeout=120,
        env_extra={"REA_VIDEO_HOME": str(LAB / "preferences")})
    svc.analysis._config = lambda: config
    if LOCAL_VLM:
        config.env_extra.update(REA_VLM_BASE_URL=f"http://127.0.0.1:{provider.server_port}",
                                REA_VLM_API_KEY="local-verification", REA_VLM_MODEL="local-vlm",
                                REA_VLM_MEDIA="frames", REA_VLM_TIMEOUT="10")
        analysis_runner._MODULE_BOOTSTRAP = """import sys
def local_network_only(event, args):
    host = args[1][0] if event in ('socket.connect', 'socket.sendto') else (args[0] if args else '')
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.sendto') and host not in ('127.0.0.1', 'localhost'):
        raise OSError('Local verification: external network blocked')
sys.addaudithook(local_network_only)
""" + analysis_runner._MODULE_BOOTSTRAP
else:
    svc.analysis._config = lambda: analysis_runner.RunnerConfig(sys.executable, LAB)
    svc.analysis.capability = lambda: {"available": True, "ready": True, "models_prepared": True,
                                       "ffmpeg_write_ok": True, "vlm_configured": False,
                                       "reason": "本地受控分析响应", "source": "external"}


def analyze(config, video, mode, **kwargs):
    work = LAB / ("analysis-work-" + str(time.time_ns()))
    work.mkdir()
    shots = [_shot(1, 0, 2), _shot(2, 2, 4)]
    for shot in shots:
        shot["material"]["items"] = [{"kind": "product", "description": "桌面上的书本缓慢翻页"}]
        if VLM_PROMPTS:
            shot["material"]["items"] = []
            shot["vlm"] = {"description": "桌面上的书本缓慢翻页",
                           "replication": {"video_prompt": "桌面上的书本缓慢翻页，镜头缓慢推进"}}
        shot["aspects"]["camera"]["result"] = {"motion": "缓慢推进"}
        shot["assets"] = {}
    return SimpleNamespace(work_dir=work, breakdown=_breakdown(shots, duration=4),
                           elapsed=0.1, downloads=[], stdout_tail="local analysis fixture")


if not REAL_ANALYSIS:
    analysis_runner.run = analyze
agent_calls = []


class AgentGateway:
    def agent_status(self):
        return {"ready": True, "configured": True}

    def request(self, path, method="POST", body=None, **kwargs):
        assert path == "/api/ai/chat"
        state = json.loads(body["system"].split("当前会话真实状态：", 1)[1])
        agent_calls.append(state)
        feedback = state.get("tool_feedback", [])
        if AGENT_REFERENCE:
            from agent_reference_fixture import reference_decision
            reply = reference_decision(body["prompt"], feedback)
            return {"reply": json.dumps(reply, ensure_ascii=False)}
        if not feedback:
            reply = {"tool_calls": [{"tool": "assess_material_quality", "args": {}}]}
        elif len(feedback) == 1:
            items = state["tool_feedback"][0]["result"]["items"]
            chosen = min(items, key=lambda item: item["black_frame_ratio"])
            reply = {"tool_calls": [{"tool": "propose_plan", "args": {"mode": "shots",
                     "options": {"target_duration_seconds": 2, "width": 320, "height": 256, "fps": 15},
                     "shots": [{"asset_id": chosen["asset_id"], "source_start_seconds": 0, "source_end_seconds": 2}],
                     "rationale": "按本地画质检测选择非黑场素材"}}]}
        else:
            reply = {"reply": "已检查画质并生成方案。"}
        return {"reply": json.dumps(reply, ensure_ascii=False)}


svc.ctx.agent_sessions._intent_gateway = lambda: AgentGateway()
svc.start()
state = {"base": svc.base_url, "reference": str(reference), "materials": str(materials),
         "realAnalysis": REAL_ANALYSIS,
         "generateAllShots": ALL_SHOTS,
         "vlmPrompts": VLM_PROMPTS,
         "localVlm": LOCAL_VLM,
         "durationConstraints": DURATION_CONSTRAINTS,
         "resolutionConstraints": RESOLUTION_CONSTRAINTS,
         "agentResponseLoss": AGENT_RESPONSE_LOSS,
         "agentRestart": AGENT_RESTART,
         "manualPrompt": "彩色测试图案缓慢移动，保持原参考帧构图，连续镜头",
         "outputs": str(LAB / "outputs"), "browser": str(ROOT / "legacy/vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe")}
(LAB / "server.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
print(json.dumps(state, ensure_ascii=False), flush=True)
try:
    while not (LAB / "stop").exists():
        restart_request = LAB / "restart-request.json"
        if AGENT_RESTART and restart_request.exists():
            requested = json.loads(restart_request.read_text(encoding="utf-8"))
            old_port = svc.port
            previous = svc.db.query(
                "SELECT task_id, state FROM tasks ORDER BY created_at")
            svc.stop()
            agent_session_service.TASK_WATCH_INTERVAL_SECONDS = 0.02
            svc = JiuriService(data_dir=str(LAB / "data"), token="optimization-local-only")
            svc.ctx.legacy = Attached()
            svc.ctx.agent_sessions._intent_gateway = lambda: AgentGateway()
            svc.start(port=old_port)
            restart_request.unlink()
            (LAB / "restart-complete.json").write_text(json.dumps({
                "generation": requested["generation"], "port": old_port,
                "tasks_before": [dict(row) for row in previous],
                "tasks_after": [dict(row) for row in svc.db.query(
                    "SELECT task_id, state FROM tasks ORDER BY created_at")],
                "paid_calls": 0}, ensure_ascii=False, indent=2), encoding="utf-8")
        (LAB / "provider-hits.json").write_text(json.dumps(hits, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(0.5)
finally:
    svc.stop()
    legacy_server.should_exit = True
    ws.JM.pool.shutdown(wait=True)
    provider.shutdown()
    (LAB / "agent-model-contexts.json").write_text(json.dumps(agent_calls, ensure_ascii=False, indent=2), encoding="utf-8")
