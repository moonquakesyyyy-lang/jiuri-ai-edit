"""Freeze verified project-copy source and controlled local evidence."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / "artifacts/project-copy-20261113"
LAB = BATCH / "lab-03"
FREEZE = Path(os.environ.get("JIURI_COPY_FREEZE") or (BATCH / "freeze")).resolve()
if not FREEZE.is_relative_to(BATCH):
    raise SystemExit("JIURI_COPY_FREEZE must be inside the batch directory")

SOURCE_FILES = """
backend/jiuri/project_copy_service.py
backend/jiuri/project_space_service.py
backend/jiuri/project_space_api.py
backend/jiuri/db.py
backend/jiuri/story_generation.py
backend/jiuri/speech_generation.py
frontend/src/services/project-space-api.ts
frontend/src/stores/project-space-store.ts
frontend/src/views/ProjectSpaceView.vue
frontend/src/tests/project-copy.test.ts
tests/backend/test_project_copy.py
tests/backend/test_project_space.py
scripts/verify_project_copy_server.py
scripts/verify_project_copy_ui.cjs
""".split()

EVIDENCE_FILES = """
server.json
server-complete.json
provider-state.json
copy-ui-report.json
copy-source-detail.png
copy-result-detail.png
copy-archived-disabled.png
copy-small-viewport.png
""".split()


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def entry(path: Path) -> dict:
    return {
        "path": path.relative_to(ROOT).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": sha(path),
    }


def main() -> None:
    if FREEZE.exists():
        raise SystemExit("Freeze already exists; preserve it and use a new batch")
    ui = json.loads((LAB / "copy-ui-report.json").read_text(encoding="utf-8"))
    server = json.loads((LAB / "server.json").read_text(encoding="utf-8"))
    stopped = json.loads((LAB / "server-complete.json").read_text(encoding="utf-8"))
    provider = json.loads((LAB / "provider-state.json").read_text(encoding="utf-8"))
    assert ui["ok"] and len(ui["checks"]) == 6 and all(item["ok"] for item in ui["checks"])
    assert ui["scriptSha256"] == sha(ROOT / "scripts/verify_project_copy_ui.cjs")
    assert not ui["pageErrors"] and not ui["failedResponses"] and not ui["externalRequests"]
    assert ui["layouts"][0]["scrollWidth"] <= ui["layouts"][0]["clientWidth"] + 1
    assert stopped["stopped"] and not stopped["networkBlocks"] and stopped["paidCalls"] == 0
    assert not provider["networkBlocks"] and provider["paidCalls"] == 0
    assert sha(Path(server["sourcePath"])).upper() == server["sourceSha256"].upper()
    assert "20 passed" in (BATCH / "backend-copy-final.log").read_text(encoding="utf-8")
    assert "87 passed" in (BATCH / "backend-adjacent-final.log").read_text(encoding="utf-8")
    assert "777 passed" in (BATCH / "frontend-final.log").read_text(encoding="utf-8")
    assert "built in" in (BATCH / "build-final.log").read_text(encoding="utf-8")

    FREEZE.mkdir()
    source_dir = FREEZE / "source"
    evidence_dir = FREEZE / "evidence"
    source_dir.mkdir()
    evidence_dir.mkdir()
    source_entries = []
    for relative in SOURCE_FILES:
        origin = ROOT / relative
        target = source_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(origin.read_bytes())
        source_entries.append(entry(origin))
    evidence_entries = []
    for name in EVIDENCE_FILES:
        origin = LAB / name
        target = evidence_dir / name
        target.write_bytes(origin.read_bytes())
        evidence_entries.append(entry(origin))
    for name in (
        "backend-copy-final.log",
        "backend-adjacent-final.log",
        "frontend-final.log",
        "build-final.log",
    ):
        evidence_entries.append(entry(BATCH / name))

    archive = FREEZE / "source.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        for relative in SOURCE_FILES:
            bundle.write(ROOT / relative, relative)

    manifest = {
        "batch": "project-copy-20261113",
        "lab": LAB.relative_to(ROOT).as_posix(),
        "sourceCount": len(source_entries),
        "evidenceCount": len(evidence_entries),
        "source": source_entries,
        "evidence": evidence_entries,
        "archive": entry(archive),
        "uiScriptSha256": ui["scriptSha256"],
        "sourceMediaSha256": server["sourceSha256"],
        "checks": [item["name"] for item in ui["checks"]],
    }
    (FREEZE / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    drift = []
    for item in source_entries:
        target = source_dir / item["path"]
        if sha(target) != item["sha256"]:
            drift.append(item["path"])
    for item in evidence_entries:
        origin = ROOT / item["path"]
        if sha(origin) != item["sha256"]:
            drift.append(item["path"])
    readback = {
        "batch": manifest["batch"],
        "sourceCount": manifest["sourceCount"],
        "evidenceCount": manifest["evidenceCount"],
        "drift": drift,
        "zeroDrift": not drift,
        "platformChecks": 6,
        "checks": manifest["checks"],
        "archiveSha256": manifest["archive"]["sha256"],
        "manifestSha256": sha(FREEZE / "manifest.json"),
    }
    (FREEZE / "readback.json").write_text(
        json.dumps(readback, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "sourceCount": readback["sourceCount"],
                "evidenceCount": readback["evidenceCount"],
                "zeroDrift": readback["zeroDrift"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
