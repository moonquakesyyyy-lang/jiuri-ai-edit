"""Controlled decisions for the local reference workflow acceptance."""
import re


def reference_decision(text: str, feedback: list) -> dict:
    if feedback:
        return {"reply": "工具结果已保存，请核对镜头和费用。"}
    match = re.fullmatch(r"请拆解参考片 (\S+)", text)
    if match:
        return {"tool_calls": [{"tool": "analyze_reference", "args": {"reference_asset_id": match[1]}}]}
    match = re.fullmatch(r"为参考片 (\S+) 的 (\S+) 准备生成草稿，提示词：(.+)", text)
    if match:
        return {"tool_calls": [{"tool": "prepare_reference_shot", "args": {
            "analysis_id": match[1], "shot_id": match[2], "prompt": match[3]}}]}
    raise ValueError("Unexpected local reference acceptance message")
