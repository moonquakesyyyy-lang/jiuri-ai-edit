import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import uuid

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/verify_specialist_http.py"


@pytest.fixture(scope="module")
def acceptance():
    lab = ROOT / "artifacts" / ("specialist-http-pytest-" + uuid.uuid4().hex[:12])
    result = subprocess.run([sys.executable, str(SCRIPT), "--lab", str(lab)],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=120,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    report = json.loads((lab / "report.json").read_text(encoding="utf-8"))
    assert result.returncode == 0, (report.get("error"), result.stdout, result.stderr)
    return report


def test_real_http_parallel_and_idempotent_replay(acceptance):
    calls = acceptance["fake_gateway_calls"]
    parallel = [call for call in calls if ":parallel:" in call["logical_request_id"]]
    assert len(calls) == 6 and len(parallel) == 2
    assert max(call["started"] for call in parallel) < min(call["finished"] for call in parallel)
    responses = [item for item in acceptance["requests"] if item["method"] == "POST"
                 and (item["body"] or {}).get("client_request_id") == "parallel"]
    successful = [item["response"] for item in responses if item["status"] == 200]
    assert len(successful) == 3 and successful[0] == successful[1] == successful[2]
    assert sum(item["status"] == 409 for item in responses) == 3


def test_real_http_cost_roles_and_citation_failures(acceptance):
    requests = {item["body"]["client_request_id"]: item for item in acceptance["requests"]
                if isinstance(item["body"], dict) and "client_request_id" in item["body"]}
    assert requests["denied"]["response"]["detail"]["code"] == "E_SPECIALIST_COST_CONFIRM"
    assert requests["unknown"]["status"] == requests["bad-source"]["status"] == 422
    for name in ("forged", "foreign"):
        result = requests[name]["response"]
        assert result["all_failed"] and not result["ok"]
        assert "report" not in result["reports"][0]
    partial = requests["partial"]["response"]
    assert partial["partial"] and partial["failed_roles"] == ["script"]


def test_restart_and_session_isolation(acceptance):
    checks = {check["name"]: check["ok"] for check in acceptance["checks"]}
    for name in ("restart_list_persisted", "restart_events_persisted", "restart_replay_zero_calls",
                 "other_session_list_empty", "other_session_detail_denied", "persisted_report_count"):
        assert checks[name]
    assert len([name for name in checks if name.startswith("restart_detail_")]) == 4
    assert acceptance["network"]["blocked"] == []
    assert acceptance["network"]["model_sentinel_requests"] == []
    assert acceptance["public"]["attempted"] is False


def test_serve_exposes_current_session_and_stops():
    lab = ROOT / "artifacts" / ("specialist-http-serve-pytest-" + uuid.uuid4().hex[:12])
    process = subprocess.Popen([sys.executable, str(SCRIPT), "--lab", str(lab),
                                "--serve", "--serve-seconds", "45"], cwd=ROOT,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        deadline = time.monotonic() + 45
        server = {}
        while time.monotonic() < deadline and process.poll() is None:
            if (lab / "server.json").exists():
                server = json.loads((lab / "server.json").read_text(encoding="utf-8"))
                if server["state"] == "running":
                    break
            time.sleep(.1)
        assert server.get("state") == "running"
        request = urllib.request.Request(server["baseUrl"] + "/api/v1/agent/sessions/"
                                         + server["sid"] + "/specialists",
                                         headers={"Authorization": "Bearer " + server["token"]})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=10) as response:
            assert json.load(response)["count"] == 4
        (lab / "STOP").touch()
        assert process.wait(timeout=25) == 0
        assert json.loads((lab / "server.json").read_text(encoding="utf-8"))["state"] == "stopped"
    finally:
        if process.poll() is None:
            if lab.exists():
                (lab / "STOP").touch()
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_worker_missing_model_when_explicit_candidate_supplied():
    executable = os.environ.get("JIURI_SPECIALIST_TEST_EXE")
    if not executable:
        pytest.skip("Set JIURI_SPECIALIST_TEST_EXE to validate a packaged Worker")
    lab = ROOT / "artifacts" / ("specialist-http-worker-pytest-" + uuid.uuid4().hex[:12])
    result = subprocess.run([sys.executable, str(SCRIPT), "--lab", str(lab), "--exe", executable],
                            cwd=ROOT, capture_output=True, timeout=120,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    report = json.loads((lab / "report.json").read_text(encoding="utf-8"))
    assert result.returncode == 0, report
    assert report["model_limitation"]["http_status"] in (409, 503)
    assert report["network"]["model_sentinel_requests"] == []
    assert "fake_gateway_calls" not in report
