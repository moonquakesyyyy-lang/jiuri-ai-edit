#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_dash_rules.py —— 官方万相「各档分辨率 / 时长 / 比例」的离线桩。

2026-11-08 官方文档逐页核对（legacy 图生 / legacy 参考生 / wan2.7 文生）：
  · wan2.6 图生 720P / 1080P、2–15 秒；wan2.5 图生 480P / 720P / 1080P、只收 5 / 10 秒；
  · wan2.2 图生固定 5 秒（plus 只有 480P / 1080P，flash 还有 720P）；
  · wanx2.1 图生 3 / 4 / 5 秒（turbo 480P / 720P，plus 只 720P）；
  · wan2.6 参考生 720P / 1080P、2–10 秒，且官方只认具体像素 size，不认 720P 档位名；
  · wan2.7 文生 720P / 1080P、比例五档、2–15 秒、提示词 5000 字。
  · wan3.0 文 / 图 / 参考生 480P / 720P / 1080P、2–30 秒、比例七档（含 adaptive）、
    提示词 20000 字符；PNG 不收透明通道。
  · 阿里云百炼的可灵 Kling v3 三档（2026-11-08 核对 kling-video-generation-api-reference）：
    参数表用 mode（720P→std / 1080P→pro / 4K→4k）而不是分辨率名，比例格叫 aspect_ratio
    三档且文生 / 参考生必填；参考生的媒体角色是 refer；3–15 秒、提示词 2500 字、
    输入图 300–8000 px / 1:2.5–2.5:1 / ≤10MB / 不收透明通道；turbo 只到 1080P。

判据落在「发出去的字节」上：
  · 越档的分辨率 / 比例 / 超长提示词在发单前拦下，stub 一次都不许被敲；
  · 固定 / 可选 / 区间时长不在档里时收成合法值并写日志（不静默改）；
  · 官方参考生的 parameters 里是具体像素 size，不再出现被厂商忽略的 resolution；
  · 自建 / 中转档案不知道放宽了哪档，官方档位表不往上套。

零花费判据：只把 dashscope.aliyuncs.com 与中转测试域名的请求中转进本机桩；
任何别的外发地址直接断言失败。
"""
import json
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"
sys.path.insert(0, str(SRC))

import bch_profiles as PF          # noqa: E402
import bch_video as BV             # noqa: E402

RELAY_HOST = "relay.example.com"
SUBMIT_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
TASK_PATH = "/api/v1/tasks/dash1"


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
        if u.path == SUBMIT_PATH and method == "POST":
            return 200, {"output": {"task_id": "dash1"}}, "application/json"
        if u.path == TASK_PATH and method == "GET":
            return 200, {"output": {"task_status": "SUCCEEDED",
                                    "video_url": self.media_url},
                         "usage": {"size": "1280*720", "duration": 5}}, "application/json"
        if u.path == "/out.mp4":
            return 200, b"\x00" * 40960, "video/mp4"
        return 404, {"code": "NoRoute", "message": "no route " + u.path}, "application/json"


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


def use_profile(base, testcase, model="wan2.6-i2v", key="ak_stub",
                provider="dashscope", protocol=""):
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
        if u.hostname in ("dashscope.aliyuncs.com", RELAY_HOST) and u.scheme in ("http", "https"):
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


def _tmp_png(testcase, size=(400, 400)):
    return _tmp_img(testcase, size)


def _tmp_img(testcase, size=(400, 400), fmt="PNG", suffix=".png"):
    import shutil
    from PIL import Image
    d = Path(tempfile.mkdtemp(prefix="dashstub_"))
    testcase.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
    p = d / ("frame" + suffix)
    Image.new("RGB", size, (120, 120, 120)).save(p, fmt)
    return p


def _tmp_rgba(testcase, size=(400, 400)):
    """带透明通道的 PNG：万相 3.0 文档明写 PNG 不收透明通道。"""
    import shutil
    from PIL import Image
    d = Path(tempfile.mkdtemp(prefix="dashrgba_"))
    testcase.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
    p = d / "alpha.png"
    Image.new("RGBA", size, (10, 10, 10, 128)).save(p, "PNG")
    return p


class T(unittest.TestCase):
    def setUp(self):
        STUB.hits.clear()
        STUB.total = 0
        self.srv = serve()
        self.base = "https://dashscope.aliyuncs.com"
        use_profile(self.base, self)
        redirect_to_stub(self)
        self.logs = []
        self.out = Path(tempfile.mkdtemp(prefix="dashout_"))

    def tearDown(self):
        self.srv.shutdown()
        import shutil
        shutil.rmtree(self.out, ignore_errors=True)

    def gen(self, kind, **kw):
        kw.setdefault("log", self.logs.append)
        dst = str(self.out / ("%s.mp4" % kind))
        return BV.gen_video(kind, kw.pop("prompt", "一只猫在草地上奔跑"),
                            dst, **kw)

    def submit_body(self):
        hits = [h for h in STUB.hits if urllib.parse.urlparse(h["path"]).path == SUBMIT_PATH]
        self.assertEqual(len(hits), 1, "应当恰好提交一次")
        return hits[0]["body"]

    def submits(self):
        return len([h for h in STUB.hits
                    if urllib.parse.urlparse(h["path"]).path == SUBMIT_PATH])

    def test_1_文生480P不在档(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan2.7-t2v", resolution="480P", aspect="9:16")
        self.assertIn("不支持分辨率 480P", str(cm.exception))
        self.assertIn("720P / 1080P", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_2_文生比例21比9不在档(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan2.7-t2v", resolution="720P", aspect="21:9")
        self.assertIn("不支持画面比例 21:9", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_3_文生提示词5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan2.7-t2v", resolution="720P",
                     aspect="16:9", prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_4_文生5000字整链(self):
        self.gen("t2v", model="wan2.7-t2v", resolution="720P", aspect="9:16",
                 duration=5, prompt="猫" * 5000)
        body = self.submit_body()
        self.assertEqual(body["parameters"]["resolution"], "720P")
        self.assertEqual(body["parameters"]["ratio"], "9:16")
        self.assertEqual(body["parameters"]["duration"], 5)

    def test_5_文生时长16与1被收进区间(self):
        self.gen("t2v", model="wan2.7-t2v", resolution="720P", duration=16)
        self.assertIn("时长「16」→ 15 秒", "\n".join(self.logs))
        STUB.hits.clear()
        self.gen("t2v", model="wan2.7-t2v", resolution="720P", duration=1)
        self.assertIn("时长「1」→ 2 秒", "\n".join(self.logs))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 2)

    def test_6_wan22plus不吃720P(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="wan2.2-i2v-plus", resolution="720P",
                     duration=5, image=str(_tmp_png(self)))
        self.assertIn("不支持分辨率 720P", str(cm.exception))
        self.assertIn("480P / 1080P", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_7_wan22固定5秒(self):
        self.gen("i2v", model="wan2.2-i2v-plus", resolution="1080P", duration=6,
                 image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 5)
        self.assertIn("固定 5 秒", "\n".join(self.logs))

    def test_8_wanx21plus只收720P(self):
        with self.assertRaises(BV.VideoError):
            self.gen("i2v", model="wanx2.1-i2v-plus", resolution="1080P",
                     duration=4, image=str(_tmp_png(self)))
        self.assertEqual(STUB.total, 0)

    def test_9_wanx21turbo收345秒(self):
        self.gen("i2v", model="wanx2.1-i2v-turbo", resolution="480P", duration=4,
                 image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 4)
        STUB.hits.clear()
        self.gen("i2v", model="wanx2.1-i2v-turbo", resolution="480P", duration=6,
                 image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 5)
        self.assertIn("只收 3 / 4 / 5 秒", "\n".join(self.logs))

    def test_10_wan25只收5或10秒(self):
        self.gen("i2v", model="wan2.5-i2v-preview", resolution="480P", duration=6,
                 image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 5)
        STUB.hits.clear()
        self.gen("i2v", model="wan2.5-i2v-preview", resolution="480P", duration=10,
                 image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 10)

    def test_11_wan26图生15秒1080P整链(self):
        img = _tmp_png(self)
        path, meta = self.gen("i2v", model="wan2.6-i2v", resolution="1080P",
                              duration=15, image=str(img))
        self.assertTrue(Path(path).exists())
        self.assertEqual(Path(path).stat().st_size, 40960)
        body = self.submit_body()
        self.assertTrue(body["input"]["img_url"].startswith("data:image/png;base64,"))
        self.assertEqual(body["parameters"]["duration"], 15)
        self.assertEqual(body["parameters"]["resolution"], "1080P")
        self.assertIs(body["parameters"]["prompt_extend"], False)
        self.assertNotIn("ratio", body["parameters"])
        self.assertEqual(meta["duration"], 15)

    def test_12_参考生720P竖屏换具体像素(self):
        self.gen("r2v", model="wan2.6-r2v", resolution="720P", aspect="9:16",
                 duration=12, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["parameters"]["size"], "720*1280")
        self.assertNotIn("resolution", body["parameters"])
        self.assertEqual(body["parameters"]["duration"], 10)
        self.assertTrue(body["input"]["reference_urls"][0].startswith("data:image/png;base64,"))
        self.assertIn("时长「12」→ 10 秒", "\n".join(self.logs))
        self.assertIn("参考生输出尺寸 720*1280", "\n".join(self.logs))

    def test_13_参考生1080P横屏像素(self):
        self.gen("r2v", model="wan2.6-r2v-flash", resolution="1080P", aspect="16:9",
                 duration=5, ref_image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["size"], "1920*1080")

    def test_14_参考生未知比例回16比9并留账(self):
        self.gen("r2v", model="wan2.6-r2v", resolution="720P", aspect="21:9",
                 duration=5, ref_image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["size"], "1280*720")
        self.assertIn("画面比例「21:9」→ 16:9", "\n".join(self.logs))

    def test_15_小写档位归一并留账(self):
        self.gen("i2v", model="wan2.6-i2v", resolution="720p", duration=6,
                 image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["parameters"]["resolution"], "720P")
        self.assertIn("分辨率「720p」→ 720P", "\n".join(self.logs))

    def test_16_中转不套官方档位(self):
        use_profile("https://%s" % RELAY_HOST, self, model="wan2.7-t2v",
                    provider="dashscope", protocol="dashscope")
        self.gen("t2v", model="wan2.7-t2v", resolution="480P", aspect="21:9", duration=3)
        body = self.submit_body()
        self.assertEqual(body["parameters"]["resolution"], "480P")
        self.assertEqual(body["parameters"]["ratio"], "21:9")
        self.assertEqual(body["parameters"]["duration"], 3)
        STUB.hits.clear()
        self.gen("r2v", model="wan2.6-r2v", resolution="720P", aspect="9:16",
                 duration=12, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["parameters"]["resolution"], "720P")
        self.assertNotIn("size", body["parameters"])
        self.assertEqual(body["parameters"]["duration"], 12)

    def test_17_官方未知模型原样放行(self):
        self.gen("i2v", model="wan9.9-future", resolution="123P", duration=9,
                 image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["parameters"]["resolution"], "123P")
        self.assertEqual(body["parameters"]["duration"], 9)

    def test_18_参考生空档位默认1080P横屏(self):
        self.gen("r2v", model="wan2.6-r2v", resolution="", aspect="9:16",
                 duration=5, ref_image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["size"], "1080*1920")

    # —— r65：wan2.7 图生 / 参考生的 media 数组形状（2026-11-08 官方两页）——

    def test_19_wan27图生走media数组(self):
        self.gen("i2v", model="wan2.7-i2v", resolution="720P", aspect="9:16",
                 duration=8, image=str(_tmp_png(self)))
        body = self.submit_body()
        media = body["input"]["media"]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["type"], "first_frame")
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("img_url", body["input"])
        self.assertEqual(body["parameters"]["resolution"], "720P")
        self.assertEqual(body["parameters"]["duration"], 8)
        self.assertIs(body["parameters"]["prompt_extend"], False)
        self.assertNotIn("ratio", body["parameters"])   # 比例跟首帧图，官方没有 ratio 格

    def test_20_wan27图生档位越界零请求(self):
        for res in ("480P", "2K"):
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("i2v", model="wan2.7-i2v", resolution=res,
                         duration=5, image=str(_tmp_png(self)))
            self.assertIn("不支持分辨率 %s" % res, str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_21_wan27图生提示词超限零请求(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="wan2.7-i2v", resolution="720P",
                     duration=5, prompt="猫" * 5001, image=str(_tmp_png(self)))
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_22_wan27图生小图发单前拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="wan2.7-i2v", resolution="720P",
                     duration=5, image=str(_tmp_png(self, (200, 200))))
        self.assertIn("边长 240–8000 px", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_23_wan27参考生ratio原生五档(self):
        self.gen("r2v", model="wan2.7-r2v", resolution="1080P", aspect="4:3",
                 duration=15, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        media = body["input"]["media"]
        self.assertEqual(media[0]["type"], "reference_image")
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("reference_urls", body["input"])
        self.assertEqual(body["parameters"]["ratio"], "4:3")
        self.assertEqual(body["parameters"]["resolution"], "1080P")
        self.assertNotIn("size", body["parameters"])   # size 是 2.6 的规矩
        self.assertEqual(body["parameters"]["duration"], 15)
        self.assertIs(body["parameters"]["prompt_extend"], False)  # 2.7 r2v 默认开，显式关

    def test_24_wan27参考生比例越档零请求(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="wan2.7-r2v", resolution="720P", aspect="21:9",
                     duration=5, ref_image=str(_tmp_png(self)))
        self.assertIn("不支持画面比例 21:9", str(cm.exception))
        self.assertIn("16:9 / 9:16 / 1:1 / 4:3 / 3:4", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_25_wan27参考生时长16收进15秒(self):
        self.gen("r2v", model="wan2.7-r2v", resolution="720P", aspect="9:16",
                 duration=16, ref_image=str(_tmp_png(self)))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 15)
        self.assertIn("时长「16」→ 15 秒", "\n".join(self.logs))

    def test_26_wan27快照别名同形状(self):
        self.gen("i2v", model="wan2.7-i2v-2026-04-25", resolution="1080P",
                 duration=5, image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "first_frame")
        self.assertEqual(body["parameters"]["resolution"], "1080P")

    def test_27_中转wan27保持用户原值与media形状(self):
        use_profile("https://%s" % RELAY_HOST, self, model="wan2.7-r2v",
                    provider="dashscope", protocol="dashscope")
        self.gen("r2v", model="wan2.7-r2v", resolution="480P", aspect="21:9",
                 duration=12, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        # 协议形状照发（media），但档位表不套官方：480P / 21:9 / 12 秒原样保留。
        self.assertEqual(body["input"]["media"][0]["type"], "reference_image")
        self.assertEqual(body["parameters"]["resolution"], "480P")
        self.assertEqual(body["parameters"]["ratio"], "21:9")
        self.assertEqual(body["parameters"]["duration"], 12)
        self.assertNotIn("size", body["parameters"])

    def test_28_wan26形状不回退(self):
        self.gen("i2v", model="wan2.6-i2v", resolution="720P", aspect="9:16",
                 duration=6, image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertIn("img_url", body["input"])
        self.assertNotIn("media", body["input"])
        self.assertNotIn("ratio", body["parameters"])

    # —— r66：HappyHorse 1.0 / 1.1 的 media 形状与档位（2026-11-08 官方三页）——

    def test_29_happyhorse图生走media且无prompt_extend(self):
        self.gen("i2v", model="happyhorse-1.1-i2v", resolution="1080P",
                 aspect="9:16", duration=8, image=str(_tmp_png(self)))
        body = self.submit_body()
        media = body["input"]["media"]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["type"], "first_frame")
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("img_url", body["input"])
        self.assertEqual(body["parameters"]["resolution"], "1080P")
        self.assertEqual(body["parameters"]["duration"], 8)
        self.assertNotIn("ratio", body["parameters"])        # 图生比例跟首帧
        self.assertNotIn("prompt_extend", body["parameters"])  # 三页都没有这一格
        self.assertIs(body["parameters"]["watermark"], False)

    def test_30_happyhorse图生图规零请求(self):
        cases = [
            ((200, 200), "PNG", ".png", "宽高都不小于 300 px"),
            ((1200, 400), "PNG", ".png", "1:2.5–2.5:1"),
            ((400, 400), "BMP", ".bmp", "只收 JPG / PNG / WebP"),
        ]
        for size, fmt, suffix, want in cases:
            img = _tmp_img(self, size, fmt, suffix)
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("i2v", model="happyhorse-1.1-i2v", resolution="720P",
                         duration=5, image=str(img))
            self.assertIn(want, str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_31_happyhorse图生3到15秒收口(self):
        self.gen("i2v", model="happyhorse-1.1-i2v", resolution="720P",
                 duration=2, image=str(_tmp_png(self)))
        self.assertIn("时长「2」→ 3 秒", "\n".join(self.logs))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 3)
        STUB.hits.clear()
        self.gen("i2v", model="happyhorse-1.1-i2v", resolution="720P",
                 duration=16, image=str(_tmp_png(self)))
        self.assertIn("时长「16」→ 15 秒", "\n".join(self.logs))
        self.assertEqual(self.submit_body()["parameters"]["duration"], 15)

    def test_32_happyhorse参考生media与九档比例(self):
        self.gen("r2v", model="happyhorse-1.1-r2v", resolution="720P",
                 aspect="9:21", duration=12, ref_image=str(_tmp_png(self, (500, 500))))
        body = self.submit_body()
        media = body["input"]["media"]
        self.assertEqual(media[0]["type"], "reference_image")
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("reference_urls", body["input"])
        self.assertEqual(body["parameters"]["ratio"], "9:21")
        self.assertEqual(body["parameters"]["resolution"], "720P")
        self.assertNotIn("size", body["parameters"])
        self.assertNotIn("prompt_extend", body["parameters"])

    def test_33_happyhorse参考生比例与短边零请求(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="happyhorse-1.1-r2v", resolution="720P",
                     aspect="16:10", duration=5, ref_image=str(_tmp_png(self, (500, 500))))
        self.assertIn("不支持画面比例 16:10", str(cm.exception))
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="happyhorse-1.1-r2v", resolution="720P",
                     duration=5, ref_image=str(_tmp_png(self, (300, 1000))))
        self.assertIn("短边不低于 400 px", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_34_happyhorse提示词双上限(self):
        # 5000 非中文 / 2500 中文：中文按 2 计。
        self.gen("t2v", model="happyhorse-1.1-t2v", resolution="720P",
                 duration=5, prompt="a" * 5000)
        self.assertEqual(len(self.submit_body()["input"]["prompt"]), 5000)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="happyhorse-1.1-t2v", resolution="720P",
                     duration=5, prompt="a" * 5001)
        self.assertIn("中文 2500 字或非中文 5000 字", str(cm.exception))
        with self.assertRaises(BV.VideoError):
            self.gen("t2v", model="happyhorse-1.1-t2v", resolution="720P",
                     duration=5, prompt="猫" * 2501)
        self.assertEqual(STUB.total, 0)
        self.gen("t2v", model="happyhorse-1.1-t2v", resolution="720P",
                 duration=5, prompt="猫" * 2500)   # 折合 5000 单位，正好放行
        self.assertEqual(len(self.submit_body()["input"]["prompt"]), 2500)

    def test_35_happyhorse文生不带prompt_extend且九档比例(self):
        self.gen("t2v", model="happyhorse-1.1-t2v", resolution="480P",
                 aspect="21:9", duration=5)
        body = self.submit_body()
        self.assertEqual(body["parameters"]["ratio"], "21:9")
        self.assertEqual(body["parameters"]["resolution"], "480P")
        self.assertNotIn("prompt_extend", body["parameters"])

    def test_36_happyhorse10同形状(self):
        self.gen("i2v", model="happyhorse-1.0-i2v", resolution="480P",
                 duration=5, image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "first_frame")
        self.assertNotIn("prompt_extend", body["parameters"])

    def test_37_中转happyhorse保持原值与media形状(self):
        use_profile("https://%s" % RELAY_HOST, self, model="happyhorse-1.1-r2v",
                    provider="dashscope", protocol="dashscope")
        self.gen("r2v", model="happyhorse-1.1-r2v", resolution="2K",
                 aspect="16:10", duration=20, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "reference_image")
        self.assertEqual(body["parameters"]["resolution"], "2K")
        self.assertEqual(body["parameters"]["ratio"], "16:10")
        self.assertEqual(body["parameters"]["duration"], 20)
        self.assertNotIn("size", body["parameters"])
        self.assertNotIn("prompt_extend", body["parameters"])

    def test_38_万相prompt_extend不回退(self):
        self.gen("t2v", model="wan2.7-t2v", resolution="720P", duration=5)
        self.assertIs(self.submit_body()["parameters"]["prompt_extend"], False)
        STUB.hits.clear()
        self.gen("r2v", model="wan2.6-r2v", resolution="720P", duration=5,
                 ref_image=str(_tmp_png(self)))
        self.assertNotIn("prompt_extend", self.submit_body()["parameters"])

    # —— r67：万相 3.0 全能参考（2026-11-08 官方 wan3-video-generation-api-reference）——

    def test_39_wan30文生七档与30秒收口(self):
        self.gen("t2v", model="wan3.0-video", resolution="480P",
                 aspect="21:9", duration=31)
        body = self.submit_body()
        self.assertNotIn("media", body["input"])
        p = body["parameters"]
        self.assertEqual(p["ratio"], "21:9")
        self.assertEqual(p["resolution"], "480P")
        self.assertEqual(p["duration"], 30)          # 2–30，31 收成 30
        self.assertIs(p["prompt_extend"], False)
        self.assertIs(p["watermark"], False)
        self.assertIn("时长「31」→ 30 秒", "\n".join(self.logs))

    def test_40_wan30图生media且不发ratio(self):
        self.gen("i2v", model="wan3.0-video", resolution="720P",
                 aspect="9:16", duration=8, image=str(_tmp_png(self)))
        body = self.submit_body()
        media = body["input"]["media"]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["type"], "first_frame")
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("img_url", body["input"])
        self.assertNotIn("ratio", body["parameters"])   # 图生比例跟首帧
        self.assertEqual(body["parameters"]["resolution"], "720P")
        self.assertEqual(body["parameters"]["duration"], 8)
        self.assertIs(body["parameters"]["prompt_extend"], False)

    def test_41_wan30参考生media与adaptive(self):
        self.gen("r2v", model="wan3.0-video-prime", resolution="1080P",
                 aspect="adaptive", duration=30, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "reference_image")
        self.assertNotIn("reference_urls", body["input"])
        p = body["parameters"]
        self.assertEqual(p["ratio"], "adaptive")
        self.assertEqual(p["resolution"], "1080P")
        self.assertEqual(p["duration"], 30)
        self.assertNotIn("size", p)
        self.assertIs(p["prompt_extend"], False)

    def test_42_wan30越档与超长零请求(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan3.0-video", resolution="2K", duration=5)
        self.assertIn("不支持分辨率 2K", str(cm.exception))
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan3.0-video", resolution="720P",
                     aspect="16:10", duration=5)
        self.assertIn("不支持画面比例 16:10", str(cm.exception))
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan3.0-video", resolution="720P", duration=5,
                     prompt="猫" * 20001)
        self.assertIn("提示词上限 20000 字符", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_43_wan30输入图零请求(self):
        # 与 2.7 同口径：边长 240–8000、比例 1:8–8:1；另加「PNG 不收透明通道」。
        cases = [
            (str(_tmp_png(self, (200, 200))), "边长 240–8000 px"),
            (str(_tmp_png(self, (2400, 240))), "1:8–8:1"),
            (str(_tmp_rgba(self)), "透明通道"),
        ]
        for img, want in cases:
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("i2v", model="wan3.0-video", resolution="720P",
                         duration=5, image=img)
            self.assertIn(want, str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_44_中转wan30保持原值与media形状(self):
        use_profile("https://%s" % RELAY_HOST, self, model="wan3.0-video",
                    provider="dashscope", protocol="dashscope")
        self.gen("r2v", model="wan3.0-video", resolution="2K",
                 aspect="16:10", duration=35, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "reference_image")
        p = body["parameters"]
        self.assertEqual(p["resolution"], "2K")
        self.assertEqual(p["ratio"], "16:10")
        self.assertEqual(p["duration"], 35)
        self.assertNotIn("size", p)
        self.assertIs(p["prompt_extend"], False)

    def test_45_wan27比例五档不回退(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="wan2.7-r2v", resolution="720P",
                     aspect="21:9", duration=5, ref_image=str(_tmp_png(self)))
        self.assertIn("不支持画面比例 21:9", str(cm.exception))
        self.assertIn("16:9 / 9:16 / 1:1 / 4:3 / 3:4", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_46_wan26形状不回退(self):
        self.gen("i2v", model="wan2.6-i2v", resolution="720P", duration=5,
                 image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertIn("img_url", body["input"])
        self.assertNotIn("media", body["input"])
        STUB.hits.clear()
        self.gen("r2v", model="wan2.6-r2v", resolution="720P",
                 aspect="9:16", duration=5, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertIn("reference_urls", body["input"])
        self.assertNotIn("media", body["input"])
        self.assertEqual(body["parameters"]["size"], "720*1280")
        self.assertNotIn("ratio", body["parameters"])

    def test_47_wan30prime同形状(self):
        self.gen("i2v", model="wan3.0-video-prime", resolution="480P",
                 duration=2, image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "first_frame")
        self.assertEqual(body["parameters"]["duration"], 2)   # 下限 2 秒合法
        self.assertIs(body["parameters"]["prompt_extend"], False)

    # —— r68：阿里云百炼的可灵 Kling v3（2026-11-08 官方 kling-video-generation-api-reference）——

    def test_48_可灵turbo文生mode与aspect_ratio(self):
        self.gen("t2v", model="kling/kling-v3-turbo-video-generation",
                 resolution="720P", aspect="9:16", duration=5)
        body = self.submit_body()
        self.assertEqual(body["model"], "kling/kling-v3-turbo-video-generation")
        self.assertNotIn("media", body["input"])
        p = body["parameters"]
        self.assertEqual(p["mode"], "std")            # 720P → std
        self.assertEqual(p["aspect_ratio"], "9:16")
        self.assertEqual(p["duration"], 5)
        self.assertIs(p["watermark"], False)
        # 可灵参数表没有这几格，一个也不许夹带
        for k in ("resolution", "ratio", "prompt_extend", "size", "audio", "negative_prompt"):
            self.assertNotIn(k, p)
        self.assertEqual(self.submits(), 1)

    def test_49_可灵越档与缺比例零请求(self):
        cases = [
            (dict(kind="t2v", model="kling/kling-v3-turbo-video-generation",
                  resolution="4K", aspect="16:9"), "不支持分辨率 4K"),
            (dict(kind="t2v", model="kling/kling-v3-video-generation",
                  resolution="720P", aspect="4:3"), "不支持画面比例 4:3"),
            (dict(kind="t2v", model="kling/kling-v3-omni-video-generation",
                  resolution="720P", aspect=""), "必须给画面比例"),
        ]
        for kw, want in cases:
            with self.assertRaises(BV.VideoError) as cm:
                self.gen(duration=5, **kw)
            self.assertIn(want, str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_50_可灵提示词2500字(self):
        self.gen("t2v", model="kling/kling-v3-video-generation", resolution="720P",
                 aspect="16:9", duration=5, prompt="猫" * 2500)
        self.assertEqual(self.submits(), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="kling/kling-v3-video-generation", resolution="720P",
                     aspect="16:9", duration=5, prompt="猫" * 2501)
        self.assertIn("提示词上限 2500 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_51_可灵图生first_frame与mode(self):
        self.gen("i2v", model="kling/kling-v3-video-generation", resolution="1080P",
                 aspect="9:16", duration=8, image=str(_tmp_png(self)))
        body = self.submit_body()
        media = body["input"]["media"]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["type"], "first_frame")
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("img_url", body["input"])
        p = body["parameters"]
        self.assertEqual(p["mode"], "pro")            # 1080P → pro
        self.assertEqual(p["duration"], 8)
        self.assertNotIn("aspect_ratio", p)           # 图生比例跟首帧
        self.assertNotIn("resolution", p)

    def test_52_可灵输入图零请求(self):
        cases = [
            (str(_tmp_png(self, (200, 200))), "边长 300–8000 px"),
            (str(_tmp_png(self, (1000, 300))), "1:2.5–2.5:1"),
            (str(_tmp_rgba(self)), "透明通道"),
        ]
        for img, want in cases:
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("i2v", model="kling/kling-v3-video-generation",
                         resolution="720P", duration=5, image=img)
            self.assertIn(want, str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_53_可灵omni参考生refer角色与4K(self):
        self.gen("r2v", model="kling/kling-v3-omni-video-generation",
                 resolution="4K", aspect="1:1", duration=16,
                 ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        media = body["input"]["media"]
        self.assertEqual(media[0]["type"], "refer")
        self.assertNotIn("reference_urls", body["input"])
        p = body["parameters"]
        self.assertEqual(p["mode"], "4k")
        self.assertEqual(p["aspect_ratio"], "1:1")
        self.assertEqual(p["duration"], 15)           # 3–15，16 收成 15
        self.assertNotIn("size", p)
        self.assertNotIn("ratio", p)
        self.assertNotIn("prompt_extend", p)
        self.assertIn("时长「16」→ 15 秒", "\n".join(self.logs))

    def test_54_中转可灵保持原值与形状(self):
        use_profile("https://%s" % RELAY_HOST, self, model="kling/kling-v3-omni-video-generation",
                    provider="dashscope", protocol="dashscope")
        self.gen("r2v", model="kling/kling-v3-omni-video-generation",
                 resolution="2K", aspect="4:3", duration=20,
                 ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "refer")
        p = body["parameters"]
        self.assertEqual(p["mode"], "2K")             # 表外档位原样转发，不套官方表
        self.assertEqual(p["aspect_ratio"], "4:3")
        self.assertEqual(p["duration"], 20)
        self.assertNotIn("resolution", p)
        self.assertNotIn("size", p)
        self.assertNotIn("prompt_extend", p)

    # —— r69：百炼托管的 MiniMax H3（2026-11-08 官方 minimax-video-generation-api-reference）——

    def test_55_h3文生形状(self):
        self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="768P",
                 aspect="9:16", duration=10)
        body = self.submit_body()
        self.assertEqual(body["model"], "MiniMax/MiniMax-H3")
        self.assertNotIn("media", body["input"])
        p = body["parameters"]
        self.assertEqual(p["resolution"], "768P")
        self.assertEqual(p["ratio"], "9:16")
        self.assertEqual(p["duration"], 10)
        self.assertIs(p["watermark"], False)
        # H3 的参数表只有 resolution / ratio / duration / watermark，别家的格子一概不发。
        for k in ("prompt_extend", "size", "mode", "aspect_ratio", "audio"):
            self.assertNotIn(k, p)
        self.assertEqual(self.submits(), 1)

    def test_56_h3分辨率收口与越档(self):
        # 未填 → 768P（官方必选，标准档是 768P）
        self.gen("t2v", model="MiniMax/MiniMax-H3", aspect="16:9", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["resolution"], "768P")
        self.assertIn("未填」→ 768P", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        # 应用默认 720p → 768P，并留账
        self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="720p",
                 aspect="16:9", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["resolution"], "768P")
        self.assertIn("720p」→ 768P", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        for res in ("1080P", "480P", "4K"):
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("t2v", model="MiniMax/MiniMax-H3", resolution=res,
                         aspect="16:9", duration=5)
            self.assertIn("只收 768P / 2K", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_57_h3时长4到15(self):
        self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="2K",
                 aspect="1:1", duration=3)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 4)
        self.assertIn("时长「3」→ 4 秒", "\n".join(self.logs))
        STUB.hits.clear()
        self.logs.clear()
        self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="2K",
                 aspect="1:1", duration=16)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 15)
        self.assertIn("时长「16」→ 15 秒", "\n".join(self.logs))

    def test_58_h3提示词7000字(self):
        self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="768P",
                 aspect="16:9", duration=5, prompt="猫" * 7000)
        self.assertEqual(self.submits(), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="768P",
                     aspect="16:9", duration=5, prompt="猫" * 7001)
        self.assertIn("提示词上限 7000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_59_h3文生比例必填且不能adaptive(self):
        self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="768P", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["ratio"], "16:9")
        self.assertIn("未填」→ 16:9", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="768P",
                     aspect="adaptive", duration=5)
        self.assertIn("不支持画面比例 adaptive", str(cm.exception))
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="MiniMax/MiniMax-H3", resolution="768P",
                     aspect="9:21", duration=5)
        self.assertIn("不支持画面比例 9:21", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_60_h3图生参考生官方拦下(self):
        # 官方页图片只写「支持 HTTP 或 HTTPS 协议」；本地图是 data URI，本版不接这两种用法。
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="MiniMax/MiniMax-H3", resolution="768P",
                     duration=5, image=str(_tmp_png(self)))
        self.assertIn("只收公网 http(s) 地址", str(cm.exception))
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="MiniMax/MiniMax-H3", resolution="768P",
                     aspect="16:9", duration=5, ref_image=str(_tmp_png(self)))
        self.assertIn("只收公网 http(s) 地址", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_61_h3中转保留原值并换参考图角色(self):
        use_profile("https://%s" % RELAY_HOST, self, model="MiniMax/MiniMax-H3",
                    provider="dashscope", protocol="dashscope")
        self.gen("r2v", model="MiniMax/MiniMax-H3", resolution="1080P",
                 aspect="4:3", duration=20, ref_image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertEqual(body["input"]["media"][0]["type"], "image_url")
        p = body["parameters"]
        self.assertEqual(p["resolution"], "1080P")    # 中转不套官方档位
        self.assertEqual(p["ratio"], "4:3")
        self.assertEqual(p["duration"], 20)
        self.assertNotIn("prompt_extend", p)
        self.assertNotIn("size", p)

    # —— r70：百炼托管的 Vidu 文生（2026-11-08 官方 vidu-text-to-video-api-reference）——

    def test_62_vidu文生形状与size表(self):
        self.gen("t2v", model="vidu/viduq3-turbo_text2video", resolution="1080P",
                 aspect="4:3", duration=8)
        body = self.submit_body()
        self.assertEqual(body["model"], "vidu/viduq3-turbo_text2video")
        self.assertNotIn("media", body["input"])
        p = body["parameters"]
        self.assertEqual(p["resolution"], "1080P")
        self.assertEqual(p["size"], "1920*1440")       # 官方 size 表 1080P 的 4:3
        self.assertEqual(p["duration"], 8)
        self.assertIs(p["watermark"], False)
        # Vidu 参数表没有 ratio / prompt_extend / mode / audio，一概不发。
        for k in ("ratio", "aspect_ratio", "prompt_extend", "mode", "audio"):
            self.assertNotIn(k, p)
        self.assertEqual(self.submits(), 1)

    def test_63_vidu分辨率补档与越档(self):
        # 未填 → 720P（官方默认档），比例未填补 16:9 并写进 size
        self.gen("t2v", model="vidu/viduq3-pro_text2video", duration=5)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["resolution"], "720P")
        self.assertEqual(p["size"], "1280*720")
        log = "\n".join(self.logs)
        self.assertIn("未填」→ 720P", log)
        self.assertIn("未填」→ 16:9", log)
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        # 小写档位收成大写并留账
        self.gen("t2v", model="vidu/viduq3-pro_text2video", resolution="1080p",
                 aspect="9:16", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["resolution"], "1080P")
        self.assertIn("1080p」→ 1080P", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        for res in ("480P", "2K", "4K"):
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("t2v", model="vidu/viduq3-pro_text2video", resolution=res,
                         aspect="16:9", duration=5)
            self.assertIn("只收 540P / 720P / 1080P", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_64_vidu时长按型号(self):
        self.gen("t2v", model="vidu/viduq3-turbo_text2video", resolution="720P",
                 aspect="16:9", duration=17)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 16)
        self.assertIn("时长「17」→ 16 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        self.gen("t2v", model="vidu/viduq3-turbo_text2video", resolution="720P",
                 aspect="16:9", duration=-1)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 1)
        self.assertIn("时长「-1」→ 1 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        # q2 只到 10 秒：16 收成 10
        self.gen("t2v", model="vidu/viduq2_text2video", resolution="720P",
                 aspect="16:9", duration=16)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 10)
        self.assertIn("时长「16」→ 10 秒", "\n".join(self.logs))

    def test_65_vidu提示词5000字(self):
        self.gen("t2v", model="vidu/viduq2_text2video", resolution="720P",
                 aspect="16:9", duration=5, prompt="猫" * 5000)
        self.assertEqual(self.submits(), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="vidu/viduq2_text2video", resolution="720P",
                     aspect="16:9", duration=5, prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_66_vidu比例五档与越档(self):
        self.gen("t2v", model="vidu/viduq3-pro_text2video", resolution="720P",
                 aspect="3:4", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["size"], "960*1280")
        STUB.hits.clear()
        STUB.total = 0
        for aspect in ("adaptive", "9:21", "21:9"):
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("t2v", model="vidu/viduq3-pro_text2video",
                         resolution="720P", aspect=aspect, duration=5)
            self.assertIn("不支持画面比例 %s" % aspect, str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_67_vidu图生参考生官方拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="vidu/viduq3-pro_img2video", resolution="720P",
                     duration=5, image=str(_tmp_png(self)))
        self.assertIn("只收公网 http(s) 地址", str(cm.exception))
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="vidu/viduq3_reference2video", resolution="720P",
                     aspect="16:9", duration=5, ref_image=str(_tmp_png(self)))
        self.assertIn("只收公网 http(s) 地址", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_68_vidu中转保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="vidu/viduq3-turbo_text2video",
                    provider="dashscope", protocol="dashscope")
        self.gen("t2v", model="vidu/viduq3-turbo_text2video", resolution="2K",
                 aspect="4:3", duration=20, prompt="猫" * 6000)
        body = self.submit_body()
        p = body["parameters"]
        self.assertEqual(p["resolution"], "2K")        # 中转不套官方档位
        self.assertEqual(p["duration"], 20)
        self.assertNotIn("size", p)                     # 表外档位不硬换算
        self.assertNotIn("ratio", p)                    # 形状仍是 Vidu（没有 ratio 格）
        self.assertNotIn("prompt_extend", p)
        self.assertEqual(self.submits(), 1)


    def test_69_vidu图生公网地址整链(self):
        self.gen("i2v", model="vidu/viduq3-pro_img2video", resolution="1080P",
                 duration=6, image="https://cdn.example.com/frame.png")
        body = self.submit_body()
        self.assertEqual(body["model"], "vidu/viduq3-pro_img2video")
        self.assertEqual(body["input"]["media"],
                         [{"type": "image", "url": "https://cdn.example.com/frame.png"}])
        self.assertEqual(body["parameters"],
                         {"duration": 6, "resolution": "1080P", "watermark": False})
        p = body["parameters"]
        self.assertNotIn("size", p)          # 图生比例跟首帧，不发 size
        self.assertNotIn("ratio", p)
        self.assertNotIn("prompt_extend", p)
        self.assertNotIn("audio", p)

    def test_70_vidu图生默认分辨率与比例不发送(self):
        self.gen("i2v", model="vidu/viduq3-pro_img2video", duration=6,
                 aspect="9:16", image="https://cdn.example.com/frame.png")
        p = self.submit_body()["parameters"]
        self.assertEqual(p["resolution"], "720P")
        self.assertNotIn("size", p)
        log = "\n".join(self.logs)
        self.assertIn("未填」→ 720P", log)
        self.assertIn("画面比例「9:16」不发送", log)

    def test_71_vidu图生fast档与时长(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="vidu/viduq3-pro-fast_img2video",
                     resolution="540P", duration=5,
                     image="https://cdn.example.com/frame.png")
        self.assertIn("只收 720P / 1080P", str(cm.exception))
        self.assertEqual(STUB.total, 0)
        self.gen("i2v", model="vidu/viduq2-turbo_img2video", resolution="540P",
                 duration=16, image="https://cdn.example.com/frame.png")
        self.assertEqual(self.submit_body()["parameters"]["duration"], 10)
        self.assertIn("时长「16」→ 10 秒", "\n".join(self.logs))

    def test_72_vidu图生本地图拦下且说清改法(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="vidu/viduq3-pro_img2video", resolution="720P",
                     duration=5, image=str(_tmp_png(self)))
        msg = str(cm.exception)
        self.assertIn("只收公网 http(s) 地址", msg)
        self.assertIn("请先把图片放到公网可访问的地址", msg)
        self.assertEqual(STUB.total, 0)

    def test_73_vidu图生提示词上限(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="vidu/viduq3-pro_img2video", resolution="720P",
                     duration=5, image="https://cdn.example.com/frame.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_74_vidu参考生公网地址与size(self):
        self.gen("r2v", model="vidu/viduq3-mix_reference2video", resolution="720P",
                 aspect="4:3", duration=8,
                 ref_image="https://cdn.example.com/ref.png")
        body = self.submit_body()
        self.assertEqual(body["input"]["media"],
                         [{"type": "image", "url": "https://cdn.example.com/ref.png"}])
        p = body["parameters"]
        self.assertEqual(p["resolution"], "720P")
        self.assertEqual(p["size"], "1280*960")
        self.assertEqual(p["duration"], 8)
        self.assertNotIn("ratio", p)
        self.assertNotIn("prompt_extend", p)

    def test_75_vidu参考生drama默认1080P且只两比例(self):
        self.gen("r2v", model="vidu/viduq3-drama_reference2video", duration=6,
                 ref_image="https://cdn.example.com/ref.png")
        p = self.submit_body()["parameters"]
        self.assertEqual(p["resolution"], "1080P")
        self.assertEqual(p["size"], "1920*1080")
        log = "\n".join(self.logs)
        self.assertIn("未填」→ 1080P", log)
        self.assertIn("未填」→ 16:9", log)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="vidu/viduq3-drama_reference2video",
                     resolution="720P", aspect="4:3", duration=6,
                     ref_image="https://cdn.example.com/ref.png")
        self.assertIn("不支持画面比例 4:3", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_76_vidu参考生按型号收时长(self):
        self.gen("r2v", model="vidu/viduq3-ad_reference2video", resolution="720P",
                 aspect="16:9", duration=2,
                 ref_image="https://cdn.example.com/ref.png")
        self.assertEqual(self.submit_body()["parameters"]["duration"], 3)
        self.assertIn("时长「2」→ 3 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        self.gen("r2v", model="vidu/viduq3-drama_reference2video", resolution="720P",
                 aspect="16:9", duration=1,
                 ref_image="https://cdn.example.com/ref.png")
        self.assertEqual(self.submit_body()["parameters"]["duration"], 2)
        self.assertIn("时长「1」→ 2 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        self.gen("r2v", model="vidu/viduq2_reference2video", resolution="720P",
                 aspect="16:9", duration=16,
                 ref_image="https://cdn.example.com/ref.png")
        self.assertEqual(self.submit_body()["parameters"]["duration"], 10)
        self.assertIn("时长「16」→ 10 秒", "\n".join(self.logs))

    def test_77_vidu参考生越档与本地图拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="vidu/viduq3_reference2video", resolution="2K",
                     aspect="16:9", duration=5,
                     ref_image="https://cdn.example.com/ref.png")
        self.assertIn("只收 540P / 720P / 1080P", str(cm.exception))
        self.assertEqual(STUB.total, 0)
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="vidu/viduq3_reference2video", resolution="720P",
                     aspect="16:9", duration=5, ref_image=str(_tmp_png(self)))
        self.assertIn("只收公网 http(s) 地址", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_78_h3图生公网地址(self):
        url = "https://cdn.example.com/h3.png"
        self.gen("i2v", model="MiniMax/MiniMax-H3", resolution="768P",
                 duration=6, aspect="9:16", image=url)
        body = self.submit_body()
        self.assertEqual(body["input"]["media"], [{"type": "first_frame", "url": url}])
        p = body["parameters"]
        self.assertEqual(p["resolution"], "768P")
        self.assertEqual(p["duration"], 6)
        self.assertNotIn("ratio", p)          # 图生恒按首帧比例
        self.assertNotIn("prompt_extend", p)
        self.assertIn("画面比例「9:16」不发送", "\n".join(self.logs))

    def test_79_h3参考生公网地址与时长收口(self):
        url = "https://cdn.example.com/h3-ref.png"
        self.gen("r2v", model="MiniMax/MiniMax-H3", resolution="2K", aspect="9:16",
                 duration=16, ref_image=url)
        body = self.submit_body()
        self.assertEqual(body["input"]["media"], [{"type": "image_url", "url": url}])
        p = body["parameters"]
        self.assertEqual(p["resolution"], "2K")
        self.assertEqual(p["ratio"], "9:16")
        self.assertEqual(p["duration"], 15)
        self.assertNotIn("prompt_extend", p)
        self.assertIn("时长「16」→ 15 秒", "\n".join(self.logs))

    def test_80_百炼公网图只拦官方端点(self):
        # 官方端点：本地图发单前拦下
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="MiniMax/MiniMax-H3", resolution="768P",
                     duration=6, image=str(_tmp_png(self)))
        self.assertIn("只收公网 http(s) 地址", str(cm.exception))
        self.assertEqual(STUB.total, 0)
        # 中转：同一模型名保留原值，本地图照旧以 data URI 送
        use_profile("https://%s" % RELAY_HOST, self,
                    model="MiniMax/MiniMax-H3", provider="dashscope",
                    protocol="dashscope")
        self.gen("i2v", model="MiniMax/MiniMax-H3", resolution="2K", duration=20,
                 image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertTrue(body["input"]["media"][0]["url"].startswith(
            "data:image/png;base64,"))
        self.assertEqual(body["parameters"]["resolution"], "2K")
        self.assertEqual(body["parameters"]["duration"], 20)

    # —— r72：百炼托管的 PixVerse / 爱诗（2026-11-08 官方 t2v / i2v / r2v 三页）——

    def test_81_pixverse文生c1形状与size表(self):
        self.gen("t2v", model="pixverse/pixverse-c1-t2v", resolution="1080P",
                 aspect="4:3", duration=8)
        body = self.submit_body()
        self.assertEqual(body["model"], "pixverse/pixverse-c1-t2v")
        self.assertNotIn("media", body["input"])
        p = body["parameters"]
        self.assertEqual(p["size"], "1664*1248")      # 官方 c1/v6 表 1080P 的 4:3
        self.assertEqual(p["duration"], 8)
        self.assertIs(p["watermark"], False)
        # 参数表没有 resolution / ratio / prompt_extend / mode / audio。
        for k in ("resolution", "ratio", "aspect_ratio", "prompt_extend", "mode", "audio"):
            self.assertNotIn(k, p)
        self.assertEqual(self.submits(), 1)

    def test_82_pixverse文生v56五档比例与像素表(self):
        self.gen("t2v", model="pixverse/pixverse-v5.6-t2v", resolution="720P",
                 aspect="4:3", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["size"], "1280*960")
        STUB.hits.clear()
        STUB.total = 0
        self.gen("t2v", model="pixverse/pixverse-v5.6-t2v", resolution="1080P",
                 aspect="1:1", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["size"], "1808*1808")
        STUB.hits.clear()
        STUB.total = 0
        for aspect in ("3:2", "2:3", "21:9"):
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("t2v", model="pixverse/pixverse-v5.6-t2v",
                         resolution="720P", aspect=aspect, duration=5)
            self.assertIn("不支持画面比例 %s" % aspect, str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_83_pixverse文生默认分辨率与比例(self):
        self.gen("t2v", model="pixverse/pixverse-v6-t2v", duration=5)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["size"], "1280*720")
        log = "\n".join(self.logs)
        self.assertIn("未填」→ 720P", log)
        self.assertIn("未填」→ 16:9", log)

    def test_84_pixverse越档分辨率与提示词(self):
        for res in ("480P", "2K", "4K"):
            with self.assertRaises(BV.VideoError) as cm:
                self.gen("t2v", model="pixverse/pixverse-c1-t2v", resolution=res,
                         aspect="16:9", duration=5)
            self.assertIn("只收 360P / 540P / 720P / 1080P", str(cm.exception))
        self.assertEqual(STUB.total, 0)
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/pixverse-v6-t2v", resolution="720P",
                     aspect="16:9", duration=5, prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)
        # v5.6 只有 2048 字：2048 整链通过，2049 拦下。
        self.gen("t2v", model="pixverse/pixverse-v5.6-t2v", resolution="720P",
                 aspect="16:9", duration=5, prompt="猫" * 2048)
        self.assertEqual(self.submits(), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/pixverse-v5.6-t2v", resolution="720P",
                     aspect="16:9", duration=5, prompt="猫" * 2049)
        self.assertIn("提示词上限 2048 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_85_pixverse时长按型号与档位(self):
        self.gen("t2v", model="pixverse/pixverse-c1-t2v", resolution="720P",
                 aspect="16:9", duration=16)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 15)
        self.assertIn("时长「16」→ 15 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        # v5.6：720P 可选 5 / 8 / 10，7 秒收成 8。
        self.gen("t2v", model="pixverse/pixverse-v5.6-t2v", resolution="720P",
                 aspect="16:9", duration=7)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 8)
        self.assertIn("只收 5 / 8 / 10 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        # v5.6 1080P 去掉 10 秒：10 秒收成 8。
        self.gen("t2v", model="pixverse/pixverse-v5.6-t2v", resolution="1080P",
                 aspect="16:9", duration=10)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 8)
        self.assertIn("只收 5 / 8 秒", "\n".join(self.logs))

    def test_86_pixverse图生形状与公网地址(self):
        url = "https://cdn.example.com/frame.png"
        self.gen("i2v", model="pixverse/pixverse-v6-it2v", resolution="1080P",
                 duration=6, aspect="9:16", image=url)
        body = self.submit_body()
        self.assertEqual(body["input"]["media"], [{"type": "image_url", "url": url}])
        p = body["parameters"]
        self.assertEqual(p["resolution"], "1080P")
        self.assertEqual(p["duration"], 6)
        for k in ("size", "ratio", "aspect_ratio", "prompt_extend", "mode"):
            self.assertNotIn(k, p)
        self.assertIn("不发送", "\n".join(self.logs))

    def test_87_pixverse图生本地图拦下_中转保留原值(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="pixverse/pixverse-v6-it2v", resolution="720P",
                     duration=5, image=str(_tmp_png(self)))
        msg = str(cm.exception)
        self.assertIn("只收公网 http(s) 地址", msg)
        self.assertIn("请先把图片放到公网可访问的地址", msg)
        self.assertEqual(STUB.total, 0)
        use_profile("https://%s" % RELAY_HOST, self,
                    model="pixverse/pixverse-v6-it2v", provider="dashscope",
                    protocol="dashscope")
        self.gen("i2v", model="pixverse/pixverse-v6-it2v", resolution="2K",
                 duration=20, image=str(_tmp_png(self)))
        body = self.submit_body()
        self.assertTrue(body["input"]["media"][0]["url"].startswith(
            "data:image/png;base64,"))
        self.assertEqual(body["input"]["media"][0]["type"], "image_url")
        self.assertEqual(body["parameters"]["resolution"], "2K")
        self.assertEqual(body["parameters"]["duration"], 20)

    def test_88_pixverse参考生size与omni形状(self):
        url = "https://cdn.example.com/ref.png"
        self.gen("r2v", model="pixverse/pixverse-c1-r2v", resolution="720P",
                 aspect="4:3", duration=8, ref_image=url)
        body = self.submit_body()
        self.assertEqual(body["input"]["media"], [{"type": "image_url", "url": url}])
        self.assertEqual(body["parameters"]["size"], "1108*832")
        self.assertNotIn("aspect_ratio", body["parameters"])
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        self.gen("r2v", model="pixverse/pixverse-v6-r2v-omni", resolution="720P",
                 aspect="auto", duration=6, ref_image=url)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["resolution"], "720P")
        self.assertEqual(p["aspect_ratio"], "auto")
        self.assertNotIn("size", p)
        self.assertNotIn("prompt_extend", p)

    def test_89_pixverse_omni默认auto与各档比例(self):
        url = "https://cdn.example.com/ref.png"
        self.gen("r2v", model="pixverse/pixverse-v6-r2v-omni", resolution="720P",
                 duration=6, ref_image=url)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["aspect_ratio"], "auto")
        self.assertIn("未填」→ auto", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.logs.clear()
        # omni 九档比例：21:9 在册，4:5 不在册。
        self.gen("r2v", model="pixverse/pixverse-v6-r2v-omni", resolution="720P",
                 aspect="21:9", duration=6, ref_image=url)
        self.assertEqual(self.submit_body()["parameters"]["aspect_ratio"], "21:9")
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="pixverse/pixverse-v6-r2v-omni", resolution="720P",
                     aspect="4:5", duration=6, ref_image=url)
        self.assertIn("不支持画面比例 4:5", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_90_pixverse中转保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="pixverse/pixverse-v6-t2v", provider="dashscope",
                    protocol="dashscope")
        self.gen("t2v", model="pixverse/pixverse-v6-t2v", resolution="2K",
                 aspect="4:3", duration=20, prompt="猫" * 6000)
        body = self.submit_body()
        p = body["parameters"]
        self.assertEqual(p["duration"], 20)           # 中转不套官方档位
        self.assertNotIn("size", p)                    # 表外档位不硬换算
        self.assertNotIn("resolution", p)
        self.assertNotIn("ratio", p)
        self.assertNotIn("prompt_extend", p)
        self.assertEqual(self.submits(), 1)


    def test_91_wan26文生size像素与档位(self):
        # 官方 legacy 文生页只收 size：发档位名会被当没填、按 1920*1080 出片。
        self.gen("t2v", model="wan2.6-t2v", resolution="1080P",
                 aspect="4:3", duration=8)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["size"], "1632*1248")
        self.assertEqual(p["duration"], 8)
        self.assertIs(p["watermark"], False)
        for k in ("resolution", "ratio", "mode", "audio"):
            self.assertNotIn(k, p)
        STUB.hits.clear()
        STUB.total = 0
        self.gen("t2v", model="wan2.6-t2v", resolution="720P",
                 aspect="9:16", duration=5)
        self.assertEqual(self.submit_body()["parameters"]["size"], "720*1280")
        STUB.hits.clear()
        STUB.total = 0
        self.gen("t2v", model="wan2.6-t2v", resolution="720P",
                 aspect="16:9", duration=1)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 2)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan2.6-t2v", resolution="480P",
                     aspect="16:9", duration=5)
        self.assertIn("不支持分辨率 480P", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_92_wan26文生时长与提示词上限(self):
        self.gen("t2v", model="wan2.6-t2v", resolution="720P",
                 aspect="16:9", duration=16)
        self.assertEqual(self.submit_body()["parameters"]["duration"], 15)
        log = "\n".join(self.logs)
        self.assertIn("时长「16」→ 15 秒", log)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan2.6-t2v", resolution="720P",
                     aspect="16:9", prompt="猫" * 1501)
        self.assertIn("提示词上限 1500 字符", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_93_wan25文生三档与480P比例表(self):
        self.gen("t2v", model="wan2.5-t2v-preview", resolution="480P",
                 aspect="1:1", duration=6)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["size"], "624*624")
        self.assertEqual(p["duration"], 5)        # 官方只收 5 / 10 秒
        STUB.hits.clear()
        STUB.total = 0
        self.gen("t2v", model="wan2.5-t2v-preview", resolution="720P",
                 aspect="4:3", duration=9)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["size"], "1088*832")
        self.assertEqual(p["duration"], 10)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan2.5-t2v-preview", resolution="480P",
                     aspect="4:3", duration=5)
        self.assertIn("不支持画面比例 4:3", str(cm.exception))
        self.assertIn("16:9 / 9:16 / 1:1", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_94_wan26文生中转保留旧形状(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="wan2.6-t2v", provider="dashscope",
                    protocol="dashscope")
        self.gen("t2v", model="wan2.6-t2v", resolution="2K",
                 aspect="21:9", duration=30)
        p = self.submit_body()["parameters"]
        self.assertEqual(p["resolution"], "2K")   # 中转不套官方档位
        self.assertEqual(p["ratio"], "21:9")
        self.assertEqual(p["duration"], 30)
        self.assertNotIn("size", p)               # 不把表外档位硬换算
        self.assertEqual(self.submits(), 1)


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
