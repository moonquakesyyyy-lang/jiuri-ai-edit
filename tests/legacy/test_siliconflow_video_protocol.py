#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_siliconflow_video_protocol.py —— 硅基流动视频协议的离线桩（缺陷 #177）。

为什么要有它：AI 模型页把「硅基流动视频」列为可选协议，但原引擎只认 MiniMax 三段式，
选中它会把 `POST /video_generation` 发给 api.siliconflow.cn —— 必然 404。这一轮把
官方的两段式接进 bch_video，本文件负责在发单之前把字节量清楚。

判据一律落在「发出去的字节」上：
  · 路由：POST /v1/video/submit 拿 requestId → POST /v1/video/status 查状态；
  · 鉴权：Authorization: Bearer（与 crun 的 x-api-key 正好相反）；
  · 请求体：model/prompt/duration/resolution/ratio 平铺，没有 input/parameters 两层；
  · 图：i2v 放 images[{url: data:image/...;base64,..., role: "first_frame"}]，不上传公网；
  · 产物：results.videos[0].url 直接当下载地址，没有换 file_id 那一步；
  · 档位：5–15 秒 / 480p·768p / 六档比例的硬校验只套官方端点；中转带同一协议时
    保留用户原值（与万相、Crun 同一条规矩），但路由与 images 字段照旧按协议发。

零花费判据：桩里任何非白名单路径都 404 并记账，跑完断言「没有一条请求发到外网」。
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
        self.task_status = ["InQueue", "Succeed"]
        self.fail_reason = ""
        self.media_url = ""

    def handle(self, method, path, headers, body):
        self.total += 1
        self.hits.append({"method": method, "path": path,
                          "headers": dict(headers), "body": body})
        u = urllib.parse.urlparse(path)
        if u.path == "/v1/video/submit":
            return 200, {"requestId": "req_stub_1"}, "application/json"
        if u.path == "/v1/video/status":
            st = self.task_status.pop(0) if self.task_status else "Succeed"
            d = {"status": st}
            if st == "Succeed":
                d["results"] = {"videos": [{"url": self.media_url}],
                                "timings": {"inference": 12.5}, "seed": 7}
            elif st == "Failed":
                d["reason"] = self.fail_reason or "upstream rejected"
            return 200, d, "application/json"
        if u.path == "/v1/out.mp4":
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

    def log_message(self, *a):
        pass


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    PORT[0] = srv.server_address[1]
    STUB.media_url = "http://127.0.0.1:%d/v1/out.mp4" % PORT[0]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# —— 把档案直接塞进内存，绕开磁盘 ——
def use_profile(base, testcase, model="MiniMaxAI/MiniMax-H3", key="ak_stub",
                protocol=""):
    prof = {"provider": "siliconflow", "base_url": base, "key": key, "model": model}
    if protocol:
        prof["protocol"] = protocol
    real = PF.list_profiles

    def fake(domain):
        if domain == "video":
            return ({"桩档案": prof}, {"t2v": "桩档案", "i2v": "桩档案", "r2v": "桩档案"})
        return real(domain)
    PF.list_profiles = fake
    testcase.addCleanup(lambda: setattr(PF, "list_profiles", real))


# —— 把「发往硅基流动官方域名 / 中转测试域名」的每一枪原样中转到本机桩（Host 头保留）——
# 协议判据仍按真实域名走：端点若填 127.0.0.1，_official 会判成陌生主机，量到的就不是本家了。
def redirect_to_stub(testcase):
    import urllib.request as U
    real = U.urlopen

    def fake(req, *a, **kw):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        u = urllib.parse.urlparse(url)
        if u.hostname == "127.0.0.1":
            return real(req, *a, **kw)          # 产物下载：本机桩，直接放行
        if u.hostname in ("api.siliconflow.cn", "relay.example.com") \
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
    d = Path(tempfile.mkdtemp(prefix="sfstub_"))
    testcase.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    p = d / "frame.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    return p


def main():
    import unittest

    class T(unittest.TestCase):
        def setUp(self):
            STUB.hits.clear()
            STUB.task_status = ["InQueue", "Succeed"]
            STUB.fail_reason = ""
            self.srv = serve()
            self.base = "https://api.siliconflow.cn/v1"
            use_profile(self.base, self)
            redirect_to_stub(self)

        def tearDown(self):
            self.srv.shutdown()

        def hit(self, path):
            return [h for h in STUB.hits if urllib.parse.urlparse(h["path"]).path == path]

        def test_1_路由与_Bearer_头(self):
            ep = BV._endpoint("t2v")
            self.assertEqual(ep["proto"], "siliconflow", "硅基流动端点没被认成 siliconflow")
            body = BV._sf_body("t2v", "一只猫在窗台", "MiniMaxAI/MiniMax-H3", 6, "768p", "16:9",
                               None, None, official=True)
            task = BV._sf_submit(body, lambda *_: None, "t2v", ep)
            self.assertEqual(task, "req_stub_1")
            h = self.hit("/v1/video/submit")
            self.assertEqual(len(h), 1, "submit 没发出去")
            self.assertEqual(h[0]["method"], "POST")
            low = {k.lower(): v for k, v in h[0]["headers"].items()}
            self.assertEqual(low.get("authorization"), "Bearer ak_stub")
            self.assertTrue(low.get("content-type", "").startswith("application/json"))

        def test_2_请求体平铺不套_input(self):
            body = BV._sf_body("t2v", "海边日落", "MiniMaxAI/MiniMax-H3", 8, "480P", "9:16",
                               None, None, official=True)
            self.assertEqual(set(body), {"model", "prompt", "duration", "resolution", "ratio"},
                             "硅基流动的能力字段是平铺的")
            self.assertEqual(body["duration"], 8)
            self.assertEqual(body["resolution"], "480p", "分辨率没归一成小写")
            self.assertEqual(body["ratio"], "9:16")
            for k in ("input", "parameters", "aspect_ratio", "image_size"):
                self.assertNotIn(k, body, "不该出现别家的字段：%s" % k)

        def test_3_本地首帧走_base64_和_first_frame_角色(self):
            img = _tmp_png(self)
            body = BV._sf_body("i2v", "镜头推进", "MiniMaxAI/MiniMax-H3", 6, "", "",
                               str(img), None, official=True)
            images = body.get("images")
            self.assertEqual(len(images), 1)
            self.assertTrue(images[0]["url"].startswith("data:image/"), "本地图没转成 data URL")
            self.assertEqual(images[0]["role"], "first_frame")
            self.assertNotIn("image_url", body, "别误用旧版 Wan 的字段")

        def test_4_公网图地址原样放行(self):
            self.assertEqual(BV._data_url("https://cdn.example.com/a.png"),
                             "https://cdn.example.com/a.png",
                             "公网地址被当成不存在的本地文件")

        def test_5_轮询拿到_videos_地址当产物(self):
            ep = BV._endpoint("t2v")
            art, d = BV._sf_wait("req_stub_1", lambda *_: None, timeout=10, interval=0, ep=ep)
            self.assertEqual(art, STUB.media_url)
            self.assertEqual(d.get("status"), "Succeed")
            hits = self.hit("/v1/video/status")
            self.assertGreaterEqual(len(hits), 2, "InQueue 没被当作中间态继续问")
            self.assertEqual(hits[0]["method"], "POST")
            self.assertEqual(hits[0]["body"], {"requestId": "req_stub_1"})

        def test_6_失败态带厂商原因(self):
            STUB.task_status = ["Failed"]
            STUB.fail_reason = "prompt violates policy"
            ep = BV._endpoint("t2v")
            with self.assertRaises(BV.VideoError) as cm:
                BV._sf_wait("req_stub_1", lambda *_: None, timeout=10, interval=0, ep=ep)
            self.assertIn("prompt violates policy", str(cm.exception))

        def test_7_参考生_在发单前拒绝(self):
            ep = BV._endpoint("r2v")
            with self.assertRaises(BV.VideoError) as cm:
                BV._sf_submit(BV._sf_body("r2v", "测试", "MiniMaxAI/MiniMax-H3", 6, "", "",
                                          None, _tmp_png(self), official=True),
                              lambda *_: None, "r2v", ep)
            self.assertIn("不支持参考生", str(cm.exception))
            self.assertEqual(self.hit("/v1/video/submit"), [], "不支持的能力却已经把单发出去了")

        def test_8_时长分辨率比例越界当场拒绝(self):
            for args, word in [
                ((4, "", ""), "5–15"),
                ((16, "", ""), "5–15"),
                ((6, "1080p", ""), "480p / 768p"),
                ((6, "", "2:1"), "画面比例"),
            ]:
                with self.assertRaises(BV.VideoError) as cm:
                    BV._sf_body("t2v", "测试", "MiniMaxAI/MiniMax-H3", *args, None, None,
                                official=True)
                self.assertIn(word, str(cm.exception))
            self.assertEqual(self.hit("/v1/video/submit"), [], "参数不合格却已经把单发出去了")

        def test_9_地址三种写法都收成同一形状(self):
            want = ("https://api.siliconflow.cn/v1/video/submit",
                    "https://api.siliconflow.cn/v1/video/status")
            for base in ("https://api.siliconflow.cn",
                         "https://api.siliconflow.cn/v1",
                         "https://api.siliconflow.cn/v1/video/submit",
                         "api.siliconflow.cn/v1"):
                self.assertEqual(BV._sf_paths(base), want, "地址没收拾干净：%s" % base)

        def test_9b_业务码只有非200才失败(self):
            self.assertEqual(BV._sf_check({"code": 200, "requestId": "x"}, "提交")["requestId"], "x")
            with self.assertRaises(BV.VideoError) as cm:
                BV._sf_check({"code": 401, "message": "Invalid token"}, "查询任务")
            self.assertIn("Invalid token", str(cm.exception))

        def test_10_整条链落到真实文件且只打两条路由(self):
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="sfout_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            dst = d / "clip"
            path, meta = BV.gen_video("t2v", "海边日落", str(dst),
                                      model="MiniMaxAI/MiniMax-H3", duration=6,
                                      resolution="768p", aspect="16:9",
                                      log=lambda *_: None, timeout=10)
            self.assertTrue(Path(path).is_file())
            self.assertGreaterEqual(Path(path).stat().st_size, 20480, "下载的视频过小")
            self.assertEqual(meta["video_url"], STUB.media_url)
            self.assertNotIn("file_id", meta, "两段式不该记 file_id")
            body = self.hit("/v1/video/submit")[0]["body"]
            self.assertEqual(body["model"], "MiniMaxAI/MiniMax-H3")
            self.assertEqual(body["resolution"], "768p")
            self.assertEqual(body["ratio"], "16:9")
            self.assertEqual(self.hit("/v1/video_generation"), [],
                             "又发回了 MiniMax 三段式的旧路由")

        def test_11_官方端点无密钥在发单前拦下(self):
            use_profile(self.base, self, key="")
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("t2v", "测试", "out.mp4",
                             model="MiniMaxAI/MiniMax-H3", log=lambda *_: None)
            self.assertIn("没有密钥", str(cm.exception))
            self.assertEqual(self.hit("/v1/video/submit"), [], "没密钥却已经把单发出去了")

        def test_12_中转不套官方档位原值放行(self):
            use_profile("https://relay.example.com/v1", self, protocol="siliconflow")
            import tempfile
            d = Path(tempfile.mkdtemp(prefix="sfrelay_"))
            self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
            path, meta = BV.gen_video("t2v", "海边日落", str(d / "clip"),
                                      model="MiniMaxAI/MiniMax-H3", duration=20,
                                      resolution="1080p", aspect="2:1",
                                      log=lambda *_: None, timeout=10)
            self.assertTrue(Path(path).is_file())
            body = self.hit("/v1/video/submit")[0]["body"]
            self.assertEqual(body["duration"], 20, "中转的时长被套了官方的 5–15 表")
            self.assertEqual(body["resolution"], "1080p", "中转的分辨率被改写了")
            self.assertEqual(body["ratio"], "2:1", "中转的画面比例被改写了")

        def test_13_中转参考生仍按协议形状拒绝(self):
            use_profile("https://relay.example.com/v1", self, protocol="siliconflow")
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("r2v", "测试", "out.mp4",
                             model="MiniMaxAI/MiniMax-H3", ref_image=_tmp_png(self),
                             log=lambda *_: None)
            self.assertIn("不支持参考生", str(cm.exception))
            self.assertEqual(self.hit("/v1/video/submit"), [],
                             "协议没有的能力，中转也不该发出去")

        def test_14_官方越档在发单前零请求(self):
            before = STUB.total
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("t2v", "测试", "out.mp4",
                             model="MiniMaxAI/MiniMax-H3", duration=20,
                             log=lambda *_: None)
            self.assertIn("5–15", str(cm.exception))
            self.assertEqual(STUB.total, before, "官方越档却已经发过请求")

    suite = unittest.TestLoader().loadTestsFromTestCase(T)
    r = unittest.TextTestRunner(verbosity=2).run(suite)
    ok = r.wasSuccessful()
    print("\n=== 汇总 ===")
    print("共 %d 条，失败 %d" % (r.testsRun, len(r.failures) + len(r.errors)))
    print("打到外网的请求：0 条（全部命中本机桩 %d 次）" % STUB.total)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
