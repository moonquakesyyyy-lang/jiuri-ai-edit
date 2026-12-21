"""Real local HTTP tests of original-workbench session exchange and CSRF checks."""
import importlib.util
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request


def load_bootstrap():
    script = Path(__file__).resolve().parents[2] / "legacy_compat" / "legacy_bootstrap.py"
    spec = importlib.util.spec_from_file_location("session_bootstrap_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def legacy_session():
    module = load_bootstrap()
    app = FastAPI()

    @app.get("/api/check")
    @app.post("/api/check")
    def check(request: Request):
        return {"ok": True, "translated": request.headers.get("X-BCH-Token") == "control-secret"}

    @app.get("/")
    def home():
        return {"page": True}

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    launch_url = module.install_session_auth(app, "control-secret", port)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_config=None, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    ready = False
    while time.monotonic() < deadline:
        if server.started:
            try:  # the bound socket accepts before lifespan completes on Windows
                with urllib.request.urlopen(base + "/", timeout=1):
                    ready = True
                    break
            except (urllib.error.URLError, OSError, ConnectionError):
                pass
        time.sleep(.05)
    if not ready:
        server.should_exit = True
        thread.join(timeout=5)
        pytest.fail("测试用会话服务未能就绪（端口 %d）" % port)
    try:
        yield base, launch_url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        if thread.is_alive():
            pytest.fail("测试用会话服务未能退出")


def fetch(opener, url, method="GET", headers=None):
    # Connection: close 是刻意的：旧服务端会主动关闭空闲连接，客户端复用同一个
    # keep-alive socket 时会随机报 WinError 10053（ConnectionAbortedError），
    # 那是连接复用的竞态，不是会话鉴权行为。每个断言用独立连接即可稳定复现。
    merged = {"Connection": "close"}
    merged.update(headers or {})
    req = urllib.request.Request(url, data=b"{}" if method == "POST" else None,
                                 method=method, headers=merged)
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_api_requires_credential_and_header_auth_works(legacy_session):
    base, launch = legacy_session
    client = urllib.request.build_opener()
    assert "control-secret" not in launch
    assert fetch(client, base + "/api/check")[0] == 401
    status, data = fetch(client, base + "/api/check", headers={"X-BCH-Token": "control-secret"})
    assert status == 200 and data["translated"] is True
    assert fetch(client, launch + "x")[0] == 401


def test_bare_fetch_ui_uses_httponly_cookie_and_same_origin_writes(legacy_session):
    base, launch = legacy_session
    jar = CookieJar()
    client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    assert fetch(client, launch)[0] == 200
    cookies = list(jar)
    assert len(cookies) == 1 and cookies[0].has_nonstandard_attr("HttpOnly")
    assert fetch(client, base + "/api/check")[1]["translated"] is True
    assert fetch(client, base + "/api/check", "POST", {"Origin": base})[0] == 200
    assert fetch(client, base + "/api/check", "POST", {"Origin": "http://127.0.0.1:1"})[0] == 403
    assert fetch(client, base + "/api/check", "POST")[0] == 403


def test_mutable_config_is_per_user_and_binaries_rebind_on_relocation(tmp_path, monkeypatch):
    import configparser
    import sys
    from types import SimpleNamespace
    module = load_bootstrap()
    package = tmp_path / "package"
    package.mkdir()
    shipped = package / "config.ini"
    shipped.write_text("[Hypit]\nnode=OLD_NODE\n[路径]\n输出=输出\n", encoding="utf-8")
    original = shipped.read_bytes()
    data = tmp_path / "user-data"
    data.mkdir()
    portable = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "bch_portable", portable)
    monkeypatch.setattr(module, "PKG_ROOT", package)
    target = module._prepare_user_config(data)
    parser = configparser.ConfigParser()
    parser.read(target, encoding="utf-8")
    assert target.parent == data
    assert parser.get("Hypit", "node") == str(package / "vendor/hypit/node/node.exe")
    assert parser.get("路径", "输出") == str(data / "outputs")
    parser.set("Hypit", "authoring_enabled", "true")
    managed = str(data / 'hypit-local' / 'hypit-projects' / 'authorized-project')
    parser.set('Hypit', 'project', managed)
    parser.set('Hypit', 'execution_runtime', str(Path(managed) / 'hypit.runtime.json'))
    with target.open("w", encoding="utf-8") as stream:
        parser.write(stream)
    moved = tmp_path / "moved-package"
    moved.mkdir()
    (moved / "config.ini").write_bytes(original)
    monkeypatch.setattr(module, "PKG_ROOT", moved)
    module._prepare_user_config(data)
    assert portable._INI.getboolean("Hypit", "authoring_enabled") is True
    assert portable._INI.get('Hypit', 'project') == managed
    assert portable._INI.get('Hypit', 'execution_runtime') == str(Path(managed) / 'hypit.runtime.json')
    assert portable._INI.get("Hypit", "node") == str(moved / "vendor/hypit/node/node.exe")
    assert shipped.read_bytes() == original


def test_staged_bootstrap_matches_build_source():
    root = Path(__file__).resolve().parents[2]
    assert (root / 'legacy/app/src/legacy_bootstrap.py').read_text(encoding='utf-8') == (root / 'legacy_compat/legacy_bootstrap.py').read_text(encoding='utf-8'), '重新构建会覆盖运行副本，必须同时维护legacy_compat入口'
