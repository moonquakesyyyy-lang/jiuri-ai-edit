"""Fast checks for scripts/verify_package_from_clean_path.py.

No real executable is launched and no HTTP runs: subprocess/urllib are replaced by
fakes, so these tests only prove the verifier's judgement logic.
"""
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


def load_verifier():
    script = Path(__file__).resolve().parents[2] / "scripts/verify_package_from_clean_path.py"
    spec = importlib.util.spec_from_file_location("package_verifier_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def verifier():
    return load_verifier()


def make_app_root(tmp_path):
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "九日AI剪辑.exe").write_bytes(b"stub exe, never executed")
    return root


def shim_subprocess(run=None, popen=None):
    return SimpleNamespace(run=run, popen_=popen, Popen=popen, STDOUT=-2,
                           TimeoutExpired=subprocess.TimeoutExpired)


# ---------------------------------------------------------------- health contract

def test_engine_health_ok_accepts_real_ok_payload(verifier):
    health = {"status": "ok", "legacy_health_error": "", "legacy_health": {"ffmpeg": True},
              "session_auth": True, "workbench_url": "http://127.0.0.1:1/"}
    assert verifier.engine_health_ok(health) is True


@pytest.mark.parametrize("health", [
    {"status": "degraded", "legacy_health_error": "RuntimeError('probe boom')"},
    {"status": "degraded", "legacy_health_error": ""},
    {"status": "ok", "legacy_health_error": "RuntimeError('probe boom')"},
    {"ok": True},                       # 旧逻辑依赖的字段：真实服务端从不返回
    {},
    None,
])
def test_engine_health_ok_fails_closed_without_ok_status(verifier, health):
    assert verifier.engine_health_ok(health) is False


def test_summarize_health_records_status_and_error(verifier):
    degraded = verifier.summarize_health(
        {"status": "degraded", "legacy_health_error": "RuntimeError('probe boom')"})
    assert degraded == {"health_ok": False, "health_status": "degraded",
                        "health_error": "RuntimeError('probe boom')"}
    missing = verifier.summarize_health({"ok": True})
    assert missing["health_ok"] is False
    assert missing["health_status"] is None
    healthy = verifier.summarize_health({"status": "ok", "legacy_health_error": ""})
    assert healthy["health_ok"] is True and healthy["health_status"] == "ok"


# ---------------------------------------------------------------- run_smoke

def test_run_smoke_removes_stale_report_and_fails_without_new_one(tmp_path, monkeypatch, verifier):
    app_root = make_app_root(tmp_path)
    out_json = tmp_path / "smoke.json"
    out_json.write_text('{"ok": true, "stale": true}', encoding="utf-8")
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(verifier, "subprocess", shim_subprocess(run=fake_run))

    with pytest.raises(SystemExit) as exc:
        verifier.run_smoke(app_root, tmp_path / "data", out_json)
    assert not out_json.exists()          # --keep 目录里的旧报告不能冒充本轮
    assert "自检未输出结果" in str(exc.value)
    assert str(out_json.with_suffix(".stdout.txt")) in str(exc.value)
    assert calls and "--smoke" in calls[0]


def test_run_smoke_fails_on_nonzero_exit_even_with_ok_report(tmp_path, monkeypatch, verifier):
    app_root = make_app_root(tmp_path)
    out_json = tmp_path / "smoke.json"

    def fake_run(args, **kwargs):
        Path(args[args.index("--smoke-out") + 1]).write_text('{"ok": true}', encoding="utf-8")
        return SimpleNamespace(returncode=3)

    monkeypatch.setattr(verifier, "subprocess", shim_subprocess(run=fake_run))

    with pytest.raises(SystemExit) as exc:
        verifier.run_smoke(app_root, tmp_path / "data", out_json)
    message = str(exc.value)
    assert "非零退出" in message and "exit=3" in message
    assert str(out_json.with_suffix(".stdout.txt")) in message


def test_run_smoke_returns_fresh_report_on_success(tmp_path, monkeypatch, verifier):
    app_root = make_app_root(tmp_path)
    out_json = tmp_path / "smoke.json"
    out_json.write_text('{"ok": false, "stale": true}', encoding="utf-8")

    def fake_run(args, **kwargs):
        Path(args[args.index("--smoke-out") + 1]).write_text(
            json.dumps({"ok": True, "version": "2.2.1"}), encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(verifier, "subprocess", shim_subprocess(run=fake_run))

    report = verifier.run_smoke(app_root, tmp_path / "data", out_json)
    assert report == {"ok": True, "version": "2.2.1"}


def test_run_smoke_injects_decoy_env_on_top_of_parent_env(tmp_path, monkeypatch, verifier):
    app_root = make_app_root(tmp_path)
    out_json = tmp_path / "smoke.json"
    monkeypatch.setenv("JIURI_PARENT_MARKER", "keep-me")
    captured = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        Path(args[args.index("--smoke-out") + 1]).write_text('{"ok": true}', encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(verifier, "subprocess", shim_subprocess(run=fake_run))
    decoy = verifier.make_decoy_engine(tmp_path)

    verifier.run_smoke(app_root, tmp_path / "data", out_json,
                       extra_env={"JIURI_LEGACY_DIR": str(decoy)})
    env = captured["env"]
    assert env["JIURI_PARENT_MARKER"] == "keep-me"      # 父环境保留
    assert env["JIURI_LEGACY_DIR"] == str(decoy)        # 覆盖变量注入
    assert captured["cwd"] == str(app_root)


# ---------------------------------------------------------------- engine probe

class FakePopen:
    """Pretends to be the engine: announces a loopback port, then waits."""

    last = None

    def __init__(self, args, **kwargs):
        FakePopen.last = self
        self.args = list(args)
        self.kwargs = kwargs
        self.env = kwargs.get("env") or {}
        self.cwd = kwargs.get("cwd")
        self.terminated = False
        self.killed = False
        self._log = kwargs.get("stdout")
        self._log.write("legacy engine listening on http://127.0.0.1:54321\n")
        self._log.flush()

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True


class FakeResponse:
    def __init__(self, payload=None, status=200):
        self._body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        self.status = status

    def read(self, size=None):
        return self._body if size is None else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def fake_http(health_payload, modules=21):
    def _http(url, opener=None, headers=None, timeout=20):
        if url.endswith("/api/compat/health"):
            return FakeResponse(health_payload)
        if "X-BCH-Token" in dict(headers or {}):
            return FakeResponse({"modules": [{"id": "m%d" % i} for i in range(modules)]})
        return FakeResponse(status=401)                  # 裸 /api/* 必须被拒
    return _http


def make_probe_app(tmp_path):
    app_root = tmp_path / "pkg"
    python = app_root / "legacy" / "runtime" / "python" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"stub interpreter, never executed")
    src = app_root / "legacy" / "app" / "src"
    src.mkdir(parents=True)
    (src / "legacy_bootstrap.py").write_text("raise SystemExit('stub')\n", encoding="utf-8")
    return app_root


def test_probe_records_healthy_status_from_real_contract(tmp_path, monkeypatch, verifier):
    app_root = make_probe_app(tmp_path)
    data_dir = tmp_path / "userdata"
    data_dir.mkdir()
    monkeypatch.setattr(verifier, "subprocess",
                        shim_subprocess(popen=FakePopen))
    monkeypatch.setattr(verifier, "_http", fake_http(
        {"status": "ok", "legacy_health_error": "", "session_auth": True}))

    result = verifier.probe_engine_sessions(app_root, data_dir)
    assert result["health_ok"] is True
    assert result["health_status"] == "ok"
    assert result["health_error"] == ""
    assert result["unsigned_api"] == 401
    assert result["modules_with_token"] == 21
    assert FakePopen.last.terminated is True


def test_probe_marks_degraded_health_as_unhealthy(tmp_path, monkeypatch, verifier):
    app_root = make_probe_app(tmp_path)
    data_dir = tmp_path / "userdata"
    data_dir.mkdir()
    monkeypatch.setattr(verifier, "subprocess", shim_subprocess(popen=FakePopen))
    monkeypatch.setattr(verifier, "_http", fake_http(
        {"status": "degraded", "legacy_health_error": "RuntimeError('probe boom')"}))

    result = verifier.probe_engine_sessions(app_root, data_dir)
    assert result["health_ok"] is False
    assert result["health_status"] == "degraded"
    assert "probe boom" in result["health_error"]


# 探针必须像 desktop/legacy_supervisor.start() 一样隔离包内解释器：开发机的
# PYTHONHOME/PYTHONPATH/VIRTUAL_ENV/PYTHONSTARTUP 不能继承，pyc 也不能落盘，
# 否则逐文件清单校验会先挂在 legacy/app/src/__pycache__/*.pyc 上。
POLLUTANTS = ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PYTHONSTARTUP")


def test_probe_isolates_engine_env_without_touching_parent(tmp_path, monkeypatch, verifier):
    app_root = make_probe_app(tmp_path)
    data_dir = tmp_path / "userdata"
    data_dir.mkdir()
    polluted = {
        "PYTHONHOME": r"C:\dev\pyhome",
        "PYTHONPATH": r"C:\dev\site-packages",
        "VIRTUAL_ENV": r"C:\dev\.venv",
        "PYTHONSTARTUP": r"C:\dev\startup.py",
        "PYTHONDONTWRITEBYTECODE": "0",
        "PYTHONNOUSERSITE": "0",
        "PYTHONUTF8": "0",
        "JIURI_PARENT_SENTINEL": "keep-me",
    }
    for name, value in polluted.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(verifier, "subprocess", shim_subprocess(popen=FakePopen))
    monkeypatch.setattr(verifier, "_http", fake_http(
        {"status": "ok", "legacy_health_error": "", "session_auth": True}))

    verifier.probe_engine_sessions(app_root, data_dir)

    proc = FakePopen.last
    child_env = proc.env
    for name in POLLUTANTS:
        assert name not in child_env                 # 子进程只能用包内解释器环境
    assert child_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert child_env["PYTHONNOUSERSITE"] == "1"
    assert child_env["PYTHONUTF8"] == "1"
    assert child_env["PYTHONIOENCODING"] == "utf-8"
    assert child_env["JIURI_PARENT_SENTINEL"] == "keep-me"   # 无关变量照常继承
    assert child_env["BCH_STORE_DIR"] == str(data_dir / "engine-probe")
    assert child_env["BCH_PACKAGE_ROOT"] == str(app_root / "legacy")
    assert proc.cwd == str(app_root / "legacy" / "app" / "src")
    assert Path(proc.args[0]) == app_root / "legacy" / "runtime" / "python" / "python.exe"

    # 父环境原值保持不变
    for name, value in polluted.items():
        assert os.environ[name] == value


# ---------------------------------------------------------------- checks + main

def green_report(app_root, decoy):
    return {
        "smoke_ok": True,
        "ffmpeg_bundled": True,
        "override_probe": {
            "decoy": str(decoy),
            "runtime_python": str(app_root / "legacy" / "runtime" / "python" / "python.exe"),
        },
        "legacy": {
            "ready": True,
            "module_count": 21,
            "session_auth": True,
        },
        "dependencies": {"hypit_self_contained": True, "hypit_browser_present": True,
                         "kino_ok": True},
        "sessions": {"health_ok": True, "health_status": "ok", "health_error": "",
                     "unsigned_api": 401, "workbench_status": 200,
                     "modules_via_cookie": 21, "modules_with_token": 21},
        "writes_inside_package": [],
        "paths_outside_package": [],
        "webview2_redist": {"present": True, "bytes": 210 * 1024 * 1024},
    }


def test_build_checks_isolates_engine_health_failure(tmp_path, verifier):
    app_root = tmp_path / "pkg"
    app_root.mkdir()
    decoy = tmp_path / "decoy-old-install" / "legacy"
    report = green_report(app_root, decoy)
    assert all(verifier.build_checks(report, app_root, decoy, {"ok": True}).values())

    degraded = json.loads(json.dumps(report))
    degraded["sessions"].update({"health_ok": False, "health_status": "degraded",
                                 "health_error": "RuntimeError('probe boom')"})
    checks = verifier.build_checks(degraded, app_root, decoy, {"ok": True})
    assert checks["engine_health_ok"] is False
    assert [key for key, value in checks.items() if not value] == ["engine_health_ok"]

    no_session = json.loads(json.dumps(report))
    no_session["sessions"] = {"unsigned_api": 401}
    checks = verifier.build_checks(no_session, app_root, decoy, {"ok": True})
    assert checks["engine_health_ok"] is False


def green_smoke(app_root):
    python = str(app_root / "legacy" / "runtime" / "python" / "python.exe")
    return {
        "ok": True,
        "version": "2.2.1",
        "ffmpegPath": str(app_root / "tools" / "ffmpeg" / "ffmpeg.exe"),
        "legacy": {
            "ready": True,
            "source_version": "2.2.1",
            "module_count": 21,
            "session_auth": True,
            "workbench_url": "http://127.0.0.1:1/workbench",
            "runtime_python": python,
            "packaged_dependencies": {
                "hypit": {"self_contained": True, "browser": {"present": True}},
                "kino": {"ok": True, "python": python},
            },
            "portable": {},
        },
    }


def green_sessions(health_ok=True):
    return {"health_ok": health_ok,
            "health_status": "ok" if health_ok else "degraded",
            "health_error": "" if health_ok else "RuntimeError('probe boom')",
            "unsigned_api": 401, "workbench_status": 200,
            "modules_via_cookie": 21, "modules_with_token": 21}


def stub_webview2(app_root, monkeypatch):
    installer = app_root / "redist" / "WebView2" / "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
    installer.parent.mkdir(parents=True, exist_ok=True)
    with installer.open("wb") as handle:
        handle.truncate(210 * 1024 * 1024)      # 稀疏文件：只提供体积，不占实盘
    monkeypatch.setattr(Path, "read_bytes", lambda self: b"stub")


def test_main_resolves_relative_work_and_passes_with_healthy_engine(tmp_path, monkeypatch, verifier):
    app_root = make_app_root(tmp_path)
    stub_webview2(app_root, monkeypatch)
    captured = {}

    def fake_run_smoke(app, data_dir, out_json, extra_env=None, timeout=600):
        captured["extra_env"] = extra_env
        return green_smoke(app_root)

    def fake_probe(app, data_dir, timeout=240):
        return green_sessions(True)

    monkeypatch.setattr(verifier, "run_smoke", fake_run_smoke)
    monkeypatch.setattr(verifier, "probe_engine_sessions", fake_probe)
    monkeypatch.chdir(tmp_path)

    code = verifier.main(["--app-root", str(app_root), "--work", "relative-work"])

    work = tmp_path / "relative-work"
    result = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert code == 0
    assert [key for key, value in result["checks"].items() if not value] == []
    decoy = work / "decoy-old-install" / "legacy"
    assert captured["extra_env"]["JIURI_LEGACY_DIR"] == str(decoy)
    assert Path(captured["extra_env"]["JIURI_LEGACY_DIR"]).is_absolute()
    assert Path(result["override_probe"]["decoy"]).is_absolute()
    assert Path(result["override_probe"]["decoy"]) == decoy.resolve()


def test_main_returns_nonzero_when_engine_health_is_degraded(tmp_path, monkeypatch, verifier):
    app_root = make_app_root(tmp_path)
    stub_webview2(app_root, monkeypatch)

    def fake_probe(app, data_dir, timeout=240):
        return green_sessions(False)

    monkeypatch.setattr(verifier, "run_smoke",
                        lambda app, data_dir, out_json, extra_env=None, timeout=600:
                        green_smoke(app_root))
    monkeypatch.setattr(verifier, "probe_engine_sessions", fake_probe)

    work = tmp_path / "work"
    code = verifier.main(["--app-root", str(app_root), "--work", str(work)])
    result = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert code == 1
    assert result["ok"] is False
    assert result["checks"]["engine_health_ok"] is False
    assert [key for key, value in result["checks"].items() if not value] == ["engine_health_ok"]
