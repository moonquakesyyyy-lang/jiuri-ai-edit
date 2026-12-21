#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随包 onedir 最小本地业务验证（不是 import/版本自检）。

真实执行并用随包 ffprobe/ffmpeg 独立核验：
  1. 包内 ffmpeg 生成 3s / 320x240 / 24fps 彩条 + 正弦音轨；
  2. 包内 runtime/python 调用原 bch_kinocut_adapter：trim 500..1500ms → resize 160x120；
  3. 包内 Hypit CLI media cut，并用包内 Chrome headless shell 截本地 HTML。
产物逐项 ffprobe + 整片解码；命令/回执/工具身份/sha256 写入 work/result.json。
失败也写报告并非零退出；hypit_full_build_verified 恒 false（未做 Build）。

用法:
  python scripts/verify_local_media_business.py --app-root <交付onedir> \
      --work <包外全新目录> [--timeout 900] [--command-timeout 240]
宿主 Python 只做驱动；子进程只用包内 Python/Node/FFmpeg/FFprobe/Chrome。
"""
from __future__ import annotations
import argparse, hashlib, json, os, subprocess, sys, tempfile, time, traceback
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
DROP_ENV = ("NODE_OPTIONS", "NODE_PATH", "NODE_EXTRA_CA_CERTS", "PYTHONPATH",
            "PYTHONHOME", "PYTHONSTARTUP", "PYTHONEXECUTABLE", "VIRTUAL_ENV",
            "CONDA_PREFIX", "CONDA_DEFAULT_ENV")
REQUIRED_CHECKS = ("input_generated", "kinocut_steps", "kinocut_artifacts",
                   "hypit_media_cut", "hypit_capture")
_ACTIVE = set()

class VerifyError(RuntimeError):
    pass

def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def _tail(text, limit=6000):
    return (text or "")[-limit:]

def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def _inside(path, root, label):
    p, root = Path(path).resolve(), Path(root).resolve()
    if not p.is_relative_to(root):
        raise VerifyError("%s 不在包内：%s" % (label, p))
    return p

def require_artifact(path, work):
    p = Path(path)
    p = (Path(work) / p).resolve() if not p.is_absolute() else p.resolve()
    if not p.is_relative_to(Path(work).resolve()):
        raise VerifyError("产物路径越界：%s 不在 work 内" % p)
    if not p.is_file() or p.stat().st_size <= 0:
        raise VerifyError("产物缺失或为空：%s" % p)
    return p

def png_dimensions(path):
    data = Path(path).read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise VerifyError("PNG 魔数/IHDR 无效：%s" % path)
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0:
        raise VerifyError("PNG 尺寸无效：%s" % path)
    return width, height

def resolve_bundle(app_root):
    app_root, legacy = Path(app_root).resolve(), Path(app_root).resolve() / "legacy"
    catalog_path = legacy / "vendor" / "hypit" / "catalog.json"
    if not catalog_path.is_file():
        raise VerifyError("app-root 不是交付 onedir：缺少 %s" % catalog_path)
    try:
        rel = json.loads(catalog_path.read_text(encoding="utf-8"))["candidates"][0]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise VerifyError("catalog.json 结构异常：%s" % exc)

    def packed(relative, label):
        p = (legacy / relative).resolve()
        if not p.is_file():
            raise VerifyError("%s 缺失：%s" % (label, p))
        return _inside(p, app_root, label)

    return {
        "root": app_root, "app_src": (legacy / "app/src").resolve(),
        "python": packed("runtime/python/python.exe", "包内 Python(runtime)"),
        "kino_python": packed("runtime/kino/python.exe", "包内 Python(kino)"),
        "node": packed(rel["node"]["path"], "包内 Node"),
        "cli": packed(rel["cli"]["path"], "包内 Hypit CLI"),
        "chrome": packed(rel["chrome"]["real"]["path"], "包内 Chrome"),
        "ffmpeg": packed(rel["ffmpeg"]["path"], "包内 FFmpeg"),
        "ffprobe": packed(rel["ffprobe"]["path"], "包内 FFprobe"),
        "adapter": packed("app/src/bch_kinocut_adapter.py", "原 Kino adapter"),
        "worker": packed("app/src/bch_kinocut_worker.py", "原 Kino worker")}

def prepare_work_dir(work, app_root):
    work, app_root = Path(work).resolve(), Path(app_root).resolve()
    if work.is_relative_to(app_root):
        raise VerifyError("work 必须在包外，禁止写入交付目录：%s" % work)
    if work.exists():
        raise VerifyError("work 必须是全新目录（已存在）：%s" % work)
    work.mkdir(parents=True)
    for name in ("tmp", "home", "logs", "tmp/appdata", "tmp/localappdata"):
        (work / name).mkdir(parents=True, exist_ok=True)
    return work

def build_env(bundle, work, base=None):
    base, work = dict(os.environ if base is None else base), Path(work).resolve()
    root = base.get("SYSTEMROOT") or r"C:\Windows"
    system32 = str(Path(root) / "System32")
    env = {
        "SYSTEMROOT": root, "SYSTEMDRIVE": base.get("SYSTEMDRIVE") or root[:2],
        "WINDIR": base.get("WINDIR") or root,
        "COMSPEC": base.get("COMSPEC") or str(Path(system32) / "cmd.exe"),
        "PATHEXT": base.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD",
        "OS": base.get("OS") or "Windows_NT",
        "PATH": os.pathsep.join(dict.fromkeys(
            [str(Path(bundle["ffmpeg"]).parent), system32, root])),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
        "TEMP": str(work / "tmp"), "TMP": str(work / "tmp"), "TMPDIR": str(work / "tmp"),
        "HOME": str(work / "home"), "USERPROFILE": str(work / "home"),
        "APPDATA": str(work / "tmp" / "appdata"),
        "LOCALAPPDATA": str(work / "tmp" / "localappdata"),
        "BCH_FFMPEG_DIR": str(Path(bundle["ffmpeg"]).parent),
        "BCH_KINO_PYTHON": str(bundle["kino_python"])}
    for key in DROP_ENV:
        env.pop(key, None)
    return env

def kill_tree(proc):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=20)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass

def kill_active():
    for proc in list(_ACTIVE):
        kill_tree(proc)
    _ACTIVE.clear()

def run_cmd(argv, *, env, cwd, timeout, label=""):
    argv, started = [str(a) for a in argv], time.monotonic()
    kwargs = dict(cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, **kwargs)
    _ACTIVE.add(proc)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=20)
        except Exception:
            out, err = "", ""
    finally:
        _ACTIVE.discard(proc)
    return {"label": label, "argv": argv, "returncode": proc.returncode,
            "timed_out": timed_out, "stdout": _tail(out), "stderr": _tail(err),
            "seconds": round(time.monotonic() - started, 3)}

def must_run(record):
    if record["timed_out"]:
        raise VerifyError("%s 超时（%.0fs）" % (record["label"], record["seconds"]))
    if record["returncode"] != 0:
        raise VerifyError("%s 退出码 %s：%s" % (record["label"], record["returncode"],
                          (record["stderr"] or record["stdout"] or "").strip()[-800:]))
    return record

def probe_media(ffprobe, path, *, env, cwd, timeout):
    rec = must_run(run_cmd([ffprobe, "-v", "error", "-show_streams", "-show_format",
                            "-of", "json", str(path)], env=env, cwd=cwd,
                           timeout=timeout, label="ffprobe %s" % Path(path).name))
    try:
        data = json.loads(rec["stdout"])
    except Exception as exc:
        raise VerifyError("ffprobe 输出不是 JSON：%s" % exc)
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {}) or {}
    duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
    return rec, {"width": int(video.get("width") or 0),
                 "height": int(video.get("height") or 0),
                 "duration_ms": int(round(duration * 1000)),
                 "has_audio": any(s.get("codec_type") == "audio" for s in streams),
                 "video_codec": video.get("codec_name"),
                 "format": (data.get("format") or {}).get("format_name")}

def assert_media(info, width, height, duration_ms, has_audio, tolerance_ms):
    errors = []
    if info["width"] != width or info["height"] != height:
        errors.append("尺寸 %sx%s ≠ 期望 %sx%s" % (info["width"], info["height"], width, height))
    if abs(info["duration_ms"] - duration_ms) > tolerance_ms:
        errors.append("时长 %sms 超出 %sms±%sms" % (info["duration_ms"], duration_ms, tolerance_ms))
    if has_audio is not None and info["has_audio"] != has_audio:
        errors.append("音轨=%s ≠ 期望 %s" % (info["has_audio"], has_audio))
    if errors:
        raise VerifyError("；".join(errors))

def full_decode(ffmpeg, path, *, env, cwd, timeout):
    return must_run(run_cmd([ffmpeg, "-v", "error", "-xerror", "-i", str(path),
                             "-f", "null", "-"], env=env, cwd=cwd, timeout=timeout,
                            label="ffmpeg full-decode %s" % Path(path).name))

def inspect_artifact(bundle, env, work, path, width, height, duration_ms,
                     has_audio, tolerance_ms, timeout):
    path = require_artifact(path, work)
    prec, info = probe_media(bundle["ffprobe"], path, env=env, cwd=work, timeout=timeout)
    assert_media(info, width, height, duration_ms, has_audio, tolerance_ms)
    dec = full_decode(bundle["ffmpeg"], path, env=env, cwd=work, timeout=timeout)
    return {"path": str(path), "sha256": sha256(path), "probe": info,
            "ffprobe": prec, "decode": dec}

INPUT_LAVFI = "testsrc2=size=320x240:rate=24:duration=3"

def generate_input(bundle, env, work, timeout):
    target = Path(work) / "input.mp4"
    rec = run_cmd([
        bundle["ffmpeg"], "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", INPUT_LAVFI,
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-shortest", str(target)],
        env=env, cwd=work, timeout=timeout, label="bundled ffmpeg input")
    must_run(rec)
    prec, info = probe_media(bundle["ffprobe"], target, env=env, cwd=work, timeout=timeout)
    assert_media(info, 320, 240, 3000, True, 250)
    return {"command": rec, "probe": info, "ffprobe": prec,
            "path": str(target), "sha256": sha256(target)}

KINO_HELPER = '''# -*- coding: utf-8 -*-
import json, sys
from pathlib import Path
sys.path.insert(0, {app_src})
import bch_kinocut_adapter as A
work = Path({work})
ctx = {{"output_root": str(work), "materials": {{"src": {{"path": str(work / "input.mp4")}}}},
       "exec_id": "local-media-verify", "job_id": "local-media-verify"}}
steps = [
 {{"step_id": "s1", "tool": "trim", "params": {{"start_ms": 500, "duration_ms": 1000, "accurate": True}},
   "input": "material:src", "output": "kino_trim.mp4",
   "check": {{"width": 320, "height": 240, "duration_ms": 1000, "duration_tolerance_ms": 250, "has_audio": True}}}},
 {{"step_id": "s2", "tool": "resize", "params": {{"width": 160, "height": 120}},
   "input": "step:s1", "output": "kino_resize.mp4",
   "check": {{"width": 160, "height": 120, "duration_ms": 1000, "duration_tolerance_ms": 250, "has_audio": True}}}}]
results = []
for step in steps:
    res = A.execute_step(step, ctx)
    results.append(res)
    if res.get("status") != "done":
        break
payload = {{"results": results, "prev_outputs": ctx.get("_kino_prev_outputs") or {{}},
           "adapter": A.__file__, "worker": str(A.WORKER), "ffmpeg": str(A.FFMPEG),
           "ffprobe": str(A.FFPROBE), "python": sys.executable}}
print("KINO_RESULT_JSON:" + json.dumps(payload, ensure_ascii=False))
sys.exit(0 if len(results) == len(steps) and all(r.get("status") == "done" for r in results) else 1)
'''

def run_kinocut(bundle, env, work, timeout):
    helper = Path(work) / "kino_steps.py"
    helper.write_text(KINO_HELPER.format(app_src=repr(str(bundle["app_src"])),
                                         work=repr(str(Path(work).resolve()))), encoding="utf-8")
    rec = run_cmd([bundle["python"], "-X", "utf8", str(helper)], env=env, cwd=work,
                  timeout=timeout, label="bundled runtime/python + original bch_kinocut_adapter")
    must_run(rec)
    payload = None
    for line in rec["stdout"].splitlines():
        if line.startswith("KINO_RESULT_JSON:"):
            payload = json.loads(line[len("KINO_RESULT_JSON:"):])
    if payload is None:
        raise VerifyError("Kino helper 未输出结果 JSON")
    results = payload.get("results") or []
    if len(results) != 2 or any(r.get("status") != "done" for r in results):
        raise VerifyError("Kino trim/resize 未全部 done：%s" % json.dumps(
            [r.get("status") for r in results], ensure_ascii=False))
    identity = {key: str(payload.get(key)) for key in
                ("adapter", "worker", "python", "ffmpeg", "ffprobe")}
    for key, want in (("adapter", bundle["adapter"]), ("worker", bundle["worker"]),
                      ("python", bundle["python"]), ("ffmpeg", bundle["ffmpeg"]),
                      ("ffprobe", bundle["ffprobe"])):
        got = _inside(identity[key], bundle["root"], key)
        if got != Path(want).resolve():
            raise VerifyError("%s 不是包内原工具：%s" % (key, got))
    identity["worker_python"], identity["receipts"] = [], []
    for res in results:
        evidence = res.get("evidence") or {}
        worker_python = evidence.get("worker_python")
        if not worker_python:
            raise VerifyError("步骤 %s 未记录 worker_python" % res.get("step_id"))
        wp = _inside(worker_python, bundle["root"], "worker_python")
        if wp != Path(bundle["kino_python"]).resolve():
            raise VerifyError("worker_python 不是包内 kino Python：%s" % wp)
        identity["worker_python"].append(str(wp))
        if evidence.get("receipt"):
            identity["receipts"].append(str(evidence["receipt"]))
    artifacts = {}
    for name, size in (("kino_trim.mp4", (320, 240)), ("kino_resize.mp4", (160, 120))):
        artifacts[name] = inspect_artifact(bundle, env, work, Path(work) / name,
                                           size[0], size[1], 1000, True, 250, timeout)
    return {"command": rec, "results": results, "identity": identity, "artifacts": artifacts}

def run_hypit_media_cut(bundle, env, work, source, timeout):
    target = Path(work) / "hypit_cut.mp4"
    if target.exists():
        raise VerifyError("Hypit cut 目标已存在：%s" % target)
    rec = run_cmd([bundle["node"], bundle["cli"], "media", "cut", str(source),
                   "--start", "0.5", "--end", "1.5", "--to", str(target)],
                  env=env, cwd=work, timeout=timeout, label="bundled Hypit CLI media cut")
    must_run(rec)
    return {"command": rec, "artifact": inspect_artifact(
        bundle, env, work, target, 320, 240, 1000, True, 250, timeout)}

def run_hypit_capture(bundle, env, work, timeout):
    page, target = Path(work) / "page.html", Path(work) / "page.png"
    page.write_text("<!doctype html><html><head><meta charset='utf-8'><style>"
                    "html,body{margin:0;width:100%;height:100%;background:#123456}"
                    "h1{color:#fff;font:700 28px sans-serif;margin:0;padding:24px}"
                    "</style></head><body><h1>local capture</h1></body></html>", encoding="utf-8")
    if target.exists():
        raise VerifyError("capture 目标已存在：%s" % target)
    rec = run_cmd([bundle["node"], bundle["cli"], "capture", "screenshot", str(page),
                   "--to", str(target), "--browser", str(bundle["chrome"]),
                   "--viewport", "320x240", "--timeout-ms", "60000", "--json"],
                  env=env, cwd=work, timeout=timeout, label="bundled Hypit CLI capture screenshot")
    must_run(rec)
    require_artifact(target, work)
    width, height = png_dimensions(target)
    if (width, height) != (320, 240):
        raise VerifyError("截图尺寸 %sx%s ≠ 320x240" % (width, height))
    marker = rec["stdout"].find('"format": "hypit.capture@1"')
    if marker < 0:
        raise VerifyError("capture --json 未输出可解析结果")
    try:
        outputs = json.loads(rec["stdout"][rec["stdout"].rfind("{", 0, marker):])
    except Exception as exc:
        raise VerifyError("capture --json 解析失败：%s" % exc)
    reported = (outputs.get("outputs") or [{}])[0]
    if (reported.get("width"), reported.get("height")) != (320, 240):
        raise VerifyError("capture 自报尺寸与 PNG 不符：%s" % reported)
    if "--browser-cache" in rec["argv"] or "install-browser" in rec["argv"]:
        raise VerifyError("capture 命令包含浏览器下载/缓存选项")
    return {"command": rec, "artifact": {
        "path": str(target), "sha256": sha256(target), "width": width,
        "height": height, "outputs": outputs}}

def report_target(work, app_root):
    try:
        resolved = Path(work).resolve()
    except OSError:
        resolved = Path(work).absolute()
    if resolved.is_relative_to(Path(app_root).resolve()):
        return Path(app_root).resolve().parent / "local-media-business-result.json"
    return resolved / "result.json"

def _dump(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)

def write_report(work, app_root, report):
    path = report_target(work, app_root)
    report["report_path"] = str(path)
    try:
        _dump(path, report)
    except OSError:
        path = Path(tempfile.mkdtemp(prefix="jiuri-local-media-verify-")) / "result.json"
        report["report_path"] = str(path)
        _dump(path, report)
    return path

def is_ok(checks):
    return all(checks.get(name) is True for name in REQUIRED_CHECKS)

def _left(deadline, command_timeout):
    remaining = deadline - time.monotonic()
    if remaining <= 1:
        raise VerifyError("达到硬超时")
    return max(1.0, min(float(command_timeout), remaining))

def log(message):
    print("[verify] %s" % message, file=sys.stderr, flush=True)

def run_flow(bundle, work, env, report, deadline, command_timeout):
    checks, steps = report["checks"], report["steps"]
    log("生成包内 FFmpeg 测试素材")
    steps["input"] = generate_input(bundle, env, work, _left(deadline, command_timeout))
    checks["input_generated"] = True
    log("运行原 Kino adapter trim + resize（包内 runtime/python）")
    steps["kinocut"] = run_kinocut(bundle, env, work, _left(deadline, command_timeout))
    checks["kinocut_steps"] = checks["kinocut_artifacts"] = True
    log("运行包内 Hypit CLI media cut")
    steps["hypit_media_cut"] = run_hypit_media_cut(
        bundle, env, work, Path(work) / "input.mp4", _left(deadline, command_timeout))
    checks["hypit_media_cut"] = True
    log("运行包内 Hypit CLI capture（包内 Chrome）")
    steps["hypit_capture"] = run_hypit_capture(bundle, env, work,
                                               _left(deadline, command_timeout))
    checks["hypit_capture"] = True

def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="随包 Kino/Hypit 最小本地业务验证（非 import/版本自检）")
    parser.add_argument("--app-root", required=True, help="交付 onedir（含 legacy/）")
    parser.add_argument("--work", required=True, help="全新目录，必须在包外")
    parser.add_argument("--timeout", type=int, default=900, help="总硬超时秒数")
    parser.add_argument("--command-timeout", type=int, default=240, help="单命令超时秒数")
    args = parser.parse_args(argv)
    if args.timeout <= 0 or args.command_timeout <= 0:
        parser.error("timeout 必须为正数")
    return args

def main(argv=None):
    args = parse_args(argv)
    app_root, work = Path(args.app_root).resolve(), Path(args.work)
    report = {
        "ok": False, "started_at": _now(), "app_root": str(app_root), "work": str(work),
        "hard_timeout_s": args.timeout, "command_timeout_s": args.command_timeout,
        "checks": {}, "steps": {}, "hypit_full_build_verified": False,
        "scope": ("随包 onedir 最小本地业务：原 Kino adapter trim+resize、"
                  "包内 Hypit CLI media cut、包内 Chrome 截图；不含 Hypit Build/云模型"),
        "notes": ["Hypit media cut / capture 是 CLI 本地业务，不等同 Hypit Build 全链路",
                  "未调用云模型/计费接口，未写入任何 API key；未绕过原执行门禁"]}
    try:
        bundle = resolve_bundle(app_root)
        report["bundle"] = {k: str(v) for k, v in bundle.items()}
        work = prepare_work_dir(work, app_root)
        report["work"] = str(work)
        env = build_env(bundle, work)
        report["environment"] = {
            "driver_python": sys.executable, "PATH": env["PATH"], "TEMP": env["TEMP"],
            "PYTHONDONTWRITEBYTECODE": env["PYTHONDONTWRITEBYTECODE"],
            "PYTHONNOUSERSITE": env["PYTHONNOUSERSITE"],
            "BCH_KINO_PYTHON": env["BCH_KINO_PYTHON"], "dropped": list(DROP_ENV)}
        run_flow(bundle, work, env, report, time.monotonic() + args.timeout,
                 args.command_timeout)
        report["ok"] = is_ok(report["checks"])
        if report["ok"]:
            report["conclusion"] = ("最小本地业务通过：Kino trim+resize 与 Hypit media cut/"
                                    "capture 均真实执行并独立 ffprobe/整片解码核验；"
                                    "Hypit Build 未验证。")
    except Exception:
        report["ok"] = False
        report["error"] = traceback.format_exc(limit=12)
    finally:
        kill_active()
        report["finished_at"] = _now()
        path = write_report(work, app_root, report)
        print(json.dumps({"ok": report["ok"], "report": str(path),
                          "error": (report.get("error") or "").strip().splitlines()[-1:]},
                         ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
