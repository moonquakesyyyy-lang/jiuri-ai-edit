# -*- coding: utf-8 -*-
"""持久化对话式直接生成流 + 本地参考素材上传 + 发到画布 REST 接口（/api/v1/generation-stream/*）。"""
from __future__ import annotations

import copy
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Body, File, Header, HTTPException, Query, Request, UploadFile

from . import channel_hub
from .creation_canvas_store import CreationCanvasStore
from .engine.ffmpeg import find_tools
from .plugin_executor import PluginJobExecutor, estimate_generation_cost, now_iso
from .plugin_sandbox import PluginRegistry

ALLOWED_REF_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
    ".mp4", ".mov", ".webm", ".mkv",
    ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac",
}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MEDIA_TTL_SECONDS = 6 * 3600


def _kind_title(kind: str) -> str:
    return {"image": "图片生成", "video": "视频生成", "audio": "音频生成", "text": "文本生成"}.get(kind, "快速生成")


def _auto_title(prompt: str, kind: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(prompt or "").strip())
    if not cleaned:
        return _kind_title(kind)
    return cleaned[:20] + ("…" if len(cleaned) > 20 else "")


def create_generation_stream_router(
    ctx,
    registry: PluginRegistry,
    gateway,
    *,
    legacy_image_fn: Callable[[Any], dict | None],
    media_signer: Callable[[str, str, int], str],
    media_allowed_fn: Callable[[Any, Request, str, str, int, str], bool],
    file_range_response_fn: Callable[[Path, Request, str], Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/generation-stream")

    executor = getattr(ctx, "plugin_executor", None)
    if executor is None:
        executor = PluginJobExecutor(ctx.db, registry, ctx.settings.path.parent)
        ctx.plugin_executor = executor

    def _signed_media_url(media_id: str, download: bool = False) -> str:
        exp = int(time.time()) + MEDIA_TTL_SECONDS
        sig = media_signer(media_id, "gen_media", exp)
        qs = f"exp={exp}&sig={sig}" + ("&download=1" if download else "")
        return f"/api/v1/generation-stream/media/{media_id}?{qs}"

    def _decorate_job(row: dict[str, Any]) -> dict[str, Any]:
        outputs = []
        try:
            raw_out = json.loads(row.get("outputs_json") or "[]")
            if isinstance(raw_out, list):
                outputs = raw_out
        except Exception:  # noqa: BLE001
            outputs = []
        decorated_outputs = []
        for out in outputs:
            if not isinstance(out, dict):
                continue
            item = dict(out)
            mid = str(item.get("media_id") or "")
            if mid:
                item["url"] = _signed_media_url(mid, download=False)
                item["download_url"] = _signed_media_url(mid, download=True)
            decorated_outputs.append(item)
        return {
            "job_id": row["job_id"],
            "record_id": row["record_id"],
            "slot_index": int(row["slot_index"]),
            "channel_key": row["channel_key"],
            "model_key": row["model_key"],
            "plugin_key": row["plugin_key"],
            "plugin_version": row["plugin_version"],
            "kind": row["kind"],
            "status": row["status"],
            "progress": int(row["progress"] or 0),
            "provider_task_id": row["provider_task_id"] or "",
            "outputs": decorated_outputs,
            "error_class": row["error_class"] or "",
            "error_message": row["error_message"] or "",
            "started_at": row["started_at"] or "",
            "updated_at": row["updated_at"] or "",
            "finished_at": row["finished_at"] or "",
        }

    def _decorate_record(row: dict[str, Any], jobs: list[dict[str, Any]]) -> dict[str, Any]:
        try:
            input_obj = json.loads(row.get("input_json") or "{}")
            if not isinstance(input_obj, dict):
                input_obj = {}
        except Exception:  # noqa: BLE001
            input_obj = {}

        # 给历史记录里保存的参考图附上当前有效签名预览链接
        ref_previews: list[dict[str, Any]] = []
        for field in ("images", "videos", "audios"):
            ids = input_obj.get(field)
            if not isinstance(ids, list):
                continue
            for mid in ids:
                rec = executor.get_media(str(mid))
                if rec:
                    ref_previews.append({
                        "media_id": rec["media_id"],
                        "media_type": rec["media_type"],
                        "mime": rec["mime"],
                        "file_name": rec["file_name"],
                        "size_bytes": int(rec["size_bytes"] or 0),
                        "url": _signed_media_url(rec["media_id"]),
                    })

        return {
            "record_id": row["record_id"],
            "conversation_id": row["conversation_id"],
            "kind": row["kind"],
            "channel_key": row["channel_key"],
            "model_key": row["model_key"],
            "model_label": row["model_label"] or row["model_key"],
            "vendor": row["vendor"] or "",
            "prompt": row["prompt"] or "",
            "input": input_obj,
            "references": ref_previews,
            "count": int(row["count"] or 1),
            "estimated_cost": float(row["estimated_cost"] or 0),
            "currency": row["currency"] or "CNY",
            "created_at": row["created_at"],
            "jobs": [_decorate_job(j) for j in sorted(jobs, key=lambda x: int(x["slot_index"]))],
        }

    def _load_hub() -> dict[str, Any]:
        return channel_hub.load_channel_hub(ctx.settings, registry, legacy_image_fn(gateway))

    executor.set_recovery_hub_loader(_load_hub)

    # ---------------- 对话列表与管理 ----------------

    @router.get("/conversations")
    def list_conversations(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
        rows = ctx.db.query(
            "SELECT * FROM generation_conversations WHERE deleted_at='' "
            "ORDER BY CASE WHEN last_record_at='' THEN updated_at ELSE last_record_at END DESC LIMIT ?",
            (limit,),
        )
        active_rows = ctx.db.query(
            "SELECT r.conversation_id, COUNT(*) AS cnt FROM generation_plugin_jobs j "
            "JOIN generation_records r ON r.record_id = j.record_id "
            "WHERE j.status IN ('queued','running') AND r.deleted_at='' GROUP BY r.conversation_id"
        )
        active_map = {r["conversation_id"]: int(r["cnt"]) for r in active_rows}
        items = []
        for r in rows:
            cid = r["conversation_id"]
            items.append({
                "conversation_id": cid,
                "title": r["title"],
                "record_count": int(r["record_count"] or 0),
                "active_jobs": active_map.get(cid, 0),
                "last_record_at": r["last_record_at"] or "",
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            })
        return {"conversations": items}

    @router.patch("/conversations/{conversation_id}")
    def rename_conversation(conversation_id: str, payload: dict = Body(default={})) -> dict[str, Any]:
        title = str((payload or {}).get("title") or "").strip()
        if not title or len(title) > 80:
            raise HTTPException(400, detail={"code": "E_VALIDATION", "message": "对话名称需为 1–80 个字符"})
        row = ctx.db.query_one(
            "SELECT * FROM generation_conversations WHERE conversation_id=? AND deleted_at=''",
            (conversation_id,),
        )
        if not row:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "对话不存在"})
        stamp = now_iso()
        ctx.db.execute(
            "UPDATE generation_conversations SET title=?, updated_at=? WHERE conversation_id=?",
            (title, stamp, conversation_id),
        )
        return {"conversation_id": conversation_id, "title": title, "updated_at": stamp}

    @router.delete("/conversations/{conversation_id}")
    def delete_conversation(conversation_id: str) -> dict[str, Any]:
        row = ctx.db.query_one(
            "SELECT * FROM generation_conversations WHERE conversation_id=? AND deleted_at=''",
            (conversation_id,),
        )
        if not row:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "对话不存在"})
        stamp = now_iso()
        # 取消该对话下仍在跑的任务
        running = ctx.db.query(
            "SELECT j.job_id FROM generation_plugin_jobs j "
            "JOIN generation_records r ON r.record_id = j.record_id "
            "WHERE r.conversation_id=? AND j.status IN ('queued','running')",
            (conversation_id,),
        )
        for j in running:
            executor.cancel(j["job_id"])
        ctx.db.execute(
            "UPDATE generation_conversations SET deleted_at=?, updated_at=? WHERE conversation_id=?",
            (stamp, stamp, conversation_id),
        )
        return {"deleted": conversation_id}

    # ---------------- 记录拉取与创建 ----------------

    @router.get("/conversations/{conversation_id}/records")
    def list_records(conversation_id: str) -> dict[str, Any]:
        conv = ctx.db.query_one(
            "SELECT * FROM generation_conversations WHERE conversation_id=? AND deleted_at=''",
            (conversation_id,),
        )
        if not conv:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "对话不存在"})
        rec_rows = ctx.db.query(
            "SELECT * FROM generation_records WHERE conversation_id=? AND deleted_at='' ORDER BY created_at ASC, rowid ASC",
            (conversation_id,),
        )
        rec_ids = [r["record_id"] for r in rec_rows]
        jobs_by_rec: dict[str, list[dict[str, Any]]] = {rid: [] for rid in rec_ids}
        if rec_ids:
            placeholders = ",".join("?" for _ in rec_ids)
            job_rows = ctx.db.query(
                f"SELECT * FROM generation_plugin_jobs WHERE record_id IN ({placeholders}) ORDER BY slot_index ASC",
                tuple(rec_ids),
            )
            for j in job_rows:
                jobs_by_rec.setdefault(j["record_id"], []).append(dict(j))
        records = [_decorate_record(dict(r), jobs_by_rec.get(r["record_id"], [])) for r in rec_rows]
        active_jobs = sum(
            1 for rec in records for job in rec["jobs"] if job["status"] in ("queued", "running")
        )
        return {
            "conversation": {
                "conversation_id": conv["conversation_id"],
                "title": conv["title"],
                "record_count": len(records),
                "active_jobs": active_jobs,
                "last_record_at": conv["last_record_at"] or "",
                "created_at": conv["created_at"],
                "updated_at": conv["updated_at"],
            },
            "records": records,
        }

    def _create_record_internal(
        conversation_id: str,
        *,
        model_key: str,
        prompt: str,
        params: dict[str, Any],
        references: dict[str, list[str]],
        count: int,
        idempotency_key: str = "",
        title_override: str = "",
    ) -> dict[str, Any]:
        idempotency_key = str(idempotency_key or f"server:{uuid.uuid4().hex}").strip()[:120]
        clean_prompt = str(prompt or "").strip()
        clean_params = copy.deepcopy(params) if isinstance(params, dict) else {}
        normalized_refs = {
            field: [str(value).strip() for value in (references.get(field) or []) if str(value).strip()]
            for field in ("images", "videos", "audios")
        }
        n = max(1, min(4, int(count or 1)))
        hash_params = {key: value for key, value in clean_params.items() if key != "count"}
        clean_title = str(title_override or "").strip()[:80]
        request_identity = {
            "conversation_id": str(conversation_id or "").strip(),
            "model_key": str(model_key or "").strip(),
            "prompt": clean_prompt,
            "params": hash_params,
            "references": normalized_refs,
            "count": n,
            "title": clean_title if conversation_id == "new" else "",
        }
        request_hash = hashlib.sha256(
            json.dumps(request_identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        def _replay_claim(tx, claim) -> dict[str, Any]:
            if str(claim["request_hash"]) != request_hash:
                raise HTTPException(409, detail={
                    "code": "E_IDEMPOTENCY_CONFLICT",
                    "message": "Idempotency-Key 已用于不同的生成请求",
                })
            conv = tx.query_one(
                "SELECT * FROM generation_conversations WHERE conversation_id=?",
                (claim["conversation_id"],),
            )
            record = tx.query_one(
                "SELECT * FROM generation_records WHERE record_id=?",
                (claim["record_id"],),
            )
            if not conv or not record:
                raise HTTPException(500, detail={
                    "code": "E_IDEMPOTENCY_STATE",
                    "message": "幂等认领记录缺少对应会话或生成记录",
                })
            jobs = [dict(j) for j in tx.query(
                "SELECT * FROM generation_plugin_jobs WHERE record_id=? ORDER BY slot_index ASC",
                (claim["record_id"],),
            )]
            return {
                "conversation": {
                    "conversation_id": conv["conversation_id"],
                    "title": conv["title"],
                    "record_count": int(conv["record_count"] or 0),
                    "active_jobs": sum(1 for job in jobs if job["status"] in ("queued", "running")),
                    "last_record_at": conv["last_record_at"] or "",
                    "created_at": conv["created_at"],
                    "updated_at": conv["updated_at"],
                },
                "record": _decorate_record(dict(record), jobs),
                "idempotent_replay": True,
            }

        # 快速回放在校验当前模型配置前完成，模型下架或改配也不会让网络重试变成新扣费。
        with ctx.db.transaction() as tx:
            existing_claim = tx.query_one(
                "SELECT * FROM generation_idempotency_claims WHERE idempotency_key=?",
                (idempotency_key,),
            )
            if existing_claim:
                return _replay_claim(tx, existing_claim)

        hub = _load_hub()
        channels_by_key = {c["key"]: c for c in hub.get("channels") or []}
        model = next((m for m in hub.get("models") or [] if m["key"] == model_key), None)
        if not model:
            raise HTTPException(404, detail={"code": "E_MODEL_NOT_FOUND", "message": f"模型不存在：{model_key}"})
        if not model.get("enabled"):
            raise HTTPException(400, detail={"code": "E_MODEL_DISABLED", "message": f"模型「{model.get('label')}」未启用"})
        issues = channel_hub.check_model_enable_chain(model, channels_by_key, registry)
        if issues:
            raise HTTPException(400, detail={"code": "E_MODEL_UNAVAILABLE", "message": "；".join(issues)})

        kind = str(model.get("kind") or "")
        if kind not in ("image", "video", "audio", "text"):
            raise HTTPException(400, detail={"code": "E_UNSUPPORTED_KIND", "message": f"快速直出暂不支持 {kind} 类模型"})

        proto = model.get("protocol") if isinstance(model.get("protocol"), dict) else {}
        plugin_key = str(proto.get("plugin") or "")
        plugin_version = str(proto.get("version") or "")
        if not plugin_key:
            raise HTTPException(400, detail={"code": "E_NO_PLUGIN", "message": "该模型尚未绑定调用协议插件"})

        channel = channels_by_key[model["channel_key"]]
        if not clean_prompt and not any(references.values()):
            raise HTTPException(400, detail={"code": "E_EMPTY_PROMPT", "message": "请输入提示词或至少上传一个参考素材"})

        # 组装传给 JS 插件的标准化 input
        plugin_input: dict[str, Any] = {"prompt": clean_prompt}
        for k, v in clean_params.items():
            if v is None or v == "" or k == "count":
                continue
            if k == "ratio":
                if str(v).lower() != "auto":
                    plugin_input["aspect_ratio"] = str(v)
            elif k == "audio":
                plugin_input["generate_audio"] = bool(v)
            else:
                plugin_input[k] = v

        images = normalized_refs["images"]
        videos = normalized_refs["videos"]
        audios = normalized_refs["audios"]
        if images:
            plugin_input["images"] = images
        if videos:
            plugin_input["videos"] = videos
        if audios:
            plugin_input["audios"] = audios

        # 自动推导 op（t2v / i2v / omni / t2i / i2i）
        caps = model.get("capabilities") if isinstance(model.get("capabilities"), dict) else {}
        ops = caps.get("ops") if isinstance(caps.get("ops"), list) else []
        if kind == "video":
            if videos or audios or len(images) > 2:
                plugin_input["op"] = "omni" if "omni" in ops else (ops[0] if ops else "omni")
            elif images:
                plugin_input["op"] = "i2v" if "i2v" in ops else (ops[0] if ops else "i2v")
            else:
                plugin_input["op"] = "t2v" if "t2v" in ops else (ops[0] if ops else "t2v")
        elif kind == "image":
            plugin_input["op"] = ("i2i" if "i2i" in ops else "t2i") if images else "t2i"

        # 保存结构化输入快照，包含 UI 参数和参考图 ID
        stored_input = {
            **plugin_input,
            "_ui_params": clean_params,
        }
        est_cost, currency = estimate_generation_cost(model, plugin_input, n)

        stamp = now_iso()
        record_id = f"grec_{uuid.uuid4().hex[:14]}"
        actual_conv_id = f"gconv_{uuid.uuid4().hex[:12]}" if conversation_id == "new" else conversation_id
        job_specs: list[tuple[str, int]] = [(f"gjob_{uuid.uuid4().hex[:14]}", idx) for idx in range(n)]

        with ctx.db.transaction() as tx:
            existing_claim = tx.query_one(
                "SELECT * FROM generation_idempotency_claims WHERE idempotency_key=?",
                (idempotency_key,),
            )
            if existing_claim:
                return _replay_claim(tx, existing_claim)

            tx.execute(
                "INSERT INTO generation_idempotency_claims(idempotency_key,request_hash,conversation_id,record_id,status,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (idempotency_key, request_hash, actual_conv_id, record_id, "created", stamp),
            )
            if conversation_id == "new":
                conv_title = title_override.strip()[:80] if title_override.strip() else _auto_title(clean_prompt, kind)
                tx.execute(
                    "INSERT INTO generation_conversations(conversation_id,title,record_count,last_record_at,created_at,updated_at,deleted_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (actual_conv_id, conv_title, 1, stamp, stamp, stamp, ""),
                )
            else:
                actual_conv_id = conversation_id
                found = tx.query_one(
                    "SELECT * FROM generation_conversations WHERE conversation_id=? AND deleted_at=''",
                    (actual_conv_id,),
                )
                if not found:
                    raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "对话不存在"})
                tx.execute(
                    "UPDATE generation_conversations SET record_count=record_count+1, last_record_at=?, updated_at=? WHERE conversation_id=?",
                    (stamp, stamp, actual_conv_id),
                )

            tx.execute(
                "INSERT INTO generation_records("
                "record_id,conversation_id,kind,channel_key,model_key,model_label,vendor,prompt,input_json,"
                "count,idempotency_key,estimated_cost,currency,created_at,deleted_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record_id,
                    actual_conv_id,
                    kind,
                    channel["key"],
                    model["key"],
                    str(model.get("label") or model["key"]),
                    str(model.get("vendor") or ""),
                    clean_prompt,
                    json.dumps(stored_input, ensure_ascii=False),
                    n,
                    idempotency_key,
                    est_cost,
                    currency,
                    stamp,
                    "",
                ),
            )
            for jid, slot_idx in job_specs:
                tx.execute(
                    "INSERT INTO generation_plugin_jobs("
                    "job_id,record_id,slot_index,channel_key,model_key,plugin_key,plugin_version,kind,"
                    "status,progress,provider_task_id,plugin_state_json,outputs_json,error_class,error_message,"
                    "started_at,updated_at,finished_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        jid,
                        record_id,
                        slot_idx,
                        channel["key"],
                        model["key"],
                        plugin_key,
                        plugin_version,
                        kind,
                        "queued",
                        0,
                        "",
                        "",
                        "[]",
                        "",
                        "",
                        "",
                        stamp,
                        "",
                    ),
                )

        # 事务落盘后再派发后台线程并发执行
        for jid, _slot_idx in job_specs:
            executor.enqueue(
                job_id=jid,
                channel=channel,
                model=model,
                plugin_key=plugin_key,
                plugin_version=plugin_version,
                input_data=plugin_input,
            )

        conv_row = ctx.db.query_one("SELECT * FROM generation_conversations WHERE conversation_id=?", (actual_conv_id,))
        rec_row = ctx.db.query_one("SELECT * FROM generation_records WHERE record_id=?", (record_id,))
        job_rows = [dict(j) for j in ctx.db.query("SELECT * FROM generation_plugin_jobs WHERE record_id=?", (record_id,))]
        assert conv_row is not None and rec_row is not None
        return {
            "conversation": {
                "conversation_id": conv_row["conversation_id"],
                "title": conv_row["title"],
                "record_count": int(conv_row["record_count"] or 0),
                "active_jobs": len(job_rows),
                "last_record_at": conv_row["last_record_at"] or "",
                "created_at": conv_row["created_at"],
                "updated_at": conv_row["updated_at"],
            },
            "record": _decorate_record(dict(rec_row), job_rows),
            "idempotent_replay": False,
        }

    @router.post("/conversations/{conversation_id}/records", status_code=202)
    def create_record(
        conversation_id: str,
        payload: dict = Body(default={}),
        idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> dict[str, Any]:
        body = payload if isinstance(payload, dict) else {}
        model_key = str(body.get("model_key") or "").strip()
        if not model_key:
            raise HTTPException(400, detail={"code": "E_VALIDATION", "message": "请先选择要使用的模型"})
        prompt = str(body.get("prompt") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        refs_raw = body.get("references") if isinstance(body.get("references"), dict) else {}
        refs = {
            "images": refs_raw.get("images") if isinstance(refs_raw.get("images"), list) else [],
            "videos": refs_raw.get("videos") if isinstance(refs_raw.get("videos"), list) else [],
            "audios": refs_raw.get("audios") if isinstance(refs_raw.get("audios"), list) else [],
        }
        count = int(body.get("count") or params.get("count") or 1)
        idem = str(idempotency_header or body.get("idempotency_key") or "").strip()[:120]
        title = str(body.get("title") or "")
        return _create_record_internal(
            conversation_id,
            model_key=model_key,
            prompt=prompt,
            params=params,
            references=refs,
            count=count,
            idempotency_key=idem,
            title_override=title,
        )

    @router.delete("/records/{record_id}")
    def delete_record(record_id: str) -> dict[str, Any]:
        rec = ctx.db.query_one("SELECT * FROM generation_records WHERE record_id=? AND deleted_at=''", (record_id,))
        if not rec:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "记录不存在"})
        running = ctx.db.query(
            "SELECT job_id FROM generation_plugin_jobs WHERE record_id=? AND status IN ('queued','running')",
            (record_id,),
        )
        for j in running:
            executor.cancel(j["job_id"])
        stamp = now_iso()
        with ctx.db.transaction() as tx:
            tx.execute("UPDATE generation_records SET deleted_at=? WHERE record_id=?", (stamp, record_id))
            tx.execute(
                "UPDATE generation_conversations SET record_count=MAX(0, record_count-1), updated_at=? WHERE conversation_id=?",
                (stamp, rec["conversation_id"]),
            )
        return {"deleted": record_id}

    @router.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        row = ctx.db.query_one("SELECT * FROM generation_plugin_jobs WHERE job_id=?", (job_id,))
        if not row:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "任务不存在"})
        cancelled = executor.cancel(job_id)
        updated = ctx.db.query_one("SELECT * FROM generation_plugin_jobs WHERE job_id=?", (job_id,))
        return {"cancelled": cancelled, "job": _decorate_job(dict(updated))}  # type: ignore[arg-type]

    @router.post("/jobs/{job_id}/retry", status_code=202)
    def retry_job(job_id: str) -> dict[str, Any]:
        job = ctx.db.query_one("SELECT * FROM generation_plugin_jobs WHERE job_id=?", (job_id,))
        if not job:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "任务不存在"})
        rec = ctx.db.query_one("SELECT * FROM generation_records WHERE record_id=?", (job["record_id"],))
        if not rec:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "所属记录不存在"})
        try:
            stored = json.loads(rec["input_json"] or "{}")
        except Exception:  # noqa: BLE001
            stored = {}
        ui_params = stored.get("_ui_params") if isinstance(stored.get("_ui_params"), dict) else {}
        refs = {
            "images": stored.get("images") if isinstance(stored.get("images"), list) else [],
            "videos": stored.get("videos") if isinstance(stored.get("videos"), list) else [],
            "audios": stored.get("audios") if isinstance(stored.get("audios"), list) else [],
        }
        return _create_record_internal(
            rec["conversation_id"],
            model_key=rec["model_key"],
            prompt=rec["prompt"],
            params=ui_params,
            references=refs,
            count=1,
        )

    # ---------------- 参考素材上传与签名媒体访问 ----------------

    @router.post("/references/upload")
    async def upload_reference(file: UploadFile = File(...)) -> dict[str, Any]:
        fname = str(file.filename or "reference.bin")
        ext = Path(fname).suffix.lower()
        ctype = str(file.content_type or mimetypes.guess_type(fname)[0] or "application/octet-stream").lower()
        if ext and ext not in ALLOWED_REF_EXTS and not ctype.startswith(("image/", "video/", "audio/")):
            raise HTTPException(400, detail={"code": "E_UNSUPPORTED_FILE", "message": f"不支持的参考文件格式：{ext or ctype}"})
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if not data:
            raise HTTPException(400, detail={"code": "E_EMPTY_FILE", "message": "上传的文件为空"})
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, detail={"code": "E_FILE_TOO_LARGE", "message": "参考文件不能超过 50MB"})
        rec = executor.save_media_bytes(data=data, role="reference", mime=ctype, file_name=fname)
        return {
            "media_id": rec["media_id"],
            "media_type": rec["media_type"],
            "mime": rec["mime"],
            "file_name": rec["file_name"],
            "size_bytes": rec["size_bytes"],
            "url": _signed_media_url(rec["media_id"]),
        }

    @router.get("/media/{media_id}")
    def get_media_file(
        media_id: str,
        request: Request,
        exp: int = Query(0),
        sig: str = Query(""),
        download: int = Query(0),
    ):
        if not media_allowed_fn(ctx, request, media_id, "gen_media", exp, sig):
            raise HTTPException(401, detail={"code": "E_UNAUTHORIZED", "message": "无权访问该媒体文件"})
        rec = executor.get_media(media_id)
        if not rec:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "媒体记录不存在"})
        fpath = Path(rec["path"])
        if not fpath.is_file():
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "媒体文件已被移动或删除"})
        resp = file_range_response_fn(fpath, request, rec["mime"] or "application/octet-stream")
        if download:
            encoded_name = urllib.parse.quote(rec["file_name"] or fpath.name)
            resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{encoded_name}"
        return resp

    # ---------------- 本地 FFmpeg 视频探测与截尾帧续镜 ----------------

    def _pick_working_tool(primary: str | None, fallback_name: str) -> str | None:
        creationflags = 0x08000000 if os.name == "nt" else 0
        candidates: list[str] = []
        if primary:
            candidates.append(primary)
        sys_bin = shutil.which(fallback_name)
        if sys_bin and sys_bin not in candidates:
            candidates.append(sys_bin)
        for exe in candidates:
            try:
                chk = subprocess.run([exe, "-version"], capture_output=True, timeout=6, creationflags=creationflags)
                if chk.returncode == 0:
                    return exe
            except Exception:  # noqa: BLE001
                continue
        return primary

    def _ffprobe_file(fpath: Path) -> dict[str, Any]:
        _, ffprobe_raw = find_tools(ctx.settings.ffmpeg_dir() or None)
        ffprobe = _pick_working_tool(ffprobe_raw, "ffprobe")
        if not ffprobe:
            return {"ffprobe_available": False}
        creationflags = 0x08000000 if os.name == "nt" else 0
        try:
            proc = subprocess.run(
                [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(fpath)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=creationflags,
            )
            if proc.returncode != 0:
                return {"ffprobe_available": True, "probe_error": (proc.stderr or "").strip()[:240]}
            info = json.loads(proc.stdout or "{}")
        except Exception as exc:  # noqa: BLE001
            return {"ffprobe_available": True, "probe_error": str(exc)[:240]}

        fmt = info.get("format") if isinstance(info.get("format"), dict) else {}
        streams = info.get("streams") if isinstance(info.get("streams"), list) else []
        v_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
        a_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
        try:
            duration = round(float(fmt.get("duration") or (v_stream or {}).get("duration") or 0.0), 3)
        except (TypeError, ValueError):
            duration = 0.0
        fps = 0.0
        if v_stream:
            rfr = str(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "0/1")
            if "/" in rfr:
                num, den = rfr.split("/", 1)
                try:
                    n_f, d_f = float(num), float(den)
                    fps = round(n_f / d_f, 3) if d_f > 0 else 0.0
                except ValueError:
                    fps = 0.0
        return {
            "ffprobe_available": True,
            "duration": duration,
            "width": int((v_stream or {}).get("width") or 0),
            "height": int((v_stream or {}).get("height") or 0),
            "fps": fps,
            "video_codec": str((v_stream or {}).get("codec_name") or ""),
            "audio_codec": str((a_stream or {}).get("codec_name") or ""),
            "has_video": v_stream is not None,
            "has_audio": a_stream is not None,
        }

    @router.get("/media/{media_id}/inspect")
    def inspect_media(media_id: str) -> dict[str, Any]:
        rec = executor.get_media(media_id)
        if not rec:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "媒体记录不存在"})
        fpath = Path(rec["path"])
        if not fpath.is_file():
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "媒体文件不存在"})
        probe = _ffprobe_file(fpath)
        return {
            "media_id": rec["media_id"],
            "media_type": rec["media_type"],
            "mime": rec["mime"],
            "file_name": rec["file_name"],
            "size_bytes": int(rec["size_bytes"] or fpath.stat().st_size),
            "url": _signed_media_url(rec["media_id"]),
            **probe,
        }

    @router.post("/media/{media_id}/capture-frame")
    def capture_media_frame(media_id: str, payload: dict = Body(default={})) -> dict[str, Any]:
        """调用本机 FFmpeg 截取视频首帧 / 尾帧 / 指定时刻帧导出为高清 PNG，用于画布续镜。"""
        rec = executor.get_media(media_id)
        if not rec:
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "媒体记录不存在"})
        fpath = Path(rec["path"])
        if not fpath.is_file():
            raise HTTPException(404, detail={"code": "E_NOT_FOUND", "message": "媒体文件不存在"})
        ffmpeg_raw, _ = find_tools(ctx.settings.ffmpeg_dir() or None)
        ffmpeg_exe = _pick_working_tool(ffmpeg_raw, "ffmpeg")
        if not ffmpeg_exe:
            raise HTTPException(503, detail={"code": "E_FFMPEG_MISSING", "message": "本机未找到 FFmpeg，无法截取视频帧"})

        body = payload if isinstance(payload, dict) else {}
        position = str(body.get("position") or "last").strip().lower()
        probe = _ffprobe_file(fpath)
        duration = float(probe.get("duration") or 0.0)
        at_seconds = body.get("at_seconds")

        creationflags = 0x08000000 if os.name == "nt" else 0
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_png = Path(tmp_dir) / "frame.png"
            if position == "first":
                seek_args = ["-ss", "0"]
                resolved_sec = 0.0
            elif position == "custom" and at_seconds is not None:
                try:
                    sec = max(0.0, float(at_seconds))
                except (TypeError, ValueError):
                    raise HTTPException(400, detail={"code": "E_VALIDATION", "message": "截帧时间必须为数字"}) from None
                if duration > 0:
                    sec = min(sec, max(0.0, duration - 0.04))
                seek_args = ["-ss", f"{sec:.3f}"]
                resolved_sec = round(sec, 3)
            else:
                # 尾帧：优先 -sseof -0.15（对无准确 duration 头的 mp4 同样稳健）
                resolved_sec = round(max(0.0, duration - 0.12), 3) if duration > 0 else 0.0
                seek_args = ["-sseof", "-0.15"] if duration <= 0.25 else ["-ss", f"{resolved_sec:.3f}"]

            cmd = [ffmpeg_exe, "-y", *seek_args, "-i", str(fpath), "-frames:v", "1", "-q:v", "2", str(out_png)]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=30, creationflags=creationflags)
            if proc.returncode != 0 or not out_png.is_file() or out_png.stat().st_size == 0:
                # 兜底尝试直接抽第 1 帧，防止超短视频 sseof 偏移落空
                fallback = [ffmpeg_exe, "-y", "-i", str(fpath), "-frames:v", "1", str(out_png)]
                proc2 = subprocess.run(fallback, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                       timeout=30, creationflags=creationflags)
                if proc2.returncode != 0 or not out_png.is_file() or out_png.stat().st_size == 0:
                    err_tail = (proc.stderr or proc2.stderr or "").strip()[-240:]
                    raise HTTPException(422, detail={"code": "E_CAPTURE_FAILED", "message": f"视频截帧失败：{err_tail}"})
            raw_png = out_png.read_bytes()

        stem = Path(rec["file_name"] or media_id).stem
        tag = "tail" if position == "last" else "head" if position == "first" else f"t{int(resolved_sec * 10)}"
        saved = executor.save_media_bytes(
            data=raw_png,
            role="output",
            mime="image/png",
            file_name=f"{stem}_{tag}.png",
            fallback_kind="image",
        )
        png_probe = _ffprobe_file(Path(saved["path"]))
        return {
            "media_id": saved["media_id"],
            "media_type": "image",
            "mime": saved["mime"],
            "file_name": saved["file_name"],
            "size_bytes": saved["size_bytes"],
            "width": int(png_probe.get("width") or probe.get("width") or 0),
            "height": int(png_probe.get("height") or probe.get("height") or 0),
            "at_seconds": resolved_sec,
            "source_media_id": media_id,
            "url": _signed_media_url(saved["media_id"]),
            "download_url": _signed_media_url(saved["media_id"], download=True),
        }

    # ---------------- 发到画布（新建作品画布 / 追加到已有画布） ----------------

    @router.get("/canvas-targets")
    def list_canvas_targets() -> dict[str, Any]:
        rows = ctx.db.query(
            "SELECT s.session_id, COALESCE(NULLIF(i.title,''), s.session_id) AS title, s.updated_at "
            "FROM agent_sessions s JOIN project_space_index i ON i.session_id = s.session_id "
            "WHERE s.workspace='agent' AND i.archived=0 ORDER BY s.updated_at DESC LIMIT 40"
        )
        targets = []
        for r in rows:
            sid = r["session_id"]
            crows = ctx.db.query(
                "SELECT canvas_id, revision, updated_at FROM creation_canvases "
                "WHERE session_id=? AND project_id=? AND archived=0 ORDER BY updated_at DESC",
                (sid, sid),
            )
            targets.append({
                "session_id": sid,
                "title": r["title"],
                "updated_at": r["updated_at"],
                "canvases": [
                    {"canvas_id": c["canvas_id"], "revision": int(c["revision"]), "updated_at": c["updated_at"]}
                    for c in crows
                ],
            })
        return {"targets": targets}

    @router.post("/send-to-canvas")
    def send_to_canvas(payload: dict = Body(default={})) -> dict[str, Any]:
        body = payload if isinstance(payload, dict) else {}
        target_mode = str(body.get("target_mode") or "new").strip()
        items = body.get("items") if isinstance(body.get("items"), list) else []
        if not items:
            raise HTTPException(400, detail={"code": "E_VALIDATION", "message": "请至少选择一个生成结果发送到画布"})

        store = getattr(ctx, "creation_canvases", None) or CreationCanvasStore(ctx.db, ctx)

        if target_mode == "new":
            sessions = getattr(ctx, "agent_sessions", None)
            if sessions is None:
                raise HTTPException(503, detail={"code": "E_CANVAS_UNAVAILABLE", "message": "画布会话服务尚未就绪"})
            created = sessions.create_session("agent")
            session_id = created["session"]["session_id"]
            title = str(body.get("title") or "").strip()[:60] or f"直出作品 · {now_iso()[5:16]}"
            ctx.db.execute(
                "UPDATE project_space_index SET title=?, updated_at=? WHERE session_id=?",
                (title, now_iso(), session_id),
            )
            canvas_id = f"canvas-{uuid.uuid4().hex[:12]}"
            doc = {
                "schema_version": 1,
                "canvas_id": canvas_id,
                "project_id": session_id,
                "session_id": session_id,
                "owner_scope": "single-user-local",
                "revision": 0,
                "nodes": [],
                "edges": [],
            }
            expected_rev = 0
        elif target_mode == "existing":
            session_id = str(body.get("session_id") or "").strip()
            if not session_id:
                raise HTTPException(400, detail={"code": "E_VALIDATION", "message": "请选择目标作品"})
            canvas_id = str(body.get("canvas_id") or "").strip()
            existing_doc = None
            if canvas_id:
                existing_doc = store.get(session_id, canvas_id, session_id)
            else:
                listed = store.list(session_id, session_id)
                if listed:
                    existing_doc = listed[0]
                    canvas_id = existing_doc["canvas_id"]
            if existing_doc is None:
                canvas_id = canvas_id or f"canvas-{uuid.uuid4().hex[:12]}"
                doc = {
                    "schema_version": 1,
                    "canvas_id": canvas_id,
                    "project_id": session_id,
                    "session_id": session_id,
                    "owner_scope": "single-user-local",
                    "revision": 0,
                    "nodes": [],
                    "edges": [],
                }
                expected_rev = 0
            else:
                doc = copy.deepcopy(existing_doc)
                expected_rev = int(doc["revision"])
        else:
            raise HTTPException(400, detail={"code": "E_VALIDATION", "message": "无效的目标画布模式"})

        # 计算摆放起点（落在现有节点右侧，纵向排列）
        existing_nodes = doc.get("nodes") or []
        base_x = 120.0
        if existing_nodes:
            max_x = max(float((n.get("position") or {}).get("x", 0)) for n in existing_nodes)
            base_x = max_x + 320.0

        added_ids: list[str] = []
        merge_single = bool(body.get("merge_into_single_node", len(items) > 1))
        if merge_single and len(items) > 1:
            results_list: list[dict[str, Any]] = []
            refs_all: list[str] = []
            first = items[0] if isinstance(items[0], dict) else {}
            for raw_item in items[:16]:
                if not isinstance(raw_item, dict):
                    continue
                mid = str(raw_item.get("media_id") or "").strip()
                kind = str(raw_item.get("kind") or "image").strip()
                model_label = str(raw_item.get("model_label") or "").strip()
                entry: dict[str, Any] = {
                    "kind": kind,
                    "media_id": mid,
                    "model_label": model_label,
                    "prompt": str(raw_item.get("prompt") or "").strip()[:280],
                    "created_at": now_iso(),
                }
                if mid:
                    entry["url"] = _signed_media_url(mid)
                    refs_all.append(mid)
                if raw_item.get("text"):
                    entry["text"] = str(raw_item["text"])[:4000]
                results_list.append(entry)
            if results_list:
                node_id = f"gen-node-{uuid.uuid4().hex[:10]}"
                fkind = str(first.get("kind") or "image")
                flabel = str(first.get("model_label") or "")
                ftitle = str(first.get("title") or "").strip() or (
                    f"{_kind_title(fkind)} · {flabel}" if flabel else _kind_title(fkind)
                )
                existing_nodes.append({
                    "id": node_id,
                    "type": "generation",
                    "position": {"x": round(base_x, 1), "y": 100.0},
                    "data": {
                        "title": ftitle[:80],
                        "description": str(first.get("prompt") or "")[:280],
                        "revision": 1,
                        "status": "ready",
                        "refs": refs_all,
                        "media": results_list[0],
                        "results": results_list,
                        "active_result_index": 0,
                    },
                })
                added_ids.append(node_id)
        else:
            for idx, raw_item in enumerate(items[:16]):
                if not isinstance(raw_item, dict):
                    continue
                mid = str(raw_item.get("media_id") or "").strip()
                kind = str(raw_item.get("kind") or "image").strip()
                prompt_text = str(raw_item.get("prompt") or "").strip()
                model_label = str(raw_item.get("model_label") or "").strip()
                node_title = str(raw_item.get("title") or "").strip() or (
                    f"{_kind_title(kind)} · {model_label}" if model_label else _kind_title(kind)
                )
                desc = prompt_text[:280] if prompt_text else str(raw_item.get("text") or "")[:280]
                refs = [mid] if mid else []
                node_id = f"gen-node-{uuid.uuid4().hex[:10]}"
                media_meta: dict[str, Any] = {
                    "kind": kind,
                    "media_id": mid,
                    "model_label": model_label,
                    "prompt": prompt_text[:280],
                    "created_at": now_iso(),
                }
                if mid:
                    media_meta["url"] = _signed_media_url(mid)
                if raw_item.get("text"):
                    media_meta["text"] = str(raw_item["text"])[:4000]
                existing_nodes.append({
                    "id": node_id,
                    "type": "generation",
                    "position": {"x": round(base_x, 1), "y": round(100.0 + idx * 260.0, 1)},
                    "data": {
                        "title": node_title[:80],
                        "description": desc,
                        "revision": 1,
                        "status": "ready",
                        "refs": refs,
                        "media": media_meta,
                        "results": [media_meta],
                        "active_result_index": 0,
                    },
                })
                added_ids.append(node_id)

        doc["nodes"] = existing_nodes
        saved = store.save(session_id, canvas_id, session_id, "single-user-local", expected_rev, doc)
        return {
            "session_id": session_id,
            "canvas_id": canvas_id,
            "revision": saved["revision"],
            "node_ids": added_ids,
        }

    return router
