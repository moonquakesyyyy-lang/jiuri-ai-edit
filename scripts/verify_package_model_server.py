"""本机受控模型协议服务，供隔离候选包执行真实 HTTP 与媒体流程。"""
import json
import hashlib
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ["JIURI_VERIFY_LAB"])
assert not LAB.exists(), "Use a new evidence directory"
LAB.mkdir(parents=True)
FIXTURES = ROOT / "docs/evidence/optimization-20261110/frozen-flow"
hits = []
polls = {}
visual_media = []
timed_out_followup = threading.Event()


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        if self.path == "/visual/chat/completions":
            content = body["messages"][0]["content"]
            prompt = next(item["text"] for item in content if item["type"] == "text")
            is_shot = "判断这个镜头" in prompt
            media = next((item["image_url"]["url"] for item in content if item["type"] == "image_url"), "")
            if is_shot and media not in visual_media:
                visual_media.append(media)
            hits.append({"path": self.path, "stage": "shot" if is_shot else "whole",
                         "media_count": sum(item["type"] == "image_url" for item in content)})
            if os.environ.get("JIURI_VERIFY_LOCAL_VLM_PARTIAL") == "1" and is_shot and visual_media.index(media) > 0:
                self.send_error(503, "Controlled unavailable shot")
                return
            result = ({"label_probs": {"ai_video": .95, "live_action": .05},
                       "description": "彩色测试图案缓慢移动，为本机协议验收描述",
                       "replication": {"video_prompt": "彩色测试图案缓慢移动，镜头保持构图"},
                       "evidence": ["本机受控视觉服务回复"]}
                      if is_shot else {"overall_production": "AI生成视频", "warnings": []})
            if is_shot and os.environ.get("JIURI_VERIFY_VLM_TEMPLATE_ECHO") == "1":
                result["description"] = "镜头内容：主体、动作、场景、景别、运镜、光线"
                result["replication"]["video_prompt"] = "复刻该镜头的中文视频提示词：写清动作过程和结束状态、运镜；只写想要的内容，不写否定句"
            return self.reply({"choices": [{"message": {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)}}]})
        if self.path == "/v1/chat/completions":
            response_format = body.get("response_format")
            if os.environ.get("JIURI_VERIFY_JSON_FORMAT") == "1":
                if response_format is not None and os.environ.get("JIURI_VERIFY_JSON_UNSUPPORTED") == "1":
                    hits.append({"path": self.path, "stage": "json_format_rejected", "response_format": response_format})
                    return self.reply({"error": {"message": "response_format json_object is not supported"}}, status=400)
                if os.environ.get("JIURI_VERIFY_JSON_UNSUPPORTED") == "1":
                    assert response_format is None
                elif os.environ.get("JIURI_VERIFY_JSON_SCHEMA") == "1":
                    assert response_format["type"] == "json_schema"
                    assert "assess_material_quality" in str(response_format["json_schema"]["schema"])
                else:
                    assert response_format == {"type": "json_object"}
            system = next(item["content"] for item in body["messages"] if item["role"] == "system")
            if "当前会话真实状态：" not in system:
                hits.append({"method": "POST", "path": self.path, "stage": "api_probe",
                             "model": body.get("model"), "response_format": response_format})
                return self.reply({"id": "local-api-probe", "object": "chat.completion",
                    "created": int(time.time()), "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {
                        "role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}})
            state = json.loads(system.split("当前会话真实状态：", 1)[1])
            feedback = state.get("tool_feedback", [])
            if (os.environ.get("JIURI_VERIFY_FOLLOWUP_TIMEOUT") == "1" and feedback
                    and not timed_out_followup.is_set()):
                timed_out_followup.set()
                hits.append({"path": self.path, "stage": "followup_timeout", "delay_seconds": 95})
                time.sleep(95)
                return
            if os.environ.get("JIURI_VERIFY_AGENT_BATCH") == "1":
                from agent_batch_fixture import batch_decision
                result = batch_decision(state)
            elif os.environ.get("JIURI_VERIFY_AGENT_JOURNEY") == "1":
                from agent_journey_fixture import journey_decision
                time.sleep(2)
                result = journey_decision(state, body["messages"])
            elif os.environ.get("JIURI_VERIFY_AGENT_REFERENCE") == "1":
                from agent_reference_fixture import reference_decision
                result = reference_decision(body["messages"][-1]["content"], feedback)
            elif not feedback:
                result = {"tool_calls": [{"tool": "assess_material_quality", "args": {}}]}
            elif len(feedback) == 1:
                items = feedback[0]["result"]["items"]
                chosen = min(items, key=lambda item: item["black_frame_ratio"])
                result = {"tool_calls": [{"tool": "propose_plan", "args": {
                    "mode": "shots", "options": {"target_duration_seconds": 2,
                    "width": 640, "height": 512, "fps": 15}, "shots": [{
                    "asset_id": chosen["asset_id"], "source_start_seconds": 0,
                    "source_end_seconds": 2}], "rationale": "按真实黑帧检测选择主体画面"}}]}
            else:
                result = {"reply": "已依据画质检测结果生成逐镜方案。"}
            hits.append({"method": "POST", "path": self.path,
                         "model": body.get("model"), "feedback_count": len(feedback),
                         "response_format": response_format})
            return self.reply({"id": "local-chat", "object": "chat.completion",
                               "created": int(time.time()), "model": body.get("model"),
                               "choices": [{"index": 0, "finish_reason": "stop", "message": {
                                   "role": "assistant", "content": json.dumps(result, ensure_ascii=False)}}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}})
        assert self.path == "/video_generation", self.path
        assert str(body.get("first_frame_image") or "").startswith("data:image/"), body.keys()
        tid = "package_local_" + str(len(polls) + 1)
        polls[tid] = 0
        hits.append({"method": "POST", "path": self.path, "task_id": tid,
                     "model": body.get("model"), "prompt": body.get("prompt"),
                     "first_frame_present": True,
                     "first_frame_sha256": hashlib.sha256(body["first_frame_image"].encode()).hexdigest(),
                     "duration": body.get("duration"), "resolution": body.get("resolution")})
        self.reply({"task_id": tid, "base_resp": {"status_code": 0}})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/v1/models":
            return self.reply({"data": [{"id": "package-local-chat"}]})
        hits.append({"method": "GET", "path": parsed.path})
        if parsed.path == "/query/video_generation":
            tid = urllib.parse.parse_qs(parsed.query)["task_id"][0]
            polls[tid] += 1
            self.reply({"status": "Processing" if polls[tid] == 1 else "Success", "file_id": tid})
        elif parsed.path == "/files/retrieve":
            tid = urllib.parse.parse_qs(parsed.query)["file_id"][0]
            self.reply({"file": {"download_url": f"http://127.0.0.1:{self.server.server_port}/media/{tid}.mp4"}})
        elif parsed.path.startswith("/media/"):
            clip = FIXTURES / ("second.mp4" if parsed.path.endswith("_2.mp4") else "materials/主体画面.mp4")
            data = clip.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_error(404)

    def reply(self, body, status=200):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
threading.Thread(target=provider.serve_forever, daemon=True).start()
(LAB / "server.json").write_text(json.dumps({"base": f"http://127.0.0.1:{provider.server_port}",
                                             "paidCalls": 0}), encoding="utf-8")
print("Local package model server ready", flush=True)
try:
    while not (LAB / "stop").exists():
        (LAB / "provider-hits.json").write_text(json.dumps(hits, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(0.25)
finally:
    provider.shutdown()
    (LAB / "provider-hits.json").write_text(json.dumps(hits, ensure_ascii=False, indent=2), encoding="utf-8")
