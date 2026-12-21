import importlib.util
import inspect
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "desktop"))
import legacy_supervisor


@pytest.fixture(params=["legacy_compat/legacy_bootstrap.py", "legacy/app/src/legacy_bootstrap.py"])
def bootstrap(request):
    spec = importlib.util.spec_from_file_location("readiness_bootstrap_probe", ROOT / request.param)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def runtime():
    return {
        "engine_origin": "legacy", "engine": "original engine",
        "source_version": "3.2.19", "compat_layer_version": "1.1.0",
        "runtime_version": "3.12.10", "runtime_python": "package/python.exe",
        "module_count": 21, "module_ids": ["split", "remix"],
        "source_path": "package/app/src", "data_dir": "test-data",
        "packaged_dependencies": {"hypit": {"self_contained": True}, "kino": {"ok": True}},
    }


def client_for(bootstrap, runtime, health):
    app = FastAPI()
    state = {"service": {"base_url": "http://127.0.0.1:1", "port": 1}}
    bootstrap._register_compat_routes(app, SimpleNamespace(health=health), runtime, state)
    runtime["workbench_url"] = bootstrap.install_session_auth(app, "readiness-test-token", 1)
    runtime["session_auth"] = True
    return TestClient(app)


def test_ready_keeps_identity_and_auth_without_calling_health(bootstrap, runtime):
    def health():
        raise AssertionError("readiness must not call diagnostic health")

    with client_for(bootstrap, runtime, health) as client:
        assert client.get("/api/compat/ready").status_code == 401
        response = client.get("/api/compat/ready", headers={"X-BCH-Token": "readiness-test-token"})
        assert response.status_code == 200
        assert response.json().items() >= runtime.items()
        assert response.json()["service"]["port"] == 1
        endpoint = next(route.endpoint for route in client.app.routes if getattr(route, "path", "") == "/api/compat/ready")
        assert inspect.iscoroutinefunction(endpoint)


def test_ready_responds_while_diagnostic_health_is_blocked(bootstrap, runtime):
    started = threading.Event()
    release = threading.Event()

    def health():
        started.set()
        if not release.wait(10):
            raise RuntimeError("test health release missing")
        return {"ok": True}

    headers = {"X-BCH-Token": "readiness-test-token"}
    with client_for(bootstrap, runtime, health) as client, ThreadPoolExecutor(max_workers=2) as pool:
        blocked = pool.submit(client.get, "/api/compat/health", headers=headers)
        try:
            assert started.wait(5)
            ready = pool.submit(client.get, "/api/compat/ready", headers=headers).result(timeout=2)
            assert ready.status_code == 200
            assert ready.json()["status"] == "ready"
            assert not blocked.done()
        finally:
            release.set()
        assert blocked.result(timeout=5).json()["legacy_health"] == {"ok": True}


def test_health_diagnostic_failure_remains_visible(bootstrap, runtime):
    def health():
        raise RuntimeError("diagnostic read failed")

    headers = {"X-BCH-Token": "readiness-test-token"}
    with client_for(bootstrap, runtime, health) as client:
        assert client.get("/api/compat/ready", headers=headers).json()["status"] == "ready"
        body = client.get("/api/compat/health", headers=headers).json()
        assert body["status"] == "degraded"
        assert "diagnostic read failed" in body["legacy_health_error"]
        assert body["legacy_health"] == {}


def test_supervisor_uses_ready_then_full_health_and_preserves_info(tmp_path, monkeypatch, runtime):
    runtime.update(workbench_url="http://127.0.0.1:1/api/compat/session?ticket=test", session_auth=True)
    requests = []

    def http(url, token="", method="GET", timeout=5):
        requests.append(url)
        assert token == "readiness-test-token"
        if url.endswith("/ready"):
            return {**runtime, "status": "ready"}
        assert url.endswith("/health")
        return {**runtime, "status": "ok", "legacy_health": {"ok": True}, "legacy_health_error": ""}

    monkeypatch.setattr(legacy_supervisor, "_http_json", http)
    supervisor = legacy_supervisor.LegacySupervisor(tmp_path, ready_timeout=1)
    supervisor.base_url = "http://127.0.0.1:1"
    supervisor.token = "readiness-test-token"
    supervisor.proc = SimpleNamespace(poll=lambda: None, pid=123)
    supervisor._wait_ready()
    assert requests == [supervisor.base_url + "/api/compat/ready"]
    assert supervisor.health(fresh=False)["packaged_dependencies"] == runtime["packaged_dependencies"]
    info = supervisor.info()
    assert info["ready"] is True
    for target, source in {
        "workbenchUrl": "workbench_url", "sessionAuth": "session_auth",
        "moduleCount": "module_count", "moduleIds": "module_ids", "sourceVersion": "source_version",
        "compatLayerVersion": "compat_layer_version", "runtimeVersion": "runtime_version",
        "runtimePython": "runtime_python", "sourcePath": "source_path", "dataDir": "data_dir",
    }.items():
        assert info[target] == runtime[source]
    assert supervisor.health(fresh=True)["legacy_health"] == {"ok": True}
    assert requests[-1] == supervisor.base_url + "/api/compat/health"


def test_bootstrap_copies_are_identical():
    assert (ROOT / "legacy_compat/legacy_bootstrap.py").read_bytes() == (ROOT / "legacy/app/src/legacy_bootstrap.py").read_bytes()
