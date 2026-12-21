import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("electron_payload_builder", ROOT / "scripts/build_electron_installer_payload.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@pytest.mark.parametrize("relative", [
    "resources/backend/docs/evidence/run/data/tasks.db",
    "resources/backend/legacy/.verify-tmp/devdata/legacy/agent/ledger.sqlite3",
    "resources/backend/legacy/app/src/__pycache__/legacy_bootstrap.cpython-312.pyc",
])
def test_installer_excludes_verification_state(relative):
    assert builder.should_skip(Path(relative))


@pytest.mark.parametrize("relative", [
    "resources/backend/legacy/app/src/legacy_bootstrap.py",
    "resources/backend/legacy/runtime/python/Lib/site-packages/pkg/__pycache__/module.cpython-312.pyc",
    "resources/backend/legacy/vendor/hypit/packages/cli/src/index.ts",
    "resources/backend/_internal/vendor/rea-video/README.md",
])
def test_installer_keeps_runtime_sources_and_dependencies(relative):
    assert not builder.should_skip(Path(relative))
