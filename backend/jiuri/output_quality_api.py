"""Read-only, bounded inspection of files already recorded in task results."""
from pathlib import Path
from threading import BoundedSemaphore
import hashlib
import json
import os
import stat
import time

from fastapi import APIRouter, HTTPException

from .engine.ffmpeg import EngineError
from .events import now_iso


def create_output_quality_router(ctx):
    router = APIRouter(prefix='/api/v1/tasks')
    slots = BoundedSemaphore(2)

    def output_path(task_id, index):
        task = ctx.manager.snapshot(task_id)
        if task['state'] != 'succeeded':
            raise HTTPException(409, '请等待任务成功后检查成片')
        files = (task.get('result') or {}).get('output_files') or []
        if index < 0 or index >= len(files):
            raise HTTPException(404, '任务没有该产物')
        item = files[index]
        raw = item.get('path') if isinstance(item, dict) else item
        if not isinstance(raw, str) or not raw:
            raise HTTPException(422, '任务产物路径无效')
        path = Path(raw)
        if path.suffix.lower() not in ('.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v'):
            raise HTTPException(422, '此检查只支持视频产物')
        return path

    @router.get('/{task_id}/outputs/{index}/quality')
    def saved_output_quality(task_id: str, index: int):
        from .engine.output_quality import MAX_SIZE_BYTES, HASH_TIMEOUT_SECONDS, _local_path, _signature

        path = output_path(task_id, index)
        row = ctx.db.query_one('SELECT * FROM output_quality_reports WHERE task_id=? AND output_index=?', (task_id, index))
        if not row:
            return {'status': 'not_checked', 'report': None}
        if not slots.acquire(blocking=False):
            raise HTTPException(429, '成片检查繁忙，请稍后重试')
        try:
            report = json.loads(row['report_json'])
            if not isinstance(report, dict) or report.get('sha256') != row['sha256']:
                return {'status': 'stale', 'report': None}
            path = _local_path(path)
            if str(path) != row['path']:
                return {'status': 'stale', 'report': None}
            before = path.stat()
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_SIZE_BYTES:
                return {'status': 'stale', 'report': None}
            deadline = time.monotonic() + HASH_TIMEOUT_SECONDS
            checksum = hashlib.sha256()
            with path.open('rb', buffering=0) as stream:
                if _signature(os.fstat(stream.fileno()))[:4] != _signature(before)[:4]:
                    return {'status': 'stale', 'report': None}
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    if time.monotonic() > deadline:
                        raise HTTPException(408, '文件核对超时，请重新检查')
                    checksum.update(chunk)
                if _signature(os.fstat(stream.fileno()))[:4] != _signature(before)[:4]:
                    return {'status': 'stale', 'report': None}
            after = path.stat()
            if checksum.hexdigest() != row['sha256'] or _signature(before) != _signature(after):
                return {'status': 'stale', 'report': None}
            return {'status': 'verified', 'created_at': row['created_at'], 'report': report}
        except (OSError, ValueError, EngineError):
            return {'status': 'stale', 'report': None}
        finally:
            slots.release()

    @router.post('/{task_id}/outputs/{index}/quality')
    def inspect_task_output(task_id: str, index: int):
        from .engine.output_quality import inspect_output

        path = output_path(task_id, index)
        if not slots.acquire(blocking=False):
            raise HTTPException(429, '成片检查繁忙，请稍后重试')
        try:
            report = inspect_output(path)
            stamp = now_iso()
            ctx.db.execute('INSERT OR REPLACE INTO output_quality_reports VALUES(?,?,?,?,?,?)',
                (task_id, index, str(path.resolve()), report['sha256'], json.dumps(report, ensure_ascii=False), stamp))
            return {'task_id': task_id, 'output_index': index, 'created_at': stamp, 'report': report}
        except EngineError as error:
            raise HTTPException(422, detail={'code': error.code, 'message': error.message}) from error
        except (OSError, ValueError) as error:
            raise HTTPException(422, '无法检查成片，请核对文件和时长限制') from error
        finally:
            slots.release()

    return router
