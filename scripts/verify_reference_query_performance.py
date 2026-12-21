from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from jiuri.creation_flow import CreationFlowService
from jiuri.db import Database


def previous_query(database, asset_id, *, successful=True, require_id=False):
    rows = database.query("SELECT payload FROM agent_session_events WHERE session_id=? "
                          "AND event_type='tool_result' ORDER BY seq", ('benchmark',))
    selected = None
    for row in rows:
        payload = json.loads(row['payload'])
        if payload.get('tool') not in ('analyze_reference', 'observe_reference'):
            continue
        if successful and not payload.get('ok'):
            continue
        analysis = (payload.get('result') or {}).get('analysis') or {}
        if analysis.get('reference_asset_id') == asset_id and (not require_id or analysis.get('analysis_id')):
            selected = analysis
    return selected


def measure(operation, repeats):
    operation()
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        operation()
        samples.append((time.perf_counter() - start) * 1000)
    return {'median_ms': round(statistics.median(samples), 3),
            'max_ms': round(max(samples), 3), 'repeats': repeats}


def run_case(database, event_count, reference_position, repeats):
    database.execute('DELETE FROM agent_session_events')
    rows = []
    for index in range(event_count):
        payload = {'tool': 'validate_plan', 'ok': True, 'result': {'padding': 'x' * 1000}}
        if index == reference_position:
            payload = {'tool': 'analyze_reference', 'ok': True, 'result': {'analysis': {
                'reference_asset_id': 'asset-benchmark', 'analysis_id': 'analysis-benchmark', 'state': 'running'}}}
        rows.append(('benchmark', index + 1, '', 'tool_result', json.dumps(payload), 'stamp'))
    database.executemany('INSERT INTO agent_session_events VALUES(?,?,?,?,?,?)', rows)
    flow = CreationFlowService(SimpleNamespace(db=database))
    old = lambda: previous_query(database, 'asset-benchmark')
    new = lambda: flow.latest_reference('benchmark', 'asset-benchmark')
    assert old() == new()
    projected = new()
    selected_payload = rows[reference_position][4] if reference_position >= 0 else ''
    return {'events': event_count, 'reference_position': reference_position,
            'results_match': True, 'previous': measure(old, repeats), 'projected': measure(new, repeats),
            'previous_rows_returned': len(rows), 'projected_rows_returned': int(projected is not None),
            'previous_payload_bytes': sum(len(row[4].encode()) for row in rows),
            'projected_payload_bytes': len(selected_payload.encode())}


def measure_context_projection(database, repeats):
    def query(limit):
        return database.query("SELECT seq,event_type,payload FROM agent_session_events WHERE session_id=? "
            "AND run_id<>? AND event_type IN ('tool_result','execution_result') ORDER BY seq DESC LIMIT ?",
            ('benchmark', 'current', limit))
    previous = query(500)
    projected = query(8)
    assert [tuple(row) for row in previous[:8]] == [tuple(row) for row in projected]
    return {'results_match': True, 'previous': measure(lambda: query(500), repeats),
            'projected': measure(lambda: query(8), repeats),
            'previous_rows_returned': len(previous), 'projected_rows_returned': len(projected),
            'previous_payload_bytes': sum(len(row['payload'].encode()) for row in previous),
            'projected_payload_bytes': sum(len(row['payload'].encode()) for row in projected)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=15)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / 'artifacts') or not 1 <= args.repeats <= 100:
        raise SystemExit('Use an artifacts output path and 1..100 repeats')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='reference-query-') as temporary:
        database = Database(Path(temporary) / 'events.sqlite')
        try:
            cases = [run_case(database, count, position, args.repeats)
                     for count in (1000, 10000) for position in (0, count - 1, -1)]
            context = measure_context_projection(database, args.repeats)
        finally:
            database.close()
    report = {'ok': all(case['results_match'] for case in cases), 'cases': cases, 'context_projection': context,
              'measurement': 'local SQLite warm queries; synthetic 1KB event payloads', 'supplier_calls': 0}
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
