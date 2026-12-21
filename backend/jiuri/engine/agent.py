# -*- coding: utf-8 -*-
"""Agent 规划：把「选哪些素材、每镜多长」变成一份可执行的剪辑计划。

两种规划器，都真实执行，不伪造：
- local_rules：本地规则规划器（默认可用，不依赖任何密钥）。按目标时长、黄金三秒、
  素材时长铺镜头，结果可复现（同任务同输出序号同计划）。
- remote_llm：OpenAI 兼容接口（DeepSeek/通义等）。配置了 api_key 才可用；
  调用失败会记录原因并回退 local_rules，回退事实写进结果，不冒充远程成功。

v2.2.2（P0-3）新增：来源与能力必须可审阅，不许伪装。
- 结果里固定回报 `role` / `profile` / `model` / `endpoint`（脱敏，去 query 密钥）
  / `duration_ms` / `generated_by`（"model" 或 "fallback"）。
- `capabilities` 分开报 chat / json / tools：None = 未测，绝不把「没试过」说成「不支持」。
  v2 后端不直连供应商做额外计费探测；这里只如实汇报本次链路**实测到**的能力。
- 失败给结构化 `fallback_code` + 中文人话 `fallback_reason`，不把异常类名当结论。
"""
from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .. import errors
from ..engine.ffmpeg import EngineError
from ..version import HTTP_USER_AGENT
from .base import Ctx, publish, unique_output
from .mix import GOLDEN_SECONDS, render_plan

# 规划入口固定读「分镜」角色的档案（与 legacy/app/src/bch_agent_runtime.py 的
# ENTRY_ROLES 同一口径：plan/execute/task → storyboard，对话才是 chat）。
PLANNER_ROLE = "storyboard"
PLANNER_PROFILE_ENTRY = "plan"

# 模型链路的结构化失败码（前端按 code 分支，message 只给人看）。
E_LLM_CONFIG = "E_LLM_CONFIG"       # 没配接口/Key
E_LLM_AUTH = "E_LLM_AUTH"           # 401/403
E_LLM_NOT_FOUND = "E_LLM_NOT_FOUND"  # 404（地址少了 /v1 之类）
E_LLM_RATE = "E_LLM_RATE"           # 429
E_LLM_SERVER = "E_LLM_SERVER"       # 5xx
E_LLM_TIMEOUT = "E_LLM_TIMEOUT"     # 超时
E_LLM_NET = "E_LLM_NET"             # 连不上
E_LLM_HTTP = "E_LLM_HTTP"           # 其他 HTTP
E_LLM_JSON = "E_LLM_JSON"           # 返回不是 JSON
E_LLM_SCHEMA = "E_LLM_SCHEMA"       # JSON 合法但不是可用计划
E_LLM_EMPTY = "E_LLM_EMPTY"         # 空响应

_SECRET_PARAM_HINTS = ("key", "token", "sig", "signature", "secret", "password", "auth")


def mask_endpoint(url) -> str:
    """端点脱敏：去 userinfo、抹掉疑似密钥的 query 值（与探测契约 §3 同一口径）。

    只动 query / userinfo，scheme+host+path 原样保留 —— 诊断要靠它认地址。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return re.sub(r"([?&][^=]*=)[^&]*", r"\1***", raw)
    host = parts.hostname or ""
    if ":" in host:
        host = "[%s]" % host
    netloc = host + (":%d" % parts.port if parts.port else "")
    kept = [(k, "***" if any(h in k.lower() for h in _SECRET_PARAM_HINTS) else v)
            for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)]
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path,
                                    urllib.parse.urlencode(kept, safe="*"), ""))


_CAP_KEYS = ("chat", "json", "tools")


def _blank_capabilities(note="未探测（v2 不做额外计费探测）") -> dict:
    """三项能力：None = 未测（**不是** false，避免把未测当不支持）。

    每项带 evidence（沿用 v2_role_bindings 里 `verified_*` + `via` 的先例）：
    `verified` 只在真的验证过时才是 True/False，`via` 写实际代码路径。"""
    return {**{k: None for k in _CAP_KEYS},
            "probed": False,
            "billed_calls": 0,
            "evidence": {k: {"verified": None, "via": "", "detail": note} for k in _CAP_KEYS}}


def _cap_mark(caps: dict, key: str, value, via: str, detail: str = "") -> dict:
    """落一项实测能力 + 证据。规划调用本身不算「额外探测」，因此 billed_calls 不动。"""
    caps[key] = value
    caps.setdefault("evidence", {})[key] = {
        "verified": value, "via": via,
        "detail": detail or ("实测通过" if value else "实测不通过"),
        "billed_calls": 0}
    return caps


def _fail(code: str, message: str, detail: str = "", capabilities: dict | None = None):
    """构造带「已实测能力」的失败：失败也要如实报告这一轮测到了什么。

    例如 chat 通了、JSON 没解析出来 —— chat=True / json=None 必须能被上层拿到，
    否则前端会把「模型明明回了话」误报成「连不上模型」。"""
    exc = EngineError(code, message, detail)
    if capabilities:
        exc.capabilities = dict(capabilities)
    return exc


def planner_status(settings) -> dict:
    llm = settings.get("llm") or {}
    key = str(llm.get("api_key") or "").strip()
    base = str(llm.get("base_url") or "").rstrip("/")
    # remote_llm 只统计「本进程真的能发出去」的配置：v2 从原引擎拿到的 api_key 永远是
    # 空串（只有 has_key），所以「档案里有 Key」不等于「这条腿能用」—— 不虚报能力。
    configured = bool(base) and bool(key)
    key_saved = bool(llm.get("api_key_set"))
    if configured:
        reason = ""
    elif key_saved:
        # 档案里有密钥，但明文只存在于原引擎进程：v2 本地规划器发不出请求，
        # 这不是「没配置」，而是「配置在别处执行」——文案必须说清，否则用户
        # 会以为自己的 Key 白填了。
        reason = ("模型档案已配置密钥，但明文只保留在原引擎进程内；"
                  "本进程（v2 本地规划器）仅本地规则可用，模型规划请走原引擎入口")
    else:
        reason = "未配置模型接口或 API Key，仅本地规则规划可用"
    return {
        "available": True,
        "modes": ["local_rules"] + (["remote_llm"] if configured else []),
        "default_mode": "remote_llm" if configured else "local_rules",
        "remote_configured": configured,
        "reason": reason,
        "model": str(llm.get("model") or ""),
        # P0-3：入口实际读的角色/档案 + 脱敏端点，前端与验收证据可直接标注
        "role": PLANNER_ROLE,
        "profile": str(llm.get("profile") or ""),
        "endpoint": mask_endpoint(base + "/chat/completions") if base else "",
        "profile_source": str(llm.get("source") or "settings"),
        # 档案里是否已有密钥（v2 只拿得到这个布尔，拿不到明文）—— 用于解释
        # 「为什么原始档案配了 Key，remote_llm 仍不在 modes 里」。
        "key_available_in_process": bool(key),
        "key_saved_in_profile": bool(llm.get("api_key_set")),
        # 未探测前一律 null；v2 不做额外计费探测（探测口在原引擎 /api/ai/probe）
        "capabilities": _blank_capabilities(),
        "probe_hint": "能力探测会产生额外计费调用，需显式开启；"
                      "v2 只转发原引擎的 /api/ai/probe，不在本进程直连供应商",
    }


def _local_plan(assets: list[dict], options: dict, seed: str) -> dict:
    rng = random.Random(seed)
    pool = list(assets)
    if options.get("shuffle_shots"):
        rng.shuffle(pool)
    target = float(options["target_duration_seconds"])
    golden = bool(options.get("golden_three_seconds"))
    shots: list[dict] = []
    remaining = target
    used = 0
    while remaining > 0.2 and len(shots) < 200:
        asset = pool[used % len(pool)]
        used += 1
        dur = float(asset.get("duration") or 0)
        if dur <= 0.2:
            if used > len(pool) * 3:
                break
            continue
        want = rng.uniform(2.2, 4.2)
        if not shots and golden:
            want = min(want, GOLDEN_SECONDS)
        want = min(want, remaining, dur)
        if want < 0.3:
            if used > len(pool) * 3:
                break
            continue
        start = 0.0
        if dur - want > 0.4:
            start = round(rng.uniform(0.0, dur - want), 2)
        shots.append({"asset_id": asset["asset_id"], "start": start,
                      "duration": round(want, 2)})
        remaining -= want
    return {
        "planner": "local_rules",
        "shots": shots,
        "rationale": (f"按目标时长 {target:.1f}s 铺 {len(shots)} 镜；"
                      f"黄金三秒={'开' if golden else '关'}；"
                      f"镜头时长 2.2~4.2s 区间随机（种子固定，可复现）"),
        "code": "ok",
    }


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出不含 JSON 对象")
    return json.loads(text[start:end + 1])


def _http_code(status: int) -> tuple[str, str]:
    """HTTP 状态 → (结构化 code, 中文人话)。message 不带异常类名。"""
    if status in (401, 403):
        return E_LLM_AUTH, "模型密钥无效或未授权（HTTP %d），请检查档案里的 Key" % status
    if status == 404:
        return E_LLM_NOT_FOUND, "接口地址不存在（HTTP 404），Base URL 可能少了 /v1 之类的路径"
    if status == 429:
        return E_LLM_RATE, "模型服务限流或余额不足（HTTP 429），稍后重试"
    if status >= 500:
        return E_LLM_SERVER, "模型服务内部错误（HTTP %d）" % status
    return E_LLM_HTTP, "模型接口拒绝了这次请求（HTTP %d）" % status


def _remote_plan(assets: list[dict], options: dict, settings, *,
                 logical_request_id: str | None = None) -> dict:
    llm = settings.get("llm") or {}
    base = str(llm.get("base_url") or "").rstrip("/")
    key = str(llm.get("api_key") or "").strip()
    model = str(llm.get("model") or "deepseek-chat")
    timeout = float(llm.get("timeout_seconds") or 60)
    profile = str(llm.get("profile") or "")
    if not base or not (key or llm.get("api_key_set")):
        raise EngineError(E_LLM_CONFIG, "未配置模型接口或 API Key")
    endpoint = mask_endpoint(base + "/chat/completions")
    if not key:
        # 档案里存着 Key，但 v2 进程拿不到明文（原引擎只回 has_key）。
        # 这里绝不猜、绝不假装成功：如实报「这条腿不可用」，由原引擎的 Agent 入口承担模型规划。
        raise EngineError(
            E_LLM_CONFIG,
            "模型密钥只在原引擎进程内，v2 规划器发不出请求",
            "profile=%s endpoint=%s；请使用原引擎的 Agent 规划入口（/api/agent/plan）" % (
                profile, endpoint))
    catalog = [{"asset_id": a["asset_id"], "duration": round(float(a["duration"]), 2)}
               for a in assets]
    prompt = (
        "你是短视频剪辑规划器。根据素材时长和目标时长，输出剪辑计划。\n"
        f"目标时长：{options['target_duration_seconds']} 秒；输出分辨率："
        f"{options['width']}x{options['height']}；黄金三秒："
        f"{'开' if options['golden_three_seconds'] else '关'}。\n"
        f"素材清单：{json.dumps(catalog, ensure_ascii=False)}\n"
        "只输出 JSON：{\"shots\":[{\"asset_id\":\"...\",\"start\":0.0,\"duration\":3.0}],"
        "\"rationale\":\"一句话理由\"}。"
        "约束：asset_id 必须来自素材清单；start+duration 不得超过该素材时长；"
        "镜头时长 2.0~5.0 秒；首镜不超过 3 秒（黄金三秒开启时）。"
    )
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
    }).encode("utf-8")
    req = urllib.request.Request(
        base + "/chat/completions", data=body, method="POST",
        # 不带 User-Agent 时部分中转站直接 403（urllib 默认 UA 被当爬虫）。
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                 "User-Agent": HTTP_USER_AGENT})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        code, message = _http_code(exc.code)
        raise EngineError(code, message, detail)
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc))
        if "timed out" in reason.lower() or "timeout" in reason.lower():
            raise EngineError(E_LLM_TIMEOUT, "模型服务在规定时间内没有响应", reason)
        raise EngineError(E_LLM_NET, "连不上模型服务（域名/网络/端口不通）", reason)
    except TimeoutError as exc:
        raise EngineError(E_LLM_TIMEOUT, "模型服务在规定时间内没有响应", str(exc))
    except ValueError as exc:                  # json.loads 失败 / 空体
        raise EngineError(E_LLM_JSON, "模型服务返回的不是 JSON（可能填的是网页地址）",
                          str(exc))
    duration_ms = int((time.monotonic() - started) * 1000)
    capabilities = _blank_capabilities()
    try:
        content = payload["choices"][0]["message"]["content"]
        _cap_mark(capabilities, "chat", True,
                  "engine.agent._remote_plan / POST {base}/chat/completions",
                  "模型确实回了内容（本次规划调用本身，非额外探测）")
    except Exception as exc:
        raise EngineError(E_LLM_SCHEMA, "模型返回结构不符（没有 choices[0].message.content）",
                          f"顶层键：{sorted(payload)[:8]} / {exc}")
    if not str(content or "").strip():
        raise EngineError(E_LLM_EMPTY, "模型返回空内容")
    try:
        data = _extract_json(content)
        _cap_mark(capabilities, "json", True,
                  "engine.agent._remote_plan / response_format=json_object",
                  "端点接受 response_format 且返回合法 JSON")
    except Exception as exc:
        raise _fail(E_LLM_JSON, "模型输出无法解析为剪辑计划", str(exc), capabilities)

    by_id = {a["asset_id"]: a for a in assets}
    shots = []
    for raw in data.get("shots") or []:
        aid = str(raw.get("asset_id") or "")
        if aid not in by_id:
            continue
        dur_asset = float(by_id[aid]["duration"])
        try:
            start = max(0.0, float(raw.get("start") or 0.0))
            dur = float(raw.get("duration") or 0.0)
        except (TypeError, ValueError):
            continue
        dur = min(dur, 5.0, max(0.0, dur_asset - start))
        if dur < 0.5:
            continue
        shots.append({"asset_id": aid, "start": round(start, 2), "duration": round(dur, 2)})
    if not shots:
        raise _fail(E_LLM_SCHEMA, "模型未产出可用镜头（计划里的素材或时长不合规）",
                    "", capabilities)
    return {"planner": "remote_llm", "shots": shots,
            "rationale": str(data.get("rationale") or "")[:500],
            "code": "ok", "model": model, "endpoint": endpoint,
            "role": PLANNER_ROLE, "profile": profile,
            "duration_ms": duration_ms, "capabilities": capabilities}


def run_agent_plan(ctx: Ctx, request: dict, settings) -> dict:
    options = request["options"]
    assets = [ctx.assets.require(a) for a in request["inputs"]["asset_ids"]]
    count = int(options["output_count"])
    out_dir = Path(request["output_dir"])
    work = ctx.work_dir / ctx.task_id
    outputs: list[dict] = []
    plans: list[dict] = []
    fallback_reason = ""
    fallback_code = ""
    fallback_detail = ""
    capabilities = _blank_capabilities()
    model_used, endpoint_used, profile_used, duration_ms = "", "", "", 0
    started = time.monotonic()

    for i in range(count):
        base = i * 100.0 / count
        span = 100.0 / count
        ctx.emit("planning", base + span * 0.03, f"第 {i + 1}/{count} 个视频：规划中")
        plan_data = None
        if planner_status(settings)["remote_configured"]:
            t0 = time.monotonic()
            try:
                plan_data = _remote_plan(
                    assets, options, settings,
                    logical_request_id=f"{ctx.task_id}:plan:{i}")
                ctx.log(f"[规划] 第 {i + 1} 个视频使用远程模型规划（{len(plan_data['shots'])} 镜）")
                # 本镜规划只要走过模型，就把实测到的能力并进总账（未测的仍是 null）
                for k in ("chat", "json"):
                    if plan_data["capabilities"].get(k) is not None:
                        capabilities[k] = plan_data["capabilities"][k]
                        capabilities["evidence"][k] = (plan_data["capabilities"].get("evidence")
                                                       or {}).get(k) or capabilities["evidence"][k]
                model_used = plan_data.get("model", "")
                endpoint_used = plan_data.get("endpoint", "")
                profile_used = plan_data.get("profile", "")
                duration_ms += int(plan_data.get("duration_ms") or 0)
            except EngineError as exc:
                duration_ms += int((time.monotonic() - t0) * 1000)
                fallback_reason = f"{exc.message}：{exc.detail}"[:300]
                fallback_code = exc.code
                fallback_detail = (exc.detail or "")[:400]
                # 失败也有实测结论：chat 通了但 JSON 没解析出来，两项分开记（含证据）
                measured_caps = getattr(exc, "capabilities", None) or {}
                for k in ("chat", "json"):
                    if measured_caps.get(k) is not None:
                        capabilities[k] = measured_caps[k]
                        capabilities["evidence"][k] = (measured_caps.get("evidence") or {}).get(k) \
                            or capabilities["evidence"].get(k)
                ctx.log(f"[规划] 远程模型规划失败，回退本地规则：{fallback_reason}")
        if plan_data is None:
            plan_data = _local_plan(assets, options, seed=f"{ctx.task_id}:{i}")
            ctx.log(f"[规划] 第 {i + 1} 个视频使用本地规则规划（{len(plan_data['shots'])} 镜）")

        shots = plan_data["shots"]
        if not shots:
            raise EngineError(errors.E_ENGINE, "规划结果为空")
        generated_by = "model" if plan_data["planner"] == "remote_llm" else "fallback"
        # 规划产物 → 渲染计划（首镜在黄金三秒开启时加缓推与淡入）
        plan = []
        for k, s in enumerate(shots):
            plan.append({
                "asset_id": s["asset_id"], "start": float(s["start"]),
                "duration": float(s["duration"]),
                "zoom": bool(options.get("micro_zoom") or
                             (options.get("golden_three_seconds") and k == 0)),
                "fade_in": 0.3 if (options.get("golden_three_seconds") and k == 0) else 0.0,
            })
        ctx.emit("preparing", base + span * 0.08,
                 f"第 {i + 1}/{count} 个视频：{plan_data['planner']} 规划出 {len(plan)} 镜")
        tmp = work / f"out_{i:02d}" / "final.mp4"
        stats = render_plan(
            ctx, plan, options, work / f"out_{i:02d}", tmp,
            on_progress=lambda f, msg="", base=base, span=span: ctx.emit(
                "rendering", base + span * (0.10 + 0.84 * f), msg or "渲染中"),
            label=f"第 {i + 1}/{count} 个视频：")
        ctx.emit("verifying", base + span * 0.97, "校验输出文件")
        dst = unique_output(out_dir, "九日AI剪辑_Agent", i + 1)
        publish(tmp, dst)
        ctx.runner.verify_video(dst, min_duration=0.2)
        outputs.append({"path": str(dst), "name": dst.name, "duration": stats["duration"],
                        "width": stats["width"], "height": stats["height"],
                        "fps": stats["fps"], "size_bytes": dst.stat().st_size,
                        "segments": stats["segments"]})
        plans.append({"index": i + 1, "planner": plan_data["planner"],
                      "rationale": plan_data.get("rationale", ""), "shots": plan,
                      "generated_by": generated_by,
                      "model": plan_data.get("model", "") or model_used,
                      "endpoint": plan_data.get("endpoint", "") or endpoint_used,
                      "profile": plan_data.get("profile", "") or profile_used,
                      "duration_ms": int(plan_data.get("duration_ms") or 0)})

    planner_first = plans[0]["planner"] if plans else "local_rules"
    return {
        "output_files": [o["path"] for o in outputs],
        "outputs": outputs,
        "plans": plans,
        "planner": planner_first,
        # P0-3 契约字段：来源、模型、脱敏端点、角色/档案、耗时、能力分级
        "generated_by": "model" if planner_first == "remote_llm" else "fallback",
        "role": PLANNER_ROLE,
        "profile": profile_used or str((settings.get("llm") or {}).get("profile") or ""),
        "model": model_used or str((settings.get("llm") or {}).get("model") or ""),
        "endpoint": endpoint_used or _blank_endpoint(settings),
        # duration_ms 只统计**模型规划**耗时（没有模型调用就是 0），
        # 整个任务耗时另给 total_ms —— 两个数混在一起会让「规划很慢」和「渲染很慢」分不清。
        "duration_ms": duration_ms,
        "total_ms": int((time.monotonic() - started) * 1000),
        "capabilities": capabilities,
        # v2 这条腿只做规划调用，不发额外探测：计费调用数恒为 0，如实标注。
        "billed_calls": 0,
        "billing_note": "本次没有额外的能力探测调用（v2 不做 probe）",
        "code": "ok" if not fallback_code else fallback_code,
        "fallback_reason": fallback_reason,
        "fallback_code": fallback_code,
        "fallback_detail": fallback_detail,
        "summary": {
            "outputs": len(outputs),
            "planner": planner_first,
            "generated_by": "model" if planner_first == "remote_llm" else "fallback",
            "width": int(options["width"]), "height": int(options["height"]),
            "fps": int(options["fps"]),
        },
    }


def _blank_endpoint(settings) -> str:
    llm = settings.get("llm") or {}
    base = str(llm.get("base_url") or "").rstrip("/")
    return mask_endpoint(base + "/chat/completions") if base else ""
