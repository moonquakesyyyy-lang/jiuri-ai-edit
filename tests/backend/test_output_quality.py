from __future__ import annotations

import hashlib
import json
import os
import subprocess
from unittest.mock import Mock

import pytest

from jiuri.engine import output_quality as quality
from jiuri.engine.ffmpeg import EngineError, FFmpegRunner, MediaInfo, find_tools


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    ffmpeg, ffprobe = find_tools()
    assert ffmpeg and ffprobe, "验收需要已有 ffmpeg/ffprobe"
    root = tmp_path_factory.mktemp("成片 质量")
    result = {}
    for name in ("tone", "silent", "noaudio"):
        target = root / f"{name} 成片.mp4"
        args = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12"]
        if name != "noaudio":
            audio = "sine=frequency=440:sample_rate=48000" if name == "tone" else "anullsrc=r=48000:cl=mono"
            args += ["-f", "lavfi", "-i", audio]
        args += ["-t", "1.2", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
        if name != "noaudio":
            args += ["-c:a", "aac"]
        args.append(str(target))
        subprocess.run(args, check=True, capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result[name] = target
    return result


@pytest.fixture
def source(tmp_path):
    target = tmp_path / "secret 成片.mp4"
    target.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64)
    return target


@pytest.fixture
def runner():
    mock = Mock(spec=FFmpegRunner)
    mock.probe.return_value = MediaInfo(
        path="private", exists=True, readable=True, duration=1.2,
        width=160, height=90, has_video=True, has_audio=True, video_codec="h264",
    )
    mock.capture.side_effect = lambda args, **kwargs: (
        '{"input_i":"-21.5","input_tp":"-18.1"}' if "loudnorm=print_format=json" in args else "")
    return mock


def test_real_tone_contract_and_read_only(clips):
    source = clips["tone"]
    before = source.read_bytes()
    metadata = source.stat()
    logs = []
    report = quality.inspect_output(source, FFmpegRunner(log=logs.append))
    assert set(report) == {"sha256", "size_bytes", "duration", "width", "height", "video_codec",
                           "audio_present", "decode", "audio", "warnings", "scope", "limits", "intervals"}
    assert report["sha256"] == hashlib.sha256(before).hexdigest()
    assert report["size_bytes"] == len(before)
    assert 1.0 <= report["duration"] <= 1.5
    assert (report["width"], report["height"], report["video_codec"]) == (160, 90, "h264")
    assert report["audio_present"] is True
    assert report["decode"] == {"ok": True, "code": "OK", "message": "全部音视频流已完成解码",
                                 "timed_out": False, "timeout_seconds": 120.0}
    assert -30 < report["audio"]["integrated_lufs"] < -15
    assert -25 < report["audio"]["true_peak_dbfs"] < -10
    assert report["scope"] == "technical_only"
    assert report["warnings"] == []
    assert report["limits"] == {
        "max_size_bytes": 1073741824, "max_duration_seconds": 600.0,
        "hash_timeout_seconds": 30.0, "probe_timeout_seconds": 30.0,
        "decode_timeout_seconds": 120.0, "audio_timeout_seconds": 120.0,
        "interval_timeout_seconds": 60.0, "total_budget_seconds": 330.0,
        "finalize_reserve_seconds": 5.0, "interval_parse_log_max_bytes": 1048576,
    }
    assert source.read_bytes() == before
    assert quality._signature(source.stat()) == quality._signature(metadata)
    assert logs == []
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("name", ["silent", "noaudio"])
def test_real_silent_and_no_audio(clips, name):
    report = quality.inspect_output(clips[name])
    assert report["decode"]["ok"] is True
    assert report["audio_present"] is (name == "silent")
    assert report["audio"] == ({"integrated_lufs": None, "true_peak_dbfs": None}
                                if name == "silent" else None)
    assert report["warnings"]
    json.dumps(report, allow_nan=False)


def test_real_corrupt_container(source):
    report = quality.inspect_output(source)
    assert report["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert report["decode"]["code"] == "E_OUTPUT_PROBE_FAILED"
    assert report["decode"]["ok"] is False
    assert report["warnings"]
    assert "secret" not in json.dumps(report)


@pytest.mark.parametrize("content", [b"broken", b"", b"#EXTM3U\nhttp://example.invalid/x.ts",
                                    b"ffconcat version 1.0\nfile 'https://example.invalid'", b"<MPD/>"])
def test_bad_files_and_manifests_never_reach_tools(source, runner, content):
    source.write_bytes(content)
    report = quality.inspect_output(source, runner)
    assert report["decode"]["code"] == "E_OUTPUT_CONTAINER_UNSUPPORTED"
    assert report["sha256"] == hashlib.sha256(content).hexdigest()
    runner.probe.assert_not_called()
    runner.capture.assert_not_called()


def test_commands_full_decode_and_first_audio(source, runner):
    report = quality.inspect_output(source, runner)
    runner.probe.assert_called_once_with(source)
    calls = runner.capture.call_args_list
    assert len(calls) == 3
    decode = calls[0].args[0]
    assert isinstance(decode, list)
    assert "-t" not in decode and "-frames:v" not in decode
    assert decode[decode.index("-i") + 1] == str(source)
    assert "0:v" in decode and "0:a?" in decode and "-xerror" in decode
    assert decode[decode.index("-protocol_whitelist") + 1] == "file,pipe"
    assert decode[-3:] == ["-f", "null", "-"]
    assert calls[0].kwargs["timeout"] == 120
    assert calls[1].kwargs["timeout"] == 120
    assert "0:a:0" in calls[1].args[0]
    assert report["audio"] == {"integrated_lufs": -21.5, "true_peak_dbfs": -18.1}


@pytest.mark.parametrize("error,code", [
    (EngineError("E_FFMPEG_FAILED", "secret", "private path"), "E_OUTPUT_DECODE_FAILED"),
    (EngineError("E_TIMEOUT", "secret"), "E_OUTPUT_DECODE_TIMEOUT"),
    (subprocess.TimeoutExpired(["secret"], 120, stderr=b"secret"), "E_OUTPUT_DECODE_TIMEOUT"),
    (OSError("secret"), "E_OUTPUT_DECODE_FAILED"),
])
def test_decode_failure_and_timeout_are_reports(source, runner, error, code):
    runner.capture.side_effect = error
    report = quality.inspect_output(source, runner)
    assert report["decode"]["code"] == code
    assert report["decode"]["ok"] is False
    assert report["decode"]["timed_out"] is code.endswith("TIMEOUT")
    assert report["audio"] is None
    assert "secret" not in json.dumps(report)
    assert runner.capture.call_count == 1


@pytest.mark.parametrize("error", ["ffprobe 超时", "timeout secret"])
def test_probe_timeout_returned_by_runner(source, runner, error):
    runner.probe.return_value = MediaInfo(path="secret", error=error)
    report = quality.inspect_output(source, runner)
    assert report["decode"]["code"] == "E_OUTPUT_PROBE_TIMEOUT"
    assert report["decode"]["timed_out"] is True
    runner.capture.assert_not_called()


def test_probe_timeout_exception(source, runner):
    runner.probe.side_effect = subprocess.TimeoutExpired(["secret"], 30)
    report = quality.inspect_output(source, runner)
    assert report["decode"]["code"] == "E_OUTPUT_PROBE_TIMEOUT"
    assert "secret" not in json.dumps(report)


@pytest.mark.parametrize("value", ["-inf", "inf", "NaN", "unknown", None, True])
def test_non_numeric_audio_is_null(source, runner, value):
    runner.capture.side_effect = lambda args, **kwargs: (
        json.dumps({"input_i": value, "input_tp": value}) if "loudnorm=print_format=json" in args else "")
    report = quality.inspect_output(source, runner)
    assert report["audio"] == {"integrated_lufs": None, "true_peak_dbfs": None}
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("result", ["private invalid JSON", subprocess.TimeoutExpired(["secret"], 120)])
def test_audio_failure_preserves_decode_result(source, runner, result):
    def capture(args, **kwargs):
        if "loudnorm=print_format=json" in args:
            if isinstance(result, Exception):
                raise result
            return result
        return ""
    runner.capture.side_effect = capture
    report = quality.inspect_output(source, runner)
    assert report["decode"]["ok"] is True
    assert report["audio"] is None
    assert report["warnings"]
    assert "secret" not in json.dumps(report) and "private" not in json.dumps(report)


@pytest.mark.parametrize("stage", ["probe", "decode", "audio"])
def test_change_invalidates_report(source, runner, stage):
    def change(*args, **kwargs):
        source.write_bytes(source.read_bytes() + b"changed")
        return runner.probe.return_value if stage == "probe" else ""
    if stage == "probe":
        runner.probe.side_effect = change
    else:
        def capture(*args, **kwargs):
            if stage == "decode" or "-af" in args[0]:
                return change()
            return ""
        runner.capture.side_effect = capture
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(source, runner)
    assert caught.value.code == "E_OUTPUT_CHANGED"


def test_same_size_timestamp_change(source, runner):
    def mutate(*args, **kwargs):
        initial = source.stat()
        source.write_bytes(source.read_bytes()[:-1] + b"X")
        os.utime(source, ns=(initial.st_atime_ns, initial.st_mtime_ns + 1_000_000))
        return runner.probe.return_value
    runner.probe.side_effect = mutate
    with pytest.raises(EngineError, match="文件发生变化"):
        quality.inspect_output(source, runner)


def test_change_during_hash(source, runner, monkeypatch):
    original = quality.hashlib.sha256

    class ChangingHash:
        def __init__(self):
            self.digest = original()

        def update(self, chunk):
            self.digest.update(chunk)
            source.write_bytes(source.read_bytes() + b"changed")

        def hexdigest(self):
            return self.digest.hexdigest()

    monkeypatch.setattr(quality.hashlib, "sha256", ChangingHash)
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(source, runner)
    assert caught.value.code == "E_OUTPUT_CHANGED"
    runner.probe.assert_not_called()


@pytest.mark.parametrize("action", ["delete", "replace"])
def test_file_identity_change_invalidates_report(source, runner, action):
    original = source.read_bytes()
    metadata = source.stat()
    observed = []

    def change(*args, **kwargs):
        try:
            if action == "delete":
                source.unlink()
            else:
                replacement = source.with_suffix(".replacement")
                replacement.write_bytes(b"X" * len(original))
                os.utime(replacement, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
                replacement.replace(source)
        except PermissionError:
            observed.append("blocked")
            raise
        observed.append("changed")
        raise subprocess.TimeoutExpired(["secret"], 120)

    runner.capture.side_effect = change
    try:
        report = quality.inspect_output(source, runner)
    except EngineError as exc:
        assert observed == ["changed"]
        assert exc.code == "E_OUTPUT_CHANGED"
    else:
        assert observed == ["blocked"]
        assert report["decode"]["ok"] is False
        assert report["decode"]["code"] == "E_OUTPUT_DECODE_FAILED"
        assert source.read_bytes() == original
        assert quality._signature(source.stat()) == quality._signature(metadata)
        assert report["sha256"] == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize("action", ["delete", "replace"])
def test_simulated_identity_change_invalidates_report(source, runner, action, monkeypatch):
    def change(*args, **kwargs):
        metadata = source.stat()
        if action == "delete":
            monkeypatch.setattr(type(source), "stat", Mock(side_effect=FileNotFoundError))
        else:
            replacement = Mock(st_dev=metadata.st_dev, st_ino=metadata.st_ino + 1,
                               st_size=metadata.st_size, st_mtime_ns=metadata.st_mtime_ns,
                               st_ctime_ns=metadata.st_ctime_ns)
            monkeypatch.setattr(type(source), "stat", Mock(return_value=replacement))
        raise subprocess.TimeoutExpired(["secret"], 120)

    runner.capture.side_effect = change
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(source, runner)
    assert caught.value.code == "E_OUTPUT_CHANGED"


def test_content_change_with_restored_mtime_invalidates_hash(source, runner):
    original = source.read_bytes()
    metadata = source.stat()

    def change(*args, **kwargs):
        source.write_bytes(original[:-1] + b"X")
        os.utime(source, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        return runner.probe.return_value

    runner.probe.side_effect = change
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(source, runner)
    assert caught.value.code == "E_OUTPUT_CHANGED"
    assert source.stat().st_size == metadata.st_size
    assert source.stat().st_mtime_ns == metadata.st_mtime_ns


def test_capture_timeout_reaches_subprocess(source, runner, monkeypatch):
    actual = FFmpegRunner(ffmpeg="ffmpeg", ffprobe="ffprobe")
    monkeypatch.setattr(actual, "probe", runner.probe)
    invoked = []

    def timeout(command, **kwargs):
        invoked.append((command, kwargs))
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    report = quality.inspect_output(source, actual)
    assert report["decode"]["code"] == "E_OUTPUT_DECODE_TIMEOUT"
    assert len(invoked) == 1
    assert isinstance(invoked[0][0], list)
    assert invoked[0][1]["timeout"] == 120
    assert invoked[0][1].get("shell", False) is False


def test_exact_duration_limit_is_admitted(source, runner):
    runner.probe.return_value.duration = 600.0
    assert quality.inspect_output(source, runner)["decode"]["ok"] is True


@pytest.mark.parametrize("duration,code", [
    (600.1, "E_OUTPUT_DURATION_LIMIT"), (0, "E_OUTPUT_DURATION_INVALID"),
    (float("inf"), "E_OUTPUT_DURATION_INVALID"), (float("nan"), "E_OUTPUT_DURATION_INVALID"),
])
def test_duration_admission(source, runner, duration, code):
    runner.probe.return_value.duration = duration
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(source, runner)
    assert caught.value.code == code
    runner.capture.assert_not_called()


def test_size_admission(source, runner, monkeypatch):
    monkeypatch.setattr(quality, "MAX_SIZE_BYTES", 8)
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(source, runner)
    assert caught.value.code == "E_OUTPUT_SIZE_LIMIT"
    runner.probe.assert_not_called()


def test_hash_timeout(source, runner, monkeypatch):
    clock = iter([0, 31])
    monkeypatch.setattr(quality.time, "monotonic", lambda: next(clock))
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(source, runner)
    assert caught.value.code == "E_OUTPUT_HASH_TIMEOUT"
    runner.probe.assert_not_called()


@pytest.mark.parametrize("path", [None, "", "https://example.invalid/video.mp4", "\\\\server\\share\\a.mp4", "bad\x00path"])
def test_invalid_paths_raise_sanitized_engine_error(path, runner):
    with pytest.raises(EngineError) as caught:
        quality.inspect_output(path, runner)
    assert caught.value.code == "E_OUTPUT_PATH_INVALID"
    assert caught.value.detail == ""
    runner.probe.assert_not_called()


def test_missing_and_directory_paths(tmp_path, runner):
    for path in (tmp_path / "missing.mp4", tmp_path):
        with pytest.raises(EngineError) as caught:
            quality.inspect_output(path, runner)
        assert caught.value.code == "E_OUTPUT_PATH_INVALID"
