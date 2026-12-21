# -*- coding: utf-8 -*-
"""模型协议 JS 插件沙箱宿主与注册中心（契约 apiVersion: 1）。

职责：
1. 自动探测 Node.js 运行时（优先系统 node，打包安装版无缝复用同层 `jiuri-shell.exe` + `ELECTRON_RUN_AS_NODE=1`，零体积增量）；
2. 管理常驻零权限 Node `vm` 沙箱子进程（单次编译/调用超时保护，崩溃自动重建）；
3. 加载内置 `backend/plugins/*.js` 与用户自定义上传的 `.js` 插件，维护版本号与启停状态；
4. 安全执行插件返回的 `RequestDesc`：
   - 严格校验 method / path / url / headers，拦截 SSRF；
   - 仅在目标地址与渠道 `base_url` 同源（协议+主机+端口一致）时注入凭证与渠道自定义请求头；
   - 递归替换 `{ "__fileRef": "input:images.0", "as": "url"|"base64"|"dataUrl" }`；
   - 记录完整脱敏后的 HTTP 追踪（trace）用于「测试模型」。
"""
from __future__ import annotations

import base64
import copy
import hashlib
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .version import HTTP_USER_AGENT

FORBIDDEN_PLUGIN_HEADERS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "upgrade",
}
ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)?$")
HEADER_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def _semver_tuple(version: str) -> tuple[int, int, int, int] | None:
    m = SEMVER_RE.match(str(version or "").strip())
    if not m:
        return None
    has_pre = 0 if "-" in version else 1
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), has_pre)


def _next_patch_version(versions: list[str]) -> str:
    parsed = [(v, _semver_tuple(v)) for v in versions]
    valid = [item for item in parsed if item[1] is not None]
    if not valid:
        return "1.0.0"
    valid.sort(key=lambda item: item[1])  # type: ignore[arg-type]
    top = valid[-1][1]
    assert top is not None
    return f"{top[0]}.{top[1]}.{top[2] + 1}"


def _resolve_bundled_dir(relative: str) -> Path:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / relative)
    here = Path(__file__).resolve()
    # backend/jiuri/plugin_sandbox.py -> repo root = parents[2], backend = parents[1]
    candidates.append(here.parents[1] / relative)
    candidates.append(here.parents[2] / relative)
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def resolve_runner_script() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / "jiuri" / "plugin_sandbox_runner.cjs"
        if p.is_file():
            return p
    return Path(__file__).resolve().with_name("plugin_sandbox_runner.cjs")


def resolve_builtin_plugins_dir() -> Path:
    for rel in ("plugins", "backend/plugins"):
        d = _resolve_bundled_dir(rel)
        if d.is_dir():
            return d
    return Path(__file__).resolve().parents[1] / "plugins"


def resolve_node_command() -> tuple[list[str], dict[str, str], str]:
    """返回 (argv 前缀, 额外环境变量, 运行时来源描述)。"""
    override = str(os.environ.get("JIURI_NODE_EXE") or "").strip()
    if override and Path(override).is_file():
        return [override], {}, f"env:{override}"

    sys_node = shutil.which("node")
    if sys_node:
        return [sys_node], {}, f"system:{sys_node}"

    # 打包版安装结构：<installDir>/jiuri-shell.exe 与 <installDir>/resources/backend/jiuri-backend.exe
    exe_path = Path(sys.executable).resolve()
    candidates = [
        exe_path.parents[2] / "jiuri-shell.exe" if len(exe_path.parents) >= 3 else None,
        exe_path.parents[3] / "jiuri-shell.exe" if len(exe_path.parents) >= 4 else None,
        Path(__file__).resolve().parents[2] / "desktop" / "electron" / "node_modules" / "electron" / "dist" / "electron.exe",
    ]
    for cand in candidates:
        if cand and cand.is_file():
            return [str(cand)], {"ELECTRON_RUN_AS_NODE": "1"}, f"electron-as-node:{cand.name}"

    raise RuntimeError("未找到 Node.js 运行时（既无系统 node，也无随包 Electron 运行时），无法运行 JS 协议插件沙箱")


def _plugin_child_environment(argv: list[str], extra_env: dict[str, str]) -> dict[str, str]:
    """为插件运行器构造最小 Node 环境，业务凭据与应用环境不向子进程传播。"""
    env: dict[str, str] = {"NODE_NO_WARNINGS": "1"}
    path_dirs: list[str] = []

    executable = str(argv[0] if argv else "").strip()
    if executable:
        try:
            path_dirs.append(str(Path(executable).resolve().parent))
        except OSError:
            pass

    if os.name == "nt":
        system_root = str(os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows")
        env["SYSTEMROOT"] = system_root
        env["WINDIR"] = system_root
        env["COMSPEC"] = str(os.environ.get("COMSPEC") or str(Path(system_root) / "System32" / "cmd.exe"))
        env["PATHEXT"] = str(os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD")
        path_dirs.extend((str(Path(system_root) / "System32"), system_root))
        temp_dir = str(os.environ.get("TEMP") or os.environ.get("TMP") or tempfile.gettempdir())
        env["TEMP"] = temp_dir
        env["TMP"] = str(os.environ.get("TMP") or temp_dir)
    else:
        path_dirs.extend(("/usr/bin", "/bin", "/usr/local/bin"))
        temp_dir = str(os.environ.get("TMPDIR") or tempfile.gettempdir())
        env["TMPDIR"] = temp_dir

    # Resolve/dedupe without inheriting arbitrary PATH entries from the desktop process.
    unique_paths: list[str] = []
    seen: set[str] = set()
    for item in path_dirs:
        normalized = os.path.normcase(os.path.abspath(item))
        if normalized not in seen:
            unique_paths.append(item)
            seen.add(normalized)
    env["PATH"] = os.pathsep.join(unique_paths)

    # Only runtime control variables selected by resolve_node_command may pass through.
    if extra_env.get("ELECTRON_RUN_AS_NODE") == "1":
        env["ELECTRON_RUN_AS_NODE"] = "1"
    return env


class PluginSandboxClient:
    """管理常驻 QuickJS/Wasm 沙箱子进程（线程安全，崩溃自动重拉）。"""

    def __init__(self, runner_script: Path | None = None):
        self.runner_script = runner_script or resolve_runner_script()
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._runtime_source = ""
        self._node_version = ""

    def status(self) -> dict[str, Any]:
        try:
            res = self._call({"op": "ping"}, timeout=5.0)
            return {
                "ready": bool(res.get("ok")),
                "node_version": str(res.get("nodeVersion") or self._node_version),
                "runtime": self._runtime_source,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ready": False, "error": str(exc), "runtime": self._runtime_source}

    def _ensure_proc(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        argv, extra_env, source = resolve_node_command()
        if not self.runner_script.is_file():
            raise RuntimeError(f"缺少插件沙箱执行脚本: {self.runner_script}")
        env = _plugin_child_environment(argv, extra_env)
        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        self._proc = subprocess.Popen(
            [*argv, str(self.runner_script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=creationflags,
        )
        self._runtime_source = source
        return self._proc

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                        proc.wait(timeout=1)
                    except Exception:  # noqa: BLE001
                        pass
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:  # noqa: BLE001
                            pass

    def _call(self, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
        with self._lock:
            req_id = uuid.uuid4().hex[:12]
            body = json.dumps({"id": req_id, **payload}, ensure_ascii=False)
            for attempt in range(2):
                proc = self._ensure_proc()
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    proc.stdin.write(body + "\n")
                    proc.stdin.flush()
                except OSError:
                    self.close()
                    if attempt == 0:
                        continue
                    raise RuntimeError("插件沙箱管道写入失败") from None

                result_holder: dict[str, Any] = {}
                err_holder: list[BaseException] = []

                def _read_line() -> None:
                    try:
                        line = proc.stdout.readline()  # type: ignore[union-attr]
                        result_holder["line"] = line
                    except BaseException as exc:  # noqa: BLE001
                        err_holder.append(exc)

                reader = threading.Thread(target=_read_line, daemon=True)
                reader.start()
                reader.join(timeout=timeout)
                if reader.is_alive():
                    self.close()
                    raise TimeoutError("插件沙箱调用超时")
                if err_holder:
                    self.close()
                    raise RuntimeError(f"插件沙箱读取失败: {err_holder[0]}")
                line = str(result_holder.get("line") or "").strip()
                if not line:
                    self.close()
                    if attempt == 0:
                        continue
                    raise RuntimeError("插件沙箱进程意外退出")
                parsed = json.loads(line)
                if parsed.get("nodeVersion"):
                    self._node_version = str(parsed["nodeVersion"])
                return parsed
            raise RuntimeError("插件沙箱不可用")

    def inspect(self, code: str) -> dict[str, Any]:
        return self._call({"op": "inspect", "code": code}, timeout=5.0)

    def invoke(self, code: str, hook: str, args: list[Any]) -> dict[str, Any]:
        return self._call({"op": "invoke", "code": code, "hook": hook, "args": args}, timeout=5.0)


def _normalize_origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def _is_private_host(hostname: str) -> bool:
    h = (hostname or "").strip().lower()
    if not h:
        return True
    if h in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(h, None)
        for info in infos:
            addr = info[4][0]
            ip = ipaddress.ip_address(addr)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
                return True
    except OSError:
        # DNS 解析失败在真实拨号时报错，不在这里误判内网
        return False
    return False


def _replace_file_refs(value: Any, media_resolver) -> Any:
    if isinstance(value, dict):
        if "__fileRef" in value and len(value) <= 3:
            ref = str(value.get("__fileRef") or "")
            as_mode = str(value.get("as") or "url")
            return media_resolver(ref, as_mode)
        return {k: _replace_file_refs(v, media_resolver) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_file_refs(item, media_resolver) for item in value]
    return value


def _redact_secrets(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for sec in secrets:
        s = str(sec or "").strip()
        if len(s) >= 4:
            out = out.replace(s, "***")
    return out


class PluginRegistry:
    """内置 + 用户自定义 JS 协议插件仓库。"""

    def __init__(self, data_dir: Path, sandbox: PluginSandboxClient | None = None,
                 builtin_dir: Path | None = None):
        self.data_dir = Path(data_dir)
        self.user_dir = self.data_dir / "plugins"
        self.state_file = self.user_dir / "registry.json"
        self.builtin_dir = builtin_dir or resolve_builtin_plugins_dir()
        self.sandbox = sandbox or PluginSandboxClient()
        self._lock = threading.RLock()
        self._builtin_cache: dict[str, dict[str, Any]] = {}
        self._loaded = False

    def _read_state(self) -> dict[str, Any]:
        if self.state_file.is_file():
            try:
                raw = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("disabled", [])
                    raw.setdefault("custom", {})
                    return raw
            except Exception:  # noqa: BLE001
                pass
        return {"disabled": [], "custom": {}}

    def _write_state(self, state: dict[str, Any]) -> None:
        self.user_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _ensure_builtins(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            loaded: dict[str, dict[str, Any]] = {}
            if self.builtin_dir.is_dir():
                for js_file in sorted(self.builtin_dir.glob("*.js")):
                    try:
                        code = js_file.read_text(encoding="utf-8")
                        sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
                        info = self.sandbox.inspect(code)
                        if not info.get("ok") or not info.get("meta"):
                            continue
                        meta = info["meta"]
                        key = str(meta["key"])
                        ver = str(meta.get("version") or "1.0.0")
                        loaded[key] = {
                            "key": key,
                            "builtin": True,
                            "filename": js_file.name,
                            "versions": [
                                {
                                    "version": ver,
                                    "sha256": sha,
                                    "meta": meta,
                                    "kind": info.get("kind") or "",
                                    "mode": info.get("mode") or "",
                                    "hooks": info.get("hooks") or [],
                                    "code": code,
                                    "builtin": True,
                                }
                            ],
                        }
                    except Exception:  # noqa: BLE001
                        continue
            self._builtin_cache = loaded
            self._loaded = True

    def _all_entries(self) -> dict[str, dict[str, Any]]:
        self._ensure_builtins()
        state = self._read_state()
        disabled = set(state.get("disabled") or [])
        merged: dict[str, dict[str, Any]] = {}
        for key, item in self._builtin_cache.items():
            merged[key] = {
                "key": key,
                "builtin": True,
                "enabled": key not in disabled,
                "versions": list(item["versions"]),
            }
        for key, custom in (state.get("custom") or {}).items():
            if not isinstance(custom, dict):
                continue
            versions = list(merged[key]["versions"]) if key in merged else []
            for v in custom.get("versions") or []:
                code_path = self.user_dir / key / f"{v['version']}.js"
                if not code_path.is_file():
                    continue
                code = code_path.read_text(encoding="utf-8")
                versions.append({
                    "version": v["version"],
                    "sha256": v["sha256"],
                    "meta": v["meta"],
                    "kind": v.get("kind") or "",
                    "mode": v.get("mode") or "",
                    "hooks": v.get("hooks") or [],
                    "code": code,
                    "builtin": False,
                    "created_at": v.get("created_at") or "",
                })
            if versions:
                versions.sort(key=lambda x: _semver_tuple(x["version"]) or (0, 0, 0, 0))
                merged[key] = {
                    "key": key,
                    "builtin": key in self._builtin_cache,
                    "enabled": key not in disabled,
                    "versions": versions,
                }
        return merged

    def list_public(self) -> list[dict[str, Any]]:
        entries = self._all_entries()
        out: list[dict[str, Any]] = []
        for key in sorted(entries.keys()):
            entry = entries[key]
            latest = entry["versions"][-1]
            meta = latest["meta"]
            ep = (meta.get("endpoints") or {}).get(latest["kind"]) or {}
            out.append({
                "key": key,
                "name": meta.get("name") or key,
                "description": meta.get("description") or "",
                "vendor": meta.get("vendor") or "",
                "kind": latest["kind"],
                "mode": latest["mode"],
                "method": str(ep.get("method") or "POST").upper(),
                "path": str(ep.get("path") or ""),
                "auth": meta.get("auth") or {"type": "none"},
                "channel_settings": meta.get("channelSettings") or {},
                "poll": meta.get("poll") or None,
                "latest_version": latest["version"],
                "builtin": entry["builtin"],
                "enabled": entry["enabled"],
                "versions": [
                    {
                        "version": v["version"],
                        "sha256": v["sha256"],
                        "builtin": bool(v.get("builtin")),
                        "kind": v["kind"],
                        "mode": v["mode"],
                        "auth": (v["meta"].get("auth") or {"type": "none"}),
                        "channel_settings": (v["meta"].get("channelSettings") or {}),
                        "method": str(((v["meta"].get("endpoints") or {}).get(v["kind"]) or {}).get("method") or "POST").upper(),
                        "path": str(((v["meta"].get("endpoints") or {}).get(v["kind"]) or {}).get("path") or ""),
                        "description": v["meta"].get("description") or "",
                    }
                    for v in reversed(entry["versions"])
                ],
            })
        return out

    def resolve(self, key: str, version: str = "") -> dict[str, Any] | None:
        entry = self._all_entries().get(key)
        if not entry:
            return None
        if version:
            for v in entry["versions"]:
                if v["version"] == version:
                    return {**v, "enabled": entry["enabled"], "key": key}
            return None
        latest = entry["versions"][-1]
        return {**latest, "enabled": entry["enabled"], "key": key}

    def inspect_code(self, code: str) -> dict[str, Any]:
        return self.sandbox.inspect(code)

    def upload(self, code: str) -> dict[str, Any]:
        report = self.sandbox.inspect(code)
        if not report.get("ok"):
            return {"ok": False, "issues": report.get("issues") or [{"path": "plugin", "message": report.get("error") or "预检未通过"}]}
        meta = copy.deepcopy(report["meta"])
        key = str(meta["key"])
        sha = hashlib.sha256(code.encode("utf-8")).hexdigest()

        with self._lock:
            existing = self._all_entries().get(key)
            existing_versions = existing["versions"] if existing else []
            for v in existing_versions:
                if v["sha256"] == sha:
                    return {"ok": False, "issues": [{"path": "code", "message": f"与已有版本 v{v['version']} 代码完全相同，无需重复上传"}]}

            requested = str(meta.get("version") or "").strip()
            existing_ver_names = [v["version"] for v in existing_versions]
            req_tuple = _semver_tuple(requested)
            max_tuple = max((_semver_tuple(v) or (0, 0, 0, 0) for v in existing_ver_names), default=None)

            if not existing_versions:
                final_version = requested if req_tuple and len(requested) <= 32 else "1.0.0"
            elif req_tuple and len(requested) <= 32 and requested not in existing_ver_names and (max_tuple is None or req_tuple > max_tuple):
                final_version = requested
            else:
                final_version = _next_patch_version(existing_ver_names)

            meta["version"] = final_version
            plugin_dir = self.user_dir / key
            plugin_dir.mkdir(parents=True, exist_ok=True)
            (plugin_dir / f"{final_version}.js").write_text(code, encoding="utf-8")

            state = self._read_state()
            custom_entry = state["custom"].setdefault(key, {"versions": []})
            custom_entry["versions"].append({
                "version": final_version,
                "sha256": sha,
                "meta": meta,
                "kind": report.get("kind") or "",
                "mode": report.get("mode") or "",
                "hooks": report.get("hooks") or [],
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            self._write_state(state)

        return {
            "ok": True,
            "key": key,
            "version": final_version,
            "sha256": sha,
            "warnings": report.get("warnings") or [],
        }

    def set_enabled(self, key: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            if key not in self._all_entries():
                raise KeyError(f"协议插件不存在: {key}")
            state = self._read_state()
            disabled = set(state.get("disabled") or [])
            if enabled:
                disabled.discard(key)
            else:
                disabled.add(key)
            state["disabled"] = sorted(disabled)
            self._write_state(state)
            return {"key": key, "enabled": enabled}

    def delete_custom(self, key: str) -> dict[str, Any]:
        with self._lock:
            self._ensure_builtins()
            if key in self._builtin_cache:
                raise ValueError("内置协议插件不能删除，只能停用")
            state = self._read_state()
            if key not in (state.get("custom") or {}):
                raise KeyError(f"自定义插件不存在: {key}")
            state["custom"].pop(key, None)
            state["disabled"] = [k for k in (state.get("disabled") or []) if k != key]
            self._write_state(state)
            shutil.rmtree(self.user_dir / key, ignore_errors=True)
            return {"deleted": key}


def validate_and_materialize_request(
    desc: dict[str, Any],
    *,
    base_url: str,
    plugin_auth: dict[str, Any],
    api_key: str,
    secret_key: str,
    channel_headers: dict[str, str],
    media_resolver=None,
    allow_loopback: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """校验插件返回的 RequestDesc 并组装出实际可发出的请求描述 + 脱敏预览。"""
    if not isinstance(desc, dict):
        raise ValueError("插件必须返回请求描述对象")
    method = str(desc.get("method") or "POST").upper()
    if method not in ALLOWED_METHODS:
        raise ValueError(f"不支持的 HTTP 方法: {method}")

    rel_path = desc.get("path")
    abs_url = desc.get("url")
    if bool(rel_path) == bool(abs_url):
        raise ValueError("请求描述必须且只能提供 path 或 url 之一")

    clean_base = str(base_url or "").strip().rstrip("/")
    if rel_path:
        path_str = str(rel_path)
        if not path_str.startswith("/") or path_str.startswith("//") or "/.." in path_str or "\\.." in path_str:
            raise ValueError(f"非法的相对路径: {path_str}")
        if not clean_base:
            raise ValueError("渠道未填写 Base URL")
        # 防止 base_url 末尾 /v1 与 path 开头 /v1 重复拼接
        if clean_base.lower().endswith("/v1") and path_str.lower().startswith("/v1/"):
            final_url = clean_base + path_str[3:]
        else:
            final_url = clean_base + path_str
    else:
        final_url = str(abs_url)

    parsed = urllib.parse.urlsplit(final_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"非法请求地址: {final_url}")
    if parsed.username or parsed.password:
        raise ValueError("请求地址不得包含凭据")
    if not allow_loopback and _is_private_host(parsed.hostname):
        raise ValueError(f"目标地址被 SSRF 策略拦截: {parsed.hostname}")

    same_origin = bool(clean_base) and _normalize_origin(final_url) == _normalize_origin(clean_base)
    auth_cfg = desc.get("auth") if isinstance(desc.get("auth"), dict) else plugin_auth
    auth_type = str((auth_cfg or {}).get("type") or "none")
    auth_name = str((auth_cfg or {}).get("name") or "")

    # 合并查询参数
    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if isinstance(desc.get("query"), dict):
        for k, v in desc["query"].items():
            if v is not None:
                query_pairs.append((str(k), "true" if v is True else "false" if v is False else str(v)))

    # 请求头优先级：默认 UA < 渠道自定义头（仅同源） < 插件头 < 宿主鉴权（仅同源）
    headers: dict[str, str] = {"User-Agent": HTTP_USER_AGENT, "Accept": "application/json"}
    if same_origin and isinstance(channel_headers, dict):
        for k, v in channel_headers.items():
            kn = str(k).strip()
            if kn and kn.lower() not in FORBIDDEN_PLUGIN_HEADERS and "\r" not in str(v) and "\n" not in str(v):
                headers[kn] = str(v)

    if isinstance(desc.get("headers"), dict):
        for k, v in desc["headers"].items():
            kn = str(k).strip()
            low = kn.lower()
            if not kn or not HEADER_TOKEN_RE.match(kn):
                raise ValueError(f"非法请求头名: {kn}")
            if low in FORBIDDEN_PLUGIN_HEADERS or (auth_type == "header" and auth_name and low == auth_name.lower()):
                raise ValueError(f"插件禁止设置受保护请求头: {kn}")
            sv = str(v)
            if "\r" in sv or "\n" in sv:
                raise ValueError(f"请求头值含非法换行: {kn}")
            headers[kn] = sv

    injected_note = "同源注入"
    if same_origin and api_key:
        if auth_type == "bearer":
            headers["Authorization"] = f"Bearer {api_key}"
        elif auth_type == "header" and auth_name:
            headers[auth_name] = api_key
        elif auth_type == "query" and auth_name:
            query_pairs.append((auth_name, api_key))
        elif auth_type == "custom":
            injected_note = "custom 协议由插件内签名"
        else:
            injected_note = "免鉴权"
    elif not same_origin:
        injected_note = "目标不是渠道同源地址，未注入 Key"
    else:
        injected_note = "渠道未配置 Key"

    final_url = urllib.parse.urlunsplit((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        urllib.parse.urlencode(query_pairs),
        "",
    ))

    resolver = media_resolver or (lambda ref, mode: f"https://placeholder.local/{ref}?as={mode}")
    body_bytes: bytes | None = None
    body_preview: Any = None
    if "json" in desc and desc["json"] is not None:
        resolved_json = _replace_file_refs(desc["json"], resolver)
        encoded = json.dumps(resolved_json, ensure_ascii=False).encode("utf-8")
        if len(encoded) > 16 * 1024 * 1024:
            raise ValueError("JSON 请求体超过 16MB 上限")
        body_bytes = encoded
        body_preview = _replace_file_refs(desc["json"], lambda ref, mode: f"<fileRef:{ref}?as={mode}>")
        headers.setdefault("Content-Type", "application/json")
    elif "multipart" in desc and isinstance(desc["multipart"], dict):
        mp = desc["multipart"]
        boundary = f"----JiuriBoundary{uuid.uuid4().hex}"
        chunks: list[bytes] = []
        preview_fields: dict[str, Any] = {}
        fields = mp.get("fields") if isinstance(mp.get("fields"), dict) else {}
        for fk, fv in fields.items():
            name_str = str(fk)
            val_str = "" if fv is None else str(fv)
            preview_fields[name_str] = val_str
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name_str}"\r\n\r\n'
                f"{val_str}\r\n".encode("utf-8")
            )
        preview_parts: list[dict[str, str]] = []
        parts = mp.get("parts") if isinstance(mp.get("parts"), list) else []
        for part in parts:
            if not isinstance(part, dict):
                continue
            pname = str(part.get("name") or "file")
            fref = str(part.get("fileRef") or "")
            resolved_part = resolver(fref, "multipart")
            if isinstance(resolved_part, dict) and isinstance(resolved_part.get("bytes"), (bytes, bytearray)):
                fname = str(resolved_part.get("filename") or "upload.bin")
                mime = str(resolved_part.get("mime") or "application/octet-stream")
                pdata = bytes(resolved_part["bytes"])
            else:
                fname = f"{fref or 'file'}.bin"
                mime = "application/octet-stream"
                pdata = str(resolved_part or "").encode("utf-8")
            preview_parts.append({"name": pname, "fileRef": fref, "filename": fname, "mime": mime})
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{pname}"; filename="{fname}"\r\n'
                f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
                + pdata
                + b"\r\n"
            )
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        body_bytes = b"".join(chunks)
        if len(body_bytes) > 64 * 1024 * 1024:
            raise ValueError("Multipart 请求体超过 64MB 上限")
        body_preview = {"fields": preview_fields, "parts": preview_parts}
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif "form" in desc and isinstance(desc["form"], dict):
        resolved_form = _replace_file_refs(desc["form"], resolver)
        encoded = urllib.parse.urlencode({k: "" if v is None else str(v) for k, v in resolved_form.items()}).encode("utf-8")
        body_bytes = encoded
        body_preview = resolved_form
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    timeout = desc.get("timeout")
    try:
        timeout_sec = max(5.0, min(120.0, float(timeout if timeout is not None else 30)))
    except (TypeError, ValueError):
        timeout_sec = 30.0

    secrets = [api_key, secret_key]
    preview_headers = {k: ("***" if k.lower() in ("authorization", "x-api-key", auth_name.lower()) else _redact_secrets(v, secrets))
                       for k, v in headers.items()}
    trace = [{
        "step": "build_request",
        "method": method,
        "url": _redact_secrets(final_url, secrets),
        "auth_note": injected_note,
        "headers": preview_headers,
        "body": body_preview,
        "timeout": timeout_sec,
    }]
    return {
        "method": method,
        "url": final_url,
        "headers": headers,
        "body": body_bytes,
        "timeout": timeout_sec,
        "response_type": str(desc.get("responseType") or "json"),
    }, trace


def probe_plugin_model(
    registry: PluginRegistry,
    *,
    plugin_key: str,
    plugin_version: str,
    channel: dict[str, Any],
    model: dict[str, Any],
    sample_prompt: str = "Hello, respond with OK.",
    dry_run: bool = False,
) -> dict[str, Any]:
    """测试模型：在沙箱内执行 buildSubmitRequest；非 dry_run 时向目标发一次真实探测并解析响应。"""
    plugin = registry.resolve(plugin_key, plugin_version)
    if not plugin:
        return {"ok": False, "error": f"找不到协议插件 {plugin_key}@{plugin_version or 'latest'}", "trace": []}

    started = time.perf_counter()
    auth = plugin["meta"].get("auth") or {"type": "none"}
    api_key = str(channel.get("api_key") or "")
    secret_key = str(channel.get("secret_key") or "")
    settings = copy.deepcopy((model.get("protocol") or {}).get("settings") or {})
    # 按插件声明补全默认协议设置项
    for sk, sdef in (plugin["meta"].get("channelSettings") or {}).items():
        if sk not in settings and "default" in sdef:
            settings[sk] = sdef["default"]

    sample_input: dict[str, Any] = {"prompt": sample_prompt}
    caps = model.get("capabilities") or {}
    if model.get("kind") == "video":
        sample_input["op"] = (caps.get("ops") or ["t2v"])[0]
        params_cfg = caps.get("params") or {}
        if "duration" in params_cfg:
            sample_input["duration"] = params_cfg["duration"].get("default", 5)
        if "ratio" in params_cfg:
            sample_input["aspect_ratio"] = params_cfg["ratio"].get("default", "16:9")
        if "resolution" in params_cfg:
            sample_input["resolution"] = params_cfg["resolution"].get("default", "720P")
    elif model.get("kind") == "image":
        sample_input["op"] = (caps.get("ops") or ["t2i"])[0]

    ctx: dict[str, Any] = {
        "task": {"id": 0, "providerTaskId": "", "state": None},
        "model": {
            "key": str(model.get("key") or ""),
            "kind": str(model.get("kind") or plugin["kind"]),
            "upstreamModel": str(model.get("upstream_model") or model.get("label") or ""),
        },
        "input": sample_input,
        "channel": {
            "baseUrl": str(channel.get("base_url") or ""),
            "settings": settings,
        },
        "prepared": None,
        "now": int(time.time()),
    }
    if auth.get("type") == "custom":
        creds: dict[str, str] = {"apiKey": api_key}
        if secret_key:
            creds["secretKey"] = secret_key
        ctx["credentials"] = creds

    inv = registry.sandbox.invoke(plugin["code"], "buildSubmitRequest", [ctx])
    if not inv.get("ok"):
        return {
            "ok": False,
            "error": f"插件 buildSubmitRequest 执行失败：{inv.get('error')}",
            "logs": inv.get("logs") or [],
            "trace": [],
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    try:
        req_spec, trace = validate_and_materialize_request(
            inv.get("result"),
            base_url=str(channel.get("base_url") or ""),
            plugin_auth=auth,
            api_key=api_key,
            secret_key=secret_key,
            channel_headers=channel.get("headers") or {},
        )
    except ValueError as exc:
        return {
            "ok": False,
            "error": f"插件请求描述校验失败：{exc}",
            "logs": inv.get("logs") or [],
            "trace": [],
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "note": "沙箱钩子预检与请求构造通过（未发真实计费请求）",
            "logs": inv.get("logs") or [],
            "trace": trace,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    # 真实发一次探测请求（只对文本/非扣费探测或用户主动点测试时触发）
    secrets = [api_key, secret_key]
    try:
        req = urllib.request.Request(
            req_spec["url"],
            data=req_spec["body"],
            headers=req_spec["headers"],
            method=req_spec["method"],
        )
        with urllib.request.urlopen(req, timeout=min(30.0, req_spec["timeout"])) as resp:
            status = int(resp.status)
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw_bytes = resp.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        raw_bytes = exc.read(512 * 1024) if exc.fp else b""
        exc.close()
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": _redact_secrets(f"网络请求失败：{exc}", secrets),
            "logs": inv.get("logs") or [],
            "trace": trace,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    text = _redact_secrets(raw_bytes.decode("utf-8", "replace")[:8000], secrets)
    parsed_body = None
    try:
        parsed_body = json.loads(raw_bytes.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        parsed_body = None

    resp_obj = {"status": status, "headers": resp_headers, "body": parsed_body, "text": text[:4000]}
    trace.append({"step": "http_response", "status": status, "preview": text[:600]})

    if 200 <= status < 300:
        parsed = registry.sandbox.invoke(plugin["code"], "parseSubmitResponse", [ctx, resp_obj])
        trace.append({"step": "parse_submit", "ok": parsed.get("ok"), "result": parsed.get("result")})
        return {
            "ok": bool(parsed.get("ok")),
            "status": status,
            "note": "接口连通且插件解析成功" if parsed.get("ok") else f"响应解析失败：{parsed.get('error')}",
            "error": None if parsed.get("ok") else str(parsed.get("error") or ""),
            "parsed": parsed.get("result"),
            "logs": (inv.get("logs") or []) + (parsed.get("logs") or []),
            "trace": trace,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    err_text = f"上游返回 HTTP {status}"
    if "classifyError" in (plugin.get("hooks") or []):
        cls = registry.sandbox.invoke(plugin["code"], "classifyError", [ctx, resp_obj])
        if cls.get("ok") and isinstance(cls.get("result"), dict):
            trace.append({"step": "classify_error", "result": cls["result"]})
            err_text = _redact_secrets(str(cls["result"].get("message") or err_text), secrets)
    elif isinstance(parsed_body, dict):
        msg = (parsed_body.get("error") or {}).get("message") if isinstance(parsed_body.get("error"), dict) else parsed_body.get("message")
        if msg:
            err_text = _redact_secrets(str(msg), secrets)

    return {
        "ok": False,
        "status": status,
        "error": err_text[:500],
        "logs": inv.get("logs") or [],
        "trace": trace,
        "latency_ms": int((time.perf_counter() - started) * 1000),
    }


def make_file_data_url(file_path: Path, max_bytes: int = 10 * 1024 * 1024) -> str:
    size = file_path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"媒体文件超过内联上限 ({max_bytes // (1024 * 1024)}MB)")
    mime = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"
