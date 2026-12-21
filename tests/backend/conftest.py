# -*- coding: utf-8 -*-
"""后端测试公共设施：真实 FFmpeg 素材、真实本地服务、真实 HTTP 客户端。

原则：不 mock 引擎、不 mock FFmpeg。测试跑出来的视频必须是能 probe 的真文件。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# 本机壳（guardian / 原引擎启动器）派生子进程前会归一化 NO_PROXY 里的 `[::1]`；
# 测试进程不经过那层，若直接继承带方括号的 NO_PROXY，httpx 会在建客户端时抛
# `Invalid port: ':1]'`，让模型探针用例整片假红。这里复用同一份实现。
import importlib.util as _ilu  # noqa: E402

_spec = _ilu.spec_from_file_location("_desktop_proxy_env", ROOT / "desktop" / "proxy_env.py")
_proxy_env = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_proxy_env)
_proxy_env.sanitize_no_proxy_env(os.environ)

from jiuri.engine.ffmpeg import find_tools  # noqa: E402


def _ffmpeg() -> str:
    ffmpeg, ffprobe = find_tools()
    if not ffmpeg or not ffprobe:
        pytest.skip("测试环境缺少 ffmpeg/ffprobe")
    return ffmpeg


def make_clip(path: Path, seconds: float = 3.0, size: str = "640x360",
              pattern: str = "testsrc", audio: bool = True, fps: int = 30) -> Path:
    ffmpeg = _ffmpeg()
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"{pattern}=size={size}:rate={fps}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440"]
    cmd += ["-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "96k"]
    cmd += [str(path)]
    subprocess.run(cmd, check=True, timeout=120,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return path


@pytest.fixture(scope="session")
def media() -> dict:
    """中文 + 空格路径的真实素材（契约里点名的回归项）。"""
    base = ROOT / ".pytest-media" / "素材 测试"
    clips = {
        "a": make_clip(base / "视频 一.mp4", 4.0, "640x360"),
        "b": make_clip(base / "视频 二.mp4", 3.0, "480x640", pattern="smptebars"),
        "c": make_clip(base / "视频 三.mp4", 5.0, "720x1280", pattern="testsrc2"),
        "ref": make_clip(base / "参考 视频.mp4", 6.0, "1280x720", pattern="smptebars",
                         audio=False),
        "noaudio": make_clip(base / "无音轨 素材.mp4", 2.0, "640x360", audio=False),
    }
    corrupt = base / "坏素材.mp4"
    corrupt.write_bytes(b"not a video at all")
    clips["corrupt"] = corrupt
    return clips


class Api:
    """极简 HTTP 客户端：只依赖标准库，避免测试框架与生产依赖纠缠。"""

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def _request(self, method: str, path: str, body=None, token=None, timeout=60):
        import urllib.error
        import urllib.request
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        tok = self.token if token is None else token
        if tok:
            req.add_header("Authorization", "Bearer " + tok)
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = resp.headers.get("Content-Type", "")
                raw_bytes = resp.read()
                headers = {k.lower(): v for k, v in resp.headers.items()}
                if "application/json" in ctype:
                    raw = raw_bytes.decode("utf-8", "replace")
                    return resp.status, (json.loads(raw) if raw else {}), headers
                return resp.status, raw_bytes, headers
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw else {}
            except ValueError:
                payload = {"raw": raw}
            return exc.code, payload, {k.lower(): v for k, v in exc.headers.items()}

    def get(self, path: str, token=None, timeout=60):
        return self._request("GET", path, None, token, timeout)

    def post(self, path: str, body=None, token=None, timeout=120):
        return self._request("POST", path, body or {}, token, timeout)

    def put(self, path: str, body=None):
        return self._request("PUT", path, body or {})

    def delete(self, path: str):
        return self._request("DELETE", path, None)

    def import_assets(self, paths: list[str]) -> dict:
        status, body, _ = self.post("/api/v1/assets/import", {"paths": paths})
        assert status == 200, body
        return body

    def create(self, body: dict):
        return self.post("/api/v1/tasks", body)

    def wait(self, task_id: str, timeout: float = 180.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, snap, _ = self.get(f"/api/v1/tasks/{task_id}")
            assert status == 200, snap
            if snap["state"] in ("succeeded", "failed", "cancelled"):
                return snap
            time.sleep(0.15)
        raise AssertionError(f"任务 {task_id} 在 {timeout}s 内未结束")

    def events(self, task_id: str, after_seq: int = 0, timeout: float = 180):
        """SSE 流：逐条产出事件 dict，直到连接关闭。"""
        import urllib.request
        req = urllib.request.Request(
            self.base_url + f"/api/v1/tasks/{task_id}/events?after_seq={after_seq}")
        req.add_header("Authorization", "Bearer " + self.token)
        resp = urllib.request.urlopen(req, timeout=timeout)
        try:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data: "):
                    yield json.loads(line[6:])
        finally:
            resp.close()


@pytest.fixture()
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    from jiuri.server import JiuriService
    svc = JiuriService(token="test-token")
    svc.start()
    yield svc
    svc.stop()


@pytest.fixture()
def api(service) -> Api:
    return Api(service.base_url, service.token)


@pytest.fixture()
def imported(api, media) -> dict:
    body = api.import_assets([str(media["a"]), str(media["b"]), str(media["c"]),
                              str(media["noaudio"]), str(media["ref"])])
    assert len(body["assets"]) == 5, body
    by_name = {a["name"]: a for a in body["assets"]}
    return by_name


def mix_request(asset_ids: list[str], out_dir: Path, **options) -> dict:
    opts = {
        "golden_three_seconds": True,
        "shuffle_shots": True,
        "micro_zoom": False,
        "width": 540,
        "height": 960,
        "fps": 30,
        "target_duration_seconds": 6,
        "output_count": 1,
    }
    opts.update(options)
    return {
        "schema_version": 1,
        "client_request_id": "test-" + os.urandom(6).hex(),
        "type": "mix",
        "inputs": {"asset_ids": asset_ids, "reference_asset_id": None, "shot_mapping": []},
        "options": opts,
        "output_dir": str(out_dir),
    }


def probe_duration(path: str | Path) -> float:
    from jiuri.engine.ffmpeg import FFmpegRunner
    return FFmpegRunner().probe(path).duration


def ffmpeg_children(pid: int) -> list:
    psutil = pytest.importorskip("psutil")
    try:
        parent = psutil.Process(pid)
    except Exception:
        return []
    out = []
    for child in parent.children(recursive=True):
        try:
            if "ffmpeg" in (child.name() or "").lower():
                out.append(child)
        except Exception:
            continue
    return out
