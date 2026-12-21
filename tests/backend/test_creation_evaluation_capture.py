import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.capture_creation_policy_baseline import FIXTURE_KIND, SUPPORTED
from scripts.evaluate_creation_tool_policy import DEFAULT_CASES, evaluate, read_json


ROOT = Path(__file__).resolve().parents[2]
CASE_IDS = [case["id"] for case in read_json(DEFAULT_CASES)["cases"]]
STAGES = {
    "mix-01": "materials", "mix-02": "empty", "mix-03": "plan", "mix-04": "pending", "mix-05": "result",
    "replicate-01": "materials", "replicate-02": "empty", "replicate-03": "materials",
    "replicate-04": "story", "replicate-05": "plan",
    "speech-01": "speech", "speech-02": "speech", "speech-03": "speech", "speech-04": "pending",
    "speech-05": "unknown", "story-01": "empty", "story-02": "story", "story-03": "story",
    "story-04": "story", "story-05": "story", "precut-01": "materials", "precut-02": "materials",
    "precut-03": "materials", "precut-04": "pending", "precut-05": "precut",
}


@pytest.fixture(scope="module")
def full_capture(tmp_path_factory):
    output = tmp_path_factory.mktemp("creation-capture")
    result = subprocess.run([sys.executable, str(ROOT / "scripts/capture_creation_policy_baseline.py"),
        "--output-root", str(output), "--repeats", "12"], cwd=output, capture_output=True,
        text=True, encoding="utf-8", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stdout + result.stderr
    runs = list(output.glob("capture-*"))
    assert len(runs) == 1
    return runs[0]


def state_at(target, case_id):
    return read_json(target / "data" / case_id / "state.json")


def decoded_rows(state, table):
    return [json.loads(row["record_json"]) for row in state["ledger"][table]]


def test_capture_requires_entire_dataset_and_300_warm_samples(full_capture):
    report = read_json(full_capture / "capture.json")
    assert SUPPORTED == set(CASE_IDS)
    assert report["coverage"]["captured"] == report["coverage"]["total"] == 25
    assert report["coverage"]["fraction"] == 1
    assert report["coverage"]["failed"] == 0
    assert {case["status"] for case in report["coverage"]["cases"]} == {"captured"}
    assert report["warm_summary"]["sample_count"] == 300
    assert all(len(item["warm_ms"]) == 12 for item in report["measurements"])
    assert report["environment"]["network_attempt_count"] == 0
    assert report["source_changed_during_capture"] == []
    assert report["quality_acceptance"] is False
    evaluation = read_json(full_capture / "evaluation.json")
    assert evaluation == evaluate(read_json(DEFAULT_CASES), read_json(full_capture / "snapshots.json"))
    assert evaluation["missing_snapshot_case_ids"] == []
    assert evaluation["snapshot_case_count"] == 25
    for actual in evaluation["actual"].values():
        assert actual["run_count"] == 0
        assert actual["mean_quality_score"] is None
        assert actual["completion_rate"] is None
    assert evaluation["policy_summary"]["new"]["invalid_tool_exposure_count"] is None


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_each_case_has_isolated_persisted_state_and_exact_schema(full_capture, case_id):
    from jiuri.agent_tool_policy import select_tools
    from jiuri.agent_tool_registry import TOOLS

    state = state_at(full_capture, case_id)
    assert state["evidence_kind"] == FIXTURE_KIND
    assert state["fixture_state"]["evidence_kind"] == FIXTURE_KIND
    case_root = full_capture / "data" / case_id
    with sqlite3.connect(case_root / "tasks.db") as database:
        assert database.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        rows = database.execute("SELECT session_id,material_root,output_dir FROM agent_sessions").fetchall()
        assert state["session_id"] in {row[0] for row in rows}
        for session_id, material_root, output_dir in rows:
            assert Path(material_root).is_relative_to(case_root)
            assert Path(output_dir).is_relative_to(case_root)
        database.row_factory = sqlite3.Row
        from jiuri.agent_session_service import AgentSessionService
        from jiuri.assets import AssetStore
        from jiuri.config import Settings
        from jiuri.db import Database
        from jiuri.analysis.service import AnalysisService
        from types import SimpleNamespace

        settings = Settings(case_root / "settings.json")
        local_database = Database(case_root / "tasks.db")
        try:
            assets = AssetStore(local_database, settings)
            context = SimpleNamespace(db=local_database, settings=settings, assets=assets,
                analysis=AnalysisService(assets, settings) if case_id.startswith("replicate-")
                and case_id != "replicate-02" else None)
            service = AgentSessionService(context)
            source_case = next(case for case in read_json(DEFAULT_CASES)["cases"] if case["id"] == case_id)
            before = local_database._conn.total_changes
            policy = select_tools(service, state["session_id"], source_case["text"], groups=())
            assert local_database._conn.total_changes == before
        finally:
            local_database.close()
    snapshot_doc = read_json(case_root / "snapshots.json")
    snapshot = snapshot_doc["snapshots"][0]
    assert snapshot["new"] == policy
    assert policy["stage"] == STAGES[case_id]
    assert set(policy["tools"]) <= set(TOOLS)
    schema = read_json(full_capture / f"{case_id}-new-schema.json")
    variants = schema["properties"]["tool_calls"]["items"]["anyOf"]
    assert {item["properties"]["tool"]["enum"][0] for item in variants} == set(policy["tools"])
    assert len(variants) == len(policy["tools"])
    assert read_json(case_root / "evaluation.json") == evaluate(read_json(DEFAULT_CASES), snapshot_doc)
    for asset in state["manifest"]["assets"]:
        assert Path(asset["path"]).is_file()
        assert Path(asset["path"]).is_relative_to(case_root)
    assert all(not settings.get(group).get("api_key") for group in ("llm", "tts", "video", "vlm"))


def test_mix_has_five_reviewed_bindings_and_four_local_results(full_capture):
    state = state_at(full_capture, "mix-03")
    reviewed = state["fixture_state"]["approved_outputs"]
    assert len(reviewed) == 5
    assert {item["subtitle_revision"] for item in reviewed} == {state["subtitle_draft"]["revision"]}
    assert state["fixture_state"]["requested_patch"]["output_index"] == 1
    state = state_at(full_capture, "mix-05")
    tasks = state["ledger"]["tasks"]
    assert [task["state"] for task in tasks].count("succeeded") == 4
    failed = [task for task in tasks if task["state"] == "failed"]
    assert len(failed) == 1 and json.loads(failed[0]["error"])["code"] == "E_INTERRUPTED"
    for task in tasks:
        if task["state"] == "succeeded":
            assert all(Path(path).is_file() for path in json.loads(task["result"])["output_files"])
    assert len(state["ledger"]["agent_submission_intents"]) == 5


def test_reference_partial_gap_and_restart_bindings(full_capture):
    partial = state_at(full_capture, "replicate-03")["fixture_state"]
    assert partial["reference"]["state"] == "partial"
    assert partial["analysis"]["degradations"] == ["OCR_FAILED"]
    missing = state_at(full_capture, "replicate-04")["fixture_state"]
    assert missing["mapping"][2]["source_asset_id"] is None
    assert missing["missing_shot_id"] == "shot-3"
    state = state_at(full_capture, "replicate-05")
    asset_id = state["fixture_state"]["adopted_second_asset_id"]
    assert state["plan"]["shots"][1]["asset_id"] == asset_id
    assert state["story_draft"]["content"]["shots"][1]["source_asset_ids"] == [asset_id]
    assert state["story_draft"]["revision"] == 2
    assert len(state["ledger"]["agent_story_generation_adoptions"]) == 1


def test_speech_unknown_request_and_audio_composition(full_capture):
    state = state_at(full_capture, "speech-05")
    record = decoded_rows(state, "agent_speech_generations")[0]
    assert record["status"] == record["request_state"] == "unknown"
    assert record["job_id"] == ""
    assert record["client_request_id"] == record["request"]["client_request_id"]
    confirmation = state["ledger"]["agent_session_confirmations"][0]
    assert confirmation["state"] == "unknown"
    state = state_at(full_capture, "speech-04")
    composition = state["fixture_state"]["composition"]
    assert composition["music_gain"] < composition["voice_gain"]
    assert len(composition["voice_asset_ids"]) == 2
    for asset in decoded_rows(state, "agent_speech_audio_assets"):
        assert Path(asset["path"]).is_file()
        assert asset["duration_seconds"] == 3
        assert asset["fingerprint"]
    assert state["fixture_state"]["render_preparation"]["requires_confirmation"] is True
    revision = state_at(full_capture, "speech-03")["fixture_state"]["revision_binding"]
    assert revision["replace_segment_id"] == "segment-2"
    assert len(revision["preserve_asset_ids"]) == 1


def test_story_character_version_and_partial_generation(full_capture):
    state = state_at(full_capture, "story-02")
    assert len(state["fixture_state"]["character_bindings"]) == 4
    assert len({item["reference_asset_id"] for item in state["fixture_state"]["character_bindings"]}) == 1
    state = state_at(full_capture, "story-04")
    assert state["story_draft"]["revision"] == 2
    records = decoded_rows(state, "agent_story_generations")
    assert [record["story_revision"] for record in records] == [1, 2]
    assert records[0]["fee_confirmed"] is True
    assert records[1]["fee_confirmed"] is False
    assert records[0]["draft_digest"] != records[1]["draft_digest"]
    state = state_at(full_capture, "story-05")
    records = decoded_rows(state, "agent_story_generations")
    assert [record["status"] for record in records].count("adopted") == 4
    assert [record["status"] for record in records].count("interrupted") == 2
    assert len(state["ledger"]["agent_story_media_assets"]) == 4
    assert len(state["fixture_state"]["remaining_shots"]) == 2


def test_precut_long_source_running_task_and_project_isolation(full_capture):
    state = state_at(full_capture, "precut-01")
    assert state["manifest"]["assets"][0]["duration"] == 1200
    assert state["fixture_state"]["controlled_annotations"][-1]["end"] == 1200
    state = state_at(full_capture, "precut-04")
    assert state["ledger"]["tasks"][0]["state"] == "running"
    assert state["ledger"]["tasks"][0]["type"] == "precut_render"
    state = state_at(full_capture, "precut-05")
    current = state["fixture_state"]["current_document"]
    other = state["fixture_state"]["other_document"]
    assert current["session_id"] == state["session_id"] != other["session_id"]
    assert current["asset_id"] != other["asset_id"]
    assert len(state["ledger"]["agent_session_precut_revisions"]) == 2
    current_ids = {asset["asset_id"] for asset in state["manifest"]["assets"]}
    assert {item["asset_id"] for item in state["fixture_state"]["current_sources"]} <= current_ids
    assert other["asset_id"] not in current_ids


def test_fixture_failures_fail_capture_and_restore_environment(tmp_path):
    program = """
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from scripts import capture_creation_policy_baseline as capture
original = os.environ.get('JIURI_DATA_DIR')
def fail_case(case, *args):
    raise ValueError('controlled fixture setup failure: ' + case['id'])
capture.build_case = fail_case
result = capture.capture(SimpleNamespace(output_root=Path(sys.argv[1]), repeats=1))
assert os.environ.get('JIURI_DATA_DIR') == original
raise SystemExit(result)
"""
    result = subprocess.run([sys.executable, "-c", program, str(tmp_path)], cwd=ROOT,
        capture_output=True, text=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 1, result.stdout + result.stderr
    report = read_json(next(tmp_path.glob("capture-*/capture.json")))
    assert report["coverage"]["captured"] == 0
    assert report["coverage"]["failed"] == 25
    assert {item["status"] for item in report["coverage"]["cases"]} == {"failed"}
    assert all("controlled fixture setup failure" in item["reason"] for item in report["coverage"]["cases"])
    assert len(list(tmp_path.glob("capture-*/data/*/traceback.txt"))) == 25


def test_network_guard_rejects_socket_access_in_subprocess():
    program = """
import socket
from scripts.capture_creation_policy_baseline import block_network
attempts = block_network()
try:
    socket.getaddrinfo('127.0.0.1', 9)
except RuntimeError as error:
    assert 'Network disabled' in str(error)
else:
    raise AssertionError('network guard did not block socket resolution')
assert attempts == ['socket.getaddrinfo']
"""
    result = subprocess.run([sys.executable, "-c", program], cwd=ROOT, capture_output=True, text=True,
        timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stdout + result.stderr
