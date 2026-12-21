"""Freeze semantic precut sources, build and final local verification evidence."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / 'artifacts/semantic-precut-20261113'
TARGET_NAME = os.environ.get('JIURI_SEMANTIC_FREEZE_NAME', 'freeze-final').strip()
if not TARGET_NAME or Path(TARGET_NAME).name != TARGET_NAME:
    raise SystemExit('JIURI_SEMANTIC_FREEZE_NAME must be a single directory name')
TARGET = BATCH / TARGET_NAME


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def entry(path: Path) -> dict:
    return {'path': path.relative_to(ROOT).as_posix(), 'bytes': path.stat().st_size, 'sha256': digest(path)}


def main() -> None:
    if TARGET.exists():
        raise SystemExit('Freeze directory already exists; preserve it and select a new batch')
    report_path = BATCH / 'lab-07-final/semantic-ui-report.json'
    report = json.loads(report_path.read_text(encoding='utf-8'))
    script = ROOT / 'scripts/verify_semantic_precut_ui.cjs'
    assert report['ok'] and len(report['checks']) == 7 and all(item['ok'] for item in report['checks'])
    assert report['scriptSha256'] == digest(script)
    assert report['providerPosts'] == 1 and report['paidCalls'] == 0
    assert report['requestEvidence']['transport'] == 'loopback HTTP fixture'
    assert len(report['media']) == 2 and all(item['decoded'] for item in report['media'])
    assert report['sourcePreserved']
    stopped = json.loads((BATCH / 'lab-07-final/server-complete.json').read_text(encoding='utf-8'))
    assert stopped['stopped'] and not stopped['networkBlocks']
    sources = '''backend/jiuri/db.py
backend/jiuri/agent_session_service.py
backend/jiuri/agent_session_api.py
backend/jiuri/agent_tool_registry.py
backend/jiuri/server.py
backend/jiuri/legacy_api.py
backend/jiuri/precut_document.py
backend/jiuri/precut_mapping.py
backend/jiuri/precut_plan.py
backend/jiuri/precut_semantic.py
backend/jiuri/precut_semantic_model.py
backend/jiuri/semantic_model_gateway.py
backend/jiuri/subtitle_document.py
backend/jiuri/engine/precut.py
legacy/app/src/bch_ai.py
legacy/app/src/web_server.py
frontend/src/components/agent/SemanticPrecutPanel.vue
frontend/src/components/agent/PrecutWorkspace.vue
frontend/src/views/AgentChatView.vue
frontend/src/types/precut.ts
frontend/src/services/agent-session-api.ts
frontend/src/stores/agent-session-store.ts
frontend/src/data/creation-workflows.ts
frontend/src/tests/semantic-agent-confirmation.test.ts
frontend/src/tests/semantic-precut-panel.test.ts
frontend/src/tests/precut-workspace.test.ts
frontend/src/tests/precut-agent-integration.test.ts
frontend/src/tests/story-shot-agent-confirmation.test.ts
frontend/src/tests/speech-agent-confirmation.test.ts
frontend/src/tests/agent-execution-retry.test.ts
tests/backend/test_precut_semantic.py
tests/backend/test_semantic_model_gateway.py
scripts/verify_semantic_precut_server.py
scripts/verify_semantic_precut_ui.cjs
scripts/verify_precut_long_source.py
scripts/freeze_semantic_precut.py
docs/语义精剪候选_施工与验收_2026-11-13.md
docs/作品空间_首批施工任务书_2026-11-13.md
docs/创作能力矩阵_2026-11-11.md'''.splitlines()
    source_paths = [ROOT / name for name in sources]
    assert all(path.is_file() for path in source_paths), [str(path) for path in source_paths if not path.is_file()]
    source_paths.extend(sorted((ROOT / 'frontend/dist').rglob('*')))
    source_paths = sorted({path for path in source_paths if path.is_file()})
    assert len(source_paths) >= len(sources)
    evidence_paths = [BATCH / name for name in ('backend-verification.json', 'backend-semantic-freeze.log',
        'backend-semantic-final.log', 'backend-semantic-third.log', 'root-core-tests.log',
        'frontend-tests-final.log', 'frontend-build-final.log', 'final-review.json')]
    evidence_paths.extend(path for path in (BATCH / 'lab-07-final').iterdir()
                          if path.is_file() and path.suffix in ('.json', '.png'))
    evidence_paths.extend(Path(item['path']) for item in report['media'])
    long_run = ROOT / 'artifacts/precut-long-source-20261113/run-final-1606'
    evidence_paths.append(long_run / 'verification.json')
    evidence_paths.extend([ROOT / 'artifacts/precut-long-source-20261113/run-final-1606.log'])
    long_report = json.loads((long_run / 'verification.json').read_text(encoding='utf-8'))
    assert long_report['status'] == 'passed' and len(long_report['checks']) == 8
    assert long_report['script_sha256'].lower() == digest(ROOT / 'scripts/verify_precut_long_source.py')
    for media in (long_report['fixture']['source_900']['path'], long_report['fixture']['source_901']['path'],
                  long_report['checks'][5]['detail']['output']):
        evidence_paths.append(Path(media))
    evidence_paths.extend(path for path in (long_run / 'data/logs').glob('*.log'))
    evidence_paths.append(long_run / 'review.json')
    evidence_paths.append(long_run / 'preview-frame.png')
    assert all(path.is_file() for path in evidence_paths)
    for item in report['media']:
        assert digest(Path(item['path'])) == item['sha256']
    TARGET.mkdir()
    archive = TARGET / 'semantic-precut-source-build.zip'
    frozen_sources, frozen_evidence = list(map(entry, source_paths)), list(map(entry, evidence_paths))
    with ZipFile(archive, 'w', compression=ZIP_DEFLATED) as bundle:
        for path in source_paths + evidence_paths:
            bundle.write(path, path.relative_to(ROOT).as_posix())
    manifest = {
        'schema': 1, 'createdAt': datetime.now(timezone.utc).isoformat(),
        'scope': 'semantic precut source/build and local loopback fixture evidence',
        'databaseSchema': 11, 'sources': frozen_sources, 'evidence': frozen_evidence,
        'archive': entry(archive),
        'verification': {'semanticTests': 36, 'semanticAndRetryTests': 83, 'expandedBackendTests': 180,
            'coreBackendTests': 175, 'frontendTests': 754, 'frontendFiles': 77, 'frontendBuild': True,
            'frontendModules': 2418, 'browserChecks': 7, 'mediaDecodeCount': 2, 'viewportCount': 2,
            'fixtureModelPosts': 1, 'fixturePaidCallAudit': 0, 'sourcePreserved': True,
            'longSourceChecks': 8, 'longSourceSeconds': 900, 'overLimitSeconds': 901,
            'fullRenderCancellationSeconds': long_report['checks'][6]['detail']['cancel_latency_seconds']},
    }
    (TARGET / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    drift = []
    with ZipFile(archive) as bundle:
        for item in frozen_sources + frozen_evidence:
            original = ROOT / item['path']
            archived = bundle.read(item['path'])
            if digest(original) != item['sha256'] or hashlib.sha256(archived).hexdigest() != item['sha256']:
                drift.append(item['path'])
    readback = {'ok': not drift, 'sourceCount': len(frozen_sources), 'evidenceCount': len(frozen_evidence),
                'driftCount': len(drift), 'drift': drift, 'archiveSha256': digest(archive)}
    (TARGET / 'readback.json').write_text(json.dumps(readback, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    assert not drift, drift
    print(json.dumps(readback, ensure_ascii=False))


if __name__ == '__main__':
    main()
