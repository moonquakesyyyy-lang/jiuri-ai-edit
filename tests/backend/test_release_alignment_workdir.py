import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_relative_verification_directory_is_absolute_before_worker_start(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("alignment_workdir_probe", ROOT / "scripts/verify_release_alignment.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    monkeypatch.chdir(tmp_path)
    exe = tmp_path / "candidate/resources/backend/jiuri-backend.exe"
    observed = []
    monkeypatch.setattr(verifier, "resolve_exe", lambda _: (exe, "electron"))
    monkeypatch.setattr(verifier, "check_static", lambda *_: {})
    monkeypatch.setattr(verifier, "check_frontend", lambda *_: {})
    monkeypatch.setattr(verifier, "check_hypit", lambda *_, **__: None)
    monkeypatch.setattr(verifier, "check_live", lambda *args: observed.append(args[-1]))

    result = verifier.main(["--target", str(exe), "--work-dir", "evidence/alignment"])

    assert result == 0
    assert observed == [tmp_path / "evidence/alignment"]
    assert not (exe.parent / "evidence").exists()
