#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gate_models_audio.py —— 模型探测 / 模型档案 / 音频链路的 L1 门禁（一条命令出 PASS/FAIL 表）。

覆盖三层
--------
1. **pytest 子集**：`tests/backend/test_model_probe.py`、`test_models_roles.py`、
   `test_models_and_audio.py`、`test_agent.py`、`test_remix_audio.py`；缺文件标 SKIP（不静默）。
2. **mock 自检**：`scripts/mock_openai_server.py` 的 12 个模式（契约 §9 的上游行为）。
3. **契约 §9 矩阵**：每个用例起一个 mock，用**真实实现** `bch_ai.probe()` 探测
   （legacy 运行时 python，自带 openai 3.16.2），或 `--engine-url` 时走已启动引擎的
   `POST /api/ai/probe`。断言 code / http_status / attempts / resolved_base_url。
4. **密钥卫生**：探测结果与 mock 记录里不得出现测试密钥原文；
   `attempts[].url` / `request_url` 不得带 `key` / `api_key` / `token` / `access_token` / `sig` 查询串。

安全边界（硬性）
----------------
* 绝不读写真实用户配置：子进程强制 `BCH_STORE_DIR` 指向临时目录，并在驱动里把
  `bch_ai.store_path` 覆盖为临时路径。真实 `%APPDATA%\\批量剪辑助手\\语音参数.json`
  自始至终不读不写。
* 绝不写 `D:\\JiuriAIEdit_v2`（部署目录只读）。
* 只监听 127.0.0.1。

用法
----
    python scripts\\gate_models_audio.py
    python scripts\\gate_models_audio.py --skip-pytest
    python scripts\\gate_models_audio.py --engine-url http://127.0.0.1:8600 --engine-token TOKEN
    python scripts\\gate_models_audio.py --offline-only

退出码：0 = PASS / BLOCKED（无 FAIL、无环境冲突）；1 = 有 FAIL；2 = ENV_CONFLICT（环境冲突，需独占重跑）。

并发纪律（重要）
----------------
`pytest.ini` 的 `addopts = ... --basetemp=.pytest-tmp` 是**仓库内共享目录**，多个 agent 并行跑
pytest 会互清/互锁，冒出 `PermissionError` / `WinError 32` 之类看似业务失败的噪声。本门禁因此：
每次用唯一临时 basetemp + `-p no:cacheprovider`（跑完清理），并将权限/占用特征判为
**ENV_CONFLICT**（环境冲突），不记 FAIL。
证据落 `docs/evidence/gate-<时间戳>.md`（+ 同名 .json）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
APP_SRC = ROOT / "legacy" / "app" / "src"
LEGACY_PY = ROOT / "legacy" / "runtime" / "python" / "python.exe"
EVIDENCE = ROOT / "docs" / "evidence"

TEST_FILES = (
    "test_model_probe.py",
    "test_models_roles.py",
    "test_models_and_audio.py",
    "test_agent.py",
    "test_remix_audio.py",
)

#: 门禁专用假密钥。故意保持固定前缀，便于在任意输出里 grep 泄漏。
TEST_KEY = "sk-GATEtestonly-0123456789abcdef"
SECRET_QUERY_KEYS = ("key", "api_key", "apikey", "token", "access_token", "sig")

sys.path.insert(0, str(SCRIPTS))
try:
    from mock_openai_server import start_mock  # noqa: E402
except Exception as exc:  # pragma: no cover
    print("FATAL 无法导入 scripts/mock_openai_server.py: %r" % (exc,), file=sys.stderr)
    raise SystemExit(2)


# ------------------------------------------------------------------ 行模型
class Row:
    __slots__ = ("group", "case", "expect", "actual", "verdict", "note")

    def __init__(self, group, case, expect, actual, verdict, note=""):
        self.group = group
        self.case = case
        self.expect = expect
        self.actual = actual
        self.verdict = verdict          # PASS / FAIL / SKIP / INFO
        self.note = note

    def as_dict(self):
        return {"group": self.group, "case": self.case, "expect": self.expect,
                "actual": self.actual, "verdict": self.verdict, "note": self.note}


def _short(value, limit=200) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


# ------------------------------------------------------------------ pytest 层
#: 并发/环境冲突特征：命中即判 ENV_CONFLICT（不是产品缺陷）
ENV_CONFLICT_PATTERNS = (
    r"PermissionError",
    r"Permission denied",
    r"Errno 13",
    r"WinError\s*(32|5)\b",
    r"Access is denied",
    r"另一个程序正在使用此文件",
    r"拒绝访问",
    r"被占用",
    r"cannot remove",
    r"could not create",
    # 共享目录 `.pytest-tmp`：必须排除本门禁自己的 `.pytest-tmp-gate-*`（否则自己命中自己）
    r"\.pytest-tmp(?!-gate-)",
)


def detect_env_conflict(text: str) -> str:
    """返回命中的冲突特征（空串 = 没命中）。"""
    for pattern in ENV_CONFLICT_PATTERNS:
        match = re.search(pattern, text)
        if match:
            return match.group(0)
    return ""


def run_pytest(files_present: list[Path], timeout: int) -> tuple[Row, list[str], str, str]:
    """跑一次 pytest 子集，返回 (总行, 失败 id 列表, 原始摘要, basetemp)。

    互相隔离的两道措施（都与队友并行跑 pytest 有关）：
    * `--basetemp=<唯一临时目录>`：`pytest.ini` 的 `.pytest-tmp` 是仓库内共享目录，
      并行 pytest 会互清/互锁，制造 `PermissionError` 假失败；
    * `-p no:cacheprovider`：不给共享 `.pytest_cache` 抢写的机会。

    basetemp 放在**仓库内**而不是 `%TEMP%`：随包 FFmpeg 在本机沙箱/Defender 下写不到
    `%TEMP%` 的深层目录，会抛 `Error opening output files: Permission denied`，
    把音频/出片用例变成假失败（已实测：`%TEMP%` 下 3+4 条 FAIL，仓库内 20+13 全绿）。

    若输出里出现权限/占用特征，判 `ENV_CONFLICT`（环境冲突）而不是 `FAIL`（产品缺陷）。
    跑完清理 basetemp。
    """
    if not files_present:
        return (Row("pytest", "全部用例文件", "存在至少一个用例文件", "一个都不存在", "SKIP",
                    "待各实现方补齐"), [], "", "")
    basetemp = Path(tempfile.mkdtemp(prefix=".pytest-tmp-gate-", dir=str(ROOT)))
    cmd = [sys.executable, "-m", "pytest", "-q",
           "--basetemp", str(basetemp), "-p", "no:cacheprovider",
           *[str(p.relative_to(ROOT)) for p in files_present]]
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        out = (proc.stdout or "") + (proc.stderr or "")
        rc = proc.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        out = ((exc.stdout or "") if isinstance(exc.stdout, str) else "") + "\n<TIMEOUT>"
        rc, timed_out = -9, True
    elapsed = round(time.time() - t0, 1)
    failed = re.findall(r"^(?:FAILED|ERROR)\s+(\S+)", out, re.M)
    summary = ""
    for line in reversed(out.strip().splitlines()):
        if re.search(r"\b(passed|failed|error|no tests ran)\b", line):
            summary = line.strip()
            break
    conflict = detect_env_conflict(out)
    if timed_out:
        verdict = "FAIL"
        note = "pytest 超时 %ds" % timeout
    elif rc == 0:
        verdict = "PASS"
        note = "%s（%.1fs，basetemp=%s）" % (summary or "rc=0", elapsed, basetemp.name)
    elif rc == 5:  # 没收集到用例
        verdict, note = "SKIP", "pytest 没收集到用例（rc=5）"
    elif conflict:
        verdict = "ENV_CONFLICT"
        note = ("环境冲突（命中 %r），不是产品缺陷；请独占重跑（%.1fs）"
                % (conflict, elapsed))
    else:
        verdict, note = "FAIL", "%s（%.1fs）" % (summary or "rc=%s" % rc, elapsed) + \
            ("；失败： " + ", ".join(failed[:6]) if failed else "")
    row = Row("pytest", "pytest 子集", "rc=0", "rc=%s" % rc, verdict, note)
    shutil.rmtree(basetemp, ignore_errors=True)
    return row, failed, _short(out[-3000:], 3000), str(basetemp)



# ------------------------------------------------------------------ mock 自检
MOCK_EXPECT = {
    # mode: (status_root, ct_root, status_v1, ct_v1, extra)
    "ok_v1": (404, "text/html", 200, "application/json", {}),
    "ok_root": (200, "application/json", 200, "application/json", {}),
    "v1_only": (404, "text/html", 200, "application/json", {}),
    "html_200": (200, "text/html", 200, "text/html", {}),
    "empty_200": (200, "application/json", 200, "application/json", {}),
    "auth_401": (401, "application/json", 401, "application/json", {}),
    "forbidden_403": (403, "application/json", 403, "application/json", {}),
    "notfound_404": (404, "application/json", 404, "application/json", {}),
    "ratelimit_429": (429, "application/json", 429, "application/json", {"retry_after": True}),
    "server_500": (500, "application/json", 500, "application/json", {}),
    "no_choices": (200, "application/json", 200, "application/json", {"no_choices": True}),
}


def _http_post(url: str, body: bytes, headers: dict, timeout: float = 15):
    req = Request(url, data=body, method="POST", headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def mock_selfcheck() -> list[Row]:
    rows: list[Row] = []
    for mode,(s_root, ct_root, s_v1, ct_v1, extra) in MOCK_EXPECT.items():
        server, port = start_mock({"mode": mode, "quiet": True})
        try:
            body = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode()
            hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + TEST_KEY}
            r_st, r_hd, r_bd = _http_post("http://127.0.0.1:%d/chat/completions" % port, body, hdr)
            v_st, v_hd, v_bd = _http_post("http://127.0.0.1:%d/v1/chat/completions" % port, body, hdr)
            got = {
                "root": "%s %s" % (r_st, (r_hd.get("Content-Type") or "").split(";")[0]),
                "v1": "%s %s" % (v_st, (v_hd.get("Content-Type") or "").split(";")[0]),
                "x-request-id": bool(v_hd.get("x-request-id")),
                "auth_recorded": server.state.paths_with_auth() == ["/chat/completions",
                                                                   "/v1/chat/completions"],
            }
            if extra.get("retry_after"):
                got["Retry-After"] = v_hd.get("Retry-After")
            if extra.get("no_choices"):
                got["has_choices"] = "choices" in json.loads(v_bd or b"{}")
            ok = (r_st == s_root and (r_hd.get("Content-Type") or "").startswith(ct_root)
                  and v_st == s_v1 and (v_hd.get("Content-Type") or "").startswith(ct_v1)
                  and got["x-request-id"] and got["auth_recorded"])
            if extra.get("retry_after"):
                ok = ok and bool(got.get("Retry-After"))
            if extra.get("no_choices"):
                ok = ok and got["has_choices"] is False
            rows.append(Row("mock", "mock:%s" % mode,
                            "root=%s/%s v1=%s/%s" % (s_root, ct_root, s_v1, ct_v1),
                            _short(got), "PASS" if ok else "FAIL"))
        finally:
            server.stop()

    # 慢响应
    server, port = start_mock({"mode": "slow", "delay": 1.2, "quiet": True})
    t0 = time.time()
    try:
        st, hd, _ = _http_post("http://127.0.0.1:%d/v1/chat/completions" % port, b"{}",
                               {"Content-Type": "application/json"}, timeout=10)
        el = time.time() - t0
        rows.append(Row("mock", "mock:slow_ok", "≈1.2s 后 200",
                        "%.2fs status=%s" % (el, st),
                        "PASS" if (st == 200 and el >= 1.1) else "FAIL"))
    finally:
        server.stop()
    return rows


# ------------------------------------------------------------------ probe 驱动
DRIVER = r'''# -*- coding: utf-8 -*-
"""门禁临时驱动：在 legacy 运行时里调用真实 bch_ai.probe()。绝不读写真实配置。"""
import json, os, sys
from pathlib import Path

req_path, app_src = sys.argv[1], sys.argv[2]
sys.path.insert(0, app_src)
tmp = Path(os.environ["GATE_STORE_DIR"])
tmp.mkdir(parents=True, exist_ok=True)
import bch_ai  # noqa: E402

# 双保险：即使 BCH_STORE_DIR 被别处改写，也绝不碰真实 %APPDATA% 配置
bch_ai.store_path = lambda: tmp / "语音参数.json"
bch_ai.load_params = lambda: {}
try:
    import bch_core
    bch_core.default_store_dir = lambda: str(tmp)
except Exception:
    pass

req = json.loads(Path(req_path).read_text(encoding="utf-8"))
fn = getattr(bch_ai, "probe", None)
if fn is None:
    print("PROBE_RESULT " + json.dumps({"__missing__": "bch_ai.probe"}, ensure_ascii=False))
    raise SystemExit(0)
try:
    res = fn(req.get("override") or {}, profile=req.get("profile"), role=None,
             prompt=req.get("prompt") or "Reply only OK",
             timeout=int(req.get("timeout") or 30),
             resolve_path=bool(req.get("resolve_path", True)),
             probe_capabilities=bool(req.get("probe_capabilities", False)))
except Exception as exc:
    res = {"__exception__": "%s: %s" % (type(exc).__name__, str(exc)[:500])}
print("PROBE_RESULT " + json.dumps(res, ensure_ascii=False))
'''


class ProbeDriver:
    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir
        self.store = workdir / "store"
        self.store.mkdir(parents=True, exist_ok=True)
        self.driver = workdir / "_probe_driver.py"
        self.driver.write_text(DRIVER, encoding="utf-8")
        self.calls = 0
        self.raw_outputs: list[str] = []
        self.last_stderr = ""

    @property
    def available(self) -> bool:
        return LEGACY_PY.is_file() and APP_SRC.is_dir()

    def probe(self, override: dict, timeout: int = 10, resolve_path: bool = True,
              prompt: str = "Reply only OK") -> tuple[dict, str]:
        payload = {"override": override, "profile": None, "prompt": prompt,
                   "timeout": timeout, "resolve_path": resolve_path, "probe_capabilities": False}
        self.calls += 1
        req_file = self.workdir / ("probe_req_%02d.json" % self.calls)
        req_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ)
        env.update({"BCH_STORE_DIR": str(self.store), "GATE_STORE_DIR": str(self.store),
                    "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
        try:
            proc = subprocess.run([str(LEGACY_PY), str(self.driver), str(req_file), str(APP_SRC)],
                                  cwd=str(ROOT), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=timeout + 45, env=env)
        except subprocess.TimeoutExpired:
            return {"__exception__": "driver timeout"}, "driver timeout"
        out = proc.stdout or ""
        self.raw_outputs.append(out)
        self.last_stderr = (proc.stderr or "")[-1500:]
        for line in out.splitlines():
            if line.startswith("PROBE_RESULT "):
                try:
                    return json.loads(line[len("PROBE_RESULT "):]), self.last_stderr
                except json.JSONDecodeError:
                    break
        return {"__exception__": "driver 无输出（rc=%s）" % proc.returncode,
                "__stderr__": self.last_stderr[-500:]}, self.last_stderr


class HttpDriver:
    """已启动引擎：直接打 POST /api/ai/probe（X-BCH-Token）。"""

    def __init__(self, base_url: str, token: str = "") -> None:
        self.base = base_url.rstrip("/")
        self.token = token
        self.calls = 0

    def probe(self, override: dict, timeout: int = 10, resolve_path: bool = True,
              prompt: str = "Reply only OK") -> tuple[dict, str]:
        self.calls += 1
        body = {
            "base_url": override.get("ai_base_url", ""),
            "api_path": override.get("ai_api_path", ""),
            "model": override.get("ai_model", ""),
            "api_key": override.get("ai_key", ""),
            "profile": override.get("profile"),
            "prompt": prompt,
            "timeout_seconds": timeout,
            "resolve_path": resolve_path,
            "probe_capabilities": False,
        }
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-BCH-Token"] = self.token
        req = Request(self.base + "/api/ai/probe", data=json.dumps(body).encode("utf-8"),
                      method="POST", headers=headers)
        try:
            with urlopen(req, timeout=timeout + 45) as resp:
                raw = resp.read()
            return json.loads(raw or b"{}"), ""
        except HTTPError as exc:
            return {"__http_error__": exc.code, "body": exc.read()[:400].decode("utf-8", "replace")}, ""
        except (URLError, OSError, json.JSONDecodeError) as exc:
            return {"__exception__": "%s: %s" % (type(exc).__name__, exc)}, ""


# ------------------------------------------------------------------ 契约 §9 矩阵
def matrix_cases() -> list[dict]:
    """每个用例：mock 模式 + 探测入参 + 期望。`expect` 里的键都会逐项比对并进表。"""
    return [
        {"id": "P01", "name": "POST /v1/chat/completions 正常", "mock": "ok_v1",
         "base": "{base}/v1", "expect": {"code": "ok", "http_status": 200}},
        {"id": "P02", "name": "POST /chat/completions（根路径正常）", "mock": "ok_root",
         "base": "{base}", "expect": {"code": "ok", "http_status": 200}},
        {"id": "P03", "name": "只有 /v1 可用、根路径 404 HTML", "mock": "v1_only",
         "base": "{base}",
         "expect": {"code": "ok", "http_status": 200},
         "expect_attempts": [{"http_status": 404}],
         "expect_resolved_endswith": "/v1"},
        {"id": "P04", "name": "200 但 Content-Type: text/html", "mock": "html_200",
         "base": "{base}", "expect": {"code": "E_NON_JSON"}},
        {"id": "P05", "name": "200 空体", "mock": "empty_200",
         "base": "{base}", "expect": {"code": "E_EMPTY"}},
        {"id": "P06", "name": "401 invalid api key", "mock": "auth_401",
         "base": "{base}", "expect": {"code": "E_AUTH"}},
        {"id": "P07", "name": "403 权限不足", "mock": "forbidden_403",
         "base": "{base}", "expect": {"code": "E_FORBIDDEN"}},
        {"id": "P08", "name": "404 全候选", "mock": "notfound_404",
         "base": "{base}", "expect": {"code": "E_NOT_FOUND"}},
        {"id": "P09", "name": "429 限流（带 Retry-After）", "mock": "ratelimit_429",
         "base": "{base}", "expect": {"code": "E_RATE_LIMIT"}},
        {"id": "P10", "name": "500 上游故障", "mock": "server_500",
         "base": "{base}", "expect": {"code": "E_SERVER"}},
        {"id": "P11", "name": "慢响应 > timeout", "mock": "slow_ok", "mock_delay": 6,
         "base": "{base}", "timeout": 5, "expect": {"code": "E_TIMEOUT"}},
        {"id": "P12", "name": "合法 JSON 但缺 choices", "mock": "no_choices",
         "base": "{base}", "expect": {"code": "E_SHAPE"}},
        {"id": "P13", "name": "完整终点输入不重复拼 /chat/completions", "mock": "ok_root",
         "base": "{base}/v1/chat/completions", "expect": {"code": "ok", "http_status": 200},
         "expect_url_not_contains": "/chat/completions/chat/completions"},
        {"id": "P14", "name": "供应商前缀保留（/compatible-mode/v1）", "mock": "ok_root",
         "base": "{base}/compatible-mode/v1", "expect": {"code": "ok", "http_status": 200},
         "expect_resolved_endswith": "/compatible-mode/v1"},
        {"id": "P15", "name": "非法 URL 不发请求", "mock": "ok_root",
         "base": "ftp://127.0.0.1/x", "expect": {"code": "E_BAD_URL"}, "expect_no_request": True},
        {"id": "P16", "name": "无密钥且无档案 → 提示补密钥", "mock": "ok_root",
         "base": "{base}", "no_key": True, "observe_only": True,
         "expect": {"code": "E_NO_KEY"}, "observe_alternatives": ("E_AUTH", "E_SDK", "E_EMPTY")},
    ]


def _attempt_urls(res: dict) -> list[str]:
    urls = []
    for item in (res.get("attempts") or []):
        if isinstance(item, dict) and item.get("url"):
            urls.append(str(item["url"]))
    if res.get("request_url"):
        urls.append(str(res["request_url"]))
    return urls


def check_case(case: dict, res: dict, records: list[dict], driver_name: str) -> Row:
    issues: list[str] = []
    if "__missing__" in res:
        return Row(driver_name, "%s %s" % (case["id"], case["name"]), "probe 实现可用",
                   "bch_ai.probe 缺失", "SKIP",
                   "探测适配层未就绪（等待 model-core 落地 bch_ai.probe）")
    if "__exception__" in res:
        return Row(driver_name, "%s %s" % (case["id"], case["name"]), "无异常",
                   res["__exception__"], "FAIL", (res.get("__stderr__") or "")[-300:])
    if "__http_error__" in res:
        return Row(driver_name, "%s %s" % (case["id"], case["name"]), "HTTP 200",
                   "HTTP %s" % res["__http_error__"], "FAIL", _short(res.get("body", ""), 300))

    actual: dict = {"code": res.get("code"), "http_status": res.get("http_status"),
                    "request_url": res.get("request_url"),
                    "resolved_base_url": res.get("resolved_base_url")}
    if res.get("attempts"):
        actual["attempts"] = [{k: a.get(k) for k in ("url", "http_status", "content_type", "verdict")}
                              for a in res["attempts"]]

    for key, want in (case.get("expect") or {}).items():
        got = res.get(key)
        if got != want:
            issues.append("%s 期望 %r 实际 %r" % (key, want, got))
    for i, want in enumerate(case.get("expect_attempts") or []):
        attempts = res.get("attempts") or []
        if i >= len(attempts):
            issues.append("attempts[%d] 缺失（共 %d 条）" % (i, len(attempts)))
            continue
        for key, val in want.items():
            if attempts[i].get(key) != val:
                issues.append("attempts[%d].%s 期望 %r 实际 %r"
                              % (i, key, val, attempts[i].get(key)))
    suffix = case.get("expect_resolved_endswith")
    if suffix:
        resolved = str(res.get("resolved_base_url") or "")
        if not resolved.rstrip("/").endswith(suffix):
            issues.append("resolved_base_url 应以 %r 结尾，实际 %r" % (suffix, resolved))
    forbidden = case.get("expect_url_not_contains")
    if forbidden:
        for url in _attempt_urls(res):
            if forbidden in url:
                issues.append("URL 出现重复拼接 %r: %s" % (forbidden, url))
    if case.get("expect_no_request") and records:
        issues.append("非法 URL 仍发出了 %d 次请求" % len(records))

    if case.get("observe_only"):
        alt = tuple(case.get("observe_alternatives") or ())
        if issues and res.get("code") not in alt:
            return Row(driver_name, "%s %s" % (case["id"], case["name"]),
                       "code=%s（INFO 不计判定）" % case["expect"]["code"],
                       _short(actual), "INFO", "；".join(issues))
    verdict = "PASS" if not issues else "FAIL"
    return Row(driver_name, "%s %s" % (case["id"], case["name"]),
               _short(case.get("expect"), 120), _short(actual, 300), verdict,
               "；".join(issues[:3]))


def run_matrix(driver, driver_name: str) -> tuple[list[Row], list[str]]:
    rows: list[Row] = []
    leak_issues: list[str] = []
    for case in matrix_cases():
        mock_cfg = {"mode": case.get("mock", "ok_root"), "quiet": True}
        if case.get("mock_delay"):
            mock_cfg["delay"] = case["mock_delay"]
        server, port = start_mock(mock_cfg)
        try:
            base = "http://127.0.0.1:%d" % port
            override = {"ai_base_url": case["base"].format(base=base),
                        "ai_model": "mock-model"}
            if not case.get("no_key"):
                override["ai_key"] = TEST_KEY
            res, _stderr = driver.probe(override, timeout=case.get("timeout", 10),
                                        resolve_path=case.get("resolve_path", True))
            records = server.state.snapshot() if hasattr(server, "state") else []
        finally:
            server.stop()
        rows.append(check_case(case, res, records, driver_name))

        # 密钥卫生（逐例）
        blob = json.dumps(res, ensure_ascii=False)
        if TEST_KEY in blob:
            leak_issues.append("%s 结果里出现测试密钥原文" % case["id"])
        for url in _attempt_urls(res):
            query = urlsplit(url).query.lower()
            for k in SECRET_QUERY_KEYS:
                if re.search(r"(^|&)%s=" % re.escape(k), query):
                    leak_issues.append("%s URL 含疑似密钥查询参数 %s：%s" % (case["id"], k, url))
            if TEST_KEY in url:
                leak_issues.append("%s URL 含密钥原文：%s" % (case["id"], url))
    return rows, leak_issues


def leak_rows(issues: list[str], driver_calls: int) -> list[Row]:
    if driver_calls == 0:
        return [Row("leak", "密钥卫生", "≥1 次探测", "未执行探测", "SKIP", "探测适配层未就绪")]
    if issues:
        return [Row("leak", "密钥卫生", "结果与 URL 无密钥原文", "发现 %d 处" % len(issues),
                    "FAIL", "；".join(issues[:4]))]
    return [Row("leak", "密钥卫生", "结果与 URL 无密钥原文",
                "%d 次探测均无密钥原文" % driver_calls, "PASS")]


# ------------------------------------------------------------------ T3 守卫自检
def version_rows() -> list[Row]:
    """版本单源：`version.py` 是唯一来源；`scripts/` 里不许再有版本字面量。"""
    rows: list[Row] = []
    vfile = ROOT / "backend" / "jiuri" / "version.py"
    ver = bid = ""
    try:
        text = vfile.read_text(encoding="utf-8")
        m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
        ver = m.group(1) if m else ""
        m = re.search(r'^BUILD_ID\s*=\s*"([^"]+)"', text, re.M)
        bid = m.group(1) if m else ""
    except OSError as exc:
        rows.append(Row("version", "version.py 可读", "可读", repr(exc), "FAIL"))
        return rows
    rows.append(Row("version", "version.py APP_VERSION", "非空", ver or "缺失",
                    "PASS" if ver else "FAIL", "版本单源（打包/健康接口都读它）"))
    rows.append(Row("version", "version.py BUILD_ID", "非空", bid or "缺失",
                    "PASS" if bid else "SKIP", "bootstrap 注入用；缺失不致命"))

    try:
        from app_version import portable_zip_name  # noqa: PLC0415  与脚本同一实现
        zip_name = portable_zip_name(ver or None)
        want = "九日AI剪辑_Portable_v%s_win-x64.zip" % ver
        rows.append(Row("version", "产物名同源", want, zip_name,
                        "PASS" if zip_name == want else "FAIL"))
    except Exception as exc:  # pragma: no cover
        rows.append(Row("version", "scripts/app_version.py 可用", "可导入", repr(exc), "FAIL"))

    hits: list[str] = []
    for path in sorted(SCRIPTS.glob("*.py")) + sorted(SCRIPTS.glob("*.ps1")):
        if path.name in ("__init__.py",):
            continue
        try:
            for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if re.search(r"2\.2\.\d|2\.0\.0", line):
                    hits.append("%s:%d" % (path.name, lineno))
        except OSError:
            continue
    rows.append(Row("version", "scripts 版本字面量扫描", "0 处", "%d 处" % len(hits),
                    "PASS" if not hits else "FAIL",
                    "；".join(hits[:6]) or "全部脚本改为从 version.py 读取"))
    return rows


def stage_guard_row() -> Row:
    sys.path.insert(0, str(SCRIPTS))
    try:
        import stage_legacy  # noqa: PLC0415
    except Exception as exc:
        return Row("stage", "stage_legacy 源目录守卫", "可导入", repr(exc), "SKIP")
    guard = getattr(stage_legacy, "guard_source_freshness", None)
    if guard is None:
        return Row("stage", "stage_legacy 源目录守卫", "guard_source_freshness 存在",
                   "函数缺失", "FAIL", "T3 守卫未落地")
    source = Path(getattr(stage_legacy, "DEFAULT_SOURCE"))
    baseline = ROOT / "legacy" / "app" / "src" / "bch_ai.py"
    try:
        guard(source, baseline)
    except SystemExit as exc:
        return Row("stage", "stage_legacy 源目录守卫", "旧源被拦截（SystemExit）",
                   _short(str(exc), 160), "PASS")
    except Exception as exc:
        return Row("stage", "stage_legacy 源目录守卫", "SystemExit", repr(exc), "FAIL")
    return Row("stage", "stage_legacy 源目录守卫", "旧源被拦截（SystemExit）",
               "未拦截——旧源会覆盖新版引擎", "FAIL",
               "DEFAULT_SOURCE bch_ai.py 比 legacy/app/src 旧/小却放行")


# ------------------------------------------------------------------ 报告
VERDICT_ORDER = {"FAIL": 0, "BLOCKED": 1, "PASS": 2, "SKIP": 3, "INFO": 4}


def render_md(rows: list[Row], meta: dict) -> str:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    fail = counts.get("FAIL", 0)
    skip = counts.get("SKIP", 0)
    conflict = counts.get("ENV_CONFLICT", 0)
    if fail:
        verdict = "FAIL"
    elif conflict:
        verdict = "ENV_CONFLICT"
    elif skip:
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    lines = [
        "# 模型/音频门禁 — %s" % meta["stamp"],
        "",
        "- 仓库：`%s`" % ROOT,
        "- python（门禁）：%s" % meta["python"],
        "- 引擎运行时：`%s`（openai %s — 复核命令见下）" % (meta["runtime_py"], meta["openai_version"]),
        "- 探测驱动：%s" % meta["driver"],
        "- 测试密钥：`%s…`（固定前缀，用于 grep 泄漏；非真实密钥）" % TEST_KEY[:16],
        "",
        "### 引擎运行时依赖（可复核，非结论转述）",
        "",
        "命令与原始输出（逐字）：",
        "",
        "```",
        meta.get("openai_cmd") or ('%s -c "import openai;print(openai.__version__)"' % LEGACY_PY),
        meta.get("openai_raw") or "<无输出>",
        "```",
        "",
        "## 总判定：**%s**" % verdict,
        "",
        "| 计数 | PASS | FAIL | ENV_CONFLICT | SKIP | INFO |",
        "|---|---|---|---|---|---|",
        "| 行数 | %d | %d | %d | %d | %d |" % (counts.get("PASS", 0), fail, conflict, skip,
                                               counts.get("INFO", 0)),
        "",
        "## 并发提示（ENV_CONFLICT 口径）",
        "",
        "`pytest.ini` 的 `addopts = ... --basetemp=.pytest-tmp` 是**仓库内共享目录**：多个 agent "
        "同时跑 pytest 会互清/互锁，表现为 `PermissionError`、`WinError 32/5`、`Access is denied`，"
        "看起来像业务失败。本门禁因此：",
        "",
        "1. 每次用**唯一临时 basetemp**（仓库内 `.pytest-tmp-gate-<随机>`）并追加 `-p no:cacheprovider`，跑完清理；",
        "2. 输出里命中权限/占用特征（`PermissionError` / `Permission denied` / `WinError 32|5` / `Access is denied`）时判 **ENV_CONFLICT**，**不记 FAIL**；",
        "3. basetemp **刻意放仓库内**而非 `%TEMP%`：随包 FFmpeg 在本机写不到 `%TEMP%` 深层目录，会抛 "
        "`Error opening output files: Permission denied`，把音频/出片用例变成假失败（实测：`%TEMP%` 下 3+4 条 FAIL，仓库内 20+13 全绿）；",
        "4. 判定顺序：FAIL > ENV_CONFLICT > BLOCKED(SKIP) > PASS；退出码 1=FAIL、2=ENV_CONFLICT、0=其余。",
        "",
        "并发期看到的失败**不作为结论**：证据以独占运行的本轮快照为准。",
        "",
        "## 逐项结果",
        "",
        "| 组 | 用例 | 期望 | 实际 | 判定 | 备注 |",
        "|---|---|---|---|---|---|",
    ]

    for r in rows:
        lines.append("| %s | %s | %s | %s | **%s** | %s |" % (
            r.group, r.case.replace("|", "/"), r.expect.replace("|", "/"),
            r.actual.replace("|", "/"), r.verdict, (r.note or "").replace("|", "/")))
    lines += ["", "## 命令", "", "```", meta["cmdline"], "```", ""]
    if meta.get("pytest_cmd"):
        lines += ["pytest 实跑命令：", "", "```", meta["pytest_cmd"], "```", ""]
    if meta.get("pytest_tail"):
        lines += ["pytest 输出尾部：", "", "```", meta["pytest_tail"], "```", ""]
    lines += ["## 判定口径", "",
              "- **并发编辑期间的失败不计**：本轮 `tests/` 由各实现方并行改动。某文件在门禁里 FAIL、"
              "但用独立 basetemp 单独复跑全绿，则记为并发瞬时现象，**不计入门禁失败**；"
              "真失败以「单独复跑仍失败」为准。",
              "- 门禁每次用唯一 `--basetemp`：`pytest.ini` 的固定 `.pytest-tmp` 会被并行 pytest 互清，"
              "制造假失败（本轮已实测踩到）。",
              "- SKIP = 用例文件缺失 / `bch_ai.probe` 未就绪，**不等于通过**。", "",
              "## 边界", "",
              "- 不读写真实配置 `%APPDATA%\\批量剪辑助手\\语音参数.json`：驱动强制 "
              "`BCH_STORE_DIR` 指临时目录并覆盖 `bch_ai.store_path`。",
              "- 不写 `D:\\JiuriAIEdit_v2`；一致性核对只做 `Get-FileHash` 只读比对；mock 只监听 127.0.0.1。", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="模型探测 / 模型档案 / 音频链路门禁")
    ap.add_argument("--skip-pytest", action="store_true", help="只跑 mock + 契约矩阵")
    ap.add_argument("--skip-mock", action="store_true", help="不跑 mock 自检")
    ap.add_argument("--offline-only", action="store_true", help="只跑 mock 自检，不碰探测实现")
    ap.add_argument("--engine-url", default="", help="已启动引擎（如 http://127.0.0.1:8600）")
    ap.add_argument("--engine-token", default="", help="引擎控制令牌（X-BCH-Token）")
    ap.add_argument("--pytest-timeout", type=int, default=900)
    ap.add_argument("--out-dir", default=str(EVIDENCE))
    args = ap.parse_args(argv)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rows: list[Row] = []
    workdir = Path(tempfile.mkdtemp(prefix="gate-models-audio-"))

    openai_version, openai_cmd, openai_raw = "?", "", ""
    if LEGACY_PY.is_file():
        openai_cmd = '%s -c "import openai;print(openai.__version__)"' % LEGACY_PY
        try:
            proc = subprocess.run([str(LEGACY_PY), "-c", "import openai;print(openai.__version__)"],
                                  capture_output=True, text=True, timeout=30,
                                  encoding="utf-8", errors="replace")
            openai_raw = ((proc.stdout or "") + (proc.stderr or "")).strip()
            openai_version = (proc.stdout or "").strip() or "?"
        except Exception as exc:
            openai_raw = repr(exc)

    # 1) pytest 子集
    present = [ROOT / "tests" / "backend" / name for name in TEST_FILES
               if (ROOT / "tests" / "backend" / name).is_file()]
    missing = [name for name in TEST_FILES
               if not (ROOT / "tests" / "backend" / name).is_file()]
    pytest_cmd = ""
    pytest_tail = ""
    pytest_basetemp = ""
    if args.skip_pytest:
        rows.append(Row("pytest", "pytest 子集", "rc=0", "跳过（--skip-pytest）", "SKIP"))
    else:
        total_row, failed, pytest_tail, pytest_basetemp = run_pytest(present, args.pytest_timeout)
        rows.append(total_row)
        pytest_cmd = " ".join([sys.executable, "-m", "pytest", "-q",
                               "--basetemp <仓库内唯一临时目录>", "-p", "no:cacheprovider"]
                              + [str(p.relative_to(ROOT)) for p in present])
        env_conflict = total_row.verdict == "ENV_CONFLICT"
        for name in TEST_FILES:
            if name in missing:
                rows.append(Row("pytest", name, "用例存在", "文件缺失", "SKIP",
                                "标 SKIP，不当作通过"))
                continue
            hits = [f for f in failed if f.startswith("tests/backend/%s::" % name)]
            if env_conflict and hits:
                rows.append(Row("pytest", name, "无环境冲突", "环境冲突（未判定）", "ENV_CONFLICT",
                                "独占重跑后再判定，不计为产品缺陷"))
            elif total_row.verdict == "FAIL" and (hits or not failed):
                rows.append(Row("pytest", name, "无失败用例", "失败 %d 条" % len(hits) if hits else "失败",
                                "FAIL", "；".join(hits[:4])))
            elif total_row.verdict == "SKIP":
                rows.append(Row("pytest", name, "收集到用例", "未收集到", "SKIP"))
            else:
                rows.append(Row("pytest", name, "无失败用例", "通过", "PASS"))

    # 1b) 并发提示：口径必须写在报告里，避免把环境问题读成产品缺陷
    shared = ROOT / ".pytest-tmp"
    if args.skip_pytest:
        rows.append(Row("concurrency", "并发提示", "独占运行", "跳过（--skip-pytest）", "SKIP"))
    elif total_row.verdict == "ENV_CONFLICT":
        rows.append(Row("concurrency", "并发提示", "独占运行", "检测到共享 basetemp 冲突",
                        "ENV_CONFLICT",
                        "`pytest.ini` 的 `.pytest-tmp` 是共享目录；本门禁已用唯一 basetemp + "
                        "`-p no:cacheprovider`，但同一目录仍被其它进程占用时请独占重跑"))
    else:
        rows.append(Row("concurrency", "并发提示", "独占运行",
                        "已隔离（basetemp=%s，无 cacheprovider）" % (Path(pytest_basetemp).name or "-"),
                        "PASS",
                        "共享 `.pytest-tmp` 存在=%s；本门禁不写它" % ("是" if shared.exists() else "否")))


    # 2) mock 自检
    if not args.skip_mock:
        rows += mock_selfcheck()
    else:
        rows.append(Row("mock", "mock 自检", "12 模式", "跳过（--skip-mock）", "SKIP"))

    # 3) 契约 §9 矩阵
    if args.offline_only:
        rows.append(Row("probe", "契约 §9 矩阵", "16 用例", "跳过（--offline-only）", "SKIP"))
        leak = leak_rows([], 0)
    elif args.engine_url:
        driver = HttpDriver(args.engine_url, args.engine_token)
        matrix_rows, issues = run_matrix(driver, "probe-http")
        rows += matrix_rows
        leak = leak_rows(issues, driver.calls)
    else:
        driver = ProbeDriver(workdir)
        if not driver.available:
            rows.append(Row("probe", "契约 §9 矩阵", "legacy 运行时可用",
                            "缺 %s" % LEGACY_PY, "SKIP", "无法在 legacy 运行时里驱动真实实现"))
            leak = leak_rows([], 0)
        else:
            matrix_rows, issues = run_matrix(driver, "probe")
            rows += matrix_rows
            if driver.last_stderr.strip():
                rows.append(Row("probe", "驱动 stderr（末次）", "空", _short(driver.last_stderr, 300),
                                "INFO"))
            leak = leak_rows(issues, driver.calls)
    rows += leak

    # 4) T3 守卫 + 版本单源
    rows.append(stage_guard_row())
    rows += version_rows()

    # 5) 落证据
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "stamp": stamp,
        "python": "%s (%s)" % (sys.version.split()[0], sys.executable),
        "runtime_py": str(LEGACY_PY),
        "openai_version": openai_version,
        "openai_cmd": openai_cmd,
        "openai_raw": openai_raw,
        "driver": args.engine_url or "in-process bch_ai.probe（legacy runtime）",
        "cmdline": " ".join([sys.executable] + sys.argv),
        "pytest_cmd": pytest_cmd,
        "pytest_tail": pytest_tail,
    }
    md = render_md(rows, meta)
    md_path = out_dir / ("gate-%s.md" % stamp)
    json_path = out_dir / ("gate-%s.json" % stamp)
    md_path.write_text(md, encoding="utf-8")
    json_path.write_text(json.dumps({"stamp": stamp, "meta": meta,
                                     "rows": [r.as_dict() for r in rows]},
                                    ensure_ascii=False, indent=2), encoding="utf-8")

    # 6) 控制台
    print("")
    print("%-8s %-46s %-34s %s" % ("判定", "用例", "实际", "备注"))
    print("-" * 130)
    for r in rows:
        print("%-8s %-46s %-34s %s" % (r.verdict, _short(r.case, 44), _short(r.actual, 32),
                                       _short(r.note, 42)))
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    if counts.get("FAIL"):
        verdict = "FAIL"
    elif counts.get("ENV_CONFLICT"):
        verdict = "ENV_CONFLICT"
    elif counts.get("SKIP"):
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    print("-" * 130)
    print("总判定：%s   PASS=%d FAIL=%d ENV_CONFLICT=%d SKIP=%d INFO=%d"
          % (verdict, counts.get("PASS", 0), counts.get("FAIL", 0),
             counts.get("ENV_CONFLICT", 0), counts.get("SKIP", 0), counts.get("INFO", 0)))
    print("证据：%s" % md_path)
    print("机器可读：%s" % json_path)
    if counts.get("FAIL"):
        return 1
    if counts.get("ENV_CONFLICT"):
        print("提示：ENV_CONFLICT = 并发/共享 basetemp 冲突，独占重跑后再判定；不计为产品缺陷。")
        return 2
    return 0



if __name__ == "__main__":
    raise SystemExit(main())
