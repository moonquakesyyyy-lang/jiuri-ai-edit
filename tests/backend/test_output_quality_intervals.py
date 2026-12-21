from __future__ import annotations

import hashlib
import json
import os
import subprocess
from unittest.mock import Mock

import pytest

from jiuri.engine import output_quality as quality
from jiuri.engine import output_quality_intervals as intervals
from jiuri.engine.ffmpeg import EngineError, FFmpegRunner, MediaInfo, find_tools


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    ffmpeg, ffprobe = find_tools()
    assert ffmpeg and ffprobe
    root = tmp_path_factory.mktemp("区间受控")
    result = {}
    for name in ("regions", "short", "normal", "noaudio", "black_silent"):
        path = root / f"{name}.mp4"
        args = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y", "-f", "lavfi",
                "-i", "color=c=white:s=160x90:r=20"]
        if name != "noaudio":
            args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
        if name in ("regions", "noaudio"):
            enable = "lt(t,1)+between(t,2,2.95)+gte(t,5)"
        elif name == "short":
            enable = "between(t,2,2.05)"
        elif name == "black_silent":
            enable = "1"
        else:
            enable = "0"
        args += ["-vf", f"drawbox=c=black:t=fill:enable='{enable}'"]
        if name != "noaudio":
            args += ["-af", f"volume=0:enable='{enable}'"]
        args += ["-t", "6", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
        if name != "noaudio":
            args += ["-c:a", "aac"]
        subprocess.run([*args, str(path)], check=True, capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result[name] = path
    return result


@pytest.mark.parametrize("name", ["regions", "short", "normal", "noaudio", "black_silent"])
def test_real_filters_and_hash_binding(clips, name):
    path = clips[name]
    original = path.read_bytes()
    report = quality.inspect_output(path)
    module = report["intervals"]
    assert module["version"] == 1
    assert module["source_sha256"] == report["sha256"] == hashlib.sha256(original).hexdigest()
    assert module["timeout_seconds"] == 60
    assert module["elapsed_ms"] >= 0
    assert module["max_intervals_per_kind"] == 200
    assert report["decode"]["ok"] is True
    assert path.read_bytes() == original
    for kind in ("black", "silence"):
        stage = module[kind]
        if name == "noaudio" and kind == "silence":
            assert stage["status"] == "not_applicable" and stage["code"] == "NO_AUDIO"
            assert stage["ranges"] is None
            continue
        assert stage["status"] == "completed", stage
        assert stage["code"] == "OK" and not stage["truncated"]
        expected = [(0, 1), (2, 3), (5, 6)] if name in ("regions", "noaudio") else (
            [(0, 6)] if name == "black_silent" else [])
        assert len(stage["ranges"]) == len(expected), stage
        for found, (start, end) in zip(stage["ranges"], expected):
            assert abs(found["start"] - start) <= .12
            assert abs(found["end"] - end) <= .12
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("log,kind", [
    ("black_start:0 black_end:9999 black_duration:9999", "black"),
    ("black_start:nan black_end:1 black_duration:1", "black"),
    ("black_start:0 black_end:inf black_duration:inf", "black"),
    ("black_start:-1 black_end:1 black_duration:2", "black"),
    ("black_start:2 black_end:1 black_duration:1", "black"),
    ("black_start:0 black_end:1 black_duration:2", "black"),
    ("black_start:0 black_end:1", "black"),
    ("black_start: black_end:1 black_duration:1", "black"),
    ("black_start:2 black_end:3 black_duration:1\nblack_start:1 black_end:2 black_duration:1", "black"),
    ("silence_end:1 | silence_duration:1", "silence"),
    ("silence_start:0", "silence"),
    ("silence_start:0\nsilence_start:1\nsilence_end:2 | silence_duration:2", "silence"),
    ("silence_start:0\nsilence_end:9999 | silence_duration:9999", "silence"),
    ("silence_start:0\nsilence_end:NaN | silence_duration:1", "silence"),
])
def test_malformed_intervals_are_failed_not_empty(log, kind):
    stage = intervals.parse_intervals(log, kind, 6)
    assert stage["status"] == "failed"
    assert stage["code"] == "PARSE_FAILED"
    assert stage["ranges"] is None


@pytest.mark.parametrize("end,valid", [(6.016, True), (6.25, True), (6.251, False)])
def test_media_end_tolerance_preserves_measurement(end, valid):
    stage = intervals.parse_intervals(f"silence_start:0\nsilence_end:{end} | silence_duration:{end}", "silence", 6)
    assert stage["status"] == ("completed" if valid else "failed")
    if valid:
        assert stage["ranges"] == [{"start": 0.0, "end": end}]


@pytest.mark.parametrize("kind", ["black", "silence"])
def test_all_events_validated_even_after_limit(kind):
    def line(index):
        if kind == "black":
            return f"black_start:{index} black_end:{index + .5} black_duration:0.5"
        return f"silence_start:{index}\nsilence_end:{index + .5} | silence_duration:0.5"
    log = "\n".join(line(index) for index in range(201))
    stage = intervals.parse_intervals(log, kind, 600)
    assert stage["status"] == "partial" and stage["code"] == "INTERVAL_LIMIT_EXCEEDED"
    assert stage["truncated"] and len(stage["ranges"]) == 200
    assert stage["ranges"][-1] == {"start": 199.0, "end": 199.5}
    failed = intervals.parse_intervals(log + f"\n{kind}_start:nan", kind, 600)
    assert failed["status"] == "failed" and failed["ranges"] is None


def test_log_parse_limit():
    result = intervals.parse_intervals("x" * (intervals.MAX_PARSE_LOG_BYTES + 1), "black", 6)
    assert result["code"] == "LOG_LIMIT_EXCEEDED" and result["ranges"] is None


def test_exactly_200_intervals_are_complete():
    log = "\n".join(f"black_start:{index} black_end:{index + .5} black_duration:0.5" for index in range(200))
    result = intervals.parse_intervals(log, "black", 600)
    assert result["status"] == "completed" and result["code"] == "OK"
    assert len(result["ranges"]) == 200 and result["truncated"] is False


def test_real_multiple_streams_use_first_video_and_audio(clips, tmp_path):
    ffmpeg, _ = find_tools()
    target = tmp_path / "多流.mp4"
    subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y",
                    "-i", str(clips["normal"]), "-i", str(clips["black_silent"]),
                    "-map", "0:v:0", "-map", "1:v:0", "-map", "0:a:0", "-map", "1:a:0",
                    "-c", "copy", str(target)], check=True, capture_output=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    report = quality.inspect_output(target)
    assert report["decode"]["ok"] is True
    for kind in ("black", "silence"):
        assert report["intervals"][kind]["status"] == "completed"
        assert report["intervals"][kind]["ranges"] == []


def test_noaudio_command_has_no_audio_filter_or_map():
    runner = Mock(spec=FFmpegRunner)
    runner.capture.return_value = ""
    report = intervals.inspect_intervals("file.mp4", runner, "sha", False, 60, 6)
    args = runner.capture.call_args.args[0]
    assert "-af" not in args and "0:a:0" not in args
    assert report["silence"]["status"] == "not_applicable"


@pytest.mark.parametrize("duration", [0, -1, float("nan"), float("inf"), None, True])
def test_invalid_duration_cannot_pass_empty_log(duration):
    assert intervals.parse_intervals("", "black", duration)["code"] == "PARSE_FAILED"


def test_parser_failures_are_independent():
    runner = Mock(spec=FFmpegRunner)
    runner.capture.return_value = "black_start:0 black_end:9999 black_duration:9999"
    report = intervals.inspect_intervals("private.mp4", runner, "sha", True, 60, 6)
    assert report["black"]["status"] == "failed"
    assert report["silence"]["status"] == "completed"
    assert report["silence"]["ranges"] == []


@pytest.mark.parametrize("error,status,code", [
    (EngineError("E_FFMPEG_FAILED", "secret"), "failed", "INTERVAL_FAILED"),
    (OSError("secret"), "failed", "INTERVAL_FAILED"),
    (subprocess.TimeoutExpired("secret", 60), "timeout", "INTERVAL_TIMEOUT"),
    (EngineError("E_TIMEOUT", "secret"), "timeout", "INTERVAL_TIMEOUT"),
])
@pytest.mark.parametrize("has_audio", [True, False])
def test_command_failure_discards_both_results(error, status, code, has_audio):
    runner = Mock(spec=FFmpegRunner)
    runner.capture.side_effect = error
    report = intervals.inspect_intervals("secret.mp4", runner, "sha", has_audio, 60, 6)
    for kind in ("black", "silence"):
        stage = report[kind]
        assert stage["ranges"] is None
        assert stage["status"] == ("not_applicable" if kind == "silence" and not has_audio else status)
        assert stage["code"] == ("NO_AUDIO" if kind == "silence" and not has_audio else code)
    assert "secret" not in json.dumps(report)


@pytest.fixture
def simulated(tmp_path):
    source = tmp_path / "media.mp4"
    source.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64)
    runner = Mock(spec=FFmpegRunner)
    runner.probe.return_value = MediaInfo(path=str(source), exists=True, readable=True, has_video=True,
                                        has_audio=True, duration=6, width=160, height=90, video_codec="h264")
    runner.capture.side_effect = lambda args, **kwargs: (
        '{"input_i":"-21","input_tp":"-18"}' if "loudnorm=print_format=json" in args else "")
    return source, runner


def test_command_first_streams_and_existing_decode(simulated):
    source, runner = simulated
    report = quality.inspect_output(source, runner)
    decode, loudness, filtered = runner.capture.call_args_list
    assert "0:v" in decode.args[0] and "0:a?" in decode.args[0]
    assert "loudnorm=print_format=json" in loudness.args[0]
    args = filtered.args[0]
    assert "0:v:0" in args and "0:a:0" in args
    assert args[args.index("-protocol_whitelist") + 1] == "file,pipe"
    assert "-t" not in args and "-frames:v" not in args and args[-3:] == ["-f", "null", "-"]
    assert filtered.kwargs["timeout"] == 60
    assert report["intervals"]["source_sha256"] == report["sha256"]


@pytest.mark.parametrize("elapsed,expected", [(250, 45), (295, 0)])
def test_budget_reserves_final_hash(simulated, monkeypatch, elapsed, expected):
    source, runner = simulated
    clock = [0.0]
    monkeypatch.setattr(quality.time, "monotonic", lambda: clock[0])
    original = runner.capture.side_effect

    def capture(args, **kwargs):
        if "loudnorm=print_format=json" in args:
            clock[0] = elapsed
        return original(args, **kwargs)

    runner.capture.side_effect = capture
    report = quality.inspect_output(source, runner)
    assert report["intervals"]["timeout_seconds"] == expected
    assert report["intervals"]["black"]["code"] == ("OK" if expected else "BUDGET_EXHAUSTED")
    assert runner.capture.call_count == (3 if expected else 2)


def test_decode_failure_skips_interval_pass(simulated):
    source, runner = simulated
    runner.capture.side_effect = EngineError("E_FFMPEG_FAILED", "private")
    report = quality.inspect_output(source, runner)
    assert report["intervals"]["black"]["status"] == "skipped"
    assert report["intervals"]["black"]["code"] == "DECODE_NOT_COMPLETED"
    assert report["intervals"]["black"]["ranges"] is None
    assert runner.capture.call_count == 1


def test_interval_failure_preserves_decode_audio(simulated):
    source, runner = simulated
    original = runner.capture.side_effect

    def capture(args, **kwargs):
        if "-vf" in args:
            raise subprocess.TimeoutExpired("private", 60)
        return original(args, **kwargs)

    runner.capture.side_effect = capture
    report = quality.inspect_output(source, runner)
    assert report["decode"]["ok"] and report["audio"]["integrated_lufs"] == -21
    assert report["intervals"]["black"]["status"] == "timeout"


@pytest.mark.parametrize("same_stat", [True, False])
def test_interval_file_change_invalidates_whole_report(simulated, same_stat):
    source, runner = simulated
    original = runner.capture.side_effect

    def capture(args, **kwargs):
        if "-vf" in args:
            before = source.stat()
            content = source.read_bytes()
            source.write_bytes(content[:-1] + b"X" if same_stat else content + b"changed")
            if same_stat:
                os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        return original(args, **kwargs)

    runner.capture.side_effect = capture
    with pytest.raises(EngineError) as error:
        quality.inspect_output(source, runner)
    assert error.value.code == "E_OUTPUT_CHANGED"
