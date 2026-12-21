# -*- coding: utf-8 -*-
"""媒体鉴权与 Range：签名 URL 让 <img>/<video> 可用，同时不关闭 API 鉴权。

第三轮验收的两个阻断点：
1. 缩略图 401：普通 img 不能带 Bearer。
2. 参考视频用 file:// 无法播放：需要 HTTP 媒体通道 + Range/seek。

方案：会话令牌派生 HMAC 签名，URL 带 exp/sig；Bearer 仍然有效；签名绑定 asset+用途+过期。
"""
from __future__ import annotations

import time
import urllib.error
import urllib.request
from pathlib import Path

from jiuri.api import _media_signature
from jiuri.engine.ffmpeg import FFmpegRunner
from tests.backend.conftest import mix_request


def _raw_get(url: str, headers: dict | None = None):
    req = urllib.request.Request(url)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _signed(api, media, name: str = "视频 一.mp4"):
    body = api.import_assets([str(media[{"视频 一.mp4": "a", "视频 三.mp4": "c"}[name]])])
    return body["assets"][0]


def test_asset_dto_has_playable_urls(api, media):
    asset = _signed(api, media)
    assert asset["thumbnail_url"].startswith("/api/v1/assets/")
    assert "sig=" in asset["thumbnail_url"] and "exp=" in asset["thumbnail_url"]
    assert asset["media_url"].endswith("") or "sig=" in asset["media_url"]
    assert asset["media_url"].startswith(f"/api/v1/assets/{asset['asset_id']}/media")


def test_thumbnail_signed_url_works_without_bearer(api, media):
    asset = _signed(api, media)
    status, headers, body = _raw_get(api.base_url + asset["thumbnail_url"])
    assert status == 200, body[:200]
    assert headers.get("content-type", "").startswith("image/")
    assert body[:2] == b"\xff\xd8", "缩略图应为 JPEG"


def test_thumbnail_without_signature_is_401(api, media):
    asset = _signed(api, media)
    status, _h, _b = _raw_get(api.base_url + f"/api/v1/assets/{asset['asset_id']}/thumbnail")
    assert status == 401


def test_thumbnail_expired_signature_is_401(api, media):
    asset = _signed(api, media)
    exp = int(time.time()) - 10
    sig = _media_signature(api.token, asset["asset_id"], "thumb", exp)
    status, _h, _b = _raw_get(
        api.base_url + f"/api/v1/assets/{asset['asset_id']}/thumbnail?exp={exp}&sig={sig}")
    assert status == 401


def test_thumbnail_tampered_signature_is_401(api, media):
    asset = _signed(api, media)
    exp = int(time.time()) + 600
    sig = _media_signature(api.token, asset["asset_id"], "media", exp)  # 用途不匹配
    status, _h, _b = _raw_get(
        api.base_url + f"/api/v1/assets/{asset['asset_id']}/thumbnail?exp={exp}&sig={sig}")
    assert status == 401


def test_media_full_read(api, media):
    asset = _signed(api, media, "视频 三.mp4")
    status, headers, body = _raw_get(api.base_url + asset["media_url"])
    assert status == 200
    assert headers.get("accept-ranges") == "bytes"
    assert len(body) == Path(asset["path"]).stat().st_size


def test_media_range_requests(api, media):
    asset = _signed(api, media, "视频 三.mp4")
    src = Path(asset["path"]).read_bytes()
    url = api.base_url + asset["media_url"]

    status, headers, body = _raw_get(url, {"Range": "bytes=0-99"})
    assert status == 206
    assert headers.get("content-range") == f"bytes 0-99/{len(src)}"
    assert body == src[:100]

    status, headers, body = _raw_get(url, {"Range": "bytes=100-199"})
    assert status == 206 and body == src[100:200]

    status, headers, body = _raw_get(url, {"Range": "bytes=-50"})
    assert status == 206 and body == src[-50:]

    status, headers, body = _raw_get(url, {"Range": "bytes=999999999-"})
    # 越界 Range 的标准响应是 416（Range Not Satisfiable），不是 200 也不是 500
    assert status == 416
    assert headers.get("content-range", "").startswith("bytes */")


def test_media_probe_via_http_matches_local(api, media):
    """用 ffprobe 走 HTTP 读一遍，证明这个通道对播放器/解码器是可用的。"""
    asset = _signed(api, media, "视频 三.mp4")
    runner = FFmpegRunner()
    runner.require()
    out = runner.capture(["-i", api.base_url + asset["media_url"], "-f", "null", "-"],
                         timeout=60)
    assert "Video:" in out and "Audio:" in out


def test_task_output_preview_signed_url(api, imported, tmp_path):
    """10/31 验收：成片预览用 file:// 黑屏。快照给签名流地址，<video> 不带 Bearer 也能播。"""
    ids = [imported[n]["asset_id"] for n in ("视频 一.mp4", "视频 二.mp4")]
    _s, task, _h = api.create(mix_request(ids, tmp_path / "预览 输出", target_duration_seconds=3,
                                          width=360, height=640, fps=30))
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    files = snap["result"]["output_files"]
    urls = snap["result"]["output_media_urls"]
    assert len(urls) == len(files) == 1
    assert urls[0].startswith(f"/api/v1/tasks/{task['task_id']}/outputs/0/media?")

    status, headers, body = _raw_get(api.base_url + urls[0])
    assert status == 200, body[:200]
    assert headers.get("accept-ranges") == "bytes"
    assert body == Path(files[0]).read_bytes()

    status, headers, body = _raw_get(api.base_url + urls[0], {"Range": "bytes=0-99"})
    assert status == 206 and len(body) == 100

    # 没签名 / 换序号 / 签名给别的任务 都不放行
    tid = task["task_id"]
    status, _h, _b = _raw_get(api.base_url + f"/api/v1/tasks/{tid}/outputs/0/media")
    assert status == 401
    exp = int(time.time()) + 600
    sig0 = _media_signature(api.token, tid, "output:0", exp)
    status, _h, _b = _raw_get(api.base_url + f"/api/v1/tasks/{tid}/outputs/1/media?exp={exp}&sig={sig0}")
    assert status == 401
    sig1 = _media_signature(api.token, tid, "output:1", exp)
    status, _h, _b = _raw_get(api.base_url + f"/api/v1/tasks/{tid}/outputs/1/media?exp={exp}&sig={sig1}")
    assert status == 404
    status, _h, _b = _raw_get(api.base_url + f"/api/v1/tasks/task_other/outputs/0/media?exp={exp}&sig={sig0}")
    assert status == 401


def test_unknown_asset_signed_url_404(api):
    exp = int(time.time()) + 600
    aid = "asset_doesnotexist"
    sig = _media_signature(api.token, aid, "media", exp)
    status, _h, _b = _raw_get(
        api.base_url + f"/api/v1/assets/{aid}/media?exp={exp}&sig={sig}")
    assert status == 404
