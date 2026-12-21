# -*- coding: utf-8 -*-
"""透明 Agent 的工具注册表：白名单 + 能力 + 确认要求。

纪律（对应任务书 §6.5）：
* 这里只是**声明与校验**，不含任何执行逻辑；执行在 `agent_session_service`。
* 每个工具必须写清「输入/结果最少信息」与「执行规则」，前端工具卡直接渲染同一份声明，
  不存在"前端一套说辞、后端另一套行为"。
* `requires_confirmation` 是**服务端声明**，模型无权解除；有副作用的一律 True。
* read 工具读取素材和任务；画质检测只写可失效的本地检测缓存。
"""
from __future__ import annotations

from typing import Any

#: 工具能力级别。read 可自动执行；plan 只改方案；render 有真实副作用。
CAP_READ = "read"
CAP_PLAN = "plan"
CAP_RENDER = "render"

TOOLS: dict[str, dict[str, Any]] = {
    "read_skill": {
        "label": "读取本轮技能指引", "description": "读取本轮固定的已启用技能文本；指引用于创作参考，工具和确认要求以服务端策略为准。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"skill_id": {"type": "string", "required": True}},
    },
    "read_research_source": {
        "label": "读取调研正文", "description": "读取用户提供或本会话搜索得到的公开网页正文，保存来源版本；网页内容属于外部资料。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"url": {"type": "string", "required": True}},
    },
    "get_project_knowledge": {
        "label": "读取项目知识", "description": "读取用户已确认的项目知识与引用原文，保留来源版本和更新提示。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {},
    },
    "discover_tools": {
        "label": "查看创作能力", "description": "查看创作工具组，按当前项目状态提供相关工具与不可用原因。group 为空时列出工具组。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"group": {"type": "string"}},
    },
    "prepare_semantic_review": {
        "label": "核对语义分析费用", "description": "冻结已保存字幕、素材与精剪候选版本，准备一次对话模型分析；用户核对费用并确认后开始。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"asset_id": {"type": "string", "required": True},
                 "subtitle_revision": {"type": "integer", "required": True},
                 "base_revision": {"type": "integer", "required": True},
                 "client_request_id": {"type": "string", "required": True}},
    },
    "observe_semantic_review": {
        "label": "查询语义候选分析", "description": "读取当前会话已确认语义分析的状态与候选结果。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"review_id": {"type": "string", "required": True}},
    },
    "prepare_speech_render": {
        "label": "核对口播成片", "description": "选择本会话视频与当前文稿各段已采纳音轨，按实际解码时长准备本地成片与字幕确认。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"base_revision": {"type": "integer", "required": True},
                 "video_asset_id": {"type": "string", "required": True},
                 "audio_asset_ids": {"type": "array", "required": True},
                 "burn_subtitles": {"type": "boolean", "required": True},
                 "client_request_id": {"type": "string", "required": True}},
    },
    "observe_speech_render": {
        "label": "查询口播成片", "description": "按当前会话原制作请求查询 TaskManager 进度与 MP4、SRT 结果。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"client_request_id": {"type": "string", "required": True}},
    },
    "retry_speech_render": {
        "label": "重试中断口播成片", "description": "核对本会话因服务重启中断的口播任务，按原稿、音轨、视频和输出目录准备新确认；用户确认后提交新任务。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"source_task_id": {"type": "string", "required": True},
                 "client_request_id": {"type": "string", "required": True}},
    },
    "prepare_speech_draft": {
        "label": "创建口播文稿", "description": "保存独立口播文稿与分段；首次 base_revision 为 0。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"content": {"type": "object", "required": True}, "base_revision": {"type": "integer", "required": True},
                 "client_request_id": {"type": "string", "required": True}, "source_text": {"type": "string"}},
    },
    "update_speech_draft": {
        "label": "保存口播修订", "description": "核对当前文稿版本后保存完整内容与分段。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"content": {"type": "object", "required": True}, "base_revision": {"type": "integer", "required": True},
                 "client_request_id": {"type": "string", "required": True}, "source_text": {"type": "string"}},
    },
    "get_speech_draft": {
        "label": "读取口播文稿", "description": "读取本会话当前或历史口播修订。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"revision": {"type": "integer"}},
    },
    "validate_speech_draft": {
        "label": "检查口播文稿", "description": "核对文稿字段、分段编号、顺序与长度。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"revision": {"type": "integer"}, "content": {"type": "object"}},
    },
    "prepare_speech_generation": {
        "label": "准备分段配音", "description": "按已保存分段和配置的默认 TTS 档案准备配音草稿；whole_script 使用全部已保存分段。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"base_revision": {"type": "integer", "required": True}, "scope": {"type": "string", "required": True},
                 "segment_ids": {"type": "array"}, "client_request_id": {"type": "string", "required": True}},
    },
    "confirm_speech_generation": {
        "label": "核对配音费用", "description": "用户在口播工作区核对服务商实际费用后创建确认单；确认后提交 TTS 作业。",
        "capability": CAP_RENDER, "read_only": False, "requires_confirmation": True,
        "args": {"generation_id": {"type": "string", "required": True}, "draft_digest": {"type": "string", "required": True},
                 "cost_confirmed": {"type": "boolean", "required": True}, "client_request_id": {"type": "string", "required": True}},
    },
    "observe_speech_generation": {
        "label": "查询分段配音", "description": "读取本会话已登记的 TTS 作业、真实音轨与试听地址。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"generation_id": {"type": "string", "required": True}},
    },
    "resume_speech_generation": {
        "label": "恢复原配音提交", "description": "用户明确恢复原 TTS 请求；仅支持声明幂等的原服务商与请求编号。",
        "capability": CAP_RENDER, "read_only": False, "requires_confirmation": True,
        "args": {"generation_id": {"type": "string", "required": True}, "client_request_id": {"type": "string", "required": True}},
    },
    "adopt_speech_generation": {
        "label": "采纳分段音轨", "description": "核对已完成 TTS 产物与当前文稿分段后登记独立音轨资产。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"generation_id": {"type": "string", "required": True}, "output_index": {"type": "integer", "required": True},
                 "segment_id": {"type": "string", "required": True}, "base_revision": {"type": "integer", "required": True},
                 "client_request_id": {"type": "string", "required": True}},
    },
    "prepare_story_shot_generation": {
        "label": "准备故事镜头生成", "description": "将已保存故事镜头准备为关键帧图片或视频；图生视频只引用本镜头已采纳关键帧。核对模型与参数后由用户确认提交。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"base_story_revision": {"type": "integer", "required": True},
            "shot_id": {"type": "string", "required": True}, "kind": {"type": "string"},
            "options": {"type": "object"}, "reference_asset_ids": {"type": "array"},
            "client_request_id": {"type": "string", "required": True}},
    },
    "confirm_story_shot_generation": {
        "label": "核对故事镜头生成", "description": "用户在工作区勾选服务商费用核对后准备确认摘要；确认后提交真实图像或视频作业。",
        "capability": CAP_RENDER, "read_only": False, "requires_confirmation": True,
        "args": {"generation_id": {"type": "string", "required": True}, "draft_digest": {"type": "string", "required": True},
            "cost_confirmed": {"type": "boolean", "required": True}, "max_cost": {"type": "number"}, "currency": {"type": "string"},
            "client_request_id": {"type": "string", "required": True}},
    },
    "observe_story_generation": {
        "label": "查询故事镜头生成", "description": "查询本会话已登记的真实视频作业及可预览产物。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"generation_id": {"type": "string", "required": True}},
    },
    "resume_story_generation": {
        "label": "恢复原故事生成提交", "description": "用户明确恢复结果未知的原请求；服务商声明幂等时使用原请求编号和模型签名恢复。",
        "capability": CAP_RENDER, "read_only": False, "requires_confirmation": True,
        "args": {"generation_id": {"type": "string", "required": True}, "client_request_id": {"type": "string", "required": True}},
    },
    "adopt_story_generation": {
        "label": "采纳故事镜头产物", "description": "核对真实作业与故事当前修订后登记关键帧图片，或导入视频并关联镜头素材。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"generation_id": {"type": "string", "required": True}, "output_index": {"type": "integer", "required": True},
            "base_story_revision": {"type": "integer", "required": True}, "shot_id": {"type": "string", "required": True},
            "client_request_id": {"type": "string", "required": True}},
    },
    "inspect_silence_candidates": {
        "label": "检测静音精剪候选", "description": "检测当前会话视频的静音区间，保留两端缓冲，形成可逐项核对的精剪候选。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"asset_id": {"type": "string", "required": True}, "noise_db": {"type": "number"},
            "min_silence": {"type": "number"}, "padding_seconds": {"type": "number"},
            "base_revision": {"type": "integer", "required": True}, "client_request_id": {"type": "string", "required": True}},
    },
    "get_precut_draft": {
        "label": "读取精剪候选", "description": "读取本会话当前或历史候选修订。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"revision": {"type": "integer"}},
    },
    "decide_precut_candidates": {
        "label": "核对精剪候选", "description": "逐项采纳删除、保留原段或撤销候选决定，保存新的候选修订。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"base_revision": {"type": "integer", "required": True}, "decisions": {"type": "array", "required": True},
            "client_request_id": {"type": "string", "required": True}},
    },
    "preview_precut_mapping": {
        "label": "预览精剪与字幕映射", "description": "只读计算已采纳删除区间、保留区间及字幕新时间，标出跨切点待核对字幕。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"revision": {"type": "integer", "required": True}, "subtitle_revision": {"type": "integer", "required": True}},
    },
    "prepare_precut_plan": {
        "label": "生成精剪方案", "description": "将已采纳候选及核对过的分段字幕保存为可预览剪辑方案；已有方案需在工作区明确替换。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"base_revision": {"type": "integer", "required": True}, "base_plan_revision": {"type": "integer", "required": True},
            "subtitle_revision": {"type": "integer", "required": True}, "replace_existing_plan": {"type": "boolean"},
            "confirm_subtitle_review": {"type": "boolean"}, "reviewed_cues": {"type": "array"},
            "client_request_id": {"type": "string", "required": True}},
    },
    "start_subtitle_transcription": {
        "label": "开始本地字幕识别", "description": "对本会话视频素材提交本地 Whisper 作业；首次模型下载或加载由用户在工作区明确确认。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"asset_id": {"type": "string", "required": True},
            "language": {"type": "string"}, "model_size": {"type": "string"},
            "allow_model_download": {"type": "boolean"}, "client_request_id": {"type": "string", "required": True}},
    },
    "observe_subtitle_transcription": {
        "label": "查询字幕识别", "description": "读取本会话已登记 Whisper 作业的实际状态。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"job_id": {"type": "string", "required": True}},
    },
    "import_subtitle_transcription": {
        "label": "导入识别字幕", "description": "从本会话成功作业登记的 SRT 产物建立可编辑字幕版本。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"job_id": {"type": "string", "required": True}, "artifact_index": {"type": "integer"},
            "base_revision": {"type": "integer", "required": True}, "client_request_id": {"type": "string", "required": True}},
    },
    "import_subtitle_text": {
        "label": "导入 SRT 字幕", "description": "解析用户提供的 SRT 文本，核对视频时长后保存字幕修订。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"asset_id": {"type": "string", "required": True}, "text": {"type": "string", "required": True},
            "base_revision": {"type": "integer", "required": True}, "client_request_id": {"type": "string", "required": True}},
    },
    "get_subtitle_draft": {
        "label": "读取字幕草稿", "description": "读取本会话当前或指定版本的字幕。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"revision": {"type": "integer"}},
    },
    "save_subtitle_draft": {
        "label": "保存字幕修订", "description": "核对时间顺序、素材归属与版本后保存字幕内容。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"asset_id": {"type": "string", "required": True}, "cues": {"type": "array"},
            "base_revision": {"type": "integer", "required": True}, "client_request_id": {"type": "string", "required": True}},
    },
    "export_subtitle": {
        "label": "准备字幕导出", "description": "准备 SRT 或字幕视频导出摘要；用户确认后进入现有任务队列。",
        "capability": CAP_RENDER, "read_only": False, "requires_confirmation": True,
        "args": {"revision": {"type": "integer", "required": True}, "format": {"type": "string", "required": True},
            "client_request_id": {"type": "string", "required": True}},
    },
    "prepare_story_edit_plan": {
        "label": "将故事分镜准备为剪辑方案",
        "description": "使用用户明确选择的视频素材与起止区间，将已保存故事分镜转换为可预览的逐镜剪辑方案。已有方案需界面勾选替换；制作沿用原确认流程。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {
            "base_story_revision": {"type": "integer", "required": True},
            "base_plan_revision": {"type": "integer", "required": True},
            "client_request_id": {"type": "string", "required": True},
            "bindings": {"type": "array", "required": False},
            "replace_existing_plan": {"type": "boolean", "required": False},
            "options": {"type": "object", "required": False},
        },
    },
    "prepare_story_draft": {
        "label": "创建剧本与分镜草稿",
        "description": "保存本会话的故事需求、剧本、章节、角色、场景和分镜草稿。首次创建 base_revision 为 0；内容由用户或当前对话提供。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {
            "content": {"type": "object", "required": True},
            "base_revision": {"type": "integer", "required": True},
            "client_request_id": {"type": "string", "required": True},
            "source_text": {"type": "string", "required": False},
        },
    },
    "update_story_draft": {
        "label": "保存剧本与分镜修订",
        "description": "基于本会话当前故事 revision 保存完整内容修订，保留章节、角色、场景与镜头引用。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {
            "content": {"type": "object", "required": True},
            "base_revision": {"type": "integer", "required": True},
            "client_request_id": {"type": "string", "required": True},
            "source_text": {"type": "string", "required": False},
        },
    },
    "get_story_draft": {
        "label": "读取剧本与分镜草稿",
        "description": "读取本会话当前或指定历史版本的故事内容。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"revision": {"type": "integer", "required": False}},
    },
    "validate_story_draft": {
        "label": "检查剧本与分镜内容",
        "description": "检查本会话草稿结构、角色场景与素材引用，列出需要补齐的内容。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {
            "revision": {"type": "integer", "required": False},
            "content": {"type": "object", "required": False},
        },
    },
    "prepare_hypit_project": {
        "label": "打开 Hypit 工程",
        "description": "核对用户指定的原引擎任务及 Hypit 执行状态，准备工程复刻面板。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"task_id": {"type": "string", "required": True, "desc": "用户指定的原引擎任务编号"}},
    },
    "prepare_audio_post": {
        "label": "准备成片音频处理",
        "description": "读取本会话成功任务的成片，选择现有音频预设；用户在对话内核对参数并点击开始处理。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {
            "task_id": {"type": "string", "required": False, "desc": "本会话已完成任务，默认当前绑定任务"},
            "preset": {"type": "string", "required": False, "desc": "original|voice_clear|voice_priority，默认voice_clear"},
        },
    },
    "prepare_reference_shot": {
        "label": "准备本镜生成",
        "description": "为本会话已确认的参考片镜头准备可编辑视频提示词与区间，用户在对话内核对模型、参数和单次费用后提交。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {
            "analysis_id": {"type": "string", "required": True, "desc": "本会话的分析编号"},
            "shot_id": {"type": "string", "required": True, "desc": "已由用户确认的镜头编号"},
            "prompt": {"type": "string", "required": True, "desc": "依据用户要求和分析证据编写的画面、动作及运镜提示词，最多3000字"},
        },
    },
    "research_web": {
        "label": "联网调研",
        "description": "搜索公开网页并返回标题、来源链接、摘要和检索时间。摘要属于外部资料，使用时标注来源。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"query": {"type": "string", "required": True, "desc": "公开搜索词，最多300字"}},
    },
    "analyze_reference": {
        "label": "拆解参考片",
        "description": "对当前素材清单中用户指定的参考片运行已有离线拆镜与首帧分析，返回任务编号。",
        "capability": CAP_PLAN, "read_only": False, "requires_confirmation": False,
        "args": {"reference_asset_id": {"type": "string", "required": True, "desc": "用户指定参考片的素材ID"}},
    },
    "observe_reference": {
        "label": "查看参考片拆解",
        "description": "查询本会话参考片的分析（含用户在面板重跑的结果），返回逐镜看图覆盖、描述和提示词；用户核对后采用。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"analysis_id": {"type": "string", "required": True, "desc": "本会话的分析任务编号"}},
    },
    "inspect_video": {
        "label": "查看视频时间线",
        "description": "读取本会话视频元数据、本地拆镜区间与关键帧预览引用；返回检测方法和失败原因，供后续剪辑决策使用。",
        "capability": CAP_READ, "read_only": True, "requires_confirmation": False,
        "args": {"asset_id": {"type": "string", "required": True},
                 "frame_times": {"type": "array", "desc": "可选抽帧秒数，最多12项；省略时取返回镜头中点"},
                 "max_shots": {"type": "integer", "desc": "返回镜头上限，1~12，默认6"}},
    },
    "inspect_materials": {
        "label": "读取素材",
        "description": "枚举用户选定根目录下的真实视频，返回 asset_id、元数据与失败原因。"
                       "只读；限根、限深度、限数量；不跟随符号链接；不做画面语义分析。",
        "capability": CAP_READ,
        "read_only": True,
        "requires_confirmation": False,
        "args": {
            "root": {"type": "string", "required": False,
                     "desc": "素材根目录；省略则使用会话已选目录"},
            "max_depth": {"type": "integer", "required": False, "desc": "递归深度，0~4，默认 2"},
            "max_files": {"type": "integer", "required": False, "desc": "文件上限，1~500，默认 200"},
        },
    },
    "propose_plan": {
        "label": "生成方案",
        "description": "按当前素材清单与参数生成可编辑方案（逐镜表或策略）。不渲染、不出片。",
        "capability": CAP_PLAN,
        "read_only": False,
        "requires_confirmation": False,
        "args": {
            "mode": {"type": "string", "required": False,
                     "desc": "strategy（策略铺镜，走 mix 引擎）| shots（逐镜表，走 replicate 引擎）"},
            "options": {"type": "object", "required": False,
                        "desc": "白名单参数补丁：golden_three_seconds/shuffle_shots/micro_zoom/"
                                "width/height/fps/target_duration_seconds/output_count"},
            "shots": {"type": "array", "required": False,
                      "desc": "模型逐镜草案：[{asset_id, source_start_seconds, source_end_seconds}]；"
                              "只接受当前素材清单中的 ID 和素材时长边界"},
            "rationale": {"type": "string", "required": False,
                          "desc": "方案依据，须只基于本轮提供的素材元数据"},
        },
    },
    "assess_material_quality": {
        "label": "评估素材画质",
        "description": "用本地 FFmpeg 抽样检测清晰度、亮度与黑帧，复用当前文件版本的缓存。"
                       "每次最多 4 个当前清单素材；返回逐项指标与失败原因，供选片参考。",
        "capability": CAP_READ,
        "read_only": True,
        "requires_confirmation": False,
        "args": {
            "asset_ids": {"type": "array", "required": False,
                          "desc": "当前清单中的素材 ID，最多 4 个；省略则选前 4 个未评估素材"},
        },
    },
    "propose_plan_patch": {
        "label": "提议参数修改",
        "description": "把自然语言需求转成白名单参数补丁并给出可见差异；不提交执行。",
        "capability": CAP_PLAN,
        "read_only": False,
        "requires_confirmation": False,
        "args": {
            "base_plan_revision": {"type": "integer", "required": True, "desc": "基线方案版本"},
            "options_patch": {"type": "object", "required": True, "desc": "白名单参数"},
            "text": {"type": "string", "required": False, "desc": "用户原话（留痕用）"},
        },
    },
    "apply_plan_patch": {
        "label": "应用参数修改",
        "description": "把已展示的白名单补丁写入方案，生成新版本（可回退旧版本）。",
        "capability": CAP_PLAN,
        "read_only": False,
        "requires_confirmation": False,
        "args": {
            "base_plan_revision": {"type": "integer", "required": True, "desc": "基线方案版本"},
            "options_patch": {"type": "object", "required": True, "desc": "白名单参数"},
        },
    },
    "edit_shots": {
        "label": "修改镜头表",
        "description": "替换某镜素材、改起止点、调整顺序。服务端逐项校验边界；不渲染。",
        "capability": CAP_PLAN,
        "read_only": False,
        "requires_confirmation": False,
        "args": {
            "base_plan_revision": {"type": "integer", "required": True, "desc": "基线方案版本"},
            "operations": {"type": "array", "required": True,
                           "desc": "[{op: replace|retime|move, shot_index, asset_id?, "
                                   "source_start_seconds?, source_end_seconds?, to_index?}]"},
        },
    },
    "validate_plan": {
        "label": "校验方案",
        "description": "校验素材存在、区间边界、时间线连续、分辨率/FPS/数量上限。不授予执行权限。",
        "capability": CAP_PLAN,
        "read_only": True,
        "requires_confirmation": False,
        "args": {"plan_revision": {"type": "integer", "required": False, "desc": "缺省=当前版本"}},
    },
    "render_preview": {
        "label": "渲染预览",
        "description": "按当前方案渲染前 N 秒真实预览文件（走真实任务队列，占用本机 CPU）。"
                       "不覆盖正式成片。",
        "capability": CAP_RENDER,
        "read_only": False,
        "requires_confirmation": False,
        "args": {
            "seconds": {"type": "number", "required": False, "desc": "预览时长，默认 10 秒，上限 30"},
            "plan_revision": {"type": "integer", "required": False, "desc": "缺省=当前版本"},
            "explicit": {"type": "boolean", "required": False,
                         "desc": "用户原话是否明确要求「预览前N秒」；未明确时服务端会要求确认"},
        },
    },
    "start_render": {
        "label": "开始制作",
        "description": "用已确认的方案创建真实渲染任务（v2 任务账本为唯一事实来源）。需服务端确认。",
        "capability": CAP_RENDER,
        "read_only": False,
        "requires_confirmation": True,
        "args": {
            "plan_revision": {"type": "integer", "required": False,
                              "desc": "要执行的方案版本；缺省=当前版本"},
            "output_dir": {"type": "string", "required": False, "desc": "输出目录；缺省用会话目录"},
        },
    },
    "retry_execution": {
        "label": "按原方案重试",
        "description": "为本会话中断失败的预览或制作创建一次子尝试，保留原方案、素材、目录和随机种子。"
                       "预览与制作均需重新确认；已有子尝试时查询该任务。",
        "capability": CAP_RENDER,
        "read_only": False,
        "requires_confirmation": True,
        "args": {"task_id": {"type": "string", "required": True, "desc": "本会话中断失败的任务编号"}},
    },
    "observe_execution": {
        "label": "观察执行",
        "description": "只读查询真实任务快照与阶段进度；不重提、不隐式同步。",
        "capability": CAP_READ,
        "read_only": True,
        "requires_confirmation": False,
        "args": {"task_id": {"type": "string", "required": False, "desc": "缺省=会话绑定任务"}},
    },
    "cancel_execution": {
        "label": "取消执行",
        "description": "对真实任务提交取消；返回「已请求取消」，以后端终态为准。",
        "capability": CAP_RENDER,
        "read_only": False,
        "requires_confirmation": False,
        "args": {"task_id": {"type": "string", "required": False, "desc": "缺省=会话绑定任务"}},
    },
    "open_result": {
        "label": "查看产物",
        "description": "复核已完成任务的产物文件存在性与大小；桌面打开由前端 bridge 执行。",
        "capability": CAP_READ,
        "read_only": True,
        "requires_confirmation": False,
        "args": {"task_id": {"type": "string", "required": False, "desc": "缺省=会话绑定任务"}},
    },
}


class ToolError(Exception):
    """工具参数/能力错误。code 稳定、给前端做分支；message 给人看。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def describe(tool_names=None) -> list[dict[str, Any]]:
    """给前端/诊断用的能力清单（顺序稳定）。"""
    from .agent_skill_catalog import skill_catalog

    catalog = skill_catalog()
    entries = {item["name"]: item for item in catalog["tools"]}
    return [{"name": name, **{k: v for k, v in spec.items() if k != "args"},
             "args": spec["args"], "catalog_version": catalog["catalog_version"],
             "registry_digest": catalog["registry_digest"], "groups": entries[name]["groups"]}
            for name, spec in TOOLS.items()
            if tool_names is None or name in tool_names]


def _object(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties,
            "required": required or [], "additionalProperties": False}


def decision_schema(tool_names=None) -> dict:
    from .story_draft_schema import StoryContent
    story_schema = StoryContent.model_json_schema()
    story_definitions = story_schema.pop("$defs", {})

    def inline_story_refs(value):
        if isinstance(value, list):
            return [inline_story_refs(item) for item in value]
        if not isinstance(value, dict):
            return value
        reference = value.get("$ref", "")
        if reference.startswith("#/$defs/"):
            return inline_story_refs(story_definitions[reference.rsplit("/", 1)[-1]])
        return {key: inline_story_refs(item) for key, item in value.items()}

    story_schema = inline_story_refs(story_schema)
    string = {"type": "string"}
    number = {"type": "number"}
    integer = {"type": "integer"}
    array = lambda item, maximum=None: {"type": "array", "items": item,
                                         **({"maxItems": maximum} if maximum else {})}
    args = {
        "read_skill": _object({"skill_id": string}, ["skill_id"]),
        "read_research_source": _object({"url": string}, ["url"]),
        "get_project_knowledge": _object({}),
        "discover_tools": _object({"group": string}),
        "prepare_speech_render": _object({"base_revision": integer, "video_asset_id": string,
            "audio_asset_ids": array(string, 240), "burn_subtitles": {"type": "boolean"},
            "client_request_id": string}, ["base_revision", "video_asset_id", "audio_asset_ids", "burn_subtitles", "client_request_id"]),
        "observe_speech_render": _object({"client_request_id": string}, ["client_request_id"]),
        "retry_speech_render": _object({"source_task_id": string, "client_request_id": string}, ["source_task_id", "client_request_id"]),
        "prepare_speech_draft": _object({"content": {"type": "object"}, "base_revision": integer, "client_request_id": string, "source_text": string}, ["content", "base_revision", "client_request_id"]),
        "update_speech_draft": _object({"content": {"type": "object"}, "base_revision": integer, "client_request_id": string, "source_text": string}, ["content", "base_revision", "client_request_id"]),
        "get_speech_draft": _object({"revision": integer}),
        "validate_speech_draft": _object({"revision": integer, "content": {"type": "object"}}),
        "prepare_speech_generation": _object({"base_revision": integer, "scope": {"type": "string", "enum": ["segments", "whole_script"]}, "segment_ids": array(string, 240), "client_request_id": string}, ["base_revision", "scope", "client_request_id"]),
        "confirm_speech_generation": _object({"generation_id": string, "draft_digest": string, "cost_confirmed": {"type": "boolean"}, "client_request_id": string}, ["generation_id", "draft_digest", "cost_confirmed", "client_request_id"]),
        "observe_speech_generation": _object({"generation_id": string}, ["generation_id"]),
        "resume_speech_generation": _object({"generation_id": string, "client_request_id": string}, ["generation_id", "client_request_id"]),
        "adopt_speech_generation": _object({"generation_id": string, "output_index": integer, "segment_id": string, "base_revision": integer, "client_request_id": string}, ["generation_id", "output_index", "segment_id", "base_revision", "client_request_id"]),
        "prepare_story_shot_generation": _object({"base_story_revision": integer, "shot_id": string,
            "kind": {"type": "string", "enum": ["t2v", "i2v", "image"]}, "reference_asset_ids": array(string, 1),
            "options": _object({"duration": number, "aspect": string, "resolution": string, "size": string, "count": integer}), "client_request_id": string},
            ["base_story_revision", "shot_id", "client_request_id"]),
        "confirm_story_shot_generation": _object({"generation_id": string, "draft_digest": string,
            "cost_confirmed": {"type": "boolean"}, "max_cost": {"type": ["number", "null"]},
            "currency": string, "client_request_id": string}, ["generation_id", "draft_digest", "cost_confirmed", "client_request_id"]),
        "observe_story_generation": _object({"generation_id": string}, ["generation_id"]),
        "resume_story_generation": _object({"generation_id": string, "client_request_id": string}, ["generation_id", "client_request_id"]),
        "adopt_story_generation": _object({"generation_id": string, "output_index": integer,
            "base_story_revision": integer, "shot_id": string, "client_request_id": string},
            ["generation_id", "output_index", "base_story_revision", "shot_id", "client_request_id"]),
        "inspect_silence_candidates": _object({"asset_id": string, "noise_db": number, "min_silence": number,
            "padding_seconds": number, "base_revision": integer, "client_request_id": string}, ["asset_id", "base_revision", "client_request_id"]),
        "get_precut_draft": _object({"revision": integer}),
        "prepare_semantic_review": _object({"asset_id": string, "subtitle_revision": integer,
            "base_revision": integer, "client_request_id": string},
            ["asset_id", "subtitle_revision", "base_revision", "client_request_id"]),
        "observe_semantic_review": _object({"review_id": string}, ["review_id"]),
        "decide_precut_candidates": _object({"base_revision": integer, "decisions": array(_object({"candidate_id": string,
            "decision": {"type": "string", "enum": ["pending", "accept", "reject"]}}, ["candidate_id", "decision"]), 2000),
            "client_request_id": string}, ["base_revision", "decisions", "client_request_id"]),
        "preview_precut_mapping": _object({"revision": integer, "subtitle_revision": integer}, ["revision", "subtitle_revision"]),
        "prepare_precut_plan": _object({"base_revision": integer, "base_plan_revision": integer, "subtitle_revision": integer,
            "replace_existing_plan": {"type": "boolean"}, "confirm_subtitle_review": {"type": "boolean"},
            "reviewed_cues": array(_object({"cue_id": string, "start": number, "end": number, "text": string},
                ["cue_id", "start", "end", "text"]), 2000), "client_request_id": string},
            ["base_revision", "base_plan_revision", "subtitle_revision", "client_request_id"]),
        "start_subtitle_transcription": _object({"asset_id": string, "language": {"type": "string", "enum": ["zh", "en", "auto"]},
            "model_size": {"type": "string", "enum": ["tiny", "base", "small"]}, "allow_model_download": {"type": "boolean"},
            "client_request_id": string}, ["asset_id", "client_request_id"]),
        "observe_subtitle_transcription": _object({"job_id": string}, ["job_id"]),
        "import_subtitle_transcription": _object({"job_id": string, "artifact_index": integer,
            "base_revision": integer, "client_request_id": string}, ["job_id", "base_revision", "client_request_id"]),
        "import_subtitle_text": _object({"asset_id": string, "text": string, "base_revision": integer,
            "client_request_id": string}, ["asset_id", "text", "base_revision", "client_request_id"]),
        "get_subtitle_draft": _object({"revision": integer}),
        "save_subtitle_draft": _object({"asset_id": string, "cues": array(_object({"cue_id": string, "start": number,
            "end": number, "text": string}, ["cue_id", "start", "end", "text"]), 2000),
            "base_revision": integer, "client_request_id": string}, ["asset_id", "cues", "base_revision", "client_request_id"]),
        "export_subtitle": _object({"revision": integer, "format": {"type": "string", "enum": ["srt", "video"]},
            "client_request_id": string}, ["revision", "format", "client_request_id"]),
        "prepare_story_edit_plan": _object({
            "base_story_revision": integer, "base_plan_revision": integer, "client_request_id": string,
            "bindings": array(_object({"shot_id": string, "asset_id": string,
                "source_start_seconds": number, "source_end_seconds": number},
                ["shot_id", "asset_id", "source_start_seconds", "source_end_seconds"]), 60),
            "replace_existing_plan": {"type": "boolean"},
            "options": _object({"width": integer, "height": integer, "fps": integer})},
            ["base_story_revision", "base_plan_revision", "client_request_id"]),
        "prepare_story_draft": _object({"content": story_schema,
            "base_revision": integer, "client_request_id": string, "source_text": string},
            ["content", "base_revision", "client_request_id"]),
        "update_story_draft": _object({"content": story_schema,
            "base_revision": integer, "client_request_id": string, "source_text": string},
            ["content", "base_revision", "client_request_id"]),
        "get_story_draft": _object({"revision": integer}),
        "validate_story_draft": _object({"revision": integer, "content": story_schema}),
        "research_web": _object({"query": string}, ["query"]),
        "inspect_materials": _object({"root": string, "max_depth": integer, "max_files": integer}),
        "inspect_video": _object({"asset_id": string, "frame_times": array(number, 12),
            "max_shots": {"type": "integer", "minimum": 1, "maximum": 12}}, ["asset_id"]),
        "assess_material_quality": _object({"asset_ids": array(string, 4)}),
        "inspect_material_quality": _object({"asset_ids": array(string, 4)}),
        "propose_plan": _object({"mode": {"type": "string", "enum": ["strategy", "shots"]},
            "options": _object({key: ({"type": "boolean"} if key in
                ("golden_three_seconds", "shuffle_shots", "micro_zoom") else integer if key in
                ("width", "height", "fps", "output_count") else number)
                for key in ("golden_three_seconds", "shuffle_shots", "micro_zoom", "width",
                    "height", "fps", "target_duration_seconds", "output_count")}),
            "shots": array(_object({"asset_id": string, "source_start_seconds": number,
                "source_end_seconds": number, "prompt": string}, ["asset_id", "source_start_seconds",
                "source_end_seconds"]), 60), "rationale": string}),
        "apply_plan_patch": _object({"base_plan_revision": integer,
            "options_patch": _object({key: {} for key in ("golden_three_seconds", "shuffle_shots",
                "micro_zoom", "width", "height", "fps", "target_duration_seconds", "output_count")})}),
        "propose_plan_patch": _object({"base_plan_revision": integer,
            "options_patch": _object({key: {} for key in ("golden_three_seconds", "shuffle_shots",
                "micro_zoom", "width", "height", "fps", "target_duration_seconds", "output_count")}),
            "text": string}),
        "edit_shots": _object({"base_plan_revision": integer, "operations": array(_object({
            "op": {"type": "string", "enum": ["replace", "retime", "move"]}, "shot_index": integer,
            "asset_id": string, "source_start_seconds": number, "source_end_seconds": number,
            "to_index": integer}, ["op", "shot_index"]), 60)}, ["base_plan_revision", "operations"]),
        "validate_plan": _object({"plan_revision": integer}),
        "render_preview": _object({"seconds": number, "plan_revision": integer, "explicit": {"type": "boolean"}}),
        "start_render": _object({"plan_revision": integer}),
        "retry_execution": _object({"task_id": string}, ["task_id"]),
        "observe_execution": _object({"task_id": string}),
        "cancel_execution": _object({"task_id": string}),
        "open_result": _object({"task_id": string}),
        "analyze_reference": _object({"reference_asset_id": string}, ["reference_asset_id"]),
        "observe_reference": _object({"analysis_id": string}, ["analysis_id"]),
        "prepare_reference_shot": _object({"analysis_id": string, "shot_id": string, "prompt": string},
            ["analysis_id", "shot_id", "prompt"]),
        "prepare_audio_post": _object({"task_id": string, "preset":
            {"type": "string", "enum": ["original", "voice_clear", "voice_priority"]}}),
        "prepare_hypit_project": _object({"task_id": string}, ["task_id"]),
    }
    call_variants = []
    for name in TOOLS:
        if tool_names is not None and name not in tool_names:
            continue
        argument_schema = dict(args[name])
        argument_schema["properties"] = {**argument_schema.get("properties", {}),
            "_tool": {"type": "string", "enum": [name]}}
        argument_schema["required"] = list(dict.fromkeys(argument_schema.get("required", []) + ["_tool"]))
        argument_schema["additionalProperties"] = False
        call_variants.append(_object({"tool": {"type": "string", "enum": [name]},
            "args": argument_schema}, ["tool", "args"]))
    return _object({"tool_calls": array({"anyOf": call_variants}, 1),
        "reply": string, "options": {"type": "object"},
        "action": {"type": "string", "enum": ["", "preview", "render", "cancel", "observe"]},
        "mode": {"type": "string", "enum": ["", "strategy", "shots"]},
        "wants_plan": {"type": "boolean"}, "preview_seconds": {"type": ["number", "null"]},
        "requires_clarification": array(string, 3),
        "unsupported": array({"type": "string", "enum": ["voice", "bgm", "text", "color", "transition"]}, 5)})


def require_tool(name: str) -> dict[str, Any]:
    spec = TOOLS.get(str(name or ""))
    if spec is None:
        raise ToolError("E_TOOL_UNKNOWN", "未注册的工具：%s（可用工具：%s）"
                        % (name, "、".join(TOOLS)))
    return spec


def validate_args(name: str, args: Any) -> dict[str, Any]:
    """只做形状/必填校验；语义与边界由各工具自己再校验一次（双保险）。"""
    spec = require_tool(name)
    raw = args if isinstance(args, dict) else {}
    allowed = spec["args"]
    for key, rule in allowed.items():
        if rule.get("required") and raw.get(key) in (None, "", []):
            raise ToolError("E_TOOL_ARGS", "工具 %s 缺少必填参数 %s" % (name, key))
    unknown = [k for k in raw if k not in allowed]
    if unknown:
        # 不静默忽略：直接拒绝，避免"用户以为生效了"。
        raise ToolError("E_TOOL_ARGS", "工具 %s 不接受参数：%s" % (name, "、".join(unknown)))
    out: dict[str, Any] = {}
    for key, rule in allowed.items():
        if key in raw:
            out[key] = raw[key]
    return out
