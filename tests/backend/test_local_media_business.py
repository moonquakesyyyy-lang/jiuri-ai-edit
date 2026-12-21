# -*- coding: utf-8 -*-
"""Fast unit tests for scripts/verify_local_media_business.py.

No network, no real ffmpeg/node/chrome, no app launch: subprocess and media
results are faked so the failure gates are exercised deterministically.
"""
import importlib.util
import json
import os
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "verify_local_media_business", ROOT / "scripts" / "verify_local_media_business.py")
V = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(V)


def make_app(tmp_path, drop=()):
    app = tmp_path / "app"
    legacy = app / "legacy"

    def touch(rel):
        path = legacy / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"stub")
        return path

    files = {
        "node": "vendor/hypit/node/node.exe",
        "cli": "vendor/hypit/bin/hypit.mjs",
        "chrome": "vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe",
        "ffmpeg": "tools/ffmpeg/ffmpeg.exe",
        "ffprobe": "tools/ffmpeg/ffprobe.exe",
        "python": "runtime/python/python.exe",
        "kino_python": "runtime/kino/python.exe",
        "adapter": "app/src/bch_kinocut_adapter.py",
        "worker": "app/src/bch_kinocut_worker.py",
    }
    for key, rel in files.items():
        if key not in drop:
            touch(rel)
    catalog = {"candidates": [{
        "node": {"path": files["node"]}, "cli": {"path": files["cli"]},
        "chrome": {"real": {"path": files["chrome"]}},
        "ffmpeg": {"path": files["ffmpeg"]}, "ffprobe": {"path": files["ffprobe"]},
    }]}
    (legacy / "vendor/hypit").mkdir(parents=True, exist_ok=True)
    (legacy / "vendor/hypit/catalog.json").write_text(
        json.dumps(catalog), encoding="utf-8")
    return app


def test_resolve_bundle_rejects_missing_runtime_without_path_fallback(tmp_path):
    app = make_app(tmp_path, drop=("python",))
    with pytest.raises(V.VerifyError, match="Python"):
        V.resolve_bundle(app)


def test_resolve_bundle_rejects_tool_outside_package(tmp_path):
    app = make_app(tmp_path)
    outside = tmp_path / "outside-node.exe"
    outside.write_bytes(b"stub")
    catalog_path = app / "legacy/vendor/hypit/catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["candidates"][0]["node"]["path"] = "../../outside-node.exe"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    with pytest.raises(V.VerifyError, match="不在包内"):
        V.resolve_bundle(app)


def test_prepare_work_requires_fresh_directory_outside_package(tmp_path):
    app = make_app(tmp_path)
    with pytest.raises(V.VerifyError, match="包外"):
        V.prepare_work_dir(app / "inside-work", app)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(V.VerifyError, match="全新"):
        V.prepare_work_dir(existing, app)
    fresh = V.prepare_work_dir(tmp_path / "fresh", app)
    assert (fresh / "tmp").is_dir() and (fresh / "home").is_dir()


def test_build_env_drops_dev_env_and_host_tools(tmp_path):
    app = make_app(tmp_path)
    bundle = V.resolve_bundle(app)
    work = tmp_path / "work"
    (work / "tmp").mkdir(parents=True)
    base = {
        "SYSTEMROOT": r"C:\Windows", "PATH": r"C:\host\python;C:\host\node",
        "NODE_OPTIONS": "--inspect", "NODE_PATH": "x", "PYTHONPATH": "x",
        "PYTHONHOME": "x", "VIRTUAL_ENV": "x", "CONDA_PREFIX": "x",
    }
    env = V.build_env(bundle, work, base=base)
    for key in ("NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONHOME",
                "VIRTUAL_ENV", "CONDA_PREFIX"):
        assert key not in env
    assert "host" not in env["PATH"].lower()
    assert env["PATH"].split(os.pathsep)[0] == str(Path(bundle["ffmpeg"]).parent)
    assert Path(env["TEMP"]) == work / "tmp"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["PYTHONNOUSERSITE"] == "1"
    assert Path(env["BCH_KINO_PYTHON"]) == Path(bundle["kino_python"])


@pytest.mark.parametrize("record", [
    {"label": "x", "returncode": 1, "timed_out": False, "stderr": "boom"},
    {"label": "x", "returncode": 0, "timed_out": True, "stderr": ""},
])
def test_must_run_rejects_nonzero_and_timeout(record):
    record.setdefault("stdout", "")
    record.setdefault("seconds", 0)
    with pytest.raises(V.VerifyError):
        V.must_run(record)


def test_generate_input_propagates_nonzero_exit(monkeypatch, tmp_path):
    monkeypatch.setattr(V, "run_cmd", lambda *a, **k: {
        "label": "ffmpeg", "argv": [], "returncode": 1, "timed_out": False,
        "stdout": "", "stderr": "encoder failed", "seconds": 0.1})
    with pytest.raises(V.VerifyError, match="退出码 1"):
        V.generate_input({"ffmpeg": "ffmpeg.exe"}, {}, tmp_path, 10)


def test_assert_media_rejects_wrong_size_duration_and_audio():
    good = {"width": 160, "height": 120, "duration_ms": 1000, "has_audio": True}
    V.assert_media(good, 160, 120, 1000, True, 250)
    for bad, match in (
        (dict(good, width=320), "尺寸"),
        (dict(good, duration_ms=2000), "时长"),
        (dict(good, has_audio=False), "音轨"),
    ):
        with pytest.raises(V.VerifyError, match=match):
            V.assert_media(bad, 160, 120, 1000, True, 250)


def test_require_artifact_rejects_missing_and_outside(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    inside = work / "ok.mp4"
    inside.write_bytes(b"x")
    assert V.require_artifact(inside, work) == inside
    with pytest.raises(V.VerifyError, match="缺失"):
        V.require_artifact(work / "missing.mp4", work)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")
    with pytest.raises(V.VerifyError, match="越界"):
        V.require_artifact(outside, work)


def test_png_dimensions_validates_magic_and_ihdr(tmp_path):
    png = tmp_path / "page.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"
                    + struct.pack(">II", 320, 240) + b"\x00" * 8)
    assert V.png_dimensions(png) == (320, 240)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not-a-png")
    with pytest.raises(V.VerifyError, match="PNG"):
        V.png_dimensions(bad)


def test_main_failure_writes_json_report_and_returns_nonzero(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    work = tmp_path / "work"
    monkeypatch.setattr(V, "resolve_bundle", lambda root: {})
    monkeypatch.setattr(V, "prepare_work_dir", lambda w, root: (w.mkdir(), w)[1])
    monkeypatch.setattr(V, "build_env", lambda bundle, w: {
        "PATH": "x", "TEMP": str(w), "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1", "BCH_KINO_PYTHON": "x"})
    monkeypatch.setattr(V, "run_flow", lambda *a, **k: (_ for _ in ()).throw(
        V.VerifyError("boom")))
    rc = V.main(["--app-root", str(app), "--work", str(work)])
    assert rc == 1
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert "boom" in report["error"]
    assert report["hypit_full_build_verified"] is False


def test_success_requires_every_business_check():
    checks = {name: True for name in V.REQUIRED_CHECKS}
    assert V.is_ok(checks)
    checks["hypit_capture"] = False
    assert not V.is_ok(checks)
