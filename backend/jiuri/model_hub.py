# -*- coding: utf-8 -*-
"""模型配置中心：用户自建服务商 + 显式协议 + 用途分配。

为什么要这一层（老大的原话：协议一定不能限定死，第三方 API 用得更多）：
旧设置页按「对话 / 看图 / 配音 / 出片」四张卡片各填一份地址密钥，服务商只能从固定
下拉里挑，原引擎还会因为「地址不是官方主机」把协议悄悄换成通用腿。中转站转发
Crun 任务式接口时，用户选了 Crun、实际发出去的却是 OpenAI 格式 —— 只能 404。

现在的形状和主流客户端一致：
  · **服务商** = 用户起的 ID + 显示名 + 地址 + **协议（用户显式选）** + 密钥 + 模型目录；
    任意地址配任意已实现的协议，程序不再按主机名改协议。
  · **用途分配** = 对话 / 看图 / 配音 / 文生视频 / 图生视频 / 参考生视频 各用哪个服务商的哪个模型。
  · 保存时把分配**投影**回现有链路（llm / vlm 本地设置、原引擎 tts / video 档案，档案里带
    显式 protocol），出片、配音、分析各条老链路一行不用改就吃到新配置。

边界说清楚：「不限定死」= 任何地址都能配任何**已实现**的协议。出现一种全新的私有接口
格式，仍要在原引擎补一条协议腿再到 PROTOCOLS 登记；第三方中转绝大多数走 OpenAI 兼容，
这一类填好就能用。
"""
from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.request
from urllib.parse import unquote, urlsplit
from typing import Any

from . import models as model_rules

# 用途：界面「用途分配」的行；video_* 三条对应原引擎视频档案的 t2v / i2v / r2v 角色。
USES: list[tuple[str, str]] = [
    ("chat", "对话 / 写文案"),
    ("vision", "看图 / 拆解参考片"),
    ("tts", "配音"),
    ("video_t2v", "文生视频"),
    ("video_i2v", "图生视频"),
    ("video_r2v", "参考生视频"),
    ("image", "生成图片"),
]
USE_IDS = [u for u, _ in USES]
VIDEO_ROLE_OF = {"video_t2v": "t2v", "video_i2v": "i2v", "video_r2v": "r2v"}

# 协议表：id 是界面下拉的值；uses 声明这条协议能承担哪些用途；
# legacy 把它映射到原引擎档案的 (provider, protocol) —— 原引擎按 protocol 选协议腿。
# 新增一条协议：原引擎实现协议腿 → 在这里登记一行（单测会对表原引擎的协议集合）。
PROTOCOLS: list[dict[str, Any]] = [
    {"id": "openai", "label": "OpenAI 兼容",
     "hint": "绝大多数中转站与官方都支持：/chat/completions、/models、/audio/speech",
     "uses": ["chat", "vision", "tts", "image"], "list_models": True,
     "list_header": "Authorization", "list_path": "/models",
     "base_example": "https://api.example.com/v1",
     "legacy": {"tts": ("openai", "openai")}},
    {"id": "crun", "label": "Crun 任务式（CreateTask / TaskInfo）",
     "hint": "Crun 及转发同一套任务接口的中转站：配音与出片",
     "uses": ["tts", "video_t2v", "video_i2v", "video_r2v"], "list_models": False,
     "list_optional": True, "list_header": "x-api-key", "list_path": "/models",
    "base_example": "https://api.crun.ai",
     "legacy": {"tts": ("crun", "crun_tts"), "video": ("crun", "crun")}},
    {"id": "minimax", "label": "MiniMax（t2a_v2 / 视频三段式）",
     "hint": "MiniMax 官方或转发其原生接口的中转站",
     "uses": ["tts", "video_t2v", "video_i2v", "video_r2v"], "list_models": False,
     "list_optional": True, "list_path": "/models",
     "base_example": "https://api.minimax.chat/v1", "key2_label": "GroupId（新版 sk-api- 密钥留空）",
     "legacy": {"tts": ("minimax", "minimax"), "video": ("minimax", "minimax")}},
    {"id": "minimax_v2", "label": "MiniMax 视频 V2（H3 / 多模态）",
     "hint": "MiniMax 官方 V2 接口（/v2/video_generation）：H3 四档，文生 / 首帧图生 / 参考图生；"
             "时长、分辨率、比例按官方枚举在发单前校验",
     "uses": ["video_t2v", "video_i2v", "video_r2v"], "list_models": False,
     "list_optional": True, "list_path": "/models",
     "base_example": "https://api.minimax.cn",
     "legacy": {"video": ("minimax_v2", "minimax_v2")}},
    {"id": "dashscope", "label": "阿里百炼 DashScope（Qwen-TTS / 万相）",
     "hint": "百炼原生接口；百炼的对话模型请另建一个 OpenAI 兼容服务商（compatible-mode/v1）",
     "uses": ["tts", "video_t2v", "video_i2v", "video_r2v"], "list_models": False,
     "list_optional": True, "list_path": "/models",
     "base_example": "https://dashscope.aliyuncs.com",
     "legacy": {"tts": ("bailian", "bailian"), "video": ("dashscope", "dashscope")}},
    {"id": "siliconflow", "label": "硅基流动视频",
     "hint": "硅基流动原生视频接口（/v1/video/submit + /v1/video/status）；首帧图生可用，无参考生；"
             "模型目录可一键拉取视频模型清单（官方 /models 支持 type=video 过滤）",
     "uses": ["video_t2v", "video_i2v"], "list_models": True,
     # 2026-11-08 核对 api-docs.siliconflow.cn/docs/api/models-get：type 收 text/image/audio/video。
     # 只取视频档，免得把几百个对话/向量模型塞进目录；服务端若忽略过滤，下面还会按用途再筛一次。
     "list_models_query": "type=video", "list_path": "/models",
     "base_example": "https://api.siliconflow.cn/v1",
     "legacy": {"video": ("siliconflow", "siliconflow")}},
    {"id": "ali_nls", "label": "阿里云 NLS 智能语音",
     "hint": "AccessToken + AppKey 两条凭据",
     "uses": ["tts"], "list_models": False, "needs_model": False,
     "base_example": "https://nls-gateway-cn-shanghai.aliyuncs.com",
     "key_label": "AccessToken", "key2_label": "AppKey",
     "legacy": {"tts": ("ali", "ali_nls")}},
    {"id": "tc3", "label": "腾讯云 TC3 签名",
     "hint": "SecretId + SecretKey 两条凭据",
     "uses": ["tts"], "list_models": False, "needs_model": False,
     "base_example": "https://tts.tencentcloudapi.com",
     "key_label": "SecretId", "key2_label": "SecretKey",
     "legacy": {"tts": ("tencent", "tc3")}},
    {"id": "sapi", "label": "本机语音（Windows，免密钥）",
     "hint": "零网络应急配音，机械音",
     "uses": ["tts"], "list_models": False, "needs_base": False, "needs_key": False,
     "needs_model": False,
     "base_example": "",
     "legacy": {"tts": ("sapi", "sapi")}},
]
PROTOCOL_BY_ID = {p["id"]: p for p in PROTOCOLS}

# 常见模型名：私有协议没有 /models，给一份可一键加入目录的清单（用户仍可手输任何 ID）。
MODEL_PRESETS: dict[str, list[dict[str, Any]]] = {
    "crun": [
        {"id": "qwen3-tts/speech-synthesis", "kinds": ["tts"]},
        {"id": "bytedance/seedance2-5-t2v", "kinds": ["video_t2v"]},
        {"id": "bytedance/seedance2-5-i2v", "kinds": ["video_i2v"]},
        {"id": "bytedance/seedance2-5-r2v", "kinds": ["video_r2v"]},
        # 2.0 Fast 三档（2026-11-08 逐页核对 schema）：input 字段与本条腿一致
        # （prompt/duration/resolution/aspect_ratio，图生 img_urls、参考生 reference_images），
        # duration 收 4–15 任意整数；分辨率只有 480p/720p，价目上 720p 每秒积分不到 2.5 档的一半。
        {"id": "bytedance/seedance2-0-fast-t2v", "kinds": ["video_t2v"]},
        {"id": "bytedance/seedance2-0-fast-i2v", "kinds": ["video_i2v"]},
        {"id": "bytedance/seedance2-0-fast-r2v", "kinds": ["video_r2v"]},
        # 2.0 mini 三档（2026-11-08 逐页核对 2-0-mini schema）：与 2.0 Fast 同形，
        # 480p/720p、4–15 秒、七档比例；图生 img_urls（首帧 + 可选尾帧），
        # 参考生 reference_images（还可带参考视频/音频，本项目不接这两格）。
        {"id": "bytedance/seedance2-0-mini-t2v", "kinds": ["video_t2v"]},
        {"id": "bytedance/seedance2-0-mini-i2v", "kinds": ["video_i2v"]},
        {"id": "bytedance/seedance2-0-mini-r2v", "kinds": ["video_r2v"]},
        # Seedance 1.5 Pro / 1.0 Lite（2026-11-09 逐页核对）：文生 / 图生各一条腿；
        # 480p / 720p / 1080p、4 / 8 / 12 秒、5000 字；图生 img_urls 收首帧（可另带尾帧，
        # 本项目只送 1 张）。1.0 Lite 的 r2v 页面字段说明与图生相同，语义存疑，不注册参考生。
        {"id": "bytedance/seedance1-5-pro-t2v", "kinds": ["video_t2v"]},
        {"id": "bytedance/seedance1-5-pro-i2v", "kinds": ["video_i2v"]},
        {"id": "bytedance/seedance1-0-lite-t2v", "kinds": ["video_t2v"]},
        {"id": "bytedance/seedance1-0-lite-i2v", "kinds": ["video_i2v"]},
        # Seedance 1.0 Pro / Pro Fast（2026-11-09 逐页核对）：文生 / 图生各一条腿；
        # 480p / 720p / 1080p、4 / 8 / 12 秒、5000 字；图生 img_urls 只送首帧
        # （Pro 可收 2 张首尾帧、Pro Fast 恰好 1 张）。
        {"id": "bytedance/seedance1-0-pro-t2v", "kinds": ["video_t2v"]},
        {"id": "bytedance/seedance1-0-pro-i2v", "kinds": ["video_i2v"]},
        {"id": "bytedance/seedance1-0-pro-fast-t2v", "kinds": ["video_t2v"]},
        {"id": "bytedance/seedance1-0-pro-fast-i2v", "kinds": ["video_i2v"]},
        # Kling o1 三档（2026-11-08 逐页核对 kling/o1 schema）：只 720p/1080p；
        # 文/图生只收 5 / 10 秒；图生没有 aspect_ratio；参考生 3–10 秒，
        # auto 只在带参考视频时合法（本项目只送参考图，表里不收 auto）。
        {"id": "kling/o1-t2v", "kinds": ["video_t2v"]},
        {"id": "kling/o1-i2v", "kinds": ["video_i2v"]},
        {"id": "kling/o1-r2v", "kinds": ["video_r2v"]},
        # Kling v3 Omni（2026-11-08 逐页核对）：文生/参考生字段与本条腿一致；
        # 图生页没有 aspect_ratio，引擎对这条腿改成一格都不发（no_ratio），形状按文档来。
        {"id": "kling/v3-omni-t2v", "kinds": ["video_t2v"]},
        {"id": "kling/v3-omni-i2v", "kinds": ["video_i2v"]},
        {"id": "kling/v3-omni-r2v", "kinds": ["video_r2v"]},
        {"id": "google/veo3-1-t2v", "kinds": ["video_t2v"]},
        {"id": "google/veo3-1-i2v", "kinds": ["video_i2v"]},
        # veo 3.1 fast / lite（2026-11-09 复核 fast-text-to-video 与 lite-image-to-video 两页）：
        # 模型名各自独立，档位与基础档同形（4 / 6 / 8 秒、720p / 1080p / 4k、5000 字）；
        # 文生比例 16:9 / 9:16，图生另有 auto；参考生固定 8 秒、字段 img_urls。
        {"id": "google/veo3-1-fast-t2v", "kinds": ["video_t2v"]},
        {"id": "google/veo3-1-fast-i2v", "kinds": ["video_i2v"]},
        {"id": "google/veo3-1-fast-r2v", "kinds": ["video_r2v"]},
        {"id": "google/veo3-1-lite-t2v", "kinds": ["video_t2v"]},
        {"id": "google/veo3-1-lite-i2v", "kinds": ["video_i2v"]},
        {"id": "google/veo3-1-lite-r2v", "kinds": ["video_r2v"]},
        # Sora 2 / 2 Pro（2026-11-08 逐页核对 sora-2 / sora-2-pro schema）：同一个模型
        # 兼文生与图生（img_urls 可选 1 张）；文档没有 resolution 格；比例只 16:9 / 9:16
        # （默认 16:9）；时长只 4 / 8 / 12 秒；提示词 10000 字。分镜版要 shots 数组，不接。
        {"id": "openai/sora2", "kinds": ["video_t2v", "video_i2v"]},
        {"id": "openai/sora2-pro", "kinds": ["video_t2v", "video_i2v"]},
        # Kling 4.0（2026-11-08 逐页核对 kling/v4-f2v、kling/v4-r2v schema）：
        # f2v 首帧字段是 first_url（图生腿），带帧图时比例被忽略、整格不发；
        # r2v 图片字段是 img_urls；两条腿都是 3–30 秒、720p / 1080p、8000 字。
        # 中间关键帧、尾帧、参考视频与 audio 本项目没有入口，不接。
        {"id": "kling/v4-f2v", "kinds": ["video_i2v"]},
        {"id": "kling/v4-r2v", "kinds": ["video_r2v"]},
        # Grok Imagine（2026-11-08 逐页核对 grok-imagine/t2v、grok-imagine/i2v schema）：
        # 6–30 秒、480p / 720p / 1080p、五档比例、5000 字；图生单图按首帧定比例、
        # 比例整格不发。mode、task_id 续帧与多图参考本项目没有入口，不接。
        {"id": "grok-imagine/t2v", "kinds": ["video_t2v"]},
        {"id": "grok-imagine/i2v", "kinds": ["video_i2v"]},
        # Grok Imagine 1.5 预览（2026-11-09 逐页核对 video-1-5-preview 与 -official）：
        # 两条都是图生，1–15 秒、480p / 720p / 1080p、4096 字；
        # 单图时比例无效（official 页明写非法），发单时整格不发。
        {"id": "grok-imagine-video-1.5-preview", "kinds": ["video_i2v"]},
        {"id": "grok-imagine-video-1.5-preview-official", "kinds": ["video_i2v"]},
        # Gemini Omni 家族（2026-11-09 逐页核对 gemini-omni 与 gemini-omni-flash-1-1）：
        # 4 / 6 / 8 / 10 秒、比例只 16:9 / 9:16、20000 字；基础版 720p / 1080p / 4k，
        # Flash 1.1 多一档 360p。基础版 img_urls 只有参考图语义（没有首帧），只挂文生 /
        # 参考生；Flash 1.1 用 mode=image / reference 区分图生 / 参考生，文生整格不发。
        # 参考视频（video_list / video_urls）本项目没有入口，不接。
        {"id": "google/gemini-omni", "kinds": ["video_t2v", "video_r2v"]},
        {"id": "google/gemini-omni-flash-1-1",
         "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        # Vidu Q4 Preview（2026-11-09 逐页核对 q4-preview/image-to-video 与
        # reference-to-video）：3–16 秒任意整数、540p / 720p / 1080p / 2k / 4k、
        # 20000 字；图生只有首帧 img_urls、文档没有 aspect_ratio；参考生参考图
        # reference_images、比例五档。参考音频与 audio 开关本项目没有入口，不接。
        {"id": "vidu/q4-preview-i2v", "kinds": ["video_i2v"]},
        {"id": "vidu/q4-preview-r2v", "kinds": ["video_r2v"]},
        # PixVerse v6-max（2026-11-09 逐页核对 text-to-video 与 image-to-video）：
        # 360p / 540p / 720p / 1080p、1–15 秒任意整数；文生比例八档、提示词 5000 字，
        # 图生恰好 1 张首帧、提示词 2048 字、文档没有 aspect_ratio（整格不发）；
        # generate_audio / generate_multi_clip 本项目没有入口，走厂商默认 false。
        {"id": "pixverse/v6-max-t2v", "kinds": ["video_t2v"]},
        {"id": "pixverse/v6-max-i2v", "kinds": ["video_i2v"]},
        # Agnes Video 2.5（2026-11-09 逐页核对 text / image / reference-to-video）：
        # 720P / 1080P / 2K（枚举大写）、4–12 秒任意整数、5000 字；文生与参考生
        # 比例六档，图生比例只有 auto；图生 img_urls 收 1–2 张首尾帧（只送首帧 1 张）；
        # 参考生 reference_images 1–8 张（送 1 张），参考视频 / 音频没有入口，不接。
        {"id": "agnes/video-2-5-t2v", "kinds": ["video_t2v"]},
        {"id": "agnes/video-2-5-i2v", "kinds": ["video_i2v"]},
        {"id": "agnes/video-2-5-r2v", "kinds": ["video_r2v"]},
        # PixVerse v6 文生 / 图生 / 参考生与万相 3.0 Prime 文生 / 图生 / 参考生
        # （2026-11-09 逐页核对）：v6 为 360p–1080p、1–15 秒、5000 字，图生整格不发比例；
        # 万相 3.0 Prime 为 480P–1080P、2–30 秒、20000 字，图生 / 参考生比例含 auto。
        {"id": "pixverse/v6-t2v", "kinds": ["video_t2v"]},
        {"id": "pixverse/v6-i2v", "kinds": ["video_i2v"]},
        {"id": "pixverse/v6-r2v", "kinds": ["video_r2v"]},
        {"id": "wan/3-0-prime-t2v", "kinds": ["video_t2v"]},
        {"id": "wan/3-0-prime-i2v", "kinds": ["video_i2v"]},
        {"id": "wan/3-0-prime-r2v", "kinds": ["video_r2v"]},
    ],
    "minimax": [
        # T2A v2 支持的模型清单与示例见 platform.minimax.io/docs/api-reference/speech-t2a-http（2026-11-08 复核：
        # model 枚举含 2.8/2.6/02/01 的 hd 与 turbo 两档，无停用标注）
        {"id": "speech-2.8-hd", "kinds": ["tts"]},
        {"id": "speech-2.8-turbo", "kinds": ["tts"]},
        {"id": "speech-02-hd", "kinds": ["tts"]},
        # 视频：V1 接口的 model 枚举（2026-11-08 逐页核对 video-generation-t2v / -i2v）：
        # Hailuo-2.3 / -Fast / 02、T2V·I2V 的 Director 与 01 档。H3 不在 V1 枚举里 ——
        # 它走 V2（/v2/video_generation），所以只列在 minimax_v2 的清单里。
        {"id": "MiniMax-Hailuo-2.3", "kinds": ["video_t2v", "video_i2v"]},
        # I2V 文档的 model 枚举里单独有 -Fast 档（2026-11-08 核对），只承担图生视频
        {"id": "MiniMax-Hailuo-2.3-Fast", "kinds": ["video_i2v"]},
        {"id": "MiniMax-Hailuo-02", "kinds": ["video_t2v", "video_i2v"]},
        {"id": "T2V-01-Director", "kinds": ["video_t2v"]},
        {"id": "I2V-01-Director", "kinds": ["video_i2v"]},
        {"id": "S2V-01", "kinds": ["video_r2v"]},
    ],
    "minimax_v2": [
        # V2 的 model 枚举（2026-11-08 核对 video-generation-v2-create）：四档 H3，
        # 都吃文本 / 首帧 / 参考图；2K 只给 MiniMax-H3，H3-Max 的时长下限是 5 秒。
        {"id": "MiniMax-H3", "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        {"id": "MiniMax-H3-Highspeed", "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        {"id": "MiniMax-H3-Lite", "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        {"id": "MiniMax-H3-Max", "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
    ],
    "dashscope": [
        {"id": "qwen3-tts-flash", "kinds": ["tts"]},
        # 万相 3.0 全能参考（2026-11-08 核对 wan3-video-generation-api-reference）：
        # 一个模型同时吃文 / 首帧图 / 参考图，2–30 秒、比例七档含 adaptive、提示词 2 万字符；
        # 引擎按模型名切换 media 形状（与 2.7 同形），参考视频 / 音频 / 文件本版不接。
        {"id": "wan3.0-video", "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        {"id": "wan3.0-video-prime", "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        # 百炼托管的 MiniMax H3（2026-11-08 核对 minimax-video-generation-api-reference）：
        # 参数只有 resolution / ratio / duration / watermark，768P·2K、4–15 秒、7000 字；
        # 官方图片只收公网 http(s)：填公网图地址即可图生 / 参考生，本地图发单前拦下。
        {"id": "MiniMax/MiniMax-H3", "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        # 百炼托管的 Vidu 文生三档（2026-10-27 核对 vidu-text-to-video-api-reference）：
        # 没有 ratio 格，比例写进 size 像素表；540P / 720P / 1080P，q3 两档 1–16 秒、
        # q2 1–10 秒，提示词 5000 字符。
        {"id": "vidu/viduq3-pro_text2video", "kinds": ["video_t2v"]},
        {"id": "vidu/viduq3-turbo_text2video", "kinds": ["video_t2v"]},
        {"id": "vidu/viduq2_text2video", "kinds": ["video_t2v"]},
        # 百炼托管的 Vidu 图生六档（2026-10-27 核对 vidu-image-to-video-api-reference）：
        # media=[{type:"image",url}]，URL 必须公网可访问；fast 两档只有 720P / 1080P，
        # q3 1–16 秒、q2 1–10 秒；输出比例跟首帧，参数只有 duration / resolution / watermark。
        {"id": "vidu/viduq3-pro-fast_img2video", "kinds": ["video_i2v"]},
        {"id": "vidu/viduq3-pro_img2video", "kinds": ["video_i2v"]},
        {"id": "vidu/viduq3-turbo_img2video", "kinds": ["video_i2v"]},
        {"id": "vidu/viduq2-pro-fast_img2video", "kinds": ["video_i2v"]},
        {"id": "vidu/viduq2-pro_img2video", "kinds": ["video_i2v"]},
        {"id": "vidu/viduq2-turbo_img2video", "kinds": ["video_i2v"]},
        # 百炼托管的 Vidu 参考生七档（2026-10-27 核对 vidu-reference-to-video-api-reference）：
        # media=[{type:"image",url}]（本入口送 1 张，官方收 1–7 张）；比例写 size 像素表；
        # q3-ad 3–15 秒、q3-drama 2–15 秒（默认 1080P、只 16:9 / 9:16）、其余 1–16 / 1–10 秒。
        {"id": "vidu/viduq3-ad_reference2video", "kinds": ["video_r2v"]},
        {"id": "vidu/viduq3-drama_reference2video", "kinds": ["video_r2v"]},
        {"id": "vidu/viduq3-mix_reference2video", "kinds": ["video_r2v"]},
        {"id": "vidu/viduq3_reference2video", "kinds": ["video_r2v"]},
        {"id": "vidu/viduq3-turbo_reference2video", "kinds": ["video_r2v"]},
        {"id": "vidu/viduq2-pro_reference2video", "kinds": ["video_r2v"]},
        {"id": "vidu/viduq2_reference2video", "kinds": ["video_r2v"]},
        # 百炼托管的 PixVerse / 爱诗（2026-11-08 核对 t2v / i2v / r2v 三页）：
        # 文生与非 omni 参考生只收 size 像素表（c1/v6 八档比例、v5.6 五档）；
        # omni 参考生收 resolution + aspect_ratio（九档含 auto）；图生只收 resolution；
        # 图片只收公网 URL，本地图发单前拦下；c1/v6 1–15 秒，v5.6 只有 5 / 8 / 10（1080P 去 10）。
        {"id": "pixverse/pixverse-c1-t2v", "kinds": ["video_t2v"]},
        {"id": "pixverse/pixverse-v6-t2v", "kinds": ["video_t2v"]},
        {"id": "pixverse/pixverse-v5.6-t2v", "kinds": ["video_t2v"]},
        {"id": "pixverse/pixverse-c1-it2v", "kinds": ["video_i2v"]},
        {"id": "pixverse/pixverse-v6-it2v", "kinds": ["video_i2v"]},
        {"id": "pixverse/pixverse-v5.6-it2v", "kinds": ["video_i2v"]},
        {"id": "pixverse/pixverse-v6-r2v-omni", "kinds": ["video_r2v"]},
        {"id": "pixverse/pixverse-c1-r2v", "kinds": ["video_r2v"]},
        {"id": "pixverse/pixverse-v6-r2v", "kinds": ["video_r2v"]},
        {"id": "pixverse/pixverse-v5.6-r2v", "kinds": ["video_r2v"]},
        # 阿里云百炼的可灵 Kling v3 三档（2026-11-08 核对 kling-video-generation-api-reference）：
        # 同名模型走异步视频接口，参数用 mode（720P→std / 1080P→pro / 4K→4k）与 aspect_ratio
        # 三档，引擎按 kling/kling- 前缀切换形状；turbo 只到 1080P、没有参考生，omni 才有。
        {"id": "kling/kling-v3-turbo-video-generation", "kinds": ["video_t2v", "video_i2v"]},
        {"id": "kling/kling-v3-video-generation", "kinds": ["video_t2v", "video_i2v"]},
        {"id": "kling/kling-v3-omni-video-generation",
         "kinds": ["video_t2v", "video_i2v", "video_r2v"]},
        # HappyHorse 三档（2026-11-08 核对 t2v / i2v / r2v 三页）：图生与参考生走
        # input.media 数组（first_frame / reference_image），引擎按模型名前缀切换形状；
        # 参数表里没有 prompt_extend；比例九档、3–15 秒、480P/720P/1080P。
        # 1.0 全系同形状，不占预设位，手动填模型名也能用。
        {"id": "happyhorse-1.1-t2v", "kinds": ["video_t2v"]},
        {"id": "happyhorse-1.1-i2v", "kinds": ["video_i2v"]},
        {"id": "happyhorse-1.1-r2v", "kinds": ["video_r2v"]},
        # 万相 2.7 文生用 resolution + ratio；2.6 / 2.5 文生页只收 size 像素
        # （2026-10-27 核对 legacy-wan-text-to-video-api-reference），引擎按型号换形状：
        # 2.6 两档 2–15 秒，2.5 三档只收 5 / 10 秒（480P 只有 16:9 / 9:16 / 1:1），提示词 1500 字。
        {"id": "wan2.7-t2v", "kinds": ["video_t2v"]},
        {"id": "wan2.6-t2v", "kinds": ["video_t2v"]},
        {"id": "wan2.5-t2v-preview", "kinds": ["video_t2v"]},
        # wan2.7 图生 / 参考生（2026-11-08 核对）：input.media 数组，引擎按型号切换形状；
        # 参考生比例用 parameters.ratio 五档。wan3.0 的 media 还收参考视频 / 音色，本版不接。
        {"id": "wan2.7-i2v", "kinds": ["video_i2v"]},
        {"id": "wan2.7-r2v", "kinds": ["video_r2v"]},
        {"id": "wan2.6-i2v-flash", "kinds": ["video_i2v"]},
        # 同页在册的清晰版（2026-11-08 核对）：参数表与 flash 同格，引擎发的 img_url 形状一致
        {"id": "wan2.6-i2v", "kinds": ["video_i2v"]},
        {"id": "wan2.6-r2v", "kinds": ["video_r2v"]},
        {"id": "wan2.6-r2v-flash", "kinds": ["video_r2v"]},
    ],
    "siliconflow": [
        # 官方视频页现役档（2026-11-08 核对 api-docs.siliconflow.cn）：文生 + 首帧/尾帧图生。
        # 引擎只发首帧，所以这里只列文/图两种；没有参考图角色，不存在 video_r2v。
        {"id": "MiniMaxAI/MiniMax-H3", "kinds": ["video_t2v", "video_i2v"]},
        # Wan2.2 全系官方标注 2026-11-10 下线（2026-11-03 公告点名文生与图生两支）；
        # 保留在清单里只为已建档案能照见自己的模型名。
        {"id": "Wan-AI/Wan2.2-T2V-A14B", "kinds": ["video_t2v"],
         "deprecated": {"until": "2026-11-10", "note": "官方下线；改用 MiniMaxAI/MiniMax-H3"}},
        {"id": "Wan-AI/Wan2.2-I2V-A14B", "kinds": ["video_i2v"],
         "deprecated": {"until": "2026-11-10", "note": "官方下线；改用 MiniMaxAI/MiniMax-H3"}},
    ],
    "openai": [
        # 官方停用日期见 developers.openai.com/api/docs/deprecations（2026-11-07 核对）：
        # gpt-4o 系列 2027-01-14、/audio/speech 全部模型 2027-01-06。中转站可能不受影响，所以只标注、不自动改档案。
        # 现役替代：gpt-6-luna 模型页明确 Chat Completions=Supported、输入 text+image（2026-11-08 核对）。
        {"id": "gpt-6-luna", "kinds": ["chat", "vision"]},
        # 6.1 两档同为现役（2026-11-08 核对模型页）：Chat Completions=Supported，输入文本+图片
        {"id": "gpt-6.1-terra", "kinds": ["chat", "vision"]},
        {"id": "gpt-6.1-sol", "kinds": ["chat", "vision"]},
        {"id": "gpt-4o", "kinds": ["chat", "vision"],
         "deprecated": {"until": "2027-01-14", "note": "官方建议换成 gpt-6-luna（上面的预设已加）"}},
        {"id": "tts-1", "kinds": ["tts"],
         "deprecated": {"until": "2027-01-06", "note": "官方 /audio/speech 同时停用；官方替代 gpt-realtime-2.1-mini 走 Realtime 接口、不是同名替换；可改用阿里 NLS、MiniMax、Crun 或本机语音"}},
    ],
}

ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")


def protocol_supports(protocol: str, use: str) -> bool:
    spec = PROTOCOL_BY_ID.get(protocol) or {}
    return use in (spec.get("uses") or [])


def model_protocol(provider: dict, model_id: str = "") -> str:
    """模型协议优先；旧档案没有这个字段时沿用服务商默认协议。"""
    for model in provider.get("models") or []:
        if str(model.get("id") or "") == str(model_id or ""):
            return str(model.get("protocol") or provider.get("protocol") or "")
    return str(provider.get("protocol") or "")


def model_kinds(provider: dict, model_id: str = "") -> list[str]:
    for model in provider.get("models") or []:
        if str(model.get("id") or "") == str(model_id or ""):
            return list(model.get("kinds") or [])
    return []


def model_supports(provider: dict, model_id: str, use: str) -> bool:
    """用途由模型自己的协议和用途标签决定。"""
    protocol = model_protocol(provider, model_id)
    if not protocol_supports(protocol, use):
        return False
    for model in provider.get("models") or []:
        if str(model.get("id") or "") == str(model_id or ""):
            return use in (model.get("kinds") or [])
    return True


def protocol_needs_model(protocol: str) -> bool:
    """按音色合成、没有模型名的协议（阿里 NLS / 腾讯 TC3 / 本机语音）返回 False。"""
    return bool((PROTOCOL_BY_ID.get(protocol) or {}).get("needs_model", True))


def guess_kinds(model_id: str, protocol: str, *, for_listing: bool = False) -> list[str]:
    """按模型名猜用途（只当默认值，界面上用户可改）。只返回该协议能承担的用途。"""
    m = str(model_id or "").lower()
    allowed = (PROTOCOL_BY_ID.get(protocol) or {}).get("uses") or []
    out: list[str] = []
    is_tts = bool(re.search(r"(?<![a-z])(tts|speech|voice|cosyvoice|sovits)(?![a-z])", m)) and \
        not re.search(r"audio[-_]?preview|realtime|transcrib|whisper|asr", m)
    # 图像生成（2026 聚合站常见）：走 images 接口，不是 /chat/completions。
    # `qwen-image` / `doubao-seedream` 带着家族名，下面不拦就会被标成 chat/vision，
    # 用户照着点一下就 404。只认厂商强特征词 + `t2i`，宁可漏报不误报。
    is_image = bool(re.search(
        r"(?<![a-z])(?:dall-e|gpt-image|seedream|qwen-image|nano[-_]?banana|imagen|flux|ideogram"
        r"|recraft|kolors|hidream|stable[-_ ]?diffusion|sdxl|midjourney|wanx)"
        r"(?![a-z])|(?<![a-z0-9])t2i(?![a-z0-9])|(?<![a-z])gemini-[a-z0-9.\-]*image(?![a-z])", m))
    # `wan\d?` 原来没有词边界，`wanx2.1-t2i`（万相图片）会被当成视频；
    # 出片这边补齐 2026 的 ltx / cogvideo / 混元视频 / pika / luma。
    is_video = bool(re.search(
        r"(?<![a-z])(seedance|kling|hailuo|pixverse|vidu|runway|sora|wan\d?(?![a-z])|veo"
        r"|pika(?:labs)?|luma|ltx[-_]?video|cogvideo[a-z0-9.\-]*|hunyuan[-_]?video"
        # MiniMax 的 H 系是视频档（H3 现役）。只认 h+数字，M2.7 等对话档不会被误判。
        r"|minimax[-_ ]?h\d)", m)) or \
        bool(re.search(r"(?<![a-z0-9])(t2v|i2v|r2v)(?![a-z0-9])", m)) or "director" in m or m.startswith("s2v")
    non_chat = bool(re.search(r"embed|rerank|moderation|transcrib|whisper", m))
    if is_tts:
        out.append("tts")
    elif is_video:
        if re.search(r"i2v", m):
            out.append("video_i2v")
        elif re.search(r"r2v|s2v", m):
            out.append("video_r2v")
        elif re.search(r"t2v", m):
            out.append("video_t2v")
        else:
            out += ["video_t2v", "video_i2v"]
    elif is_image:
        out.append("image")
    elif not non_chat:
        out.append("chat")
        if re.search(r"(?<![a-z])(gpt-4o|gpt-[5-9]|claude|gemini|vl|vision|omni|glm-?4v|doubao-seed|qwen.*vl)", m):
            out.append("vision")
    return out if for_listing else [k for k in out if k in allowed]


# ---------------------------------------------------------------- 存取与迁移

def _empty_assignment() -> dict:
    return {"provider": "", "model": ""}


def _hub_from_legacy_settings(settings) -> dict:
    """首次打开：把旧四张卡片的配置折成服务商 + 用途分配。只在内存里算，保存时才落盘。

    旧配置里对话模型的密钥可能只存在原引擎档案里（本地 llm.api_key 为空）：这种服务商
    标 `key_in_engine`，投影时用 `***` 让原引擎保留已存密钥，不会把密钥洗掉。
    """
    providers: list[dict] = []
    assignments = {u: _empty_assignment() for u in USE_IDS}

    def add(pid, name, base, protocol, key="", key2="", key_in_engine=False):
        base = model_rules.normalize_base_url(base)
        for p in providers:   # 同地址同协议同密钥 = 同一家，合并
            if (p["protocol"] == protocol and p["base_url"] == base and key
                    and p["api_key"] == key and p["api_key2"] == key2
                    and not key_in_engine and not p.get("key_in_engine")):
                return p
        used = {p["id"] for p in providers}
        n, i = pid, 2
        while n in used:
            n, i = "%s-%d" % (pid, i), i + 1
        p = {"id": n, "name": name, "base_url": base, "protocol": protocol,
             "api_key": key, "api_key2": key2, "models": [], "key_in_engine": key_in_engine,
             # 两条凭据各自可能只在引擎里（主钥本地、GroupId 引擎是常见组合），哨兵须独立。
             "key2_in_engine": bool(not key2 and PROTOCOL_BY_ID[protocol].get("key2_label"))}
        providers.append(p)
        return p

    def add_model(p, model, use):
        model = str(model or "").strip()
        if not model:
            # 阿里 NLS / 腾讯 TC3 / 本机语音按音色合成，本来就没有模型名：照样认领这个用途，
            # 否则老用户一升级配音分配就丢了（打包前排查实测）。
            if not protocol_needs_model(p["protocol"]):
                assignments[use] = {"provider": p["id"], "model": ""}
            return
        hit = next((m for m in p["models"] if m["id"] == model), None)
        if hit is None:
            hit = {"id": model, "kinds": [], "protocol": p["protocol"]}
            p["models"].append(hit)
        hit.setdefault("protocol", p["protocol"])
        if use not in hit["kinds"]:
            hit["kinds"].append(use)
        assignments[use] = {"provider": p["id"], "model": model}

    llm = settings.get("llm") or {}
    if str(llm.get("base_url") or "").strip():
        p = add("chat", "对话模型", llm.get("base_url"), "openai",
                str(llm.get("api_key") or "").strip(), key_in_engine=not str(llm.get("api_key") or "").strip())
        add_model(p, llm.get("model"), "chat")
    vlm = settings.get("vlm") or {}
    if str(vlm.get("base_url") or "").strip():
        p = add("vision", "看图模型", vlm.get("base_url"), "openai", str(vlm.get("api_key") or "").strip())
        add_model(p, vlm.get("model"), "vision")
    tts = settings.get("tts") or {}
    tts_proto = {"openai": "openai", "crun": "crun", "minimax": "minimax", "bailian": "dashscope",
                 "ali": "ali_nls", "tencent": "tc3", "sapi": "sapi"}.get(str(tts.get("provider") or ""), "")
    if tts_proto and (str(tts.get("base_url") or "").strip() or tts_proto == "sapi"
                      or str(tts.get("api_key") or "").strip()):
        p = add("tts", "配音", tts.get("base_url") or "", tts_proto,
                str(tts.get("api_key") or "").strip(), str(tts.get("api_key2") or "").strip(),
                key_in_engine=not str(tts.get("api_key") or "").strip())
        add_model(p, tts.get("model") or "", "tts")
        assignments["tts"]["voice"] = str(tts.get("voice") or "")
    video = settings.get("video") or {}
    v_proto = str(video.get("provider") or "")
    if v_proto in ("crun", "minimax", "minimax_v2", "dashscope", "siliconflow") and (
            str(video.get("base_url") or "").strip() or str(video.get("api_key") or "").strip()):
        p = add("video", "出片", video.get("base_url") or "", v_proto,
                str(video.get("api_key") or "").strip(),
                key_in_engine=not str(video.get("api_key") or "").strip())
        for use, role in VIDEO_ROLE_OF.items():
            add_model(p, video.get(role + "_model") or video.get("model"), use)
    image_cfg = settings.get("image") or {}
    image_base = str(image_cfg.get("base_url") or image_cfg.get("effective_base_url") or "").strip()
    image_model = str(image_cfg.get("model") or "").strip()
    image_key = str(image_cfg.get("api_key") or "").strip()
    if image_base and image_model:
        p = add("image", "生图", image_base, "openai", image_key,
                key_in_engine=not image_key)
        p["key_source_profile"] = str(image_cfg.get("name") or "") if not image_key else ""
        add_model(p, image_model, "image")
    return {"providers": providers, "assignments": assignments, "migrated": True}


def load(settings, legacy_image: dict | None = None) -> dict:
    hub = settings.get("model_hub")
    if isinstance(hub, dict) and isinstance(hub.get("providers"), list):
        out = copy.deepcopy(hub)
        out.setdefault("assignments", {})
        for provider in out.get("providers") or []:
            for model in provider.get("models") or []:
                if isinstance(model, dict):
                    model.setdefault("protocol", provider.get("protocol") or "openai")
        has_image = "image" in out["assignments"]
        for u in USE_IDS:
            out["assignments"].setdefault(u, _empty_assignment())
    else:
        out = _hub_from_legacy_settings(settings)
        has_image = bool((out["assignments"].get("image") or {}).get("provider"))
    legacy_base = (legacy_image or {}).get("effective_base_url") or (legacy_image or {}).get("base_url")
    if not has_image and legacy_image and legacy_base and legacy_image.get("image_model"):
        used = {p["id"] for p in out["providers"]}
        pid, number = "image", 2
        while pid in used:
            pid, number = "image-%d" % number, number + 1
        out["providers"].append({
            "id": pid, "name": "生图", "base_url": legacy_base, "protocol": "openai",
            "api_key": "", "api_key2": "", "key_in_engine": bool(legacy_image.get("has_key")),
            "key_source_profile": legacy_image.get("name") or "",
            "models": [{"id": legacy_image["image_model"], "kinds": ["image"], "protocol": "openai"}],
        })
        out["assignments"]["image"] = {"provider": pid, "model": legacy_image["image_model"]}
    return out


def _mask(value: str) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return text[:4] + "*" * (len(text) - 8) + text[-4:]


def public(hub: dict) -> dict:
    """给界面的形状：密钥只回「配了没配 + 掩码」，明文绝不出后端。"""
    providers = []
    for p in hub.get("providers") or []:
        key, key2 = str(p.get("api_key") or ""), str(p.get("api_key2") or "")
        providers.append({
            "id": p.get("id"), "name": p.get("name") or p.get("id"),
            "base_url": p.get("base_url") or "", "protocol": p.get("protocol"),
            "list_models": bool(p.get("list_models", PROTOCOL_BY_ID.get(p.get("protocol") or "", {}).get("list_models"))),
            "list_protocol": p.get("list_protocol") or p.get("protocol"),
            "api_key_set": bool(key) or bool(p.get("key_in_engine")),
            "api_key_masked": _mask(key) if key else ("已保存在引擎里" if p.get("key_in_engine") else ""),
            "api_key2_set": bool(key2) or bool(p.get("key2_in_engine")),
            "api_key2_masked": _mask(key2) if key2 else ("已保存在引擎里" if p.get("key2_in_engine") else ""),
            "models": [{**copy.deepcopy(model),
                        "protocol": str(model.get("protocol") or p.get("protocol") or "")}
                       for model in p.get("models") or []],
        })
    return {
        "providers": providers,
        "assignments": copy.deepcopy(hub.get("assignments") or {}),
        "uses": [{"id": u, "label": l} for u, l in USES],
        "protocols": [{k: v for k, v in p.items() if k != "legacy"} for p in PROTOCOLS],
        "presets": copy.deepcopy(MODEL_PRESETS),
        "migrated": bool(hub.get("migrated")),
    }


class HubError(ValueError):
    pass


def _base_url(value: Any, *, required: bool = True) -> str:
    raw = str(value or "").strip()
    if any(character.isspace() or ord(character) < 32 for character in raw) or "\\" in raw:
        raise HubError("API 地址包含空白或非法字符")
    base = model_rules.normalize_base_url(raw)
    if not base:
        if required:
            raise HubError("要填 API 地址")
        return ""
    try:
        parsed = urlsplit(base)
        port = parsed.port
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError
        if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
            raise ValueError
        if port == 0:
            raise ValueError
    except ValueError:
        raise HubError("API 地址须为有效的 http:// 或 https:// 基础地址，不含凭据、查询或片段") from None
    path = unquote(parsed.path).rstrip("/").lower()
    if re.search(r"/(?:createtask|taskinfo|chat/completions|audio/speech|images/generations|"
                 r"images/edits|models|t2a_v2|video_generation|video/(?:submit|status))$", path):
        raise HubError("API 地址是操作接口，请填写保留转发前缀的基础地址")
    return base


def _list_spec(protocol: str, enabled: bool) -> dict:
    spec = PROTOCOL_BY_ID.get(protocol)
    if spec is None:
        raise HubError("模型列表协议不认识")
    if enabled and not (spec.get("list_models") or spec.get("list_optional")):
        raise HubError("所选协议没有实现模型列表接口")
    return spec


def merge(current: dict, incoming: dict) -> dict:
    """界面回传 → 新的 hub。密钥空 = 保留旧值（按服务商 id 认），clear_* = 清掉。"""
    if not isinstance(incoming, dict):
        raise HubError("配置必须是 JSON 对象")
    if "providers" in incoming and not isinstance(incoming["providers"], list):
        raise HubError("服务商列表必须是数组")
    if "assignments" in incoming and not isinstance(incoming["assignments"], dict):
        raise HubError("用途分配必须是对象")
    old = {p.get("id"): p for p in current.get("providers") or []}
    providers: list[dict] = []
    seen: set[str] = set()
    source_ids: set[str] = set()
    for raw in incoming.get("providers") or []:
        if not isinstance(raw, dict):
            raise HubError("服务商条目必须是对象")
        for field in ("list_models", "clear_api_key", "clear_api_key2"):
            if field in raw and type(raw[field]) is not bool:
                raise HubError("%s 必须为布尔值" % field)
        if "models" in raw and not isinstance(raw["models"], list):
            raise HubError("模型目录必须是数组")
        pid = str(raw.get("id") or "").strip()
        if not ID_RE.match(pid):
            raise HubError("服务商 ID「%s」不合法：小写字母开头，只能用小写字母、数字、连字符，最长 40 位" % pid)
        if pid in seen:
            raise HubError("服务商 ID 重复：%s" % pid)
        seen.add(pid)
        protocol = str(raw.get("protocol") or "").strip()
        spec = PROTOCOL_BY_ID.get(protocol)
        if spec is None:
            raise HubError("服务商「%s」的协议「%s」不认识（可选：%s）"
                           % (pid, protocol, "、".join(PROTOCOL_BY_ID)))
        base = _base_url(raw.get("base_url"), required=spec.get("needs_base", True))
        source_id = str(raw.get("original_id") or pid).strip()
        if source_id in source_ids:
            raise HubError("同一服务商不能复制成多个 ID")
        source_ids.add(source_id)
        prev = old.get(source_id) or {}
        list_protocol = str(raw.get("list_protocol") or prev.get("list_protocol") or protocol).strip()
        list_models = raw.get("list_models", prev.get("list_models",
                              bool(PROTOCOL_BY_ID.get(list_protocol, {}).get("list_models"))))
        _list_spec(list_protocol, list_models)
        # 协议可以按模型分配；同一地址改默认协议不应丢掉这把密钥。
        same_endpoint = base.rstrip("/") == str(prev.get("base_url") or "").rstrip("/")
        if prev and not same_endpoint:
            prev = {}
        key = str(raw.get("api_key") or "").strip()
        key2 = str(raw.get("api_key2") or "").strip()
        key_in_engine = bool(prev.get("key_in_engine"))
        key2_in_engine = bool(prev.get("key2_in_engine", key_in_engine and spec.get("key2_label")))
        if key:
            key_in_engine = False
        elif raw.get("clear_api_key"):
            key, key_in_engine = "", False
        elif not key:
            key = str(prev.get("api_key") or "")
        if key2:
            key2_in_engine = False
        elif raw.get("clear_api_key2"):
            key2, key2_in_engine = "", False
        elif not key2:
            key2 = str(prev.get("api_key2") or "")
        models: list[dict] = []
        mseen: set[str] = set()
        for m in raw.get("models") or []:
            mid = str((m or {}).get("id") if isinstance(m, dict) else m or "").strip()
            if not mid:
                continue
            if mid in mseen:
                raise HubError("模型 ID 重复：%s" % mid)
            mseen.add(mid)
            kinds = m.get("kinds", []) if isinstance(m, dict) else []
            if not isinstance(kinds, list) or any(not isinstance(kind, str) or kind not in USE_IDS for kind in kinds):
                raise HubError("模型用途必须是已支持用途的数组")
            kinds = list(dict.fromkeys(kinds))
            mprotocol = str(((m or {}).get("protocol") if isinstance(m, dict) else "") or protocol).strip()
            if mprotocol not in PROTOCOL_BY_ID:
                raise HubError("模型「%s」的协议「%s」不认识" % (mid, mprotocol))
            invalid = [k for k in kinds if not protocol_supports(mprotocol, k)]
            if invalid:
                raise HubError("模型「%s」标为「%s」，但协议「%s」不支持这些用途"
                               % (mid, "、".join(dict(USES)[k] for k in invalid),
                                  PROTOCOL_BY_ID[mprotocol]["label"]))
            if PROTOCOL_BY_ID[mprotocol].get("needs_base", True) and not base:
                raise HubError("模型「%s」要填 API 地址" % mid)
            models.append({"id": mid, "kinds": kinds, "protocol": mprotocol})
        providers.append({"id": pid, "name": str(raw.get("name") or "").strip() or pid,
                          "base_url": base, "protocol": protocol,
                          "api_key": key, "api_key2": key2, "models": models,
                          "list_models": list_models, "list_protocol": list_protocol,
                          "key_in_engine": key_in_engine, "key2_in_engine": key2_in_engine,
                          "key_source_profile": str(prev.get("key_source_profile") or "") if key_in_engine else ""})

    by_id = {p["id"]: p for p in providers}
    assignments: dict[str, dict] = {}
    raw_assign = incoming.get("assignments") if isinstance(incoming.get("assignments"), dict) else {}
    for use in USE_IDS:
        a = raw_assign.get(use) if isinstance(raw_assign.get(use), dict) else {}
        pid = str(a.get("provider") or "").strip()
        model = str(a.get("model") or "").strip()
        if not pid:
            model = ""
        out = {"provider": pid, "model": model}
        if use == "tts":
            out["voice"] = str(a.get("voice") or "").strip()
        if pid:
            p = by_id.get(pid)
            if p is None:
                raise HubError("「%s」指向的服务商「%s」不存在" % (dict(USES)[use], pid))
            protocol = model_protocol(p, model)
            if not model_supports(p, model, use):
                raise HubError("「%s」不能用服务商「%s」：它的协议「%s」不支持这个用途"
                               % (dict(USES)[use], p["name"], PROTOCOL_BY_ID[protocol]["label"]))
            if not model and protocol_needs_model(protocol):
                raise HubError("「%s」选了服务商「%s」，还要选一个模型" % (dict(USES)[use], p["name"]))
            if PROTOCOL_BY_ID[protocol].get("needs_base", True) and not p["base_url"]:
                raise HubError("「%s」要填 API 地址" % dict(USES)[use])
        assignments[use] = out
    return {"providers": providers, "assignments": assignments}


# ---------------------------------------------------------------- 投影到现有链路

def _secret(p: dict, field: str = "api_key") -> str:
    """投影给原引擎的密钥：本地有明文就给明文；只存在引擎里就给 *** 让它保留旧值。"""
    value = str(p.get(field) or "")
    if value:
        return value
    in_engine = p.get("key_in_engine") if field == "api_key" else p.get(
        "key2_in_engine", p.get("key_in_engine") and PROTOCOL_BY_ID[p["protocol"]].get("key2_label"))
    return "***" if in_engine else ""


def projection(hub: dict) -> dict:
    """算出要写到哪里：本地 llm/vlm/tts/video 四段 + 原引擎 tts/video 档案请求体。纯函数。"""
    by_id = {p["id"]: p for p in hub.get("providers") or []}
    a = hub.get("assignments") or {}
    out: dict[str, Any] = {"local": {}, "legacy_chat": None, "legacy_image": None,
                           "legacy_tts": None, "legacy_video": None}

    chat = a.get("chat") or {}
    if chat.get("provider") in by_id:
        p = by_id[chat["provider"]]
        out["local"]["llm"] = {"base_url": p["base_url"], "model": chat["model"], "provider_id": p["id"],
                                "api_key": p.get("api_key") or ""}
        out["legacy_chat"] = {"base_url": p["base_url"], "model": chat["model"],
                              **({"api_key": p["api_key"]} if p.get("api_key") else
                                 ({} if p.get("key_in_engine") else {"clear_api_key": True}))}
    else:
        out["local"]["llm"] = {"base_url": "", "model": "", "api_key": "", "provider_id": ""}
        out["legacy_chat"] = {"base_url": "", "model": "", "clear_api_key": True}

    vision = a.get("vision") or {}
    if vision.get("provider") in by_id:
        p = by_id[vision["provider"]]
        out["local"]["vlm"] = {"base_url": p["base_url"], "model": vision["model"],
                               "api_key": p.get("api_key") or "", "provider_id": p["id"]}
    else:
        out["local"]["vlm"] = {"base_url": "", "model": "", "api_key": "", "provider_id": ""}

    image = a.get("image") or {}
    image_profile = {
        "name": IMAGE_PROFILE_NAME,
        "provider": "openai",
        "base_url": "",
        "api_path": "/chat/completions",
        "model": "",
        "image_model": "",
        "key": "",
    }
    image_delete: list[str] = []
    p = by_id.get(image.get("provider"))
    if p:
        image_profile.update(base_url=p["base_url"], image_model=image.get("model") or "",
                             key=_secret(p) or "")
        if p.get("key_in_engine") and p.get("key_source_profile"):
            image_profile["key_source_profile"] = p["key_source_profile"]
        if not image_profile["key"] and not p.get("key_in_engine"):
            image_delete.append(IMAGE_PROFILE_NAME)
    else:
        image_delete.append(IMAGE_PROFILE_NAME)
    out["legacy_image"] = {"profile": image_profile, "delete": image_delete}
    out["local"]["image"] = {"base_url": image_profile["base_url"],
                              "model": image_profile["image_model"],
                              "api_key": (p.get("api_key") or "") if p else "",
                              "provider_id": p["id"] if p else ""}

    tts = a.get("tts") or {}
    if tts.get("provider") in by_id:
        p = by_id[tts["provider"]]
        protocol = model_protocol(p, tts.get("model"))
        legacy_provider, legacy_protocol = PROTOCOL_BY_ID[protocol]["legacy"]["tts"]
        out["local"]["tts"] = {"provider": legacy_provider, "protocol": legacy_protocol,
                               "base_url": p["base_url"], "model": tts.get("model") or "",
                               "voice": tts.get("voice") or "", "api_key": p.get("api_key") or "",
                               "api_key2": p.get("api_key2") or "", "provider_id": p["id"],
                               "profile": TTS_PROFILE_NAME}
        out["legacy_tts"] = {"domain": "tts", "delete": [], "roles": {"default": TTS_PROFILE_NAME},
                             "profiles": [{"name": TTS_PROFILE_NAME, "provider": legacy_provider,
                                           "protocol": legacy_protocol, "base_url": p["base_url"],
                                           "model": "" if protocol == "sapi" else (tts.get("model") or ""),
                                           "voice": tts.get("voice") or "",
                                           "key": _secret(p), "clear_key": not bool(_secret(p)),
                                           "key2": _secret(p, "api_key2"),
                                           "clear_key2": not bool(_secret(p, "api_key2"))}]}
    else:
        out["local"]["tts"] = {"provider": "", "protocol": "", "base_url": "", "model": "",
                               "voice": "", "api_key": "", "api_key2": "", "provider_id": "",
                               "profile": TTS_PROFILE_NAME}
        out["legacy_tts"] = {"domain": "tts", "delete": [TTS_PROFILE_NAME],
                             "roles": {"default": TTS_PROFILE_NAME},
                             "profiles": [{"name": TTS_PROFILE_NAME, "provider": "openai",
                                           "base_url": "", "model": "", "voice": "", "key": "", "key2": ""}]}

    profiles, roles, delete_profiles = [], {}, []
    local_video = {"provider": "", "protocol": "", "base_url": "", "api_key": "", "model": ""}
    for use, role in VIDEO_ROLE_OF.items():
        v = a.get(use) or {}
        p = by_id.get(v.get("provider"))
        name = "%s-%s" % (VIDEO_PROFILE_NAME, role)
        roles[role] = name
        local_video[role + "_model"] = ""
        if not p:
            # 原引擎会把缺失角色改指第一条；空凭据档案让“不使用”在发请求前停下。
            delete_profiles.append(name)
            profiles.append({"name": name, "provider": "crun", "protocol": "crun",
                             "base_url": "", "model": "", "key": ""})
            continue
        protocol = model_protocol(p, v.get("model"))
        legacy_provider, legacy_protocol = PROTOCOL_BY_ID[protocol]["legacy"]["video"]
        if not p.get("key_in_engine"):
            delete_profiles.append(name)
        profiles.append({"name": name, "provider": legacy_provider, "protocol": legacy_protocol,
                         "base_url": p["base_url"], "model": v.get("model") or "",
                         "key": _secret(p), "clear_key": not bool(_secret(p))})
        if not local_video["provider"]:
            local_video.update(provider=legacy_provider, protocol=legacy_protocol,
                               base_url=p["base_url"], api_key=p.get("api_key") or "", model=v.get("model") or "")
        local_video[role + "_model"] = v.get("model") or ""
    local_video["profiles"] = dict(roles)
    out["local"]["video"] = local_video
    out["legacy_video"] = {"domain": "video", "profiles": profiles, "delete": delete_profiles, "roles": roles}
    return out


TTS_PROFILE_NAME = "九日配音（模型设置）"
VIDEO_PROFILE_NAME = "九日视频（模型设置）"
IMAGE_PROFILE_NAME = "九日图像（模型设置）"


# ---------------------------------------------------------------- 拉模型列表

class _NoModelRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "模型列表地址发生跳转，请填写最终 API 地址", headers, fp)


def fetch_models(base_url: str, api_key: str, protocol: str, user_agent: str,
                 timeout: float = 20, list_models: bool | None = None) -> dict:
    """按所选列表接口拉取；协议只决定清单和用途归类，不再决定能不能请求。"""
    presets = copy.deepcopy(MODEL_PRESETS.get(protocol) or [])
    try:
        if list_models is not None and type(list_models) is not bool:
            raise HubError("list_models 必须为布尔值")
        spec = _list_spec(protocol, bool(list_models))
    except HubError as exc:
        return {"models": [], "presets": presets, "error": str(exc)}
    if list_models is None:
        list_models = bool(spec.get("list_models"))
    if not list_models:
        return {"models": [], "presets": presets,
                "error": "「%s」协议没有模型列表接口：从下面的常见模型里加，或直接手输模型 ID"
                         % (spec.get("label") or protocol)}
    try:
        base = _base_url(base_url).rstrip("/")
    except HubError as exc:
        return {"models": [], "presets": presets, "error": str(exc)}
    headers = {"Accept": "application/json", "User-Agent": user_agent}
    if api_key:
        if spec.get("list_header") == "x-api-key":
            headers["x-api-key"] = api_key
        else:
            headers["Authorization"] = "Bearer " + api_key
    # 有的服务商把列表按类型切开了（硅基流动的 ?type=video），只取本协议用得上的那一类。
    query = str(spec.get("list_models_query") or "").strip()
    path = str(spec.get("list_path") or "/models")
    try:
        request = urllib.request.Request(base + path + (("?" + query) if query else ""),
                                         headers=headers, method="GET")
        with urllib.request.build_opener(_NoModelRedirect()).open(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = str(exc.reason) if 300 <= exc.code < 400 else exc.read().decode("utf-8", "replace")[:600]
        exc.close()
        if exc.code == 404 and not spec.get("list_models"):
            detail = "该地址没有%s列表端点；出片仍按所选协议可用，模型 ID 可手输" % (
                spec.get("label") or protocol)
        return {"models": [], "presets": presets, "error": "HTTP %s：%s" % (exc.code, detail)}
    except Exception as exc:  # noqa: BLE001 - 网络/解析失败都按「可手输」处理
        return {"models": [], "presets": presets, "error": "%s: %s" % (type(exc).__name__, str(exc)[:300])}
    items = data.get("data") if isinstance(data, dict) else None
    ids = []
    for item in items if isinstance(items, list) else []:
        mid = (item.get("id") or item.get("name")) if isinstance(item, dict) else None
        if isinstance(mid, str):
            mid = mid.strip()
            if mid and mid not in ids:
                ids.append(mid)
    models = [{"id": model_id, "kinds": guess_kinds(model_id, protocol, for_listing=True),
               "protocol": protocol} for model_id in ids]
    if query:
        # 服务端不认过滤参数时会把整份清单倒回来：再按本协议声明的用途筛一遍，
        # 免得几百个对话/向量模型被一键写进视频服务商的目录。认不出用途的宁可不列。
        allowed = set(spec.get("uses") or [])
        models = [m for m in models if allowed & set(m["kinds"])]
    if models:
        return {"models": models, "presets": presets, "error": None}
    empty = ("没有识别到该协议可用的模型：可从下面的常见模型里加，或直接手输模型 ID"
             if query else "服务商没有返回模型列表，可以直接手输模型 ID")
    return {"models": models, "presets": presets, "error": empty}
