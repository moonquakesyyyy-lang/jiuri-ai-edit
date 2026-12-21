# -*- coding: utf-8 -*-
"""抓取真实 API 响应样例，供前端做 fixture（不手写、不猜字段）。

用法：python scripts/capture_api_samples.py [--out docs/api-samples]

做的事：
1. 起真实本地服务（临时数据目录，跑完即删）；
2. 用随包/本机 FFmpeg 生成两段真实素材；
3. 走真实 HTTP：导入 → 建混剪任务 → 订阅 SSE → 取快照/列表；
4. 把每一步的原始响应写到 docs/api-samples/*.json，并生成 README 字段说明。

前端拿这些文件当 fixture，就不会再出现「按自己类型构造 mock、真接口字段对不上」。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from jiuri.engine.ffmpeg import FFmpegRunner  # noqa: E402
from jiuri.server import JiuriService  # noqa: E402


def _write(out: Path, name: str, payload) -> None:
    path = out / name
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  wrote {path.relative_to(ROOT)}")


def _get(base: str, token: str, path: str):
    req = urllib.request.Request(base + path)
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post(base: str, token: str, path: str, body: dict):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"),
                                 method="POST")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _sse(base: str, token: str, task_id: str, limit: int = 12) -> list[dict]:
    req = urllib.request.Request(f"{base}/api/v1/tasks/{task_id}/events?after_seq=0")
    req.add_header("Authorization", "Bearer " + token)
    events: list[dict] = []
    with urllib.request.urlopen(req, timeout=180) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data: "):
                continue
            events.append(json.loads(line[6:]))
            if len(events) >= limit or events[-1]["state"] in ("succeeded", "failed", "cancelled"):
                break
    return events


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "docs" / "api-samples"))
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    work = ROOT / ".api-samples-work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    runner = FFmpegRunner()
    runner.require()
    clips = []
    for i, pattern in enumerate(("testsrc", "smptebars"), start=1):
        clip = work / f"样例 素材{i}.mp4"
        runner.run(["-f", "lavfi", "-i", f"{pattern}=size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "96k", str(clip)], timeout=120)
        clips.append(clip)

    svc = JiuriService(data_dir=str(work / "data"), token="sample-token")
    svc.start()
    base, token = svc.base_url, svc.token
    try:
        _write(out, "health.json", _get(base, token, "/api/v1/health"))

        status, imported = _post(base, token, "/api/v1/assets/import",
                                 {"paths": [str(c) for c in clips]})
        imported["_http_status"] = status
        _write(out, "asset-import.json", imported)
        asset_ids = [a["asset_id"] for a in imported["assets"]]

        body = {
            "schema_version": 1,
            "client_request_id": "sample-" + str(int(time.time())),
            "type": "mix",
            "inputs": {"asset_ids": asset_ids, "reference_asset_id": None, "shot_mapping": []},
            "options": {"golden_three_seconds": True, "shuffle_shots": False, "micro_zoom": False,
                        "width": 540, "height": 960, "fps": 30,
                        "target_duration_seconds": 4, "output_count": 1},
            "output_dir": str(work / "out"),
        }
        status, task = _post(base, token, "/api/v1/tasks", body)
        task["_http_status"] = status
        _write(out, "task-create.json", task)

        events = _sse(base, token, task["task_id"])
        _write(out, "events.json", events)
        _write(out, "task-snapshot.json", _get(base, token, f"/api/v1/tasks/{task['task_id']}"))
        _write(out, "task-list.json", _get(base, token, "/api/v1/tasks?limit=5"))
        _write(out, "settings.json", _get(base, token, "/api/v1/settings"))

        readme = [
            "# 真实 API 响应样例（后端生成，勿手改）",
            "",
            "由 `python scripts/capture_api_samples.py` 从真实本地服务抓取，"
            "素材为 FFmpeg 生成的合成视频。前端请直接用这些 JSON 做 fixture。",
            "",
            "| 文件 | 说明 |",
            "|---|---|",
            "| `health.json` | `GET /api/v1/health`；注意 `engine.ffmpeg_available` 在 `engine` 下，"
            "`capabilities.mix.available` 在 `capabilities` 下 |",
            "| `asset-import.json` | `POST /api/v1/assets/import`；素材字段为 "
            "`asset_id / duration / thumbnail / width / height / fps / has_audio / size_bytes / thumbnail_url / media_url`；"
            "`thumbnail` 是本地绝对路径，页面展示请走 `GET /assets/{id}/thumbnail` |",
            "| `task-create.json` | `POST /api/v1/tasks`（201） |",
            "| `task-snapshot.json` | `GET /api/v1/tasks/{id}`；含 `last_event_seq`、"
            "`events_available_from`、`queue_position` |",
            "| `events.json` | SSE 事件信封样例（`seq/state/stage/progress/message/result/error`） |",
            "| `task-list.json` | `GET /api/v1/tasks` |",
            "| `settings.json` | `GET /api/v1/settings`（`llm.api_key` 恒为空，只回 `api_key_set`） |",
            "",
            "字段基线以 `contracts/api-v1.json` 为准；后端有 `tests/backend/test_contract_dto.py` "
            "守着这些字段，改字段会先让测试红。",
        ]
        (out / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
        print(f"  wrote {out / 'README.md'}")
    finally:
        svc.stop()
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
