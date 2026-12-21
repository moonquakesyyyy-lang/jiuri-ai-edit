# -*- coding: utf-8 -*-
"""模型配置：设置层的 provider 白名单与「按地址认厂」集中在这一处。

为什么需要这个文件：设置层的 provider 白名单原来以字面量散在 `api.py` 的归一化分支里。
现在设置层（api.py）只调用这里。

边界要说清楚：这里**不是**全链路的协议注册表。真正的协议登记在原引擎
`bch_profiles.DOMAINS`、分发在 `bch_cloud.run_tts_batch` / `bch_video`。新增一家厂商
仍要在原引擎里登记并实现协议腿；这里的值与原引擎 protocol 由单测逐项对表，
漂移即红（tests/backend/test_model_settings_url_infer.py）。

注意 TTS_PROVIDERS / VIDEO_PROVIDERS 的**键**是「服务商名」（写进原引擎档案的
provider 字段，bch_profiles 据此找协议腿），**值**是原引擎的协议标识。
"""
from __future__ import annotations

from urllib.parse import urlsplit

# 配音协议白名单：provider 名 → 协议标识
TTS_PROVIDERS = {
    "ali": "ali_nls",          # 阿里智能语音交互 NLS（AppKey + 临时 token）
    "bailian": "bailian",      # 阿里百炼 DashScope（sk- 长期有效）
    "tencent": "tc3",          # 腾讯云 TC3-HMAC-SHA256
    "minimax": "minimax",      # MiniMax t2a_v2
    "openai": "openai",        # OpenAI 兼容 /audio/speech
    "crun": "crun_tts",        # Crun CreateTask + TaskInfo（Qwen3-TTS）
    "sapi": "sapi",            # 本地 Windows SAPI（零网络兜底）
}

# 视频生成协议白名单：provider 名 → 协议标识
# 值必须与原引擎 bch_profiles.DOMAINS["video"] 的 protocol 一字不差（有单测对表）。
VIDEO_PROVIDERS = {
    "minimax": "minimax",
    "minimax_v2": "minimax_v2",
    "dashscope": "dashscope",
    "siliconflow": "siliconflow",
    "crun": "crun",
}

# 通用兜底协议：陌生 provider 归一化目标（与 bch_profiles 各域的 generic 保持一致）
TTS_GENERIC_PROVIDER = "openai"
VIDEO_GENERIC_PROVIDER = "minimax"

# 地址 → provider 的识别规则：主机名等于该域登记的官方主机、或是它的子域，才认成对应 provider。
# 与原引擎 bch_profiles._official 同一判法、同一份主机表：只按子串认会把 crunch.example.com
# 认成 crun，而原引擎随后又判它「不是官方主机」落到通用腿 —— 档案写着 crun、实际走 openai。
# 两域的官方主机并不相同（配音只登记 api.crun.ai，视频还认 crun.ai），所以按域分开写；
# 与原引擎主机表的一致性由单测逐项对表。
# 只收「有自家私有协议腿、降级成通用腿必 404」的那几家，新增一家要先确认它真有私有协议。
URL_PROVIDER_HOSTS = {
    "tts": (("api.crun.ai", "crun"),),
    "video": (("api.crun.ai", "crun"), ("crun.ai", "crun"),
              # V2 官方主机（国内/国际）；V1 仍认 api.minimax.chat，别混用
              ("api.minimax.cn", "minimax_v2"), ("api.minimax.io", "minimax_v2")),
}


def normalize_base_url(base_url: str) -> str:
    """入库前把地址收成带协议的形状：用户常只填裸域名（api.crun.ai）。

    不补的话「认厂」那一步能认出来，真发请求时 urllib 却报 unknown url type ——
    可认不可用。空串原样返回（= 用该家默认官方地址）。
    """
    raw = str(base_url or "").strip()
    if raw and "://" not in raw:
        raw = "https://" + raw.lstrip("/")
    return raw


def _host_of(base_url: str) -> str:
    raw = normalize_base_url(base_url)
    if not raw:
        return ""
    try:
        return (urlsplit(raw).hostname or "").lower()
    except ValueError:              # 形如 https://[bad 的非法地址：认不出，不抛
        return ""


def infer_provider_by_url(base_url: str, domain: str = "tts") -> str:
    """按接入地址认厂：命中该域官方主机就返回 provider 名，认不出返回空串（交给通用腿）。

    用户填「服务商」那格的是自己的叫法（`my-relay`、`crun站`、随手打的错字），
    而协议腿只由地址决定。只认白名单 provider 名的话，填了 Crun 地址却写了个陌生
    provider 名就会被静默降级到通用腿，对着私有接口发 /audio/speech —— 用户只看到 404。
    """
    host = _host_of(base_url)
    if not host:
        return ""
    for official, provider in URL_PROVIDER_HOSTS.get(domain, ()):
        if host == official or host.endswith("." + official):
            return provider
    return ""


def normalize_provider(domain: str, provider: str, base_url: str = "") -> tuple[str, str]:
    """把用户填的 provider 名收敛成程序认识的协议腿。

    返回 (最终 provider, 被改写的原名)。原名非空时调用方要把它透给界面 ——
    「我明明填的是 openai，怎么变成 minimax 了」必须能解释，不能悄悄改。
    """
    table = TTS_PROVIDERS if domain == "tts" else VIDEO_PROVIDERS
    generic = TTS_GENERIC_PROVIDER if domain == "tts" else VIDEO_GENERIC_PROVIDER
    name = str(provider or "").strip()
    if name in table:
        return name, ""
    inferred = infer_provider_by_url(base_url, domain)
    if inferred and inferred in table:
        return inferred, ""
    return generic, name
