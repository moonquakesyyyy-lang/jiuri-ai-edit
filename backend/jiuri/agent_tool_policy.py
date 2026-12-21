"""Session-local tool selection from persisted metadata.

Selection is advisory; execution still uses the registry and server authorization.
``groups`` contains discoveries for the caller's current run only. This module
does not retain discoveries or probe remote model capabilities.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from .agent_tool_registry import TOOLS


UI_ONLY_TOOLS = frozenset({
    "confirm_story_shot_generation", "resume_story_generation", "adopt_story_generation",
    "confirm_speech_generation", "resume_speech_generation", "adopt_speech_generation",
    "start_subtitle_transcription", "prepare_precut_plan",
})

UI_TOOL_GROUPS = {
    "story": ("confirm_story_shot_generation", "resume_story_generation", "adopt_story_generation"),
    "speech": ("confirm_speech_generation", "resume_speech_generation", "adopt_speech_generation"),
    "subtitle": ("start_subtitle_transcription",),
    "precut": ("prepare_precut_plan",),
}

TOOL_GROUPS = {
    "meta": ("inspect_materials", "discover_tools", "read_skill"),
    "materials": ("assess_material_quality", "inspect_video"),
    "plan": ("propose_plan", "propose_plan_patch", "apply_plan_patch", "edit_shots", "validate_plan"),
    "render": ("render_preview", "start_render"),
    "execution": ("observe_execution", "cancel_execution", "retry_execution", "open_result"),
    "story": ("prepare_story_draft", "update_story_draft", "get_story_draft", "validate_story_draft",
              "prepare_story_edit_plan", "prepare_story_shot_generation", "observe_story_generation"),
    "speech": ("prepare_speech_draft", "update_speech_draft", "get_speech_draft", "validate_speech_draft",
               "prepare_speech_generation", "observe_speech_generation", "prepare_speech_render",
               "observe_speech_render", "retry_speech_render"),
    "subtitle": ("import_subtitle_text", "get_subtitle_draft", "save_subtitle_draft", "export_subtitle",
                 "observe_subtitle_transcription", "import_subtitle_transcription"),
    "precut": ("inspect_silence_candidates", "get_precut_draft", "decide_precut_candidates",
               "preview_precut_mapping", "prepare_semantic_review", "observe_semantic_review"),
    "reference": ("analyze_reference", "observe_reference", "prepare_reference_shot"),
    "research": ("research_web", "read_research_source", "get_project_knowledge"),
    "audio": ("prepare_audio_post",),
    "hypit": ("prepare_hypit_project",),
}

GROUP_LABELS = {
    "meta": "项目状态与工具发现", "materials": "素材检查", "plan": "剪辑方案",
    "render": "预览与制作准备", "execution": "任务查询与恢复", "story": "剧本与分镜",
    "speech": "口播与配音", "subtitle": "字幕", "precut": "精剪",
    "reference": "参考片复刻", "research": "外部调研", "audio": "成片音频", "hypit": "Hypit 工程",
}

_KEYWORDS = {
    "materials": ("素材", "画质", "看视频", "时间线", "抽帧", "material", "inspect_video"),
    "plan": ("混剪", "方案", "剪辑", "remix", "plan"),
    "render": ("预览", "成片", "渲染", "制作", "导出", "preview", "render"),
    "execution": ("任务", "进度", "重试", "恢复", "取消", "播放", "结果", "task", "retry"),
    "story": ("故事", "剧本", "分镜", "关键帧", "story", "storyboard"),
    "speech": ("口播", "配音", "文稿", "音轨", "speech", "tts"),
    "subtitle": ("字幕", "识别", "转写", "srt", "subtitle", "transcrib"),
    "precut": ("精剪", "静音", "停顿", "赘词", "重说", "语义", "precut", "silence"),
    "reference": ("复刻", "参考片", "参考视频", "拆镜", "reference", "replicat"),
    "research": ("调研", "搜索", "联网", "查资料", "正文", "来源", "知识", "引用", "http://", "https://", "research", "search"),
    "audio": ("音频处理", "降噪", "背景音乐", "bgm", "audio_post"),
    "hypit": ("hypit", "原引擎", "工程复刻"),
}

_QUERY_TOOLS = frozenset({
    "read_skill",
    "discover_tools", "inspect_video", "get_story_draft", "validate_story_draft", "get_speech_draft",
    "validate_speech_draft", "get_subtitle_draft", "get_precut_draft", "validate_plan",
    "observe_execution", "observe_story_generation", "observe_speech_generation",
    "observe_speech_render", "observe_semantic_review", "observe_subtitle_transcription",
    "observe_reference", "open_result", "research_web", "get_project_knowledge", "cancel_execution",
})
_ACTIVE = {"pending", "pending_confirmation", "queued", "running", "submitting", "cancelling"}
_FINISHED = {"submitted", "resolved", "done", "succeeded", "partial", "adopted", "error",
             "failed", "cancelled", "interrupted", "draft", "not_submitted", "approved",
             "rejected", "expired", "stale"}


def discover_group(group: str) -> list[str]:
    """Return registered model-callable names in a fixed, server-owned group."""
    if not isinstance(group, str):
        return []
    return [name for name in TOOL_GROUPS.get(group, ()) if name in TOOLS
            and name not in UI_ONLY_TOOLS and not TOOLS[name].get("ui_only")]


def _snapshot(service, sid):
    row = service._row(sid)
    unknown = False

    def rows(query, params=None):
        nonlocal unknown
        try:
            return [dict(item) for item in service.db.query(query, params if params is not None else (sid,))]
        except Exception:
            unknown = True
            return []

    def document(raw):
        nonlocal unknown
        if raw in (None, ""):
            return {}
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, TypeError):
            unknown = True
            return {}

    def head(kind):
        saved = rows(f"SELECT r.document_json FROM agent_session_{kind}_revisions r "
                     f"JOIN agent_session_{kind}_heads h ON h.session_id=r.session_id "
                     "AND h.current_revision=r.revision WHERE r.session_id=?")
        return document(saved[0]["document_json"]) if saved else {}

    plans = rows("SELECT plan FROM agent_session_plans WHERE session_id=? ORDER BY plan_revision DESC LIMIT 1")
    plan = document(plans[0]["plan"]) if plans else {}
    manifest = document(row.get("asset_manifest"))
    assets = [item for item in manifest.get("assets", []) if isinstance(item, dict)]
    story, speech, subtitle, precut = (head(kind) for kind in ("story", "speech", "subtitle", "precut"))
    brief = head("brief")
    projects = rows("SELECT archived FROM project_space_index WHERE session_id=?")
    records = {}
    for group, table in (("story", "agent_story_generations"), ("speech", "agent_speech_generations"),
                         ("semantic", "agent_precut_semantic_reviews")):
        column = "state" if group == "semantic" else "status"
        records[group] = rows(f"SELECT {column} AS status, CASE WHEN json_valid(record_json) "
            "THEN json_extract(record_json,'$.request_state') ELSE 'unknown' END AS request_state "
            f"FROM {table} WHERE session_id=? ORDER BY "
            f"({column} NOT IN ('done','succeeded','partial','adopted','error','failed','cancelled','interrupted','draft')) DESC, "
            "rowid DESC LIMIT 2")
    audio = rows("SELECT 1 FROM agent_speech_audio_assets WHERE session_id=? LIMIT 1")
    jobs = rows("SELECT job_id FROM agent_session_subtitle_jobs WHERE session_id=? ORDER BY rowid DESC LIMIT 1")
    confirmations = rows("SELECT action,state,expires_at FROM agent_session_confirmations WHERE session_id=? "
        "AND (state NOT IN ('approved','rejected','expired','stale') OR action='speech_render') "
        "ORDER BY (state NOT IN ('approved','rejected','expired','stale')) DESC,rowid DESC LIMIT 64")
    intents = rows("SELECT kind,state,task_id FROM agent_submission_intents WHERE session_id=? "
        "ORDER BY (state NOT IN ('submitted','resolved')) DESC,rowid DESC LIMIT 64")
    receipts = rows("SELECT key,result FROM agent_session_idempotency WHERE session_id=? "
        "AND (key LIKE 'subtitle:%' OR key LIKE 'creation:%') "
        "AND CASE WHEN json_valid(result) THEN COALESCE(json_extract(result,'$.state'),'unknown') "
        "NOT IN ('done','resolved','succeeded','failed','error','cancelled','submitted') ELSE 1 END "
        "ORDER BY rowid DESC LIMIT 1")
    binding = document(row.get("task_binding"))
    bound = binding.get("task_id", "") if binding.get("system") == "v2" else ""
    tasks = rows("SELECT t.task_id,t.state,t.type,t.stage,t.error FROM tasks t WHERE "
        "t.task_id IN (SELECT task_id FROM agent_submission_intents WHERE session_id=? AND task_id<>'') "
        "OR t.client_request_id IN (SELECT client_request_id FROM agent_submission_intents WHERE session_id=?) "
        "OR (t.task_id=? AND ?<>'') ORDER BY (t.state IN ('queued','running','cancelling')) DESC, "
        "t.rowid DESC LIMIT 64", (sid, sid, bound, bound))
    for item in tasks:
        item["error"] = document(item["error"])
    reference = []
    for item in rows("SELECT payload FROM agent_session_events WHERE session_id=? AND event_type='tool_result' "
        "AND json_valid(payload) AND json_extract(payload,'$.tool') IN ('analyze_reference','observe_reference') "
        "AND json_extract(payload,'$.ok')=1 ORDER BY seq DESC LIMIT 64"):
        event = document(item["payload"])
        if event.get("tool") in ("analyze_reference", "observe_reference") and event.get("ok"):
            result = document(event.get("result"))
            analysis = document(result.get("analysis"))
            if analysis and not any(previous.get("analysis_id") == analysis.get("analysis_id") for previous in reference):
                reference.append(analysis)
    pending = False

    def state(value):
        nonlocal unknown, pending
        if value in _ACTIVE:
            pending = True
        elif value and value not in _FINISHED:
            unknown = True

    for item in confirmations:
        if item.get("state") == "pending" and item.get("expires_at"):
            try:
                expires = datetime.fromisoformat(item["expires_at"])
                if expires.tzinfo and expires <= datetime.now(timezone.utc):
                    continue
            except (ValueError, TypeError):
                unknown = True
        state(item.get("state"))
    for item in intents:
        if not item.get("task_id") or item.get("state") not in ("submitted", "resolved"):
            state(item.get("state"))
    for items in records.values():
        for item in items:
            state(item.get("status"))
            if item.get("request_state") == "unknown":
                unknown = True
    for item in receipts:
        if item["key"].startswith(("subtitle:", "creation:")):
            state(document(item["result"]).get("state"))
    for item in tasks:
        state(item.get("state"))
    if row.get("state") not in ("idle", "running", "interrupted", "ready", "failed", "complete"):
        unknown = True
    return dict(row=row, assets=assets, plan=plan, story=story, speech=speech, subtitle=subtitle,
                precut=precut, records=records, audio=audio, jobs=jobs, confirmations=confirmations,
                intents=intents, tasks=tasks, reference=reference, binding=binding,
                brief=brief, archived=bool(projects and projects[0]["archived"]),
                unknown=unknown, pending=pending)


def _reason(name, meta, service):
    if meta["archived"] and (name == "inspect_materials" or not TOOLS[name].get("read_only")):
        return "本会话作品已归档，请先恢复作品再操作"
    if meta["unknown"] and name not in _QUERY_TOOLS:
        return "本会话提交或本地状态待核查，请先查询原任务与记录"
    if meta["pending"] and name not in _QUERY_TOOLS:
        return "本会话已有待确认或执行中操作，请先查询进度并处理原操作"
    plan, assets = meta["plan"], meta["assets"]
    video = any(item.get("width") and item.get("height") for item in assets)
    requirements = {
        "inspect_materials": (bool(meta["row"].get("material_root")), "请先为本会话选择素材目录"),
        "observe_execution": (bool(meta["tasks"] or meta["intents"] or meta["binding"])
                              or meta["explicit_task"], "本会话尚无执行任务，请先核对任务记录或提供任务编号"),
        "cancel_execution": (bool(meta["tasks"] or meta["binding"]) or meta["explicit_task"]
                             or meta["row"]["session_id"] in getattr(service, "_active", {}),
                             "本会话尚无正在处理的任务"),
        "propose_plan": (bool(assets), "请先读取本会话素材"),
        "assess_material_quality": (bool(assets), "请先读取本会话素材"),
        "inspect_video": (video, "请先读取本会话视频素材"),
        **{tool: (bool(plan), "请先保存本会话剪辑方案") for tool in
           ("propose_plan_patch", "apply_plan_patch", "edit_shots", "validate_plan", "render_preview", "start_render")},
        "update_story_draft": (bool(meta["story"]), "请先保存本会话故事草稿"),
        "prepare_story_shot_generation": (bool(meta["story"]), "请先保存本会话故事草稿"),
        "prepare_story_edit_plan": (bool(meta["story"]) and bool(assets) and not plan,
                                    "需已有故事与本会话素材；替换现有方案请在工作区核对"),
        "observe_story_generation": (bool(meta["records"]["story"]), "本会话尚无故事生成记录"),
        "update_speech_draft": (bool(meta["speech"]), "请先保存本会话口播文稿"),
        "prepare_speech_generation": (bool(meta["speech"]), "请先保存本会话口播文稿"),
        "observe_speech_generation": (bool(meta["records"]["speech"]), "本会话尚无配音生成记录"),
        "prepare_speech_render": (bool(meta["speech"]) and video and bool(meta["audio"]),
                                  "需本会话口播文稿、视频和已采纳音轨"),
        "save_subtitle_draft": (bool(assets), "请先读取本会话字幕来源素材"),
        "import_subtitle_text": (bool(assets), "请先读取本会话字幕来源素材"),
        "export_subtitle": (bool(meta["subtitle"]), "请先保存本会话字幕"),
        "observe_subtitle_transcription": (bool(meta["jobs"]), "本会话尚无字幕识别记录"),
        "import_subtitle_transcription": (bool(meta["jobs"]), "本会话尚无字幕识别记录"),
        "inspect_silence_candidates": (bool(assets), "请先读取本会话精剪来源素材"),
        "decide_precut_candidates": (bool(meta["precut"]), "请先保存本会话精剪候选"),
        "preview_precut_mapping": (bool(meta["precut"]), "请先保存本会话精剪候选"),
        "prepare_semantic_review": (bool(meta["subtitle"]) and (not meta["precut"] or
                                    meta["precut"].get("asset_id") == meta["subtitle"].get("asset_id")),
                                    "需已保存的字幕，现有精剪候选须属于同一素材"),
        "observe_semantic_review": (bool(meta["records"]["semantic"]), "本会话尚无语义分析记录"),
        "analyze_reference": (bool(assets), "请先读取本会话参考片素材"),
        "observe_reference": (bool(meta["reference"]), "本会话尚无参考片分析记录"),
        "prepare_reference_shot": (bool(meta["reference"]) and
                                    meta["reference"][0].get("state") in ("succeeded", "partial"),
                                    "请先完成本会话最新参考片分析并核对镜头"),
        "retry_execution": (any(item["state"] == "failed" and item["error"].get("code") == "E_INTERRUPTED"
                                and item["type"] in ("mix", "replicate", "precut_render")
                                for item in meta["tasks"]), "本会话尚无可重试的中断任务"),
        "open_result": (any(item["state"] == "succeeded" for item in meta["tasks"]),
                        "本会话尚无成功任务产物"),
        "prepare_audio_post": (any(item["state"] == "succeeded" for item in meta["tasks"]),
                               "请先完成本会话成片任务"),
    }
    speech_render = any(item["action"] == "speech_render" for item in meta["confirmations"])
    requirements["observe_speech_render"] = (speech_render, "本会话尚无口播制作记录")
    requirements["retry_speech_render"] = (speech_render and any(
        item["state"] == "failed" and item["stage"] == "interrupted" and item["type"] == "speech_render"
        and item["error"].get("code") == "E_INTERRUPTED" for item in meta["tasks"]),
        "本会话尚无中断的口播制作记录")
    if name in ("analyze_reference", "observe_reference", "prepare_reference_shot"):
        if getattr(service.ctx, "analysis", None) is None:
            return "参考片分析服务未启用"
    allowed, reason = requirements.get(name, (True, ""))
    return "" if allowed else reason


def select_tools(service, sid: str, text: str, groups=()) -> dict:
    """Select tools by local stage and current request, including run discoveries.

    Unknown readiness is resolved by the existing execution preflight rather than
    guessed from model names or probed while building this inexpensive catalog.
    Returned reasons are fixed strings and never include stored paths or errors.
    """
    with service.db.transaction():
        meta = _snapshot(service, sid)
    request = text.casefold() if isinstance(text, str) else ""
    meta["explicit_task"] = bool(re.search(r"(?<![\w-])task[_-][a-z0-9_-]+", request))
    selected = {"meta", "hypit"}
    if meta["assets"]:
        selected.update(("materials", "plan"))
    if meta["plan"]:
        selected.update(("plan", "render"))
    for group in ("story", "speech", "subtitle", "precut"):
        if meta[group]:
            selected.add(group)
    if meta["records"]["story"]:
        selected.add("story")
    if meta["records"]["speech"] or meta["audio"]:
        selected.add("speech")
    if meta["records"]["semantic"]:
        selected.add("precut")
    if meta["jobs"]:
        selected.add("subtitle")
    if meta["reference"]:
        selected.add("reference")
    if meta["brief"].get("workflow") == "replicate" or meta["row"].get("workspace") == "replicate":
        selected.add("reference")
    if meta["tasks"] or meta["intents"] or meta["unknown"] or meta["pending"]:
        selected.add("execution")
    if any(item["state"] == "succeeded" for item in meta["tasks"]):
        selected.add("audio")
    if meta["binding"].get("system") == "legacy":
        selected.add("hypit")
    for group, keywords in _KEYWORDS.items():
        if any(keyword in request for keyword in keywords):
            selected.add(group)
    requested = (groups,) if isinstance(groups, str) else groups
    if isinstance(requested, (tuple, list, set, frozenset)):
        selected.update(group for group in requested if isinstance(group, str) and group in TOOL_GROUPS)
    if meta["archived"]:
        stage = "archived"
    elif meta["unknown"]:
        stage = "unknown"
    elif meta["pending"]:
        stage = "pending"
    elif any(item["state"] == "succeeded" for item in meta["tasks"]):
        stage = "result"
    elif meta["plan"]:
        stage = "plan"
    else:
        stage = next((group for group in ("speech", "story", "precut", "subtitle") if meta[group]),
                     "materials" if meta["assets"] else "empty")
    active_groups = [group for group in TOOL_GROUPS if group in selected]
    tools, unavailable = [], []
    for group in active_groups:
        for name in discover_group(group):
            reason = _reason(name, meta, service)
            if reason:
                unavailable.append({"tool": name, "reason": reason})
            else:
                tools.append(name)
    if meta["unknown"] or meta["pending"]:
        tools.sort(key=lambda name: (not name.startswith("observe_"), name != "discover_tools"))
    return {"stage": stage, "tools": tools, "groups": active_groups, "unavailable": unavailable}
