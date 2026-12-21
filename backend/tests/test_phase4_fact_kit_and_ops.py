# -*- coding: utf-8 -*-
"""Phase 4 后端单测：爆款复刻 stepkit 事实锚点闸 + VideoFormatter + LocalOps 成本账本与 11 类失败分类。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from jiuri.api import AppContext, create_app
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import DB_SCHEMA_VERSION, Database
from jiuri.local_ops_api import create_local_ops_router
from jiuri.local_ops_service import AGENT_FAILURE_TAXONOMY
from jiuri.plugin_sandbox import PluginRegistry
from jiuri.tasks.manager import TaskManager


class TestPhase4FactKitAndOps(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = Settings(self.root / "config.json")
        self.db = Database(self.root / "jiuri.db")
        self.assets = AssetStore(self.db, self.settings)
        self.manager = TaskManager(self.db, self.settings, self.assets)
        self.registry = PluginRegistry(self.root)
        self.ctx = AppContext(self.settings, self.db, self.assets, self.manager, session_token="tok-p4")
        self.ctx.plugin_registry = self.registry
        self.app = create_app(self.ctx)
        route_count = len(self.app.router.routes)
        fallback_index = next(
            (idx for idx, r in enumerate(self.app.router.routes) if getattr(r, "path", None) == "/{path:path}"),
            route_count,
        )
        self.app.include_router(create_local_ops_router(self.ctx))
        ops_routes = self.app.router.routes[route_count:]
        del self.app.router.routes[route_count:]
        self.app.router.routes[fallback_index:fallback_index] = ops_routes
        self.client = TestClient(self.app)
        self.headers = {"Authorization": "Bearer tok-p4"}

    def tearDown(self) -> None:
        if getattr(self.ctx, "plugin_executor", None):
            self.ctx.plugin_executor.shutdown()
        self.registry.sandbox.close()
        self.manager.shutdown()
        self.db.close()
        self._tmp.cleanup()

    def test_01_fact_card_extraction_and_deterministic_audit_gate(self) -> None:
        r = self.client.post("/api/v1/replicate/fact-kit/extract-card", headers=self.headers, json={
            "raw_text": (
                "商品名称：九日小学晨读古诗词\n"
                "品牌：九日图书\n"
                "价格：39.9元/套\n"
                "适用人群：1-6年级小学生\n"
                "卖点1：大字注音配彩绘插图\n"
                "卖点2：扫码听专业播音员领读\n"
                "禁用词：保过,提分神器\n"
            ),
            "source_transcript": "这款来自星光教育同款教材，经过权威检测，全网第一销量！",
        })
        self.assertEqual(r.status_code, 200, r.text)
        card = r.json()["fact_card"]
        self.assertEqual(card["product_name"], "九日小学晨读古诗词")
        self.assertEqual(card["brand"], "九日图书")
        self.assertIn("星光教育", card["source_brands"])
        self.assertIn("保过", card["custom_forbidden"])

        # 含原片品牌残留 + 广告法极限词 + 自定义禁词 + 无依据临床背书
        bad_script = "还在买星光教育？这套书全网第一，堪称提分神器，经临床验证100%有效！"
        aud = self.client.post("/api/v1/replicate/fact-kit/audit-script", headers=self.headers, json={
            "script_text": bad_script,
            "fact_card": card,
        })
        self.assertEqual(aud.status_code, 200, aud.text)
        ares = aud.json()
        self.assertFalse(ares["passed"])
        self.assertLess(ares["score"], 50)
        kinds = {i["kind"] for i in ares["issues"]}
        self.assertIn("brand_leak", kinds)
        self.assertIn("prohibited_word", kinds)
        self.assertIn("unsupported_claim", kinds)

        # 合规脚本通过
        good_script = "九日图书这套小学晨读古诗词，大字注音配彩绘插图，适合1-6年级每天跟读。"
        aud_ok = self.client.post("/api/v1/replicate/fact-kit/audit-script", headers=self.headers, json={
            "script_text": good_script,
            "fact_card": card,
        }).json()
        self.assertTrue(aud_ok["passed"])
        self.assertEqual(aud_ok["score"], 100)

    def test_02_video_formatters_for_multiple_models(self) -> None:
        fmts = self.client.get("/api/v1/replicate/fact-kit/formatters", headers=self.headers).json()["formatters"]
        ids = [f["id"] for f in fmts]
        for expected in ("seedance", "kling", "sora", "veo", "hailuo", "wan"):
            self.assertIn(expected, ids)

        card = {"product_name": "九日晨读绘本", "brand": "九日图书", "selling_points": ["大字注音", "环保油墨"]}
        shot = {"shot_size": "特写", "camera_move": "缓慢推进", "visual": "翻开彩页展示插图", "duration_sec": 6, "ratio": "9:16"}
        for fid in ("seedance", "kling", "sora", "veo"):
            res = self.client.post("/api/v1/replicate/fact-kit/format-video-prompt", headers=self.headers, json={
                "formatter_id": fid,
                "fact_card": card,
                "shot": shot,
            })
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual(body["formatter_id"], fid)
            self.assertIn("九日", body["prompt"])
            self.assertEqual(body["recommended_params"]["duration"], 6)

    def test_03_local_ops_generation_ledger_and_11_failure_taxonomy(self) -> None:
        row = self.db.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")
        self.assertEqual(int(row["value"]), DB_SCHEMA_VERSION)
        self.assertGreaterEqual(DB_SCHEMA_VERSION, 26)
        self.assertEqual(len(AGENT_FAILURE_TAXONOMY), 11)

        # 写入一条模拟插件直出记录以验证真实账本聚合
        self.db.execute(
            "INSERT INTO generation_records("
            "record_id,conversation_id,kind,channel_key,model_key,model_label,vendor,prompt,input_json,"
            "count,idempotency_key,estimated_cost,currency,created_at,deleted_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("grec_ops_1", "gconv_1", "video", "gw-1", "sora-2", "Sora 2", "sora", "test", "{}", 2, "", 3.6, "CNY", "2026-11-26T20:00:00+08:00", ""),
        )
        self.db.execute(
            "INSERT INTO generation_plugin_jobs("
            "job_id,record_id,slot_index,channel_key,model_key,plugin_key,plugin_version,kind,status,"
            "progress,provider_task_id,plugin_state_json,outputs_json,error_class,error_message,"
            "started_at,updated_at,finished_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("gjob_ops_1", "grec_ops_1", 0, "gw-1", "sora-2", "new-api-video", "1.1.1", "video", "succeeded",
             100, "", "", "[]", "", "", "2026-11-26T20:00:00+08:00", "2026-11-26T20:00:10+08:00", "2026-11-26T20:00:10+08:00"),
        )

        ov = self.client.get("/api/v1/ops/local/overview", headers=self.headers).json()
        self.assertEqual(ov["generation_ledger"]["record_count"], 1)
        self.assertAlmostEqual(ov["generation_ledger"]["total_estimated_cost"], 3.6, places=4)
        self.assertEqual(ov["generation_ledger"]["job_stats"]["succeeded"], 1)
        # 既有 usage 诚实语义不受破坏
        self.assertFalse(ov["usage"]["ledger_available"])

        # 11 类失败分类标注与删除
        tax = self.client.get("/api/v1/ops/local/failure-taxonomy", headers=self.headers).json()
        self.assertEqual(len(tax["categories"]), 11)

        add = self.client.post("/api/v1/ops/local/failure-annotations", headers=self.headers, json={
            "category": "hallucinated_fact",
            "target_type": "replicate",
            "target_id": "sess_demo_1",
            "summary": "复刻脚本误残留竞品品牌名",
            "note": "已通过事实锚点闸拦下并补充自定义禁词",
        })
        self.assertEqual(add.status_code, 200, add.text)
        added_body = add.json()
        self.assertEqual(added_body["total_annotations"], 1)
        cat_item = next(c for c in added_body["categories"] if c["code"] == "hallucinated_fact")
        self.assertEqual(cat_item["count"], 1)

        aid = added_body["annotation"]["annotation_id"]
        rm = self.client.delete(f"/api/v1/ops/local/failure-annotations/{aid}", headers=self.headers).json()
        self.assertTrue(rm["deleted"])
        self.assertEqual(rm["total_annotations"], 0)


if __name__ == "__main__":
    unittest.main()
