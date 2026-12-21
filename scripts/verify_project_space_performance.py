"""Measure project-space list performance on an isolated in-memory database."""
from __future__ import annotations
import hashlib
import json
import math
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.agent_session_service import AgentSessionService  # noqa: E402
from jiuri.assets import AssetStore  # noqa: E402
from jiuri.db import Database  # noqa: E402
from jiuri.project_space_service import ProjectSpaceService  # noqa: E402
SESSION_COUNT = 100
ROUND_COUNT = 30
LIST_LIMIT = 100
OUTPUT = ROOT / "artifacts" / "project-space-20261113" / "performance-final.json"
SOURCE_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower, upper = math.floor(position), math.ceil(position)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)
def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
def encode(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
def main() -> None:
    db = Database(":memory:")
    try:
        sessions = AgentSessionService(SimpleNamespace(db=db, settings={}))
        ctx = SimpleNamespace(db=db, agent_sessions=sessions,
                              assets=AssetStore(db, SimpleNamespace()))
        service = ProjectSpaceService(ctx)
        for _ in range(SESSION_COUNT):
            sessions.create_session("agent")
        statements = []
        sql_count = 0
        def count_sql(statement: str) -> None:
            nonlocal sql_count
            sql_count += 1
            statements.append(statement)
        db._conn.set_trace_callback(count_sql)
        database_before = db._conn.serialize()
        result_before = encode(service.list(limit=LIST_LIMIT))
        timings = []
        sql_counts = []
        results = [result_before]
        for _ in range(ROUND_COUNT):
            before = sql_count
            started = time.perf_counter_ns()
            result = service.list(limit=LIST_LIMIT)
            timings.append((time.perf_counter_ns() - started) / 1_000_000)
            sql_counts.append(sql_count - before)
            results.append(encode(result))
        statement_count = len(statements)
        db._conn.set_trace_callback(None)
        database_after = db._conn.serialize()
        result_after = encode(service.list(limit=LIST_LIMIT))
        output = {
            "script_sha256": SOURCE_SHA,
            "python": sys.version.split()[0],
            "database": ":memory:",
            "sessions": SESSION_COUNT,
            "rounds": ROUND_COUNT,
            "limit": LIST_LIMIT,
            "result_count": len(json.loads(result_before)["projects"]),
            "sql_count": statement_count,
            "sql_counts": sql_counts,
            "sql": statements,
            "elapsed_ms": {
                "median": statistics.median(timings),
                "p95": percentile(timings, 0.95),
                "min": min(timings),
                "max": max(timings),
            },
            "database": {
                "before_sha256": digest(database_before),
                "after_sha256": digest(database_after),
                "before_equals_after": database_before == database_after,
            },
            "results": {
                "before_sha256": digest(result_before),
                "after_sha256": digest(result_after),
                "before_equals_after": result_before == result_after,
                "all_rounds_equal": all(item == result_before for item in results),
            },
        }
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    finally:
        db.close()
if __name__ == "__main__":
    main()
