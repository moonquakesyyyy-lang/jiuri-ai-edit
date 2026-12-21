# -*- coding: utf-8 -*-
"""Fast unit tests for scripts/verify_hypit_local_build.py.

No Node, Chrome, FFmpeg, network or real Runtime daemon: subprocess is faked so every
gate (zero-external plan, bundle-bound tool paths, terminal Build state, media shape,
decode, finally-down scope) is exercised deterministically.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "verify_hypit_local_build", ROOT / "scripts" / "verify_hypit_local_build.py")
V = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(V)

DEMO = b"\x89PNG\r\n\x1a\n" + b"local-build-verify-demo"


def rel_paths():
    return {
        "node": "vendor/hypit/node/node.exe",
        "cli": "vendor/hypit/bin/hypit.mjs",
        "chrome": "vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe",
        "ffmpeg": "tools/ffmpeg/ffmpeg.exe",
        "ffprobe": "tools/ffmpeg/ffprobe.exe",
        "demo": "vendor/hypit/candidate/candidates/local/assets/demo.png",
    }


def make_app(tmp_path, drop=()):
    app = tmp_path / "app"
    legacy = app / "legacy"
    files = rel_paths()
    for key, rel in files.items():
        if key in drop:
            continue
        path = legacy / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(DEMO if key == "demo" else b"stub")
    (legacy / "vendor/hypit/package.json").write_text('{"name":"hypit"}', encoding="utf-8")
    catalog = {"candidates": [{
        "node": {"path": files["node"]}, "cli": {"path": files["cli"]},
        "chrome": {"real": {"path": files["chrome"]}},
        "ffmpeg": {"path": files["ffmpeg"]}, "ffprobe": {"path": files["ffprobe"]},
        "demo": {"path": files["demo"], "sha256": hashlib.sha256(DEMO).hexdigest(),
                 "bytes": len(DEMO)},
    }]}
    (legacy / "vendor/hypit/catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    return app


def good_plan(**overrides):
    provider = {"status": "resolved", "endpoint": "media.local", "use": "@hypit/media-local",
                "pricing": {"kind": "local"}, "capability": "@hypit/media-operations@1#mux-program-media"}
    plan = {
        "format": "hypit.cli-plan@1", "ok": True, "run": "templates\\video\\main.svrun",
        "targetCount": 1, "targets": ["final.video"], "requestCount": 3,
        "requestIssueCount": 0, "producerFailureCount": 0, "providerRequestCount": 0,
        "localRequestCount": 3, "unresolvedRequestCount": 0, "unsupportedRequestCount": 0,
        "choiceCount": 0,
        "providers": [dict(provider),
                      dict(provider, endpoint="html.local", use="@hypit/provider-html-local",
                           capability="@hypit/html-program@1#rasterize-visual")],
        "preflight": {"ok": True, "diagnostics": []},
    }
    plan.update(overrides)
    return plan


def good_inspect():
    return {"build": {"id": "build-1", "targets": ["final.video"],
                      "work": {"state": "done", "outcome": "complete"},
                      "result": {"state": "complete", "outputCount": 1},
                      "outputs": [{"name": "final.video", "kind": "resource",
                                   "mediaType": "video/mp4", "target": True}]}}


def good_build():
    return {"id": "build-1", "targets": ["final.video"],
            "work": {"state": "done", "outcome": "complete"},
            "result": {"state": "complete", "outputCount": 1}}


PROBE = {"streams": [{"codec_type": "video", "width": 128, "height": 104, "codec_name": "h264"}],
         "format": {"duration": "0.2", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"}}


class Fake:
    """Scripted subprocess runner keyed by the script's own step labels."""

    def __init__(self, *, plan=None, build=None, inspect=None, probe=None, decode_rc=0,
                 up_ready=True, build_rc=0, get_fails=False):
        self.plan = plan if plan is not None else good_plan()
        self.build = build if build is not None else good_build()
        self.inspect = inspect if inspect is not None else good_inspect()
        self.probe = probe if probe is not None else PROBE
        self.decode_rc, self.up_ready, self.build_rc, self.get_fails = (
            decode_rc, up_ready, build_rc, get_fails)
        self.calls = []

    def labels(self, label):
        return [c for c in self.calls if c["label"] == label]

    def __call__(self, argv, *, env, cwd, timeout, label=""):
        argv = [str(a) for a in argv]
        self.calls.append({"argv": argv, "label": label})

        def rec(rc=0, out="", err=""):
            return {"label": label, "argv": argv, "returncode": rc, "timed_out": False,
                    "stdout": out, "stderr": err, "seconds": 0.01}

        if label == "bundled hypit --version":
            return rec(0, "0.3.1\n")
        if label == "bundled chrome --version":
            return rec(0, "Chromium 156.0.8078.47\n")
        if label in ("bundled ffmpeg -version", "bundled ffprobe -version"):
            return rec(0, "ffmpeg version 9.0.1\n")
        if label == "bundled hypit runtime init":
            profile = Path(cwd) / "hypit.runtime.json"
            profile.write_text(json.dumps({
                "format": "hypit.runtime-local@1", "dataRoot": ".hypit/runtimes/local",
                "credentials": {"local": {"use": "@hypit/credential-store-local"}},
                "endpoints": {
                    "hypihub.default": {"use": "@hypit/provider-hypihub", "config": {
                        "baseUrl": "https://hypit.ai",
                        "apiKey": {"store": "local", "key": "hypihub.oauth"}}},
                    "media.local": {"use": "@hypit/media-local"},
                    "html.local": {"use": "@hypit/provider-html-local"}}}), encoding="utf-8")
            return rec(0, json.dumps({"format": "hypit.cli-runtime-init@1",
                                      "profile": str(profile), "project": str(cwd),
                                      "selected": True}))
        if label == "bundled hypit doctor":
            return rec(0, json.dumps({"format": "hypit.cli-doctor@1", "ok": True,
                                      "diagnostics": []}))
        if label == "bundled hypit plan":
            return rec(0, json.dumps(self.plan))
        if label == "bundled hypit runtime up":
            return rec(0 if self.up_ready else 1, json.dumps({
                "format": "hypit.cli-runtime-up@1", "ready": self.up_ready,
                "worker": "running" if self.up_ready else "stopped",
                "programs": {"total": 2, "ready": 2, "items": []}}))
        if label == "bundled hypit build --follow":
            return rec(self.build_rc, json.dumps({"format": "hypit.cli-build@1",
                                                  "build": self.build}))
        if label == "bundled hypit inspect":
            return rec(0, json.dumps({"format": "hypit.cli-inspect@1", **self.inspect}))
        if label == "bundled hypit get":
            if self.get_fails:
                return rec(1, "", "Export destination already exists")
            dest = Path(argv[argv.index("--to") + 1])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"fake-mp4-bytes")
            return rec(0, json.dumps({"format": "hypit.cli-get@1", "build": "build-1",
                                      "output": argv[argv.index("--output") + 1],
                                      "type": "video", "kind": "resource", "path": str(dest)}))
        if label == "bundled hypit runtime status":
            return rec(0, json.dumps({"format": "hypit.cli-runtime-status@1", "ready": True,
                                      "worker": {"state": "running"},
                                      "builds": {"submitting": 0, "working": 0,
                                                 "savingResult": 0},
                                      "programs": {"total": 2, "ready": 2, "unavailable": []}}))
        if label == "bundled hypit runtime down":
            return rec(0, json.dumps({"format": "hypit.cli-runtime-down@1", "worker": "stopped"}))
        if label.startswith("ffprobe "):
            return rec(0, json.dumps(self.probe))
        if label == "bundled ffmpeg full-decode":
            return rec(self.decode_rc, "", "" if self.decode_rc == 0 else "Invalid data found")
        raise AssertionError("unexpected command %r %r" % (label, argv))


def run_main(tmp_path, monkeypatch, fake, work=None):
    app = make_app(tmp_path)
    work = work or (tmp_path / "work")
    monkeypatch.setattr(V, "run_cmd", fake)
    rc = V.main(["--app-root", str(app), "--work", str(work)])
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    return rc, report, app, work


# ---------------------------------------------------------------- bundle / work / env
def test_resolve_bundle_rejects_missing_tool(tmp_path):
    app = make_app(tmp_path, drop=("ffprobe",))
    with pytest.raises(V.VerifyError, match="FFprobe"):
        V.resolve_bundle(app)


def test_resolve_bundle_rejects_tool_outside_package(tmp_path):
    app = make_app(tmp_path)
    catalog_path = app / "legacy/vendor/hypit/catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["candidates"][0]["node"]["path"] = "../../outside-node.exe"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    with pytest.raises(V.VerifyError, match="不在包内"):
        V.resolve_bundle(app)


def test_prepare_work_requires_fresh_directory_outside_package(tmp_path):
    app = make_app(tmp_path)
    with pytest.raises(V.VerifyError, match="包外"):
        V.prepare_work_dir(app / "inside", app)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(V.VerifyError, match="全新"):
        V.prepare_work_dir(existing, app)
    fresh = V.prepare_work_dir(tmp_path / "fresh", app)
    assert (fresh / "project/templates/video").is_dir() and (fresh / "hoststate").is_dir()


def test_build_env_drops_host_dev_env_and_binds_bundle(tmp_path):
    app = make_app(tmp_path)
    bundle = V.resolve_bundle(app)
    work = V.prepare_work_dir(tmp_path / "work", app)
    base = {"SYSTEMROOT": r"C:\Windows", "PATH": r"C:\host\python;C:\host\node",
            "NODE_OPTIONS": "--inspect", "PYTHONPATH": "x", "VIRTUAL_ENV": "x",
            "CHROME_PATH": r"C:\host\chrome.exe", "PUPPETEER_EXECUTABLE_PATH": "x",
            "HYPIT_STATE_HOME": r"C:\host\hypit"}
    env = V.build_env(bundle, work, base=base)
    for key in ("NODE_OPTIONS", "PYTHONPATH", "VIRTUAL_ENV", "CHROME_PATH",
                "PUPPETEER_EXECUTABLE_PATH"):
        assert key not in env
    assert "host" not in env["PATH"].lower().replace(str(tmp_path).lower(), "")
    assert "c:\\host" not in env["PATH"].lower()
    assert env["PATH"].split(os.pathsep)[0] == str(Path(bundle["node"]).parent)
    assert Path(env["TEMP"]) == work / "tmp"
    assert Path(env["HYPIT_STATE_HOME"]) == work / "hoststate"
    assert Path(env["HOME"]) == work / "home"


# ------------------------------------------------------------------------ JSON parsing
def test_parse_cli_json_accepts_wrapped_output_and_rejects_garbage():
    ok = V.parse_cli_json({"label": "x", "returncode": 0,
                           "stdout": 'noise\n{"format": "hypit.cli-plan@1", "ok": true}\n',
                           "stderr": ""}, "hypit.cli-plan@1")
    assert ok["ok"] is True
    with pytest.raises(V.VerifyError, match="JSON"):
        V.parse_cli_json({"label": "x", "returncode": 1, "stdout": "boom", "stderr": ""})
    with pytest.raises(V.VerifyError, match="hypit.cli-error@1"):
        V.parse_cli_json({"label": "x", "returncode": 1, "stderr": "", "stdout": json.dumps(
            {"format": "hypit.cli-error@1", "ok": False,
             "error": {"code": "ENOENT", "message": "realpath"}})})
    with pytest.raises(V.VerifyError, match="机器视图"):
        V.parse_cli_json({"label": "x", "returncode": 0, "stderr": "",
                          "stdout": json.dumps({"format": "hypit.cli-status@1"})},
                         "hypit.cli-plan@1")


# ------------------------------------------------------------------------- plan gate
def test_plan_gate_accepts_local_only_provider_set():
    ok, facts, problems = V.plan_gate(good_plan(), ["html.local", "media.local"])
    assert ok and not problems
    assert facts["external_request_count"] == 0
    assert facts["request_count"] == 3
    assert "providerRequestCount" in facts["request_count_note"]


@pytest.mark.parametrize("mutate, match", [
    (lambda p: p.update(providerRequestCount=1), "外部"),
    (lambda p: p["providers"][0].update(pricing={"kind": "page"}), "外部"),
    (lambda p: p["providers"][0].update(endpoint="hypihub.default",
                                        use="@hypit/provider-hypihub"), "外部"),
    (lambda p: p.update(requestIssueCount=1, ok=False), "requestIssueCount"),
    (lambda p: p.update(producerFailureCount=2, ok=False), "producerFailureCount"),
    (lambda p: p.update(unresolvedRequestCount=1), "unresolvedRequestCount"),
    (lambda p: p["preflight"].update(ok=False), "preflight"),
    (lambda p: p.update(targets=["other.video"]), "targets"),
    (lambda p: p.update(ok=False), "ok=false"),
])
def test_plan_gate_rejects_non_local_or_incomplete_plans(mutate, match):
    plan = good_plan()
    mutate(plan)
    ok, facts, problems = V.plan_gate(plan, ["html.local", "media.local"])
    assert not ok
    assert any(match in p for p in problems), problems


def test_plan_gate_rejects_missing_preflight_and_fields():
    plan = good_plan()
    plan.pop("preflight")
    plan.pop("unsupportedRequestCount")
    ok, _, problems = V.plan_gate(plan, ["html.local", "media.local"])
    assert not ok and any("unsupportedRequestCount" in p for p in problems)
    assert any("preflight" in p for p in problems)


# ----------------------------------------------------------------------- profile gate
def test_inspect_profile_requires_bundle_bound_tools(tmp_path):
    app = make_app(tmp_path)
    bundle = V.resolve_bundle(app)
    profile = tmp_path / "hypit.runtime.json"
    document = V.local_profile(bundle)
    profile.write_text(json.dumps(document), encoding="utf-8")
    facts = V.inspect_profile(profile, bundle)
    assert facts["endpoints"] == ["html.local", "media.local"]
    for path in facts["tool_paths"].values():
        assert Path(path).is_relative_to(app.resolve())

    document["endpoints"]["html.local"]["config"]["chromePath"] = str(tmp_path / "host-chrome.exe")
    profile.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(V.VerifyError, match="不在包内"):
        V.inspect_profile(profile, bundle)


def test_inspect_profile_rejects_external_endpoint_and_download_marker(tmp_path):
    app = make_app(tmp_path)
    bundle = V.resolve_bundle(app)
    profile = tmp_path / "hypit.runtime.json"
    document = V.local_profile(bundle)
    document["endpoints"]["hypihub.default"] = {"use": "@hypit/provider-hypihub"}
    profile.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(V.VerifyError, match="endpoints="):
        V.inspect_profile(profile, bundle)

    document = V.local_profile(bundle)
    document["endpoints"]["html.local"]["config"]["browserDownloadBaseUrl"] = "https://x.test"
    profile.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(V.VerifyError, match="外部门控"):
        V.inspect_profile(profile, bundle)


# ------------------------------------------------------------------ build/output facts
def test_build_facts_requires_terminal_complete_state():
    assert V.build_facts({"build": good_build()})["terminal_complete"] is True
    for work, result in (({"state": "working"}, {"state": "open"}),
                         ({"state": "done", "outcome": "failed"}, {"state": "failed"}),
                         ({"state": "done", "outcome": "cancelled"}, {"state": "cancelled"}),
                         ({"state": "done"}, {"state": "missing"})):
        facts = V.build_facts({"build": {"id": "b", "work": work, "result": result}})
        assert facts["terminal_complete"] is False
    assert V.build_facts({})["id"] is None


def test_choose_output_prefers_named_then_unique_video_then_rejects_ambiguity():
    assert V.choose_output(good_inspect())[0] == "final.video"
    renamed = good_inspect()
    renamed["build"]["outputs"][0]["name"] = "final"
    assert V.choose_output(renamed, "final.video")[0] == "final"
    two = good_inspect()
    two["build"]["outputs"][0]["name"] = "final"
    two["build"]["outputs"].append({"name": "extra", "kind": "resource",
                                    "mediaType": "video/mp4", "target": True})
    with pytest.raises(V.VerifyError, match="无法唯一确定"):
        V.choose_output(two, "final.video")
    targeted = good_inspect()
    targeted["build"]["outputs"][0]["name"] = "final"
    targeted["build"]["outputs"].append({"name": "extra", "kind": "resource",
                                        "mediaType": "video/mp4", "target": False})
    assert V.choose_output(targeted, "final.video")[0] == "final"
    with pytest.raises(V.VerifyError, match="无法唯一确定"):
        V.choose_output({"build": {"outputs": []}}, "final.video")


def test_assert_media_rejects_wrong_size_and_duration():
    V.assert_media({"width": 128, "height": 104, "duration_ms": 200}, 128, 104, 200, 150)
    V.assert_media({"width": 128, "height": 104, "duration_ms": 340}, 128, 104, 200, 150)
    for bad, match in (({"width": 64, "height": 104, "duration_ms": 200}, "尺寸"),
                       ({"width": 128, "height": 104, "duration_ms": 800}, "时长")):
        with pytest.raises(V.VerifyError, match=match):
            V.assert_media(bad, 128, 104, 200, 150)


# ------------------------------------------------------------------------- full flow
def test_full_flow_success_verifies_and_downs_only_own_profile(tmp_path, monkeypatch):
    fake = Fake()
    rc, report, app, work = run_main(tmp_path, monkeypatch, fake)
    assert rc == 0, report.get("error")
    assert report["ok"] is True and report["hypit_full_build_verified"] is True
    assert report["cloud_calls"] == 0
    assert report["checks"]["plan_zero_external"] is True
    assert report["gate"]["external_request_count"] == 0
    assert report["profile"]["endpoints"] == ["html.local", "media.local"]
    assert report["runtime_init_starter"]["external_endpoints"] == ["hypihub.default"]
    for path in report["profile"]["tool_paths"].values():
        assert Path(path).is_relative_to(app.resolve())
    assert report["build_submissions"] == 1
    assert report["runtime"]["status"]["worker"]["state"] == "running"
    assert report["runtime"]["down"]["worker"] == "stopped"
    assert report["artifact"]["probe"]["width"] == 128
    assert len(fake.labels("bundled hypit build --follow")) == 1
    down = fake.labels("bundled hypit runtime down")
    assert len(down) == 1
    profile = str((work / "project" / "hypit.runtime.json").resolve())
    assert profile in down[0]["argv"]
    assert "--runtime" in down[0]["argv"]


def test_failed_build_is_not_resubmitted_and_get_is_skipped(tmp_path, monkeypatch):
    fake = Fake(build={"id": "build-1", "work": {"state": "done", "outcome": "failed"},
                       "result": {"state": "failed", "outputCount": 0},
                       "failure": "renderer crashed"}, build_rc=1)
    rc, report, _, _ = run_main(tmp_path, monkeypatch, fake)
    assert rc == 1 and report["hypit_full_build_verified"] is False
    assert "终态" in report["error"]
    assert len(fake.labels("bundled hypit build --follow")) == 1
    assert not fake.labels("bundled hypit get")
    assert report["runtime"]["down"]["worker"] == "stopped"


@pytest.mark.parametrize("build, build_rc", [
    ({"id": "build-1", "work": {"state": "working"}, "result": {"state": "open"}}, 0),
    ({"work": {"state": "done", "outcome": "complete"}, "result": {"state": "complete"}}, 0),
])
def test_unknown_state_build_is_not_resubmitted(tmp_path, monkeypatch, build, build_rc):
    fake = Fake(build=build, build_rc=build_rc)
    rc, report, _, _ = run_main(tmp_path, monkeypatch, fake)
    assert rc == 1 and report["hypit_full_build_verified"] is False
    assert len(fake.labels("bundled hypit build --follow")) == 1
    assert not fake.labels("bundled hypit get")


def test_runtime_up_failure_blocks_build_but_still_downs(tmp_path, monkeypatch):
    fake = Fake(up_ready=False)
    rc, report, _, _ = run_main(tmp_path, monkeypatch, fake)
    assert rc == 1 and report["hypit_full_build_verified"] is False
    assert "runtime up 未就绪" in report["error"]
    assert not fake.labels("bundled hypit build --follow")
    assert len(fake.labels("bundled hypit runtime down")) == 1


@pytest.mark.parametrize("fake_kwargs, match", [
    ({"probe": {"streams": [{"codec_type": "video", "width": 128, "height": 104}],
                "format": {"duration": "1.0"}}}, "时长"),
    ({"probe": {"streams": [{"codec_type": "video", "width": 64, "height": 104}],
                "format": {"duration": "0.2"}}}, "尺寸"),
    ({"decode_rc": 1}, "full-decode"),
])
def test_media_or_decode_failure_keeps_verified_false(tmp_path, monkeypatch, fake_kwargs, match):
    rc, report, _, _ = run_main(tmp_path, monkeypatch, Fake(**fake_kwargs))
    assert rc == 1 and report["hypit_full_build_verified"] is False
    assert match in report["error"]
    assert report["checks"]["build_complete"] is True


def test_export_failure_keeps_verified_false(tmp_path, monkeypatch):
    rc, report, _, _ = run_main(tmp_path, monkeypatch, Fake(get_fails=True))
    assert rc == 1 and report["hypit_full_build_verified"] is False
    assert "bundled hypit get" in report["error"]


# ---------------------------------------------------------------------- report/main
def test_main_failure_writes_json_report_and_returns_nonzero(tmp_path, monkeypatch, capsys):
    app = make_app(tmp_path)
    work = tmp_path / "work"
    monkeypatch.setattr(V, "resolve_bundle", lambda root: (_ for _ in ()).throw(
        V.VerifyError("catalog 缺失")))
    rc = V.main(["--app-root", str(app), "--work", str(work)])
    assert rc == 1
    stdout = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    report = json.loads(Path(stdout["report"]).read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert report["hypit_full_build_verified"] is False
    assert report["cloud_calls"] is None
    assert "catalog 缺失" in report["error"]
    assert "report" in stdout and stdout["ok"] is False


def test_is_verified_requires_every_check():
    checks = {name: True for name in V.REQUIRED_CHECKS}
    assert V.is_verified(checks)
    for name in V.REQUIRED_CHECKS:
        broken = dict(checks, **{name: False})
        assert not V.is_verified(broken)
