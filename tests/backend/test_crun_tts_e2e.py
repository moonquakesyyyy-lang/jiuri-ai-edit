#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_crun_tts_e2e.py —— Crun TTS 协议的离线桩式 E2E（零网络零花费）。

为什么要有它：crun 的配音走自家 CreateTask + TaskInfo 异步协议，和 OpenAI 兼容腿
四样都不同（路由 / 鉴权头 / 请求体 / 产物字段）。真发一次单要花钱，而协议对不对
在发单之前就该量出来。所以这里在本机起一个**真 HTTP 服务**，把 crun_tts 的地址
指到 127.0.0.1，逐字记录它到底发了什么。

判据一律落在「发出去的字节」上：
  · 路由：CreateTask / TaskInfo 的 path 与原样一致（含 query 里的 task_id）；
  · 鉴权：必须带 x-api-key，且**不能**带 Authorization: Bearer（Crun 不认它）；
  · 请求体：{model, input:{text, voice}}，且不含 language_type（文档没这一格）；
  · 产物：从 result.audio_url 下回来、经 ffmpeg 转成**真 mp3**，不是把 wav 改个后缀
    ——「名字叫 mp3、内容是 wav」是这个项目踩过的老坑（缺陷 #114 那一族）。
零花费判据：桩里任何非白名单路径都 404 并记账，跑完断言「没有一条请求发到外网」。
"""
import json
import math
import struct
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"
sys.path.insert(0, str(SRC))

import bch_cloud as C  # noqa: E402

CREATE_PATH = "/api/v1/client/job/CreateTask"
TASK_PATH = "/api/v1/client/job/TaskInfo"


def _wav_bytes(seconds=0.3, rate=16000, freq=440):
    """合成一段真 WAV（纯 stdlib，不引第三方库）。"""
    n = int(seconds * rate)
    frames = bytearray()
    for i in range(n):
        frames += struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
    data = bytes(frames)
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


class Stub:
    """记录每一次请求；按路径回固定回包。"""

    def __init__(self):
        self.hits = []
        self.task_status = ["running", "success"]
        self.create_reply = None          # 非 None 时覆盖 CreateTask 的 HTTP 状态与包体

    def handle(self, method, path, headers, body):
        self.hits.append({"method": method, "path": path,
                          "headers": dict(headers), "body": body})
        u = urllib.parse.urlparse(path)
        if u.path == CREATE_PATH:
            if self.create_reply is not None:
                return self.create_reply
            return 200, {"code": 200, "message": "success",
                         "data": {"task_id": "tts_stub_1"}}
        if u.path == TASK_PATH:
            st = self.task_status.pop(0) if self.task_status else "success"
            d = {"task_id": "tts_stub_1", "status": st}
            if st == "success":
                d["result"] = {"audio_url": self.audio_url}
            return 200, {"code": 200, "message": "success", "data": d}
        if u.path == "/out.wav":
            return 200, _wav_bytes()
        return 404, {"code": 404, "message": "no route " + u.path}

    def paths(self):
        return [urllib.parse.urlparse(h["path"]).path for h in self.hits]

    def find(self, path):
        for h in self.hits:
            if urllib.parse.urlparse(h["path"]).path == path:
                return h
        return None


STUB = Stub()
PORT = [0]


class _H(BaseHTTPRequestHandler):
    def _do(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            body = raw.decode("utf-8", "replace")
        status, payload = STUB.handle(method, self.path, self.headers, body)
        data = payload if isinstance(payload, bytes) else json.dumps(
            payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type",
                         "audio/wav" if isinstance(payload, bytes) else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._do("GET")

    def do_POST(self):
        self._do("POST")

    def log_message(self, *a):
        pass


@pytest.fixture()
def stub():
    global STUB
    STUB = Stub()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    PORT[0] = srv.server_address[1]
    STUB.audio_url = "http://127.0.0.1:%d/out.wav" % PORT[0]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield STUB, "http://127.0.0.1:%d" % PORT[0]
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)


def _need_ffmpeg():
    from bch_core import FFMPEG

    if not FFMPEG or not Path(FFMPEG).is_file():
        pytest.skip("本机没有随包 ffmpeg，转码段跳过")


def test_crun_tts_e2e_success(stub, tmp_path):
    """成功路径：字段按预期发 → 取到音频地址 → 下回来 → 转成真 mp3。"""
    _need_ffmpeg()
    s, base = stub
    out = tmp_path / "voice.mp3"

    result = C.crun_tts(base, "ak_stub", "今天天气真好，适合出门散步。", str(out),
                        voice="Cherry", timeout=30, log=lambda *_: None)

    # ---- 1. 路由与鉴权：只发到本机桩，且只带 x-api-key ----
    assert set(s.paths()) == {CREATE_PATH, TASK_PATH, "/out.wav"}, s.paths()
    create = s.find(CREATE_PATH)
    assert create["method"] == "POST"
    hdrs = {k.lower(): v for k, v in create["headers"].items()}
    assert hdrs.get("x-api-key") == "ak_stub"
    assert "authorization" not in hdrs, "Crun 不认 Bearer 头，带了反而可能被拒"
    # UA 是真缺陷：Crun 前面挡着 Cloudflare，urllib 默认的 Python-urllib/3.x 会被判成
    # 指纹可疑直接回 403 error code 1010（既不像字段错也不像鉴权错，最难查）。
    # 实测把 UA 换成正经浏览器串，403 立刻变 402（余额不足）——说明拦的是指纹不是协议。
    ua = hdrs.get("user-agent", "")
    assert ua.startswith("Mozilla/5.0"), "少了正经 User-Agent，会被 Cloudflare 拦成 403/1010"
    assert "Python-urllib" not in ua

    # ---- 2. 请求体：三层结构，且不含 language_type ----
    assert create["body"] == {
        "model": "qwen3-tts/speech-synthesis",
        "input": {"text": "今天天气真好，适合出门散步。", "voice": "Cherry"},
    }
    assert "language_type" not in json.dumps(create["body"], ensure_ascii=False)

    # ---- 3. 轮询：带 task_id，且先 running 后 success 都能走通 ----
    task = s.find(TASK_PATH)
    assert task["method"] == "GET"
    assert urllib.parse.parse_qs(urllib.parse.urlparse(task["path"]).query)["task_id"] == ["tts_stub_1"]
    assert s.paths().count(TASK_PATH) == 2, "running 那一次应当继续轮询，不能当成功"

    # ---- 4. 产物：真的是 mp3，不是改后缀的 wav ----
    assert result == str(out)
    assert out.is_file()
    raw = out.read_bytes()
    assert len(raw) > 512
    assert not raw.startswith(b"RIFF"), "产物仍是 wav 容器：转码没生效"
    assert raw[:3] == b"ID3" or raw[:2] == b"\xff\xfb", raw[:8]


def test_crun_tts_e2e_accepts_base_url_with_api_v1(stub, tmp_path):
    """用户把 /api/v1 一起填进地址时，路由不能拼成 .../api/v1/api/v1/..."""
    _need_ffmpeg()
    s, base = stub
    out = tmp_path / "voice2.mp3"
    C.crun_tts(base + "/api/v1", "ak_stub", "你好", str(out), timeout=30, log=lambda *_: None)
    assert set(s.paths()) == {CREATE_PATH, TASK_PATH, "/out.wav"}, s.paths()
    assert out.is_file() and out.stat().st_size > 512


def test_crun_tts_e2e_reports_create_failure(stub, tmp_path):
    """提交被拒：把厂商的包体原样带进报错，别只说「失败了」。"""
    s, base = stub
    s.create_reply = (400, {"code": 400, "message": "invalid field 'input'"})
    with pytest.raises(RuntimeError) as exc:
        C.crun_tts(base, "ak_stub", "你好", str(tmp_path / "x.mp3"),
                   timeout=10, log=lambda *_: None)
    assert "提交失败" in str(exc.value)
    assert "invalid field 'input'" in str(exc.value)
    # 提交就失败了，不该再去轮询
    assert TASK_PATH not in s.paths()


def test_crun_tts_e2e_requires_key(stub, tmp_path):
    """没填密钥时在发请求前就报错，别发一个匿名请求去换 401。"""
    s, base = stub
    with pytest.raises(RuntimeError) as exc:
        C.crun_tts(base, "", "你好", str(tmp_path / "y.mp3"), timeout=10, log=lambda *_: None)
    assert "API Key" in str(exc.value)
    assert s.hits == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
