#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_crun_rules.py —— Crun 聚合站「各模型分辨率 / 时长 / 比例 / 提示词」的离线桩。

2026-11-08 逐页核对 docs.crun.ai 的 OpenAPI JSON：
  · seedance2-5 三条腿 4–30 秒、480p / 720p / 1080p；图生比例只收 auto（跟着首帧走）；
  · seedance2-0-fast 三条腿 4–15 秒、只 480p / 720p；
  · seedance2-0-mini 三条腿与 fast 同形（4–15 秒、480p / 720p、七档比例），
    但参考生没有 -1 自动时长档；
  · veo3-1 / -fast / -lite 文/图生只收 4 / 6 / 8 秒、720p / 1080p / 4k、提示词 5000 字；
  · veo 的参考生（fast / lite）固定 8 秒，图片字段叫 img_urls；
  · kling v3 omni 文/参考生 3–15 秒任意整数、720p / 1080p / 4k、提示词 2500 字，
    参考生比例多一个 auto；图生页没有 aspect_ratio，发单时整格不发。
  · kling o1 只 720p / 1080p：文/图生 5 / 10 秒，图生没有 aspect_ratio，
    参考生 3–10 秒且不带参考视频时 auto 不合法。
  · sora2 / sora2-pro 同一个模型兼文生与图生：文档没有 resolution 格（整格不发）；
    比例只 16:9 / 9:16（默认 16:9，图生不补 auto）；时长只 4 / 8 / 12 秒；提示词 10000 字。
  · kling v4-f2v 首帧→视频：3–30 秒、720p / 1080p、8000 字；首帧字段是 first_url
    （不是 img_urls）；带帧图时文档写明 aspect_ratio 被忽略，所以整格不发。
  · kling v4-r2v 参考生：3–30 秒、720p / 1080p、三档比例、8000 字；
    图片字段是 img_urls（不是 reference_images）。
  · grok-imagine/t2v 与 /i2v：6–30 秒任意整数、480p / 720p / 1080p、五档比例、
    5000 字；图生单图按首帧定比例，aspect_ratio 整格不发。
  · grok-imagine-video-1.5-preview 与 -official（2026-11-09 核对）：两条都是图生、
    1–15 秒任意整数、480p / 720p / 1080p、4096 字；img_urls 1–7 张（1080p 只收 1 张）；
    单图时比例无效，aspect_ratio 整格不发。
  · veo3-1 fast / lite 六条腿（2026-11-09 复核 fast-text-to-video 与 lite-image-to-video）：
    模型名各自独立、档位与基础档同形；本轮把六条腿补进目录，发单形状不变。
  · gemini-omni / gemini-omni-flash-1-1（2026-11-09 核对）：4 / 6 / 8 / 10 秒、
    比例只 16:9 / 9:16、20000 字；基础版 720p / 1080p / 4k，Flash 多一档 360p；
    基础版 img_urls 只有参考图语义，只挂文生 / 参考生；Flash 的 mode=image / reference
    分别对应图生 / 参考生，文生整格不发。
  · vidu/q4-preview-i2v 与 -r2v（2026-11-09 核对）：3–16 秒任意整数、
    540p / 720p / 1080p / 2k / 4k、20000 字；图生只有首帧 img_urls、没有 aspect_ratio；
    参考生参考图字段 reference_images、比例五档（默认 16:9）。
  · seedance1-5-pro / seedance1-0-lite（2026-11-09 核对）：文生 / 图生四条腿、
    480p / 720p / 1080p、4 / 8 / 12 秒、5000 字；1.5 Pro 比例七档含 auto，
    1.0 Lite 文生六档没有 auto；图生 img_urls 收首帧，比例七档含 auto。
  · seedance1-0-pro / seedance1-0-pro-fast（2026-11-09 核对）：文生 / 图生四条腿、
    与 1.0 Lite 同档位（480p / 720p / 1080p、4 / 8 / 12 秒、5000 字）；
    文生比例六档没有 auto，图生七档含 auto；图生 img_urls 只送首帧 1 张
    （Pro 文档可收 2 张首尾帧、Pro Fast 恰好 1 张）。

判据落在「发出去的字节」上：
  · 越档分辨率、文生比例、超长提示词在发单前拦下，stub 一次都不许被敲；
  · 区间 / 枚举时长不在档里时收成合法值并写日志（不静默改）；
  · 图生比例不在枚举里时收回 auto 并留账；
  · 已知模型拿错角色（用 -t2v 的档跑图生）发单前拦下；
  · 中转 / 自建档案不套官方档位表；
  · veo 参考生的图片字段是 img_urls，不是 reference_images。

零花费判据：只把 api.crun.ai、中转测试域名与本机桩的请求中转到 127.0.0.1；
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
        if u.path == BV.CRUN_SUBMIT_PATH and method == "POST":
            return 200, {"code": 200, "message": "success",
                         "data": {"task_id": "task_rules_1"}}, "application/json"
        if u.path == BV.CRUN_TASK_PATH and method == "GET":
            return 200, {"code": 200, "message": "success",
                         "data": {"task_id": "task_rules_1", "status": "success",
                                  "result": {"code": 200,
                                             "media_urls": [self.media_url]}}}, \
                "application/json"
        if u.path == "/api/v1/client/files/upload-url" and method == "GET":
            return 200, {"code": 200, "message": "success",
                         "data": {"presigned_url": "http://127.0.0.1:%d/put/x.png" % PORT[0],
                                  "file_url": "https://cdn.example.com/x.png"}}, "application/json"
        if u.path == "/put/x.png" and method == "PUT":
            return 200, {}, "application/json"
        if u.path == "/out.mp4":
            return 200, b"\x00" * 40960, "video/mp4"
        return 404, {"code": 404, "message": "no route " + u.path}, "application/json"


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

    def do_PUT(self):
        self._do("PUT")

    def log_message(self, *a):
        pass


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    PORT[0] = srv.server_address[1]
    STUB.media_url = "http://127.0.0.1:%d/out.mp4" % PORT[0]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def use_profile(base, testcase, model="bytedance/seedance2-5-t2v", key="ak_stub",
                provider="crun", protocol=""):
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
        if u.hostname in ("api.crun.ai", RELAY_HOST, "127.0.0.1") and u.scheme in ("http", "https"):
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
    d = Path(tempfile.mkdtemp(prefix="crunrules_"))
    testcase.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    p = d / "frame.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    return p


class T(unittest.TestCase):
    def setUp(self):
        STUB.hits.clear()
        STUB.total = 0
        self.srv = serve()
        self.base = "https://api.crun.ai"
        use_profile(self.base, self)
        redirect_to_stub(self)
        self.logs = []
        self.out = Path(tempfile.mkdtemp(prefix="crunout_"))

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
        hits = [h for h in STUB.hits
                if urllib.parse.urlparse(h["path"]).path == BV.CRUN_SUBMIT_PATH]
        self.assertEqual(len(hits), 1, "应当恰好提交一次")
        return hits[0]["body"]

    def test_1_文生seedance25整链(self):
        path, meta = self.gen("t2v", model="bytedance/seedance2-5-t2v",
                              resolution="480p", aspect="9:16", duration=5)
        self.assertTrue(Path(path).exists())
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "480p")
        self.assertEqual(inp["aspect_ratio"], "9:16")
        self.assertEqual(inp["duration"], 5)
        self.assertEqual(meta["duration"], 5)

    def test_2_文生1080p在档(self):
        self.gen("t2v", model="bytedance/seedance2-5-t2v",
                 resolution="1080p", aspect="16:9", duration=30)
        self.assertEqual(self.submit_body()["input"]["resolution"], "1080p")

    def test_3_大写档位归一并留账(self):
        self.gen("t2v", model="bytedance/seedance2-5-t2v",
                 resolution="720P", aspect="16:9", duration=6)
        self.assertEqual(self.submit_body()["input"]["resolution"], "720p")
        self.assertIn("分辨率「720P」→ 720p", "\n".join(self.logs))

    def test_4_文生4k不在seedance档(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance2-5-t2v",
                     resolution="4k", aspect="16:9", duration=5)
        self.assertIn("不支持分辨率 4k", str(cm.exception))
        self.assertIn("480p / 720p / 1080p", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_5_20fast不吃1080p(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance2-0-fast-t2v",
                     resolution="1080p", duration=5)
        self.assertIn("480p / 720p", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_6_20fast时长20收到15(self):
        self.gen("t2v", model="bytedance/seedance2-0-fast-t2v",
                 resolution="720p", duration=20)
        self.assertEqual(self.submit_body()["input"]["duration"], 15)
        self.assertIn("时长「20」→ 15 秒", "\n".join(self.logs))

    def test_7_veo只收468秒(self):
        self.gen("t2v", model="google/veo3-1-t2v",
                 resolution="1080p", aspect="9:16", duration=5)
        self.assertEqual(self.submit_body()["input"]["duration"], 4)
        self.assertIn("只收 4 / 6 / 8 秒", "\n".join(self.logs))
        STUB.hits.clear()
        self.gen("t2v", model="google/veo3-1-t2v",
                 resolution="4k", aspect="16:9", duration=7)
        self.assertEqual(self.submit_body()["input"]["duration"], 6)

    def test_8_veo文生比例1比1拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="google/veo3-1-t2v",
                     resolution="720p", aspect="1:1", duration=4)
        self.assertIn("不支持画面比例 1:1", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_9_veo提示词5001拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="google/veo3-1-t2v",
                     resolution="720p", duration=4, prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_10_seedance提示词30001拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance2-5-t2v",
                     resolution="720p", duration=5, prompt="猫" * 30001)
        self.assertIn("提示词上限 30000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_11_seedance25图生比例收回auto(self):
        self.gen("i2v", model="bytedance/seedance2-5-i2v",
                 resolution="720p", aspect="9:16", duration=6,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertIn("画面比例「9:16」→ auto", "\n".join(self.logs))

    def test_12_20fast图生收9比16(self):
        self.gen("i2v", model="bytedance/seedance2-0-fast-i2v",
                 resolution="480p", aspect="9:16", duration=4,
                 image="https://cdn.example.com/frame.png")
        self.assertEqual(self.submit_body()["input"]["aspect_ratio"], "9:16")

    def test_13_veo图生越界比例收auto(self):
        self.gen("i2v", model="google/veo3-1-i2v",
                 resolution="4k", aspect="1:1", duration=5,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["duration"], 4)
        self.assertIn("画面比例「1:1」→ auto", "\n".join(self.logs))

    def test_14_seedance参考生整链(self):
        self.gen("r2v", model="bytedance/seedance2-5-r2v",
                 resolution="1080p", aspect="1:1", duration=30,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["duration"], 30)
        self.assertEqual(inp["reference_images"], ["https://cdn.example.com/ref.png"])
        self.assertNotIn("img_urls", inp)

    def test_15_20fast参考生30收到15(self):
        self.gen("r2v", model="bytedance/seedance2-0-fast-r2v",
                 resolution="720p", aspect="16:9", duration=30,
                 ref_image="https://cdn.example.com/ref.png")
        self.assertEqual(self.submit_body()["input"]["duration"], 15)

    def test_16_veo参考生字段用img_urls(self):
        self.gen("r2v", model="google/veo3-1-fast-r2v",
                 resolution="720p", aspect="9:16", duration=6,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/ref.png"])
        self.assertNotIn("reference_images", inp)
        self.assertEqual(inp["duration"], 8)
        self.assertIn("img_urls", "\n".join(self.logs))

    def test_17_veo_lite参考生8秒(self):
        self.gen("r2v", model="google/veo3-1-lite-r2v",
                 resolution="4k", aspect="16:9", duration=8,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/ref.png"])
        self.assertEqual(inp["resolution"], "4k")

    def test_18_拿错角色发单前拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="bytedance/seedance2-5-t2v",
                     resolution="720p", duration=6,
                     image="https://cdn.example.com/frame.png")
        msg = str(cm.exception)
        self.assertIn("文生视频", msg)
        self.assertIn("不能拿来图生短视频", msg)
        self.assertEqual(STUB.total, 0)

    def test_19_中转不套官方档位(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="google/veo3-1-t2v", protocol="crun")
        self.gen("t2v", model="google/veo3-1-t2v",
                 resolution="4k", aspect="1:1", duration=5)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 5)

    def test_20_官方未知模型原样放行(self):
        self.gen("t2v", model="kling/kling-v9-t2v",
                 resolution="123p", aspect="7:3", duration=99)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "123p")
        self.assertEqual(inp["aspect_ratio"], "7:3")
        self.assertEqual(inp["duration"], 99)

    def test_21_本地图先上传再发公网地址(self):
        img = _tmp_png(self)
        self.gen("i2v", model="bytedance/seedance2-5-i2v",
                 resolution="720p", duration=6, image=str(img))
        self.assertEqual(self.submit_body()["input"]["img_urls"],
                         ["https://cdn.example.com/x.png"])
        self.assertFalse("data:" in json.dumps(self.submit_body(), ensure_ascii=False),
                         "绝不能把 base64 发给 crun")

    def test_22_官方无密钥发单前拦下(self):
        use_profile(self.base, self, key="")
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance2-5-t2v",
                     resolution="720p", duration=5)
        self.assertIn("没有密钥", str(cm.exception))
        self.assertEqual(STUB.total, 0)


    def test_23_kling文生整链(self):
        self.gen("t2v", model="kling/v3-omni-t2v",
                 resolution="1080p", aspect="9:16", duration=15)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["aspect_ratio"], "9:16")
        self.assertEqual(inp["duration"], 15)

    def test_24_kling短时长收到3秒(self):
        self.gen("t2v", model="kling/v3-omni-t2v",
                 resolution="720p", aspect="16:9", duration=2)
        self.assertEqual(self.submit_body()["input"]["duration"], 3)
        self.assertIn("时长「2」→ 3 秒", "\n".join(self.logs))

    def test_25_kling长时长收到15秒(self):
        self.gen("t2v", model="kling/v3-omni-t2v",
                 resolution="4k", aspect="1:1", duration=16)
        self.assertEqual(self.submit_body()["input"]["duration"], 15)
        self.assertIn("只收 3–15 秒", "\n".join(self.logs))

    def test_26_kling文生比例4比3拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="kling/v3-omni-t2v",
                     resolution="720p", aspect="4:3", duration=5)
        self.assertIn("不支持画面比例 4:3", str(cm.exception))
        self.assertIn("1:1 / 16:9 / 9:16", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_27_kling提示词2501拦下而2500放行(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="kling/v3-omni-t2v",
                     resolution="720p", aspect="16:9", duration=5,
                     prompt="猫" * 2501)
        self.assertIn("提示词上限 2500 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)
        self.gen("t2v", model="kling/v3-omni-t2v",
                 resolution="720p", aspect="16:9", duration=5,
                 prompt="猫" * 2500)
        self.assertEqual(self.submit_body()["input"]["duration"], 5)

    def test_28_kling参考生整链与比例收回auto(self):
        self.gen("r2v", model="kling/v3-omni-r2v",
                 resolution="4k", aspect="4:3", duration=12,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["reference_images"], ["https://cdn.example.com/ref.png"])
        self.assertNotIn("img_urls", inp)
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["resolution"], "4k")
        self.assertEqual(inp["duration"], 12)
        self.assertIn("画面比例「4:3」→ auto", "\n".join(self.logs))

    def test_29_kling拿错角色发单前拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="kling/v3-omni-t2v",
                     resolution="720p", duration=5,
                     ref_image="https://cdn.example.com/ref.png")
        self.assertIn("不能拿来参考生视频", str(cm.exception))
        self.assertEqual(STUB.total, 0)


    def test_30_kling图生不出现比例字段(self):
        self.gen("i2v", model="kling/v3-omni-i2v",
                 resolution="1080p", aspect="9:16", duration=16,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertNotIn("aspect_ratio", inp, "官方图生页没有这一格，必须整格不发")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertEqual(inp["duration"], 15)
        self.assertIn("不发送", "\n".join(self.logs))

    def test_31_kling图生越档分辨率拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="kling/v3-omni-i2v",
                     resolution="480p", duration=5,
                     image="https://cdn.example.com/frame.png")
        self.assertIn("720p / 1080p / 4k", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_32_kling图生提示词2501拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="kling/v3-omni-i2v",
                     resolution="720p", duration=5, prompt="猫" * 2501,
                     image="https://cdn.example.com/frame.png")
        self.assertIn("提示词上限 2500 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_33_中转kling图生仍补auto(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="kling/v3-omni-i2v", protocol="crun")
        self.gen("i2v", model="kling/v3-omni-i2v",
                 resolution="720p", duration=5,
                 image="https://cdn.example.com/frame.png")
        self.assertEqual(self.submit_body()["input"]["aspect_ratio"], "auto")


    def test_34_mini文生整链(self):
        self.gen("t2v", model="bytedance/seedance2-0-mini-t2v",
                 resolution="480p", aspect="21:9", duration=15)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "480p")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 15)

    def test_35_mini不吃1080p(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance2-0-mini-t2v",
                     resolution="1080p", duration=5)
        self.assertIn("480p / 720p", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_36_mini时长20收15而2收到4(self):
        self.gen("t2v", model="bytedance/seedance2-0-mini-t2v",
                 resolution="720p", duration=20)
        self.assertEqual(self.submit_body()["input"]["duration"], 15)
        STUB.hits.clear()
        self.gen("t2v", model="bytedance/seedance2-0-mini-t2v",
                 resolution="720p", duration=2)
        self.assertEqual(self.submit_body()["input"]["duration"], 4)
        self.assertIn("只收 4–15 秒", "\n".join(self.logs))

    def test_37_mini参考生整链(self):
        self.gen("r2v", model="bytedance/seedance2-0-mini-r2v",
                 resolution="720p", aspect="1:1", duration=8,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["reference_images"], ["https://cdn.example.com/ref.png"])
        self.assertNotIn("img_urls", inp)
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 8)

    def test_38_mini图生首帧走img_urls(self):
        self.gen("i2v", model="bytedance/seedance2-0-mini-i2v",
                 resolution="480p", aspect="3:4", duration=6,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertEqual(inp["aspect_ratio"], "3:4")

    def test_39_o1文生整链(self):
        self.gen("t2v", model="kling/o1-t2v",
                 resolution="1080p", aspect="9:16", duration=10)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["aspect_ratio"], "9:16")
        self.assertEqual(inp["duration"], 10)

    def test_40_o1只收5或10秒(self):
        self.gen("t2v", model="kling/o1-t2v",
                 resolution="720p", aspect="16:9", duration=7)
        self.assertEqual(self.submit_body()["input"]["duration"], 5)
        self.assertIn("只收 5 / 10 秒", "\n".join(self.logs))
        STUB.hits.clear()
        self.gen("t2v", model="kling/o1-t2v",
                 resolution="720p", aspect="16:9", duration=8)
        self.assertEqual(self.submit_body()["input"]["duration"], 10)

    def test_41_o1文生比例4比3拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="kling/o1-t2v",
                     resolution="720p", aspect="4:3", duration=5)
        self.assertIn("1:1 / 16:9 / 9:16", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_42_o1图生不出现比例字段(self):
        self.gen("i2v", model="kling/o1-i2v",
                 resolution="1080p", aspect="9:16", duration=7,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertNotIn("aspect_ratio", inp, "官方图生页没有这一格，必须整格不发")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertEqual(inp["duration"], 5)
        self.assertIn("不发送", "\n".join(self.logs))

    def test_43_o1参考生3到10秒且auto收回16比9(self):
        self.gen("r2v", model="kling/o1-r2v",
                 resolution="720p", aspect="auto", duration=12,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["reference_images"], ["https://cdn.example.com/ref.png"])
        self.assertEqual(inp["aspect_ratio"], "16:9")
        self.assertEqual(inp["duration"], 10)
        self.assertIn("画面比例「auto」→ 16:9", "\n".join(self.logs))
        self.assertIn("只收 3–10 秒", "\n".join(self.logs))

    def test_44_o1提示词2501拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="kling/o1-t2v",
                     resolution="720p", aspect="16:9", duration=5,
                     prompt="猫" * 2501)
        self.assertIn("提示词上限 2500 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_45_sora文生整链不拿分辨率格(self):
        self.gen("t2v", model="openai/sora2",
                 resolution="1080p", aspect="9:16", duration=12)
        body = self.submit_body()
        self.assertEqual(body["model"], "openai/sora2")
        inp = body["input"]
        self.assertNotIn("resolution", inp, "Sora 2 文档没有分辨率格，必须整格不发")
        self.assertEqual(inp["aspect_ratio"], "9:16")
        self.assertEqual(inp["duration"], 12)
        self.assertIn("分辨率「1080p」不发送", "\n".join(self.logs))

    def test_46_sora只收4_8_12秒(self):
        # 6 秒距 4 / 8 一样近：pick 平票取更短的（更省），落 4。
        self.gen("t2v", model="openai/sora2-pro",
                 resolution="720p", aspect="16:9", duration=6)
        self.assertEqual(self.submit_body()["input"]["duration"], 4)
        self.assertIn("只收 4 / 8 / 12 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.gen("t2v", model="openai/sora2-pro",
                 resolution="720p", aspect="16:9", duration=13)
        self.assertEqual(self.submit_body()["input"]["duration"], 12)

    def test_47_sora文生比例1比1拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="openai/sora2",
                     resolution="720p", aspect="1:1", duration=4)
        self.assertIn("16:9 / 9:16", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_48_sora图生未选比例时整格不发(self):
        self.gen("i2v", model="openai/sora2",
                 resolution="1080p", aspect="", duration=8,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertNotIn("aspect_ratio", inp, "Sora 图生不收 auto，未选比例应整格不发")
        self.assertNotIn("resolution", inp)
        self.assertIn("厂商默认 16:9", "\n".join(self.logs))

    def test_49_sora图生auto收回16比9(self):
        self.gen("i2v", model="openai/sora2-pro",
                 resolution="720p", aspect="auto", duration=10,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "16:9")
        self.assertEqual(inp["duration"], 8)
        self.assertIn("画面比例「auto」→ 16:9", "\n".join(self.logs))

    def test_50_sora提示词上限10000(self):
        self.gen("t2v", model="openai/sora2",
                 resolution="720p", aspect="16:9", duration=4,
                 prompt="猫" * 10000)
        self.assertEqual(len([h for h in STUB.hits
                              if urllib.parse.urlparse(h["path"]).path == BV.CRUN_SUBMIT_PATH]), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="openai/sora2",
                     resolution="720p", aspect="16:9", duration=4,
                     prompt="猫" * 10001)
        self.assertIn("提示词上限 10000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_51_中转sora不套官方档位(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="openai/sora2", protocol="crun")
        self.gen("t2v", model="openai/sora2",
                 resolution="1080p", aspect="1:1", duration=13)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 13)

    def test_52_旧图生模型仍补auto(self):
        self.gen("i2v", model="bytedance/seedance2-5-i2v",
                 resolution="720p", duration=5,
                 image="https://cdn.example.com/frame.png")
        self.assertEqual(self.submit_body()["input"]["aspect_ratio"], "auto")

    def test_53_可灵4首帧走first_url且不发比例(self):
        self.gen("i2v", model="kling/v4-f2v",
                 resolution="1080p", aspect="9:16", duration=2,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["first_url"], "https://cdn.example.com/frame.png")
        self.assertNotIn("img_urls", inp, "v4-f2v 文档的首帧字段是 first_url")
        self.assertNotIn("aspect_ratio", inp, "带首帧时比例被忽略，整格不发")
        self.assertEqual(inp["duration"], 3)
        text = "\n".join(self.logs)
        self.assertIn("带首帧时忽略比例", text)
        self.assertIn("只收 3–30 秒", text)

    def test_54_可灵4首帧1080p可行4k拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="kling/v4-f2v",
                     resolution="4k", aspect="16:9", duration=5,
                     image="https://cdn.example.com/frame.png")
        self.assertIn("720p / 1080p", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_55_可灵4参考生走img_urls并收30秒(self):
        self.gen("r2v", model="kling/v4-r2v",
                 resolution="720p", aspect="1:1", duration=31,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/ref.png"])
        self.assertNotIn("reference_images", inp, "v4-r2v 文档的图片字段是 img_urls")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 30)
        text = "\n".join(self.logs)
        self.assertIn("参考图字段用 img_urls", text)
        self.assertIn("只收 3–30 秒", text)

    def test_56_可灵4参考生越档比例兜底16比9(self):
        self.gen("r2v", model="kling/v4-r2v",
                 resolution="720p", aspect="4:3", duration=8,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "16:9", "越档兜底要落厂商默认 16:9")
        self.assertIn("画面比例「4:3」→ 16:9", "\n".join(self.logs))

    def test_57_可灵4参考生提示词8000边界(self):
        self.gen("r2v", model="kling/v4-r2v",
                 resolution="720p", aspect="16:9", duration=5,
                 ref_image="https://cdn.example.com/ref.png", prompt="猫" * 8000)
        self.assertEqual(len([h for h in STUB.hits
                              if urllib.parse.urlparse(h["path"]).path == BV.CRUN_SUBMIT_PATH]), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="kling/v4-r2v",
                     resolution="720p", aspect="16:9", duration=5,
                     ref_image="https://cdn.example.com/ref.png", prompt="猫" * 8001)
        self.assertIn("提示词上限 8000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_58_可灵4首帧提示词8001拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="kling/v4-f2v",
                     resolution="720p", aspect="16:9", duration=5,
                     image="https://cdn.example.com/frame.png", prompt="猫" * 8001)
        self.assertIn("提示词上限 8000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_59_中转可灵4保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="kling/v4-f2v", protocol="crun")
        self.gen("i2v", model="kling/v4-f2v",
                 resolution="1080p", aspect="1:1", duration=13,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["first_url"], "https://cdn.example.com/frame.png")
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["duration"], 13)
        self.assertEqual(inp["aspect_ratio"], "1:1")

    def test_60_可灵4两条腿在册而文生不在册(self):
        self.assertIn("kling/v4-f2v", BV.CRUN_RULES["i2v"])
        self.assertIn("kling/v4-r2v", BV.CRUN_RULES["r2v"])
        self.assertNotIn("kling/v4-f2v", BV.CRUN_RULES["t2v"])
        self.assertNotIn("kling/v4-r2v", BV.CRUN_RULES["t2v"])

    def test_61_grok文生整链(self):
        self.gen("t2v", model="grok-imagine/t2v",
                 resolution="720p", aspect="2:3", duration=10)
        body = self.submit_body()
        self.assertEqual(body["model"], "grok-imagine/t2v")
        inp = body["input"]
        self.assertEqual(inp["resolution"], "720p")
        self.assertEqual(inp["aspect_ratio"], "2:3")
        self.assertEqual(inp["duration"], 10)
        self.assertNotIn("mode", inp, "本项目没有 mode 入口，不许擅自补默认值")

    def test_62_grok文生6到30秒收口(self):
        self.gen("t2v", model="grok-imagine/t2v",
                 resolution="480p", aspect="16:9", duration=5)
        self.assertEqual(self.submit_body()["input"]["duration"], 6)
        self.assertIn("只收 6–30 秒", "\n".join(self.logs))
        STUB.hits.clear()
        STUB.total = 0
        self.gen("t2v", model="grok-imagine/t2v",
                 resolution="480p", aspect="16:9", duration=31)
        self.assertEqual(self.submit_body()["input"]["duration"], 30)

    def test_63_grok文生比例4比3拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="grok-imagine/t2v",
                     resolution="720p", aspect="4:3", duration=6)
        self.assertIn("16:9 / 9:16 / 1:1 / 2:3 / 3:2", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_64_grok提示词上限5000(self):
        self.gen("t2v", model="grok-imagine/t2v",
                 resolution="720p", aspect="16:9", duration=6, prompt="猫" * 5000)
        self.assertEqual(len([h for h in STUB.hits
                              if urllib.parse.urlparse(h["path"]).path == BV.CRUN_SUBMIT_PATH]), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="grok-imagine/t2v",
                     resolution="720p", aspect="16:9", duration=6, prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_65_grok图生单图不发比例(self):
        self.gen("i2v", model="grok-imagine/i2v",
                 resolution="1080p", aspect="9:16", duration=9,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertNotIn("aspect_ratio", inp, "单图模式按首帧定比例，整格不发")
        self.assertEqual(inp["duration"], 9)
        self.assertIn("不发送", "\n".join(self.logs))

    def test_66_grok图生6到30秒收口(self):
        self.gen("i2v", model="grok-imagine/i2v",
                 resolution="480p", aspect="", duration=5,
                 image="https://cdn.example.com/frame.png")
        self.assertEqual(self.submit_body()["input"]["duration"], 6)
        self.assertIn("只收 6–30 秒", "\n".join(self.logs))

    def test_67_grok图生提示词5001拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="grok-imagine/i2v",
                     resolution="720p", aspect="16:9", duration=6,
                     image="https://cdn.example.com/frame.png", prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_68_中转grok保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="grok-imagine/t2v", protocol="crun")
        self.gen("t2v", model="grok-imagine/t2v",
                 resolution="4k", aspect="4:3", duration=45)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "4:3")
        self.assertEqual(inp["duration"], 45)

    def test_69_grok两条腿在册而没有参考生(self):
        self.assertIn("grok-imagine/t2v", BV.CRUN_RULES["t2v"])
        self.assertIn("grok-imagine/i2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("grok-imagine/t2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("grok-imagine/i2v", BV.CRUN_RULES["t2v"])
        self.assertNotIn("grok-imagine/t2v", BV.CRUN_RULES["r2v"])
        self.assertNotIn("grok-imagine/i2v", BV.CRUN_RULES["r2v"])


    def test_70_grok15预览图生整链(self):
        self.gen("i2v", model="grok-imagine-video-1.5-preview",
                 resolution="720p", aspect="16:9", duration=10,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertNotIn("aspect_ratio", inp, "单图时比例无效，整格不发")
        self.assertEqual(inp["duration"], 10)
        self.assertEqual(inp["resolution"], "720p")
        self.assertIn("不发送", "\n".join(self.logs))

    def test_71_grok15预览1到15秒收口(self):
        self.gen("i2v", model="grok-imagine-video-1.5-preview",
                 resolution="480p", aspect="", duration=20,
                 image="https://cdn.example.com/frame.png")
        self.assertEqual(self.submit_body()["input"]["duration"], 15)
        self.assertIn("只收 1–15 秒", "\n".join(self.logs))

    def test_72_grok15官方档图生整链(self):
        self.gen("i2v", model="grok-imagine-video-1.5-preview-official",
                 resolution="1080p", aspect="4:3", duration=15,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertNotIn("aspect_ratio", inp, "official 页明写单图时比例非法")
        self.assertEqual(inp["duration"], 15)
        self.assertEqual(inp["resolution"], "1080p")

    def test_73_grok15预览提示词4096边界(self):
        self.gen("i2v", model="grok-imagine-video-1.5-preview",
                 resolution="720p", aspect="", duration=6,
                 image="https://cdn.example.com/frame.png", prompt="猫" * 4096)
        self.assertEqual(len([h for h in STUB.hits
                              if urllib.parse.urlparse(h["path"]).path == BV.CRUN_SUBMIT_PATH]), 1)
        STUB.hits.clear()
        STUB.total = 0
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="grok-imagine-video-1.5-preview",
                     resolution="720p", aspect="", duration=6,
                     image="https://cdn.example.com/frame.png", prompt="猫" * 4097)
        self.assertIn("提示词上限 4096 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_74_grok15官方档提示词4097拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="grok-imagine-video-1.5-preview-official",
                     resolution="720p", aspect="", duration=6,
                     image="https://cdn.example.com/frame.png", prompt="猫" * 4097)
        self.assertIn("提示词上限 4096 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_75_中转grok15保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="grok-imagine-video-1.5-preview", protocol="crun")
        self.gen("i2v", model="grok-imagine-video-1.5-preview",
                 resolution="4k", aspect="4:3", duration=20,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "4:3")
        self.assertEqual(inp["duration"], 20)

    def test_76_grok15两条腿在册且只做图生(self):
        for model in ("grok-imagine-video-1.5-preview",
                      "grok-imagine-video-1.5-preview-official"):
            self.assertIn(model, BV.CRUN_RULES["i2v"])
            self.assertNotIn(model, BV.CRUN_RULES["t2v"])
            self.assertNotIn(model, BV.CRUN_RULES["r2v"])


    def test_77_未知平名仍要求厂商前缀(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="grok-imagine-video-9.9",
                     resolution="720p", aspect="", duration=6,
                     image="https://cdn.example.com/frame.png")
        self.assertIn("厂商前缀", str(cm.exception))
        self.assertEqual(STUB.total, 0)


    def test_78_veo_fast文生整链(self):
        self.gen("t2v", model="google/veo3-1-fast-t2v",
                 resolution="4k", aspect="16:9", duration=8)
        body = self.submit_body()
        inp = body["input"]
        self.assertEqual(body["model"], "google/veo3-1-fast-t2v")
        self.assertEqual(inp["resolution"], "4k")
        self.assertEqual(inp["aspect_ratio"], "16:9")
        self.assertEqual(inp["duration"], 8)

    def test_79_veo_fast文生越档比例拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="google/veo3-1-fast-t2v",
                     resolution="720p", aspect="1:1", duration=6)
        self.assertIn("不支持画面比例", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_80_veo_lite文生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="google/veo3-1-lite-t2v",
                     resolution="720p", aspect="9:16", duration=6,
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_81_veo_fast图生5秒收到4(self):
        self.gen("i2v", model="google/veo3-1-fast-i2v",
                 resolution="720p", aspect="", duration=5,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertEqual(inp["duration"], 4, "4 / 6 / 8 里取最近，平票取更短")
        self.assertEqual(inp["aspect_ratio"], "auto", "引擎对图生未选比例时补 auto")
        self.assertIn("只收 4 / 6 / 8 秒", "\n".join(self.logs))

    def test_82_veo_lite图生auto放行(self):
        self.gen("i2v", model="google/veo3-1-lite-i2v",
                 resolution="1080p", aspect="auto", duration=6,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])

    def test_83_veo_lite参考生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="google/veo3-1-lite-r2v",
                     resolution="720p", aspect="16:9", duration=8,
                     ref_image="https://cdn.example.com/ref.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_84_中转veo_fast保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="google/veo3-1-fast-t2v", protocol="crun")
        self.gen("t2v", model="google/veo3-1-fast-t2v",
                 resolution="4k", aspect="1:1", duration=7)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 7)

    def test_85_veo六条腿在册(self):
        for model in ("google/veo3-1-fast-t2v", "google/veo3-1-lite-t2v"):
            self.assertIn(model, BV.CRUN_RULES["t2v"])
        for model in ("google/veo3-1-fast-i2v", "google/veo3-1-lite-i2v"):
            self.assertIn(model, BV.CRUN_RULES["i2v"])
        for model in ("google/veo3-1-fast-r2v", "google/veo3-1-lite-r2v"):
            self.assertIn(model, BV.CRUN_RULES["r2v"])
            self.assertEqual(BV.CRUN_R2V_IMG_FIELD[model], "img_urls")

    def test_86_gemini基础文生整链(self):
        self.gen("t2v", model="google/gemini-omni",
                 resolution="4k", aspect="9:16", duration=6)
        body = self.submit_body()
        inp = body["input"]
        self.assertEqual(body["model"], "google/gemini-omni")
        self.assertEqual(inp["resolution"], "4k")
        self.assertEqual(inp["aspect_ratio"], "9:16")
        self.assertEqual(inp["duration"], 6)
        self.assertNotIn("mode", inp, "基础版文档没有 mode 这一格")

    def test_87_gemini基础文生越档比例拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="google/gemini-omni",
                     resolution="720p", aspect="1:1", duration=6)
        self.assertIn("不支持画面比例", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_88_gemini基础参考生走img_urls(self):
        self.gen("r2v", model="google/gemini-omni",
                 resolution="1080p", aspect="4:3", duration=5,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/ref.png"])
        self.assertEqual(inp["aspect_ratio"], "16:9", "越档比例兜底到厂商默认 16:9")
        self.assertEqual(inp["duration"], 4, "4 / 6 / 8 / 10 里取最近，平票取更短")
        self.assertNotIn("mode", inp)
        self.assertIn("img_urls", "\n".join(self.logs))

    def test_89_gemini_flash文生360p与9秒收到8(self):
        self.gen("t2v", model="google/gemini-omni-flash-1-1",
                 resolution="360p", aspect="16:9", duration=9)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "360p")
        self.assertEqual(inp["duration"], 8, "4 / 6 / 8 / 10 里取最近，平票取更短")
        self.assertNotIn("mode", inp, "文生整格不发 mode")
        self.assertIn("只收 4 / 6 / 8 / 10 秒", "\n".join(self.logs))

    def test_90_gemini_flash图生发mode_image且不补auto(self):
        self.gen("i2v", model="google/gemini-omni-flash-1-1",
                 resolution="720p", aspect="", duration=5,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["mode"], "image")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertNotIn("aspect_ratio", inp, "比例枚举没有 auto，未选时整格不发")
        self.assertEqual(inp["duration"], 4)
        self.assertIn("比例未指定", "\n".join(self.logs))

    def test_91_gemini_flash图生选比例照发(self):
        self.gen("i2v", model="google/gemini-omni-flash-1-1",
                 resolution="1080p", aspect="9:16", duration=10,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["mode"], "image")
        self.assertEqual(inp["aspect_ratio"], "9:16")
        self.assertEqual(inp["duration"], 10)

    def test_92_gemini_flash参考生发mode_reference(self):
        self.gen("r2v", model="google/gemini-omni-flash-1-1",
                 resolution="1080p", aspect="9:16", duration=6,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["mode"], "reference")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/ref.png"])
        self.assertEqual(inp["aspect_ratio"], "9:16")

    def test_93_gemini_flash参考生20001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="google/gemini-omni-flash-1-1",
                     resolution="720p", aspect="16:9", duration=6,
                     ref_image="https://cdn.example.com/ref.png",
                     prompt="猫" * 20001)
        self.assertIn("提示词上限 20000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_94_中转gemini_flash保留原值且不补mode(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="google/gemini-omni-flash-1-1", protocol="crun")
        self.gen("t2v", model="google/gemini-omni-flash-1-1",
                 resolution="8k", aspect="1:1", duration=7)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "8k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 7)
        self.assertNotIn("mode", inp, "mode 只对官方端点补")

    def test_95_gemini两条腿在册(self):
        self.assertIn("google/gemini-omni", BV.CRUN_RULES["t2v"])
        self.assertIn("google/gemini-omni", BV.CRUN_RULES["r2v"])
        self.assertNotIn("google/gemini-omni", BV.CRUN_RULES["i2v"],
                         "基础版 img_urls 没有首帧语义，不挂图生")
        for kind in ("t2v", "i2v", "r2v"):
            self.assertIn("google/gemini-omni-flash-1-1", BV.CRUN_RULES[kind])
        for model in ("google/gemini-omni", "google/gemini-omni-flash-1-1"):
            self.assertEqual(BV.CRUN_R2V_IMG_FIELD[model], "img_urls")
        self.assertEqual(BV.CRUN_INPUT_MODE["google/gemini-omni-flash-1-1"],
                         {"i2v": "image", "r2v": "reference"})

    def test_96_q4图生整链2k七秒无比例(self):
        self.gen("i2v", model="vidu/q4-preview-i2v",
                 resolution="2k", aspect="", duration=7,
                 image="https://cdn.example.com/frame.png")
        body = self.submit_body()
        inp = body["input"]
        self.assertEqual(body["model"], "vidu/q4-preview-i2v")
        self.assertEqual(inp["resolution"], "2k")
        self.assertEqual(inp["duration"], 7)
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertNotIn("aspect_ratio", inp, "文档没有这一格，整格不发")

    def test_97_q4图生选了比例也不发送(self):
        self.gen("i2v", model="vidu/q4-preview-i2v",
                 resolution="720p", aspect="16:9", duration=6,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertNotIn("aspect_ratio", inp, "图生按首帧定比例")
        self.assertIn("画面比例「16:9」不发送", "\n".join(self.logs))

    def test_98_q4图生20秒收到16(self):
        self.gen("i2v", model="vidu/q4-preview-i2v",
                 resolution="1080p", aspect="auto", duration=20,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["duration"], 16, "3–16 秒区间上限")
        self.assertIn("只收 3–16 秒", "\n".join(self.logs))

    def test_99_q4图生2秒收到3(self):
        self.gen("i2v", model="vidu/q4-preview-i2v",
                 resolution="540p", aspect="", duration=2,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["duration"], 3, "3–16 秒区间下限")
        self.assertEqual(inp["resolution"], "540p")

    def test_100_q4图生20001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="vidu/q4-preview-i2v",
                     resolution="720p", aspect="", duration=6,
                     image="https://cdn.example.com/frame.png",
                     prompt="猫" * 20001)
        self.assertIn("提示词上限 20000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_101_q4图生8k越档拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="vidu/q4-preview-i2v",
                     resolution="8k", aspect="", duration=6,
                     image="https://cdn.example.com/frame.png")
        self.assertIn("不支持分辨率 8k", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_102_q4参考生reference_images整链(self):
        self.gen("r2v", model="vidu/q4-preview-r2v",
                 resolution="4k", aspect="1:1", duration=7,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 7)
        self.assertEqual(inp["reference_images"],
                         ["https://cdn.example.com/ref.png"])
        self.assertNotIn("img_urls", inp)

    def test_103_q4参考生auto兜底16比9(self):
        self.gen("r2v", model="vidu/q4-preview-r2v",
                 resolution="720p", aspect="auto", duration=6,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "16:9", "枚举没有 auto，落默认 16:9")
        self.assertIn("画面比例「auto」→ 16:9", "\n".join(self.logs))

    def test_104_q4参考生20001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="vidu/q4-preview-r2v",
                     resolution="720p", aspect="16:9", duration=6,
                     ref_image="https://cdn.example.com/ref.png",
                     prompt="猫" * 20001)
        self.assertIn("提示词上限 20000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_105_中转q4保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="vidu/q4-preview-i2v", protocol="crun")
        self.gen("t2v", model="vidu/q4-preview-i2v",
                 resolution="8k", aspect="2:1", duration=20)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "8k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "2:1")
        self.assertEqual(inp["duration"], 20)

    def test_106_q4图生档拿作文生发单前拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="vidu/q4-preview-i2v",
                     resolution="720p", aspect="16:9", duration=6)
        self.assertIn("图生短视频", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_107_q4两条腿在册(self):
        self.assertIn("vidu/q4-preview-i2v", BV.CRUN_RULES["i2v"])
        self.assertIn("vidu/q4-preview-r2v", BV.CRUN_RULES["r2v"])
        self.assertNotIn("vidu/q4-preview-i2v", BV.CRUN_RULES["t2v"])
        self.assertNotIn("vidu/q4-preview-i2v", BV.CRUN_RULES["r2v"])
        self.assertNotIn("vidu/q4-preview-r2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("vidu/q4-preview-r2v", BV.CRUN_R2V_IMG_FIELD,
                         "默认字段就是 reference_images，无需特判")
        self.assertEqual(BV.CRUN_RULES["i2v"]["vidu/q4-preview-i2v"]["res"],
                         ("540p", "720p", "1080p", "2k", "4k"))

    def test_108_seedance15pro文生整链十秒到八(self):
        _, meta = self.gen("t2v", model="bytedance/seedance1-5-pro-t2v",
                           resolution="1080p", aspect="21:9", duration=10)
        body = self.submit_body()
        inp = body["input"]
        self.assertEqual(body["model"], "bytedance/seedance1-5-pro-t2v")
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 8, "只收 4 / 8 / 12 秒，平票取更短")
        self.assertEqual(meta["duration"], 8)
        self.assertNotIn("audio", inp, "audio 本项目没有入口，不发送")
        self.assertNotIn("mode", inp)
        self.assertIn("只收 4 / 8 / 12 秒", "\n".join(self.logs))

    def test_109_seedance15pro文生auto照发(self):
        self.gen("t2v", model="bytedance/seedance1-5-pro-t2v",
                 resolution="480p", aspect="auto", duration=4)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "auto", "1.5 Pro 文生枚举里有 auto")

    def test_110_seedance15pro文生6000字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-5-pro-t2v",
                     resolution="720p", aspect="16:9", duration=8,
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_111_seedance15pro文生4k越档拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-5-pro-t2v",
                     resolution="4k", aspect="16:9", duration=8)
        self.assertIn("不支持分辨率 4k", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_112_seedance15pro图生整链补auto(self):
        self.gen("i2v", model="bytedance/seedance1-5-pro-i2v",
                 resolution="720p", aspect="", duration=5,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "720p")
        self.assertEqual(inp["aspect_ratio"], "auto", "图生枚举含 auto")
        self.assertEqual(inp["duration"], 4, "5 秒离 4 更近")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])

    def test_113_seedance15pro图生选比例照发(self):
        self.gen("i2v", model="bytedance/seedance1-5-pro-i2v",
                 resolution="1080p", aspect="3:4", duration=12,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "3:4")
        self.assertEqual(inp["duration"], 12)

    def test_114_seedance15pro图生6000字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="bytedance/seedance1-5-pro-i2v",
                     resolution="720p", aspect="", duration=8,
                     image="https://cdn.example.com/frame.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_115_seedance10lite文生整链(self):
        self.gen("t2v", model="bytedance/seedance1-0-lite-t2v",
                 resolution="480p", aspect="21:9", duration=12)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "480p")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 12)

    def test_116_seedance10lite文生auto拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-0-lite-t2v",
                     resolution="720p", aspect="auto", duration=8)
        self.assertIn("不支持画面比例 auto", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_117_seedance10lite图生整链补auto(self):
        self.gen("i2v", model="bytedance/seedance1-0-lite-i2v",
                 resolution="1080p", aspect="", duration=8,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["duration"], 8)
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])

    def test_118_seedance10lite图生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="bytedance/seedance1-0-lite-i2v",
                     resolution="720p", aspect="", duration=8,
                     image="https://cdn.example.com/frame.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_119_seedance10lite图生档拿作文生拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-0-lite-i2v",
                     resolution="720p", aspect="16:9", duration=8)
        self.assertIn("图生短视频", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_120_中转seedance15pro保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="bytedance/seedance1-5-pro-t2v", protocol="crun")
        self.gen("t2v", model="bytedance/seedance1-5-pro-t2v",
                 resolution="4k", aspect="1:1", duration=7)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 7)
        self.assertNotIn("audio", inp)

    def test_121_seedance四条腿在册(self):
        self.assertIn("bytedance/seedance1-5-pro-t2v", BV.CRUN_RULES["t2v"])
        self.assertIn("bytedance/seedance1-0-lite-t2v", BV.CRUN_RULES["t2v"])
        self.assertIn("bytedance/seedance1-5-pro-i2v", BV.CRUN_RULES["i2v"])
        self.assertIn("bytedance/seedance1-0-lite-i2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("bytedance/seedance1-5-pro-t2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("bytedance/seedance1-0-lite-i2v", BV.CRUN_RULES["t2v"])
        self.assertNotIn("bytedance/seedance1-0-lite-r2v",
                         BV.CRUN_RULES["r2v"], "r2v 页字段语义存疑，本轮不注册")
        self.assertIn("auto", BV.CRUN_RULES["t2v"]
                      ["bytedance/seedance1-5-pro-t2v"]["ratios"])
        self.assertNotIn("auto", BV.CRUN_RULES["t2v"]
                         ["bytedance/seedance1-0-lite-t2v"]["ratios"])
        self.assertEqual(BV.CRUN_RULES["i2v"]
                         ["bytedance/seedance1-0-lite-i2v"]["res"],
                         ("480p", "720p", "1080p"))


    def test_122_seedance10pro文生整链十秒到八(self):
        _, meta = self.gen("t2v", model="bytedance/seedance1-0-pro-t2v",
                           resolution="1080p", aspect="21:9", duration=10)
        body = self.submit_body()
        inp = body["input"]
        self.assertEqual(body["model"], "bytedance/seedance1-0-pro-t2v")
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 8, "只收 4 / 8 / 12 秒，平票取更短")
        self.assertEqual(meta["duration"], 8)
        self.assertNotIn("audio", inp)
        self.assertNotIn("camera_fixed", inp, "本项目没有入口，不发送")
        self.assertNotIn("return_last_frame", inp)

    def test_123_seedance10pro文生auto拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-0-pro-t2v",
                     resolution="720p", aspect="auto", duration=8)
        self.assertIn("不支持画面比例 auto", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_124_seedance10pro文生4k越档拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-0-pro-t2v",
                     resolution="4k", aspect="16:9", duration=8)
        self.assertIn("不支持分辨率 4k", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_125_seedance10pro文生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-0-pro-t2v",
                     resolution="720p", aspect="16:9", duration=8,
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_126_seedance10pro图生整链补auto(self):
        self.gen("i2v", model="bytedance/seedance1-0-pro-i2v",
                 resolution="720p", aspect="", duration=5,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "720p")
        self.assertEqual(inp["aspect_ratio"], "auto", "图生枚举含 auto")
        self.assertEqual(inp["duration"], 4, "5 秒离 4 更近")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])

    def test_127_seedance10pro图生选比例照发(self):
        self.gen("i2v", model="bytedance/seedance1-0-pro-i2v",
                 resolution="480p", aspect="3:4", duration=13,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["aspect_ratio"], "3:4")
        self.assertEqual(inp["duration"], 12)

    def test_128_seedance10pro图生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="bytedance/seedance1-0-pro-i2v",
                     resolution="720p", aspect="", duration=8,
                     image="https://cdn.example.com/frame.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_129_seedance10profast文生整链(self):
        self.gen("t2v", model="bytedance/seedance1-0-pro-fast-t2v",
                 resolution="480p", aspect="21:9", duration=7)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "480p")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 8, "7 秒离 8 更近")

    def test_130_seedance10profast文生auto拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-0-pro-fast-t2v",
                     resolution="720p", aspect="auto", duration=8)
        self.assertIn("不支持画面比例 auto", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_131_seedance10profast图生整链补auto(self):
        self.gen("i2v", model="bytedance/seedance1-0-pro-fast-i2v",
                 resolution="1080p", aspect="", duration=13,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["duration"], 12)
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])

    def test_132_seedance10profast图生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="bytedance/seedance1-0-pro-fast-i2v",
                     resolution="720p", aspect="", duration=8,
                     image="https://cdn.example.com/frame.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_133_seedance10pro图生档拿作文生拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="bytedance/seedance1-0-pro-i2v",
                     resolution="720p", aspect="16:9", duration=8)
        self.assertIn("图生短视频", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_134_中转seedance10pro保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="bytedance/seedance1-0-pro-t2v", protocol="crun")
        self.gen("t2v", model="bytedance/seedance1-0-pro-t2v",
                 resolution="4k", aspect="1:1", duration=7)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 7)

    def test_135_seedance10pro四条腿在册(self):
        self.assertIn("bytedance/seedance1-0-pro-t2v", BV.CRUN_RULES["t2v"])
        self.assertIn("bytedance/seedance1-0-pro-fast-t2v", BV.CRUN_RULES["t2v"])
        self.assertIn("bytedance/seedance1-0-pro-i2v", BV.CRUN_RULES["i2v"])
        self.assertIn("bytedance/seedance1-0-pro-fast-i2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("bytedance/seedance1-0-pro-t2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("bytedance/seedance1-0-pro-i2v", BV.CRUN_RULES["t2v"])
        for m in ("bytedance/seedance1-0-pro-t2v",
                  "bytedance/seedance1-0-pro-fast-t2v"):
            self.assertNotIn("auto", BV.CRUN_RULES["t2v"][m]["ratios"],
                             "文生枚举没有 auto")
        for m in ("bytedance/seedance1-0-pro-i2v",
                  "bytedance/seedance1-0-pro-fast-i2v"):
            self.assertIn("auto", BV.CRUN_RULES["i2v"][m]["ratios"])
            self.assertEqual(BV.CRUN_RULES["i2v"][m]["res"],
                             ("480p", "720p", "1080p"))

    def test_136_pixverse文生整链(self):
        self.gen("t2v", model="pixverse/v6-max-t2v",
                 resolution="720p", aspect="21:9", duration=20)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "720p")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 15, "20 秒收到上限 15")

    def test_137_pixverse文生360p与1秒在档(self):
        self.gen("t2v", model="pixverse/v6-max-t2v",
                 resolution="360p", aspect="9:16", duration=1)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "360p")
        self.assertEqual(inp["duration"], 1, "1 秒是下限，不该被改")

    def test_138_pixverse文生4k拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/v6-max-t2v",
                     resolution="4k", aspect="16:9", duration=5)
        self.assertIn("不支持分辨率 4k", str(cm.exception))
        self.assertIn("360p / 540p / 720p / 1080p", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_139_pixverse文生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/v6-max-t2v",
                     resolution="720p", aspect="16:9", duration=5,
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_140_pixverse图生整链不发比例(self):
        self.gen("i2v", model="pixverse/v6-max-i2v",
                 resolution="1080p", aspect="16:9", duration=16,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertNotIn("aspect_ratio", inp, "文档没有这一格")
        self.assertEqual(inp["duration"], 15)
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertIn("画面比例「16:9」不发送", "\n".join(self.logs))

    def test_141_pixverse图生2049字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="pixverse/v6-max-i2v",
                     resolution="720p", aspect="", duration=5,
                     image="https://cdn.example.com/frame.png",
                     prompt="猫" * 2049)
        self.assertIn("提示词上限 2048 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_142_pixverse图生档拿作文生拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/v6-max-i2v",
                     resolution="720p", aspect="16:9", duration=5)
        self.assertIn("图生短视频", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_143_agnes文生整链分辨率转大写(self):
        self.gen("t2v", model="agnes/video-2-5-t2v",
                 resolution="1080p", aspect="21:9", duration=13)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080P", "Agnes 枚举是大写")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 12)
        self.assertIn("只认大写档位", "\n".join(self.logs))

    def test_144_agnes文生2k照发且下限补4(self):
        self.gen("t2v", model="agnes/video-2-5-t2v",
                 resolution="2k", aspect="3:4", duration=3)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "2K")
        self.assertEqual(inp["aspect_ratio"], "3:4")
        self.assertEqual(inp["duration"], 4)
        self.assertIn("时长「3」→ 4 秒", "\n".join(self.logs))

    def test_145_agnes文生auto拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="agnes/video-2-5-t2v",
                     resolution="720p", aspect="auto", duration=5)
        self.assertIn("不支持画面比例 auto", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_146_agnes图生整链补auto(self):
        self.gen("i2v", model="agnes/video-2-5-i2v",
                 resolution="720P", aspect="", duration=5,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "720P")
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["duration"], 5)
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])

    def test_147_agnes图生比例不在枚举收回auto(self):
        self.gen("i2v", model="agnes/video-2-5-i2v",
                 resolution="1080p", aspect="16:9", duration=13,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080P")
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["duration"], 12)
        self.assertIn("画面比例「16:9」→ auto", "\n".join(self.logs))

    def test_148_agnes参考生整链(self):
        self.gen("r2v", model="agnes/video-2-5-r2v",
                 resolution="720p", aspect="16:9", duration=13,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "720P")
        self.assertEqual(inp["aspect_ratio"], "16:9")
        self.assertEqual(inp["duration"], 12)
        self.assertEqual(inp["reference_images"],
                         ["https://cdn.example.com/ref.png"])

    def test_149_agnes参考生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="agnes/video-2-5-r2v",
                     resolution="720p", aspect="16:9", duration=5,
                     ref_image="https://cdn.example.com/ref.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_150_agnes图生档拿作参考生拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="agnes/video-2-5-i2v",
                     resolution="720p", aspect="16:9", duration=5,
                     ref_image="https://cdn.example.com/ref.png")
        self.assertIn("图生短视频", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_151_中转agnes保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="agnes/video-2-5-t2v", protocol="crun")
        self.gen("t2v", model="agnes/video-2-5-t2v",
                 resolution="4k", aspect="1:1", duration=7)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "1:1")
        self.assertEqual(inp["duration"], 7)

    def test_152_agnes与pixverse五条腿在册(self):
        self.assertIn("pixverse/v6-max-t2v", BV.CRUN_RULES["t2v"])
        self.assertIn("pixverse/v6-max-i2v", BV.CRUN_RULES["i2v"])
        self.assertIn("agnes/video-2-5-t2v", BV.CRUN_RULES["t2v"])
        self.assertIn("agnes/video-2-5-i2v", BV.CRUN_RULES["i2v"])
        self.assertIn("agnes/video-2-5-r2v", BV.CRUN_RULES["r2v"])
        self.assertNotIn("agnes/video-2-5-t2v", BV.CRUN_RULES["i2v"])
        self.assertNotIn("pixverse/v6-max-i2v", BV.CRUN_RULES["t2v"])
        for m in ("agnes/video-2-5-t2v", "agnes/video-2-5-i2v",
                  "agnes/video-2-5-r2v"):
            rule = (BV.CRUN_RULES["t2v"].get(m) or BV.CRUN_RULES["i2v"].get(m)
                    or BV.CRUN_RULES["r2v"].get(m))
            self.assertEqual(rule["res"], ("720p", "1080p", "2k"))
            self.assertEqual(rule["res_case"], "upper")
            self.assertEqual(rule["dur"], ("range", 4, 12))
        self.assertEqual(BV.CRUN_RULES["i2v"]["agnes/video-2-5-i2v"]["ratios"],
                         ("auto",), "图生比例枚举只有 auto")
        self.assertNotIn("auto",
                         BV.CRUN_RULES["t2v"]["agnes/video-2-5-t2v"]["ratios"],
                         "文生枚举没有 auto")
        self.assertTrue(
            BV.CRUN_RULES["i2v"]["pixverse/v6-max-i2v"].get("no_ratio"))
        self.assertEqual(
            BV.CRUN_RULES["i2v"]["pixverse/v6-max-i2v"]["prompt_max"], 2048)
        self.assertEqual(
            BV.CRUN_RULES["t2v"]["pixverse/v6-max-t2v"]["prompt_max"], 5000)

    def test_153_pixverse_v6文生整链(self):
        self.gen("t2v", model="pixverse/v6-t2v",
                 resolution="720p", aspect="21:9", duration=20)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "720p")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 15, "20 秒收到上限 15")

    def test_154_pixverse_v6文生360p与1秒在档(self):
        self.gen("t2v", model="pixverse/v6-t2v",
                 resolution="360p", aspect="9:16", duration=1)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "360p")
        self.assertEqual(inp["duration"], 1, "1 秒是下限，不该被改")

    def test_155_pixverse_v6文生4k拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/v6-t2v",
                     resolution="4k", aspect="16:9", duration=5)
        self.assertIn("不支持分辨率 4k", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_156_pixverse_v6文生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/v6-t2v",
                     resolution="720p", aspect="16:9", duration=5,
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_157_pixverse_v6图生整链不发比例(self):
        self.gen("i2v", model="pixverse/v6-i2v",
                 resolution="1080p", aspect="16:9", duration=16,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertNotIn("aspect_ratio", inp, "文档没有这一格")
        self.assertEqual(inp["duration"], 15)
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])
        self.assertIn("画面比例「16:9」不发送", "\n".join(self.logs))

    def test_158_pixverse_v6图生上限是5000不是2048(self):
        self.gen("i2v", model="pixverse/v6-i2v",
                 resolution="720p", aspect="", duration=5,
                 image="https://cdn.example.com/frame.png",
                 prompt="猫" * 5000)
        self.assertEqual(self.submit_body()["input"]["duration"], 5)
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("i2v", model="pixverse/v6-i2v",
                     resolution="720p", aspect="", duration=5,
                     image="https://cdn.example.com/frame.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))

    def test_159_pixverse_v6参考生整链(self):
        self.gen("r2v", model="pixverse/v6-r2v",
                 resolution="1080p", aspect="16:9", duration=16,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080p")
        self.assertEqual(inp["aspect_ratio"], "16:9")
        self.assertEqual(inp["duration"], 15)
        self.assertEqual(inp["reference_images"],
                         ["https://cdn.example.com/ref.png"])
        self.assertNotIn("reference_mode", inp, "默认 auto 即可，不另发")

    def test_160_pixverse_v6参考生5001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="pixverse/v6-r2v",
                     resolution="720p", aspect="16:9", duration=5,
                     ref_image="https://cdn.example.com/ref.png",
                     prompt="猫" * 5001)
        self.assertIn("提示词上限 5000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_161_pixverse_v6图生档拿作文生拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="pixverse/v6-i2v",
                     resolution="720p", aspect="16:9", duration=5)
        self.assertIn("图生短视频", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_162_wan3prime文生整链分辨率转大写(self):
        self.gen("t2v", model="wan/3-0-prime-t2v",
                 resolution="1080p", aspect="16:9", duration=31,
                 prompt="猫" * 20000)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080P", "枚举是大写")
        self.assertEqual(inp["aspect_ratio"], "16:9")
        self.assertEqual(inp["duration"], 30, "31 秒收到上限 30")
        self.assertIn("只认大写档位", "\n".join(self.logs))

    def test_163_wan3prime文生21比9拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan/3-0-prime-t2v",
                     resolution="720p", aspect="21:9", duration=5)
        self.assertIn("不支持画面比例 21:9", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_164_wan3prime文生20001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("t2v", model="wan/3-0-prime-t2v",
                     resolution="720p", aspect="16:9", duration=5,
                     prompt="猫" * 20001)
        self.assertIn("提示词上限 20000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_165_wan3prime图生整链补auto(self):
        self.gen("i2v", model="wan/3-0-prime-i2v",
                 resolution="1080p", aspect="", duration=1,
                 image="https://cdn.example.com/frame.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "1080P")
        self.assertEqual(inp["aspect_ratio"], "auto")
        self.assertEqual(inp["duration"], 2, "1 秒收到下限 2")
        self.assertEqual(inp["img_urls"], ["https://cdn.example.com/frame.png"])

    def test_166_wan3prime参考生整链(self):
        self.gen("r2v", model="wan/3-0-prime-r2v",
                 resolution="480p", aspect="9:16", duration=7,
                 ref_image="https://cdn.example.com/ref.png")
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "480P")
        self.assertEqual(inp["aspect_ratio"], "9:16")
        self.assertEqual(inp["duration"], 7)
        self.assertEqual(inp["reference_images"],
                         ["https://cdn.example.com/ref.png"])

    def test_167_wan3prime参考生20001字拦下(self):
        with self.assertRaises(BV.VideoError) as cm:
            self.gen("r2v", model="wan/3-0-prime-r2v",
                     resolution="720p", aspect="16:9", duration=5,
                     ref_image="https://cdn.example.com/ref.png",
                     prompt="猫" * 20001)
        self.assertIn("提示词上限 20000 字", str(cm.exception))
        self.assertEqual(STUB.total, 0)

    def test_168_中转wan3prime保留原值(self):
        use_profile("https://%s" % RELAY_HOST, self,
                    model="wan/3-0-prime-t2v", protocol="crun")
        self.gen("t2v", model="wan/3-0-prime-t2v",
                 resolution="4k", aspect="21:9", duration=7)
        inp = self.submit_body()["input"]
        self.assertEqual(inp["resolution"], "4k", "中转要保留用户原值")
        self.assertEqual(inp["aspect_ratio"], "21:9")
        self.assertEqual(inp["duration"], 7)

    def test_169_pixverse_v6与wan3prime六条腿在册(self):
        for m in ("pixverse/v6-t2v", "wan/3-0-prime-t2v"):
            self.assertIn(m, BV.CRUN_RULES["t2v"])
        for m in ("pixverse/v6-i2v", "wan/3-0-prime-i2v"):
            self.assertIn(m, BV.CRUN_RULES["i2v"])
        for m in ("pixverse/v6-r2v", "wan/3-0-prime-r2v"):
            self.assertIn(m, BV.CRUN_RULES["r2v"])
        self.assertNotIn("pixverse/v6-i2v", BV.CRUN_RULES["t2v"])
        self.assertNotIn("wan/3-0-prime-r2v", BV.CRUN_RULES["i2v"])
        for m in ("wan/3-0-prime-t2v", "wan/3-0-prime-i2v",
                  "wan/3-0-prime-r2v"):
            rule = (BV.CRUN_RULES["t2v"].get(m) or BV.CRUN_RULES["i2v"].get(m)
                    or BV.CRUN_RULES["r2v"].get(m))
            self.assertEqual(rule["res"], ("480p", "720p", "1080p"))
            self.assertEqual(rule["res_case"], "upper")
            self.assertEqual(rule["dur"], ("range", 2, 30))
            self.assertEqual(rule["prompt_max"], 20000)
        self.assertNotIn("auto",
                         BV.CRUN_RULES["t2v"]["wan/3-0-prime-t2v"]["ratios"],
                         "文生枚举没有 auto")
        self.assertIn("auto",
                      BV.CRUN_RULES["i2v"]["wan/3-0-prime-i2v"]["ratios"])
        self.assertIn("auto",
                      BV.CRUN_RULES["r2v"]["wan/3-0-prime-r2v"]["ratios"])
        self.assertTrue(BV.CRUN_RULES["i2v"]["pixverse/v6-i2v"].get("no_ratio"))
        self.assertEqual(
            BV.CRUN_RULES["i2v"]["pixverse/v6-i2v"]["prompt_max"], 5000)
        self.assertEqual(
            BV.CRUN_RULES["t2v"]["pixverse/v6-t2v"]["prompt_max"], 5000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
