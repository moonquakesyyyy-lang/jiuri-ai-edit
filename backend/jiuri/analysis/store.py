# -*- coding: utf-8 -*-
"""分析产物落盘：目录布局、原子写、读取、枚举、用户确认。

目录布局（一层，好迁移、好清理）：

    <user_data>/analyses/
        <analysis_id>/
            meta.json          # 任务元数据：状态、素材、模式、时间线、错误
            analysis.json      # 九日标准结果（前端唯一输入）
            confirmation.json  # 用户确认为哪些镜头的判断
            log.txt            # 运行日志（含上游 stdout/stderr 摘要）
            raw/               # 上游原始产物：breakdown.json / shots / report（仅诊断）

三条纪律：
1. **raw/ 只诊断用**。接口永远不把 raw/ 下的绝对路径或内部字段吐给前端；
   要看原始结果只能走专门的诊断接口（且同样只给相对引用）。
2. **原子写**。先写 `.tmp` 再 `os.replace`，避免半个 JSON 被读到（服务被杀时常见）。
3. **产物目录不进程序目录**。默认落在 `paths.user_data_dir()` 下，随用户数据迁移。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from .. import paths
from . import schema
from .adapter import now_iso

#: analysis_id 白名单：只允许我们自己生成的形状，杜绝把 id 当路径用。
ANALYSIS_ID_RE = re.compile(r"^ana_[0-9a-f]{12}$")
#: 单个分析目录的体积上限（MB）。超过就只保留标准结果，raw/ 提示被裁剪。
MAX_ANALYSIS_DIR_MB = 2048
#: meta.json 里保留的日志尾巴行数。
LOG_TAIL_LINES = 40


class StoreError(schema.AnalysisError):
    pass


def analyses_root() -> Path:
    return paths.user_data_dir() / "analyses"


def new_analysis_id() -> str:
    import uuid
    return "ana_" + uuid.uuid4().hex[:12]


def validate_analysis_id(analysis_id: str) -> str:
    text = str(analysis_id or "").strip()
    if not ANALYSIS_ID_RE.match(text):
        raise StoreError("E_ANALYSIS_ID_INVALID", "分析编号格式不合法", text[:64])
    return text


def analysis_dir(analysis_id: str) -> Path:
    return analyses_root() / validate_analysis_id(analysis_id)


def asset_ref_dir() -> Path:
    """素材级引用目录：每份分析里关于素材的只读引用都在这，避免前端拿真实路径。"""
    return analyses_root() / ".refs"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_meta(analysis_id: str, meta: dict) -> dict:
    meta = dict(meta or {})
    meta["analysis_id"] = validate_analysis_id(analysis_id)
    meta["updated_at"] = now_iso()
    _atomic_write_json(analysis_dir(analysis_id) / "meta.json", meta)
    return meta


def read_meta(analysis_id: str) -> dict:
    meta = _read_json(analysis_dir(analysis_id) / "meta.json")
    if not isinstance(meta, dict):
        raise StoreError("E_ANALYSIS_MISSING", "分析记录不存在", analysis_id)
    return meta


def write_analysis(analysis_id: str, result: dict) -> Path:
    if not isinstance(result, dict) or result.get("schema") != schema.SCHEMA:
        raise StoreError("E_ANALYSIS_INVALID", "标准结果 schema 不匹配")
    target = analysis_dir(analysis_id) / "analysis.json"
    _atomic_write_json(target, result)
    return target


def read_analysis(analysis_id: str) -> dict:
    result = _read_json(analysis_dir(analysis_id) / "analysis.json")
    if not isinstance(result, dict):
        raise StoreError("E_ANALYSIS_MISSING", "分析结果不存在或未完成", analysis_id)
    if result.get("schema") != schema.SCHEMA:
        raise StoreError("E_ANALYSIS_INVALID", "分析结果版本不兼容",
                         str(result.get("schema"))[:64])
    return result


def write_confirmation(analysis_id: str, payload: dict) -> dict:
    """保存用户确认。**只记用户做过什么**，不改标准结果本身。

    这样"分析说什么"和"用户信什么"两件事始终可分辨；重新分析不会覆盖用户的判断历史
    （新分析是新的 analysis_id）。

    合并语义（重要）：同一个分析会被分批确认——用户在面板上勾一镜、存一次，勾下一镜、
    再存一次。所以写入必须**按 shot_id 合并**而不是整条覆盖，否则确认第 2 镜会把第 1 镜
    的确认抹掉，adopt-plan 又把整条片子重新锁死。语料里的新条目只替换同名条目。

    显式取消走 `revoke_shot_ids`：只靠"并集"没法撤回已确认的镜头。
    """
    current = read_analysis(analysis_id)          # 不存在就抛错，确认必须有结果可确认
    shots = {s["shot_id"]: s for s in current.get("shots", [])}
    confirmed_raw = payload.get("confirmed_shot_ids") or []
    if not isinstance(confirmed_raw, list):
        raise StoreError("E_VALIDATION", "confirmed_shot_ids 必须是数组")
    incoming: list[str] = []
    for raw in confirmed_raw:
        shot_id = str(raw or "").strip()
        if shot_id not in shots:
            raise StoreError("E_VALIDATION", f"不存在的镜头：{shot_id[:40]}")
        if shot_id not in incoming:
            incoming.append(shot_id)

    revoke_raw = payload.get("revoke_shot_ids") or []
    if not isinstance(revoke_raw, list):
        raise StoreError("E_VALIDATION", "revoke_shot_ids 必须是数组")
    revoked = {str(x or "").strip() for x in revoke_raw}

    adopted_raw = payload.get("adopted_shots") or []
    if not isinstance(adopted_raw, list):
        raise StoreError("E_VALIDATION", "adopted_shots 必须是数组")
    incoming_adopted: list[dict] = []
    for item in adopted_raw:
        if not isinstance(item, dict):
            raise StoreError("E_VALIDATION", "adopted_shots[] 必须是对象")
        shot_id = str(item.get("shot_id") or "").strip()
        if shot_id not in shots:
            raise StoreError("E_VALIDATION", f"不存在的镜头：{shot_id[:40]}")
        shot = shots[shot_id]
        try:
            start = float(item.get("reference_start_seconds", shot["start"]))
            end = float(item.get("reference_end_seconds", shot["end"]))
        except (TypeError, ValueError):
            raise StoreError("E_VALIDATION", f"镜头 {shot_id} 的区间不是数值")
        if end <= start:
            raise StoreError("E_VALIDATION", f"镜头 {shot_id} 的区间非法：{start} → {end}")
        if start < -0.001 or end > float(current["source"]["duration"]) + 0.5:
            raise StoreError("E_VALIDATION", f"镜头 {shot_id} 的区间越界")
        incoming_adopted.append({"shot_id": shot_id,
                                 "reference_start_seconds": round(start, 3),
                                 "reference_end_seconds": round(end, 3)})

    # ---- 与已存记录合并 ----
    previous = read_confirmation(analysis_id) or {}
    previous_ids = [str(x) for x in (previous.get("confirmed_shot_ids") or [])
                    if isinstance(x, str)]
    merged_ids = [sid for sid in previous_ids if sid not in revoked]
    for shot_id in incoming:
        if shot_id not in merged_ids:
            merged_ids.append(shot_id)
    # 保持时间顺序，避免列表顺序随确认顺序漂移
    merged_ids.sort(key=lambda sid: (shots[sid]["start"], shots[sid]["index"]))

    by_id = {item["shot_id"]: item
             for item in (previous.get("adopted_shots") or [])
             if isinstance(item, dict) and item.get("shot_id") in shots}
    for item in incoming_adopted:
        by_id[item["shot_id"]] = item
    merged_adopted = [by_id[sid] for sid in merged_ids if sid in by_id]

    # 合并结果必须与 confirmed_shot_ids 一致：确认了但没给区间的，用镜头自身区间补齐，
    # 否则"已确认"和"可采用的区间"会对不上。
    for shot_id in merged_ids:
        if shot_id not in by_id:
            shot = shots[shot_id]
            merged_adopted.append({
                "shot_id": shot_id,
                "reference_start_seconds": round(float(shot["start"]), 3),
                "reference_end_seconds": round(float(shot["end"]), 3)})
    merged_adopted.sort(key=lambda item: (shots[item["shot_id"]]["start"],
                                          shots[item["shot_id"]]["index"]))
    confirmed = merged_ids
    adopted = merged_adopted

    record = {
        "schema": "jiuri.reference_analysis.confirmation.v1",
        "analysis_id": validate_analysis_id(analysis_id),
        "confirmed_shot_ids": confirmed,
        "adopted_shots": adopted,
        "note": str(payload.get("note") or "")[:1000],
        "confirmed_at": now_iso(),
    }
    _atomic_write_json(analysis_dir(analysis_id) / "confirmation.json", record)
    # 同步标准结果里的确认摘要：前端只读 analysis.json 也能显示"已完成确认"
    current["confirmation"] = {
        "pending_shots": len([s for s in current.get("shots", [])
                              if s["needs_confirmation"] and s["shot_id"] not in confirmed]),
        "total_shots": len(current.get("shots", [])),
        "threshold": schema.CONFIRM_CONFIDENCE_THRESHOLD,
        "confirmed": len(confirmed) > 0 or len(adopted) > 0,
        "confirmed_shot_ids": confirmed,
        "adopted_count": len(adopted),
    }
    write_analysis(analysis_id, current)
    return record


def read_confirmation(analysis_id: str) -> dict | None:
    record = _read_json(analysis_dir(analysis_id) / "confirmation.json")
    return record if isinstance(record, dict) else None


def append_log(analysis_id: str, line: str) -> None:
    """运行日志。写失败不影响分析：日志是证据，不是状态。"""
    try:
        path = analysis_dir(analysis_id) / "log.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = now_iso()[11:19]
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {line.rstrip()}\n")
    except OSError:
        pass


def read_log(analysis_id: str, tail: int = 200) -> str:
    try:
        text = (analysis_dir(analysis_id) / "log.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-max(1, tail):])


def list_analyses(limit: int = 50, reference_asset_id: str = "",
                  state: str = "") -> list[dict]:
    """枚举分析记录（按创建时间倒序）。只读 meta，不读大结果文件。

    列表项与单条快照**字段名必须一致**（早期版本这里叫 `summary`、单条叫
    `summary_brief`，前端得同时认两个名字——那是接口设计失误，已统一为
    `summary_brief`；`summary` 作为同名别名保留一轮，避免旧前端突然读空）。
    同时把 `stage` / `progress` / `message` 也带上：列表里要能显示"正在拆解 40%"，
    否则历史列表点进去才发现还在跑。
    """
    root = analyses_root()
    if not root.is_dir():
        return []
    out: list[dict] = []
    for entry in root.iterdir():
        if not entry.is_dir() or not ANALYSIS_ID_RE.match(entry.name):
            continue
        meta = _read_json(entry / "meta.json")
        if not isinstance(meta, dict):
            continue
        if reference_asset_id and meta.get("reference_asset_id") != reference_asset_id:
            continue
        if state and meta.get("state") != state:
            continue
        brief = {
            "verdict": (meta.get("summary_brief") or {}).get("verdict", ""),
            "shot_count": (meta.get("summary_brief") or {}).get("shot_count", 0),
            "confidence": (meta.get("summary_brief") or {}).get("confidence", 0),
            "pending_shots": (meta.get("summary_brief") or {}).get("pending_shots", 0),
        }
        out.append({
            "analysis_id": entry.name,
            "reference_asset_id": meta.get("reference_asset_id") or "",
            "reference_name": meta.get("reference_name") or "",
            "state": meta.get("state") or "queued",
            "stage": meta.get("stage") or "",
            "progress": meta.get("progress") or 0.0,
            "message": meta.get("message") or "",
            "mode": meta.get("mode") or {},
            "created_at": meta.get("created_at") or "",
            "finished_at": meta.get("finished_at") or "",
            "summary_brief": brief,
            "summary": brief,          # 兼容别名：与 summary_brief 同一个对象
            "degradations": meta.get("degradations") or [],
            "degradation_codes": [d.get("code") for d in (meta.get("degradations") or [])],
            "error": meta.get("error"),
            "queue_position": int(meta.get("queue_position") or 0),
        })
    out.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    # HTTP 列表接口把 limit 限在 200；内部恢复扫描允许更大的上限，
    # 避免批量任务超过 200 条后漏掉尾部记录。
    return out[:max(1, min(10_000, limit))]


def find_by_client_request(client_request_id: str) -> dict | None:
    """按幂等键查找分析记录，不受列表展示上限影响。

    分析记录以独立目录保存，不能复用 ``list_analyses`` 的 200 条展示截断；
    创建接口的幂等检查必须覆盖全部历史记录，否则旧请求超过 200 条后会重复入队。
    """
    key = str(client_request_id or "").strip()
    if not key:
        return None
    root = analyses_root()
    if not root.is_dir():
        return None
    for entry in root.iterdir():
        if not entry.is_dir() or not ANALYSIS_ID_RE.match(entry.name):
            continue
        meta = _read_json(entry / "meta.json")
        if not isinstance(meta, dict) or str(meta.get("client_request_id") or "").strip() != key:
            continue
        brief = {
            "verdict": (meta.get("summary_brief") or {}).get("verdict", ""),
            "shot_count": (meta.get("summary_brief") or {}).get("shot_count", 0),
            "confidence": (meta.get("summary_brief") or {}).get("confidence", 0),
            "pending_shots": (meta.get("summary_brief") or {}).get("pending_shots", 0),
        }
        return {
            "analysis_id": entry.name,
            "reference_asset_id": meta.get("reference_asset_id") or "",
            "reference_name": meta.get("reference_name") or "",
            "state": meta.get("state") or "queued",
            "stage": meta.get("stage") or "",
            "progress": meta.get("progress") or 0.0,
            "message": meta.get("message") or "",
            "mode": meta.get("mode") or {},
            "client_request_id": meta.get("client_request_id") or "",
            "created_at": meta.get("created_at") or "",
            "finished_at": meta.get("finished_at") or "",
            "summary_brief": brief,
            "summary": brief,
            "degradations": meta.get("degradations") or [],
            "degradation_codes": [d.get("code") for d in (meta.get("degradations") or [])],
            "error": meta.get("error"),
        }
    return None


def latest_for_asset(reference_asset_id: str) -> dict | None:
    items = list_analyses(limit=1, reference_asset_id=reference_asset_id)
    return items[0] if items else None


def artifact_path(analysis_id: str, relative: str) -> Path:
    """把相对引用解析成真实路径，并锁死在分析目录内。

    这是唯一允许「相对引用 → 文件」的入口：绝对路径、`..`、盘符一律拒绝。
    返回的路径可能不存在（故事板可能没生成），调用方自行判断。
    """
    safe = str(relative or "").replace("\\", "/").strip()
    if not safe or safe.startswith("/") or re.match(r"^[A-Za-z]:", safe):
        raise StoreError("E_ANALYSIS_PATH_ESCAPE", "产物引用不合法", safe[:120])
    base = analysis_dir(analysis_id).resolve()
    target = (base / safe).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise StoreError("E_ANALYSIS_PATH_ESCAPE", "产物引用越出分析目录", safe[:120])
    return target


def raw_dir(analysis_id: str) -> Path:
    return analysis_dir(analysis_id) / "raw"


def purge_raw(analysis_id: str) -> bool:
    """裁剪上游原始产物（保留 breakdown.json）。绿色包迁移/空间不足时用。"""
    target = raw_dir(analysis_id)
    keep = target / "breakdown.json"
    payload = keep.read_bytes() if keep.is_file() else None
    if not target.is_dir():
        return False
    shutil.rmtree(target, ignore_errors=True)
    if payload is not None:
        target.mkdir(parents=True, exist_ok=True)
        keep.write_bytes(payload)
    return True


def dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


class AnalysisLock:
    """同一份分析同一时刻只允许一个写者。

    进程内锁足够：分析由单 worker 串行执行；这个锁防的是"用户连点两次重新分析"
    并发写同一目录。跨进程锁不在本轮范围（服务是单实例）。
    """

    _locks: dict[str, threading.Lock] = {}
    _guard = threading.Lock()

    @classmethod
    def for_id(cls, analysis_id: str) -> threading.Lock:
        key = validate_analysis_id(analysis_id)
        with cls._guard:
            return cls._locks.setdefault(key, threading.Lock())
