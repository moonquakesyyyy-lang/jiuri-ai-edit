"""Controlled model decisions; search, media tools and task execution stay real."""
import re
import os


def journey_decision(state: dict, messages: list) -> dict:
    text = state["user_text"]
    feedback = state.get("tool_feedback") or []
    plan = state.get("current_plan") or {}

    if "沿用调研资料聊聊图书节奏" in text:
        for label, action in (("甲", "render"), ("乙", "preview"), ("丙", "cancel")):
            if text.endswith(label):
                return {"action": action, "reply": "已阅读图书节奏资料。"}

    def call(tool, **args):
        return {"tool_calls": [{"tool": tool, "args": args}]}

    if "长任务方案" in text:
        if not feedback:
            asset = next(item for item in state["materials"] if "主体画面" in item["name"])
            return call("propose_plan", mode="shots", options={
                "width": 1080, "height": 1920, "fps": 30,
                "target_duration_seconds": 60, "micro_zoom": False, "shuffle_shots": False,
            }, shots=[{"asset_id": asset["asset_id"], "source_start_seconds": .5,
                       "source_end_seconds": 2.5} for _ in range(30)],
                rationale="重复测试素材构成60秒竖屏时间线，用于渲染期间界面响应测量。")
        return {"reply": "60秒竖屏长任务方案已准备。"}
    if "查询任务" in text:
        if not feedback:
            return call("observe_execution")
        return {"reply": "当前任务状态：" + feedback[0]["result"]["state"]}
    if "先调研" in text or "沿用刚才的调研结果" in text:
        if os.environ.get("JIURI_VERIFY_HISTORY_WINDOW") == "1" and not feedback:
            assert any("历史消息0519" in str(item.get("content")) for item in messages)
        continuing = "沿用刚才的调研结果" in text
        if not feedback and not continuing:
            return call("research_web", query="book video marketing filming tips")
        research = next((item for item in feedback if item["tool"] == "research_web" and item["ok"]), None)
        if continuing and not research:
            research = next((item for item in reversed(state.get("recent_tool_outcomes", []))
                             if item.get("tool") == "research_web" and item.get("ok")), None)
        if not research:
            if len(feedback) == 1:
                return call("research_web", query="book trailer production tips")
            return {"reply": "公开搜索暂未返回结果，请稍后重试。"}
        quality_feedback = next((item for item in feedback if item["tool"] == "assess_material_quality" and item["ok"]), None)
        if not quality_feedback:
            return call("assess_material_quality")
        if not any(item["tool"] == "propose_plan" for item in feedback):
            source = research["result"]["sources"][0]
            quality = quality_feedback["result"]["items"]
            chosen = min(quality, key=lambda item: item["black_frame_ratio"])
            return call("propose_plan", mode="shots", options={
                "target_duration_seconds": 2, "width": 640, "height": 512,
                "fps": 15, "micro_zoom": False, "shuffle_shots": False,
            }, shots=[{"asset_id": chosen["asset_id"],
                       "source_start_seconds": 0, "source_end_seconds": 2}],
                rationale="调研来源：%s %s；本地黑帧检测选择测试素材，检验剪辑链路。"
                          % (source["title"], source["url"]))
        sources = research["result"]["sources"]
        return {"reply": "已检索公开资料并按本地画质生成方案。来源：" + sources[0]["url"]}
    if "起点改成" in text:
        if not feedback:
            return call("edit_shots", base_plan_revision=plan["revision"], operations=[{
                "op": "retime", "shot_index": 0,
                "source_start_seconds": .5, "source_end_seconds": 2.5}])
        return {"reply": "第一镜已改为0.5–2.5秒。"}
    if "宽改成" in text:
        if not feedback:
            return call("apply_plan_patch", base_plan_revision=plan["revision"],
                        options_patch={"width": 320, "height": 256})
        sources = [item for item in state.get("recent_tool_outcomes", [])
                   if item.get("tool") == "research_web"]
        if sources:
            url = sources[-1]["result"]["sources"][0]["url"]
        else:
            history = "\n".join(str(item.get("content") or "") for item in messages if item.get("role") == "assistant")
            urls = re.findall(r"https?://[^\s<>\"，。]+", history)
            assert urls, "Research citation missing from follow-up model history"
            url = urls[-1].rstrip(".;")
        return {"reply": "已改为320×256。原调研来源：" + url}
    if "预览" in text:
        if not feedback:
            return call("render_preview", seconds=2, plan_revision=plan["revision"])
        return {"reply": "预览已请求，请查看任务结果。"}
    if "开始制作" in text:
        if not feedback:
            return call("start_render", plan_revision=plan["revision"])
        return {"reply": "制作确认已准备。"}
    raise ValueError("Unexpected journey verification message")
