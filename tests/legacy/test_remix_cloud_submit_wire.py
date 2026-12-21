#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_remix_cloud_submit_wire.py —— 混剪云编排层的端到端离线判据。

适配层单测只能证明 submit_video 自己发得对；这里要证明「编排层（ensure_asset）真的把
新字段送上网」，覆盖预算闸门 → 提交 → 轮询 → 下载 → 发布整条链。

零花费：传输用 bch_remix_mock_provider（不联网），媒体字节由本机 FFmpeg 现做，
本机 ffprobe 验流照常执行——模拟的只是网络与任务状态，不是产物本身。
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "legacy" / "app" / "src"
sys.path.insert(0, str(SRC))

import bch_core  # noqa: E402
import bch_remix_cloud as RC  # noqa: E402
import bch_remix_mock_provider as MP  # noqa: E402
import bch_siliconflow_media as SF  # noqa: E402

CFG = {"api_key": "sk-test-1234567890", "base_url": "https://api.siliconflow.cn/v1"}
QUIET = lambda *_a, **_k: None  # noqa: E731


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """零外发判据：谁忘了注入 http，直接在这条用例里报错，而不是拿假密钥去撞真服务。"""
    def boom(*_a, **_k):
        raise AssertionError("测试里出现了真实 HTTP 调用：传输桩没接上")
    monkeypatch.setattr(SF, "_real_http", boom)


@pytest.fixture(scope="module")
def video_bytes(tmp_path_factory):
    if not bch_core.FFMPEG:
        pytest.skip("本机没有 FFmpeg，做不出可验流的媒体")
    out = tmp_path_factory.mktemp("media") / "src.mp4"
    cp = subprocess.run(
        [bch_core.FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc=size=320x240:rate=12", "-t", "6",
         "-pix_fmt", "yuv420p", "-c:v", "mpeg4", str(out)],
        capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr[-1500:]
    return out.read_bytes()


def _ctx(tmp_path, provider, budget):
    return {
        "config": lambda kind: dict(CFG),
        "store_dir": str(tmp_path / "store"),
        "assets_dir": str(tmp_path / "assets"),
        "budget": budget,
        "http": provider,
        "poll_interval": 0,
        "poll_timeout": 10,
    }


def test_ensure_asset_sends_current_schema_end_to_end(tmp_path, video_bytes):
    http = MP.MockProvider(video_bytes)
    asked = []

    def budget(estimated, spec):
        asked.append(estimated)
        return True

    asset = RC.ensure_asset({"kind": "video", "prompt": "海边日落",
                             "image_size": "720x1280"},
                            _ctx(tmp_path, http, budget), http=http, log=QUIET)

    assert asset["status"] == "succeeded", asset
    assert Path(asset["path"]).is_file() and Path(asset["path"]).stat().st_size > 0
    assert http.calls["video_submit"] == 1 and http.calls["status"] == 1 \
        and http.calls["download"] == 1, http.calls

    body = json.loads(http.requests[0][2])
    assert body == {"model": "MiniMaxAI/MiniMax-H3", "prompt": "海边日落",
                    "duration": 5, "resolution": "768p", "ratio": "9:16"}
    # H3 价目要登录才可见：闸门必须先被问一次「单价未知，是否授权」，不许静默放行。
    assert asked == [None], asked


def test_ensure_asset_carries_i2v_first_frame(tmp_path, video_bytes):
    http = MP.MockProvider(video_bytes)
    asset = RC.ensure_asset(
        {"kind": "video", "prompt": "镜头推进", "image_size": "1280x720",
         "i2v_image": "https://example.com/first.png"},
        _ctx(tmp_path, http, lambda est, spec: True), http=http, log=QUIET)

    assert asset["status"] == "succeeded", asset
    body = json.loads(http.requests[0][2])
    assert body["ratio"] == "16:9"
    assert body["images"] == [{"url": "https://example.com/first.png",
                               "role": "first_frame"}]
    assert "image_url" not in body


def test_ensure_asset_refuses_before_network_without_budget(tmp_path, video_bytes):
    http = MP.MockProvider(video_bytes)
    ctx = _ctx(tmp_path, http, lambda est, spec: False)
    with pytest.raises(RC.BudgetRefused):
        RC.ensure_asset({"kind": "video", "prompt": "海边日落"}, ctx, log=QUIET)
    assert http.calls["video_submit"] == 0 and http.requests == []
