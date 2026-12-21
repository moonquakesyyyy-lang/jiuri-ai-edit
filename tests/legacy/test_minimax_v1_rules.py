#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_minimax_v1_rules.py —— MiniMax V1「模型 × 分辨率 × 时长」档位的离线桩。

2026-11-08 官方文档逐档核对（V1 不是一张平表）：
  · Hailuo-2.3 / -02：768P 6/10 秒，1080P 只 6 秒；t2v 吃 1080P，i2v 也吃；
  · 512P 只有 Hailuo-02 的图生支持；
  · T2V-01 / T2V-01-Director / video-01、I2V-01 系列：固定 720P、只出 6 秒；
  · S2V-01（参考生）文档没有档位表，不拦。

判据落在「发出去的字节」上：
  · 越档的组合在发单前拦下，stub 一次都不许被敲；
  · 不在 V1 枚举里的时长收成 6 秒并写日志（不静默改）；
  · 512P 不再被静默丢掉（旧代码只认 768P/1080P，body 里根本没这一格）；
  · 自建/中转档案不知道放宽了哪档，官方档位表不往上套。

零花费判据：只把 api.minimax.chat 与中转测试域名的请求中转进本机桩；
任何别的外发地址直接断言失败。
"""
import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"
sys.path.insert(0, str(SRC))

import bch_profiles as PF          # noqa: E402
import bch_video as BV             # noqa: E402

RELAY_HOST = "relay.example.com"


class Stub:
    def __init__(self):
        self.hits = []
        self.total = 0
        self.media_url = ""

    def handle(self, method, path, headers, body):
        self.total += 1
        self.hits.append({"method": method, "path": path,
                          "headers": dict(headers), "body": body})
        u = urllib.parse.urlparse(path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path[len("/v1"):] if u.path.startswith("/v1/") else u.path
        if p == "/video_generation" and method == "POST":
            return 200, {"task_id": "task_v1", "base_resp": {"status_code": 0}}, "application/json"
        if p == "/query/video_generation" and method == "GET":
            return 200, {"status": "Success", "file_id": "file_1",
                         "video_width": 1280, "video_height": 720,
                         "base_resp": {"status_code": 0}}, "application/json"
        if p == "/files/retrieve" and method == "GET":
            self.last_file_id = (q.get("file_id") or [""])[0]
            return 200, {"file": {"download_url": self.media_url},
                         "base_resp": {"status_code": 0}}, "application/json"
        if u.path == "/out.mp4":
            return 200, b"\x00" * 40960, "video/mp4"
        return 404, {"base_resp": {"status_code": 404, "status_msg": "no route " + u.path}}, \
            "application/json"


STUB = Stub()
PORT = [0]


class H(BaseHTTPRequestHandler):
    def _do(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            body = raw
        code, payload, ctype = STUB.handle(method, self.path, self.headers, body)
        out = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self._do("GET")

    def do_POST(self):
        self._do("POST")

    def log_message(self, *a):
        pass


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    PORT[0] = srv.server_address[1]
    STUB.media_url = "http://127.0.0.1:%d/out.mp4" % PORT[0]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def use_profile(base, testcase, model="MiniMax-Hailuo-2.3", key="ak_stub",
                provider="minimax", protocol=""):
    prof = {"provider": provider, "base_url": base, "key": key, "model": model}
    if protocol:
        prof["protocol"] = protocol
    real = PF.list_profiles

    def fake(domain):
        if domain == "video":
            return ({"桩档案": prof}, {"t2v": "桩档案", "i2v": "桩档案", "r2v": "桩档案"})
        return real(domain)
    PF.list_profiles = fake
    testcase.addCleanup(lambda: setattr(PF, "list_profiles", real))


def redirect_to_stub(testcase):
    import urllib.request as U
    real = U.urlopen

    def fake(req, *a, **kw):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        u = urllib.parse.urlparse(url)
        if u.hostname == "127.0.0.1":
            return real(req, *a, **kw)          # 产物下载：本机桩，直接放行
        if u.hostname in ("api.minimax.chat", RELAY_HOST) and u.scheme in ("http", "https"):
            q = ("?" + u.query) if u.query else ""
            local = "http://127.0.0.1:%d%s%s" % (PORT[0], u.path, q)
            hdrs = dict(getattr(req, "headers", {}) or {})
            hdrs["Host"] = u.hostname
            data = getattr(req, "data", None)
            r2 = U.Request(local, data=data, headers=hdrs,
                           method=(getattr(req, "method", None) or "GET"))
            return real(r2, *a, **kw)
        raise AssertionError("桩里出现了不该外发的地址：%s" % url)

    U.urlopen = fake
    testcase.addCleanup(lambda: setattr(U, "urlopen", real))


def _tmp_png(testcase, size=(400, 400), fmt="PNG"):
    """造一张真图（PIL 编码）：档位校验会读真实格式与尺寸，假文件头量不出来。"""
    import tempfile
    from PIL import Image
    suffix = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}.get(fmt, ".img")
    d = Path(tempfile.mkdtemp(prefix="mm1stub_"))
    testcase.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    p = d / ("frame" + suffix)
    Image.new("RGB", size, (120, 120, 120)).save(p, fmt)
    return p


def main():
    import unittest

    class T(unittest.TestCase):
        def setUp(self):
            STUB.hits.clear()
            STUB.total = 0
            self.srv = serve()
            self.base = "https://api.minimax.chat/v1"
            use_profile(self.base, self)
            redirect_to_stub(self)

        def tearDown(self):
            self.srv.shutdown()

        def hit(self, path):
            def norm(p):
                return p[len("/v1"):] if p.startswith("/v1/") else p
            return [h for h in STUB.hits if norm(urllib.parse.urlparse(h["path"]).path) == path]

        def test_1_1080P_只收6秒(self):
            with self.assertRaises(BV.VideoError) as cm:
                BV._v1_check("t2v", "MiniMax-Hailuo-2.3", 10, "1080P")
            self.assertIn("1080P 只支持 6 秒", str(cm.exception))

        def test_2_720P_不是_Hailuo_的档(self):
            with self.assertRaises(BV.VideoError) as cm:
                BV._v1_check("t2v", "MiniMax-Hailuo-2.3", 6, "720P")
            self.assertIn("不支持 720P", str(cm.exception))
            self.assertIn("768P / 1080P", str(cm.exception))

        def test_3_512P_只有_Hailuo_02_图生(self):
            with self.assertRaises(BV.VideoError) as cm:
                BV._v1_check("i2v", "MiniMax-Hailuo-2.3", 6, "512P")
            self.assertIn("不支持 512P", str(cm.exception))
            BV._v1_check("i2v", "MiniMax-Hailuo-02", 10, "512P")   # 这一档文档在案，放行

        def test_4_T2V_01_只收6秒(self):
            with self.assertRaises(BV.VideoError) as cm:
                BV._v1_check("t2v", "T2V-01", 10, "720P")
            self.assertIn("只收 6 秒", str(cm.exception))
            BV._v1_check("t2v", "T2V-01-Director", 6, "720P")      # 6 秒可以

        def test_5_没文档依据的模型原样放行(self):
            BV._v1_check("r2v", "S2V-01", 10, "1080P")               # 不在矩阵里就不拦
            BV._v1_check("t2v", "某中转模型", 10, "4K")

        def test_6_空分辨率按默认档查时长(self):
            BV._v1_check("t2v", "MiniMax-Hailuo-2.3", 10, "")        # 默认 768P，10 秒可以
            with self.assertRaises(BV.VideoError) as cm:
                BV._v1_check("t2v", "T2V-01", 10, "")                # 默认 720P，只 6 秒
            self.assertIn("只收 6 秒", str(cm.exception))

        def test_7_发单前拦下一条请求都不发(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1block_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            cases = [
                dict(model="MiniMax-Hailuo-2.3", duration=10, resolution="1080P"),
                dict(model="MiniMax-Hailuo-2.3", duration=6, resolution="720P"),
                dict(model="T2V-01", duration=10, resolution="720P"),
            ]
            for kw in cases:
                with self.assertRaises(BV.VideoError):
                    BV.gen_video("t2v", "测试", str(d / "clip"),
                                 log=lambda *_: None, timeout=10, **kw)
            self.assertEqual(STUB.total, 0, "越档的组合却已经把请求发出去了")

        def test_8_时长不在枚举收成6秒且留账(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1dur_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            logs = []
            _p, meta = BV.gen_video("t2v", "测试", str(d / "clip"),
                                    model="MiniMax-Hailuo-2.3", duration=5,
                                    resolution="768P", log=logs.append, timeout=10)
            self.assertEqual(meta["duration"], 6)
            self.assertEqual(self.hit("/video_generation")[0]["body"]["duration"], 6)
            self.assertTrue(any("时长「5」→ 6 秒" in s for s in logs), "改写没留账：%s" % logs)

        def test_9_512P_图生整条链落地(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1i2v_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            img = _tmp_png(self)
            logs = []
            path, meta = BV.gen_video("i2v", "镜头推进", str(d / "clip"),
                                      model="MiniMax-Hailuo-02", duration=10,
                                      resolution="512p", image=str(img),
                                      log=logs.append, timeout=10)
            self.assertTrue(Path(path).is_file())
            self.assertGreaterEqual(Path(path).stat().st_size, 20480, "下载的视频过小")
            body = self.hit("/video_generation")[0]["body"]
            self.assertEqual(body["resolution"], "512P", "512P 又被静默丢掉了")
            self.assertEqual(body["duration"], 10)
            self.assertIn("first_frame_image", body)
            self.assertEqual(meta["file_id"], "file_1")
            self.assertEqual(self.hit("/files/retrieve")[0]["method"], "GET")

        def test_10_自建端点不套官方档位(self):
            use_profile("https://%s/v1" % RELAY_HOST, self, provider="minimax")
            ep = BV._endpoint("t2v")
            self.assertFalse(ep["minimax"], "中转地址被当成了官方 V1")
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1relay_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            BV.gen_video("t2v", "测试", str(d / "clip"), model="MiniMax-Hailuo-2.3",
                         duration=10, resolution="1080P",
                         log=lambda *_: None, timeout=10)
            body = self.hit("/video_generation")[0]["body"]
            self.assertEqual(body["duration"], 10, "自建端点不该被官方档位改参数")
            self.assertEqual(body["resolution"], "1080P")

        def test_11_t2v_1080P_6秒整条链(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1t2v_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            path, meta = BV.gen_video("t2v", "海边日落", str(d / "clip"),
                                      model="MiniMax-Hailuo-2.3", duration=6,
                                      resolution="1080P", aspect="9:16",
                                      log=lambda *_: None, timeout=10)
            self.assertTrue(Path(path).is_file())
            body = self.hit("/video_generation")[0]["body"]
            self.assertEqual(body["resolution"], "1080P")
            self.assertIs(body["prompt_optimizer"], False)
            self.assertNotIn("ratio", body, "V1 文生没有 ratio 这一格")
            self.assertEqual(meta["width"], 1280)
            self.assertEqual(meta["height"], 720)

        def test_13_提示词上限2000字(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1prompt_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            ok_text = "猫" * 2000
            BV.gen_video("t2v", ok_text, str(d / "clip"), model="MiniMax-Hailuo-2.3",
                         duration=6, log=lambda *_: None, timeout=10)
            self.assertEqual(len(self.hit("/video_generation")), 1)
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("t2v", ok_text + "猫", str(d / "clip2"),
                             model="MiniMax-Hailuo-2.3", duration=6,
                             log=lambda *_: None, timeout=10)
            self.assertIn("2000", str(cm.exception))
            self.assertEqual(len(self.hit("/video_generation")), 1, "超长提示词却已经发出去了")

        def test_14_首帧图太小拦下(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1small_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            img = _tmp_png(self, size=(200, 400))
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("i2v", "测试", str(d / "clip"), model="MiniMax-Hailuo-2.3",
                             duration=6, image=str(img), log=lambda *_: None, timeout=10)
            self.assertIn("短边", str(cm.exception))
            self.assertEqual(STUB.total, 0)

        def test_15_首帧图比例太窄拦下(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1ratio_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            img = _tmp_png(self, size=(320, 1600))      # 1:5，短边 320 合格，比例越界
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("i2v", "测试", str(d / "clip"), model="MiniMax-Hailuo-2.3",
                             duration=6, image=str(img), log=lambda *_: None, timeout=10)
            self.assertIn("宽高比", str(cm.exception))
            self.assertEqual(STUB.total, 0)

        def test_16_参考图只收三种格式(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1gif_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            gif = _tmp_png(self, size=(400, 400), fmt="GIF")
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("r2v", "换脸", str(d / "clip"), model="S2V-01",
                             duration=6, ref_image=str(gif),
                             log=lambda *_: None, timeout=10)
            self.assertIn("GIF", str(cm.exception))
            self.assertEqual(STUB.total, 0)

        def test_17_参考生整链与网址跳过本地检查(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm1r2v_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            img = _tmp_png(self, size=(400, 400))
            path, meta = BV.gen_video("r2v", "换脸", str(d / "clip"), model="S2V-01",
                                      duration=6, ref_image=str(img),
                                      log=lambda *_: None, timeout=10)
            self.assertTrue(Path(path).is_file())
            self.assertEqual(meta["file_id"], "file_1")
            body = self.hit("/video_generation")[0]["body"]
            sub = body["subject_reference"][0]
            self.assertEqual(sub["type"], "character")
            self.assertTrue(sub["image"][0].startswith("data:image/"), "参考图没转成 data URL")
            # 公网地址不替用户下载，也不做本地尺寸检查
            BV.gen_video("i2v", "测试", str(d / "clip2"), model="MiniMax-Hailuo-2.3",
                         duration=6, image="https://example.com/face.png",
                         log=lambda *_: None, timeout=10)
            body2 = self.hit("/video_generation")[1]["body"]
            self.assertEqual(body2["first_frame_image"], "https://example.com/face.png")

        def test_12_能力探测只读不花(self):
            cap = BV.capability(log=lambda *_: None, kind="t2v")
            self.assertEqual(cap["protocol"], "minimax")
            self.assertTrue(cap["auth"])
            self.assertEqual(STUB.total, 0, "只读探测不该发任何请求")

    suite = unittest.TestLoader().loadTestsFromTestCase(T)
    r = unittest.TextTestRunner(verbosity=2).run(suite)
    ok = r.wasSuccessful()
    print("\n=== 汇总 ===")
    print("共 %d 条，失败 %d" % (r.testsRun, len(r.failures) + len(r.errors)))
    print("打到外网的请求：0 条（全部命中本机桩 %d 次）" % STUB.total)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
