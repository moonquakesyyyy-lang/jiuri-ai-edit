# -*- coding: utf-8 -*-
"""Phase 1 核心单测：JS 协议插件沙箱 + 渠道/模型双层解耦 + 无感迁移 + REST API。"""
from __future__ import annotations

import http.server
import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from jiuri import channel_hub
from jiuri.api import AppContext, create_app
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.plugin_sandbox import PluginRegistry, probe_plugin_model, validate_and_materialize_request
from jiuri.tasks.manager import TaskManager


class _FakeUpstreamHandler(http.server.BaseHTTPRequestHandler):
    seen_requests: list[dict] = []

    def log_message(self, format, *args):  # noqa: A002
        return

    def do_GET(self):
        self.seen_requests.append({
            "method": "GET",
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "ua": self.headers.get("User-Agent"),
            "custom": self.headers.get("X-Custom-Header"),
        })
        if self.path == "/v1/models":
            body = json.dumps({"data": [{"id": "gpt-4o"}, {"id": "sd2.5-c1"}, {"id": "seed-audio-1.0"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length).decode("utf-8", "replace")
        self.seen_requests.append({
            "method": "POST",
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "x_api_key": self.headers.get("x-api-key"),
            "custom": self.headers.get("X-Custom-Header"),
            "body": raw,
        })
        if self.path == "/v1/chat/completions":
            body = json.dumps({
                "id": "chatcmpl-1",
                "choices": [{"message": {"content": "OK"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


class ChannelHubAndSandboxTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = Settings(self.root / "config.json")
        self.registry = PluginRegistry(self.root)

    def tearDown(self):
        self.registry.sandbox.close()
        self._tmp.cleanup()

    def test_builtin_plugins_loaded_and_sandbox_isolated(self):
        plugins = self.registry.list_public()
        keys = {p["key"] for p in plugins}
        self.assertGreaterEqual(len(plugins), 25)
        for required in ("openai", "new-api-video", "doubao-video", "doubao-audio", "kling", "crun-video", "crun-tts"):
            self.assertIn(required, keys)

        # 沙箱禁止访问 require / process / eval，且死循环会在 200ms 内熔断
        bad_require = "module.exports = { meta: { apiVersion: 1, key: 'x', name: 'x', auth: { type: 'none' }, endpoints: { text: { mode: 'sync' } } }, buildSubmitRequest: function(){ return require('fs'); }, parseSubmitResponse: function(){ return {}; } };"
        inv = self.registry.sandbox.invoke(bad_require, "buildSubmitRequest", [{}])
        self.assertFalse(inv["ok"])

        bad_loop = "module.exports = { meta: { apiVersion: 1, key: 'x', name: 'x', auth: { type: 'none' }, endpoints: { text: { mode: 'sync' } } }, buildSubmitRequest: function(){ while(true){} }, parseSubmitResponse: function(){ return {}; } };"
        inv_loop = self.registry.sandbox.invoke(bad_loop, "buildSubmitRequest", [{}])
        self.assertFalse(inv_loop["ok"])
        self.assertIn("timed out", inv_loop["error"].lower())

        # 验证非同源 URL 不注入 API Key
        req_same, trace_same = validate_and_materialize_request(
            {"method": "POST", "path": "/v1/videos", "json": {"img": {"__fileRef": "input:images.0", "as": "url"}}},
            base_url="https://api.example.com",
            plugin_auth={"type": "bearer"},
            api_key="sk-top-secret-9999",
            secret_key="",
            channel_headers={"User-Agent": "CustomUA/1.0"},
        )
        self.assertEqual(req_same["headers"]["Authorization"], "Bearer sk-top-secret-9999")
        self.assertEqual(req_same["headers"]["User-Agent"], "CustomUA/1.0")
        self.assertEqual(trace_same[0]["headers"]["Authorization"], "***")

        req_cross, trace_cross = validate_and_materialize_request(
            {"method": "GET", "url": "https://cdn.other.example/file.mp4"},
            base_url="https://api.example.com",
            plugin_auth={"type": "bearer"},
            api_key="sk-top-secret-9999",
            secret_key="",
            channel_headers={"X-Should-Not-Leak": "1"},
        )
        self.assertNotIn("Authorization", req_cross["headers"])
        self.assertNotIn("X-Should-Not-Leak", req_cross["headers"])
        self.assertIn("未注入 Key", trace_cross[0]["auth_note"])

    def test_upload_custom_plugin_and_semver_auto_increment(self):
        code_v1 = """
        module.exports = {
          meta: {
            apiVersion: 1,
            key: "my-custom-relay",
            name: "私有中转视频",
            vendor: "custom",
            auth: { type: "header", name: "X-Relay-Key" },
            endpoints: { video: { mode: "sync", method: "POST", path: "/relay/gen" } }
          },
          buildSubmitRequest: function(ctx) {
            utils.log("building for " + ctx.model.upstreamModel);
            return { method: "POST", path: "/relay/gen", json: { model: ctx.model.upstreamModel, prompt: ctx.input.prompt } };
          },
          parseSubmitResponse: function(ctx, resp) {
            return { immediate: { status: "succeeded", outputs: [{ type: "url", url: "https://example.com/a.mp4" }] } };
          }
        };
        """
        r1 = self.registry.upload(code_v1)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["version"], "1.0.0")

        # 相同代码拒绝重复上传
        r_dup = self.registry.upload(code_v1)
        self.assertFalse(r_dup["ok"])

        # 修改后未写 version 自动 patch+1 -> 1.0.1
        code_v2 = code_v1.replace("私有中转视频", "私有中转视频 v2")
        r2 = self.registry.upload(code_v2)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["version"], "1.0.1")

        # 自定义插件干跑生效
        probe = probe_plugin_model(
            self.registry,
            plugin_key="my-custom-relay",
            plugin_version="1.0.1",
            channel={"base_url": "https://relay.demo", "api_key": "rk-secret-123"},
            model={"key": "m1", "kind": "video", "upstream_model": "demo-v1"},
            dry_run=True,
        )
        self.assertTrue(probe["ok"])
        self.assertEqual(probe["trace"][0]["url"], "https://relay.demo/relay/gen")
        self.assertEqual(probe["trace"][0]["headers"]["X-Relay-Key"], "***")
        self.assertIn("building for demo-v1", probe["logs"])

    def test_seamless_migration_from_legacy_model_hub(self):
        self.settings.update({
            "model_hub": {
                "providers": [
                    {
                        "id": "my-crun",
                        "name": "老 Crun 渠道",
                        "base_url": "https://api.crun.ai",
                        "protocol": "crun",
                        "api_key": "ck-old-12345678",
                        "api_key2": "sk-old-87654321",
                        "models": [{"id": "bytedance/seedance2-5-t2v", "kinds": ["video_t2v"], "protocol": "crun"}],
                    }
                ],
                "assignments": {
                    "video_t2v": {"provider": "my-crun", "model": "bytedance/seedance2-5-t2v"},
                },
            }
        })
        hub = channel_hub.load_channel_hub(self.settings, self.registry)
        self.assertEqual(len(hub["channels"]), 1)
        self.assertEqual(hub["channels"][0]["api_key"], "ck-old-12345678")
        self.assertEqual(hub["channels"][0]["secret_key"], "sk-old-87654321")
        self.assertEqual(len(hub["models"]), 1)
        self.assertEqual(hub["models"][0]["protocol"]["plugin"], "crun-video")
        # 通用 /settings public() 绝不泄漏 channel_hub 密钥
        self.assertNotIn("channel_hub", self.settings.public())

    def test_rest_api_channel_pull_import_enable_and_real_probe(self):
        _FakeUpstreamHandler.seen_requests = []
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeUpstreamHandler)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            db = Database(self.root / "jiuri.db")
            assets = AssetStore(db, self.root / "thumbs")
            manager = TaskManager(db, self.settings, assets)
            ctx = AppContext(self.settings, db, assets, manager, session_token="tok", allow_no_auth=True)
            ctx.plugin_registry = self.registry
            app = create_app(ctx)
            client = TestClient(app)

            # 1. 创建渠道（带自定义请求头、限流、双密钥）
            res = client.post("/api/v1/channel-hub/channels", json={
                "name": "本地测试网关",
                "base_url": f"http://127.0.0.1:{port}",
                "api_key": "sk-live-secret-9999",
                "secret_key": "sec-aksk-8888",
                "headers": {"User-Agent": "JiuriTestUA/1.0", "X-Custom-Header": "hello"},
                "rate_limit": {"rps": 5, "max_concurrency": 3, "max_running": 2},
                "enabled": True,
            })
            self.assertEqual(res.status_code, 200, res.text)
            ckey = res.json()["saved_channel"]
            ch_view = next(c for c in res.json()["channels"] if c["key"] == ckey)
            self.assertTrue(ch_view["api_key_set"])
            self.assertTrue(ch_view["secret_key_set"])
            self.assertNotIn("sk-live-secret-9999", json.dumps(res.json()))
            self.assertEqual(ch_view["rate_limit"]["rps"], 5)

            # 2. 拉取上游 /v1/models 并批量导入为待配置
            pull = client.post(f"/api/v1/channel-hub/channels/{ckey}/pull-models")
            self.assertEqual(pull.status_code, 200)
            self.assertTrue(pull.json()["ok"])
            self.assertEqual([m["id"] for m in pull.json()["models"]], ["gpt-4o", "sd2.5-c1", "seed-audio-1.0"])
            self.assertEqual(_FakeUpstreamHandler.seen_requests[-1]["ua"], "JiuriTestUA/1.0")
            self.assertEqual(_FakeUpstreamHandler.seen_requests[-1]["custom"], "hello")

            imp = client.post(f"/api/v1/channel-hub/channels/{ckey}/models/import", json={"ids": ["gpt-4o", "sd2.5-c1"]})
            self.assertEqual(imp.status_code, 200)
            self.assertEqual(len(imp.json()["created"]), 2)
            gpt_key = next(item["key"] for item in imp.json()["created"] if item["upstream_model"] == "gpt-4o")

            # 3. 给 gpt-4o 绑定 openai 协议并上线，再真实发一次测试模型
            upd = client.put(f"/api/v1/channel-hub/models/{gpt_key}", json={
                "label": "GPT-4o 主力",
                "upstream_model": "gpt-4o",
                "vendor": "openai",
                "kind": "text",
                "protocol": {"plugin": "openai", "version": "", "settings": {"api": "chat_completions"}},
                "enabled": True,
            })
            self.assertEqual(upd.status_code, 200, upd.text)

            probe = client.post("/api/v1/channel-hub/models/test-draft", json={
                "channel_key": ckey,
                "upstream_model": "gpt-4o",
                "kind": "text",
                "protocol": {"plugin": "openai", "version": "", "settings": {"api": "chat_completions"}},
                "dry_run": False,
            })
            self.assertEqual(probe.status_code, 200, probe.text)
            self.assertTrue(probe.json()["ok"], probe.json())
            self.assertEqual(probe.json()["status"], 200)
            self.assertEqual(_FakeUpstreamHandler.seen_requests[-1]["custom"], "hello")
        finally:
            try:
                manager.shutdown()
            except Exception:
                pass
            try:
                db.close()
            except Exception:
                pass
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
