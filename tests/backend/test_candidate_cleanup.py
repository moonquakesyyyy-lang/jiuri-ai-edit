import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
PWSH = shutil.which("pwsh") or shutil.which("powershell") or "pwsh"
SCRIPT = ROOT / "scripts/cleanup_verified_candidates.ps1"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows build directories")
FILES = (
    "九日AI剪辑.exe", "jiuri-shell.exe", "resources/app.asar",
    "resources/backend/jiuri-backend.exe", "resources/backend/legacy/app/src/bch_ai.py",
    "resources/backend/legacy/app/src/web_server.py", "resources/backend/legacy/vendor/hypit/catalog.json",
)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def owned(root, day):
    root.mkdir(parents=True)
    write_json(root / ".build-owner.json", {"script": "build_candidate_isolated", "runRoot": str(root)})
    manifest = {"runRoot": str(root), "builtAt": f"2026-11-{day:02d}T00:00:00Z", "isolated": True}
    write_json(root / "build-manifest.json", manifest)
    return root


@pytest.fixture
def lab(tmp_path):
    builds = tmp_path / "builds"
    current = owned(builds / "j34-build", 11)
    unpacked = current / "output/win-unpacked"
    for name in FILES:
        path = unpacked / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    shutil.copyfile(current / "build-manifest.json", current / "output/build-manifest.json")
    reports = {
        "journey": {"ok": True, "errors": [], "turns": [{"ok": True}]},
        "artifacts": {"ok": True, "frozenProductDrift": [], "videos": [{"decode_exit": 0}]},
        "release": {"target": str(unpacked / "resources/backend/jiuri-backend.exe"),
                    "pass": 1, "fail": 0, "checks": [{"status": "PASS"}]},
        "gui": {"appExe": str(unpacked / "九日AI剪辑.exe"), "passed": 1, "failed": 0,
                "mode": "normal", "checks": [{"ok": True}]},
    }
    receipt = {"schema": "jiuri.verified-candidate@1", "gate": "PASS", "candidateRoot": str(current),
               "target": str(unpacked), "buildManifestSha256": sha(current / "build-manifest.json"),
               "candidateFiles": {name.replace("/", "\\"): sha(unpacked / name) for name in FILES},
               "reports": {}}
    for name, data in reports.items():
        path = tmp_path / "evidence" / f"{name}.json"
        write_json(path, data)
        receipt["reports"][name] = {"path": str(path), "sha256": sha(path)}
    receipt_path = tmp_path / "evidence/verified.json"
    write_json(receipt_path, receipt)
    return builds, current, receipt_path, receipt


def run_cleanup(lab, *extra):
    builds, current, receipt, _ = lab
    return subprocess.run([PWSH, "-NoProfile", "-File", str(SCRIPT), "-CandidateRoot", str(current),
                           "-VerificationEvidence", str(receipt), "-SearchRoots", str(builds), *extra],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)


def junction(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    code = "New-Item -ItemType Junction -Path $env:TEST_LINK -Target $env:TEST_TARGET | Out-Null"
    subprocess.run([PWSH, "-NoProfile", "-Command", code], env={**os.environ, "TEST_LINK": str(link),
                   "TEST_TARGET": str(target)}, check=True, capture_output=True, timeout=15)


def test_cleanup_removes_only_unused_owned_builds(lab, tmp_path):
    builds, current, _, _ = lab
    old = owned(builds / "j30-build", 9)
    newer = owned(builds / "j35-build", 12)
    baseline = owned(builds / "j28-build", 8)
    unowned = builds / "j31-build"
    unowned.mkdir()
    linked = owned(builds / "j32-build", 9)
    external = tmp_path / "user-data"
    external.mkdir()
    (external / "keep.txt").write_text("preserve", encoding="utf-8")
    junction(old / "cache-link", external)
    probe_link = builds / "j32-probe/resources/backend"
    junction(probe_link, linked)
    root_link = builds / "j29-build"
    junction(root_link, external)
    report_path = tmp_path / "evidence/cleanup.json"
    result = run_cleanup(lab, "-PreserveRoots", str(baseline), "-ReportPath", str(report_path))
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    actions = {Path(item["path"]).name: item["action"] for item in report["results"]}
    assert actions == {"j30-build": "deleted", "j35-build": "preserved-newer",
                       "j28-build": "preserved-baseline", "j31-build": "preserved-unowned-or-linked",
                       "j32-build": "preserved-reference", "j29-build": "preserved-unowned-or-linked"}
    assert not old.exists()
    assert all(p.exists() for p in (current, newer, baseline, unowned, linked, external / "keep.txt"))
    assert (report_path.parent / "candidate-archive/j30-build/build-manifest.json").exists()
    probe_link.rmdir()
    root_link.rmdir()


def test_preview_preserves_old_build(lab):
    old = owned(lab[0] / "j30-build", 9)
    result = run_cleanup(lab, "-WhatIf")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "would-delete" in result.stdout and old.exists()


@pytest.mark.parametrize("failure", ["report_drift", "build_drift", "failed_release", "missing_binding"])
def test_invalid_verification_preserves_old_build(lab, failure):
    builds, current, receipt_path, receipt = lab
    old = owned(builds / "j30-build", 9)
    if failure == "report_drift":
        Path(receipt["reports"]["gui"]["path"]).write_text("{}", encoding="utf-8")
    elif failure == "build_drift":
        (current / "output/win-unpacked/jiuri-shell.exe").write_text("changed", encoding="utf-8")
    elif failure == "failed_release":
        path = Path(receipt["reports"]["release"]["path"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["fail"] = 1
        write_json(path, data)
        receipt["reports"]["release"]["sha256"] = sha(path)
        write_json(receipt_path, receipt)
    else:
        receipt.pop("buildManifestSha256")
        write_json(receipt_path, receipt)
    result = run_cleanup(lab)
    assert result.returncode != 0, result.stdout
    assert old.exists()


def test_running_build_is_retained(lab):
    old = owned(lab[0] / "j30-build", 9)
    exe = old / "running.exe"
    shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32/ping.exe", exe)
    process = subprocess.Popen([str(exe), "-t", "127.0.0.1"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        result = run_cleanup(lab)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "preserved-running" in result.stdout and old.exists()
    finally:
        process.terminate()
        process.wait(timeout=10)
