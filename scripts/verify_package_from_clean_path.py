"""Verify a delivered package runs from a fresh, unrelated directory.

The acceptance bar is a machine that never had the old product: everything must
come from the delivered tree. This script

1. extracts the shipped ZIP (or takes an already installed root) into a short
   unrelated directory,
2. runs the packaged shell self-test with an empty data directory and checks the
   original engine, its module inventory, and the bundled Node/Hypit/browser/
   Kino/FFmpeg probes,
3. starts the *packaged* engine interpreter directly and proves the original
   UI's own session flow: bare `/api/*` is rejected, the derived workbench entry
   issues an HttpOnly cookie, and that cookie can read the module list.
"""
from __future__ import annotations

import argparse
import http.cookiejar
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import re
import urllib.request
import zipfile
from pathlib import Path

TOKEN = "package-verify-token"


def _http(url: str, opener=None, headers: dict | None = None, timeout: float = 20):
    # 旧服务端会关闭空闲连接；复用 keep-alive socket 会随机 WinError 10053。
    merged = {"Connection": "close"}
    merged.update(headers or {})
    request = urllib.request.Request(url, headers=merged)
    if opener is None:
        return urllib.request.urlopen(request, timeout=timeout)
    return opener.open(request, timeout=timeout)


def engine_health_ok(health: dict | None) -> bool:
    """真服务端契约：/api/compat/health 只给 status 和 legacy_health_error，没有 ok 字段。"""
    if not isinstance(health, dict):
        return False
    if health.get("status") != "ok":
        return False
    return not str(health.get("legacy_health_error") or "").strip()


def summarize_health(health: dict | None) -> dict:
    """把原始 health 响应收敛成可断言的三个字段，供 sessions 与 checks 共用。"""
    if not isinstance(health, dict):
        return {"health_ok": False, "health_status": None, "health_error": ""}
    return {
        "health_ok": engine_health_ok(health),
        "health_status": health.get("status"),
        "health_error": str(health.get("legacy_health_error") or ""),
    }


def make_decoy_engine(work: Path) -> Path:
    """造一个看起来像引擎、跑起来必然失败的“旧安装”，用于证明冻结产物不吃外部覆盖。"""
    # 结构故意和真引擎一致：app/src/legacy_bootstrap.py + runtime/python/python.exe。
    # 一旦冻结产物真的读了 JIURI_LEGACY_DIR，它就会启动这个必然自尽的假引擎。
    legacy = work / "decoy-old-install" / "legacy"
    src = legacy / "app" / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "legacy_bootstrap.py").write_text(
        "raise SystemExit('decoy engine must never run')\n", encoding="utf-8")
    runtime = legacy / "runtime" / "python"
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "python.exe").write_text("not a real interpreter", encoding="utf-8")
    return legacy


def run_smoke(app_root: Path, data_dir: Path, out_json: Path,
              extra_env: dict | None = None, timeout: float = 600) -> dict:
    exe = app_root / "九日AI剪辑.exe"
    if not exe.is_file():
        raise SystemExit("交付包缺少主程序：%s" % exe)
    # 只在当前环境之上叠加调用方显式指定的变量（例如诱饵覆盖探测用的 JIURI_LEGACY_DIR）。
    env = dict(os.environ)
    env.update(extra_env or {})
    stdout_path = out_json.with_suffix(".stdout.txt")
    # --keep 复用同一目录时，上一轮的 ok:true 报告会让本轮失败看起来通过。
    out_json.unlink(missing_ok=True)
    with stdout_path.open("w", encoding="utf-8") as log:
        proc = subprocess.run([str(exe), "--smoke", "--smoke-out", str(out_json),
                               "--data-dir", str(data_dir)],
                              cwd=str(app_root), env=env, stdout=log,
                              stderr=subprocess.STDOUT, timeout=timeout)
    if proc.returncode != 0:
        # 进程失败即失败，哪怕它顺手写出了 ok:true 的报告。
        raise SystemExit("自检进程非零退出（exit=%s，日志 %s）" % (proc.returncode, stdout_path))
    if not out_json.is_file():
        raise SystemExit("自检未输出结果（exit=%s，日志 %s）" % (proc.returncode, stdout_path))
    return json.loads(out_json.read_text(encoding="utf-8"))


def probe_engine_sessions(app_root: Path, data_dir: Path, timeout: float = 240) -> dict:
    """Drive the packaged engine exactly like the shell supervisor does."""
    python = app_root / "legacy" / "runtime" / "python" / "python.exe"
    src = app_root / "legacy" / "app" / "src"
    data = data_dir / "engine-probe"
    data.mkdir(parents=True, exist_ok=True)
    result: dict = {"python": str(python), "src": str(src), "data": str(data)}
    if not python.is_file() or not (src / "legacy_bootstrap.py").is_file():
        result["error"] = "包内缺少引擎解释器或 legacy_bootstrap.py"
        return result
    # 和 desktop/legacy_supervisor.start() 一致：包内解释器只吃「包的」环境。
    # 开发机的 PYTHONHOME/PYTHONPATH/VIRTUAL_ENV/PYTHONSTARTUP 会让它读到外部
    # stdlib/site-packages；不关 pyc 落盘则会让探针自己在交付树里写出
    # legacy/app/src/__pycache__/*.pyc，逐文件清单校验随即失败。
    # 只改子进程 env，父进程 os.environ 保持原样。
    env = dict(os.environ)
    for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PYTHONSTARTUP"):
        env.pop(name, None)
    env.update({"BCH_STORE_DIR": str(data), "PYTHONIOENCODING": "utf-8",
                # 探针只做观测：禁写 pyc / 禁用户 site，UTF-8 保证日志与 JSON 稳定。
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
                "PYTHONUTF8": "1",
                "BCH_PACKAGE_ROOT": str(app_root / "legacy")})
    log_path = data_dir / "engine-probe.log"
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen([str(python), str(src / "legacy_bootstrap.py"), "--port", "0",
                                 "--token", TOKEN, "--data-dir", str(data),
                                 "--log-level", "warning"],
                                cwd=str(src), env=env, stdout=log, stderr=subprocess.STDOUT)
    # 引擎按端口段自选端口，握手文件位置随配置不同；直接从它自己的启动行取地址。
    base = ""
    deadline = time.time() + timeout
    pattern = re.compile(r"https?://127\.0\.0\.1:(\d+)")
    try:
        while time.time() < deadline:
            if log_path.is_file():
                text = log_path.read_text(encoding="utf-8", errors="replace")
                found = pattern.findall(text)
                if found:
                    base = "http://127.0.0.1:%s" % found[-1]
                    break
            if proc.poll() is not None:
                result["error"] = "引擎提前退出（exit=%s），见 %s" % (proc.returncode, log_path)
                return result
            time.sleep(0.5)
        if not base:
            result["error"] = "引擎未在 %.0fs 内握手（%s）" % (timeout, log_path)
            return result
        result["base_url"] = base
        auth = {"X-BCH-Token": TOKEN}
        with _http(base + "/api/compat/health", headers=auth) as resp:
            health = json.loads(resp.read().decode("utf-8"))
        # 真实的 /api/compat/health 返回 status='ok'|'degraded' 与 legacy_health_error，
        # 从来没有 ok 字段；按 status 判定并把证据留在 sessions 里。
        result.update(summarize_health(health))
        with _http(base + "/api/modules", headers=auth) as resp:
            with_token = json.loads(resp.read().decode("utf-8"))
        listed_token = with_token.get("modules") if isinstance(with_token, dict) else with_token
        result["modules_with_token"] = len(listed_token or [])
        workbench = health.get("workbench_url") or ""
        result["session_auth_flag"] = bool(health.get("session_auth"))
        result["workbench_url_present"] = bool(workbench)
        try:
            with _http(base + "/api/modules") as resp:
                result["unsigned_api"] = resp.status
        except urllib.error.HTTPError as exc:
            result["unsigned_api"] = exc.code
        if not workbench:
            return result
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        with opener.open(workbench, timeout=25) as resp:
            body = resp.read(6000).decode("utf-8", "replace")
            result["workbench_status"] = resp.status
            result["workbench_is_original_ui"] = "switchTab" in body or "bch" in body.lower()
        result["cookies"] = [{"name": c.name, "path": c.path,
                              "httponly": c.has_nonstandard_attr("HttpOnly"),
                              "samesite": c.get_nonstandard_attr("SameSite")} for c in jar]
        with opener.open(base + "/api/modules", timeout=25) as resp:
            modules = json.loads(resp.read().decode("utf-8"))
        listed = modules.get("modules") if isinstance(modules, dict) else modules
        result["modules_via_cookie"] = len(listed or [])
        return result
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()


def build_checks(report: dict, app_root: Path, decoy: Path, smoke: dict) -> dict:
    """把采集到的报告折算成逐项检查；纯函数，便于单测。"""
    sessions = report.get("sessions") or {}
    legacy = report.get("legacy") or {}
    deps = report.get("dependencies") or {}
    webview2 = report.get("webview2_redist") or {}
    # runtime_python 记录在 override_probe 里（report["legacy"] 不含该字段）。
    runtime_python = (report.get("override_probe") or {}).get("runtime_python") or ""
    return {
        "smoke": bool(report.get("smoke_ok")),
        "legacy_ready": bool(legacy.get("ready")),
        "module_count_21": legacy.get("module_count") == 21,
        "session_auth": bool(legacy.get("session_auth")),
        # 同一次 smoke 里的覆盖探测：引擎解释器仍在包内，且输出中没出现诱饵路径。
        "external_override_ignored": (
            bool(runtime_python)
            and Path(runtime_python).resolve().is_relative_to(app_root.resolve())
            and str(decoy).lower() not in json.dumps(smoke, ensure_ascii=False).lower()
        ),
        "hypit_self_contained": bool(deps.get("hypit_self_contained")),
        "hypit_browser_bundled": bool(deps.get("hypit_browser_present")),
        "kino_ok": bool(deps.get("kino_ok")),
        "ffmpeg_bundled": bool(report.get("ffmpeg_bundled")),
        # 独立检查：兼容层自报 status 必须是 ok 且没有 legacy_health_error。
        "engine_health_ok": bool(sessions.get("health_ok")),
        "unsigned_api_denied": sessions.get("unsigned_api") == 401,
        "cookie_workbench_200": sessions.get("workbench_status") == 200,
        "cookie_reads_modules": (sessions.get("modules_via_cookie") or 0) == 21,
        "token_reads_modules": (sessions.get("modules_with_token") or 0) == 21,
        "no_user_data_in_package": not report.get("writes_inside_package"),
        "no_paths_outside_package": not report.get("paths_outside_package"),
        "webview2_offline_bundled": bool(webview2.get("present"))
                                    and (webview2.get("bytes") or 0) > 200 * 1024 * 1024,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", default="")
    ap.add_argument("--app-root", default="")
    ap.add_argument("--work", default=r"C:\jr-verify")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)

    # 子进程的 cwd 是 app_root，相对 work 会让诱饵覆盖路径按错误基准解析。
    work = Path(args.work).resolve()
    if work.exists() and not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    report: dict = {"tool": "verify_package_from_clean_path.py",
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "work": str(work)}
    app_root = work / "pkg"
    try:
        if args.zip:
            app_root.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(args.zip) as archive:
                archive.extractall(app_root)
            report["extracted_from"] = str(Path(args.zip).resolve())
        else:
            app_root = Path(args.app_root).resolve()
        report["app_root"] = str(app_root)
        data_dir = work / "userdata"
        data_dir.mkdir(parents=True, exist_ok=True)
        # 诱饵“旧安装”：把 JIURI_LEGACY_DIR 指向它。冻结产物若真吃外部覆盖，
        # 引擎就会去跑这个必然自尽的假引擎，同一次 smoke 即可暴露。
        decoy = make_decoy_engine(work)
        report["override_probe"] = {"decoy": str(decoy)}
        out = work / "smoke.json"
        smoke = run_smoke(app_root, data_dir, out,
                          extra_env={"JIURI_LEGACY_DIR": str(decoy)})
        report["smoke_ok"] = bool(smoke.get("ok"))
        report["version"] = smoke.get("version")
        report["ffmpeg_bundled"] = str(smoke.get("ffmpegPath") or "").lower().startswith(
            str(app_root).lower())
        legacy = smoke.get("legacy") or {}
        report["legacy"] = {
            "ready": legacy.get("ready"),
            "source_version": legacy.get("source_version"),
            "module_count": legacy.get("module_count"),
            "session_auth": legacy.get("session_auth"),
            "workbench_url": legacy.get("workbench_url", ""),
            "error": legacy.get("error", ""),
        }
        report["override_probe"]["runtime_python"] = legacy.get("runtime_python", "")
        deps = legacy.get("packaged_dependencies") or {}
        hypit = deps.get("hypit") or {}
        kino = deps.get("kino") or {}
        report["dependencies"] = {
            "hypit_self_contained": hypit.get("self_contained"),
            "hypit_catalog_paths_packaged": (hypit.get("catalog") or {}).get("paths_packaged"),
            "hypit_browser_version": (hypit.get("browser") or {}).get("version"),
            "hypit_browser_present": (hypit.get("browser") or {}).get("present"),
            "kino_ok": kino.get("ok"),
            "kino_version": kino.get("version"),
            "kino_python": kino.get("python"),
        }
        wv2 = app_root / "redist" / "WebView2" / "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
        report["webview2_redist"] = {
            "path": str(wv2),
            "present": wv2.is_file(),
            "bytes": wv2.stat().st_size if wv2.is_file() else 0,
            "sha256": (hashlib.sha256(wv2.read_bytes()).hexdigest() if wv2.is_file() else ""),
        }
        report["sessions"] = probe_engine_sessions(app_root, data_dir)
        portable = legacy.get("portable") or {}
        report["writes_inside_package"] = [
            key for key in ("config_file", "material_root", "output_root", "store_dir")
            if str(portable.get(key) or "").lower().startswith(str(app_root).lower())]
        outside = [value for value in (report["dependencies"].get("kino_python") or "",
                                       legacy.get("runtime_python") or "") if value]
        report["paths_outside_package"] = [p for p in outside
                                          if not Path(p).resolve().is_relative_to(app_root.resolve())]
        checks = build_checks(report, app_root, decoy, smoke)
        report["checks"] = checks
        report["ok"] = all(checks.values())
        return 0 if report["ok"] else 1
    finally:
        (work / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
        print(json.dumps({"ok": report.get("ok"),
                          "failed": [k for k, v in (report.get("checks") or {}).items() if not v],
                          "result": str(work / "result.json")}, ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
