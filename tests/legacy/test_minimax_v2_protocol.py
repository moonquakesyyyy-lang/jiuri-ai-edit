#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_minimax_v2_protocol.py —— MiniMax 视频 V2（H3）协议的离线桩。

为什么要有它：V1 的模型枚举里没有 H3（2026-11-08 核对官方文档），H3 只走 V2：
  POST {host}/v2/video_generation 拿 task_id
  GET  {host}/v2/query/video_generation/{task_id} 查 task.status
产物是 task.content.url 限时直链，不是 V1 的 file_id。

判据一律落在「发出去的字节」上：
  · 路由、方法、Bearer 头；
  · 请求体是 content 数组（text + image_url/role），不是 V1 的 prompt/first_frame_image 平铺；
  · 时长 / 分辨率 / 比例按官方枚举在发单前拦（拦下时一条请求都不许出去）；
  · 成功回包 usage.output_seconds 记账；失败/取消带厂商原因；
  · 地址多种写法都收成同一对路由；官方端点无密钥在发单前拦下。

零花费判据：只把 api.minimax.cn 的请求中转进本机桩；任何别的外发地址直接断言失败。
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


class Stub:
    """记录每一次请求；按路径回固定回包。"""

    def __init__(self):
        self.hits = []
        self.total = 0
        self.task_status = ["queued", "succeeded"]
        self.fail_code = ""
        self.fail_reason = ""
        self.media_url = ""

    def handle(self, method, path, headers, body):
        self.total += 1
        self.hits.append({"method": method, "path": path,
                          "headers": dict(headers), "body": body})
        u = urllib.parse.urlparse(path)
        if u.path == "/v2/video_generation" and method == "POST":
            return 200, {"task_id": "task_stub_1"}, "application/json"
        if u.path == "/v2/query/video_generation/task_stub_1" and method == "GET":
            st = self.task_status.pop(0) if self.task_status else "succeeded"
            task = {"status": st, "resolution": "768P", "duration": 6}
            if st == "succeeded":
                task["content"] = {"url": self.media_url}
                task["usage"] = {"total_seconds": 6, "input_seconds": 0,
                                 "output_seconds": 6, "input_image_count": 0}
            elif st in ("failed", "cancelled"):
                task["error"] = {"code": self.fail_code or "1027",
                                 "message": self.fail_reason or "upstream rejected"}
            return 200, {"task": task}, "application/json"
        if u.path == "/v2/out.mp4":
            return 200, b"\x00" * 40960, "video/mp4"
        return 404, {"error": {"type": "invalid_request_error",
                               "message": "no route " + u.path}}, "application/json"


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
    STUB.media_url = "http://127.0.0.1:%d/v2/out.mp4" % PORT[0]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def use_profile(base, testcase, model="MiniMax-H3", key="ak_stub",
                provider="minimax_v2", protocol="minimax_v2"):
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
        if u.hostname in ("api.minimax.cn", "relay.example.com") \
                and u.scheme in ("http", "https"):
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


def _tmp_png(testcase):
    import tempfile
    from PIL import Image
    d = Path(tempfile.mkdtemp(prefix="mm2stub_"))
    testcase.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    p = d / "frame.png"
    Image.new("RGB", (512, 512), (120, 120, 120)).save(p, "PNG")
    return p


def main():
    import unittest

    class T(unittest.TestCase):
        def setUp(self):
            STUB.hits.clear()
            STUB.total = 0
            STUB.task_status = ["queued", "succeeded"]
            STUB.fail_code = ""
            STUB.fail_reason = ""
            self.srv = serve()
            self.base = "https://api.minimax.cn"
            use_profile(self.base, self)
            redirect_to_stub(self)

        def tearDown(self):
            self.srv.shutdown()

        def hit(self, path):
            return [h for h in STUB.hits if urllib.parse.urlparse(h["path"]).path == path]

        def v1_profile(self, model="MiniMax-Hailuo-2.3"):
            use_profile("https://api.minimax.chat/v1", self, model=model,
                        provider="minimax", protocol="")

        def test_1_路由与_Bearer_头(self):
            ep = BV._endpoint("t2v")
            self.assertEqual(ep["proto"], "minimax_v2", "V2 档案没被认成 minimax_v2")
            body = BV._v2_body("t2v", "一只猫在窗台", "MiniMax-H3", 6, "768P", "16:9", None, None,
                             official=True)
            task = BV._v2_submit(body, lambda *_: None, "t2v", ep)
            self.assertEqual(task, "task_stub_1")
            h = self.hit("/v2/video_generation")
            self.assertEqual(len(h), 1, "submit 没发出去")
            self.assertEqual(h[0]["method"], "POST")
            low = {k.lower(): v for k, v in h[0]["headers"].items()}
            self.assertEqual(low.get("authorization"), "Bearer ak_stub")
            self.assertTrue(low.get("content-type", "").startswith("application/json"))

        def test_2_请求体是_content_数组不是_V1_平铺(self):
            body = BV._v2_body("t2v", "海边日落", "MiniMax-H3-Highspeed", 8, "480P", "9:16",
                             None, None, official=True)
            self.assertEqual(set(body), {"model", "content", "resolution", "duration", "ratio"},
                             "V2 的字段就这五格")
            self.assertEqual(body["content"], [{"type": "text", "text": "海边日落"}])
            self.assertEqual(body["duration"], 8)
            self.assertEqual(body["resolution"], "480P")
            self.assertEqual(body["ratio"], "9:16")
            for k in ("prompt", "prompt_optimizer", "first_frame_image", "input"):
                self.assertNotIn(k, body, "不该把 V1 的字段混进来：%s" % k)

        def test_3_本地首帧走_data_url_和_first_frame_角色(self):
            img = _tmp_png(self)
            body = BV._v2_body("i2v", "镜头推进", "MiniMax-H3", 6, "", "", str(img), None,
                             official=True)
            self.assertEqual(len(body["content"]), 2)
            img_item = body["content"][1]
            self.assertEqual(img_item["type"], "image_url")
            self.assertTrue(img_item["image_url"]["url"].startswith("data:image/"), "本地图没转成 data URL")
            self.assertEqual(img_item["role"], "first_frame")
            self.assertNotIn("ratio", body, "V2 的图生自适应比例，不该硬塞 ratio")

        def test_4_参考图走_reference_image_角色(self):
            img = _tmp_png(self)
            body = BV._v2_body("r2v", "换脸", "MiniMax-H3", 6, "", "", None, str(img),
                             official=True)
            img_item = body["content"][1]
            self.assertEqual(img_item["role"], "reference_image")
            self.assertTrue(img_item["image_url"]["url"].startswith("data:image/"))

        def test_4b_参考生比例_显式发_缺省交给_adaptive_Lite_补档(self):
            img = _tmp_png(self)

            def r2v(model="MiniMax-H3", ratio="", official=True):
                return BV._v2_body("r2v", "换脸", model, 6, "", ratio, None, str(img),
                                   official=official)

            self.assertEqual(r2v(ratio="9:16")["ratio"], "9:16", "显式比例没发出去")
            self.assertNotIn("ratio", r2v(), "H3 参考生缺省该交给服务端 adaptive")
            self.assertNotIn("ratio", r2v(ratio="adaptive"),
                             "显式 adaptive 等同缺省，不必占一格")
            self.assertEqual(r2v(model="MiniMax-H3-Lite")["ratio"], "16:9",
                             "Lite 参考生不支持 adaptive，必须补一个具体比例")
            self.assertEqual(r2v(model="MiniMax-H3-Lite", ratio="adaptive")["ratio"], "16:9")
            self.assertEqual(r2v(model="MiniMax-H3-Lite", ratio="3:4")["ratio"], "3:4")
            before = STUB.total
            with self.assertRaises(BV.VideoError) as cm:
                r2v(ratio="2:1")
            self.assertIn("比例只收", str(cm.exception))
            self.assertEqual(STUB.total, before, "比例不合格却已发单")
            body = BV._v2_body("i2v", "p", "MiniMax-H3", 6, "", "9:16", str(img), None,
                               official=True)
            self.assertNotIn("ratio", body, "图生比例恒为 adaptive，用户填了也不发")
            relay = r2v(model="MiniMax-H3-Lite", official=False)
            self.assertNotIn("ratio", relay, "中转不该被补默认比例")
            self.assertEqual(r2v(ratio="2:1", official=False)["ratio"], "2:1",
                             "中转的显式比例应原样发")

        def test_4c_Lite_参考生补档要留账(self):
            import tempfile
            img = _tmp_png(self)
            d = Path(tempfile.mkdtemp(prefix="mm2lite_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            logs = []
            BV.gen_video("r2v", "换脸", str(d / "clip"), ref_image=str(img),
                         model="MiniMax-H3-Lite", aspect="", log=logs.append, timeout=10)
            self.assertTrue(any("16:9" in s and "adaptive" in s for s in logs),
                            "补默认比例没留账：%s" % logs)

        def test_5_轮询_URL_方法与产物地址(self):
            ep = BV._endpoint("t2v")
            art, t = BV._v2_wait("task_stub_1", lambda *_: None, timeout=10, interval=0, ep=ep)
            self.assertEqual(art, STUB.media_url)
            self.assertEqual(t.get("usage", {}).get("output_seconds"), 6)
            hits = self.hit("/v2/query/video_generation/task_stub_1")
            self.assertGreaterEqual(len(hits), 2, "queued 没被当作中间态继续问")
            self.assertEqual(hits[0]["method"], "GET")
            self.assertNotIn("content-type", {k.lower() for k in hits[0]["headers"]},
                             "查询是 GET，不该带请求体")

        def test_6_失败与取消都带厂商原因(self):
            STUB.task_status = ["failed"]
            STUB.fail_code = "1027"
            STUB.fail_reason = "prompt violates policy"
            ep = BV._endpoint("t2v")
            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_wait("task_stub_1", lambda *_: None, timeout=10, interval=0, ep=ep)
            self.assertIn("prompt violates policy", str(cm.exception))
            self.assertIn("1027", str(cm.exception))
            STUB.task_status = ["cancelled"]
            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_wait("task_stub_1", lambda *_: None, timeout=10, interval=0, ep=ep)
            self.assertIn("被取消", str(cm.exception))

        def test_7_时长分辨率比例越界当场拒绝(self):
            cases = [
                (("MiniMax-H3", 3, "", ""), "4–15"),
                (("MiniMax-H3", 16, "", ""), "4–15"),
                (("MiniMax-H3-Max", 4, "", ""), "5–15"),
                (("MiniMax-H3", 6, "1080P", ""), "480P / 768P / 2K"),
                (("MiniMax-H3", 6, "480P", ""), "只收 768P / 2K"),
                (("MiniMax-H3-Lite", 6, "2K", ""), "只收 480P / 768P"),
                (("MiniMax-H3", 6, "", "adaptive"), "不能是 adaptive"),
                (("MiniMax-H3", 6, "", "2:1"), "比例只收"),
            ]
            for (args, word) in cases:
                with self.assertRaises(BV.VideoError) as cm:
                    BV._v2_body("t2v", "测试", *args, None, None, official=True)
                self.assertIn(word, str(cm.exception), args)
            self.assertEqual(self.hit("/v2/video_generation"), [],
                             "参数不合格却已经把单发出去了")

        def test_7b_720P_翻成_768P_且留账(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm2res_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            body = BV._v2_body("t2v", "测试", "MiniMax-H3", 6, "720p", "16:9", None, None,
                             official=True)
            self.assertEqual(body["resolution"], "768P")
            logs = []
            BV.gen_video("t2v", "测试", str(d / "clip"), model="MiniMax-H3", duration=6,
                         resolution="720p", aspect="16:9", log=logs.append, timeout=10)
            self.assertTrue(any("720p" in s and "768P" in s for s in logs),
                            "译文没留账：%s" % logs)

        def test_7c_提示词上限_官方拦住_中转不改(self):
            # 官方页 2026-11-08：单个 text 项最多 7000 字符。
            before = STUB.total
            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_body("t2v", "字" * 7001, "MiniMax-H3", 6, "", "", None, None,
                            official=True)
            self.assertIn("7000", str(cm.exception))
            self.assertEqual(STUB.total, before, "超长提示词却已经发过请求")
            body = BV._v2_body("t2v", "字" * 7000, "MiniMax-H3", 6, "", "", None, None,
                               official=True)
            self.assertEqual(len(body["content"][0]["text"]), 7000, "正好 7000 字被误拦")
            body = BV._v2_body("t2v", "字" * 7001, "acme/video-x", 6, "", "", None, None,
                               official=False)
            self.assertEqual(len(body["content"][0]["text"]), 7001, "中转被套了官方上限")

        def test_8_模型不属于_V2_当场拒绝(self):
            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_body("t2v", "测试", "MiniMax-Hailuo-2.3", 6, "", "", None, None,
                             official=True)
            self.assertIn("MiniMax-H3", str(cm.exception))
            self.assertEqual(self.hit("/v2/video_generation"), [])

        def test_8b_H3_挂在_V1_档案上给出换协议提示(self):
            self.v1_profile()
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("t2v", "测试", "unused", model="MiniMax-H3",
                             log=lambda *_: None)
            self.assertIn("V2", str(cm.exception))
            self.assertIn("MiniMax 视频 V2", str(cm.exception))
            self.assertEqual(self.hit("/v2/video_generation"), [])

        def test_9_地址五种写法都收成同一对路由(self):
            want = ("https://api.minimax.cn/v2/video_generation",
                    "https://api.minimax.cn/v2/query/video_generation/")
            for base in ("https://api.minimax.cn",
                         "https://api.minimax.cn/v2",
                         "https://api.minimax.cn/v1",
                         "https://api.minimax.cn/v2/video_generation",
                         "api.minimax.cn/v2/query/video_generation"):
                self.assertEqual(BV._v2_paths(base), want, "地址没收拾干净：%s" % base)

        def test_9b_OpenAI_式错误回包能读出原因(self):
            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_check({"error": {"type": "invalid_request_error",
                                        "message": "invalid api key"}}, "提交视频任务", "sk-secret-123456")
            self.assertIn("invalid api key", str(cm.exception))
            self.assertNotIn("sk-secret-123456", str(cm.exception), "异常里不许回显密钥")

        def test_9c_V2_的_404_提示给出两条路由(self):
            msg = BV._http_error("https://api.minimax.cn/v2/video_generation", 404,
                                 "Not Found", "", {"proto": "minimax_v2", "profile": "桩档案"})
            self.assertIn("/v2/video_generation", msg)
            self.assertIn("/v2/query/video_generation/{task_id}", msg)

        def test_10_整条链落到真实文件且只打两条路由(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm2out_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            dst = d / "clip"
            logs = []
            path, meta = BV.gen_video("t2v", "海边日落", str(dst),
                                      model="MiniMax-H3", duration=6,
                                      resolution="768P", aspect="16:9",
                                      log=logs.append, timeout=10)
            self.assertTrue(Path(path).is_file())
            self.assertGreaterEqual(Path(path).stat().st_size, 20480, "下载的视频过小")
            self.assertEqual(meta["video_url"], STUB.media_url)
            self.assertNotIn("file_id", meta, "两段式不该记 file_id")
            self.assertEqual(meta["bill_seconds"], 6)
            body = self.hit("/v2/video_generation")[0]["body"]
            self.assertEqual(body["model"], "MiniMax-H3")
            self.assertEqual(body["resolution"], "768P")
            self.assertEqual(body["ratio"], "16:9")
            self.assertEqual(body["content"][0], {"type": "text", "text": "海边日落"})
            self.assertEqual(self.hit("/video_generation"), [],
                             "又发回了 V1 的旧路由")

        def test_11_文生无比例默认_16_比_9_并留账(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm2ratio_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            logs = []
            BV.gen_video("t2v", "测试", str(d / "clip"), model="MiniMax-H3",
                         duration=6, log=logs.append, timeout=10)
            self.assertEqual(self.hit("/v2/video_generation")[0]["body"]["ratio"], "16:9")
            self.assertTrue(any("16:9" in s for s in logs), "默认比例没留账：%s" % logs)

        def test_12_官方端点无密钥在发单前拦下(self):
            use_profile(self.base, self, key="")
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("t2v", "测试", "unused", model="MiniMax-H3",
                             log=lambda *_: None)
            self.assertIn("没有密钥", str(cm.exception))
            self.assertEqual(self.hit("/v2/video_generation"), [], "没密钥却已经把单发出去了")

        def test_13_能力探测只读不花(self):
            cap = BV.capability(log=lambda *_: None, kind="t2v")
            self.assertEqual(cap["protocol"], "minimax_v2")
            self.assertTrue(cap["auth"])
            self.assertEqual(cap["models"]["t2v"], ["MiniMax-H3", "MiniMax-H3-Highspeed",
                                                    "MiniMax-H3-Lite", "MiniMax-H3-Max"])
            self.assertEqual(STUB.total, 0, "只读探测不该发任何请求")

        def test_14_中转不套官方档位原值放行(self):
            use_profile("https://relay.example.com/v2", self, protocol="minimax_v2")
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm2relay_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            path, meta = BV.gen_video("t2v", "海边日落", str(d / "clip"),
                                      model="MiniMax-H3", duration=20,
                                      resolution="1080p", aspect="2:1",
                                      log=lambda *_: None, timeout=10)
            self.assertTrue(Path(path).is_file())
            body = self.hit("/v2/video_generation")[0]["body"]
            self.assertEqual(body["duration"], 20, "中转的时长被套了官方的 4–15 表")
            self.assertEqual(body["resolution"], "1080p", "中转的分辨率被改写了")
            self.assertEqual(body["ratio"], "2:1", "中转的画面比例被改写了")

        def test_15_中转未知模型原样放行(self):
            body = BV._v2_body("t2v", "测试", "acme/video-x", 6, "1080p", "2:1",
                               None, None, official=False)
            self.assertEqual(body["model"], "acme/video-x")
            self.assertEqual(body["duration"], 6)
            self.assertEqual(body["resolution"], "1080p")
            self.assertEqual(body["ratio"], "2:1")

        def test_16_官方越档在发单前零请求(self):
            before = STUB.total
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("t2v", "测试", "unused", model="MiniMax-H3", duration=20,
                             log=lambda *_: None)
            self.assertIn("4–15", str(cm.exception))
            self.assertEqual(STUB.total, before, "官方越档却已经发过请求")

        def test_17_官方输入图约束_本地量(self):
            import tempfile
            from PIL import Image
            d = Path(tempfile.mkdtemp(prefix="mm2img_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))

            def img(name, size, fmt="PNG", suffix=".png"):
                p = d / (name + suffix)
                Image.new("RGB", size, (90, 90, 90)).save(p, fmt)
                return p

            BV._v2_image_check(img("ok", (512, 512)), "首帧图")      # 合规不抛

            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_image_check(img("small", (255, 512)), "首帧图")
            self.assertIn("256", str(cm.exception))

            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_image_check(img("big", (6000, 3000)), "首帧图")
            self.assertIn("5760", str(cm.exception))

            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_image_check(img("thin", (300, 1000)), "首帧图")
            self.assertIn("0.4", str(cm.exception))

            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_image_check(img("gif", (512, 512), "GIF", ".gif"), "首帧图")
            self.assertIn("GIF", str(cm.exception))

            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_image_check(d / "missing.png", "首帧图")
            self.assertIn("不存在", str(cm.exception))

            heavy = d / "heavy.png"
            heavy.write_bytes(b"0" * (30 * 1024 * 1024 + 1))
            with self.assertRaises(BV.VideoError) as cm:
                BV._v2_image_check(heavy, "首帧图")
            self.assertIn("30MB", str(cm.exception))

            heic = d / "x.heic"
            heic.write_bytes(b"not-a-real-heic")
            BV._v2_image_check(heic, "首帧图")   # 本机读不开的 HEIC 按后缀放行

            BV._v2_image_check("https://example.com/a.png", "首帧图")
            BV._v2_image_check("data:image/png;base64,AAAA", "首帧图")

        def test_17b_官方图不合格时零请求(self):
            import tempfile
            from PIL import Image
            d = Path(tempfile.mkdtemp(prefix="mm2img2_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            p = d / "small.png"
            Image.new("RGB", (200, 200), (90, 90, 90)).save(p, "PNG")
            before = STUB.total
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("i2v", "镜头推进", str(d / "clip"), image=str(p),
                             model="MiniMax-H3", duration=6, log=lambda *_: None, timeout=10)
            self.assertIn("256", str(cm.exception))
            self.assertEqual(STUB.total, before, "官方图不合格却已经发过请求")

        def test_17c_中转不量输入图(self):
            use_profile("https://relay.example.com/v2", self, protocol="minimax_v2")
            import tempfile
            from PIL import Image
            d = Path(tempfile.mkdtemp(prefix="mm2img3_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            p = d / "small.png"
            Image.new("RGB", (200, 200), (90, 90, 90)).save(p, "PNG")
            path, _ = BV.gen_video("i2v", "镜头推进", str(d / "clip"), image=str(p),
                                   model="MiniMax-H3", duration=6,
                                   log=lambda *_: None, timeout=10)
            self.assertTrue(Path(path).is_file())
            body = self.hit("/v2/video_generation")[0]["body"]
            self.assertIn("data:image/png;base64,",
                          body["content"][1]["image_url"]["url"],
                          "中转把本地图丢了")

        def test_17d_超大图按_30MB_拦下且零请求(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="mm2big_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            p = d / "huge.png"
            with open(p, "wb") as f:
                f.truncate(48 * 1024 * 1024)
            before = STUB.total
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("i2v", "镜头推进", str(d / "clip"), image=str(p),
                             model="MiniMax-H3", duration=6, log=lambda *_: None, timeout=10)
            self.assertIn("30MB", str(cm.exception))
            self.assertEqual(STUB.total, before, "超大图却已经发过请求")

    suite = unittest.TestLoader().loadTestsFromTestCase(T)
    r = unittest.TextTestRunner(verbosity=2).run(suite)
    ok = r.wasSuccessful()
    print("\n=== 汇总 ===")
    print("共 %d 条，失败 %d" % (r.testsRun, len(r.failures) + len(r.errors)))
    print("打到外网的请求：0 条（全部命中本机桩 %d 次）" % STUB.total)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
