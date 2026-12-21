"""Controlled decisions for the actual strategy mix engine acceptance."""

import re


def batch_decision(state: dict) -> dict:
    text = state["user_text"]
    feedback = state.get("tool_feedback") or []
    plan = state.get("current_plan") or {}

    def call(name, **args):
        return {"tool_calls": [{"tool": name, "args": args}]}

    if feedback:
        assert all(item["ok"] for item in feedback), feedback
        return {"reply": "批量混剪操作已记录，请核对当前方案及任务。"}
    if "原声保留预设" in text:
        return call("prepare_audio_post", preset="original")
    if "Hypit 工程" in text:
        return call("prepare_hypit_project", task_id=re.search(r"task_[a-f0-9]+", text).group())
    if "批量混剪出2条" in text:
        materials = sorted(state["materials"], key=lambda item: "主体画面" not in item["name"])
        assert len(materials) == 2
        return call("propose_plan", mode="strategy", options={
            "target_duration_seconds": 4, "output_count": 2,
            "width": 640, "height": 512, "fps": 15,
            "golden_three_seconds": False, "shuffle_shots": False, "micro_zoom": False},
            shots=[{"asset_id": item["asset_id"], "source_start_seconds": 0,
                    "source_end_seconds": 2} for item in materials],
            rationale="使用两份测试素材检验批量混剪及各条成片差异。")
    if "开启乱序" in text:
        return call("apply_plan_patch", base_plan_revision=plan["revision"],
                    options_patch={"shuffle_shots": True, "micro_zoom": True})
    if "宽改成" in text:
        return call("apply_plan_patch", base_plan_revision=plan["revision"],
                    options_patch={"width": 320, "height": 256})
    if "起点改成" in text:
        return call("edit_shots", base_plan_revision=plan["revision"], operations=[{
            "op": "retime", "shot_index": 0,
            "source_start_seconds": .5, "source_end_seconds": 2.5}])
    if "预览" in text:
        return call("render_preview", seconds=2, plan_revision=plan["revision"])
    if "开始制作" in text:
        return call("start_render", plan_revision=plan["revision"])
    raise ValueError("Unexpected batch verification message")
