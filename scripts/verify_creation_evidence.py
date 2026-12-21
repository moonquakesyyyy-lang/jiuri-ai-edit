"""Verify a local creation evidence manifest without model or network calls.

Manifest schema_version=1, root-relative files with role and sha256, and runs
binding file IDs to material/evidence/outputs/review. Integrity establishes
file identity; quality acceptance remains a separate human review.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PureWindowsPath


ROLES = {'material', 'execution', 'output', 'review'}


def verify(manifest: dict, root: Path) -> dict:
    root = root.resolve(strict=True)
    if not isinstance(manifest, dict) or manifest.get('schema_version') != 1:
        raise ValueError('schema_version must be 1')
    files = manifest.get('files')
    runs = manifest.get('runs')
    if not isinstance(files, list) or not isinstance(runs, list):
        raise ValueError('files and runs must be lists')
    if not files or not runs:
        raise ValueError('evidence needs at least one file and run')
    checked = {}
    paths = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError('file must be an object')
        identifier = entry.get('id')
        relative = entry.get('path')
        role = entry.get('role')
        digest = entry.get('sha256')
        if not isinstance(identifier, str) or not identifier.strip() or identifier in checked:
            raise ValueError('file IDs must be nonempty and unique')
        if role not in ROLES or not isinstance(relative, str) or not relative:
            raise ValueError('file role and relative path required')
        if not isinstance(digest, str) or len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest.lower()):
            raise ValueError('sha256 must be a 64 character hex digest')
        path = Path(relative)
        windows = PureWindowsPath(relative)
        if path.is_absolute() or path.drive or windows.drive or windows.root or '..' in path.parts or '..' in windows.parts:
            raise ValueError('evidence path must stay under root')
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise ValueError('evidence link leaves root')
        if target in paths:
            raise ValueError('each evidence file must have a unique path')
        paths.add(target)
        status = 'missing'
        actual = None
        if target.is_file():
            hasher = hashlib.sha256()
            with target.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    hasher.update(chunk)
            actual = hasher.hexdigest()
            status = 'verified' if actual == digest.lower() else 'changed'
        checked[identifier] = {'id': identifier, 'role': role, 'status': status, 'sha256': actual}
    results = []
    seen = set()
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError('run must be an object')
        identifier = run.get('run_id')
        if not isinstance(identifier, str) or not identifier.strip() or identifier in seen:
            raise ValueError('run IDs must be nonempty and unique')
        seen.add(identifier)
        kind = run.get('evidence_kind')
        if kind not in ('real_user_run', 'controlled_fixture'):
            raise ValueError('evidence_kind must identify real or controlled input')
        if type(run.get('completed')) is not bool:
            raise ValueError('completed must be boolean')
        failures = []
        for field, role in [('materials', 'material'), ('execution', 'execution'), ('outputs', 'output'), ('reviews', 'review')]:
            references = run.get(field, [])
            if not isinstance(references, list) or any(not isinstance(item, str) for item in references):
                raise ValueError(f'{field} must be file ID list')
            if len(set(references)) != len(references):
                raise ValueError(f'{field} has duplicate references')
            required = field in ('materials', 'execution') or run['completed']
            if required and not references:
                failures.append(f'missing_{field}')
            for reference in references:
                evidence = checked.get(reference)
                if not evidence or evidence['role'] != role:
                    failures.append(f'invalid_{field}_reference')
                elif evidence['status'] != 'verified':
                    failures.append(f'{field}_{evidence["status"]}')
        results.append({'run_id': identifier, 'evidence_kind': kind,
                        'integrity_ok': not failures, 'issues': sorted(set(failures)),
                        'eligible_for_real_metrics': kind == 'real_user_run' and not failures,
                        'quality_acceptance_verified': False})
    return {'schema_version': 1, 'ok': all(item['status'] == 'verified' for item in checked.values())
            and all(item['integrity_ok'] for item in results), 'files': list(checked.values()),
            'runs': results, 'scope': 'local_file_integrity_only'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        report = verify(json.loads(args.manifest.read_text(encoding='utf-8-sig')), args.root)
        result = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
        if args.output:
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(result)
        else:
            print(result, end='')
        return 0 if report['ok'] else 1
    except (ValueError, OSError) as error:
        parser.exit(2, f'evidence error: {error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
