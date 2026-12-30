"""事件持久化失败不改变任务真值；不运行真实渲染。"""
import logging
import threading
import time
from types import SimpleNamespace

import pytest

from jiuri.db import Database
from jiuri.tasks.manager import TaskManager
from jiuri.engine import ffmpeg
from jiuri.engine.ffmpeg import Cancelled, EngineError


@pytest.fixture
def manager(tmp_path):
    db = Database(tmp_path / "tasks.db")
    m = TaskManager(db, SimpleNamespace(ffmpeg_dir=lambda: None), None)
    yield m
    m.shutdown()
    db.close()


def request(tmp_path, key):
    return {"type": "mix", "client_request_id": key, "output_dir": str(tmp_path)}


def fail_publish(*args, **kwargs):
    raise OSError("event disk failure")


def test_create_queues_and_cancel_remains_real(manager, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(manager.events, "publish", fail_publish)
    with caplog.at_level(logging.ERROR):
        task, created = manager.create(request(tmp_path, "queued"))
        assert created and task["state"] == "queued"
        assert manager._queue_position(task["task_id"]) == 1
        assert manager.cancel(task["task_id"])["state"] == "cancelled"
    assert "任务事件发布失败" in caplog.text
    assert manager.events.history(task["task_id"]) == []


def test_result_failure_keeps_success_and_worker_survives(manager, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(manager.events, "publish", fail_publish)
    monkeypatch.setattr(ffmpeg, "find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    manager._adapters["mix"] = lambda ctx, req: {"output_files": []}
    tasks = [manager.create(request(tmp_path, str(i)))[0]["task_id"] for i in range(2)]
    with caplog.at_level(logging.ERROR):
        manager.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if all(manager.store.get(t)["state"] == "succeeded" for t in tasks) and manager._current is None:
                break
            time.sleep(.01)
        assert [manager.store.get(t)["state"] for t in tasks] == ["succeeded", "succeeded"]
        assert manager._worker.is_alive() and manager._current is None
    assert "event_type=result" in caplog.text


def test_running_cancel_executes_despite_publish_failure(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(manager.events, "publish", fail_publish)
    monkeypatch.setattr(ffmpeg, "find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    started = threading.Event()
    def adapter(ctx, req):
        started.set()
        assert ctx.runner.cancel_event.wait(5)
        raise Cancelled()
    manager._adapters["mix"] = adapter
    task = manager.create(request(tmp_path, "running"))[0]
    manager.start()
    assert started.wait(5)
    manager.cancel(task["task_id"])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and manager.store.get(task["task_id"])["state"] != "cancelled":
        time.sleep(.01)
    assert manager.store.get(task["task_id"])["state"] == "cancelled"


def test_failed_batch_keeps_completed_outputs(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg, "find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    existing = tmp_path / "first.mp4"
    existing.write_bytes(b"verified-output")

    def adapter(ctx, req):
        ctx.report_result({
            "output_files": [str(existing)],
            "outputs": [{"path": str(existing)}],
            "partial": True,
            "summary": {"outputs": 1, "requested_outputs": 2},
        })
        raise EngineError("E_ENGINE", "第二条成片失败", "ffmpeg exit 1")

    manager._adapters["mix"] = adapter
    task = manager.create(request(tmp_path, "partial-failure"))[0]
    manager.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and manager.store.get(task["task_id"])["state"] not in (
        "failed", "cancelled", "succeeded"
    ):
        time.sleep(.01)

    snapshot = manager.snapshot(task["task_id"])
    assert snapshot["state"] == "failed"
    assert snapshot["result"]["partial"] is True
    assert snapshot["result"]["output_files"] == [str(existing)]
    assert snapshot["error"]["message"] == "第二条成片失败"


def test_cancelled_batch_keeps_completed_outputs(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg, "find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    existing = tmp_path / "first-cancelled.mp4"
    existing.write_bytes(b"verified-output")

    def adapter(ctx, req):
        ctx.report_result({
            "output_files": [str(existing)],
            "outputs": [{"path": str(existing)}],
            "partial": True,
            "summary": {"outputs": 1, "requested_outputs": 3},
        })
        raise Cancelled()

    manager._adapters["mix"] = adapter
    task = manager.create(request(tmp_path, "partial-cancel"))[0]
    manager.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and manager.store.get(task["task_id"])["state"] not in (
        "failed", "cancelled", "succeeded"
    ):
        time.sleep(.01)

    snapshot = manager.snapshot(task["task_id"])
    assert snapshot["state"] == "cancelled"
    assert snapshot["result"]["partial"] is True
    assert snapshot["result"]["output_files"] == [str(existing)]


def test_failed_mix_task_exposes_verified_partial_resume_snapshot(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg, "find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    from jiuri.media_fingerprint import create_source_binding
    output = tmp_path / "first.mp4"
    output.write_bytes(b"preserved first output")
    plan = [{"index": 0, "asset_id": "asset-1", "asset_name": "one.mp4",
             "start": 0, "duration": 2, "source_start_seconds": 0,
             "source_end_seconds": 2, "timeline_start_seconds": 0,
             "timeline_end_seconds": 2, "zoom": False, "fade_in": 0}]
    snapshot = {"output_index": 0, "seed": "resume-batch:0", "shots": plan, "planned_duration": 2}
    binding = create_source_binding(str(output))
    output_item = {"output_index": 0, "path": str(output), "name": output.name,
        "duration": 2.0, "width": 320, "height": 256, "fps": 15.0,
        "size_bytes": output.stat().st_size, "segments": 1, "seed": "resume-batch:0", "plan": plan}
    original_request = {"schema_version": 1, "client_request_id": "resume-batch",
        "type": "mix", "inputs": {"asset_ids": ["asset-1"], "reference_asset_id": None, "shot_mapping": []},
        "options": {"output_count": 3, "target_duration_seconds": 2, "width": 320,
                    "height": 256, "fps": 15, "golden_three_seconds": False,
                    "shuffle_shots": False, "micro_zoom": False}, "output_dir": str(tmp_path),
        "seed": "resume-batch"}
    partial_result = {"output_files": [str(output)], "outputs": [output_item], "partial": True,
        "plan_snapshot": [snapshot], "summary": {"outputs": 1, "requested_outputs": 3},
        "partial_resume": {"version": 1, "source_task_id": "placeholder", "requested_outputs": 3,
            "remaining_output_indices": [1, 2], "completed_outputs": [{"output_index": 0,
                "output": output_item, "plan_snapshot": snapshot, "source_binding": binding}]}}

    def adapter(ctx, request):
        assert request["mix_resume"]["remaining_output_indices"] == [1, 2]
        assert request["mix_resume"]["completed_outputs"][0]["output"]["path"] == str(output)
        raise EngineError("E_ENGINE", "后续渲染中断", "controlled partial mix")

    manager._adapters["mix"] = adapter
    original = manager.create(original_request)[0]
    def preserve_first(ctx, req):
        ctx.report_result({key: value for key, value in partial_result.items() if key != 'partial_resume'})
        raise EngineError("E_ENGINE", "后续渲染中断", "controlled partial mix")
    monkeypatch.setattr("jiuri.tasks.manager.FFmpegRunner.verify_video", lambda *_args, **_kwargs: object())
    manager._adapters["mix"] = preserve_first
    manager.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and manager.store.get(original['task_id'])['state'] not in (
        'failed', 'cancelled', 'succeeded'
    ):
        time.sleep(.01)
    # 续做快照只对「服务重启中断」(E_INTERRUPTED) 暴露，引擎确定性失败不续做
    # （避免同因循环重试）；这里模拟重启后账本把任务标成中断。
    manager.store.update(original["task_id"],
                         error={"code": "E_INTERRUPTED", "message": "服务重启导致任务中断"})
    from jiuri.partial_mix import resume_from_task
    projected = manager.snapshot(original["task_id"])
    assert projected["partial_resume"]["source_task_id"] == original["task_id"]
    resume = projected["partial_resume"]
    body = {**original_request, "client_request_id": "resume-child", "mix_resume": resume}
    child, created = manager.create(body)
    assert created
    manager.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and manager.store.get(child["task_id"])["state"] not in (
        "failed", "cancelled", "succeeded"
    ):
        time.sleep(.01)
    failed = manager.snapshot(child["task_id"])
    assert failed["state"] == "failed"
    assert failed["error"]["message"] == "后续渲染中断"
    assert output.read_bytes() == b"preserved first output"
    assert resume_from_task(projected) == resume


def test_terminal_task_cleans_only_its_work_directory(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg, "find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    monkeypatch.setattr("jiuri.tasks.manager.FFmpegRunner.verify_video",
                        lambda *_args, **_kwargs: object())
    work_root = tmp_path / "work"
    work_root.mkdir()
    monkeypatch.setattr("jiuri.tasks.manager.work_dir", lambda: work_root)
    output = tmp_path / "kept.mp4"
    output.write_bytes(b"verified-output")

    def adapter(ctx, req):
        task_work = ctx.work_dir / ctx.task_id
        task_work.mkdir(parents=True)
        (task_work / "segment.tmp").write_bytes(b"temporary")
        return {"output_files": [str(output)]}

    manager._adapters["mix"] = adapter
    task = manager.create(request(tmp_path, "cleanup"))[0]
    manager.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and manager.store.get(task["task_id"])["state"] not in (
        "failed", "cancelled", "succeeded"
    ):
        time.sleep(.01)

    assert manager.store.get(task["task_id"])["state"] == "succeeded"
    assert not (work_root / task["task_id"]).exists()
    assert output.is_file()


def test_complete_batch_with_terminal_error_is_not_marked_partial(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg, "find_tools", lambda *_: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr("jiuri.tasks.manager.check_output_dir", lambda path: path)
    monkeypatch.setattr("jiuri.tasks.manager.FFmpegRunner.verify_video",
                        lambda *_args, **_kwargs: object())
    output = tmp_path / "all-done.mp4"
    output.write_bytes(b"verified-output")

    def adapter(ctx, req):
        ctx.report_result({
            "output_files": [str(output)],
            "outputs": [{"path": str(output)}],
            "partial": False,
            "summary": {"outputs": 1, "requested_outputs": 1},
        })
        raise EngineError("E_ENGINE", "收尾步骤失败", "post processing")

    manager._adapters["mix"] = adapter
    task = manager.create(request(tmp_path, "all-produced"))[0]
    manager.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and manager.store.get(task["task_id"])["state"] not in (
        "failed", "cancelled", "succeeded"
    ):
        time.sleep(.01)

    snapshot = manager.snapshot(task["task_id"])
    assert snapshot["state"] == "failed"
    assert snapshot["result"]["partial"] is False
    assert snapshot["result"]["output_files"] == [str(output)]
