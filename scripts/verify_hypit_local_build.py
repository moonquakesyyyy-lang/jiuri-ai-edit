#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随包 onedir Hypit 本地短视频 Build 全链路验证（无云 API、无假 key）。

真实执行（父代理调用本脚本时才发生）：
  1. 从 --app-root 的 catalog.json 绑定包内 Node / Hypit CLI / Chrome / FFmpeg / FFprobe；
  2. 在全新 --work 内初始化受管项目：产品自带 video 模板 + 包内 candidate demo.png；
  3. `hypit runtime init` 生成 starter profile，再按产品 `_runtime_profile` 语义收敛为
     html.local + media.local 两个本地 endpoint（node/chrome/ffmpeg/ffprobe 全包内），doctor 复核；
  4. `hypit plan` 零外部门禁：providerRequestCount==0、pricing.kind 全 "local"、无外部 endpoint；
  5. `hypit runtime up` → `hypit build --follow`（原 provider-html-local 真渲染）
     → `get --output <target> --to <mp4>` 导出；
  6. 包内 ffprobe 校验 128x104 / 200ms(±150ms)，包内 ffmpeg 整片 decode；
  7. finally 只对本次 profile 执行 `runtime down`。

每步 argv/rc/stdout/stderr、工具身份、profile、build 终态写入 work/result.json；失败也写并
非零退出。`hypit_full_build_verified` 仅在真终态 complete + 导出 mp4 + 尺寸/时长匹配 +
decode rc 0 全通过时为 true；服务端 API 与产品 UI 未测，恒 false。

用法:
  python scripts/verify_hypit_local_build.py --app-root <交付onedir> --work <包外全新目录> \
      [--timeout 600]
宿主 Python 只做驱动；子进程只用包内 Node/CLI/Chrome/FFmpeg/FFprobe。
"""
from __future__ import annotations
import argparse, hashlib, json, os, shutil, subprocess, sys, tempfile, time, traceback
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

DROP_ENV = ("NODE_OPTIONS", "NODE_PATH", "NODE_EXTRA_CA_CERTS", "PYTHONPATH", "PYTHONHOME",
            "PYTHONSTARTUP", "PYTHONEXECUTABLE", "VIRTUAL_ENV", "CONDA_PREFIX",
            "CONDA_DEFAULT_ENV", "CHROME_PATH", "PUPPETEER_CACHE_DIR",
            "PUPPETEER_EXECUTABLE_PATH", "HYPIT_STATE_HOME")
# 产品 Profile 语义（legacy/app/src/bch_hypit_provisioning.py:_runtime_profile 的 local_video=true 形态）
LOCAL_ENDPOINTS = {"html.local": "@hypit/provider-html-local",
                   "media.local": "@hypit/media-local"}
EXPECTED_TARGET = "final.video"
EXPECTED_WIDTH, EXPECTED_HEIGHT = 128, 104
EXPECTED_DURATION_MS, DURATION_TOLERANCE_MS = 200, 150
REQUIRED_CHECKS = ("tools_in_bundle", "profile_local_only", "plan_zero_external", "runtime_up",
                   "build_complete", "export_artifact", "media_shape", "decode_clean",
                   "daemon_clean")
_ACTIVE = set()


class VerifyError(RuntimeError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tail(text, limit=8000):
    return (text or "")[-limit:]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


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


def resolve_bundle(app_root):
    app_root, legacy = Path(app_root).resolve(), Path(app_root).resolve() / "legacy"
    catalog_path = legacy / "vendor" / "hypit" / "catalog.json"
    if not catalog_path.is_file():
        raise VerifyError("app-root 不是交付 onedir：缺少 %s" % catalog_path)
    try:
        candidate = json.loads(catalog_path.read_text(encoding="utf-8"))["candidates"][0]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise VerifyError("catalog.json 结构异常：%s" % exc)

    def packed(relative, label):
        p = _inside((legacy / relative).resolve(), app_root, label)
        if not p.is_file():
            raise VerifyError("%s 缺失：%s" % (label, p))
        return p

    bundle = {
        "root": app_root, "legacy": legacy,
        "distribution": packed("vendor/hypit/package.json", "包内 Hypit Distribution").parent,
        "node": packed(candidate["node"]["path"], "包内 Node"),
        "cli": packed(candidate["cli"]["path"], "包内 Hypit CLI"),
        "chrome": packed(candidate["chrome"]["real"]["path"], "包内 Chrome"),
        "ffmpeg": packed(candidate["ffmpeg"]["path"], "包内 FFmpeg"),
        "ffprobe": packed(candidate["ffprobe"]["path"], "包内 FFprobe"),
    }
    demo = candidate.get("demo") or {}
    if demo.get("path"):
        bundle["demo"] = packed(demo["path"], "包内 candidate demo")
        bundle["demo_sha256"] = demo.get("sha256")
        bundle["demo_bytes"] = demo.get("bytes")
    return bundle


def prepare_work_dir(work, app_root):
    work, app_root = Path(work).resolve(), Path(app_root).resolve()
    if work.is_relative_to(app_root):
        raise VerifyError("work 必须在包外，禁止写入交付目录：%s" % work)
    if work.exists():
        raise VerifyError("work 必须是全新目录（已存在）：%s" % work)
    (work / "project" / "templates" / "video").mkdir(parents=True)
    for name in ("project/assets", "output", "tmp", "home", "logs", "hoststate"):
        (work / name).mkdir(parents=True, exist_ok=True)
    return work


def _system_path_entries(root):
    """收敛 PATH 里要保留的系统目录，并给出真实存在性。

    ENV-01：原来的收敛 PATH 只有 System32 和 Windows 根目录，缺
    `System32\\WindowsPowerShell\\v1.0`——Hypit CLI 走 PowerShell 拿系统信息时会
    因为「找不到 powershell.exe」静默降级/失败，看起来像产品缺陷。
    这里显式补齐并用**目录存在性**校验；不继承宿主 PATH，也不改调用方环境。
    """
    root_path = Path(root)
    system32 = root_path / "System32"
    wanted = [
        system32,
        system32 / "WindowsPowerShell" / "v1.0",
        system32 / "Wbem",
        root_path,
    ]
    kept = [str(item) for item in wanted if item.is_dir()]
    dropped = [str(item) for item in wanted if not item.is_dir()]
    return kept, dropped


def build_env(bundle, work, base=None):
    base, work = dict(os.environ if base is None else base), Path(work).resolve()
    root = base.get("SYSTEMROOT") or r"C:\Windows"
    system32 = str(Path(root) / "System32")
    system_entries, dropped_entries = _system_path_entries(root)
    powershell = str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0")
    if os.name == "nt" and powershell not in system_entries:
        raise VerifyError(
            "系统缺少 PowerShell 目录：%s。没有它 Hypit CLI 取系统信息会失败，"
            "验证结果不代表产品缺陷；请换一台完整 Windows 或修复系统目录后重跑。"
            % powershell)
    env = {
        "SYSTEMROOT": root, "SYSTEMDRIVE": base.get("SYSTEMDRIVE") or root[:2],
        "WINDIR": base.get("WINDIR") or root,
        "COMSPEC": base.get("COMSPEC") or str(Path(system32) / "cmd.exe"),
        "PATHEXT": base.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD",
        "OS": base.get("OS") or "Windows_NT",
        "PATH": os.pathsep.join(dict.fromkeys(
            [str(Path(bundle["node"]).parent), str(Path(bundle["ffmpeg"]).parent)]
            + system_entries)),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
        "TEMP": str(work / "tmp"), "TMP": str(work / "tmp"), "TMPDIR": str(work / "tmp"),
        "HOME": str(work / "home"), "USERPROFILE": str(work / "home"),
        "APPDATA": str(work / "tmp" / "appdata"),
        "LOCALAPPDATA": str(work / "tmp" / "localappdata"),
        "BCH_FFMPEG_DIR": str(Path(bundle["ffmpeg"]).parent),
    }
    for key in DROP_ENV:
        env.pop(key, None)
    # 宿主 HYPIT_STATE_HOME 先被丢弃，再显式指向 work 内的 host state。
    env["HYPIT_STATE_HOME"] = str(work / "hoststate")
    return env


def path_facts(env):
    """给报告用：PATH 具体收敛成了什么，哪些系统目录因不存在被剔除。"""
    entries = [item for item in str(env.get("PATH") or "").split(os.pathsep) if item]
    root = env.get("SYSTEMROOT") or r"C:\Windows"
    _, dropped = _system_path_entries(root)
    return {"entries": entries, "dropped_missing": dropped,
            "powershell_dir": str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0"),
            "powershell_on_path": any(
                (Path(item) / "powershell.exe").is_file() for item in entries),
            "inherited_host_path": False}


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
    """硬超时；只跟踪并终止自己启动的 PID 树，绝不按命令行扫描杀进程。"""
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


def parse_cli_json(record, expect=None):
    """解析 CLI --json stdout：整段 JSON，或从首个 '{' 到最后一个 '}' 的机器视图。"""
    text = (record.get("stdout") or "").strip()
    machine = None
    for candidate in (text, text[text.find("{"):text.rfind("}") + 1] if "{" in text else ""):
        if not candidate:
            continue
        try:
            machine = json.loads(candidate)
            break
        except ValueError:
            continue
    if not isinstance(machine, dict):
        raise VerifyError("%s 未输出可解析的 JSON（rc=%s）：%s" % (
            record.get("label"), record.get("returncode"), (text or record.get("stderr") or "")[-400:]))
    if machine.get("format") == "hypit.cli-error@1":
        detail = machine.get("error") or {}
        raise VerifyError("%s 返回 hypit.cli-error@1 %s：%s" % (
            record.get("label"), detail.get("code"), detail.get("message")))
    if expect is not None and machine.get("format") != expect:
        raise VerifyError("%s 机器视图 format=%r ≠ %r" % (record.get("label"),
                                                          machine.get("format"), expect))
    return machine


VIDEO_SVML = """<?svml using="@hypit/markup@1"?>
<svml>
  <import as="time" from="@hypit/timeline-author@1"/>
  <import as="space" from="@hypit/spatial@1"/>
  <import as="media" from="@hypit/media@1"/>
  <import as="visual" from="@hypit/visual-track@1"/>
  <import as="film" from="@hypit/film@1"/>
  <import as="html" from="@hypit/html-video@1"/>
  <import as="style" source="./main.svs"/>

  <time:Clock id="clock" frame-rate="10"/>
  <time:Timeline id="timeline" clock={clock} end="0.2s"/>

  <space:Canvas id="canvas" width="128" height="104"/>
  <space:Frame id="full" within={canvas.bounds} left="0px" top="0px" right="128px" bottom="104px"/>
  <space:Extent id="pixel-extent" width="128" height="104"/>
  <media:Image id="pixel" src="../../assets/demo.png"/>

  <visual:Track id="picture" timeline={timeline.timeline}>
    <visual:Clip id="still" image={pixel} extent={pixel-extent}
      during={timeline.window} frame={full} z="10" fit="stretch"/>
  </visual:Track>

  <film:Film id="main" canvas={canvas.canvas} timeline={timeline.timeline}
    appearance={style.film.main}>
    <film:Track source={picture.visual}/>
  </film:Film>

  <html:Video id="final" composition={main.composition} timeline={timeline.timeline}/>
</svml>
"""
VIDEO_SVS = """<?svml using="@hypit/recipe@1"?>
<sheet version="1">
  film.main { background: #000000; }
</sheet>
"""
VIDEO_SVRUN = """<?svml using="@hypit/markup/run@1"?>
<svrun version="1">
  <author source="./main.svml"/>
  <target output="final.video"/>
</svrun>
"""


def write_project(bundle, work):
    """按产品 provisioning 的模板内容初始化项目；demo 取自包内 candidate 并校验 sha。"""
    project = Path(work) / "project"
    (project / "templates" / "video").mkdir(parents=True, exist_ok=True)
    (project / "assets").mkdir(parents=True, exist_ok=True)
    (project / "package.json").write_text(json.dumps({
        "name": "jiuri-hypit-local-build-verify", "private": True, "type": "module",
        "hypit": {"project": True}}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, text in (("main.svml", VIDEO_SVML), ("main.svs", VIDEO_SVS),
                       ("main.svrun", VIDEO_SVRUN)):
        (project / "templates" / "video" / name).write_text(text, encoding="utf-8")
    if "demo" not in bundle:
        raise VerifyError("catalog.json 候选未提供 demo 素材，无法构造本地 video 项目")
    target = project / "assets" / "demo.png"
    shutil.copyfile(bundle["demo"], target)
    got = sha256(target)
    want = bundle.get("demo_sha256")
    if want and got != want:
        raise VerifyError("候选 demo.png sha256 不匹配：%s ≠ %s" % (got, want))
    if bundle.get("demo_bytes") and target.stat().st_size != bundle["demo_bytes"]:
        raise VerifyError("候选 demo.png 字节数不匹配：%s" % target.stat().st_size)
    return {"project": str(project), "run_source": "templates/video/main.svrun",
            "templates": ["templates/video/main.svml", "templates/video/main.svs",
                          "templates/video/main.svrun"],
            "asset": {"path": str(target), "sha256": got, "bytes": target.stat().st_size}}


def local_profile(bundle):
    """产品 local_video=true 的严格两 endpoint 形态；工具路径全部绑定到包内。"""
    common = {"ffmpegPath": str(bundle["ffmpeg"]), "ffprobePath": str(bundle["ffprobe"])}
    return {
        "format": "hypit.runtime-local@1",
        "dataRoot": ".hypit/runtimes/local",
        "credentials": {},
        "endpoints": {
            "html.local": {"use": "@hypit/provider-html-local", "config": {
                "nodePath": str(bundle["node"]), "chromePath": str(bundle["chrome"]),
                "ffmpegPath": common["ffmpegPath"], "ffprobePath": common["ffprobePath"],
                "workers": 1, "defaultConcurrency": 1, "quality": "draft",
                "browserGpu": "software", "initializationTimeoutMs": 60000,
                "frameTimeoutMs": 60000, "processTimeoutMs": 180000}},
            "media.local": {"use": "@hypit/media-local", "config": {
                "ffmpegPath": common["ffmpegPath"], "ffprobePath": common["ffprobePath"],
                "defaultConcurrency": 1, "processTimeoutMs": 180000}},
        },
        "bindings": {},
    }


def inspect_profile(profile_path, bundle):
    """profile 只允许两个本地 endpoint，且工具路径都在包内；返回证据 + 问题列表。"""
    profile_path = Path(profile_path)
    try:
        document = json.loads(profile_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise VerifyError("Runtime Profile 不是 JSON：%s" % exc)
    problems, paths = [], {}
    endpoints = document.get("endpoints") or {}
    instances = sorted(endpoints)
    if set(instances) != set(LOCAL_ENDPOINTS):
        problems.append("endpoints=%s ≠ %s" % (instances, sorted(LOCAL_ENDPOINTS)))
    for name, expected_use in LOCAL_ENDPOINTS.items():
        entry = endpoints.get(name) or {}
        if entry.get("use") != expected_use:
            problems.append("%s.use=%r ≠ %r" % (name, entry.get("use"), expected_use))
        for key, value in (entry.get("config") or {}).items():
            if key.lower().endswith("url") or key in ("apiKey", "baseUrl"):
                problems.append("%s.config.%s 是外部门控字段" % (name, key))
        for key in ("nodePath", "chromePath", "ffmpegPath", "ffprobePath"):
            if key not in (entry.get("config") or {}):
                continue
            value = entry["config"][key]
            try:
                resolved = _inside(value, bundle["root"], "%s.%s" % (name, key))
            except VerifyError as exc:
                problems.append(str(exc))
                continue
            paths["%s.%s" % (name, key)] = str(resolved)
    for name, key, want in (("html.local", "nodePath", "node"),
                            ("html.local", "chromePath", "chrome"),
                            ("html.local", "ffmpegPath", "ffmpeg"),
                            ("html.local", "ffprobePath", "ffprobe")):
        entry = (endpoints.get(name) or {}).get("config") or {}
        if entry.get(key) and paths.get("%s.%s" % (name, key)) != str(Path(bundle[want]).resolve()):
            problems.append("%s.%s 不是 catalog 绑定的包内工具" % (name, key))
    if document.get("bindings") not in ({}, None):
        problems.append("bindings=%r 非空，需人工审查" % document.get("bindings"))
    text = profile_path.read_text(encoding="utf-8")
    for marker in ("https://", "http://", "apiKey", "hypihub"):
        if marker in text:
            problems.append("profile 含外部门控标记 %r" % marker)
    facts = {"path": str(profile_path), "sha256": sha256(profile_path),
             "endpoints": instances, "uses": {k: (endpoints.get(k) or {}).get("use")
                                              for k in instances},
             "tool_paths": paths, "data_root": document.get("dataRoot"),
             "bindings": document.get("bindings") or {}}
    if problems:
        raise VerifyError("Runtime Profile 非纯本地：" + "；".join(problems))
    return facts


def plan_gate(plan, local_instances):
    """零外部门禁。plan.requestCount 是本地工作请求数，外部计数用 providerRequestCount。"""
    problems = []
    if plan.get("format") != "hypit.cli-plan@1":
        problems.append("format=%r" % plan.get("format"))
    if plan.get("ok") is not True:
        problems.append("ok=false")
    for key in ("requestIssueCount", "producerFailureCount", "unresolvedRequestCount",
                "unsupportedRequestCount"):
        if key not in plan:
            problems.append("缺少字段 %s" % key)
        elif plan.get(key) != 0:
            problems.append("%s=%r" % (key, plan.get(key)))
    providers = plan.get("providers")
    if not isinstance(providers, list) or not providers:
        problems.append("providers 缺失")
        providers = []
    external = []
    for item in providers:
        if item.get("status") != "resolved":
            problems.append("未解析请求：%s" % (item.get("capability") or item.get("request")))
            continue
        pricing = (item.get("pricing") or {}).get("kind")
        endpoint, use = item.get("endpoint"), item.get("use")
        if pricing != "local":
            external.append({"endpoint": endpoint, "use": use, "pricing": pricing})
        elif endpoint not in local_instances:
            external.append({"endpoint": endpoint, "use": use, "pricing": pricing})
        elif LOCAL_ENDPOINTS.get(endpoint) != use:
            external.append({"endpoint": endpoint, "use": use, "pricing": pricing})
    provider_count = plan.get("providerRequestCount")
    if provider_count is None:
        provider_count = len(external)
    if provider_count != 0 or external:
        problems.append("存在外部/计费请求：%s" % json.dumps(external, ensure_ascii=False))
    preflight = plan.get("preflight") or {}
    if preflight.get("ok") is not True:
        problems.append("preflight ok=%r" % preflight.get("ok"))
    errors = [d for d in (preflight.get("diagnostics") or []) if d.get("severity") == "error"]
    if errors:
        problems.append("preflight error：%s" % json.dumps(errors, ensure_ascii=False)[:400])
    targets = plan.get("targets") or []
    if EXPECTED_TARGET not in targets:
        problems.append("targets=%s 不含 %s" % (targets, EXPECTED_TARGET))
    facts = {"request_count": plan.get("requestCount"),
             "request_count_note": "plan.requestCount 统计本地工作请求；外部门禁用 providerRequestCount",
             "local_request_count": plan.get("localRequestCount"),
             "external_request_count": provider_count, "external": external,
             "targets": targets, "preflight_ok": preflight.get("ok"),
             "capabilities": sorted({str(i.get("capability")) for i in providers})}
    return (not problems), facts, problems


def build_facts(machine):
    build = (machine or {}).get("build") or {}
    work = build.get("work") or {}
    result = build.get("result") or {}
    state, outcome, result_state = work.get("state"), work.get("outcome"), result.get("state")
    return {"id": build.get("id"), "work_state": state, "outcome": outcome,
            "result_state": result_state, "targets": build.get("targets") or [],
            "failure": build.get("failure"), "attention": build.get("attention"),
            "terminal_complete": state == "done" and outcome == "complete"
                                 and result_state == "complete"}


def choose_output(machine, expected=EXPECTED_TARGET):
    """从 inspect 的 outputs 选唯一导出目标；歧义即失败，不猜。"""
    build = (machine or {}).get("build") or {}
    outputs = [o for o in (build.get("outputs") or []) if isinstance(o, dict)]
    named = [o for o in outputs if o.get("name") == expected]
    if len(named) == 1:
        return named[0]["name"], named[0]
    video = [o for o in outputs if o.get("kind") == "resource"
             and str(o.get("mediaType") or "").startswith("video/")]
    if len(video) == 1:
        return video[0]["name"], video[0]
    targeted = [o for o in video if o.get("target") is True]
    if len(targeted) == 1:
        return targeted[0]["name"], targeted[0]
    raise VerifyError("无法唯一确定 mp4 Output（期望 %s）：%s" % (
        expected, json.dumps([{k: o.get(k) for k in ("name", "kind", "mediaType", "target")}
                              for o in outputs], ensure_ascii=False)))


def probe_media(ffprobe, path, *, env, cwd, timeout):
    rec = must_run(run_cmd([ffprobe, "-v", "error", "-show_streams", "-show_format",
                            "-of", "json", str(path)], env=env, cwd=cwd, timeout=timeout,
                           label="ffprobe %s" % Path(path).name))
    try:
        data = json.loads(rec["stdout"])
    except ValueError as exc:
        raise VerifyError("ffprobe 输出不是 JSON：%s" % exc)
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {}) or {}
    duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
    info = {"width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
            "duration_ms": int(round(duration * 1000)),
            "has_audio": any(s.get("codec_type") == "audio" for s in streams),
            "video_codec": video.get("codec_name"),
            "format": (data.get("format") or {}).get("format_name")}
    return rec, info


def assert_media(info, width, height, duration_ms, tolerance_ms):
    errors = []
    if (info["width"], info["height"]) != (width, height):
        errors.append("尺寸 %sx%s ≠ 期望 %sx%s" % (info["width"], info["height"], width, height))
    if abs(info["duration_ms"] - duration_ms) > tolerance_ms:
        errors.append("时长 %sms 超出 %sms±%sms" % (info["duration_ms"], duration_ms, tolerance_ms))
    if errors:
        raise VerifyError("；".join(errors))


def _left(deadline, cap):
    remaining = deadline - time.monotonic()
    if remaining <= 1:
        raise VerifyError("达到硬超时")
    return max(1.0, min(float(cap), remaining))


def log(message):
    print("[hypit-build] %s" % message, file=sys.stderr, flush=True)


def cli_argv(bundle, *args):
    return [bundle["node"], bundle["cli"], *[str(a) for a in args], "--color", "never"]


def run_flow(bundle, work, env, report, deadline):
    checks, steps, runtime = report["checks"], report["steps"], report["runtime"]
    project, profile = Path(work) / "project", Path(work) / "project" / "hypit.runtime.json"
    local_instances = sorted(LOCAL_ENDPOINTS)
    try:
        log("确认包内工具可执行")
        ident = {"cli": must_run(run_cmd([bundle["node"], bundle["cli"], "--version"],
                                        env=env, cwd=project, timeout=_left(deadline, 120),
                                        label="bundled hypit --version")),
                 "chrome": must_run(run_cmd([bundle["chrome"], "--version"], env=env, cwd=project,
                                            timeout=_left(deadline, 120), label="bundled chrome --version")),
                 "ffmpeg": must_run(run_cmd([bundle["ffmpeg"], "-version"], env=env, cwd=project,
                                            timeout=_left(deadline, 120), label="bundled ffmpeg -version")),
                 "ffprobe": must_run(run_cmd([bundle["ffprobe"], "-version"], env=env, cwd=project,
                                             timeout=_left(deadline, 120), label="bundled ffprobe -version"))}
        steps["tool_identity"] = ident
        for key in ("node", "cli", "chrome", "ffmpeg", "ffprobe"):
            _inside(bundle[key], bundle["root"], key)
        checks["tools_in_bundle"] = True

        log("写入受管项目（产品 video 模板 + 包内 demo）")
        report["project"] = write_project(bundle, work)

        log("hypit runtime init")
        steps["runtime_init"] = must_run(run_cmd(
            cli_argv(bundle, "runtime", "init", "--project", project, "--json"), env=env,
            cwd=project, timeout=_left(deadline, 180), label="bundled hypit runtime init"))
        init_machine = parse_cli_json(steps["runtime_init"], "hypit.cli-runtime-init@1")
        starter = json.loads(profile.read_text(encoding="utf-8"))
        report["runtime_init_starter"] = {
            "profile": str(profile), "sha256": sha256(profile),
            "endpoints": sorted(starter.get("endpoints") or {}),
            "external_endpoints": sorted(
                k for k, v in (starter.get("endpoints") or {}).items()
                if k not in LOCAL_ENDPOINTS or (v or {}).get("use") != LOCAL_ENDPOINTS.get(k)),
            "selected": init_machine.get("selected")}
        if init_machine.get("profile") and \
                Path(init_machine["profile"]).resolve() != profile.resolve():
            raise VerifyError("runtime init 写入了非预期 profile：%s" % init_machine.get("profile"))

        log("收敛 Profile 为纯本地 renderer/transport 绑定")
        starter.update(local_profile(bundle))
        profile.write_text(json.dumps(starter, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
        try:
            report["profile"] = inspect_profile(profile, bundle)
        except VerifyError as exc:
            # 失败也按真实 Profile 字段记录，便于父代理定位具体越界项。
            try:
                document = json.loads(profile.read_text(encoding="utf-8"))
                endpoints = document.get("endpoints") or {}
                report["profile"] = {
                    "path": str(profile), "sha256": sha256(profile), "error": str(exc),
                    "endpoints": sorted(endpoints),
                    "uses": {k: (endpoints.get(k) or {}).get("use") for k in endpoints},
                    "bindings": document.get("bindings")}
            except Exception:
                report["profile"] = {"path": str(profile), "error": str(exc)}
            raise
        checks["profile_local_only"] = True

        log("hypit doctor 复核 Profile")
        steps["doctor"] = must_run(run_cmd(
            cli_argv(bundle, "doctor", "--project", project, "--json"), env=env, cwd=project,
            timeout=_left(deadline, 180), label="bundled hypit doctor"))
        doctor = parse_cli_json(steps["doctor"], "hypit.cli-doctor@1")
        report["doctor"] = {"ok": doctor.get("ok"),
                            "diagnostics": doctor.get("diagnostics") or []}
        if doctor.get("ok") is not True:
            raise VerifyError("doctor ok=false：%s" % json.dumps(
                doctor.get("diagnostics") or [], ensure_ascii=False)[:600])

        log("hypit plan（零外部门禁）")
        steps["plan"] = must_run(run_cmd(
            cli_argv(bundle, "plan", report["project"]["run_source"], "--project", project,
                     "--runtime", profile, "--json"), env=env, cwd=project,
            timeout=_left(deadline, 180), label="bundled hypit plan"))
        plan = parse_cli_json(steps["plan"], "hypit.cli-plan@1")
        ok, facts, problems = plan_gate(plan, local_instances)
        report["gate"] = facts
        report["plan"] = {k: plan.get(k) for k in (
            "ok", "run", "targetCount", "targets", "requestCount", "requestIssueCount",
            "producerFailureCount", "providerRequestCount", "localRequestCount",
            "unresolvedRequestCount", "unsupportedRequestCount", "choiceCount")}
        if not ok:
            raise VerifyError("plan 零外部门禁未通过：" + "；".join(problems))
        checks["plan_zero_external"] = True

        log("hypit runtime up（本次 profile 专用 Worker）")
        runtime.update({"profile": str(profile), "started_by_script": True,
                        "data_root": (Path(project) / ".hypit" / "runtimes" / "local")})
        steps["runtime_up"] = run_cmd(
            cli_argv(bundle, "runtime", "up", "--project", project, "--runtime", profile,
                     "--json", "--max-wait-ms", "180000"), env=env, cwd=project,
            timeout=_left(deadline, 240), label="bundled hypit runtime up")
        up = parse_cli_json(steps["runtime_up"], "hypit.cli-runtime-up@1")
        runtime["up"] = {"ready": up.get("ready"), "worker": up.get("worker"),
                         "programs": up.get("programs")}
        if steps["runtime_up"]["returncode"] != 0 or up.get("ready") is not True \
                or up.get("worker") != "running":
            raise VerifyError("runtime up 未就绪（rc=%s ready=%r worker=%r programs=%s）" % (
                steps["runtime_up"]["returncode"], up.get("ready"), up.get("worker"),
                json.dumps(up.get("programs"), ensure_ascii=False)[:400]))
        checks["runtime_up"] = True
        steps["runtime_status"] = must_run(run_cmd(
            cli_argv(bundle, "runtime", "status", "--project", project, "--runtime", profile,
                     "--json"), env=env, cwd=project, timeout=_left(deadline, 120),
            label="bundled hypit runtime status"))
        status = parse_cli_json(steps["runtime_status"], "hypit.cli-runtime-status@1")
        runtime["status"] = {"ready": status.get("ready"), "worker": status.get("worker"),
                             "programs": status.get("programs"), "builds": status.get("builds")}

        log("hypit build --follow（真实渲染，不重试提交）")
        max_wait = int(_left(deadline, 360) * 1000) - 1000
        steps["build"] = run_cmd(
            cli_argv(bundle, "build", report["project"]["run_source"], "--project", project,
                     "--runtime", profile, "--follow", "--json", "--max-wait-ms",
                     str(max(5000, max_wait))), env=env, cwd=project,
            timeout=_left(deadline, 420), label="bundled hypit build --follow")
        report["build_submissions"] = 1
        built = build_facts(parse_cli_json(steps["build"], "hypit.cli-build@1"))
        report["build"] = built
        if not built["id"]:
            raise VerifyError("build 输出缺少 build id；未重新提交，需人工核对 Runtime")
        if not built["terminal_complete"]:
            raise VerifyError(
                "Build 未达终态完成（work.state=%r outcome=%r result.state=%r）；"
                "不自动重新提交未知状态 build，可用 hypit status %s --watch 或提高 --timeout 后重跑"
                % (built["work_state"], built["outcome"], built["result_state"], built["id"]))
        checks["build_complete"] = True

        log("hypit inspect 取 Output 名称")
        steps["inspect"] = must_run(run_cmd(
            cli_argv(bundle, "inspect", built["id"], "--project", project, "--json"), env=env,
            cwd=project, timeout=_left(deadline, 180), label="bundled hypit inspect"))
        inspect = parse_cli_json(steps["inspect"], "hypit.cli-inspect@1")
        name, output = choose_output(inspect)
        report["inspect"] = {"build": built["id"], "outputs": inspect["build"].get("outputs"),
                             "chosen_output": name, "chosen_output_kind": output.get("kind"),
                             "chosen_media_type": output.get("mediaType")}

        log("hypit get 导出 mp4")
        destination = Path(work) / "output" / "final.mp4"
        if destination.exists():
            raise VerifyError("导出目标已存在：%s" % destination)
        steps["get"] = must_run(run_cmd(
            cli_argv(bundle, "get", built["id"], "--output", name, "--to", destination,
                     "--project", project, "--json"), env=env, cwd=project,
            timeout=_left(deadline, 240), label="bundled hypit get"))
        exported = parse_cli_json(steps["get"], "hypit.cli-get@1")
        path = require_artifact(exported.get("path") or destination, work)
        if path != destination.resolve():
            raise VerifyError("get 导出路径 %s ≠ 期望 %s" % (path, destination.resolve()))
        if exported.get("kind") != "resource":
            raise VerifyError("get kind=%r 不是 resource" % exported.get("kind"))
        checks["export_artifact"] = True

        log("ffprobe + 整片 decode 校验")
        prec, info = probe_media(bundle["ffprobe"], path, env=env, cwd=work,
                                 timeout=_left(deadline, 180))
        report["artifact"] = {"output_name": name, "path": str(path), "sha256": sha256(path),
                              "bytes": path.stat().st_size, "probe": info,
                              "ffprobe": prec}
        assert_media(info, EXPECTED_WIDTH, EXPECTED_HEIGHT, EXPECTED_DURATION_MS,
                    DURATION_TOLERANCE_MS)
        checks["media_shape"] = True
        decode = must_run(run_cmd([bundle["ffmpeg"], "-v", "error", "-xerror", "-i", path,
                                   "-f", "null", "-"], env=env, cwd=work,
                                  timeout=_left(deadline, 240), label="bundled ffmpeg full-decode"))
        report["artifact"]["decode"] = decode
        report["artifact"]["decode_stderr_empty"] = not (decode["stderr"] or "").strip()
        checks["decode_clean"] = True
        report["conclusion"] = (
            "包内 Hypit CLI 真实完成一次本地 provider-html-local Build：Build %s 终态 complete，"
            "导出 %s（sha256 %s），ffprobe %sx%s %sms，整片 decode rc=0；plan 外部请求 0。"
            % (built["id"], name, report["artifact"]["sha256"], info["width"], info["height"],
               info["duration_ms"]))
    finally:
        _stop_runtime(bundle, work, env, project, profile, report)


def _stop_runtime(bundle, work, env, project, profile, report):
    """只 down 本脚本启动/记录的 profile，不做任何系统级进程扫描。"""
    runtime, steps = report["runtime"], report["steps"]
    if not runtime.get("started_by_script"):
        report["checks"].setdefault("daemon_clean", True)
        return
    try:
        steps["runtime_down"] = run_cmd(
            cli_argv(bundle, "runtime", "down", "--project", project, "--runtime", profile,
                     "--json"), env=env, cwd=project, timeout=120,
            label="bundled hypit runtime down")
        machine = parse_cli_json(steps["runtime_down"], "hypit.cli-runtime-down@1")
        runtime["down"] = {"worker": machine.get("worker"),
                           "returncode": steps["runtime_down"]["returncode"]}
        runtime["worker_running"] = machine.get("worker") != "stopped"
    except Exception as exc:  # 清理失败只记录，不掩盖主失败原因
        runtime["down_error"] = "%s: %s" % (type(exc).__name__, exc)
        runtime["worker_running"] = True
    report["checks"]["daemon_clean"] = (runtime["down"].get("worker") == "stopped"
                                        and runtime["down"].get("returncode") == 0
                                        if runtime.get("down") else False)


def is_verified(checks):
    return all(checks.get(name) is True for name in REQUIRED_CHECKS)


def _dump(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def write_report(work, report, fallback):
    target = Path(work) / "result.json" if work else None
    if target is None:
        target = Path(tempfile.mkdtemp(prefix="jiuri-hypit-build-verify-")) / "result.json"
    report["report_path"] = str(target)
    try:
        _dump(target, report)
    except OSError:
        target = Path(fallback) / "result.json"
        report["report_path"] = str(target)
        _dump(target, report)
    return target


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="随包 onedir Hypit 本地短视频 Build 全链路验证（真 provider-html-local）")
    parser.add_argument("--app-root", required=True, help="交付 onedir（含 legacy/）")
    parser.add_argument("--work", required=True, help="全新目录，必须在包外")
    parser.add_argument("--timeout", type=int, default=600, help="总硬超时秒数（默认 600）")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout 必须为正数")
    return args


def main(argv=None):
    args = parse_args(argv)
    app_root, work = Path(args.app_root).resolve(), None
    report = {
        "format": "jiuri.hypit-local-build-verify@1", "ok": False,
        "started_at": _now(), "app_root": str(app_root), "hard_timeout_s": args.timeout,
        "checks": {}, "steps": {}, "runtime": {}, "gate": {}, "build_submissions": 0,
        "hypit_full_build_verified": False, "cloud_calls": None,
        "server_api_tested": False, "product_ui_tested": False,
        "scope": ("交付 onedir 内 Node + Hypit CLI 0.3.1 + 包内 Chrome/FFmpeg/FFprobe + 原 "
                  "provider-html-local：一次真实本地短视频 Build（plan→runtime up→build --follow"
                  "→get→ffprobe/整片 decode）。不含服务端 API、计费与产品 UI。"),
        "notes": [
            "hypit_full_build_verified 只在 Build 终态 complete + 导出 mp4 + 128x104/200ms(±150ms) "
            "+ decode rc 0 全通过时为 true；plan/doctor/check 成功不算。",
            "plan.requestCount 统计本地工作请求；零外部门禁依据 providerRequestCount==0 且所有 "
            "providers 的 pricing.kind=='local' 且 endpoint 属本 profile 的本地 endpoint。",
            "供应商 provider-html-local/src/capture.ts 自身以 --no-sandbox/--disable-dev-shm-usage "
            "（software 模式追加 --disable-gpu）启动 Chrome；本脚本未改该行为，也未新增绕过。",
            "Build 依赖的独立 capture 截图默认 sandbox 行为未单独验证；Build 成功不代表独立 capture 成功。",
            "finally 只对本脚本记录的 Runtime Profile 执行 runtime down，不按命令行扫描杀进程。",
            "未伪造许可、未输入任何 key、未调用云模型或计费接口。"],
    }
    try:
        bundle = resolve_bundle(app_root)
        report["bundle"] = {k: str(v) for k, v in bundle.items()}
        work = prepare_work_dir(args.work, app_root)
        report["work"] = str(work)
        env = build_env(bundle, work)
        report["environment"] = {
            "driver_python": sys.executable, "PATH": env["PATH"], "TEMP": env["TEMP"],
            "HYPIT_STATE_HOME": env["HYPIT_STATE_HOME"], "HOME": env["HOME"],
            "dropped": list(DROP_ENV), "path": path_facts(env)}
        run_flow(bundle, work, env, report, time.monotonic() + args.timeout)
        report["ok"] = is_verified(report["checks"])
        if report["checks"].get("plan_zero_external") and \
                report["checks"].get("profile_local_only"):
            report["cloud_calls"] = 0
    except Exception:
        report["ok"] = False
        report["error"] = traceback.format_exc(limit=12)
    finally:
        kill_active()
        report["hypit_full_build_verified"] = is_verified(report["checks"])
        if report["hypit_full_build_verified"] is False and report["ok"]:
            report["ok"] = False
        if report.get("cloud_calls") is None and report["checks"].get("plan_zero_external") \
                and report["checks"].get("profile_local_only"):
            report["cloud_calls"] = 0
        report["finished_at"] = _now()
        path = write_report(work, report, Path(tempfile.gettempdir()))
        print(json.dumps({"ok": report["ok"],
                          "hypit_full_build_verified": report["hypit_full_build_verified"],
                          "cloud_calls": report["cloud_calls"], "report": str(path),
                          "error": (report.get("error") or "").strip().splitlines()[-1:]},
                         ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
