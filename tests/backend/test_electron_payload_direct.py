import builtins
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE_RELATIVE = "resources/backend/legacy/vendor/hypit/node/node.exe"


def _usable_node(candidate):
    if not candidate.is_file():
        return False
    try:
        probe = subprocess.run(
            [str(candidate), "-v"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


_node_candidates = [
    ROOT / "dist/九日AI剪辑/legacy/vendor/hypit/node/node.exe",
    ROOT / "legacy/vendor/hypit/node/node.exe",
]
NODE = next((candidate for candidate in _node_candidates if _usable_node(candidate)), None)
if NODE is None:
    _system_node = shutil.which("node")
    NODE = Path(_system_node) if _system_node and _usable_node(Path(_system_node)) else Path("__missing_node__")
HELPER = ROOT / "packaging/extras/installer-payload.cjs"


@pytest.fixture
def builder():
    spec = importlib.util.spec_from_file_location("direct_payload_builder", ROOT / "scripts/build_electron_installer_payload.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write(builder, root, relative, data=b"fixture"):
    file = root / relative
    Path(builder.long_path(file.parent)).mkdir(parents=True, exist_ok=True)
    Path(builder.long_path(file)).write_bytes(data)
    return file


@pytest.fixture
def source(builder, tmp_path):
    root = tmp_path / "候选 空格" / "win-unpacked"
    for relative in [*builder.REQUIRED, NODE_RELATIVE]:
        write(builder, root, relative, (relative + "\n").encode("utf-8"))
    write(builder, root, "中文素材/空文件.mp4", b"")
    write(builder, root, "中文素材/画面.txt", "中文内容".encode("utf-8"))
    (root / "empty").mkdir()
    write(builder, root, "resources/backend/legacy/data/tasks.db")
    write(builder, root, "resources/backend/docs/evidence/run/tasks.db")
    write(builder, root, "resources/backend/legacy/app/src/__pycache__/bootstrap.pyc")
    write(builder, root, "resources/backend/legacy/vendor/hypit/packages/cli/src/types.d.ts")
    write(builder, root, "resources/backend/legacy/vendor/hypit/other.ts")
    write(builder, root, "notes.log")
    deep = "deep/" + "/".join(["n" * 21] * 2) + "/长路径.bin"
    write(builder, root, deep, b"long-path")
    return root


def read_json(file):
    return json.loads(file.read_text(encoding="utf-8"))


@pytest.mark.parametrize("run_id", ["../old", "nested/run", ".."])
def test_main_rejects_run_id_traversal_before_mutation(builder, source, tmp_path, run_id):
    output = tmp_path / "release"
    with pytest.raises(SystemExit):
        builder.main(["--candidate", str(source.parent), "--out-root", str(output), "--run-id", run_id])
    assert not output.exists()


def test_main_preserves_existing_result_without_reuse(builder, source, tmp_path):
    output = tmp_path / "release"
    sentinel = output / "existing" / "payload" / "result.txt"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("keep", encoding="utf-8")
    with pytest.raises(SystemExit):
        builder.main(["--candidate", str(source.parent), "--out-root", str(output), "--run-id", "existing"])
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_main_allows_fresh_independent_output(builder, source, tmp_path):
    output = tmp_path / "release"
    assert builder.main(["--candidate", str(source.parent), "--out-root", str(output),
                         "--run-id", "fresh", "--format", "dir", "--install-root", "D:\\J2"]) == 0
    assert (output / "fresh" / "payload-audit.json").is_file()


def test_main_rejects_output_inside_candidate(builder, source):
    with pytest.raises(SystemExit):
        builder.main(["--candidate", str(source.parent), "--out-root", str(source), "--run-id", "nested"])
    assert not (source / "nested").exists()


def test_direct_matches_directory_payload_and_reads_sources_once(builder, source, tmp_path, monkeypatch):
    old = tmp_path / "old"
    old.mkdir()
    payload = old / "payload"
    builder.copy_payload(source, payload)
    budget = builder.measure_budget(payload, "D:\\J2")
    builder.build_bin_payload(payload, old)
    original_open = builtins.open
    reads = {}

    def counted_open(file, mode="r", *args, **kwargs):
        if mode == "rb" and str(file).startswith(builder.long_path(source)):
            reads[str(file)] = reads.get(str(file), 0) + 1
        return original_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counted_open)
    direct = tmp_path / "direct"
    result = builder.build_direct_bin(source, direct, "test", "D:\\J2")
    direct_manifest = read_json(direct / "payload-manifest.json")
    old_manifest = read_json(old / "payload-manifest.json")
    assert direct_manifest == old_manifest
    assert builder.sha256_file(direct / "payload.bin") == direct_manifest["binSha256"]
    audit = read_json(direct / "payload-audit.json")
    assert audit["pathBudget"] == budget
    assert audit["payloadRoot"] is None
    assert audit["sourceRoot"] == str(source.absolute())
    assert audit["buildMode"] == "direct-bin"
    assert result["payload"] is None and not (direct / "payload").exists()
    assert all(value == 1 for value in reads.values())
    assert len(reads) == direct_manifest["fileCount"]
    files = {entry["path"]: entry for entry in direct_manifest["files"]}
    assert files["中文素材/空文件.mp4"]["size"] == 0
    assert "empty" in direct_manifest["directories"]
    assert "resources/backend/legacy/vendor/hypit/packages/cli/src/index.ts" in files
    assert "resources/backend/legacy/vendor/hypit/node_modules/@hypit/video/src/index.ts" in files
    assert not any("tasks.db" in name or "__pycache__" in name or name.endswith((".log", ".d.ts")) for name in files)
    assert (direct / "node.exe").read_bytes() == (source / NODE_RELATIVE).read_bytes()


def test_direct_preserves_file_beyond_source_path_limit(builder, source, tmp_path):
    relative = "long/长路径.bin"
    while builder.utf16_len(str(source / relative)) <= builder.FILE_PATH_LIMIT:
        relative = "n" * 16 + "/" + relative
    file = write(builder, source, relative, b"long-source-path")
    assert builder.utf16_len(str(file)) > builder.FILE_PATH_LIMIT
    copied = tmp_path / "directory-payload"
    builder.copy_payload(source, copied)
    assert Path(builder.long_path(copied / relative)).read_bytes() == b"long-source-path"
    output = tmp_path / "long-output"
    builder.build_direct_bin(source, output, "test", "D:\\J2")
    manifest = read_json(output / "payload-manifest.json")
    entry = next(entry for entry in manifest["files"] if entry["path"] == relative)
    assert entry["size"] == len(b"long-source-path")
    assert entry["sha256"] == builder.sha256_file(file)
    with (output / "payload.bin").open("rb") as payload:
        payload.seek(entry["offset"])
        assert payload.read(entry["size"]) == b"long-source-path"


def test_walk_error_fails_without_publishing(builder, source, tmp_path, monkeypatch):
    def denied_walk(root, *, followlinks, onerror):
        assert followlinks is False
        onerror(PermissionError("unreadable directory"))
        return iter(())

    monkeypatch.setattr(builder.os, "walk", denied_walk)
    output = tmp_path / "denied-output"
    with pytest.raises(PermissionError, match="unreadable directory"):
        builder.build_direct_bin(source, output, "test", "D:\\J2")
    assert list(output.iterdir()) == []


@pytest.mark.parametrize("arguments", [[], ["--format", "both"], ["--format", "dir"],
                                     ["--format", "bin", "--reuse"], ["--format", "bin", "--portable"]])
def test_direct_cli_rejects_incompatible_arguments(builder, arguments):
    with pytest.raises(SystemExit) as error:
        builder.main(["--run-id", "test", "--direct-bin", *arguments])
    assert error.value.code == 2


def test_direct_cli_creates_only_binary_artifacts(builder, source, tmp_path, capsys):
    result = builder.main(["--run-id", "direct", "--candidate", str(source.parent),
                           "--out-root", str(tmp_path / "output"), "--install-root", "D:\\J2",
                           "--direct-bin", "--format", "bin", "--json"])
    assert result == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["buildMode"] == "direct-bin"
    assert summary["payload"] is None
    assert {file.name for file in (tmp_path / "output/direct").iterdir()} == {
        "payload.bin", "payload-manifest.json", "payload-audit.json", "node.exe"}


def test_missing_required_and_node_fail_without_publishing(builder, source, tmp_path):
    (source / builder.REQUIRED[0]).unlink()
    (source / NODE_RELATIVE).unlink()
    output = tmp_path / "missing"
    with pytest.raises(ValueError, match="载荷缺少"):
        builder.build_direct_bin(source, output, "test", "D:\\J2")
    assert list(output.iterdir()) == []


def test_case_conflict_fails_without_publishing(builder, source, tmp_path, monkeypatch):
    original_entries = builder._direct_source_entries

    def duplicate(root):
        for entry in original_entries(root):
            yield entry
            if entry[0] == "jiuri-shell.exe":
                yield ("JIURI-SHELL.EXE", *entry[1:])

    monkeypatch.setattr(builder, "_direct_source_entries", duplicate)
    output = tmp_path / "conflict"
    with pytest.raises(ValueError, match="大小写冲突"):
        builder.build_direct_bin(source, output, "test", "D:\\J2")
    assert list(output.iterdir()) == []


@pytest.mark.parametrize("change", ["size", "mtime"])
def test_source_change_fails_without_publishing(builder, source, tmp_path, monkeypatch, change):
    target = source / "jiuri-shell.exe"
    original_open = builtins.open

    class ChangingReader:
        def __init__(self, file):
            self.file = file
            self.changed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.file.close()

        def fileno(self):
            return self.file.fileno()

        def read(self, size):
            data = self.file.read(size)
            if data and not self.changed:
                self.changed = True
                if change == "size":
                    with original_open(builder.long_path(target), "ab") as writer:
                        writer.write(b"changed")
                else:
                    info = target.stat()
                    os.utime(builder.long_path(target), ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
            return data

    def changed_open(file, mode="r", *args, **kwargs):
        handle = original_open(file, mode, *args, **kwargs)
        if mode == "rb" and str(file) == builder.long_path(target):
            return ChangingReader(handle)
        return handle

    monkeypatch.setattr(builtins, "open", changed_open)
    output = tmp_path / ("changed-" + change)
    with pytest.raises(ValueError, match="源文件已变化"):
        builder.build_direct_bin(source, output, "test", "D:\\J2")
    assert list(output.iterdir()) == []


def test_existing_output_is_preserved(builder, source, tmp_path):
    output = tmp_path / "existing"
    output.mkdir()
    sentinel = output / "existing.txt"
    sentinel.write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="新建或为空"):
        builder.build_direct_bin(source, output, "test", "D:\\J2")
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_oversized_install_path_fails_without_publishing(builder, source, tmp_path):
    output = tmp_path / "budget"
    with pytest.raises(ValueError, match="路径超预算"):
        builder.build_direct_bin(source, output, "test", "D:\\" + "x" * 200)
    assert list(output.iterdir()) == []


@pytest.mark.parametrize("directory", [False, True])
def test_links_are_rejected(builder, source, tmp_path, directory):
    target = tmp_path / "outside"
    if directory:
        target.mkdir()
        (target / "file.txt").write_text("outside", encoding="utf-8")
    else:
        target.write_text("outside", encoding="utf-8")
    link = source / "linked"
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError:
        pytest.skip("Creating symbolic links is unavailable")
    output = tmp_path / "linked-output"
    with pytest.raises(ValueError, match="链接路径"):
        builder.build_direct_bin(source, output, "test", "D:\\J2")
    assert list(output.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_junction_is_rejected(builder, source, tmp_path):
    target = tmp_path / "junction-target"
    target.mkdir()
    junction = source / "junction"
    import _winapi
    _winapi.CreateJunction(str(target), str(junction))
    try:
        with pytest.raises(ValueError, match="链接路径"):
            builder.build_direct_bin(source, tmp_path / "junction-output", "test", "D:\\J2")
    finally:
        junction.rmdir()


@pytest.mark.skipif(not NODE.is_file(), reason="Requires bundled Node")
def test_direct_payload_formal_helper_lifecycle(builder, tmp_path):
    source = tmp_path / "small-source"
    for relative in [*builder.REQUIRED, NODE_RELATIVE]:
        write(builder, source, relative)
    write(builder, source, "中文文件.txt", b"media")
    (source / "empty").mkdir()
    output = tmp_path / "small-output"
    target = tmp_path / "app"
    builder.build_direct_bin(source, output, "helper-test", str(target))
    env = dict(os.environ)
    env.pop("NODE_OPTIONS", None)
    env.pop("NODE_PATH", None)
    for mode in ("install", "verify", "remove"):
        args = [str(NODE), str(HELPER), mode, "--root", str(target),
                "--manifest", str(output / "payload-manifest.json")]
        if mode == "install":
            args += ["--payload", str(output / "payload.bin")]
        result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert json.loads(result.stdout)["ok"] is True
        if mode == "install":
            assert (target / "中文文件.txt").read_bytes() == b"media"
            assert (target / "empty").is_dir()
    assert not (target / "中文文件.txt").exists()
