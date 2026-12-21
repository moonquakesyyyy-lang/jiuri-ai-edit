# -*- coding: utf-8 -*-
"""Hypit 运行环境自检（施工任务书 P1-3）。

本模块**只读**：不启动浏览器、不写配置、不联网、不改任何 ACL。它回答一个问题——
「现在这台机器上，Hypit 能不能真的渲染出画面？如果不能，是哪一条原因，用户该怎么做？」

## 判据来源（2026-11-02 对照实验，`scripts/probe_hypit_browser.ps1`）

对同一个 `chrome-headless-shell.exe`（SHA256 `bcfdfad1…79`）、同一组启动参数，在受控
构造的六种「位置环境」下各截一次图，结论是 `hypothesis-confirmed`：

| 环境 | exe/目录完整性级别 | 结果 |
| --- | --- | --- |
| 安装版原位 | 无标签（有效 Medium） | 成功 |
| 副本 + 显式 Medium | Medium | 成功 |
| 副本继承 Low（父目录带 `(ML;OICI;NW;;;LW)`） | Low | **崩 `0x80000003`** |
| 同一副本改回 Medium | Medium | 成功 |
| 副本 + `Everyone DENY(S,DC)`，IL 仍 Medium | 无标签 | 成功 |
| 开发树原位 `D:\\新` | Low | **崩 `0x80000003`** |

所以真正的杀手是 **Low 完整性级别（Mandatory Label）**，不是 DACL 上的
`Everyone DENY(DeleteSubdirectoriesAndFiles)`——后者在本机实测无害。任务书 0.1 的
归因据此修正：deny 计数只作**提示**，不参与判定。IL 低于 Medium 才是致命项。

## 为什么不用 `Get-Acl` / `os.stat`

完整性标签存在 SACL 里，读它需要 `SE_SECURITY_NAME` 特权，普通用户拿不到
（PowerShell 会抛 `PrivilegeNotHeldException`）。`icacls /save` 走的是另一条路径，
普通用户可用，输出是完整 SDDL 文本，`S:` 段里的 `(ML;...;;;LW)` 就是标签。
"""
from __future__ import annotations

import configparser
import copy
import json
import re
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import errors, paths

#: 自检结果缓存存活时间。**为什么缓存 60 秒**：一次 `probe()` 要对 exe + 每一级父目录
#: 各跑一次 `icacls /save`（实测 232ms），而安装/运行环境在这个尺度上是静态的——
#: 完整性标签、目录位置、清单哈希、执行开关都不会在 60 秒内变。`/api/v1/health`
#: 会被前端与验收脚本反复调用，让每次健康检查都等 232ms 的 icacls 是不可接受的。
#: 用户真在设置页改了开关 / 换了安装位置时，走 `probe(force=True)` 立刻重测。
CACHE_TTL_SECONDS = 60.0

#: `legacy_root()` 绝对路径 → (写入时刻, probe() 完整结果)。键用绝对路径是为了
#: 绿色版/安装版被同进程切根时不会串味（正常情况下只有一个根）。
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
#: 每个根最后一次的探测结果（不看 TTL）：只给 probe_nonblocking() 在过期时先顶上。
_STALE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 完整性级别 SDDL 别名 → 数值。低于 Medium(0x2000) 就是坏环境。
_INTEGRITY_ALIAS: dict[str, int] = {
    "LW": 0x1000, "ME": 0x2000, "HI": 0x3000, "SI": 0x4000,
    "S-1-16-4096": 0x1000, "S-1-16-8192": 0x2000,
    "S-1-16-12288": 0x3000, "S-1-16-16384": 0x4000,
}
_INTEGRITY_NAME = {0x1000: "Low", 0x2000: "Medium", 0x3000: "High", 0x4000: "System"}

_ML_ACE = re.compile(r"\(ML;[^)]*\)")
_DENY_ACE = re.compile(r"\(D;[^)]*\)")
#: DACL 里对「所有人 / 已认证用户 / 普通用户」的 DENY 才值得提示。
_BROAD_SUBJECTS = {"WD", "AU", "BU", "S-1-1-0", "S-1-5-11", "S-1-5-32-545"}

#: 安装位置的推荐写法（写进修复建议，别让用户自己猜）。
_RECOMMENDED_DIR = r"D:\JiuriAIEdit"


def _decode_sddl_file(data: bytes) -> str:
    """`icacls /save` 的输出编码随对象类型/系统语言变化，按 BOM 猜，猜不出就逐级回落。

    实测：对目录写 UTF-16 LE + BOM；对文件可能无 BOM（此时 utf-16 解码会抛
    `UTF-16 stream does not start with BOM`）。
    """
    if data.startswith(b"\xff\xfe"):
        return data.decode("utf-16-le", "replace").lstrip("\ufeff")
    if data.startswith(b"\xfe\xff"):
        return data.decode("utf-16-be", "replace").lstrip("\ufeff")
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", "replace")
    for encoding in ("utf-16-le", "utf-8", "gbk"):
        try:
            text = data.decode(encoding)
            if "D:" in text or "S:" in text:
                return text
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin-1", "replace")


def _sddl(path: Path) -> str | None:
    """用 `icacls /save` 取完整 SDDL（含 SACL）。取不到返回 None。

    不解析 icacls 的 stdout：中文 Windows 下它会按控制台代码页输出，路径必然乱码；
    `/save` 写文件，内容与显示语言无关。
    """
    tmp = Path(tempfile.gettempdir()) / ("jiuri-il-" + uuid.uuid4().hex + ".sddl")
    try:
        subprocess.run(
            ["icacls", str(path), "/save", str(tmp)],
            capture_output=True, timeout=20, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if not tmp.is_file():
            return None
        raw = _decode_sddl_file(tmp.read_bytes())
        for line in raw.splitlines():
            text = line.strip()
            if text.startswith(("D:", "S:")):
                return text
        return None
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def integrity(path: Path) -> dict[str, Any]:
    """返回 `{name, value, source, sddl}`。

    `source='sacl'` = 对象上有显式标签；`source='inherit'` = 没有标签，Windows 按 Medium 处理。
    """
    sddl = _sddl(path)
    if sddl is None:
        return {"name": "Unknown", "value": -1, "source": "unreadable", "sddl": ""}
    marks = _ML_ACE.findall(sddl)
    if not marks:
        return {"name": "None", "value": 0x2000, "source": "inherit", "sddl": sddl}
    subject = marks[-1].strip("()").split(";")[-1]
    value = _INTEGRITY_ALIAS.get(subject, -1)
    return {
        "name": _INTEGRITY_NAME.get(value, "Unknown(%s)" % subject),
        "value": value,
        "source": "sacl",
        "sddl": sddl,
    }


def broad_deny_count(path: Path) -> int:
    """DACL 上对广泛主体的 DENY 条数。**只作提示**，不参与判定。"""
    sddl = _sddl(path)
    if sddl is None:
        return -1
    cut = sddl.find("S:")
    dacl = sddl if cut < 0 else sddl[:cut]
    total = 0
    for ace in _DENY_ACE.findall(dacl):
        if ace.strip("()").split(";")[-1] in _BROAD_SUBJECTS:
            total += 1
    return total


# ---------------------------------------------------------------------------
# legacy 侧配置 / 清单
# ---------------------------------------------------------------------------

def legacy_root() -> Path:
    # Electron 的外置兼容运行时在 exe 同级；_MEIPASS 仅放冻结 Python/前端资源。
    external = paths.app_root() / "legacy"
    if external.is_dir():
        return external
    return paths.resource("legacy")


def _read_ini() -> dict[str, str]:
    """读 `legacy/config.ini` 的 `[Hypit]` 段。缺文件/缺段都返回空字典，不抛。"""
    ini = legacy_root() / "config.ini"
    data: dict[str, str] = {}
    if not ini.is_file():
        return data
    parser = configparser.ConfigParser(
        comment_prefixes=(";", "#"), inline_comment_prefixes=(";", "#"),
        interpolation=None,
    )
    try:
        parser.read(ini, encoding="utf-8-sig")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return data
    if parser.has_section("Hypit"):
        for key, value in parser.items("Hypit"):
            data[key.strip().lower()] = (value or "").strip()
    return data


def _read_catalog() -> dict[str, Any]:
    ini = _read_ini()
    rel = ini.get("candidate_catalog") or r"vendor\hypit\catalog.json"
    path = legacy_root() / rel.replace("\\", "/")
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    items = raw.get("candidates") if isinstance(raw, dict) else None
    if isinstance(items, list) and items:
        return items[0] if isinstance(items[0], dict) else {}
    return {}


def _catalog_path(node: Any) -> str:
    return str((node or {}).get("path") or "").replace("\\", "/")


# ---------------------------------------------------------------------------
# 单项检查
# ---------------------------------------------------------------------------

def _check_runtime(ini: dict[str, str], catalog: dict[str, Any]) -> dict[str, Any]:
    node_rel = ini.get("node") or _catalog_path(catalog.get("node")) or r"vendor\hypit\node\node.exe"
    cli_rel = ini.get("cli") or _catalog_path(catalog.get("cli")) or r"vendor\hypit\bin\hypit.mjs"
    node = legacy_root() / node_rel.replace("\\", "/")
    cli = legacy_root() / cli_rel.replace("\\", "/")
    missing = [str(p) for p in (node, cli) if not p.is_file()]
    # 裁剪检测：安装版曾经把 packages/*/src 清空，导致 CLI 启动即 ERR_MODULE_NOT_FOUND
    loader = cli.parent.parent / "packages" / "loader" / "src" / "node" / "distribution-resolution.ts"
    trimmed = node.is_file() and cli.is_file() and not loader.is_file()
    detail = {"node": str(node), "cli": str(cli), "loader_source": str(loader), "trimmed": trimmed}
    if missing:
        return {"id": "runtime", "ok": False, "code": errors.E_HYPIT_RUNTIME_MISSING,
                "message": "Hypit 运行时文件缺失：%s" % "、".join(missing),
                "fix": "重新安装九日AI剪辑；若为绿色版，确认 legacy/vendor/hypit 目录完整。",
                "detail": detail}
    if trimmed:
        return {"id": "runtime", "ok": False, "code": errors.E_HYPIT_RUNTIME_MISSING,
                "message": "Hypit 运行时被裁剪：packages/loader/src 等源码目录缺失，CLI 无法启动。",
                "fix": "这是打包缺陷（施工任务书 P6a），请重新打包或联系维护者。",
                "detail": detail}
    return {"id": "runtime", "ok": True, "detail": detail}


def _browser_exe(catalog: dict[str, Any]) -> Path | None:
    chrome = catalog.get("chrome") or {}
    for key in ("real", "shim"):
        rel = _catalog_path(chrome.get(key))
        if rel:
            path = legacy_root() / rel
            if path.is_file():
                return path
    return None


def _check_browser(catalog: dict[str, Any]) -> dict[str, Any]:
    exe = _browser_exe(catalog)
    if exe is None:
        return {"id": "browser", "ok": False, "code": errors.E_HYPIT_RUNTIME_MISSING,
                "message": "找不到 chrome-headless-shell.exe",
                "fix": "重新安装；或确认 legacy/vendor/hypit/browser 未被安全软件隔离。",
                "detail": {}}
    expect = str((catalog.get("chrome") or {}).get("real", {}).get("sha256") or "")
    detail: dict[str, Any] = {"executable": str(exe), "expected_sha256": expect}
    return {"id": "browser", "ok": True, "detail": detail}


def _check_integrity(exe: Path) -> dict[str, Any]:
    """沿 exe → 逐级父目录 → 盘根 检查完整性级别，取最低的一级。"""
    chain: list[dict[str, Any]] = []
    current: Path | None = exe
    while current is not None:
        info = integrity(current)
        chain.append({"path": str(current), **{k: info[k] for k in ("name", "value", "source")}})
        parent = current.parent
        if parent == current:
            break
        current = parent

    # 只把「标签低于 Medium」的层级算作致命。Unknown（读不到 SDDL）不当致命，
    # 避免在没有 icacls 的机器上把正常环境误判成坏环境。
    low = [item for item in chain if 0 <= item["value"] < 0x2000]
    detail = {"chain": chain, "low_levels": low}
    if low:
        worst = min(item["value"] for item in low)
        names = "、".join(sorted({item["path"] for item in low})[:4])
        return {
            "id": "browser-integrity",
            "ok": False,
            "code": errors.E_HYPIT_BROWSER_ACL,
            "message": (
                "Chrome 所在的目录被标记为「%s 完整性级别」，Windows 不允许它渲染画面"
                "（进程启动即崩 0x80000003）。涉及：%s"
                % (_INTEGRITY_NAME.get(worst, "低"), names)
            ),
            "fix": (
                "把九日AI剪辑安装到新建的普通目录（例如 %s），不要装在带低完整性标签、"
                "或被安全软件/网盘同步目录接管的路径下。已装好的话，右键该目录 → "
                "属性 → 安全 → 高级，把「完整性级别」改回「中」再重启软件。"
                % _RECOMMENDED_DIR
            ),
            "detail": detail,
        }
    return {"id": "browser-integrity", "ok": True, "detail": detail}


def _check_deny(exe: Path) -> dict[str, Any]:
    """DACL 提示项（实测不影响 Chrome 启动，但会被安全软件拿来删文件）。"""
    directory = exe.parent
    count = broad_deny_count(directory)
    detail = {"path": str(directory), "broad_deny_aces": count, "fatal": False}
    if count > 0:
        return {
            "id": "browser-deny-ace", "ok": True, "warning": True, "detail": detail,
            "message": "浏览器目录上有 %d 条对所有人/普通用户的 DENY 规则（实测不影响渲染，仅提示）。" % count,
        }
    return {"id": "browser-deny-ace", "ok": True, "detail": detail}


def _check_switches(ini: dict[str, str]) -> dict[str, Any]:
    def flag(name: str) -> bool:
        return str(ini.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}

    mode = (ini.get("execution_mode") or "").strip().lower()
    enabled = flag("execution_enabled")
    local = mode == "local_only"
    detail = {
        "execution_enabled": enabled,
        "execution_mode": mode or "(未设置)",
        "authoring_enabled": flag("authoring_enabled"),
        "local_video_enabled": flag("local_video_enabled"),
    }
    if not enabled or not local:
        reason = []
        if not enabled:
            reason.append("execution_enabled 未开启")
        if not local:
            reason.append("execution_mode 不是 local_only（当前 %s）" % (mode or "未设置"))
        return {
            "id": "execution-switches", "ok": False, "code": errors.E_HYPIT_DISABLED,
            "message": "Hypit 执行开关未就绪：%s" % "；".join(reason),
            "fix": "在「设置 → Hypit」里打开本地执行开关，或把 legacy/config.ini 的 [Hypit] 段改成 "
                   "execution_enabled = true / execution_mode = local_only。",
            "detail": detail,
        }
    return {"id": "execution-switches", "ok": True, "detail": detail}


# ---------------------------------------------------------------------------
# 对外
# ---------------------------------------------------------------------------

def _cache_key() -> str:
    try:
        return str(legacy_root().resolve())
    except OSError:
        return str(legacy_root())


def _cache_get(key: str) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        item = _CACHE.get(key)
    if item is None:
        return None
    stored_at, value = item
    # TTL ≤ 0 视为「关闭缓存」：常量被改成 0 的场景（测试、紧急排障）不能命中旧值。
    if CACHE_TTL_SECONDS <= 0 or time.monotonic() - stored_at > CACHE_TTL_SECONDS:
        with _CACHE_LOCK:
            _CACHE.pop(key, None)
        return None
    # 调用方拿到的是副本：路由把结果直接序列化，谁也别想改坏缓存里的那一份。
    return copy.deepcopy(value)


def _cache_put(key: str, value: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), copy.deepcopy(value))
        _STALE[key] = copy.deepcopy(value)


def clear_cache() -> None:
    """清空自检缓存（测试 / 用户手动重测 / 设置页改完开关后调用）。"""
    with _CACHE_LOCK:
        _CACHE.clear()
        _STALE.clear()


def probe(force: bool = False) -> dict[str, Any]:
    """跑完整自检（带 60 秒进程内缓存）。永远返回结构（不抛异常）。

    `force=True` 跳过缓存立刻重测——用户在设置页改了执行开关、刚改完目录完整性
    标签、或刚重装完之后走这条。

    返回形状同时满足两类消费者：
    * 前端（`frontend/src/services/api-client.ts` 的 `resolveHypitAvailability`）读
      `ok` / `enabled` / `reason` / `browser.{ok,code,detail}`，缺字段按「可用」兜底；
    * 诊断与安装器读 `checks` / `fix` / `legacy_root`。

    缓存口径：**成功与失败都缓存**。坏环境（例如 Low 完整性级别）每次都要跑一遍
    完整 icacls 才能得出同样结论，恰恰是最该缓存的那一类。
    """
    key = _cache_key()
    if not force:
        cached = _cache_get(key)
        if cached is not None:
            return cached
    data = _probe_uncached()
    _cache_put(key, data)
    return data


def _probe_uncached() -> dict[str, Any]:
    """真正的探测实现（无缓存）。所有开销都在这里，别从路由直接调它。"""
    ini = _read_ini()
    catalog = _read_catalog()
    checks: list[dict[str, Any]] = []

    runtime = _check_runtime(ini, catalog)
    checks.append(runtime)

    browser = _check_browser(catalog)
    checks.append(browser)

    exe = _browser_exe(catalog)
    browser_checks: list[dict[str, Any]] = [browser]
    if exe is not None:
        integrity_check = _check_integrity(exe)
        deny_check = _check_deny(exe)
        checks.append(integrity_check)
        checks.append(deny_check)
        browser_checks.extend([integrity_check, deny_check])

    switches = _check_switches(ini)
    checks.append(switches)

    failures = [item for item in checks if not item.get("ok")]
    first = failures[0] if failures else None
    browser_failed = [item for item in browser_checks if not item.get("ok")]
    browser_first = browser_failed[0] if browser_failed else None
    enabled = bool(switches.get("ok"))

    result: dict[str, Any] = {
        # —— 前端形状 ——
        "ok": not failures,
        "enabled": enabled,
        "reason": (first or {}).get("message") or "Hypit 本地渲染环境就绪",
        "browser": {
            "ok": not browser_failed,
            "code": (browser_first or {}).get("code"),
            "detail": {
                "executable": str(exe) if exe is not None else "",
                "checks": [
                    {"id": item.get("id"), "ok": bool(item.get("ok")),
                     "message": item.get("message") or ""}
                    for item in browser_checks
                ],
            },
        },
        # —— 诊断形状 ——
        "code": (first or {}).get("code"),
        "message": (first or {}).get("message") or "Hypit 本地渲染环境就绪",
        "fix": (first or {}).get("fix") or "",
        "checks": checks,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "platform": "windows" if paths.os.name == "nt" else paths.os.name,
        "legacy_root": str(legacy_root()),
    }
    if paths.os.name != "nt":
        # 非 Windows 不做完整性检测（没有 SACL/icacls），其余项照常。
        result["ok"] = True
        result["code"] = None
        result["message"] = "非 Windows 环境，跳过完整性检测"
        result["reason"] = result["message"]
        result["fix"] = ""
        result["browser"] = {"ok": True, "code": None, "detail": {"executable": "", "checks": []}}
    return result


#: 后台刷新：summary() 给 health 用时，缓存过期就先回上一份结果、另起线程重测，
#: 不让每分钟恰好撞上过期的那一次 health 去等完整 icacls（实测约 240ms）。
_REFRESHING: set[str] = set()


def _refresh_in_background(key: str) -> None:
    with _CACHE_LOCK:
        if key in _REFRESHING:
            return
        _REFRESHING.add(key)

    def run() -> None:
        try:
            _cache_put(key, _probe_uncached())
        except Exception:  # noqa: BLE001 - 后台刷新失败：保留旧值，下次再试
            pass
        finally:
            with _CACHE_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=run, name="hypit-health-refresh", daemon=True).start()


def probe_nonblocking() -> dict[str, Any]:
    """health 专用：有任何一份结果（哪怕过期）就立即返回；过期则后台刷新。

    从没探测过时才同步跑一次（首个 health 必须有真实结论，不能编一个「可用」）。
    `clear_cache()` 会把旧值一起清掉，所以手动重测/改开关后仍会同步拿到新结论。
    """
    key = _cache_key()
    fresh = _cache_get(key)
    if fresh is not None:
        return fresh
    with _CACHE_LOCK:
        stale = _STALE.get(key)
    if stale is not None:
        _refresh_in_background(key)
        return copy.deepcopy(stale)
    return probe()


def summary() -> dict[str, Any]:
    """给 `/api/v1/health` 的 `capabilities.hypit` 用的精简版（不泄露路径细节）。"""
    data = probe_nonblocking()
    return {
        "ready": bool(data.get("ok")),
        "code": data.get("code"),
        "message": data.get("message"),
        "checks": len(data.get("checks") or []),
        "failed": [item.get("id") for item in data.get("checks") or [] if not item.get("ok")],
    }
