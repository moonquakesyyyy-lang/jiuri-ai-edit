"""Freeze verified project-space source, build, and controlled local evidence."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / 'artifacts/project-space-20261113'
LAB = BATCH / 'lab-project-03-final'
FREEZE = BATCH / 'freeze'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def entry(path):
    return {'path': path.relative_to(ROOT).as_posix(), 'bytes': path.stat().st_size, 'sha256': sha(path)}


def main():
    if FREEZE.exists():
        raise SystemExit('Freeze already exists; preserve it and use a new batch')
    ui = json.loads((LAB / 'project-ui-report.json').read_text(encoding='utf-8'))
    server = json.loads((LAB / 'server.json').read_text(encoding='utf-8'))
    stopped = json.loads((LAB / 'server-complete.json').read_text(encoding='utf-8'))
    review = json.loads((BATCH / 'final-review.json').read_text(encoding='utf-8'))
    perf = json.loads((BATCH / 'performance-final.json').read_text(encoding='utf-8'))
    assert ui['ok'] and len(ui['checks']) == 10 and all(item['ok'] for item in ui['checks'])
    assert ui['scriptSha256'] == sha(ROOT / 'scripts/verify_project_space_ui.cjs')
    assert not ui['pageErrors'] and not ui['failedResponses'] and not ui['externalRequests']
    assert stopped['stopped'] and not stopped['networkBlocks']
    assert review['status'] == 'PASS' and all(item['decodeExit'] == 0 for item in review['media'])
    assert perf['script_sha256'] == sha(ROOT / 'scripts/verify_project_space_performance.py')
    assert set(perf['sql_counts']) == {4} and perf['database']['before_equals_after']
    assert perf['results']['all_rounds_equal']
    assert '108 passed' in (BATCH / 'backend-final.log').read_text(encoding='utf-8')
    assert '771 passed' in (BATCH / 'frontend-final.log').read_text(encoding='utf-8')
    assert '2426 modules' in (BATCH / 'build-final.log').read_text(encoding='utf-8')
    assert sha(Path(server['sourcePath'])).upper() == server['sourceSha256'].upper()
    source_names = '''backend/jiuri/project_space_service.py
backend/jiuri/project_space_api.py
backend/jiuri/db.py
backend/jiuri/api.py
backend/jiuri/agent_session_service.py
frontend/src/services/project-space-api.ts
frontend/src/services/agent-session-api.ts
frontend/src/stores/project-space-store.ts
frontend/src/stores/agent-session-store.ts
frontend/src/stores/app-state.ts
frontend/src/views/ProjectSpaceView.vue
frontend/src/views/CreationWorkbenchView.vue
frontend/src/views/AgentChatView.vue
frontend/src/components/agent/RecentProjects.vue
frontend/src/components/common/Sidebar.vue
frontend/src/App.vue
frontend/src/tests/project-space.test.ts
frontend/src/tests/recent-projects.test.ts
frontend/src/tests/creation-workbench.test.ts
frontend/src/tests/main-flow-entries.test.ts
frontend/src/tests/agent-entry-research.test.ts
tests/backend/test_project_space.py
scripts/verify_project_space_server.py
scripts/verify_project_space_ui.cjs
scripts/verify_project_space_performance.py
scripts/freeze_project_space.py
docs/作品空间_首批施工任务书_2026-11-13.md
docs/作品空间_施工与验收_2026-11-13.md
docs/创作能力矩阵_2026-11-11.md'''.splitlines()
    sources = [ROOT / name for name in source_names]
    sources.extend(path for path in (ROOT / 'frontend/dist').rglob('*') if path.is_file())
    evidence = [BATCH / name for name in ('backend-final.log', 'frontend-final.log', 'build-final.log',
                 'final-review.json', 'performance-final.json', 'server03.log')]
    evidence.extend(path for path in LAB.iterdir() if path.is_file() and path.suffix in ('.json', '.png'))
    evidence.extend(Path(value) for value in server['media'].values())
    evidence.extend([Path(server['sourcePath']), LAB / 'data/tasks.db'])
    evidence.extend((LAB / 'data/logs').glob('*.log'))
    sources, evidence = sorted(set(sources)), sorted(set(evidence))
    assert all(path.is_file() for path in sources + evidence)
    records = [entry(path) for path in sources + evidence]
    FREEZE.mkdir()
    archive = FREEZE / 'project-space-source-build-evidence.zip'
    with ZipFile(archive, 'w', compression=ZIP_DEFLATED) as bundle:
        for path in sources + evidence:
            bundle.write(path, path.relative_to(ROOT).as_posix())
    manifest = {'schema': 1, 'createdAt': datetime.now(timezone.utc).isoformat(),
                'scope': 'project-space first batch source/build and local controlled-media acceptance',
                'databaseSchema': 12, 'sources': [entry(path) for path in sources],
                'evidence': [entry(path) for path in evidence], 'archive': entry(archive),
                'verification': {'backendTests': 108, 'frontendTests': 771, 'frontendFiles': 79,
                    'buildModules': 2426, 'browserChecks': 10, 'viewports': 2, 'decodedMedia': 2,
                    'sourcePreserved': True, 'fixtureModelRequests': 0,
                    'performanceSessions': 100, 'performanceRounds': 30, 'sqlPerRound': 4}}
    (FREEZE / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    drift = []
    with ZipFile(archive) as bundle:
        for record in records:
            archived_sha = hashlib.sha256(bundle.read(record['path'])).hexdigest()
            if archived_sha != record['sha256'] or sha(ROOT / record['path']) != record['sha256']:
                drift.append(record['path'])
    readback = {'ok': not drift, 'sourceCount': len(sources), 'evidenceCount': len(evidence),
                'driftCount': len(drift), 'drift': drift, 'archiveSha256': sha(archive)}
    (FREEZE / 'readback.json').write_text(json.dumps(readback, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    assert not drift
    print(json.dumps(readback, ensure_ascii=False))


if __name__ == '__main__':
    main()
