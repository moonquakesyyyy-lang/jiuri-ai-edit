"""Compare offline policy snapshots and optional real creation runs.

Usage: python scripts/evaluate_creation_tool_policy.py --snapshots snapshots.json
       [--runs runs.json] [--cases cases.json] [--output report.json]

Snapshots: {"schema_version": 1, "snapshots": [{"case_id": "mix-01",
  "old_all55": {"stage": "...", "tools": [55 distinct names], "groups": [],
                "unavailable": []},
  "new": {"stage": "...", "tools": ["..."], "groups": [], "unavailable": []},
  "invalid_tools": [{"tool": "...", "reason": "capability missing"}]}]}
Policy objects are saved select_tools(service, sid, text) results. invalid_tools
is an independently reviewed, shared capability/precondition oracle for the same
case context; omit it when unknown (exposure then stays null). An explicit empty
list means the reviewer found no invalid tools. unavailable is policy metadata,
not ground truth. Partial case coverage is reported. old_all55 must contain 55
unique names; tool names and stage/group values are otherwise unconstrained.

Runs: {"schema_version": 1, "runs": [{"run_id": "unique-id", "case_id": "mix-01",
  "policy": "new", "evidence_kind": "real_user_run", "evidence_ref": "run-log",
  "material_ref": "user-material-manifest", "completed": true,
  "quality_score": 1, "quality_evidence_ref": "acceptance-review",
  "cost_cny": 0.5, "elapsed_seconds": 20, "first_response_seconds": 1,
  "human_revision_count": 0, "tool_calls": 5, "invalid_tool_calls": 0}]}
Real runs must use actual user materials and record execution evidence. Other
evidence kinds are excluded and counted. Optional measurements may be null;
quality uses the fixture's acceptance rubric (0..1). Completion is user-accepted
delivery, not task submission. Means use only measured runs, with sample counts;
total cost requires costs for every included run. Rates are run-weighted, not
case-weighted. Evidence references are provenance supplied by the caller, not
verified by this offline reader. No model calls or credentials are required.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


DEFAULT_CASES = Path(__file__).resolve().parents[1] / "tests/fixtures/creation_evaluation_cases.json"
POLICIES = ("old_all55", "new")
MEASUREMENTS = (
    "quality_score", "cost_cny", "elapsed_seconds", "first_response_seconds",
    "human_revision_count", "tool_calls", "invalid_tool_calls",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def records(document, key):
    require(isinstance(document, dict) and document.get("schema_version") == 1,
            f"{key}: schema_version must be 1")
    value = document.get(key)
    require(isinstance(value, list), f"{key}: expected list")
    require(all(isinstance(item, dict) for item in value), f"{key}: expected objects")
    return value


def names(value, label):
    require(isinstance(value, list) and all(nonempty(item) for item in value),
            f"{label}: expected nonempty strings")
    require(len(value) == len(set(value)), f"{label}: duplicate names")
    return set(value)


def reasoned_tools(value, label):
    require(isinstance(value, list), f"{label}: expected list")
    require(all(isinstance(item, dict) and nonempty(item.get("tool"))
                and nonempty(item.get("reason")) for item in value),
            f"{label}: tool and reason required")
    return names([item["tool"] for item in value], label)


def validate_cases(document):
    cases = records(document, "cases")
    require(20 <= len(cases) <= 30, "cases: expected 20..30 representative cases")
    require(document.get("material_status") == "pending_user_materials"
            and nonempty(document.get("material_note")), "cases: material status required")
    identifiers = names([case.get("id") for case in cases], "case ids")
    require({case.get("workflow") for case in cases} ==
            {"mix", "replicate", "speech", "story", "precut"}, "cases: workflow coverage")
    for case in cases:
        require(nonempty(case.get("text")) and nonempty(case.get("scenario")),
                f"{case['id']}: text and scenario required")
        context = case.get("context")
        require(isinstance(context, dict) and nonempty(context.get("state")),
                f"{case['id']}: context state required")
        for key, value in (("facts", context.get("facts")),
                           ("required_user_materials", case.get("required_user_materials")),
                           ("acceptance", case.get("acceptance"))):
            require(bool(names(value, key)), f"{case['id']}: {key} required")
    return identifiers


def mean(values):
    return sum(values) / len(values) if values else None


def actual_metrics(runs, policy):
    selected = [run for run in runs if run["policy"] == policy]
    completed = [run["completed"] for run in selected if run.get("completed") is not None]
    metrics = {"run_count": len(selected), "case_count": len({run["case_id"] for run in selected}),
               "completion_rate": mean(completed), "completion_sample_count": len(completed)}
    for field in MEASUREMENTS:
        values = [run[field] for run in selected if run.get(field) is not None]
        metrics[f"mean_{field}"] = mean(values)
        metrics[f"{field}_sample_count"] = len(values)
    costs = [run["cost_cny"] for run in selected if run.get("cost_cny") is not None]
    metrics["total_cost_cny"] = sum(costs) if selected and len(costs) == len(selected) else None
    call_runs = [run for run in selected if run.get("tool_calls") is not None
                 and run.get("invalid_tool_calls") is not None]
    calls = sum(run["tool_calls"] for run in call_runs)
    metrics["invalid_tool_call_rate"] = (
        sum(run["invalid_tool_calls"] for run in call_runs) / calls if calls else None)
    metrics["tool_call_rate_sample_count"] = len(call_runs)
    return metrics


def validate_runs(document, case_ids):
    runs = records(document, "runs")
    names([run.get("run_id") for run in runs], "run ids")
    included = []
    for run in runs:
        require(run.get("case_id") in case_ids, "runs: unknown case_id")
        require(run.get("policy") in POLICIES, "runs: unknown policy")
        require(nonempty(run.get("evidence_kind")), "runs: evidence_kind required")
        if run["evidence_kind"] != "real_user_run":
            continue
        require(nonempty(run.get("evidence_ref")) and nonempty(run.get("material_ref")),
                "runs: execution and user material evidence required")
        require(run.get("completed") is None or type(run["completed"]) is bool,
                "runs: completed must be boolean or null")
        for field in MEASUREMENTS:
            value = run.get(field)
            if value is None:
                continue
            require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
                    f"runs: {field} must be a finite nonnegative number")
            if field in ("human_revision_count", "tool_calls", "invalid_tool_calls"):
                require(type(value) is int, f"runs: {field} must be an integer")
        if run.get("quality_score") is not None:
            require(run["quality_score"] <= 1 and nonempty(run.get("quality_evidence_ref")),
                    "runs: quality_score needs range 0..1 and quality_evidence_ref")
        if run.get("invalid_tool_calls") is not None:
            require(run.get("tool_calls") is not None
                    and run["invalid_tool_calls"] <= run["tool_calls"],
                    "runs: invalid_tool_calls requires sufficient tool_calls")
        if run.get("first_response_seconds") is not None and run.get("elapsed_seconds") is not None:
            require(run["first_response_seconds"] <= run["elapsed_seconds"],
                    "runs: first response exceeds elapsed time")
        included.append(run)
    return included, len(runs) - len(included)


def evaluate(cases_document, snapshots_document, runs_document=None):
    case_ids = validate_cases(cases_document)
    snapshots = records(snapshots_document, "snapshots")
    snapshot_ids = names([item.get("case_id") for item in snapshots], "snapshot case ids")
    require(snapshot_ids <= case_ids, "snapshots: unknown case_id")
    rows = []
    for snapshot in snapshots:
        invalid = (reasoned_tools(snapshot["invalid_tools"], "invalid_tools")
                   if snapshot.get("invalid_tools") is not None else None)
        row = {"case_id": snapshot["case_id"]}
        for policy_name in POLICIES:
            policy = snapshot.get(policy_name)
            require(isinstance(policy, dict) and nonempty(policy.get("stage")),
                    f"{policy_name}: policy with stage required")
            tools = names(policy.get("tools"), f"{policy_name}.tools")
            names(policy.get("groups"), f"{policy_name}.groups")
            unavailable = reasoned_tools(policy.get("unavailable"), f"{policy_name}.unavailable")
            require(policy_name != "old_all55" or len(tools) == 55,
                    "old_all55: expected exactly 55 unique tools")
            exposed = sorted(tools & invalid) if invalid is not None else None
            row[policy_name] = {
                "stage": policy["stage"], "groups": policy["groups"], "tool_count": len(tools),
                "invalid_tools_exposed": exposed,
                "invalid_tool_exposure_count": len(exposed) if exposed is not None else None,
                "invalid_tool_exposure_rate": len(exposed) / len(tools) if exposed is not None and tools else None,
                "declared_unavailable_exposed": sorted(tools & unavailable),
            }
        row["tool_count_reduction"] = row["old_all55"]["tool_count"] - row["new"]["tool_count"]
        rows.append(row)
    summary = {}
    for policy_name in POLICIES:
        measured = [row[policy_name] for row in rows
                    if row[policy_name]["invalid_tool_exposure_count"] is not None]
        exposed = sum(item["invalid_tool_exposure_count"] for item in measured)
        tools = sum(item["tool_count"] for item in measured)
        summary[policy_name] = {
            "mean_tool_count": mean([row[policy_name]["tool_count"] for row in rows]),
            "invalid_exposure_case_count": len(measured),
            "invalid_tool_exposure_count": exposed if measured else None,
            "invalid_tool_exposure_rate": exposed / tools if tools else None,
        }
    real_runs, excluded = validate_runs(runs_document, case_ids) if runs_document is not None else ([], 0)
    return {
        "schema_version": 1, "dataset_id": cases_document.get("dataset_id"),
        "evidence_scope": "offline_policy_snapshots_and_caller_supplied_run_evidence",
        "case_count": len(case_ids), "snapshot_case_count": len(rows),
        "missing_snapshot_case_ids": sorted(case_ids - snapshot_ids),
        "policy_summary": summary, "cases": rows,
        "mean_tool_count_reduction": mean([row["tool_count_reduction"] for row in rows]),
        "actual": {policy: actual_metrics(real_runs, policy) for policy in POLICIES},
        "excluded_run_count": excluded,
    }


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--runs", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        report = evaluate(read_json(args.cases), read_json(args.snapshots),
                          read_json(args.runs) if args.runs else None)
        output = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
    except (OSError, ValueError) as error:
        parser.exit(2, f"evaluation error: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
