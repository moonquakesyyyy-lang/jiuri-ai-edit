import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.evaluate_creation_tool_policy import DEFAULT_CASES, evaluate, read_json, validate_cases


@pytest.fixture
def cases():
    return read_json(DEFAULT_CASES)


@pytest.fixture
def snapshots():
    return {"schema_version": 1, "snapshots": [{
        "case_id": "mix-01",
        "old_all55": {"stage": "all", "tools": [f"tool_{index}" for index in range(55)],
                      "groups": ["all"], "unavailable": []},
        "new": {"stage": "arbitrary_stage", "tools": ["tool_0", "tool_1"],
                "groups": ["arbitrary_group"], "unavailable": [{"tool": "tool_54", "reason": "missing input"}]},
        "invalid_tools": [{"tool": "tool_54", "reason": "independent capability review"}],
    }]}


def real_run(identifier="run-1", **overrides):
    run = {"run_id": identifier, "case_id": "mix-01", "policy": "new",
           "evidence_kind": "real_user_run", "material_ref": "test-manifest",
           "evidence_ref": "test-run-log", "completed": True, "quality_score": 0.75,
           "quality_evidence_ref": "test-human-review", "cost_cny": 2,
           "elapsed_seconds": 20, "first_response_seconds": 1,
           "human_revision_count": 1, "tool_calls": 4, "invalid_tool_calls": 1}
    run.update(overrides)
    return run


def test_representative_cases_have_material_requirements_and_acceptance(cases):
    assert len(validate_cases(cases)) == 25
    assert "真实用户素材待提供" in cases["material_note"]
    for workflow in ("mix", "replicate", "speech", "story", "precut"):
        assert sum(case["workflow"] == workflow for case in cases["cases"]) == 5
    assert len({case["text"] for case in cases["cases"]}) == 25


def test_snapshot_metrics_and_unmeasured_actuals(cases, snapshots):
    report = evaluate(cases, snapshots)
    assert report["snapshot_case_count"] == 1
    assert len(report["missing_snapshot_case_ids"]) == 24
    assert report["mean_tool_count_reduction"] == 53
    assert report["policy_summary"]["old_all55"]["invalid_tool_exposure_rate"] == pytest.approx(1 / 55)
    assert report["policy_summary"]["new"]["invalid_tool_exposure_count"] == 0
    for actual in report["actual"].values():
        assert actual["run_count"] == 0
        for metric in ("completion_rate", "mean_quality_score", "total_cost_cny",
                       "mean_elapsed_seconds", "mean_first_response_seconds", "invalid_tool_call_rate"):
            assert actual[metric] is None


def test_missing_oracle_is_unknown_not_zero(cases, snapshots):
    del snapshots["snapshots"][0]["invalid_tools"]
    report = evaluate(cases, snapshots)
    assert report["policy_summary"]["new"]["invalid_tool_exposure_count"] is None
    assert report["cases"][0]["new"]["invalid_tools_exposed"] is None


def test_unavailable_metadata_is_not_the_invalidity_oracle(cases, snapshots):
    snapshots["snapshots"][0]["new"]["unavailable"] = [{"tool": "tool_0", "reason": "policy declaration"}]
    report = evaluate(cases, snapshots)
    assert report["cases"][0]["new"]["declared_unavailable_exposed"] == ["tool_0"]
    assert report["cases"][0]["new"]["invalid_tool_exposure_count"] == 0


def test_empty_tools_and_empty_snapshots_have_defined_denominators(cases, snapshots):
    snapshots["snapshots"][0]["new"]["tools"] = []
    report = evaluate(cases, snapshots)
    assert report["cases"][0]["new"]["invalid_tool_exposure_count"] == 0
    assert report["policy_summary"]["new"]["invalid_tool_exposure_rate"] is None
    report = evaluate(cases, {"schema_version": 1, "snapshots": []})
    assert report["mean_tool_count_reduction"] is None


def test_actual_metrics_use_only_measured_real_runs(cases, snapshots):
    runs = {"schema_version": 1, "runs": [real_run(), real_run("run-2", completed=False,
        quality_score=None, cost_cny=None, tool_calls=6, invalid_tool_calls=0),
        real_run("fixture", evidence_kind="synthetic_fixture", quality_score=1)]}
    report = evaluate(cases, snapshots, runs)
    actual = report["actual"]["new"]
    assert actual["run_count"] == 2 and actual["case_count"] == 1
    assert actual["completion_rate"] == 0.5
    assert actual["mean_quality_score"] == 0.75 and actual["quality_score_sample_count"] == 1
    assert actual["mean_cost_cny"] == 2 and actual["total_cost_cny"] is None
    assert actual["invalid_tool_call_rate"] == 0.1
    assert report["excluded_run_count"] == 1
    assert report["actual"]["old_all55"]["completion_rate"] is None


def test_fixture_only_runs_cannot_supply_actual_quality(cases, snapshots):
    report = evaluate(cases, snapshots, {"schema_version": 1, "runs": [
        real_run(evidence_kind="synthetic_fixture")]})
    assert report["actual"]["new"]["mean_quality_score"] is None
    assert report["actual"]["new"]["completion_rate"] is None
    assert report["actual"]["new"]["total_cost_cny"] is None


@pytest.mark.parametrize("change", [
    {"completed": "yes"}, {"quality_score": 1.5}, {"quality_evidence_ref": ""},
    {"cost_cny": -1}, {"cost_cny": float("nan")}, {"cost_cny": float("inf")},
    {"cost_cny": True}, {"human_revision_count": 0.5}, {"material_ref": ""},
    {"evidence_ref": ""}, {"invalid_tool_calls": 5}, {"tool_calls": None},
    {"policy": "unknown"}, {"case_id": "unknown"}, {"first_response_seconds": 30},
])
def test_invalid_run_measurements_are_rejected(cases, snapshots, change):
    with pytest.raises(ValueError):
        evaluate(cases, snapshots, {"schema_version": 1, "runs": [real_run(**change)]})


def test_duplicate_run_ids_are_rejected(cases, snapshots):
    with pytest.raises(ValueError, match="duplicate"):
        evaluate(cases, snapshots, {"schema_version": 1, "runs": [real_run(), real_run()]})


@pytest.mark.parametrize("mutation", ["duplicate_case", "unknown_case", "duplicate_tool", "wrong_baseline", "missing_reason"])
def test_invalid_snapshots_are_rejected(cases, snapshots, mutation):
    entry = snapshots["snapshots"][0]
    if mutation == "duplicate_case":
        snapshots["snapshots"].append(copy.deepcopy(entry))
    elif mutation == "unknown_case":
        entry["case_id"] = "unknown"
    elif mutation == "duplicate_tool":
        entry["new"]["tools"].append("tool_0")
    elif mutation == "wrong_baseline":
        entry["old_all55"]["tools"].pop()
    else:
        del entry["invalid_tools"][0]["reason"]
    with pytest.raises(ValueError):
        evaluate(cases, snapshots)


def test_cli_reads_json_snapshots_and_writes_report(cases, snapshots, tmp_path):
    source = tmp_path / "snapshots.json"
    output = tmp_path / "report.json"
    source.write_text(json.dumps(snapshots), encoding="utf-8-sig")
    script = Path(__file__).resolve().parents[2] / "scripts/evaluate_creation_tool_policy.py"
    result = subprocess.run([sys.executable, str(script), "--snapshots", str(source),
                             "--output", str(output)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert read_json(output) == evaluate(cases, snapshots)
    source.write_text('{"schema_version": 1, "snapshots": [{}]}', encoding="utf-8")
    result = subprocess.run([sys.executable, str(script), "--snapshots", str(source)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2
    assert "evaluation error:" in result.stderr
