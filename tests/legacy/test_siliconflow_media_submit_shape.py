#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_siliconflow_media_submit_shape.py —— 混剪云旧路径的发单形状。

背景：bch_siliconflow_media 是「云资产」那条老路（ensure_asset），2026-10 时按万相旧接口
发 image_size/image_url。官方 2026-11 起改成 duration/resolution/ratio/images，
旧字段仍收但**静默忽略**——最坏后果是 9:16 竖屏被按默认 16:9 出片，钱照扣、片子不对。
本文件只量「发出去的字节」，零网络、零计费。

桩的语义：http(method, url, payload, key, timeout) → (content_type, bytes)，
任何不在预期内的 URL 直接断言失败。
"""
import base64
import json
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"
sys.path.insert(0, str(SRC))

import bch_siliconflow_media as SF  # noqa: E402

CFG = {"api_key": "sk-test-1234567890", "base_url": "https://api.siliconflow.cn/v1"}
QUIET = lambda *_a, **_k: None  # noqa: E731


class Rec:
    """记录请求并回固定包；submit/status 的形状按官方文档。"""

    def __init__(self):
        self.calls = []

    def __call__(self, method, url, payload, key, timeout):
        self.calls.append({"method": method, "url": url, "payload": payload, "key": key})
        if url.endswith("/video/submit"):
            return "application/json", json.dumps({"requestId": "rid-1"}).encode()
        if url.endswith("/video/status"):
            return "application/json", json.dumps({
                "status": "Succeed",
                "results": {"videos": [{"url": "https://cdn.example.com/out.mp4"}]},
            }).encode()
        raise AssertionError("不该请求这个地址：%s" % url)


def _submit(rec, prompt="海边日落", **kw):
    return SF.submit_video(CFG, prompt, http=rec, log=QUIET, **kw)


def test_default_body_uses_current_schema():
    rec = Rec()
    rid = _submit(rec)
    assert rid == "rid-1"
    assert len(rec.calls) == 1
    call = rec.calls[0]
    assert call["url"] == "https://api.siliconflow.cn/v1/video/submit"
    assert call["key"] == CFG["api_key"]
    assert call["payload"] == {
        "model": "MiniMaxAI/MiniMax-H3",
        "prompt": "海边日落",
        "duration": 5,
        "resolution": "768p",
        "ratio": "9:16",
    }


def test_legacy_fields_are_not_sent():
    """旧字段在服务端被忽略；继续发只会让「以为设了竖屏」的错觉留着。"""
    rec = Rec()
    _submit(rec, image_size="1280x720", negative_prompt="不要水印")
    body = rec.calls[0]["payload"]
    for gone in ("image_size", "image_url", "negative_prompt"):
        assert gone not in body, body


@pytest.mark.parametrize("size,ratio", [
    ("1280x720", "16:9"), ("720x1280", "9:16"), ("960x960", "1:1")])
def test_legacy_image_size_maps_to_ratio(size, ratio):
    rec = Rec()
    _submit(rec, image_size=size)
    assert rec.calls[0]["payload"]["ratio"] == ratio


def test_explicit_ratio_resolution_duration_win():
    rec = Rec()
    _submit(rec, image_size="960x960", ratio="4:3", resolution="480P", duration="12")
    body = rec.calls[0]["payload"]
    assert body["ratio"] == "4:3"
    assert body["resolution"] == "480p"
    assert body["duration"] == 12


@pytest.mark.parametrize("bad", [4, 16, "abc", None])
def test_duration_out_of_range_rejected_before_send(bad):
    rec = Rec()
    with pytest.raises(SF.ProviderError):
        _submit(rec, duration=bad)
    assert rec.calls == []


def test_unknown_ratio_and_resolution_rejected_before_send():
    rec = Rec()
    with pytest.raises(SF.ProviderError):
        _submit(rec, image_size="1920x1080")
    with pytest.raises(SF.ProviderError):
        _submit(rec, resolution="720p")
    assert rec.calls == []


def test_i2v_public_url_passes_through():
    rec = Rec()
    _submit(rec, i2v_image="https://example.com/first.png")
    assert rec.calls[0]["payload"]["images"] == [
        {"url": "https://example.com/first.png", "role": "first_frame"}]


def test_i2v_data_url_passes_through():
    rec = Rec()
    data = "data:image/png;base64," + base64.b64encode(b"png-bytes").decode()
    _submit(rec, i2v_image=data)
    assert rec.calls[0]["payload"]["images"][0]["url"] == data


def test_i2v_local_file_becomes_data_url(tmp_path):
    img = tmp_path / "first.jpg"
    img.write_bytes(b"jpeg-bytes")
    rec = Rec()
    _submit(rec, i2v_image=str(img))
    url = rec.calls[0]["payload"]["images"][0]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"jpeg-bytes"


def test_i2v_unreadable_value_rejected_before_send():
    rec = Rec()
    with pytest.raises(SF.ProviderError):
        _submit(rec, i2v_image="not-a-path-or-url")
    assert rec.calls == []


def test_missing_key_stops_before_network():
    rec = Rec()
    with pytest.raises(SF.ProviderError):
        SF.submit_video({"base_url": CFG["base_url"]}, "海边日落", http=rec, log=QUIET)
    assert rec.calls == []


def test_wan_still_selectable_and_price_known():
    rec = Rec()
    _submit(rec, model="Wan-AI/Wan2.2-T2V-A14B")
    assert rec.calls[0]["payload"]["model"] == "Wan-AI/Wan2.2-T2V-A14B"
    assert SF.unit_price_cny("Wan-AI/Wan2.2-T2V-A14B") == 2.0
    # H3 的价目要登录才看得到：查不到就不猜，预算闸门会要求显式授权。
    assert SF.unit_price_cny(SF.DEFAULT_VIDEO_MODEL) is None


def test_status_response_still_maps_to_download_url():
    rec = Rec()
    st = SF.query_video(CFG, "rid-1", http=rec, log=QUIET)
    assert rec.calls[0]["url"] == "https://api.siliconflow.cn/v1/video/status"
    assert rec.calls[0]["payload"] == {"requestId": "rid-1"}
    assert st == {"status": "succeeded", "raw": "Succeed",
                  "url": "https://cdn.example.com/out.mp4", "reason": ""}


RELAY = {"api_key": "sk-relay-1234567890", "base_url": "https://relay.example.com/v1"}


@pytest.mark.parametrize("base,want", [
    ("https://api.siliconflow.cn/v1", True),
    ("https://API.SiliconFlow.cn/v1", True),
    ("https://relay.example.com/v1", False),
    ("https://api.siliconflow.cn.evil.com/v1", False),
    ("http://127.0.0.1:8000/v1", False),
])
def test_official_base_recognizes_only_vendor_host(base, want):
    assert SF._official_base(base) is want


def test_relay_keeps_raw_duration_resolution_ratio():
    """中转放宽了哪一档代码猜不到：20 秒 / 1080p / 2:1 原样发出去。"""
    rec = Rec()
    SF.submit_video(RELAY, "海边日落", http=rec, log=QUIET,
                    duration=20, resolution="1080p", ratio="2:1")
    call = rec.calls[0]
    assert call["url"] == "https://relay.example.com/v1/video/submit"
    body = call["payload"]
    assert body["duration"] == 20
    assert body["resolution"] == "1080p"
    assert body["ratio"] == "2:1"


def test_relay_unknown_ratio_and_resolution_pass_through():
    rec = Rec()
    SF.submit_video(RELAY, "海边日落", http=rec, log=QUIET,
                    image_size="1280x720", duration=6, resolution="4K", ratio="7:5")
    body = rec.calls[0]["payload"]
    assert body["resolution"] == "4K"
    assert body["ratio"] == "7:5"


def test_relay_still_rejects_unparseable_duration_and_derivable_ratio():
    """协议形状照旧：duration 是整数字段，比例必须有来源；这两条不是厂商档位。"""
    rec = Rec()
    with pytest.raises(SF.ProviderError):
        SF.submit_video(RELAY, "海边日落", http=rec, log=QUIET, duration="abc")
    with pytest.raises(SF.ProviderError):
        SF.submit_video(RELAY, "海边日落", http=rec, log=QUIET, image_size="1920x1080")
    assert rec.calls == []


def test_relay_i2v_shape_unchanged():
    rec = Rec()
    SF.submit_video(RELAY, "海边日落", http=rec, log=QUIET,
                    i2v_image="https://example.com/first.png", duration=20)
    assert rec.calls[0]["payload"]["images"] == [
        {"url": "https://example.com/first.png", "role": "first_frame"}]
    assert rec.calls[0]["payload"]["duration"] == 20
