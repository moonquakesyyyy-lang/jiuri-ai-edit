import copy
import io
import json
import os
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

SRC = Path(__file__).resolve().parents[2] / "legacy/app/src"
sys.path.insert(0, str(SRC))
import bch_whisper as whisper


@pytest.fixture
def cache_case(monkeypatch, tmp_path):
    directory = tmp_path / "模型"
    directory.mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
        (directory / name).write_bytes(b"model fixture")
    audio = tmp_path / "中文.wav"
    audio.write_bytes(b"media fixture")
    store = tmp_path / "store"
    store.mkdir()
    config = store / "config.json"
    config.write_bytes(b'{"preserve": true}')
    monkeypatch.setenv("BCH_STORE_DIR", str(store))
    monkeypatch.setenv("BCH_WHISPER_MODEL_DIR", str(directory))
    monkeypatch.delenv("BCH_WHISPER_PYTHON", raising=False)
    monkeypatch.setattr(whisper, "MODEL_DIR", str(tmp_path / "hub"))
    monkeypatch.setattr(whisper, "_model", None)
    monkeypatch.setattr(whisper, "_model_size_loaded", None)
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("unexpected network"))
    real_run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected subprocess"))
    state = SimpleNamespace(audio=audio, directory=directory, store=store, loads=0, calls=0, real_run=real_run,
                            segments=[{"start": 0.12345, "end": 1.98765, "text": " 原文\n中文！ "}])

    def transcribe(*args, **kwargs):
        state.calls += 1
        assert kwargs["word_timestamps"] is True
        assert kwargs["beam_size"] == 5
        return (iter([SimpleNamespace(**segment, words=None) for segment in state.segments]),
                SimpleNamespace(language="zh", language_probability=0.99))

    state.model = SimpleNamespace(transcribe=transcribe)

    def load(*args, **kwargs):
        state.loads += 1
        assert kwargs == {"device": "cpu", "compute_type": "int8", "local_files_only": True}
        return state.model

    package = ModuleType("faster_whisper")
    package.WhisperModel = load
    utilities = ModuleType("faster_whisper.utils")
    utilities.download_model = lambda *args, **kwargs: pytest.fail("unexpected model resolution")
    vad = ModuleType("faster_whisper.vad")
    vad.get_vad_model = lambda: None
    monkeypatch.setitem(sys.modules, "faster_whisper", package)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", utilities)
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    yield state
    assert config.read_bytes() == b'{"preserve": true}'
    assert whisper._inflight == {}


def transcribe(case, **kwargs):
    return whisper.transcribe_audio(case.audio, log=lambda message: None, **kwargs)


def cache_files(case):
    return list((case.store / "whisper-cache").glob("*.json"))


def test_persistent_hit_preserves_original_and_does_not_load_model(cache_case, monkeypatch):
    original_media = cache_case.audio.read_bytes()
    original_model = {path.name: path.read_bytes() for path in cache_case.directory.iterdir()}
    assert transcribe(cache_case) == cache_case.segments
    assert len(cache_files(cache_case)) == 1
    monkeypatch.setattr(whisper, "_model", None)
    monkeypatch.setattr(whisper, "_load_model", lambda *args: pytest.fail("cache hit loaded model"))
    result = transcribe(cache_case)
    assert result == cache_case.segments
    result[0]["text"] = "edited"
    assert transcribe(cache_case) == cache_case.segments
    assert cache_case.calls == cache_case.loads == 1
    assert cache_case.audio.read_bytes() == original_media
    assert {path.name: path.read_bytes() for path in cache_case.directory.iterdir()} == original_model


def test_equal_media_contents_share_result_across_paths(cache_case):
    transcribe(cache_case)
    renamed = cache_case.audio.with_name("另一个文件.wav")
    renamed.write_bytes(cache_case.audio.read_bytes())
    cache_case.audio = renamed
    assert transcribe(cache_case) == cache_case.segments
    assert cache_case.calls == 1


@pytest.mark.parametrize("filename", [None, "model.bin", "config.json", "tokenizer.json", "vocabulary.txt"])
def test_same_size_same_mtime_changes_invalidate(cache_case, filename):
    transcribe(cache_case)
    target = cache_case.directory / filename if filename else cache_case.audio
    before = target.stat()
    target.write_bytes(b"X" * before.st_size)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    transcribe(cache_case)
    assert cache_case.calls == 2
    assert cache_case.loads == (2 if filename else 1)


@pytest.mark.parametrize("kwargs", [{"lang": "en"}, {"lang": ""}, {"model_size": "small"}])
def test_parameters_invalidate(cache_case, kwargs):
    transcribe(cache_case)
    transcribe(cache_case, **kwargs)
    assert cache_case.calls == 2


def test_code_version_invalidates(cache_case, monkeypatch):
    transcribe(cache_case)
    monkeypatch.setattr(whisper, "CACHE_VERSION", whisper.CACHE_VERSION + 1)
    transcribe(cache_case)
    assert cache_case.calls == 2


def test_source_digest_invalidates(cache_case, monkeypatch, tmp_path):
    transcribe(cache_case)
    changed_source = tmp_path / "changed.py"
    changed_source.write_text("changed", encoding="utf-8")
    monkeypatch.setattr(whisper, "__file__", str(changed_source))
    transcribe(cache_case)
    assert cache_case.calls == 2


@pytest.mark.parametrize("damage", ["truncated", "list", "key", "version", "digest", "text",
                                    "negative", "nan", "bool", "empty", "oversized"])
def test_bad_cache_is_recomputed(cache_case, damage, monkeypatch):
    transcribe(cache_case)
    path = cache_files(cache_case)[0]
    record = json.loads(path.read_bytes())
    if damage == "truncated":
        path.write_text('{"key":', encoding="utf-8")
    elif damage == "list":
        path.write_text("[]", encoding="utf-8")
    elif damage == "oversized":
        monkeypatch.setattr(whisper, "CACHE_MAX_BYTES", 1024)
        path.write_bytes(b" " * 1025)
    else:
        if damage in ("key", "version"):
            record[damage] = "wrong"
        elif damage == "digest":
            record["segments"][0]["text"] = "tampered"
        elif damage == "text":
            record["segments"][0]["text"] = 123
        elif damage == "empty":
            record["segments"] = []
        else:
            record["segments"][0]["start"] = {"negative": -1, "nan": float("nan"), "bool": True}[damage]
        path.write_text(json.dumps(record), encoding="utf-8")
    assert transcribe(cache_case) == cache_case.segments
    assert cache_case.calls == 2
    assert json.loads(path.read_bytes())["segments"] == cache_case.segments


def test_cache_has_bounded_owned_files(cache_case, monkeypatch):
    monkeypatch.setattr(whisper, "CACHE_MAX_FILES", 3)
    directory = cache_case.store / "whisper-cache"
    directory.mkdir()
    unrelated = directory / "user-notes.json"
    unrelated.write_bytes(b"keep")
    for index in range(8):
        cache_case.audio.write_bytes(str(index).encode())
        transcribe(cache_case)
        assert len([path for path in directory.glob("*.json") if len(path.stem) == 64]) <= 3
    assert unrelated.read_bytes() == b"keep"
    assert not list(directory.glob("*.tmp"))


def test_atomic_replace_failure_leaves_no_partial_success(cache_case, monkeypatch):
    original_replace = os.replace
    observed = []

    def fail_replace(source, target):
        assert source.parent == target.parent
        assert json.loads(source.read_bytes())["segments"] == cache_case.segments
        assert not target.exists()
        observed.append(source)
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    assert transcribe(cache_case) == cache_case.segments
    assert observed and all(not path.exists() for path in observed)
    assert cache_files(cache_case) == []
    monkeypatch.setattr(os, "replace", original_replace)
    transcribe(cache_case)
    assert cache_case.calls == 2
    assert len(cache_files(cache_case)) == 1


def test_cache_directory_failure_does_not_discard_transcription(cache_case):
    (cache_case.store / "whisper-cache").write_bytes(b"occupied")
    assert transcribe(cache_case) == cache_case.segments


def test_generator_failure_writes_no_result_and_retry_succeeds(cache_case):
    original = cache_case.model.transcribe

    def broken(*args, **kwargs):
        def segments():
            yield SimpleNamespace(start=0, end=1, text="partial", words=None)
            raise RuntimeError("inference failed")
        return segments(), SimpleNamespace(language=None)

    cache_case.model.transcribe = broken
    with pytest.raises(RuntimeError, match="inference failed"):
        transcribe(cache_case)
    assert cache_files(cache_case) == []
    cache_case.model.transcribe = original
    assert transcribe(cache_case) == cache_case.segments


@pytest.mark.parametrize("target", ["media", "model"])
def test_changes_during_inference_do_not_publish_success(cache_case, target):
    original = cache_case.model.transcribe

    def changing(*args, **kwargs):
        path = cache_case.audio if target == "media" else cache_case.directory / "model.bin"
        path.write_bytes(b"changed during transcription")
        return original(*args, **kwargs)

    cache_case.model.transcribe = changing
    with pytest.raises(RuntimeError, match="发生变化"):
        transcribe(cache_case)
    assert cache_files(cache_case) == []


@pytest.mark.parametrize("fail", [False, True])
def test_concurrent_threads_share_one_execution_and_exception(cache_case, monkeypatch, fail):
    started = threading.Event()
    release = threading.Event()
    joined = threading.Barrier(5)
    original_future = whisper.Future
    original = cache_case.model.transcribe

    class ObservedFuture(original_future):
        def result(self, timeout=None):
            joined.wait(timeout=10)
            return super().result(timeout=10)

    monkeypatch.setattr(whisper, "Future", ObservedFuture)
    executions = []

    def controlled(*args, **kwargs):
        executions.append(1)
        started.set()
        assert release.wait(10)
        if fail:
            raise RuntimeError("shared failure")
        return original(*args, **kwargs)

    cache_case.model.transcribe = controlled
    with ThreadPoolExecutor(max_workers=5) as pool:
        owner = pool.submit(transcribe, cache_case)
        assert started.wait(10)
        followers = [pool.submit(transcribe, cache_case) for _ in range(4)]
        try:
            joined.wait(timeout=10)
        finally:
            release.set()
        if fail:
            for future in [owner, *followers]:
                with pytest.raises(RuntimeError, match="shared failure"):
                    future.result(timeout=10)
        else:
            results = [future.result(timeout=10) for future in [owner, *followers]]
            assert all(result == cache_case.segments for result in results)
            results[0][0]["text"] = "edited"
            assert all(result == cache_case.segments for result in results[1:])
    assert len(executions) == 1
    if fail:
        assert cache_files(cache_case) == []
        cache_case.model.transcribe = original
        assert transcribe(cache_case) == cache_case.segments


def test_external_hit_never_spawns_runtime(cache_case, monkeypatch):
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert json.loads(kwargs["input"])["action"] == "transcribe"
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "protocol": 1, "ok": True, "result": cache_case.segments}))

    monkeypatch.setattr(subprocess, "run", run)
    assert transcribe(cache_case) == cache_case.segments
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("cache hit spawned runtime"))
    assert transcribe(cache_case) == cache_case.segments
    assert len(calls) == 1
    assert cache_case.loads == 0


def test_real_external_worker_roundtrip_then_zero_spawn_hit(cache_case, monkeypatch, tmp_path):
    package = tmp_path / "dependencies/faster_whisper"
    package.mkdir(parents=True)
    marker = tmp_path / "model-loads.txt"
    (package / "__init__.py").write_text(
        "from pathlib import Path\n"
        "from types import SimpleNamespace\n"
        "class WhisperModel:\n"
        "    def __init__(self, path, **kwargs):\n"
        "        assert kwargs['local_files_only'] is True\n"
        f"        with Path({str(marker)!r}).open('a') as stream: stream.write('load\\n')\n"
        "    def transcribe(self, path, **kwargs):\n"
        f"        segments = {cache_case.segments!r}\n"
        "        return iter([SimpleNamespace(**segment, words=None) for segment in segments]), SimpleNamespace(language=None)\n",
        encoding="utf-8")
    (package / "vad.py").write_text("def get_vad_model(): return None\n", encoding="utf-8")
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)
    executions = []

    def run(command, **kwargs):
        executions.append(command)
        injected = list(command)
        injected[3] = ("import sys,socket; "
                       f"sys.path.insert(0, {str(package.parent)!r}); "
                       "socket.socket.connect=lambda *args: (_ for _ in ()).throw(RuntimeError('network blocked')); "
                       + command[3])
        kwargs["timeout"] = 30
        return cache_case.real_run(injected, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert transcribe(cache_case) == cache_case.segments
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("cache hit spawned"))
    assert transcribe(cache_case) == cache_case.segments
    assert len(executions) == 1
    assert marker.read_text() == "load\n"
    assert len(cache_files(cache_case)) == 1


def test_external_failure_then_retry(cache_case, monkeypatch):
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)

    def failed(*args):
        raise RuntimeError("external failed")

    monkeypatch.setattr(whisper, "_external_request", failed)
    with pytest.raises(RuntimeError, match="external failed"):
        transcribe(cache_case)
    assert cache_files(cache_case) == []
    monkeypatch.setattr(whisper, "_external_request", lambda *args: copy.deepcopy(cache_case.segments))
    assert transcribe(cache_case) == cache_case.segments
    assert len(cache_files(cache_case)) == 1


def test_external_default_hub_cache_without_parent_dependency(cache_case, monkeypatch):
    monkeypatch.delenv("BCH_WHISPER_MODEL_DIR")
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", None)
    repository = Path(whisper.MODEL_DIR) / "models--Systran--faster-whisper-base"
    (repository / "refs").mkdir(parents=True)
    (repository / "refs/main").write_text("abcd1234", encoding="utf-8")
    snapshot = repository / "snapshots/abcd1234"
    snapshot.mkdir(parents=True)
    for path in cache_case.directory.iterdir():
        (snapshot / path.name).write_bytes(path.read_bytes())
    calls = []

    def request(*args):
        calls.append(args)
        return copy.deepcopy(cache_case.segments)

    monkeypatch.setattr(whisper, "_external_request", request)
    assert transcribe(cache_case) == transcribe(cache_case) == cache_case.segments
    assert len(calls) == 1
    (snapshot / "model.bin").write_bytes(b"updated")
    transcribe(cache_case)
    assert len(calls) == 2


def test_missing_model_cannot_use_previous_cache(cache_case):
    transcribe(cache_case)
    (cache_case.directory / "model.bin").unlink()
    with pytest.raises(RuntimeError, match="不完整"):
        transcribe(cache_case)


def test_worker_failure_does_not_leave_success_record(cache_case, monkeypatch, capsys):
    cache_case.model.transcribe = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("failed"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "action": "transcribe", "audio_path": str(cache_case.audio)})))
    whisper._worker_main()
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert cache_files(cache_case) == []
