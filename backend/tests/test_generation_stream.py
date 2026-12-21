# -*- coding: utf-8 -*-
"""Phase 2 对话式直接生成流 + 插件执行引擎 + 发到画布端到端测试（全回环，零外网调用）。"""
from __future__ import annotations

import base64
import concurrent.futures
import http.server
import json
import os
import socketserver
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from jiuri.api import AppContext, create_app
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import DB_SCHEMA_VERSION, Database
from jiuri.plugin_executor import PluginJobExecutor
from jiuri.plugin_sandbox import PluginRegistry
from jiuri.server import JiuriService
from jiuri.tasks.manager import TaskManager

# 1x1 透明 PNG
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomFAKE_VIDEO_PAYLOAD_1234567890"


class _MockUpstreamServer:
    """本地回环模拟上游：同时兼容 OpenAI Images、New API Video 两段式异步、慢超时 submit。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.video_polls: dict[str, int] = {}
        self.slow_submit_hits = 0
        self.fail_next_image = False
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def _read_body(self) -> bytes:
                n = int(self.headers.get("Content-Length") or "0")
                return self.rfile.read(n) if n > 0 else b""

            def _send_json(self, code: int, obj: dict) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                raw = self._read_body()
                parent.requests.append({
                    "method": "POST",
                    "path": self.path,
                    "auth": self.headers.get("Authorization") or "",
                    "ctype": self.headers.get("Content-Type") or "",
                    "size": len(raw),
                })
                if self.path == "/v1/images/generations" or self.path == "/v1/images/edits":
                    if parent.fail_next_image:
                        parent.fail_next_image = False
                        self._send_json(400, {"error": {"code": "content_policy_violation", "message": "提示词触发安全审核"}})
                        return
                    self._send_json(200, {
                        "created": int(time.time()),
                        "data": [
                            {"b64_json": base64.b64encode(TINY_PNG).decode("ascii")},
                        ],
                    })
                    return

                if self.path == "/v1/videos":
                    vid = f"vid_{len(parent.video_polls) + 1}"
                    parent.video_polls[vid] = 0
                    self._send_json(200, {"id": vid, "status": "queued"})
                    return

                if self.path == "/v1/slow-timeout":
                    parent.slow_submit_hits += 1
                    # 故意阻塞超过客户端 5s 最小超时，触发 submit_unknown
                    time.sleep(6.2)
                    try:
                        self._send_json(200, {"id": "late"})
                    except OSError:
                        pass
                    return

                self._send_json(404, {"error": {"message": f"unknown path {self.path}"}})

            def do_GET(self) -> None:  # noqa: N802
                parent.requests.append({
                    "method": "GET",
                    "path": self.path,
                    "auth": self.headers.get("Authorization") or "",
                })
                if self.path.startswith("/v1/videos/") and self.path.endswith("/content"):
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(FAKE_MP4)))
                    self.end_headers()
                    self.wfile.write(FAKE_MP4)
                    return

                if self.path.startswith("/v1/videos/"):
                    vid = self.path.rsplit("/", 1)[-1]
                    count = parent.video_polls.get(vid, 0) + 1
                    parent.video_polls[vid] = count
                    if count == 1:
                        self._send_json(200, {"id": vid, "status": "in_progress", "progress": 55})
                    else:
                        self._send_json(200, {"id": vid, "status": "completed", "progress": 100})
                    return

                self._send_json(404, {"error": {"message": f"unknown GET {self.path}"}})

        class ReusableTCP(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._httpd = ReusableTCP(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class TestGenerationStream(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.upstream = _MockUpstreamServer()
        self.settings = Settings(self.root / "config.json")
        self.db = Database(self.root / "jiuri.db")
        self.assets = AssetStore(self.db, self.settings)
        self.manager = TaskManager(self.db, self.settings, self.assets)
        self.registry = PluginRegistry(self.root)
        self.ctx = AppContext(self.settings, self.db, self.assets, self.manager, session_token="tok-stream-test")
        self.ctx.plugin_registry = self.registry
        # 测试环境加速轮询节奏（不改核心逻辑）
        self.ctx.plugin_executor = PluginJobExecutor(self.db, self.registry, self.root, poll_time_scale=0.005)
        self.app = create_app(self.ctx)
        self.client = TestClient(self.app)
        self.headers = {"Authorization": "Bearer tok-stream-test"}

        # 预置一个测试渠道 + 图片模型 + 视频模型
        r = self.client.post("/api/v1/channel-hub/channels", headers=self.headers, json={
            "key": "mock-gw",
            "name": "回环模拟中转站",
            "base_url": self.upstream.base_url,
            "api_key": "sk-mock-secret-9999",
            "enabled": True,
        })
        self.assertEqual(r.status_code, 200, r.text)

        r = self.client.post("/api/v1/channel-hub/models", headers=self.headers, json={
            "key": "mock-img",
            "channel_key": "mock-gw",
            "upstream_model": "gpt-image-1",
            "label": "GPT Image 模拟",
            "vendor": "openai",
            "kind": "image",
            "protocol": {"plugin": "openai-image", "settings": {"pathPrefix": "/v1"}},
            "pricing": {"billing": "per_call", "currency": "CNY", "unit": 0.25, "tiers": []},
            "enabled": True,
        })
        self.assertEqual(r.status_code, 200, r.text)

        r = self.client.post("/api/v1/channel-hub/models", headers=self.headers, json={
            "key": "mock-vid",
            "channel_key": "mock-gw",
            "upstream_model": "sora-2-mock",
            "label": "NewAPI 视频模拟",
            "vendor": "new-api",
            "kind": "video",
            "protocol": {"plugin": "new-api-video", "settings": {"as": "dataUrl"}},
            "pricing": {"billing": "per_second", "currency": "CNY", "per_second": 0.5, "tiers": []},
            "enabled": True,
        })
        self.assertEqual(r.status_code, 200, r.text)

    def tearDown(self) -> None:
        self.ctx.plugin_executor.shutdown()
        self.registry.sandbox.close()
        self.manager.shutdown()
        self.db.close()
        self.upstream.close()
        self._tmp.cleanup()

    def _wait_record_terminal(self, conv_id: str, record_id: str, timeout: float = 12.0) -> dict:
        deadline = time.monotonic() + timeout
        last_rec = {}
        while time.monotonic() < deadline:
            r = self.client.get(f"/api/v1/generation-stream/conversations/{conv_id}/records", headers=self.headers)
            self.assertEqual(r.status_code, 200)
            for rec in r.json()["records"]:
                if rec["record_id"] == record_id:
                    last_rec = rec
                    if all(j["status"] in ("succeeded", "failed", "cancelled", "submit_unknown") for j in rec["jobs"]):
                        return rec
            time.sleep(0.08)
        self.fail(f"任务未在 {timeout}s 内收敛：{last_rec}")

    def test_01_db_schema_v25_and_sync_image_with_reference_and_idempotency(self) -> None:
        row = self.db.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")
        self.assertEqual(int(row["value"]), DB_SCHEMA_VERSION)
        self.assertGreaterEqual(DB_SCHEMA_VERSION, 25)

        # 上传参考图
        up = self.client.post(
            "/api/v1/generation-stream/references/upload",
            headers=self.headers,
            files={"file": ("ref_cat.png", TINY_PNG, "image/png")},
        )
        self.assertEqual(up.status_code, 200, up.text)
        ref = up.json()
        self.assertEqual(ref["media_type"], "image")
        self.assertTrue(ref["url"].startswith("/api/v1/generation-stream/media/"))

        # 带参考图并发 2 张生成（走 openai-image /v1/images/edits multipart）
        sub = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers={**self.headers, "Idempotency-Key": "idem-img-01"},
            json={
                "model_key": "mock-img",
                "prompt": "把这只猫变成赛博霓虹海报",
                "params": {"ratio": "1:1", "resolution": "1K"},
                "references": {"images": [ref["media_id"]]},
                "count": 2,
            },
        )
        self.assertEqual(sub.status_code, 202, sub.text)
        body = sub.json()
        conv_id = body["conversation"]["conversation_id"]
        rec_id = body["record"]["record_id"]
        self.assertAlmostEqual(body["record"]["estimated_cost"], 0.5, places=4)
        self.assertEqual(len(body["record"]["jobs"]), 2)

        # 幂等重放不新建记录
        replay = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers={**self.headers, "Idempotency-Key": "idem-img-01"},
            json={
                "model_key": "mock-img",
                "prompt": "把这只猫变成赛博霓虹海报",
                "params": {"ratio": "1:1", "resolution": "1K"},
                "references": {"images": [ref["media_id"]]},
                "count": 2,
            },
        )
        self.assertEqual(replay.status_code, 202)
        self.assertTrue(replay.json()["idempotent_replay"])
        self.assertEqual(replay.json()["conversation"]["conversation_id"], conv_id)
        self.assertEqual(replay.json()["record"]["record_id"], rec_id)

        done = self._wait_record_terminal(conv_id, rec_id)
        for j in done["jobs"]:
            self.assertEqual(j["status"], "succeeded", j)
            self.assertEqual(len(j["outputs"]), 1)
            out_url = j["outputs"][0]["url"]
            # 免 Authorization 仅靠签名 URL 访问图片（<img> 标签同款方式）
            img_resp = self.client.get(out_url)
            self.assertEqual(img_resp.status_code, 200)
            self.assertEqual(img_resp.content, TINY_PNG)

        # 验证回环真的收到了 multipart 编辑请求并带 Bearer
        edit_reqs = [x for x in self.upstream.requests if x["path"] == "/v1/images/edits"]
        self.assertEqual(len(edit_reqs), 2)
        self.assertTrue(all("multipart/form-data" in x["ctype"] for x in edit_reqs))
        self.assertTrue(all(x["auth"] == "Bearer sk-mock-secret-9999" for x in edit_reqs))

    def test_01b_new_conversation_idempotency_is_atomic_for_replays_and_conflicts(self) -> None:
        payload = {"model_key": "mock-img", "prompt": "原子幂等请求", "count": 1}
        first = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers={**self.headers, "Idempotency-Key": "idem-new-sequential"},
            json=payload,
        )
        self.assertEqual(first.status_code, 202, first.text)
        first_body = first.json()

        replay = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers={**self.headers, "Idempotency-Key": "idem-new-sequential"},
            json=payload,
        )
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertTrue(replay.json()["idempotent_replay"])
        self.assertEqual(replay.json()["conversation"]["conversation_id"], first_body["conversation"]["conversation_id"])
        self.assertEqual(replay.json()["record"]["record_id"], first_body["record"]["record_id"])

        conflict = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers={**self.headers, "Idempotency-Key": "idem-new-sequential"},
            json={**payload, "prompt": "相同键但不同请求"},
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)

        concurrent_payload = {"model_key": "mock-img", "prompt": "并发幂等请求", "count": 1}
        def send_concurrent():
            return self.client.post(
                "/api/v1/generation-stream/conversations/new/records",
                headers={**self.headers, "Idempotency-Key": "idem-new-concurrent"},
                json=concurrent_payload,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _idx: send_concurrent(), range(2)))
        self.assertTrue(all(response.status_code == 202 for response in responses), [r.text for r in responses])
        bodies = [response.json() for response in responses]
        self.assertTrue(sum(not body["idempotent_replay"] for body in bodies) == 1, bodies)
        self.assertEqual(len({body["conversation"]["conversation_id"] for body in bodies}), 1)
        self.assertEqual(len({body["record"]["record_id"] for body in bodies}), 1)

        conv_ids = {
            first_body["conversation"]["conversation_id"],
            bodies[0]["conversation"]["conversation_id"],
        }
        for body in (first_body, bodies[0]):
            self._wait_record_terminal(body["conversation"]["conversation_id"], body["record"]["record_id"])
        conv_rows = self.db.query("SELECT conversation_id FROM generation_conversations WHERE deleted_at='' ORDER BY conversation_id")
        self.assertEqual(len(conv_rows), 2)
        self.assertEqual({row["conversation_id"] for row in conv_rows}, conv_ids)
        records = self.db.query("SELECT record_id FROM generation_records WHERE deleted_at='' ORDER BY record_id")
        self.assertEqual(len(records), 2)
        image_submits = [r for r in self.upstream.requests if r["method"] == "POST" and r["path"] == "/v1/images/generations"]
        self.assertEqual(len(image_submits), 2)

    def test_02_async_two_stage_video_polling_and_range_stream(self) -> None:
        sub = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers=self.headers,
            json={
                "model_key": "mock-vid",
                "prompt": "清晨雨后的江南古巷慢镜推进",
                "params": {"ratio": "16:9", "resolution": "1080P", "duration": 6, "audio": True},
                "count": 1,
            },
        )
        self.assertEqual(sub.status_code, 202, sub.text)
        conv_id = sub.json()["conversation"]["conversation_id"]
        rec_id = sub.json()["record"]["record_id"]
        # 6 秒 × 0.5 元/秒 = 3.0 元
        self.assertAlmostEqual(sub.json()["record"]["estimated_cost"], 3.0, places=4)

        done = self._wait_record_terminal(conv_id, rec_id)
        job = done["jobs"][0]
        self.assertEqual(job["status"], "succeeded", job)
        self.assertEqual(job["progress"], 100)
        self.assertEqual(len(job["outputs"]), 1)
        out = job["outputs"][0]
        self.assertEqual(out["kind"], "video")

        # 校验视频 Range 206 seek 流
        rng = self.client.get(out["url"], headers={"Range": "bytes=0-15"})
        self.assertEqual(rng.status_code, 206)
        self.assertEqual(rng.content, FAKE_MP4[:16])

    def test_03_error_classification_retry_and_send_to_canvas(self) -> None:
        self.upstream.fail_next_image = True
        sub = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers=self.headers,
            json={"model_key": "mock-img", "prompt": "测试审核拦截后单格重试", "count": 1},
        )
        self.assertEqual(sub.status_code, 202)
        conv_id = sub.json()["conversation"]["conversation_id"]
        rec_id = sub.json()["record"]["record_id"]
        failed_rec = self._wait_record_terminal(conv_id, rec_id)
        failed_job = failed_rec["jobs"][0]
        self.assertEqual(failed_job["status"], "failed")
        self.assertEqual(failed_job["error_class"], "moderation")
        self.assertIn("安全审核", failed_job["error_message"])

        # 单格重试追加新记录，原记录保留
        retried = self.client.post(f"/api/v1/generation-stream/jobs/{failed_job['job_id']}/retry", headers=self.headers)
        self.assertEqual(retried.status_code, 202)
        retry_rec_id = retried.json()["record"]["record_id"]
        self.assertNotEqual(retry_rec_id, rec_id)
        ok_rec = self._wait_record_terminal(conv_id, retry_rec_id)
        ok_job = ok_rec["jobs"][0]
        self.assertEqual(ok_job["status"], "succeeded")
        media_id = ok_job["outputs"][0]["media_id"]

        # 1) 发到新建画布
        sent_new = self.client.post("/api/v1/generation-stream/send-to-canvas", headers=self.headers, json={
            "target_mode": "new",
            "title": "直出海报转画布",
            "items": [{
                "media_id": media_id,
                "kind": "image",
                "prompt": "测试审核拦截后单格重试",
                "model_label": "GPT Image 模拟",
            }],
        })
        self.assertEqual(sent_new.status_code, 200, sent_new.text)
        sn = sent_new.json()
        self.assertEqual(sn["revision"], 1)
        self.assertEqual(len(sn["node_ids"]), 1)

        # 2) 追加到已有画布
        targets = self.client.get("/api/v1/generation-stream/canvas-targets", headers=self.headers)
        self.assertEqual(targets.status_code, 200)
        self.assertTrue(any(t["session_id"] == sn["session_id"] for t in targets.json()["targets"]))

        sent_ex = self.client.post("/api/v1/generation-stream/send-to-canvas", headers=self.headers, json={
            "target_mode": "existing",
            "session_id": sn["session_id"],
            "canvas_id": sn["canvas_id"],
            "items": [{
                "media_id": media_id,
                "kind": "image",
                "prompt": "第二张追加节点",
                "model_label": "GPT Image 模拟",
            }],
        })
        self.assertEqual(sent_ex.status_code, 200, sent_ex.text)
        se = sent_ex.json()
        self.assertEqual(se["revision"], 2)

        # 验证画布文档里已有 2 个节点且新节点落在原节点右侧
        doc = self.client.get(
            f"/api/v1/projects/{sn['session_id']}/canvases/{sn['canvas_id']}",
            params={"project_id": sn["session_id"]},
            headers=self.headers,
        ).json()
        self.assertEqual(len(doc["nodes"]), 2)
        self.assertGreater(doc["nodes"][1]["position"]["x"], doc["nodes"][0]["position"]["x"])
        self.assertEqual(doc["nodes"][1]["data"]["media"]["media_id"], media_id)

        # 对话重命名 + 软删除
        rn = self.client.patch(
            f"/api/v1/generation-stream/conversations/{conv_id}",
            headers=self.headers,
            json={"title": "我的海报实验"},
        )
        self.assertEqual(rn.status_code, 200)
        self.assertEqual(rn.json()["title"], "我的海报实验")

        dl = self.client.delete(f"/api/v1/generation-stream/conversations/{conv_id}", headers=self.headers)
        self.assertEqual(dl.status_code, 200)
        convs = self.client.get("/api/v1/generation-stream/conversations", headers=self.headers).json()["conversations"]
        self.assertFalse(any(c["conversation_id"] == conv_id for c in convs))

    def test_04_submit_timeout_marks_submit_unknown_without_retry(self) -> None:
        # 上传一个 timeout=5 的自定义同步插件，指向 /v1/slow-timeout（服务端睡 6.2s）
        plugin_code = """
module.exports = {
  meta: {
    apiVersion: 1,
    key: "slow-submit-test",
    name: "慢提交测试插件",
    version: "1.0.0",
    auth: { type: "bearer" },
    endpoints: { text: { mode: "sync", method: "POST", path: "/v1/slow-timeout" } }
  },
  buildSubmitRequest: function(ctx) {
    return { method: "POST", path: "/v1/slow-timeout", json: { prompt: ctx.input.prompt }, timeout: 5 };
  },
  parseSubmitResponse: function(ctx, resp) {
    return { immediate: { status: "succeeded", outputs: [{ type: "text", text: "ok" }] } };
  }
};
"""
        up = self.client.post("/api/v1/channel-hub/plugins", headers=self.headers, json={"code": plugin_code})
        self.assertEqual(up.status_code, 200, up.text)

        m = self.client.post("/api/v1/channel-hub/models", headers=self.headers, json={
            "key": "mock-slow",
            "channel_key": "mock-gw",
            "upstream_model": "slow-1",
            "label": "慢提交测试模型",
            "kind": "text",
            "protocol": {"plugin": "slow-submit-test", "settings": {}},
            "enabled": True,
        })
        self.assertEqual(m.status_code, 200, m.text)

        sub = self.client.post(
            "/api/v1/generation-stream/conversations/new/records",
            headers=self.headers,
            json={"model_key": "mock-slow", "prompt": "触发提交读超时", "count": 1},
        )
        self.assertEqual(sub.status_code, 202)
        conv_id = sub.json()["conversation"]["conversation_id"]
        rec_id = sub.json()["record"]["record_id"]
        done = self._wait_record_terminal(conv_id, rec_id, timeout=12.0)
        job = done["jobs"][0]
        self.assertEqual(job["status"], "submit_unknown", job)
        self.assertIn("避免重复扣费", job["error_message"])
        # 绝不自动重发，命中次数严格为 1
        self.assertEqual(self.upstream.slow_submit_hits, 1)

    def test_04b_service_restart_recovers_queued_and_submitted_without_resubmitting_unknown(self) -> None:
        data_dir = self.root / "restart-service-data"
        old_data_dir = os.environ.get("JIURI_DATA_DIR")
        service = None
        plugin_code = """
module.exports = {
  meta: {
    apiVersion: 1, key: "recovery-video-test", name: "重启恢复测试插件", version: "1.0.0",
    kind: "video", auth: { type: "bearer" },
    endpoints: { video: { mode: "async", method: "POST", path: "/v1/videos" } },
    poll: { firstDelay: 0.01, interval: 0.01, maxInterval: 0.02, timeout: 20 }
  },
  buildSubmitRequest: function(ctx) {
    return { method: "POST", path: "/v1/videos", json: { prompt: ctx.input.prompt } };
  },
  parseSubmitResponse: function(ctx, resp) {
    return { providerTaskId: String(resp.body.id) };
  },
  buildQueryRequest: function(ctx) {
    var id = encodeURIComponent(ctx.task.providerTaskId);
    if (ctx.task.state && ctx.task.state.ready) {
      return { method: "GET", path: "/v1/videos/" + id + "/content", responseType: "binary" };
    }
    return { method: "GET", path: "/v1/videos/" + id };
  },
  parseQueryResponse: function(ctx, resp) {
    if (resp.asset && resp.asset.id) {
      return { status: "succeeded", progress: 100, outputs: [{ type: "asset" }] };
    }
    if (resp.body.status === "completed") {
      return { status: "running", progress: 99, state: { ready: true } };
    }
    return { status: "running", progress: 50 };
  }
};
"""
        try:
            self.upstream.video_polls["remote-already-submitted"] = 1
            settings = Settings(data_dir / "config.json")
            db = Database(data_dir / "tasks.db")
            registry = PluginRegistry(data_dir)
            uploaded = registry.upload(plugin_code)
            self.assertTrue(uploaded.get("ok"), uploaded)
            registry.sandbox.close()
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            settings.update({"channel_hub": {
                "schema_version": 1,
                "channels": [{
                    "key": "recovery-gateway", "name": "重启恢复回环", "base_url": self.upstream.base_url,
                    "api_key": "recovery-secret", "secret_key": "", "key_in_engine": False,
                    "secret_key_in_engine": False, "headers": {},
                    "rate_limit": {"rps": None, "max_concurrency": None, "max_running": None},
                    "enabled": True, "sort": 10,
                }],
                "models": [{
                    "key": "recovery-model", "channel_key": "recovery-gateway",
                    "upstream_model": "video-recovery", "label": "重启恢复视频模型",
                    "vendor": "test", "kind": "video", "protocol": {
                        "plugin": uploaded["key"], "version": uploaded["version"], "settings": {},
                    }, "capabilities": {"ops": ["t2v"]},
                    "pricing": {"billing": "per_call", "currency": "CNY", "unit": 1, "tiers": []},
                    "enabled": True, "sort": 10,
                }],
                "assignments": {},
            }})

            with db.transaction() as tx:
                tx.execute(
                    "INSERT INTO generation_conversations(conversation_id,title,record_count,last_record_at,created_at,updated_at,deleted_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    ("recovery-conversation", "重启恢复", 3, stamp, stamp, stamp, ""),
                )
                job_seed = [
                    ("job-recovery-queued", "record-recovery-queued", "queued", "queued", "", "", ""),
                    ("job-recovery-submitted", "record-recovery-submitted", "running", "submitted", "remote-already-submitted", "remote-already-submitted", ""),
                    ("job-recovery-unknown", "record-recovery-unknown", "running", "submitting", "", "", ""),
                ]
                for index, (job_id, record_id, status, phase, remote_id, provider_id, plugin_state) in enumerate(job_seed):
                    tx.execute(
                        "INSERT INTO generation_records(record_id,conversation_id,kind,channel_key,model_key,model_label,vendor,prompt,input_json,count,idempotency_key,estimated_cost,currency,created_at,deleted_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (record_id, "recovery-conversation", "video", "recovery-gateway", "recovery-model",
                         "重启恢复视频模型", "test", f"恢复任务 {index}",
                         json.dumps({"prompt": f"恢复任务 {index}", "_ui_params": {}}, ensure_ascii=False),
                         1, "", 1.0, "CNY", stamp, ""),
                    )
                    tx.execute(
                        "INSERT INTO generation_plugin_jobs(job_id,record_id,slot_index,channel_key,model_key,plugin_key,plugin_version,kind,status,progress,provider_task_id,remote_task_id,submit_phase,plugin_state_json,outputs_json,error_class,error_message,started_at,updated_at,submitted_at,finished_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (job_id, record_id, 0, "recovery-gateway", "recovery-model", uploaded["key"],
                         uploaded["version"], "video", status, 10 if status == "running" else 0,
                         provider_id, remote_id, phase, plugin_state, "[]", "", "", stamp, stamp,
                         stamp if phase == "submitted" else "", ""),
                    )
            db.close()

            service = JiuriService(data_dir=str(data_dir), token="tok-recovery-test", start_worker=False)
            service.start()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                states = {
                    row["job_id"]: (row["status"], row["submit_phase"])
                    for row in service.db.query(
                        "SELECT job_id,status,submit_phase FROM generation_plugin_jobs ORDER BY job_id"
                    )
                }
                if all(states.get(job_id, ("", ""))[0] == "succeeded" for job_id in (
                    "job-recovery-queued", "job-recovery-submitted"
                )):
                    break
                time.sleep(0.05)
            self.assertEqual(states["job-recovery-queued"][0], "succeeded", states)
            self.assertEqual(states["job-recovery-queued"][1], "done", states)
            self.assertEqual(states["job-recovery-submitted"][0], "succeeded", states)
            self.assertEqual(states["job-recovery-submitted"][1], "done", states)
            self.assertEqual(states["job-recovery-unknown"], ("submit_unknown", "submit_unknown"), states)

            submits = [r for r in self.upstream.requests if r["method"] == "POST" and r["path"] == "/v1/videos"]
            self.assertEqual(len(submits), 1, submits)
            self.assertTrue(any(r["path"] == "/v1/videos/remote-already-submitted" for r in self.upstream.requests))
            self.assertFalse(any(r["path"].endswith("/remote-already-submitted") and r["method"] == "POST"
                                 for r in self.upstream.requests))
        finally:
            try:
                if service is not None:
                    service.stop()
            finally:
                if old_data_dir is None:
                    os.environ.pop("JIURI_DATA_DIR", None)
                else:
                    os.environ["JIURI_DATA_DIR"] = old_data_dir

    def test_05_multi_result_merge_character_node_and_ffmpeg_capture_frame(self) -> None:
        import subprocess
        from jiuri.engine.ffmpeg import find_tools

        # 1) 多结果同节点归并发送到新建画布
        up1 = self.client.post(
            "/api/v1/generation-stream/references/upload",
            headers=self.headers,
            files={"file": ("v1.png", TINY_PNG, "image/png")},
        ).json()
        up2 = self.client.post(
            "/api/v1/generation-stream/references/upload",
            headers=self.headers,
            files={"file": ("v2.png", TINY_PNG, "image/png")},
        ).json()
        merged = self.client.post("/api/v1/generation-stream/send-to-canvas", headers=self.headers, json={
            "target_mode": "new",
            "title": "多结果归并测试",
            "merge_into_single_node": True,
            "items": [
                {"media_id": up1["media_id"], "kind": "image", "prompt": "第一版", "model_label": "GPT Image"},
                {"media_id": up2["media_id"], "kind": "image", "prompt": "第二版", "model_label": "GPT Image"},
            ],
        })
        self.assertEqual(merged.status_code, 200, merged.text)
        mbody = merged.json()
        self.assertEqual(len(mbody["node_ids"]), 1)

        doc = self.client.get(
            f"/api/v1/projects/{mbody['session_id']}/canvases/{mbody['canvas_id']}",
            params={"project_id": mbody["session_id"]},
            headers=self.headers,
        ).json()
        self.assertEqual(len(doc["nodes"]), 1)
        self.assertEqual(len(doc["nodes"][0]["data"]["results"]), 2)
        self.assertEqual(doc["nodes"][0]["data"]["active_result_index"], 0)

        # 2) 验证画布允许保存 character 角色卡节点与 storyboard_sheet
        doc["nodes"].append({
            "id": "char-protagonist",
            "type": "character",
            "position": {"x": 500, "y": 100},
            "data": {
                "title": "林晓",
                "description": "短发风衣女记者",
                "revision": 1,
                "status": "ready",
                "refs": [up1["media_id"]],
                "character": {"name": "林晓", "role": "主角", "appearance": "齐耳短发、琥珀瞳"},
            },
        })
        saved = self.client.put(
            f"/api/v1/projects/{mbody['session_id']}/canvases/{mbody['canvas_id']}",
            headers=self.headers,
            json={
                "project_id": mbody["session_id"],
                "owner_scope": "single-user-local",
                "expected_revision": doc["revision"],
                "document": doc,
            },
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["revision"], 2)

        # 3) 若本机有可用 ffmpeg，现场合成 1 秒 MP4 真实跑 inspect + capture-frame（截尾帧续镜）
        import shutil
        ffmpeg_cand, _ = find_tools(None)
        ffmpeg_exe = None
        for cand in [ffmpeg_cand, shutil.which("ffmpeg")]:
            if not cand:
                continue
            try:
                if subprocess.run([cand, "-version"], capture_output=True, timeout=6).returncode == 0:
                    ffmpeg_exe = cand
                    break
            except Exception:
                continue
        if ffmpeg_exe:
            mp4_path = self.root / "synth_test.mp4"
            subprocess.run(
                [ffmpeg_exe, "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x120:d=1",
                 "-pix_fmt", "yuv420p", str(mp4_path)],
                check=True,
                capture_output=True,
                timeout=20,
            )
            vid_up = self.client.post(
                "/api/v1/generation-stream/references/upload",
                headers=self.headers,
                files={"file": ("clip.mp4", mp4_path.read_bytes(), "video/mp4")},
            )
            self.assertEqual(vid_up.status_code, 200, vid_up.text)
            vid_id = vid_up.json()["media_id"]

            insp = self.client.get(f"/api/v1/generation-stream/media/{vid_id}/inspect", headers=self.headers)
            self.assertEqual(insp.status_code, 200, insp.text)
            self.assertEqual(insp.json()["width"], 160)
            self.assertEqual(insp.json()["height"], 120)
            self.assertGreater(insp.json()["duration"], 0.5)

            cap = self.client.post(
                f"/api/v1/generation-stream/media/{vid_id}/capture-frame",
                headers=self.headers,
                json={"position": "last"},
            )
            self.assertEqual(cap.status_code, 200, cap.text)
            frame = cap.json()
            self.assertEqual(frame["media_type"], "image")
            self.assertEqual(frame["width"], 160)
            # 通过签名 URL 拉取尾帧 PNG 验证文件头
            png_resp = self.client.get(frame["url"])
            self.assertEqual(png_resp.status_code, 200)
            self.assertTrue(png_resp.content.startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
