import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

SRC = Path(__file__).resolve().parents[2] / "legacy/app/src"
sys.path.insert(0, str(SRC))
import bch_whisper as whisper


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    monkeypatch.delenv("BCH_WHISPER_PYTHON", raising=False)
    monkeypatch.delenv("BCH_WHISPER_MODEL_DIR", raising=False)
    monkeypatch.setattr(whisper, "MODEL_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(whisper, "_model", None)
    monkeypatch.setattr(whisper, "_model_size_loaded", None)


@pytest.fixture
def local_model(monkeypatch, tmp_path):
    directory = tmp_path / "本地 模型"
    directory.mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
        (directory / name).write_text("fixture", encoding="utf-8")
    state = SimpleNamespace(loads=[], resolutions=[], vad_calls=0, transcriptions=[])

    def transcribe(*args, **kwargs):
        state.transcriptions.append(kwargs)
        return (iter([SimpleNamespace(start=0.125, end=1.75, text="中文字幕", words=[
            SimpleNamespace(start=0.125, end=1.75, word="中文字幕")])]),
            SimpleNamespace(language="zh", language_probability=0.99))

    model = SimpleNamespace(transcribe=transcribe)

    def load(*args, **kwargs):
        state.loads.append((args, kwargs))
        return model

    def resolve(*args, **kwargs):
        state.resolutions.append((args, kwargs))
        assert kwargs["local_files_only"] is True
        return str(directory)

    def vad():
        state.vad_calls += 1

    package = ModuleType("faster_whisper")
    package.WhisperModel = load
    utilities = ModuleType("faster_whisper.utils")
    utilities.download_model = resolve
    vad_module = ModuleType("faster_whisper.vad")
    vad_module.get_vad_model = vad
    monkeypatch.setitem(sys.modules, "faster_whisper", package)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", utilities)
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad_module)
    return directory, state, model


def test_available_requires_importable_dependencies(monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    assert whisper.available() is False
    assert "BCH_WHISPER_PYTHON" in whisper.local_capability()["error"]


def test_cache_resolution_and_model_loading_are_offline(local_model):
    directory, state, model = local_model
    result = whisper.local_capability()
    assert result["available"] is True
    assert result["model_path"] == str(directory.resolve())
    assert result["check"] == "model_and_vad_loaded"
    assert state.loads == [((str(directory.resolve()),), {
        "device": "cpu", "compute_type": "int8", "local_files_only": True})]
    assert state.resolutions[0][1]["cache_dir"] == whisper.MODEL_DIR
    assert state.vad_calls == 1
    assert whisper._load_model() is model
    assert len(state.loads) == 1


def test_missing_cache_fails_before_loading(local_model, monkeypatch):
    def unavailable(*args, **kwargs):
        assert kwargs["local_files_only"] is True
        raise FileNotFoundError("missing")

    monkeypatch.setattr(sys.modules["faster_whisper.utils"], "download_model", unavailable)
    assert whisper.available() is False
    assert not local_model[1].loads


@pytest.mark.parametrize("filename", ["model.bin", "config.json", "tokenizer.json", "vocabulary.txt"])
@pytest.mark.parametrize("empty", [False, True])
def test_incomplete_model_never_loads_or_downloads(local_model, filename, empty):
    directory, state, _ = local_model
    target = directory / filename
    if empty:
        target.write_bytes(b"")
    else:
        target.unlink()
    assert whisper.available() is False
    assert not state.loads


def test_explicit_directory_bypasses_hub_resolution(local_model, monkeypatch):
    directory, state, _ = local_model
    monkeypatch.setenv("BCH_WHISPER_MODEL_DIR", str(directory))
    assert whisper.available()
    assert state.resolutions == []


def test_relative_model_directory_rejected(local_model, monkeypatch):
    monkeypatch.setenv("BCH_WHISPER_MODEL_DIR", "relative/model")
    assert whisper.available() is False


@pytest.mark.parametrize("target", ["model", "vad"])
def test_native_or_vad_load_failure_is_unavailable(local_model, monkeypatch, target):
    def broken(*args, **kwargs):
        raise OSError("native dependency failed")

    if target == "model":
        monkeypatch.setattr(sys.modules["faster_whisper"], "WhisperModel", broken)
    else:
        monkeypatch.setattr(sys.modules["faster_whisper.vad"], "get_vad_model", broken)
    assert whisper.available() is False
    assert whisper._model is None


def test_model_change_invalidates_loaded_cache(local_model):
    directory, state, _ = local_model
    assert whisper.available()
    (directory / "model.bin").write_bytes(b"updated weights")
    assert whisper.available()
    assert len(state.loads) == 2
    (directory / "tokenizer.json").unlink()
    assert whisper.available() is False


def test_local_transcription_preserves_segment_contract(local_model, tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    assert whisper.transcribe_audio(audio, log=lambda message: None) == [
        {"start": 0.125, "end": 1.75, "text": "中文字幕"}]
    assert local_model[1].transcriptions[0]["word_timestamps"] is True


@pytest.mark.parametrize("path", ["python", "python.exe", "missing/python.exe"])
def test_external_runtime_requires_absolute_existing_file(monkeypatch, path):
    monkeypatch.setenv("BCH_WHISPER_PYTHON", path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected execution"))
    assert whisper.available() is False


def test_no_config_never_launches_path_python(local_model, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected execution"))
    assert whisper.available()


def test_external_probe_uses_explicit_runtime_and_isolated_protocol(monkeypatch):
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)

    def run(command, **kwargs):
        assert command[0] == str(Path(sys.executable).resolve())
        assert command[1:3] == ["-I", "-c"]
        assert "BCH_WHISPER_PYTHON" not in kwargs["env"]
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        assert kwargs["env"]["TRANSFORMERS_OFFLINE"] == "1"
        assert kwargs["timeout"] == 120
        assert not kwargs.get("shell", False)
        assert json.loads(kwargs["input"])["model_size"] == "small"
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "protocol": 1, "ok": True, "result": {"available": True}}))

    monkeypatch.setattr(subprocess, "run", run)
    assert whisper.available("small")


@pytest.mark.parametrize("stdout,returncode", [
    ("not json", 0), ("[]", 0), ('{"ok":true}', 0),
    ('{"protocol":1,"ok":true,"result":{"available":"yes"}}', 0),
    ("", 1), ('{"protocol":1,"ok":false,"error":"failed"}', 0),
])
def test_external_probe_rejects_failed_or_malformed_response(monkeypatch, stdout, returncode):
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=returncode, stdout=stdout, stderr="private diagnostic"))
    result = whisper.local_capability()
    assert result["available"] is False
    assert "private diagnostic" not in result["error"]


def test_external_timeout_fails_with_actionable_error(monkeypatch):
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    assert "超时" in whisper.local_capability()["error"]


def test_external_transcription_sends_absolute_audio(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Path("中文.wav").write_bytes(b"audio")
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)

    def request(runtime, payload):
        assert payload == {"action": "transcribe", "audio_path": str(tmp_path / "中文.wav"),
                           "lang": "zh", "model_size": "base"}
        return [{"start": 0.0, "end": 1.0, "text": "中文"}]

    monkeypatch.setattr(whisper, "_external_request", request)
    assert whisper.transcribe_audio("中文.wav", log=lambda message: None)[0]["text"] == "中文"


def test_missing_audio_does_not_launch_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(whisper, "_external_request", lambda *args: pytest.fail("unexpected execution"))
    with pytest.raises(RuntimeError, match="音频文件不存在"):
        whisper.transcribe_audio(tmp_path / "missing.wav")


def test_check_script_exit_status(monkeypatch, capsys):
    script = SRC.parents[2] / "scripts/verify_local_whisper_runtime.py"
    spec = importlib.util.spec_from_file_location("verify_local_whisper_runtime", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "argv", [str(script)])
    monkeypatch.setattr(whisper, "local_capability", lambda size: {"available": False})
    assert module.main() == 1
    assert json.loads(capsys.readouterr().out) == {"available": False}


@pytest.mark.parametrize("segments", [None, [], [{}], [{"text": "中文", "start": 0, "end": float("nan")}],
                                     [{"text": "中文", "start": 2, "end": 1}]])
def test_external_transcription_validates_segments(monkeypatch, tmp_path, segments):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    monkeypatch.setenv("BCH_WHISPER_PYTHON", sys.executable)
    monkeypatch.setattr(whisper, "_external_request", lambda *args: segments)
    with pytest.raises(RuntimeError, match="无效字幕"):
        whisper.transcribe_audio(audio, log=lambda message: None)


def test_worker_serializes_unicode_transcription(local_model, monkeypatch, tmp_path, capsys):
    audio = tmp_path / "中文.wav"
    audio.write_bytes(b"audio")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "action": "transcribe", "audio_path": str(audio)})))
    whisper._worker_main()
    response = json.loads(capsys.readouterr().out)
    assert response["protocol"] == 1
    assert response["ok"] is True
    assert response["result"][0]["text"] == "中文字幕"


def test_worker_reports_loading_failure(local_model, monkeypatch, capsys):
    (local_model[0] / "tokenizer.json").unlink()
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"action":"probe"}'))
    whisper._worker_main()
    response = json.loads(capsys.readouterr().out)
    assert response["result"]["available"] is False


def test_srt_output_unchanged(tmp_path):
    output = tmp_path / "字幕.srt"
    whisper.segs_to_srt([{"start": 0.125, "end": 1.75, "text": "中文"}], output)
    assert "00:00:00,125 --> 00:00:01,750\n中文" in output.read_text(encoding="utf-8")


@pytest.mark.parametrize("requested", ["tiny", "base", "small"])
def test_explicit_model_directory_does_not_claim_requested_size(local_model, monkeypatch, requested):
    monkeypatch.setenv("BCH_WHISPER_MODEL_DIR", str(local_model[0]))
    result = whisper.local_capability(requested)
    assert result["available"] is True
    assert result["model_size"] is None
    assert result["requested_model_size"] == requested
    assert result["model_path"] == str(local_model[0].resolve())
    assert result["model_source"] == "explicit_directory"
    assert "不生效" in result["model_description"]


def test_cache_capability_reports_selected_model(local_model):
    result = whisper.local_capability("small")
    assert result["model_size"] == "small"
    assert result["model_source"] == "local_cache"


@pytest.mark.parametrize("ending", ["。", "！", "？", "；", "……", "！”"])
def test_words_split_chinese_sentence_endings_preserving_text_and_times(ending):
    words = [{"start": 0.123456, "end": 1.234567, "word": " 你好" + ending},
             {"start": 1.456789, "end": 2.345678, "word": "世界。 "}]
    result = whisper.segments_from_words(words)
    assert result == [{"start": word["start"], "end": word["end"], "text": word["word"]}
                      for word in words]
    assert "".join(cue["text"] for cue in result) == "".join(word["word"] for word in words)


def test_standalone_punctuation_and_closing_quote_stay_with_sentence():
    words = [{"start": index, "end": index + 0.5, "word": text}
             for index, text in enumerate(["他说", "。", "”", "下一句。"])]
    assert whisper.segments_from_words(words) == [
        {"start": 0, "end": 2.5, "text": "他说。”"},
        {"start": 3, "end": 3.5, "text": "下一句。"}]


def test_thirty_second_segment_splits_at_word_boundaries():
    words = [{"start": index, "end": index + 1, "word": "读书"} for index in range(30)]
    result = whisper.segments_from_words(words)
    assert len(result) == 5
    assert all(cue["end"] - cue["start"] <= 6 for cue in result)
    assert result[0]["start"] == 0
    assert result[-1]["end"] == 30
    assert "".join(cue["text"] for cue in result) == "读书" * 30


def test_character_limit_preserves_english_spaces_and_decimal():
    words = [{"start": index * 0.1, "end": (index + 1) * 0.1, "word": text}
             for index, text in enumerate([" Price", " 3.14", " yuan", " 今天", "读书"])]
    result = whisper.segments_from_words(words, max_chars=12)
    assert len(result) == 2
    assert "".join(cue["text"] for cue in result) == " Price 3.14 yuan 今天读书"
    assert result[0]["text"] == " Price 3.14"


def test_single_long_word_keeps_original_timing():
    assert whisper.segments_from_words([{"start": 0.1, "end": 30.2, "word": "完整词"}]) == [
        {"start": 0.1, "end": 30.2, "text": "完整词"}]


def test_empty_words_produce_no_cues():
    assert whisper.segments_from_words([]) == []


@pytest.mark.parametrize("word", [
    {"start": float("nan"), "end": 1, "word": "字"},
    {"start": 0, "end": float("inf"), "word": "字"},
    {"start": -1, "end": 1, "word": "字"},
    {"start": 2, "end": 1, "word": "字"},
    {"start": 0, "end": 1, "word": None},
])
def test_invalid_words_are_rejected(word):
    with pytest.raises(ValueError):
        whisper.segments_from_words([word])


def test_unordered_words_are_rejected():
    with pytest.raises(ValueError):
        whisper.segments_from_words([{"start": 2, "end": 3, "word": "先"},
                                     {"start": 1, "end": 2, "word": "后"}])


@pytest.mark.parametrize("kwargs", [{"max_duration": 0}, {"max_duration": float("nan")},
                                    {"max_chars": 0}, {"max_chars": 1.5}])
def test_invalid_cue_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        whisper.segments_from_words([], **kwargs)


def test_transcription_splits_words_and_keeps_missing_word_fallback(local_model, tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    local_model[2].transcribe = lambda *args, **kwargs: (
        iter([SimpleNamespace(start=0, end=30, text="第一句。第二句！", words=[
            SimpleNamespace(start=0.12345, end=2.34567, word="第一句。"),
            SimpleNamespace(start=3.45678, end=5.67891, word="第二句！")]),
              SimpleNamespace(start=31.12345, end=32.23456, text=" 原文 ", words=None)]),
        SimpleNamespace(language="zh", language_probability=1))
    messages = []
    assert whisper.transcribe_audio(audio, log=messages.append) == [
        {"start": 0.12345, "end": 2.34567, "text": "第一句。"},
        {"start": 3.45678, "end": 5.67891, "text": "第二句！"},
        {"start": 31.12345, "end": 32.23456, "text": " 原文 "}]
    assert any("缺少词级时间戳" in message for message in messages)


@pytest.mark.parametrize("numeric_type", ["float64", "float32", "int64"])
def test_numpy_word_timestamps_become_json_safe_floats(numeric_type):
    import numpy

    scalar = getattr(numpy, numeric_type)
    words = [SimpleNamespace(start=scalar(0), end=scalar(1), word="第一句。"),
             SimpleNamespace(start=scalar(1), end=scalar(2), word="第二句。")]
    result = whisper.segments_from_words(words)
    assert result == [{"start": 0.0, "end": 1.0, "text": "第一句。"},
                      {"start": 1.0, "end": 2.0, "text": "第二句。"}]
    assert all(type(cue[key]) is float for cue in result for key in ("start", "end"))
    assert json.loads(json.dumps(result)) == result


def test_zero_duration_punctuation_preserves_sentence_and_time():
    import numpy

    words = [SimpleNamespace(start=numpy.float64(0.12345), end=numpy.float64(1.23456), word="原文"),
             SimpleNamespace(start=numpy.float64(1.23456), end=numpy.float64(1.23456), word="。")]
    assert whisper.segments_from_words(words) == [
        {"start": 0.12345, "end": 1.23456, "text": "原文。"}]


@pytest.mark.parametrize("bad", [True, False, "1.0", None])
def test_non_numeric_word_timestamps_are_rejected(bad):
    with pytest.raises(ValueError, match="实数"):
        whisper.segments_from_words([{"start": bad, "end": 2, "word": "原文"}])


def test_worker_retains_word_validation_diagnostic(local_model, monkeypatch, tmp_path, capsys):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    local_model[2].transcribe = lambda *args, **kwargs: (
        iter([SimpleNamespace(words=[SimpleNamespace(start=2, end=1, word="原文")])]),
        SimpleNamespace(language="zh", language_probability=1))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "action": "transcribe", "audio_path": str(audio)})))
    whisper._worker_main()
    response = json.loads(capsys.readouterr().out)
    assert response["ok"] is False
    assert "Whisper 词级字幕切分失败" in response["error"]
    assert "时间戳" in response["error"]
