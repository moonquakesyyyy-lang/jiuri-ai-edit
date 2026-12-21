"""核对创作候选的包内模块、schema、资源与前端快照。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from verify_release_alignment import _as_code, open_pyz, resolve_exe

ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "jiuri.precut_document", "jiuri.precut_mapping", "jiuri.precut_plan",
    "jiuri.engine.precut", "jiuri.subtitle_document", "jiuri.subtitle_transcription",
    "jiuri.subtitle_export", "jiuri.engine.subtitle", "jiuri.story_draft_service",
    "jiuri.story_edit_plan", "jiuri.agent_runtime", "srt", "smolagents",
    "smolagents.agents", "smolagents.models",
)
RESOURCES = (
    "LICENSES/srt-LICENSE", "LICENSES/smolagents-LICENSE", "LICENSES/THIRD-PARTY.md",
    "tools/ffmpeg/ffmpeg.exe", "tools/ffmpeg/ffprobe.exe",
    "smolagents/prompts/toolcalling_agent.yaml", "frontend/dist/index.html",
)
LEGACY_FILES = (
    "app/src/bch_core.py", "app/src/web_server.py", "app/src/bch_ai.py", "config.ini",
    *(f"hypit-templates/{template}/{name}" for template in ("koubo", "ranking", "street")
      for name in ("template.json", "main.svml", "main.svrun", "recipes.svs")),
)


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def file_match(source: Path, candidate: Path) -> dict:
    source_sha = sha(source) if source.is_file() else ""
    candidate_sha = sha(candidate) if candidate.is_file() else ""
    return {"exists": candidate.is_file(), "source_sha256": source_sha,
            "candidate_sha256": candidate_sha, "matches": bool(source_sha) and source_sha == candidate_sha}


def verify(candidate: Path, frontend: Path) -> dict:
    exe, layout = resolve_exe(candidate)
    if layout != "electron":
        raise ValueError("候选须使用 Electron 后端布局")
    backend = exe.parent
    internal = backend / "_internal"
    pyz = open_pyz(exe)
    modules = {name: name in pyz.toc for name in MODULES}
    namespace = {"__name__": "packaged_schema_gate"}
    exec(_as_code(pyz.extract("jiuri.db")), namespace)
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(namespace["SCHEMA"])
        tables = sorted(row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'agent_session_precut_%'"))
    finally:
        db.close()
    schema = {"version": namespace["DB_SCHEMA_VERSION"], "precut_tables": tables}
    resources = {name: {"exists": (internal / name).is_file(),
                        "bytes": (internal / name).stat().st_size if (internal / name).is_file() else 0}
                 for name in RESOURCES}
    licenses = {name: file_match(ROOT / "packaging" / name, internal / name)
                for name in RESOURCES if name.startswith("LICENSES/")}
    front_files = sorted(path for path in frontend.rglob("*") if path.is_file())
    front_matches = {path.relative_to(frontend).as_posix(): file_match(
        path, internal / "frontend/dist" / path.relative_to(frontend)) for path in front_files}
    legacy = {name: file_match(ROOT / "legacy" / name, backend / "legacy" / name) for name in LEGACY_FILES}
    bootstrap = file_match(ROOT / "legacy_compat/legacy_bootstrap.py", backend / "legacy/app/src/legacy_bootstrap.py")
    report = {"candidate": str(candidate), "backend_exe": str(exe), "modules": modules,
              "schema": schema, "resources": resources, "licenses": licenses,
              "frontend_snapshot": str(frontend), "frontend_file_count": len(front_matches),
              "frontend_files": front_matches, "legacy_files": legacy, "bootstrap": bootstrap}
    report["ok"] = (all(modules.values()) and schema["version"] == 7
                    and tables == ["agent_session_precut_heads", "agent_session_precut_revisions"]
                    and all(item["exists"] and item["bytes"] > 0 for item in resources.values())
                    and all(item["matches"] for item in licenses.values())
                    and bool(front_matches) and all(item["matches"] for item in front_matches.values())
                    and all(item["matches"] for item in legacy.values()) and bootstrap["matches"])
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--frontend-snapshot", required=True)
    parser.add_argument("--json", required=True)
    args = parser.parse_args()
    output = Path(args.json).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = verify(Path(args.candidate).resolve(), Path(args.frontend_snapshot).resolve())
    except Exception as error:
        report = {"ok": False, "error": f"{type(error).__name__}: {error}"}
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": report["ok"], "json": str(output),
                      "modules": len(report.get("modules", {})),
                      "frontend_files": report.get("frontend_file_count", 0)}, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
