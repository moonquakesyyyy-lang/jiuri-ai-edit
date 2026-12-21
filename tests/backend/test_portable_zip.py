import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from scripts import pack_zip


def test_zip_includes_files_under_deep_directories(tmp_path):
    source = tmp_path / "portable"
    relative = Path(*(["deep-folder-20261202"] * 15)) / "片段.bin"
    deep_file = Path(pack_zip._long(source / relative))
    deep_file.parent.mkdir(parents=True)
    deep_file.write_bytes(b"video fixture")
    (source / "九日AI剪辑.exe").write_bytes(b"launcher fixture")
    target = tmp_path / "release.zip"

    run = subprocess.run([sys.executable, pack_zip.__file__, "--source", str(source), "--target", str(target)],
                         capture_output=True, text=True, check=True)
    build, verification = [json.loads(line) for line in run.stdout.splitlines()]

    assert build["files"] == 2 and verification["ok"]
    with zipfile.ZipFile(target) as archive:
        assert archive.read(relative.as_posix()) == b"video fixture"


@pytest.mark.parametrize("change", ["none", "missing", "content", "flag", "directory"])
def test_zip_matches_installer_payload(tmp_path, change):
    source = tmp_path / "portable"
    source.mkdir()
    entries = []
    offset = 0
    for name, data in {"九日AI剪辑.exe": b"launcher", "media.bin": b"video"}.items():
        (source / name).write_bytes(data)
        entries.append({"path": name, "size": len(data), "offset": offset,
                        "sha256": hashlib.sha256(data).hexdigest()})
        offset += len(data)
    (source / "empty").mkdir()
    (source / "portable.flag").write_text("portable", encoding="utf-8")
    manifest = tmp_path / "payload-manifest.json"
    manifest.write_text(json.dumps({"format": "jiuri-payload-v1", "standalone": True, "files": entries,
                                    "directories": ["empty"], "fileCount": len(entries), "totalBytes": offset}),
                        encoding="utf-8")
    if change == "missing":
        (source / "media.bin").unlink()
    elif change == "content":
        (source / "media.bin").write_bytes(b"other")
    elif change == "flag":
        (source / "portable.flag").unlink()
    elif change == "directory":
        (source / "empty").rmdir()
    target = tmp_path / "release.zip"
    pack_zip.pack(source, target)

    assert pack_zip.verify(target, manifest)["ok"] == (change == "none")


def test_read_error_preserves_previous_archive(tmp_path):
    source = tmp_path / "missing-source"
    target = tmp_path / "release.zip"
    target.write_bytes(b"previous release")

    with pytest.raises(FileNotFoundError):
        pack_zip.pack(source, target)
    assert target.read_bytes() == b"previous release"
