"""Candidate generation fails closed instead of selecting an installed browser."""
import importlib.util
import json
from pathlib import Path

import pytest


def load_builder():
    script = Path(__file__).resolve().parents[2] / "scripts/prepare_hypit_runtime.py"
    spec = importlib.util.spec_from_file_location("hypit_builder_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def populate(root, browser=True):
    names = ["vendor/hypit/node/node.exe", "vendor/hypit/bin/hypit.mjs",
             "tools/ffmpeg/ffmpeg.exe", "tools/ffmpeg/ffprobe.exe"]
    if browser:
        names += ["vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe"]
    for name in names:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fixture bytes: " + name.encode())


def test_catalog_only_contains_package_relative_execution_paths(tmp_path, monkeypatch):
    module = load_builder()
    root = tmp_path / "legacy"
    populate(root)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "version", lambda exe, args: "156.0.8078.47" if "headless" in exe.name else "1.2.3")
    old_catalog = root / "vendor/hypit/catalog.json"
    old_catalog.write_text('{"old_machine":"D:\\\\old-app"}', encoding="utf-8")
    module.make_catalog(root)
    data = json.loads(old_catalog.read_text(encoding="utf-8"))
    item = data["candidates"][0]
    entries = [item[k] for k in ("node", "cli", "ffmpeg", "ffprobe")]
    entries += list(item["chrome"].values())
    for entry in entries:
        assert not Path(entry["path"]).is_absolute()
        target = root / entry["path"]
        assert target.is_file() and entry["sha256"] == module.sha(target)
    assert "old-app" not in old_catalog.read_text(encoding="utf-8")
    assert not (root / "vendor/hypit/catalog.pre-portable.json.bak").exists()
    assert list((tmp_path / ".runtime-probes/catalog-backups").glob("*.json"))


def test_missing_browser_never_falls_back_to_system_chrome(tmp_path):
    module = load_builder()
    root = tmp_path / "legacy"
    populate(root, browser=False)
    with pytest.raises(RuntimeError, match="Missing/non-bundled"):
        module.make_catalog(root)
