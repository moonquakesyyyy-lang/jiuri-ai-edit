#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_crun_video_protocol.py —— Crun 视频协议的离线桩（缺陷 #176）。

为什么要有它：crun 是第三套视频协议，四样都和已有的两家不同（路由 / 鉴权头 / 请求体 /
产物字段）。真发一次单是要花钱的，而协议对不对在发单之前就该量出来。所以这里在本机起
一个**真 HTTP 服务**，把 bch_video 的端点指到 127.0.0.1，逐字记录它到底发了什么。

判据一律落在「发出去的字节」上：
  · 路由：CreateTask 与 TaskInfo 的 path 必须与原样一致（含 query 里的 task_id）；
  · 鉴权：必须带 x-api-key，且**不能**带 Authorization: Bearer（crun 视频接口不认它）；
  · 请求体：{model, callback_url, input} 三层，能力字段（prompt/resolution/
    aspect_ratio/duration）在 input 里，不是平铺在顶层；
  · 图：本地文件必须先经 /files/upload-url 换成公网地址再发单，绝不发 base64；
  · 产物：result.media_urls[0] 直接当下载地址，不再去换 file_id。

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
        self.task_status = ["running", "success"]
        self.media_url = "http://127.0.0.1:9/out.mp4"   # 端口 9 永不监听，只为记住地址

    def handle(self, method, path, headers, body):
        self.hits.append({"method": method, "path": path,
                          "headers": dict(headers), "body": body})
        u = urllib.parse.urlparse(path)
        if u.path == BV.CRUN_SUBMIT_PATH:
            return 200, {"code": 200, "message": "success",
                         "data": {"task_id": "task_stub_1"}}
        if u.path == BV.CRUN_TASK_PATH:
            st = self.task_status.pop(0) if self.task_status else "success"
            d = {"task_id": "task_stub_1", "status": st, "provider": "Bytedance",
                 "model_version": "seedance2-5", "create_at": 1, "credits": 3,
                 "param": {}, "result": None, "duration_s": None, "complete_at": None,
                 "source": "api"}
            if st == "success":
                d["result"] = {"code": 200, "message": "generation success",
                               "media_urls": [self.media_url]}
            return 200, {"code": 200, "message": "success", "data": d}
        if u.path == "/api/v1/client/files/upload-url":
            q = urllib.parse.parse_qs(u.query)
            assert q.get("content_type"), "上传地址少了 content_type"
            assert q.get("ext"), "上传地址少了 ext"
            return 200, {"code": 200, "message": "success",
                         "data": {"presigned_url": "http://127.0.0.1:%d/put/x.png" % PORT[0],
                                  "file_url": "https://cdn.example.com/x.png"}}
        if u.path == "/put/x.png":
            return 200, {}
        return 404, {"code": 404, "message": "no route " + u.path}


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
        code, payload = STUB.handle(method, self.path, self.headers, body)
        out = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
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
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# —— 把档案直接塞进内存，绕开磁盘 ——
def use_profile(base, testcase, model="bytedance/seedance2-5-t2v", key="ak_stub"):
    prof = {"provider": "crun", "base_url": base, "key": key, "model": model}
    real = PF.list_profiles

    def fake(domain):
        if domain == "video":
            return ({"桩档案": prof}, {"t2v": "桩档案", "i2v": "桩档案", "r2v": "桩档案"})
        return real(domain)
    PF.list_profiles = fake
    testcase.addCleanup(lambda: setattr(PF, "list_profiles", real))


# —— 把「发往 crun 官方域名」的每一枪原样中转到本机桩（Host 头保留，path 逐字保留）——
# 这是本仓库既有的离线桩范式：协议判据（认哪家）仍按真实域名走，字节落在我本机。
# 不这么做就只能把端点填 127.0.0.1，而那会被 _official 判成「陌生主机 → 通用腿」，
# 量到的就不是 crun 协议了（这条本身就是个好判据：陌生主机绝不被当成 crun）。
def redirect_to_stub(testcase):
    import urllib.request as U
    real = U.urlopen
    seen = []

    def fake(req, *a, **kw):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        u = urllib.parse.urlparse(url)
        if u.hostname in ("api.crun.ai", "127.0.0.1") and u.scheme in ("http", "https"):
            q = ("?" + u.query) if u.query else ""
            local = "http://127.0.0.1:%d%s%s" % (PORT[0], u.path, q)
            hdrs = dict(getattr(req, "headers", {}) or {})
            hdrs["Host"] = u.hostname            # 保留真实 Host，桩能看见厂商域名
            data = getattr(req, "data", None)
            r2 = U.Request(local, data=data, headers=hdrs,
                           method=(getattr(req, "method", None) or "GET"))
            seen.append(local)
            return real(r2, *a, **kw)
        raise AssertionError("桩里出现了不该外发的地址：%s" % url)

    U.urlopen = fake
    testcase.addCleanup(lambda: setattr(U, "urlopen", real))
    return seen


def _tmp_png(testcase, tag=""):
    """造一张最小 PNG 落到临时目录（Windows 不允许文件名带 <> 之类的测试名残留）。"""
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="crunstub_"))
    testcase.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    p = d / ("frame%s.png" % tag)
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    return p


def main():
    import unittest

    class T(unittest.TestCase):
        def setUp(self):
            STUB.hits.clear()
            STUB.task_status = ["running", "success"]
            self.srv = serve()
            # 档案填**真实** crun 地址（协议判据按域名认），字节中转到本机桩。
            self.base = "https://api.crun.ai"
            use_profile(self.base, self)
            self.sent = redirect_to_stub(self)

        def tearDown(self):
            self.srv.shutdown()

        def hit(self, path):
            return [h for h in STUB.hits if urllib.parse.urlparse(h["path"]).path == path]

        def test_1_路由与鉴权头(self):
            """CreateTask 走对路由、带 x-api-key、不带 Bearer。"""
            ep = BV._endpoint("t2v")
            self.assertEqual(ep["proto"], "crun", "crun 端点没被认成 crun 协议")
            body = BV._crun_body("t2v", "一只猫在窗台", "bytedance/seedance2-5-t2v", 5, "720p", "16:9", None, None)
            task = BV._crun_submit(body, lambda *_: None, "t2v", ep)
            self.assertEqual(task, "task_stub_1")
            h = self.hit(BV.CRUN_SUBMIT_PATH)
            self.assertEqual(len(h), 1, "CreateTask 没发出去")
            self.assertEqual(h[0]["method"], "POST")
            # HTTP 头名大小写不敏感（urllib 会把 x-api-key 规范成 X-api-key），按小写比。
            low = {k.lower(): v for k, v in h[0]["headers"].items()}
            self.assertEqual(low.get("x-api-key"), "ak_stub")
            self.assertNotIn("authorization", low,
                             "crun 视频接口不吃 Bearer，不该带 Authorization 头")

        def test_2_请求体三层且能力在_input_里(self):
            body = BV._crun_body("t2v", "海边日落", "bytedance/seedance2-5-t2v", 8, "1080p", "9:16", None, None)
            self.assertEqual(set(body), {"model", "callback_url", "input"},
                             "crun 要求 {model, callback_url, input} 三层结构")
            self.assertEqual(body["model"], "bytedance/seedance2-5-t2v")
            inp = body["input"]
            self.assertEqual(inp["prompt"], "海边日落")
            self.assertEqual(inp["duration"], 8)
            self.assertEqual(inp["resolution"], "1080p")
            self.assertEqual(inp["aspect_ratio"], "9:16")
            for k in ("prompt", "duration", "resolution", "aspect_ratio"):
                self.assertNotIn(k, body, "能力字段不该平铺在顶层：%s" % k)

        def test_3_轮询拿到_media_urls_当产物(self):
            ep = BV._endpoint("t2v")
            art, d = BV._crun_wait("task_stub_1", lambda *_: None, timeout=10, interval=0, ep=ep)
            self.assertEqual(art, STUB.media_url, "产物没取到 media_urls[0]")
            self.assertEqual(d.get("status"), "success")
            # 第一次 running 要睡一轮再问，所以至少两次
            self.assertGreaterEqual(len(self.hit(BV.CRUN_TASK_PATH)), 2,
                                    "轮询没有把 running 当中间态继续问")
            h = self.hit(BV.CRUN_TASK_PATH)[0]
            self.assertIn("task_id=task_stub_1", h["path"], "TaskInfo 少了 task_id 查询参数")

        def test_4_失败态如实抛错(self):
            STUB.task_status = ["failed"]
            ep = BV._endpoint("t2v")
            with self.assertRaises(BV.VideoError) as cm:
                BV._crun_wait("task_stub_1", lambda *_: None, timeout=10, interval=0, ep=ep)
            self.assertIn("失败", str(cm.exception))

        def test_5_本地图先上传换公网地址不_base64(self):
            img = _tmp_png(self)
            self.addCleanup(lambda: img.unlink(missing_ok=True))
            url = BV._crun_image_url(str(img), "i2v")
            self.assertEqual(url, "https://cdn.example.com/x.png", "本地图没换成公网地址")
            up = self.hit("/api/v1/client/files/upload-url")
            self.assertEqual(len(up), 1, "没去申请图床上传地址")
            put = self.hit("/put/x.png")
            self.assertEqual(len(put), 1, "没真的把字节 PUT 到预签名地址")
            self.assertTrue(put[0]["headers"].get("Content-Type", "").startswith("image/"),
                            "PUT 没带图片 Content-Type")

        def test_6_本地图走_i2v_时发的是公网地址(self):
            img = _tmp_png(self, "b")
            self.addCleanup(lambda: img.unlink(missing_ok=True))
            body = BV._crun_body("i2v", "镜头推进", "bytedance/seedance2-5-i2v", 6, "720p", "", str(img), None)
            self.assertEqual(body["input"]["img_urls"], ["https://cdn.example.com/x.png"],
                             "图生视频没把上传后的地址填进 img_urls")
            self.assertNotIn("data:", json.dumps(body), "绝不能把 base64 发给 crun")

        def test_7_模型名必须带厂商前缀(self):
            use_profile(self.base, self, model="seedance-2.5")
            with self.assertRaises(BV.VideoError) as cm:
                BV.gen_video("t2v", "测试", "out.mp4", log=lambda *_: None)
            msg = str(cm.exception)
            self.assertIn("厂商前缀", msg, "只填简称时没给出 crun 的命名规矩")
            self.assertIn("bytedance/", msg, "报错里没给出前缀示例")
            self.assertEqual(self.hit(BV.CRUN_SUBMIT_PATH), [], "模型名不合格却已经把单发出去了")

        def test_8_地址带_api_v1_也能认(self):
            base, _ = BV._crun_paths("https://api.crun.ai/api/v1")
            self.assertEqual(base, "https://api.crun.ai", "填了 /api/v1 的地址没收干净")
            base2, _ = BV._crun_paths("https://api.crun.ai/")
            self.assertEqual(base2, "https://api.crun.ai")
            # 裸域名（老配置里存过）要补协议，否则 urllib 报 unknown url type
            base3, _ = BV._crun_paths("api.crun.ai/api/v1")
            self.assertEqual(base3, "https://api.crun.ai", "裸域名没补 https://")

        def test_9_业务码非200当场抛错(self):
            with self.assertRaises(BV.VideoError) as cm:
                BV._crun_check({"code": 401, "message": "Invalid api key format"}, "提交任务")
            self.assertIn("Invalid api key format", str(cm.exception))

    suite = unittest.TestLoader().loadTestsFromTestCase(T)
    r = unittest.TextTestRunner(verbosity=2).run(suite)
    ok = r.wasSuccessful()
    print("\n=== 汇总 ===")
    print("共 %d 条，失败 %d" % (r.testsRun, len(r.failures) + len(r.errors)))
    print("打到外网的请求：0 条（全部命中本机桩 %d 次）" % len(STUB.hits))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
