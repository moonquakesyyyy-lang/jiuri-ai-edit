from __future__ import annotations

import io
import socket
import urllib.error
import urllib.request

import pytest

from jiuri.db import Database
from jiuri.plugin_executor import MAX_MEDIA_BYTES, PluginJobExecutor, _SameOriginRedirectHandler


class _Registry:
    pass


def _executor(tmp_path):
    db = Database(tmp_path / "profile.db")
    return PluginJobExecutor(db, _Registry(), tmp_path), db


def _visible_outputs(executor):
    root = executor.data_dir / "generation_stream" / "outputs"
    return sorted(path for path in root.rglob("*") if path.is_file()) if root.exists() else []


def _media_count(db):
    return db.query_one("SELECT COUNT(*) AS n FROM generation_media_files")["n"]


def test_public_cdn_download_is_allowed(tmp_path, monkeypatch):
    executor, db = _executor(tmp_path)
    sockets = []
    monkeypatch.setattr("jiuri.plugin_executor.socket.getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))])
    def connect(address, timeout):
        sock = _FakeSocket(address[0])
        sockets.append(sock)
        return sock

    monkeypatch.setattr("jiuri.plugin_executor.socket.create_connection", connect)

    class _Response:
        status = 200
        body = io.BytesIO(b"cdn!")

        def getheader(self, key, default=None):
            return {"Content-Type": "video/mp4", "Content-Length": "4"}.get(key, default)

        def read(self, size=-1):
            return self.body.read(size)

        def close(self):
            pass

    monkeypatch.setattr("jiuri.plugin_executor._PinnedHTTPConnection.getresponse", lambda self: _Response())
    try:
        saved = executor._download_remote_output(
            "http://cdn.example/media.mp4", fallback_mime="", fallback_kind="video",
            secrets=["channel-key", "channel-secret"])
        assert saved["size_bytes"] == 4
        assert open(saved["path"], "rb").read() == b"cdn!"
        assert b"channel-key" not in b"".join(sock.sent for sock in sockets)
        assert _media_count(db) == 1
    finally:
        executor.shutdown()
        db.close()


class _FakeSocket:
    def __init__(self, address):
        self.address = address
        self.sent = b""

    def getpeername(self):
        return self.address, 80

    def close(self):
        pass

    def sendall(self, data):
        self.sent += data

    def makefile(self, *args, **kwargs):
        return io.BytesIO()


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.7", "169.254.1.1", "::1", "internal.example"])
def test_remote_download_rejects_non_public_destination(tmp_path, monkeypatch, host):
    executor, db = _executor(tmp_path)
    if host == "internal.example":
        monkeypatch.setattr("jiuri.plugin_executor.socket.getaddrinfo", lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 80))])
        url = "http://internal.example/a.mp4"
    else:
        url = f"http://[{host}]/a.mp4" if ":" in host else f"http://{host}/a.mp4"
    try:
        with pytest.raises(RuntimeError, match="SSRF"):
            executor._download_remote_output(url, fallback_mime="", fallback_kind="video", secrets=[])
        assert _visible_outputs(executor) == []
        assert _media_count(db) == 0
    finally:
        executor.shutdown()
        db.close()


def test_remote_download_rejects_redirect_to_private_ip(tmp_path, monkeypatch):
    executor, db = _executor(tmp_path)
    monkeypatch.setattr("jiuri.plugin_executor.socket.getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))])

    class _Response:
        status = 302

        def getheader(self, key, default=None):
            return "http://127.0.0.1/private" if key.lower() == "location" else default

        def close(self):
            pass

    monkeypatch.setattr("jiuri.plugin_executor._PinnedHTTPConnection.getresponse", lambda self: _Response())
    # 必须 mock 真实连接：不 mock 会真连 example IP，代理/NAT 环境下
    # peer 地址与已校验 IP 不一致，先抛连接错误、走不到重定向 SSRF 检查。
    monkeypatch.setattr("jiuri.plugin_executor.socket.create_connection",
                        lambda address, timeout: _FakeSocket(address[0]))
    try:
        with pytest.raises(RuntimeError, match="SSRF"):
            executor._download_remote_output(
                "http://cdn.example/start", fallback_mime="", fallback_kind="video", secrets=[],
                channel_base_url="http://127.0.0.1:8765")
        assert _visible_outputs(executor) == []
        assert _media_count(db) == 0
    finally:
        executor.shutdown()
        db.close()


@pytest.mark.parametrize("size, succeeds", [(8, True), (9, False)])
def test_stream_limit_boundary_is_atomic(tmp_path, monkeypatch, size, succeeds):
    executor, db = _executor(tmp_path)
    monkeypatch.setattr("jiuri.plugin_executor.MAX_MEDIA_BYTES", 8)
    try:
        if succeeds:
            saved = executor.save_media_stream(
                stream=io.BytesIO(b"x" * size), content_length=str(size), role="output",
                mime="video/mp4", fallback_kind="video")
            assert saved["size_bytes"] == size
            assert _media_count(db) == 1
            assert len(_visible_outputs(executor)) == 1
        else:
            with pytest.raises(ValueError, match="超过"):
                executor.save_media_stream(
                    stream=io.BytesIO(b"x" * size), content_length=str(size), role="output",
                    mime="video/mp4", fallback_kind="video")
            assert _media_count(db) == 0
            assert _visible_outputs(executor) == []
    finally:
        executor.shutdown()
        db.close()


def test_real_media_limit_plus_one_is_rejected(tmp_path):
    class _GeneratedStream:
        def __init__(self, remaining):
            self.remaining = remaining

        def read(self, size=-1):
            if self.remaining <= 0:
                return b""
            count = min(size, self.remaining)
            self.remaining -= count
            return b"x" * count

    executor, db = _executor(tmp_path)
    try:
        with pytest.raises(ValueError, match="超过"):
            executor.save_media_stream(
                stream=_GeneratedStream(MAX_MEDIA_BYTES + 1),
                content_length=None, role="output", mime="video/mp4",
                fallback_kind="video")
        assert _visible_outputs(executor) == []
        assert _media_count(db) == 0
    finally:
        executor.shutdown()
        db.close()


def test_early_eof_leaves_no_media_or_part_file(tmp_path, monkeypatch):
    executor, db = _executor(tmp_path)
    monkeypatch.setattr("jiuri.plugin_executor.MAX_MEDIA_BYTES", 8)
    try:
        with pytest.raises(ValueError, match="断流"):
            executor.save_media_stream(
                stream=io.BytesIO(b"abc"), content_length="6", role="output",
                mime="video/mp4", fallback_kind="video")
        assert _visible_outputs(executor) == []
        assert _media_count(db) == 0
    finally:
        executor.shutdown()
        db.close()


def test_local_channel_origin_is_exact_and_request_redirect_stays_same_origin(tmp_path):
    executor, db = _executor(tmp_path)
    try:
        base = "http://127.0.0.1:8765/v1"
        assert executor._channel_local_origin(base) == ("http", "127.0.0.1", 8765)
        with pytest.raises(ValueError, match="精确 origin"):
            executor._validate_channel_request_origin({"url": "http://127.0.0.1:8766/v1/jobs"}, base)
        handler = _SameOriginRedirectHandler()
        request = urllib.request.Request(base)
        with pytest.raises(urllib.error.HTTPError):
            handler.redirect_request(request, None, 302, "Found", {}, "http://10.0.0.1/private")
    finally:
        executor.shutdown()
        db.close()
