# -*- coding: utf-8 -*-
"""插件化真实生成任务执行引擎（支持同步 / 异步轮询 / 渠道并发限流 / 防重扣费保护）。

架构约束：
1. 所有模型协议差异完全由 Node vm 纯函数 JS 插件（apiVersion: 1）翻译；
2. 宿主统一执行：渠道限流、同源凭证注入、`__fileRef` 本地文件解析、HTTP 拨号、
   `image_json` 大 base64 剥离、`binary` 响应直落盘、异步退避轮询与错误脱敏分类；
3. submit 读响应阶段超时绝不自动重发，标记为 `submit_unknown` 保护用户不被重复扣费。
"""
from __future__ import annotations

import base64
import copy
import http.client
import ipaddress
import json
import mimetypes
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .db import Database
from .plugin_sandbox import (
    PluginRegistry,
    _is_private_host,
    _normalize_origin,
    _redact_secrets,
    validate_and_materialize_request,
)
from .version import HTTP_USER_AGENT


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.DOTALL)
MAX_MEDIA_BYTES = 200 * 1024 * 1024
_ARTIFACT_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_ARTIFACT_REDIRECTS = 5

_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/aac": ".aac",
    "audio/mp4": ".m4a",
}


def _ext_for_mime(mime: str, fallback_kind: str = "") -> str:
    low = str(mime or "").split(";")[0].strip().lower()
    if low in _MIME_TO_EXT:
        return _MIME_TO_EXT[low]
    guessed = mimetypes.guess_extension(low) if low else None
    if guessed:
        return guessed
    if fallback_kind == "image":
        return ".png"
    if fallback_kind == "video":
        return ".mp4"
    if fallback_kind == "audio":
        return ".mp3"
    return ".bin"


def _media_type_of_mime(mime: str, fallback_kind: str = "") -> str:
    low = str(mime or "").split(";")[0].strip().lower()
    if low.startswith("image/"):
        return "image"
    if low.startswith("video/"):
        return "video"
    if low.startswith("audio/"):
        return "audio"
    if fallback_kind in ("image", "video", "audio"):
        return fallback_kind
    return "file"


def _artifact_origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or "%" in parsed.hostname or re.search(r"[\x00-\x20\x7f\\]", url)):
        raise ValueError("产物地址必须是无凭证的 HTTP 或 HTTPS URL")
    try:
        host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        parsed_port = parsed.port
        port = parsed_port if parsed_port is not None else (443 if parsed.scheme.lower() == "https" else 80)
    except (ValueError, UnicodeError):
        raise ValueError("产物地址格式无效") from None
    if not host or not 1 <= port <= 65535:
        raise ValueError("产物地址格式无效")
    return parsed.scheme.lower(), host, port


def _resolve_artifact_ip(host: str, port: int, *, allow_local: bool) -> str:
    try:
        literal = ipaddress.ip_address(host)
        candidates = [str(literal)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError(f"产物地址 DNS 解析失败：{host}") from exc
        candidates = list(dict.fromkeys(info[4][0].split("%", 1)[0] for info in infos))
    if not candidates:
        raise ValueError(f"产物地址没有可用 IP：{host}")

    for value in candidates:
        address = ipaddress.ip_address(value)
        special = (address.is_multicast or address.is_unspecified or address.is_reserved
                   or bool(getattr(address, "ipv4_mapped", None))
                   or bool(getattr(address, "sixtofour", None))
                   or bool(getattr(address, "teredo", None)))
        if special or (not address.is_global and not (allow_local and
                (address.is_private or address.is_loopback or address.is_link_local))):
            raise ValueError(f"产物下载地址被 SSRF 策略拒绝：{host}")
    return candidates[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, pinned_ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self.pinned_ip, self.port), self.timeout)
        peer_ip = str(ipaddress.ip_address(self.sock.getpeername()[0].split("%", 1)[0]))
        if peer_ip != str(ipaddress.ip_address(self.pinned_ip)):
            self.sock.close()
            raise OSError("产物下载连接地址与已校验 IP 不一致")


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, pinned_ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        raw = socket.create_connection((self.pinned_ip, self.port), self.timeout)
        peer_ip = str(ipaddress.ip_address(raw.getpeername()[0].split("%", 1)[0]))
        if peer_ip != str(ipaddress.ip_address(self.pinned_ip)):
            raw.close()
            raise OSError("产物下载连接地址与已校验 IP 不一致")
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _open_artifact_response(url: str, *, explicit_local_origin: tuple[str, str, int] | None):
    current = url
    visited: set[str] = set()
    initial_origin = _artifact_origin(url)
    local_origin_authorized = explicit_local_origin is not None and initial_origin == explicit_local_origin
    for hop in range(_MAX_ARTIFACT_REDIRECTS + 1):
        scheme, host, port = _artifact_origin(current)
        canonical_host = f"[{host}]" if ":" in host else host
        parsed = urllib.parse.urlsplit(current)
        authority = canonical_host + (f":{port}" if port != (443 if scheme == "https" else 80) else "")
        current = urllib.parse.urlunsplit((scheme, authority, parsed.path or "/", parsed.query, ""))
        if current in visited:
            raise ValueError("产物下载重定向形成循环")
        visited.add(current)
        current_origin = (scheme, host, port)
        local_hop = local_origin_authorized and current_origin == explicit_local_origin
        pinned_ip = _resolve_artifact_ip(host, port, allow_local=local_hop)
        connection_type = _PinnedHTTPSConnection if scheme == "https" else _PinnedHTTPConnection
        connection = connection_type(host, port, pinned_ip, timeout=120.0)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        try:
            connection.request("GET", target, headers={
                "Host": authority,
                "User-Agent": HTTP_USER_AGENT,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Connection": "close",
            })
            response = connection.getresponse()
        except BaseException:
            connection.close()
            raise
        if response.status in _ARTIFACT_REDIRECTS:
            location = response.getheader("Location")
            response.close()
            connection.close()
            if not location or hop == _MAX_ARTIFACT_REDIRECTS:
                raise ValueError("产物下载重定向缺少地址或超过上限")
            current = urllib.parse.urljoin(current, location)
            continue
        if not 200 <= response.status < 300:
            status = response.status
            response.close()
            connection.close()
            raise RuntimeError(f"产物下载返回 HTTP {status}")
        if response.getheader("Content-Encoding", "identity").strip().lower() not in ("", "identity"):
            response.close()
            connection.close()
            raise ValueError("产物下载不支持压缩传输")
        return current, connection, response
    raise ValueError("产物下载重定向超过上限")


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _normalize_origin(req.full_url) != _normalize_origin(newurl):
            raise urllib.error.HTTPError(
                req.full_url, code, "渠道请求禁止跨源重定向", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def estimate_generation_cost(model: dict[str, Any], input_data: dict[str, Any], count: int = 1) -> tuple[float, str]:
    """根据模型 pricing 配置（含 tiers 规格档位）估算单次提交的预估花费。"""
    pricing = model.get("pricing") if isinstance(model.get("pricing"), dict) else {}
    currency = str(pricing.get("currency") or "CNY").strip() or "CNY"
    billing = str(pricing.get("billing") or "per_call").strip()
    n = max(1, int(count or 1))

    # 先检查是否命中 tiers 档位
    matched_price: float | None = None
    tiers = pricing.get("tiers") if isinstance(pricing.get("tiers"), list) else []
    for tier in tiers:
        if not isinstance(tier, dict) or tier.get("on") is False:
            continue
        cond = tier.get("when") if isinstance(tier.get("when"), dict) else tier.get("match")
        if not isinstance(cond, dict) or not cond:
            continue
        ok = True
        for ck, cv in cond.items():
            # 映射常用字段别名
            actual = input_data.get(ck)
            if actual is None and ck == "ratio":
                actual = input_data.get("aspect_ratio")
            if actual is None and ck == "audio":
                actual = input_data.get("generate_audio")
            if str(actual).lower() != str(cv).lower():
                ok = False
                break
        if ok:
            raw_val = tier.get("price", tier.get("unit", tier.get("per_second")))
            try:
                matched_price = float(raw_val)
                break
            except (TypeError, ValueError):
                pass

    if billing == "per_second":
        rate = matched_price
        if rate is None:
            try:
                rate = float(pricing.get("per_second") or pricing.get("unit") or 0)
            except (TypeError, ValueError):
                rate = 0.0
        try:
            dur = float(input_data.get("duration") or input_data.get("seconds") or 5)
        except (TypeError, ValueError):
            dur = 5.0
        total = max(0.0, rate * max(1.0, dur) * n)
        return round(total, 4), currency

    if billing == "token":
        try:
            tin = float(pricing.get("token_in") or 0)
            tout = float(pricing.get("token_out") or 0)
        except (TypeError, ValueError):
            tin, tout = 0.0, 0.0
        # 粗估输入长度 + 默认 500 token 输出（每千 token 单价）
        prompt_len = len(str(input_data.get("prompt") or ""))
        est_in_k = max(0.1, prompt_len / 500.0)
        est_out_k = 0.5
        total = max(0.0, (tin * est_in_k + tout * est_out_k) * n)
        return round(total, 4), currency

    unit_price = matched_price
    if unit_price is None:
        try:
            unit_price = float(pricing.get("unit") or 0)
        except (TypeError, ValueError):
            unit_price = 0.0
    total = max(0.0, unit_price * n)
    return round(total, 4), currency


class _ChannelLimiter:
    """按渠道 rate_limit 维护并发与 RPS 闸门。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, int] = {}
        self._last_req_ts: dict[str, float] = {}
        self._cond = threading.Condition(self._lock)

    def acquire(self, channel_key: str, rate_limit: dict[str, Any], cancel_event: threading.Event) -> bool:
        max_conc = rate_limit.get("max_concurrency") or rate_limit.get("max_running")
        rps = rate_limit.get("rps")
        with self._cond:
            while True:
                if cancel_event.is_set():
                    return False
                cur = self._running.get(channel_key, 0)
                if max_conc and cur >= int(max_conc):
                    self._cond.wait(timeout=0.25)
                    continue
                if rps and int(rps) > 0:
                    min_gap = 1.0 / float(rps)
                    elapsed = time.monotonic() - self._last_req_ts.get(channel_key, 0.0)
                    if elapsed < min_gap:
                        self._cond.wait(timeout=min(0.25, min_gap - elapsed))
                        continue
                self._running[channel_key] = cur + 1
                self._last_req_ts[channel_key] = time.monotonic()
                return True

    def release(self, channel_key: str) -> None:
        with self._cond:
            cur = self._running.get(channel_key, 0)
            self._running[channel_key] = max(0, cur - 1)
            self._cond.notify_all()


class PluginJobExecutor:
    """后台插件任务执行器：驱动 `generation_plugin_jobs` 全生命周期并落盘产物。"""

    def __init__(
        self,
        db: Database,
        registry: PluginRegistry,
        data_dir: Path,
        *,
        max_workers: int = 8,
        allow_loopback: bool = True,
        poll_time_scale: float = 1.0,
    ) -> None:
        self.db = db
        self.registry = registry
        self.data_dir = Path(data_dir)
        self.allow_loopback = allow_loopback
        self.poll_time_scale = max(0.001, float(poll_time_scale))
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="jiuri-plugin-job")
        self._limiter = _ChannelLimiter()
        self._lock = threading.RLock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._shutdown = False
        self._recovery_hub_loader = None

    def set_recovery_hub_loader(self, loader) -> None:
        self._recovery_hub_loader = loader

    def recover_unfinished_jobs(self) -> dict[str, int]:
        """重新接管可判定安全的排队任务与已有上游任务号的轮询。"""
        if self.db.closed or self._recovery_hub_loader is None:
            return {"queued": 0, "submitted": 0, "unknown": 0}
        hub = self._recovery_hub_loader()
        channels = {str(row.get("key") or ""): row for row in hub.get("channels") or []}
        models = {str(row.get("key") or ""): row for row in hub.get("models") or []}
        rows = self.db.query(
            "SELECT j.*, r.input_json FROM generation_plugin_jobs j "
            "JOIN generation_records r ON r.record_id=j.record_id "
            "WHERE j.status IN ('queued','running') ORDER BY j.updated_at, j.job_id")
        counts = {"queued": 0, "submitted": 0, "unknown": 0}
        for row in rows:
            phase = str(row["submit_phase"] or "queued")
            job_id = str(row["job_id"])
            if phase in ("submitting", "submit_unknown"):
                stamp = now_iso()
                self.db.execute(
                    "UPDATE generation_plugin_jobs SET status='submit_unknown', submit_phase='submit_unknown', "
                    "error_class='submit_unknown', error_message=?, updated_at=?, finished_at=? WHERE job_id=?",
                    ("服务重启时上游提交结果未知，请核对上游平台后处理", stamp, stamp, job_id),
                )
                counts["unknown"] += 1
                continue
            if phase == "queued" and row["status"] == "running":
                prior_remote_id = str(row["remote_task_id"] or row["provider_task_id"] or "").strip()
                if prior_remote_id:
                    self.db.execute(
                        "UPDATE generation_plugin_jobs SET submit_phase='submitted', remote_task_id=?, "
                        "submitted_at=COALESCE(NULLIF(submitted_at,''), updated_at) WHERE job_id=?",
                        (prior_remote_id, job_id),
                    )
                    phase = "submitted"
                else:
                    stamp = now_iso()
                    self.db.execute(
                        "UPDATE generation_plugin_jobs SET status='submit_unknown', submit_phase='submit_unknown', "
                        "error_class='submit_unknown', error_message=?, updated_at=?, finished_at=? WHERE job_id=?",
                        ("旧版任务缺少上游任务号，服务重启后需核对上游平台", stamp, stamp, job_id),
                    )
                    counts["unknown"] += 1
                    continue
            channel = channels.get(str(row["channel_key"]))
            model = models.get(str(row["model_key"]))
            if not channel or not model:
                continue
            try:
                saved = json.loads(row["input_json"] or "{}")
                input_data = {k: v for k, v in saved.items() if k != "_ui_params"} if isinstance(saved, dict) else {}
            except (TypeError, ValueError):
                input_data = {}
            resume_task_id = ""
            resume_state = None
            if phase == "submitted":
                resume_task_id = str(row["remote_task_id"] or row["provider_task_id"] or "").strip()
                if not resume_task_id:
                    stamp = now_iso()
                    self.db.execute(
                        "UPDATE generation_plugin_jobs SET status='submit_unknown', submit_phase='submit_unknown', "
                        "error_class='submit_unknown', error_message=?, updated_at=?, finished_at=? WHERE job_id=?",
                        ("已提交任务缺少上游任务号，请核对上游平台", stamp, stamp, job_id),
                    )
                    counts["unknown"] += 1
                    continue
                try:
                    resume_state = json.loads(row["plugin_state_json"] or "null")
                except (TypeError, ValueError):
                    resume_state = None
                counts["submitted"] += 1
            else:
                counts["queued"] += 1
            self.enqueue(
                job_id=job_id,
                channel=channel,
                model=model,
                plugin_key=str(row["plugin_key"]),
                plugin_version=str(row["plugin_version"] or ""),
                input_data=input_data,
                resume_task_id=resume_task_id,
                resume_state=resume_state,
            )
        return counts

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            for ev in self._cancel_events.values():
                ev.set()
        self._pool.shutdown(wait=True, cancel_futures=True)

    # ---------------- 媒体落盘与检索 ----------------

    def media_root(self, role: str) -> Path:
        sub = "references" if role == "reference" else "outputs"
        day = datetime.now().strftime("%Y%m%d")
        root = self.data_dir / "generation_stream" / sub / day
        root.mkdir(parents=True, exist_ok=True)
        return root

    def save_media_bytes(
        self,
        *,
        data: bytes,
        role: str,
        mime: str,
        file_name: str = "",
        fallback_kind: str = "",
        source_url: str = "",
    ) -> dict[str, Any]:
        media_id = f"gm_{uuid.uuid4().hex[:16]}"
        clean_mime = str(mime or "").split(";")[0].strip().lower() or "application/octet-stream"
        ext = Path(file_name).suffix.lower() if file_name else ""
        if not ext or len(ext) > 8:
            ext = _ext_for_mime(clean_mime, fallback_kind)
        safe_name = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", Path(file_name).name) if file_name else f"{media_id}{ext}"
        if not safe_name.lower().endswith(ext):
            safe_name = f"{Path(safe_name).stem}{ext}"
        out_path = self.media_root(role) / f"{media_id}{ext}"
        out_path.write_bytes(data)
        media_type = _media_type_of_mime(clean_mime, fallback_kind)
        stamp = now_iso()
        if not self.db.closed:
            self.db.execute(
                "INSERT INTO generation_media_files(media_id,role,media_type,mime,file_name,path,size_bytes,source_url,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (media_id, role, media_type, clean_mime, safe_name, str(out_path), len(data), str(source_url or ""), stamp),
            )
        return {
            "media_id": media_id,
            "role": role,
            "media_type": media_type,
            "mime": clean_mime,
            "file_name": safe_name,
            "path": str(out_path),
            "size_bytes": len(data),
            "source_url": str(source_url or ""),
            "created_at": stamp,
        }

    def save_media_stream(
        self,
        *,
        stream,
        content_length: str | None,
        role: str,
        mime: str,
        file_name: str = "",
        fallback_kind: str = "",
        source_url: str = "",
    ) -> dict[str, Any]:
        expected_size = None
        if content_length not in (None, ""):
            value = str(content_length).strip()
            if not value.isascii() or not value.isdecimal():
                raise ValueError("产物 Content-Length 无效")
            expected_size = int(value)
            if expected_size > MAX_MEDIA_BYTES:
                raise ValueError(f"产物超过 {MAX_MEDIA_BYTES} 字节上限")

        media_id = f"gm_{uuid.uuid4().hex[:16]}"
        clean_mime = str(mime or "").split(";")[0].strip().lower() or "application/octet-stream"
        ext = Path(file_name).suffix.lower() if file_name else ""
        if not ext or len(ext) > 8:
            ext = _ext_for_mime(clean_mime, fallback_kind)
        safe_name = (re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", Path(file_name).name)
                     if file_name else f"{media_id}{ext}")
        if not safe_name.lower().endswith(ext):
            safe_name = f"{Path(safe_name).stem}{ext}"
        out_path = self.media_root(role) / f"{media_id}{ext}"
        part_path = out_path.with_name(out_path.name + ".part")
        size = 0
        try:
            with part_path.open("xb") as target:
                while True:
                    chunk = stream.read(min(64 * 1024, MAX_MEDIA_BYTES + 1 - size))
                    if not chunk:
                        if expected_size is not None and size != expected_size:
                            raise ValueError(
                                f"产物提前断流：声明 {expected_size} 字节，实际收到 {size} 字节")
                        break
                    size += len(chunk)
                    if size > MAX_MEDIA_BYTES:
                        raise ValueError(f"产物超过 {MAX_MEDIA_BYTES} 字节上限")
                    target.write(chunk)
            if expected_size is not None and size != expected_size:
                raise ValueError(f"产物提前断流：声明 {expected_size} 字节，实际收到 {size} 字节")
            os.replace(part_path, out_path)
            stamp = now_iso()
            media_type = _media_type_of_mime(clean_mime, fallback_kind)
            if not self.db.closed:
                self.db.execute(
                    "INSERT INTO generation_media_files(media_id,role,media_type,mime,file_name,path,size_bytes,source_url,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (media_id, role, media_type, clean_mime, safe_name, str(out_path), size,
                     str(source_url or ""), stamp),
                )
        except BaseException:
            part_path.unlink(missing_ok=True)
            out_path.unlink(missing_ok=True)
            raise
        return {
            "media_id": media_id,
            "role": role,
            "media_type": media_type,
            "mime": clean_mime,
            "file_name": safe_name,
            "path": str(out_path),
            "size_bytes": size,
            "source_url": str(source_url or ""),
            "created_at": stamp,
        }

    def _channel_local_origin(self, base_url: str) -> tuple[str, str, int] | None:
        if not self.allow_loopback:
            return None
        try:
            origin = _artifact_origin(base_url)
        except ValueError:
            return None
        if _is_private_host(origin[1]):
            return origin
        return None

    def _validate_channel_request_origin(self, req_spec: dict[str, Any], base_url: str) -> None:
        local_origin = self._channel_local_origin(base_url)
        if local_origin is None:
            return
        try:
            request_origin = _artifact_origin(str(req_spec.get("url") or ""))
        except ValueError as exc:
            raise ValueError("本地渠道请求地址无效") from exc
        if request_origin != local_origin:
            raise ValueError("本地渠道只允许请求已配置的精确 origin")

    def get_media(self, media_id: str) -> dict[str, Any] | None:
        if self.db.closed:
            return None
        row = self.db.query_one("SELECT * FROM generation_media_files WHERE media_id=?", (media_id,))
        return dict(row) if row else None

    # ---------------- 提交与取消 ----------------

    def enqueue(
        self,
        *,
        job_id: str,
        channel: dict[str, Any],
        model: dict[str, Any],
        plugin_key: str,
        plugin_version: str,
        input_data: dict[str, Any],
        resume_task_id: str = "",
        resume_state: Any = None,
    ) -> None:
        ev = threading.Event()
        with self._lock:
            if self._shutdown:
                return
            self._cancel_events[job_id] = ev
        self._pool.submit(
            self._run_job,
            job_id,
            copy.deepcopy(channel),
            copy.deepcopy(model),
            plugin_key,
            plugin_version,
            copy.deepcopy(input_data),
            ev,
            resume_task_id,
            copy.deepcopy(resume_state),
        )

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.get(job_id)
            if ev is not None:
                ev.set()
        if self.db.closed:
            return False
        row = self.db.query_one("SELECT status FROM generation_plugin_jobs WHERE job_id=?", (job_id,))
        if not row:
            return False
        if row["status"] in ("queued", "running"):
            stamp = now_iso()
            self.db.execute(
                "UPDATE generation_plugin_jobs SET status='cancelled', error_class='cancelled', "
                "error_message='已由用户取消', updated_at=?, finished_at=? WHERE job_id=? AND status IN ('queued','running')",
                (stamp, stamp, job_id),
            )
            return True
        return False

    # ---------------- 内部执行管线 ----------------

    def _update_job(self, job_id: str, **fields: Any) -> None:
        if self.db.closed:
            return
        if fields.get("status") in ("succeeded", "failed", "cancelled"):
            fields.setdefault("submit_phase", "done")
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [job_id]
        self.db.execute(f"UPDATE generation_plugin_jobs SET {cols} WHERE job_id=?", tuple(vals))

    def _build_media_resolver(self, input_data: dict[str, Any]):
        """把插件发出的 `{ __fileRef, as }` 或 multipart fileRef 解析为真实内容。"""
        ref_lookup: dict[str, dict[str, Any]] = {}
        for field in ("images", "videos", "audios"):
            items = input_data.get(field)
            if not isinstance(items, list):
                continue
            for idx, ref_id in enumerate(items):
                ref_str = str(ref_id or "").strip()
                if not ref_str:
                    continue
                rec = self.get_media(ref_str)
                if rec:
                    ref_lookup[ref_str] = rec
                    ref_lookup[f"input:{field}.{idx}"] = rec

        def resolver(ref: str, as_mode: str) -> Any:
            rec = ref_lookup.get(ref) or self.get_media(ref)
            if not rec:
                if ref.startswith(("http://", "https://", "data:")):
                    return ref
                raise ValueError(f"找不到参考素材：{ref}")
            fpath = Path(rec["path"])
            if not fpath.is_file():
                raise ValueError(f"参考素材文件缺失：{rec['file_name']}")
            raw = fpath.read_bytes()
            mime = rec.get("mime") or mimetypes.guess_type(fpath.name)[0] or "application/octet-stream"
            if as_mode == "multipart":
                return {"bytes": raw, "filename": rec.get("file_name") or fpath.name, "mime": mime}
            if as_mode == "base64":
                return base64.b64encode(raw).decode("ascii")
            if as_mode == "url" and rec.get("source_url", "").startswith(("http://", "https://")):
                return rec["source_url"]
            # 本地桌面端无公网回调地址时，url/dataUrl 均降级为标准 dataUrl，兼容主流中转站
            if len(raw) > 12 * 1024 * 1024:
                raise ValueError(f"本地参考文件过大（超过 12MB），请先压缩后再发给远端模型：{rec['file_name']}")
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

        return resolver

    def _http_execute(
        self,
        req_spec: dict[str, Any],
        *,
        kind: str,
        secrets: list[str],
        is_submit: bool = False,
        channel_base_url: str = "",
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        """发出单次 HTTP 请求，并处理 `binary` / `image_json` 落盘，返回 (resp_obj, saved_assets, binary_asset)。"""
        req = urllib.request.Request(
            req_spec["url"],
            data=req_spec["body"],
            headers=req_spec["headers"],
            method=req_spec["method"],
        )
        local_origin = self._channel_local_origin(channel_base_url) if channel_base_url else None
        if local_origin is not None:
            self._validate_channel_request_origin(req_spec, channel_base_url)
        binary_asset: dict[str, Any] | None = None
        try:
            opener = (urllib.request.build_opener(_SameOriginRedirectHandler())
                      if local_origin is not None else None)
            open_request = opener.open if opener else urllib.request.urlopen
            with open_request(req, timeout=req_spec["timeout"]) as resp:
                status = int(resp.status)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                binary_asset = None
                if 200 <= status < 300 and req_spec.get("response_type") == "binary":
                    ctype = resp_headers.get("content-type") or (
                        "video/mp4" if kind == "video" else "audio/mpeg" if kind == "audio" else "image/png")
                    binary_asset = self.save_media_stream(
                        stream=resp, content_length=resp_headers.get("content-length"),
                        role="output", mime=ctype, fallback_kind=kind,
                    )
                    raw_bytes = b""
                else:
                    raw_bytes = resp.read(MAX_MEDIA_BYTES)
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
            raw_bytes = exc.read(1024 * 1024) if exc.fp else b""
            exc.close()
        except (socket.timeout, TimeoutError) as exc:
            if is_submit:
                raise _SubmitTimeoutError(_redact_secrets(str(exc), secrets)) from exc
            raise
        except urllib.error.URLError as exc:
            if is_submit and isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise _SubmitTimeoutError(_redact_secrets(str(exc), secrets)) from exc
            raise

        response_type = req_spec.get("response_type") or "json"
        saved_assets: list[dict[str, Any]] = []
        if 200 <= status < 300 and response_type == "binary":
            saved = binary_asset
            if saved is None:
                raise RuntimeError("二进制产物没有完成保存校验")
            resp_obj = {
                "status": status,
                "headers": resp_headers,
                "body": None,
                "text": "",
                "asset": {"id": saved["media_id"], "mime": saved["mime"], "size": saved["size_bytes"]},
            }
            return resp_obj, saved_assets, binary_asset

        decoded = raw_bytes.decode("utf-8", "replace")
        parsed_body: Any = None
        try:
            parsed_body = json.loads(decoded)
        except Exception:  # noqa: BLE001
            parsed_body = None

        # image_json：把大体积 b64_json / dataUrl 提前剥离落盘，替换为受控 asset_index
        if 200 <= status < 300 and response_type == "image_json" and isinstance(parsed_body, dict):
            parsed_body = self._extract_inline_images(parsed_body, saved_assets, fallback_kind=kind)

        resp_obj = {
            "status": status,
            "headers": resp_headers,
            "body": parsed_body,
            "text": _redact_secrets(decoded[:8000], secrets),
        }
        return resp_obj, saved_assets, binary_asset

    def _extract_inline_images(self, body: dict[str, Any], saved_assets: list[dict[str, Any]], fallback_kind: str) -> dict[str, Any]:
        """兼容 OpenAI `data[].b64_json` 与 Gemini `candidates[].content.parts[].inlineData`。"""
        out = copy.deepcopy(body)
        if isinstance(out.get("data"), list):
            for item in out["data"]:
                if not isinstance(item, dict):
                    continue
                b64 = item.get("b64_json")
                if isinstance(b64, str) and len(b64) > 32:
                    mime = "image/png"
                    payload_b64 = b64
                    m = _DATA_URL_RE.match(b64)
                    if m:
                        mime, payload_b64 = m.group(1), m.group(2)
                    try:
                        raw = base64.b64decode(payload_b64)
                        rec = self.save_media_bytes(data=raw, role="output", mime=mime, fallback_kind=fallback_kind or "image")
                        item["asset_index"] = len(saved_assets)
                        item.pop("b64_json", None)
                        saved_assets.append(rec)
                    except Exception:  # noqa: BLE001
                        pass
                elif isinstance(item.get("url"), str) and item["url"].startswith("data:"):
                    m = _DATA_URL_RE.match(item["url"])
                    if m:
                        try:
                            raw = base64.b64decode(m.group(2))
                            rec = self.save_media_bytes(data=raw, role="output", mime=m.group(1), fallback_kind=fallback_kind or "image")
                            item["asset_index"] = len(saved_assets)
                            item.pop("url", None)
                            saved_assets.append(rec)
                        except Exception:  # noqa: BLE001
                            pass
        return out

    def _materialize_outputs(
        self,
        raw_outputs: list[Any],
        *,
        kind: str,
        saved_assets: list[dict[str, Any]],
        binary_asset: dict[str, Any] | None,
        secrets: list[str],
        channel_base_url: str = "",
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for entry in raw_outputs:
            if not isinstance(entry, dict):
                continue
            otype = str(entry.get("type") or "").strip().lower()

            if otype == "text" or ("text" in entry and not otype):
                results.append({
                    "kind": "text",
                    "text": str(entry.get("text") or ""),
                    "usage": entry.get("usage") if isinstance(entry.get("usage"), dict) else None,
                })
                continue

            if otype == "asset":
                rec = None
                if isinstance(entry.get("asset_index"), int) and 0 <= entry["asset_index"] < len(saved_assets):
                    rec = saved_assets[entry["asset_index"]]
                elif binary_asset is not None:
                    rec = binary_asset
                if rec:
                    results.append({
                        "kind": rec["media_type"],
                        "media_id": rec["media_id"],
                        "mime": rec["mime"],
                        "file_name": rec["file_name"],
                        "size_bytes": rec["size_bytes"],
                        "source_url": rec.get("source_url") or "",
                    })
                continue

            if otype == "dataurl" or (isinstance(entry.get("dataUrl"), str) and entry["dataUrl"].startswith("data:")):
                m = _DATA_URL_RE.match(str(entry.get("dataUrl") or ""))
                if m:
                    raw = base64.b64decode(m.group(2))
                    rec = self.save_media_bytes(data=raw, role="output", mime=m.group(1), fallback_kind=kind)
                    results.append({
                        "kind": rec["media_type"],
                        "media_id": rec["media_id"],
                        "mime": rec["mime"],
                        "file_name": rec["file_name"],
                        "size_bytes": rec["size_bytes"],
                        "source_url": "",
                    })
                continue

            if otype == "base64" and isinstance(entry.get("data"), str):
                mime = str(entry.get("mime") or ("image/png" if kind == "image" else "audio/mpeg" if kind == "audio" else "video/mp4"))
                raw = base64.b64decode(entry["data"])
                rec = self.save_media_bytes(data=raw, role="output", mime=mime, fallback_kind=kind)
                results.append({
                    "kind": rec["media_type"],
                    "media_id": rec["media_id"],
                    "mime": rec["mime"],
                    "file_name": rec["file_name"],
                    "size_bytes": rec["size_bytes"],
                    "source_url": "",
                })
                continue

            url = str(entry.get("url") or "").strip()
            if url.startswith(("http://", "https://")):
                rec = self._download_remote_output(
                    url,
                    fallback_mime=str(entry.get("mime") or ""),
                    fallback_kind=str(entry.get("media_type") or entry.get("kind") or kind),
                    secrets=secrets,
                    channel_base_url=channel_base_url,
                )
                results.append({
                    "kind": rec["media_type"],
                    "media_id": rec["media_id"],
                    "mime": rec["mime"],
                    "file_name": rec["file_name"],
                    "size_bytes": rec["size_bytes"],
                    "source_url": url,
                })
                continue

        return results

    def _download_remote_output(
        self, url: str, *, fallback_mime: str, fallback_kind: str, secrets: list[str],
        channel_base_url: str = "",
    ) -> dict[str, Any]:
        explicit_local_origin = self._channel_local_origin(channel_base_url) if channel_base_url else None
        try:
            _artifact_origin(url)
            final_url, connection, response = _open_artifact_response(
                url, explicit_local_origin=explicit_local_origin)
            try:
                ctype = response.getheader("Content-Type") or fallback_mime
                url_name = Path(urllib.parse.unquote(urllib.parse.urlsplit(final_url).path)).name
                return self.save_media_stream(
                    stream=response,
                    content_length=response.getheader("Content-Length"),
                    role="output",
                    mime=ctype or fallback_mime,
                    file_name=url_name,
                    fallback_kind=fallback_kind,
                    source_url=url,
                )
            finally:
                response.close()
                connection.close()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(_redact_secrets(f"下载产物失败：{exc}", secrets)) from exc

    def _classify_http_error(self, plugin: dict[str, Any], ctx: dict[str, Any], resp_obj: dict[str, Any], secrets: list[str]) -> tuple[str, str]:
        status = int(resp_obj.get("status") or 0)
        default_msg = f"上游返回 HTTP {status}"
        if "classifyError" in (plugin.get("hooks") or []):
            cls = self.registry.sandbox.invoke(plugin["code"], "classifyError", [ctx, resp_obj])
            if cls.get("ok") and isinstance(cls.get("result"), dict):
                r = cls["result"]
                err_cls = str(r.get("class") or "terminal")
                msg = _redact_secrets(str(r.get("message") or default_msg), secrets)
                return err_cls, msg[:600]
        body = resp_obj.get("body")
        if isinstance(body, dict):
            err_obj = body.get("error")
            msg = err_obj.get("message") if isinstance(err_obj, dict) else (body.get("message") or body.get("msg"))
            if msg:
                default_msg = _redact_secrets(str(msg), secrets)
        if status == 429 or status >= 500:
            return "retryable", default_msg[:600]
        return "terminal", default_msg[:600]

    def _run_job(
        self,
        job_id: str,
        channel: dict[str, Any],
        model: dict[str, Any],
        plugin_key: str,
        plugin_version: str,
        input_data: dict[str, Any],
        cancel_event: threading.Event,
        resume_task_id: str = "",
        resume_state: Any = None,
    ) -> None:
        channel_key = str(channel.get("key") or "")
        rate_limit = channel.get("rate_limit") if isinstance(channel.get("rate_limit"), dict) else {}
        acquired = False
        try:
            acquired = self._limiter.acquire(channel_key, rate_limit, cancel_event)
            if self._shutdown:
                return
            if not acquired or cancel_event.is_set():
                self._update_job(job_id, status="cancelled", error_class="cancelled", error_message="已取消", finished_at=now_iso())
                return

            plugin = self.registry.resolve(plugin_key, plugin_version)
            if not plugin:
                self._update_job(job_id, status="failed", error_class="terminal",
                                 error_message=f"找不到协议插件 {plugin_key}@{plugin_version or 'latest'}", finished_at=now_iso())
                return
            if not plugin.get("enabled", True):
                self._update_job(job_id, status="failed", error_class="terminal",
                                 error_message=f"协议插件 {plugin_key} 已停用", finished_at=now_iso())
                return

            self._update_job(job_id, **({"status": "running", "progress": 10, "started_at": now_iso()}
                                        if resume_task_id else {"progress": 5}))
            channel_base_url = str(channel.get("base_url") or "")

            auth = plugin["meta"].get("auth") or {"type": "none"}
            api_key = str(channel.get("api_key") or "")
            secret_key = str(channel.get("secret_key") or "")
            secrets = [api_key, secret_key]
            settings = copy.deepcopy((model.get("protocol") or {}).get("settings") or {})
            for sk, sdef in (plugin["meta"].get("channelSettings") or {}).items():
                if sk not in settings and "default" in sdef:
                    settings[sk] = sdef["default"]

            kind = str(model.get("kind") or plugin["kind"] or "")
            ctx: dict[str, Any] = {
                "task": {"id": job_id, "providerTaskId": resume_task_id, "state": resume_state},
                "model": {
                    "key": str(model.get("key") or ""),
                    "kind": kind,
                    "upstreamModel": str(model.get("upstream_model") or model.get("label") or ""),
                },
                "input": copy.deepcopy(input_data),
                "channel": {
                    "baseUrl": str(channel.get("base_url") or ""),
                    "settings": settings,
                },
                "prepared": None,
                "now": int(time.time()),
            }
            if auth.get("type") == "custom":
                creds = {"apiKey": api_key}
                if secret_key:
                    creds["secretKey"] = secret_key
                ctx["credentials"] = creds

            resolver = self._build_media_resolver(input_data)

            # 阶段 0（可选）：prepare
            hooks = set(plugin.get("hooks") or [])
            if not resume_task_id and "buildPrepareRequests" in hooks and "parsePrepareResponses" in hooks:
                prep_inv = self.registry.sandbox.invoke(plugin["code"], "buildPrepareRequests", [ctx])
                if not prep_inv.get("ok"):
                    raise RuntimeError(f"插件准备阶段失败：{prep_inv.get('error')}")
                prep_descs = prep_inv.get("result") or []
                if isinstance(prep_descs, list) and prep_descs:
                    prep_resps: list[dict[str, Any]] = []
                    for pdesc in prep_descs:
                        if cancel_event.is_set():
                            if self._shutdown:
                                return
                            self._update_job(job_id, status="cancelled", error_class="cancelled", error_message="已取消", finished_at=now_iso())
                            return
                        preq, _ = validate_and_materialize_request(
                            pdesc,
                            base_url=str(channel.get("base_url") or ""),
                            plugin_auth=auth,
                            api_key=api_key,
                            secret_key=secret_key,
                            channel_headers=channel.get("headers") or {},
                            media_resolver=resolver,
                            allow_loopback=self.allow_loopback,
                        )
                        channel_base_url = str(channel.get("base_url") or "")
                        self._validate_channel_request_origin(preq, channel_base_url)
                        presp, _, _ = self._http_execute(
                            preq, kind=kind, secrets=secrets, is_submit=False,
                            channel_base_url=channel_base_url)
                        prep_resps.append(presp)
                    parsed_prep = self.registry.sandbox.invoke(plugin["code"], "parsePrepareResponses", [ctx, prep_resps])
                    if not parsed_prep.get("ok"):
                        raise RuntimeError(f"插件准备响应解析失败：{parsed_prep.get('error')}")
                    ctx["prepared"] = parsed_prep.get("result")

            if not resume_task_id:
                # 阶段 1：submit
                ctx["now"] = int(time.time())
                sub_inv = self.registry.sandbox.invoke(plugin["code"], "buildSubmitRequest", [ctx])
                if not sub_inv.get("ok"):
                    raise RuntimeError(f"插件构造提交请求失败：{sub_inv.get('error')}")
                req_spec, _ = validate_and_materialize_request(
                    sub_inv.get("result"),
                    base_url=str(channel.get("base_url") or ""),
                    plugin_auth=auth,
                    api_key=api_key,
                    secret_key=secret_key,
                    channel_headers=channel.get("headers") or {},
                    media_resolver=resolver,
                    allow_loopback=self.allow_loopback,
                )
                self._validate_channel_request_origin(req_spec, channel_base_url)

                self._update_job(job_id, status="running", submit_phase="submitting")
                try:
                    resp_obj, saved_assets, binary_asset = self._http_execute(
                        req_spec, kind=kind, secrets=secrets, is_submit=True,
                        channel_base_url=channel_base_url)
                except _SubmitTimeoutError as exc:
                    self._update_job(
                        job_id,
                        status="submit_unknown",
                        submit_phase="submit_unknown",
                        error_class="submit_unknown",
                        error_message=f"上游提交响应超时（{exc}），为避免重复扣费已停止自动重发，请核对上游平台后再手动重试",
                        finished_at=now_iso(),
                    )
                    return
                except Exception as exc:  # noqa: BLE001
                    self._update_job(
                        job_id,
                        status="submit_unknown",
                        submit_phase="submit_unknown",
                        error_class="submit_unknown",
                        error_message=f"上游提交响应异常（{_redact_secrets(str(exc), secrets)}），请核对上游平台后处理",
                        finished_at=now_iso(),
                    )
                    return

                if not (200 <= resp_obj["status"] < 300):
                    ecls, emsg = self._classify_http_error(plugin, ctx, resp_obj, secrets)
                    self._update_job(job_id, status="failed", error_class=ecls, error_message=emsg, finished_at=now_iso())
                    return

                try:
                    parsed_sub = self.registry.sandbox.invoke(plugin["code"], "parseSubmitResponse", [ctx, resp_obj])
                except Exception as exc:  # noqa: BLE001
                    parsed_sub = {"ok": False, "error": str(exc)}
                if not parsed_sub.get("ok") or not isinstance(parsed_sub.get("result"), dict):
                    self._update_job(
                        job_id,
                        status="submit_unknown",
                        submit_phase="submit_unknown",
                        error_class="submit_unknown",
                        error_message=f"上游已响应但任务号解析失败，请核对上游平台（{_redact_secrets(str(parsed_sub.get('error') or ''), secrets)}）",
                        finished_at=now_iso(),
                    )
                    return
                sub_res = parsed_sub["result"]
                remote_task_id = str(sub_res.get("providerTaskId") or "").strip()
                remote_state = sub_res.get("state")
                self._update_job(
                    job_id,
                    submit_phase="submitted",
                    remote_task_id=remote_task_id or None,
                    provider_task_id=remote_task_id,
                    plugin_state_json=json.dumps(remote_state, ensure_ascii=False) if remote_state is not None else "",
                    submitted_at=now_iso(),
                )

                # 同步直出结果
                immediate = sub_res.get("immediate")
                if isinstance(immediate, dict):
                    istatus = str(immediate.get("status") or "").lower()
                    if istatus == "succeeded":
                        outputs = self._materialize_outputs(
                            immediate.get("outputs") or [],
                            kind=kind,
                            saved_assets=saved_assets,
                            binary_asset=binary_asset,
                            secrets=secrets,
                            channel_base_url=channel_base_url,
                        )
                        if not outputs:
                            self._update_job(job_id, status="failed", error_class="terminal",
                                             error_message="上游返回成功但未产出任何可用结果", finished_at=now_iso())
                            return
                        self._update_job(
                            job_id,
                            status="succeeded",
                            progress=100,
                            outputs_json=json.dumps(outputs, ensure_ascii=False),
                            finished_at=now_iso(),
                        )
                        return
                    err = immediate.get("error") if isinstance(immediate.get("error"), dict) else {}
                    self._update_job(
                        job_id,
                        status="failed",
                        error_class=str(err.get("class") or "terminal"),
                        error_message=_redact_secrets(str(err.get("message") or "上游任务失败"), secrets)[:600],
                        finished_at=now_iso(),
                    )
                    return

            # 异步轮询
            provider_task_id = resume_task_id or str(sub_res.get("providerTaskId") or "").strip()
            if not provider_task_id:
                raise RuntimeError("异步插件未返回 providerTaskId")
            ctx["task"]["providerTaskId"] = provider_task_id
            if not resume_task_id:
                ctx["task"]["state"] = sub_res.get("state")
            self._update_job(job_id, progress=10, provider_task_id=provider_task_id,
                             submit_phase="submitted", remote_task_id=provider_task_id,
                             plugin_state_json=json.dumps(ctx["task"]["state"], ensure_ascii=False)
                             if ctx["task"]["state"] is not None else "")

            poll_meta = plugin["meta"].get("poll") if isinstance(plugin["meta"].get("poll"), dict) else {}
            first_delay = float(poll_meta.get("firstDelay") or 3.0) * self.poll_time_scale
            base_interval = float(poll_meta.get("interval") or 4.0) * self.poll_time_scale
            max_interval = float(poll_meta.get("maxInterval") or 20.0) * self.poll_time_scale
            max_wait = float(poll_meta.get("timeout") or 1800.0)
            deadline = time.monotonic() + max_wait

            next_sleep = max(0.02, first_delay)
            consecutive_net_err = 0
            while time.monotonic() < deadline:
                if cancel_event.wait(timeout=next_sleep):
                    if self._shutdown:
                        return
                    self._try_remote_cancel(plugin, ctx, channel, auth, api_key, secret_key, resolver)
                    self._update_job(job_id, status="cancelled", error_class="cancelled", error_message="已由用户取消", finished_at=now_iso())
                    return
                if self._shutdown:
                    return

                ctx["now"] = int(time.time())
                q_inv = self.registry.sandbox.invoke(plugin["code"], "buildQueryRequest", [ctx])
                if not q_inv.get("ok"):
                    raise RuntimeError(f"插件构造查询请求失败：{q_inv.get('error')}")
                q_spec, _ = validate_and_materialize_request(
                    q_inv.get("result"),
                    base_url=str(channel.get("base_url") or ""),
                    plugin_auth=auth,
                    api_key=api_key,
                    secret_key=secret_key,
                    channel_headers=channel.get("headers") or {},
                    media_resolver=resolver,
                    allow_loopback=self.allow_loopback,
                )
                self._validate_channel_request_origin(q_spec, channel_base_url)

                try:
                    q_resp, q_saved, q_bin = self._http_execute(
                        q_spec, kind=kind, secrets=secrets, is_submit=False,
                        channel_base_url=channel_base_url)
                    consecutive_net_err = 0
                except Exception as exc:  # noqa: BLE001
                    consecutive_net_err += 1
                    if consecutive_net_err >= 5:
                        raise RuntimeError(f"轮询连续网络异常：{exc}") from exc
                    next_sleep = min(max_interval, base_interval * (1.5 ** consecutive_net_err))
                    continue

                if not (200 <= q_resp["status"] < 300):
                    ecls, emsg = self._classify_http_error(plugin, ctx, q_resp, secrets)
                    if ecls == "retryable" and consecutive_net_err < 5:
                        consecutive_net_err += 1
                        next_sleep = min(max_interval, base_interval * 1.5)
                        continue
                    self._update_job(job_id, status="failed", error_class=ecls, error_message=emsg, finished_at=now_iso())
                    return

                parsed_q = self.registry.sandbox.invoke(plugin["code"], "parseQueryResponse", [ctx, q_resp])
                if not parsed_q.get("ok") or not isinstance(parsed_q.get("result"), dict):
                    raise RuntimeError(f"插件解析轮询响应失败：{parsed_q.get('error')}")
                q_res = parsed_q["result"]
                if "state" in q_res:
                    ctx["task"]["state"] = q_res["state"]
                q_status = str(q_res.get("status") or "running").lower()

                if q_status == "succeeded":
                    outputs = self._materialize_outputs(
                        q_res.get("outputs") or [],
                        kind=kind,
                        saved_assets=q_saved,
                        binary_asset=q_bin,
                        secrets=secrets,
                        channel_base_url=channel_base_url,
                    )
                    if not outputs:
                        self._update_job(job_id, status="failed", error_class="terminal",
                                         error_message="上游任务完成但未产出可下载内容", finished_at=now_iso())
                        return
                    self._update_job(
                        job_id,
                        status="succeeded",
                        progress=100,
                        outputs_json=json.dumps(outputs, ensure_ascii=False),
                        plugin_state_json=json.dumps(ctx["task"]["state"], ensure_ascii=False) if ctx["task"]["state"] is not None else "",
                        finished_at=now_iso(),
                    )
                    return

                if q_status == "failed":
                    err = q_res.get("error") if isinstance(q_res.get("error"), dict) else {}
                    self._update_job(
                        job_id,
                        status="failed",
                        error_class=str(err.get("class") or "terminal"),
                        error_message=_redact_secrets(str(err.get("message") or "上游任务执行失败"), secrets)[:600],
                        finished_at=now_iso(),
                    )
                    return

                # 仍在进行中：更新进度，若 state.ready 标记已就绪（如 new-api-video 拉 /content）立即下一拍执行
                prog = q_res.get("progress")
                patch: dict[str, Any] = {
                    "plugin_state_json": json.dumps(ctx["task"]["state"], ensure_ascii=False) if ctx["task"]["state"] is not None else "",
                }
                if isinstance(prog, (int, float)):
                    patch["progress"] = max(5, min(99, int(prog)))
                self._update_job(job_id, **patch)
                if isinstance(ctx["task"]["state"], dict) and ctx["task"]["state"].get("ready"):
                    next_sleep = 0.05
                else:
                    next_sleep = max(0.02, min(max_interval, base_interval))

            self._update_job(
                job_id,
                status="failed",
                error_class="timeout",
                error_message="任务等待上游完成超时",
                finished_at=now_iso(),
            )
        except Exception as exc:  # noqa: BLE001
            secrets = [str(channel.get("api_key") or ""), str(channel.get("secret_key") or "")]
            self._update_job(
                job_id,
                status="failed",
                error_class="terminal",
                error_message=_redact_secrets(str(exc), secrets)[:600],
                finished_at=now_iso(),
            )
        finally:
            if acquired:
                self._limiter.release(channel_key)
            with self._lock:
                self._cancel_events.pop(job_id, None)

    def _try_remote_cancel(
        self,
        plugin: dict[str, Any],
        ctx: dict[str, Any],
        channel: dict[str, Any],
        auth: dict[str, Any],
        api_key: str,
        secret_key: str,
        resolver,
    ) -> None:
        if "buildCancelRequest" not in (plugin.get("hooks") or []):
            return
        try:
            c_inv = self.registry.sandbox.invoke(plugin["code"], "buildCancelRequest", [ctx])
            if not c_inv.get("ok") or not c_inv.get("result"):
                return
            c_spec, _ = validate_and_materialize_request(
                c_inv["result"],
                base_url=str(channel.get("base_url") or ""),
                plugin_auth=auth,
                api_key=api_key,
                secret_key=secret_key,
                channel_headers=channel.get("headers") or {},
                media_resolver=resolver,
                allow_loopback=self.allow_loopback,
            )
            channel_base_url = str(channel.get("base_url") or "")
            self._validate_channel_request_origin(c_spec, channel_base_url)
            req = urllib.request.Request(c_spec["url"], data=c_spec["body"], headers=c_spec["headers"], method=c_spec["method"])
            local_origin = self._channel_local_origin(channel_base_url)
            opener = (urllib.request.build_opener(_SameOriginRedirectHandler())
                      if local_origin is not None else None)
            open_request = opener.open if opener else urllib.request.urlopen
            with open_request(req, timeout=10.0):
                pass
        except Exception:  # noqa: BLE001 - 远端取消尽力而为
            pass


class _SubmitTimeoutError(TimeoutError):
    """区分提交阶段读超时（可能已扣费）与其他网络错误。"""
