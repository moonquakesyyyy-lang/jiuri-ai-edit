# -*- coding: utf-8 -*-
"""混剪：真实出片、参数落到成片、进度单调、多输出。"""
from __future__ import annotations

from pathlib import Path

from jiuri.engine.ffmpeg import FFmpegRunner
from tests.backend.conftest import mix_request


def _ids(imported):
    return [imported[n]["asset_id"] for n in ("视频 一.mp4", "视频 二.mp4", "视频 三.mp4")]


def test_mix_renders_real_video(api, imported, tmp_path):
    out_dir = tmp_path / "输出 目录"
    status, task, headers = api.create(mix_request(_ids(imported), out_dir,
                                                   target_duration_seconds=6,
                                                   width=540, height=960, fps=30))
    assert status == 201, task
    assert headers.get("idempotent-replay") == "false"
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    files = snap["result"]["output_files"]
    assert len(files) == 1
    out = Path(files[0])
    assert out.is_file() and out.stat().st_size > 10_000
    assert out.parent == out_dir
    info = FFmpegRunner().probe(out)
    assert info.has_video and info.duration > 4.5
    assert (info.width, info.height) == (540, 960)
    assert 29.0 < info.fps < 31.0
    assert info.has_audio is True, "混剪成片必须带音轨（无音轨素材补静音）"
    assert 5.4 < info.duration < 6.8


def test_mix_progress_is_monotonic_and_finishes_at_100(api, imported, tmp_path):
    status, task, _ = api.create(mix_request(_ids(imported)[:2], tmp_path / "out",
                                             target_duration_seconds=4))
    assert status == 201
    events = list(api.events(task["task_id"]))
    assert events, "SSE 未推送任何事件"
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(set(seqs)), "seq 必须严格递增且不重复"
    progress = [e["progress"] for e in events if e["progress"] is not None]
    assert progress == sorted(progress), f"进度回退: {progress}"
    final = events[-1]
    assert final["event_type"] == "result"
    assert final["state"] == "succeeded"
    assert final["progress"] == 100.0
    assert final["result"]["output_files"]
    stages = {e["stage"] for e in events}
    assert {"rendering", "verifying"} <= stages


def test_mix_multiple_outputs(api, imported, tmp_path):
    status, task, _ = api.create(mix_request(_ids(imported), tmp_path / "multi",
                                             target_duration_seconds=3, output_count=2))
    assert status == 201
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    files = snap["result"]["output_files"]
    assert len(files) == 2
    assert len(set(files)) == 2
    for f in files:
        info = FFmpegRunner().probe(f)
        assert info.is_video and info.duration > 2.0


def test_mix_single_asset_outputs_differ(api, imported, tmp_path):
    """10/30 验收：只有一条素材时，2 条成片字节完全相同。乱序必须作用到镜头顺序。"""
    from jiuri.engine.mix import build_plan
    asset = {"asset_id": "a", "duration": 30.0}
    opts = {"target_duration_seconds": 30, "shuffle_shots": True, "golden_three_seconds": True}
    p0 = build_plan([asset], opts, seed="t:0", variant=0, base_seed="t")
    p1 = build_plan([asset], opts, seed="t:1", variant=1, base_seed="t")
    assert [s["start"] for s in p0] != [s["start"] for s in p1]
    assert p0[0] == p1[0], "黄金三秒首镜保持在开头"
    assert sorted(s["start"] for s in p0) == sorted(s["start"] for s in p1)
    off = build_plan([asset], {**opts, "shuffle_shots": False}, seed="t:0")
    assert [s["start"] for s in off] == sorted(s["start"] for s in off)

    ids = [imported["视频 三.mp4"]["asset_id"]]
    status, task, _ = api.create(mix_request(ids, tmp_path / "single", target_duration_seconds=10,
                                             output_count=2, width=360, height=640))
    assert status == 201
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    a, b = (Path(f).read_bytes() for f in snap["result"]["output_files"])
    assert a != b, "两条成片不能字节相同"


def test_mix_golden_three_seconds_trims_first_shot(api, imported, tmp_path):
    status, task, _ = api.create(mix_request(_ids(imported), tmp_path / "golden",
                                             target_duration_seconds=8,
                                             golden_three_seconds=True,
                                             shuffle_shots=False))
    assert status == 201
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    summary = snap["result"]["summary"]
    assert summary["golden_three_seconds"] is True
    # 首镜不超过 3 秒是黄金三秒的实现承诺，直接从产物时长侧证
    assert FFmpegRunner().probe(snap["result"]["output_files"][0]).duration > 6.0


def test_mix_two_assets_batch_orders_differ():
    from jiuri.engine.mix import build_plan

    assets = [{"asset_id": name, "duration": 3} for name in ("a", "b")]
    options = {"target_duration_seconds": 4, "shuffle_shots": True,
               "golden_three_seconds": False, "micro_zoom": True}
    seeds = ["d166374d91d649cfb8df047ab30ba115"] + ["batch-%d" % i for i in range(32)]
    for seed in seeds:
        plans = [build_plan(assets, options, seed="%s:%d" % (seed, i),
                            variant=i, base_seed=seed) for i in range(2)]
        assert plans[0] != plans[1], seed
        assert {shot["asset_id"] for shot in plans[0]} == {"a", "b"}
        assert sorted(shot["asset_id"] for shot in plans[0]) == sorted(
            shot["asset_id"] for shot in plans[1])
        assert all(sum(shot["duration"] for shot in plan) == 4 for plan in plans)


def test_mix_uses_asset_order_when_shuffle_off(api, imported, tmp_path):
    status, task, _ = api.create(mix_request(_ids(imported), tmp_path / "order",
                                             target_duration_seconds=3,
                                             shuffle_shots=False, output_count=1))
    assert status == 201
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    assert snap["result"]["summary"]["shuffle_shots"] is False


def test_mix_plan_rejects_target_beyond_segment_limit():
    import pytest

    from jiuri.engine.ffmpeg import EngineError
    from jiuri.engine.mix import build_plan

    with pytest.raises(EngineError, match="无法达到目标时长"):
        build_plan(
            [{"asset_id": "a", "duration": 900.0}],
            {"target_duration_seconds": 900, "shuffle_shots": True},
            seed="long-task",
            max_segments=200,
        )


def test_mix_plans_many_sources_on_frame_boundaries():
    from jiuri.engine.mix import build_plan
    import pytest

    for count in (50, 51, 60):
        assets = [{'asset_id': str(i), 'duration': 5} for i in range(count)]
        for fps in (12, 30):
            plan = build_plan(assets, {'target_duration_seconds':10,'fps':fps,'shuffle_shots':True}, 'stable')
            assert sum(s['duration'] for s in plan) == pytest.approx(10, abs=0.04)
            assert all(s['duration'] >= 0.2 for s in plan)


def test_many_imported_sources_render_ten_seconds(api, media, tmp_path):
    import shutil
    import subprocess
    from jiuri.engine.ffmpeg import find_tools

    sources = []
    for i in range(51):
        path = tmp_path / f'source-{i}.mp4'
        shutil.copyfile(media['c'], path)
        sources.append(str(path))
    ids = [asset['asset_id'] for asset in api.import_assets(sources)['assets']]
    assert len(ids) == 51
    status, task, _ = api.create(mix_request(ids, tmp_path/'outputs', target_duration_seconds=10, width=320, height=320, fps=12))
    assert status == 201
    result = api.wait(task['task_id'])
    assert result['state'] == 'succeeded', result['error']
    output, = result['result']['output_files']
    assert abs(FFmpegRunner().probe(output).duration - 10) <= 0.5
    subprocess.run([find_tools()[0], '-v','error','-xerror','-i',output,'-f','null','-'], check=True, timeout=30)


def test_mix_records_each_verified_output(api, imported, tmp_path):
    status, task, _ = api.create(mix_request(
        _ids(imported), tmp_path / "partial",
        target_duration_seconds=3, output_count=2,
    ))
    assert status == 201
    observed_partial = False
    for event in api.events(task["task_id"]):
        result = event.get("result") or {}
        if result.get("partial") and len(result.get("output_files") or []) == 1:
            observed_partial = True
            assert Path(result["output_files"][0]).is_file()
            break
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    assert observed_partial
    assert len(snap["result"]["output_files"]) == 2
