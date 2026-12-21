from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3


def fingerprint(connection, table):
    rows = connection.execute('SELECT * FROM "' + table.replace('"', '""') + '" ORDER BY rowid').fetchall()
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode('utf-8')
    return {'rows': len(rows), 'sha256': hashlib.sha256(payload).hexdigest()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('backup', 'verify'))
    parser.add_argument('--database', required=True)
    parser.add_argument('--evidence', required=True)
    args = parser.parse_args()
    source, evidence = Path(args.database).resolve(), Path(args.evidence).resolve()
    root = Path(__file__).resolve().parents[1]
    if not source.is_file() or not evidence.is_relative_to(root / 'artifacts'):
        raise SystemExit('Database or evidence path is invalid')
    evidence.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as connection:
        if args.mode == 'backup':
            backup = evidence / 'before.sqlite'
            if backup.exists():
                raise SystemExit('Preserve existing backup')
            with sqlite3.connect(backup) as destination:
                connection.backup(destination)
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                      if row[0] != 'schema_meta']
            report = {'schema': connection.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0],
                      'tables': {table: fingerprint(connection, table) for table in tables}}
            (evidence / 'before.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            print(json.dumps({'backup': str(backup), 'schema': report['schema'], 'tables': len(tables)}))
        else:
            before = json.loads((evidence / 'before.json').read_text(encoding='utf-8'))
            after = {table: fingerprint(connection, table) for table in before['tables']}
            drift = [table for table in after if after[table] != before['tables'][table]]
            report = {'schema': connection.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0],
                      'tables_checked': len(after), 'changed_tables': drift,
                      'original_tasks_preserved': after['tasks'] == before['tables']['tasks'],
                      'tasks': after['tasks']['rows']}
            (evidence / 'after.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            print(json.dumps(report))


if __name__ == '__main__':
    main()
