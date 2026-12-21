"""Verify the source facade against the REAL bundled original engine.

Uses a fresh data directory, fake non-provider credentials, no cloud generation,
no paid rendering, and never launches a separately installed old application.
"""
from __future__ import annotations
import argparse
import json
import sys
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "desktop")]
from jiuri.server import JiuriService
from legacy_supervisor import LegacySupervisor


def call(base, path, token, body=None, method=None):
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method=method or ("POST" if body is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=130) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", required=True)
    p.add_argument("--initialize-hypit", action="store_true", help="initialize a new local sample project; no Build or cloud generation")
    args = p.parse_args()
    data = Path(args.data_dir).resolve()
    if data.exists():
        raise SystemExit("Use a fresh, non-existing verification directory")
    data.mkdir(parents=True)
    sup = LegacySupervisor(data / "legacy", ready_timeout=160)
    svc = None
    report = {"scope": "source facade + real bundled legacy service; NO cloud-model completion claim"}
    try:
        sup.start()
        report["info"] = sup.info()
        report["dependencies"] = sup.health(fresh=False).get("packaged_dependencies")
        assert report["dependencies"]["hypit"]["self_contained"], report["dependencies"]
        assert report["dependencies"]["kino"]["ok"], report["dependencies"]
        svc = JiuriService(data_dir=str(data / "v2"), start_worker=False)
        svc.ctx.legacy = sup
        svc.start()
        status, settings = call(svc.base_url, "/api/v1/settings", svc.token)
        assert status == 200, settings
        report["initial_settings"] = settings
        status, result = call(svc.base_url, "/api/v1/settings", svc.token,
            {"llm": {"base_url": "http://127.0.0.1:9/v1", "model": "local-contract-verification",
                      "api_key": "not-a-provider-secret"}}, "PUT")
        assert status == 200 and result["llm"]["api_key_set"], result
        assert "not-a-provider-secret" not in json.dumps(result)
        report["save_profile"] = {"status": status, "source": result["llm"].get("source")}
        report["configured"] = call(svc.base_url, "/api/v1/agent/status", svc.token)[1]
        status, result = call(svc.base_url, "/api/v1/settings", svc.token,
                              {"llm": {"clear_api_key": True}}, "PUT")
        assert status == 200 and not result["llm"]["api_key_set"], result
        report["key_cleared"] = True
        status, result = call(svc.base_url, "/api/v1/agent/plan", svc.token,
                              {"idea": "must not call a provider", "video_dir": str(data)})
        assert status == 400, result
        report["unconfigured_plan_blocked"] = {"status": status, "body": result}
        # Reads the original credential-protected initialization service, NOT a
        # guessed 'vendor exists' boolean. It does not provision or run a build.
        report["hypit_settings"] = dict(zip(("status", "body"),
            call(svc.base_url, "/api/v1/hypit/settings/status", svc.token)))
        if args.initialize_hypit:
            settings_status = report["hypit_settings"]
            assert settings_status["status"] == 200, settings_status
            candidates = [c for c in settings_status["body"]["candidates"] if c.get("available")]
            assert candidates, settings_status
            status, initialized = call(svc.base_url, "/api/v1/hypit/settings", svc.token,
                {"project_id": "qa-local-project", "candidate_id": candidates[0]["id"],
                 "authoring_enabled": True, "execution_enabled": False,
                 "local_video_enabled": False, "confirm_project_access": True}, "PUT")
            report["hypit_initialized"] = {"status": status, "body": initialized}
            assert status == 200 and initialized.get("ok"), initialized
            project = Path(initialized["project_root"]).resolve()
            assert project.is_relative_to((data / "legacy").resolve()), project
            assert initialized["status"]["project"]["marker"] is True
        try:
            urllib.request.urlopen(sup.base_url + "/api/modules", timeout=10)
            raise AssertionError("Original API unexpectedly accepted no credential")
        except urllib.error.HTTPError as e:
            assert e.code == 401
            report["unsigned_legacy_api"] = e.code
        jar = CookieJar()
        browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        with browser.open(sup.info()["workbenchUrl"], timeout=20) as r:
            html = r.read().decode("utf-8")
        assert "selectOriginalModule" in html
        with browser.open(sup.base_url + "/api/modules", timeout=20) as r:
            modules = json.load(r)
        report["cookie_workbench"] = {"cookie_count": len(list(jar)), "modules": modules,
                                      "navigation_hook": True}
        report["ok"] = True
    except Exception as exc:
        import traceback
        report["ok"] = False
        report["error"] = traceback.format_exc()
    finally:
        if svc:
            svc.stop()
        report["shutdown"] = sup.stop()
        (data / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"ok": report.get("ok"), "error": report.get("error"), "result": str(data / "result.json")}, ensure_ascii=False))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
