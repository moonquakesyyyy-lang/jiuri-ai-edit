# -*- coding: utf-8 -*-
"""用户配置：JSON 落在用户可写目录，原子写入，损坏不致命。"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

from . import paths


DEFAULTS: dict[str, Any] = {
    "schema_version": 1,
    "output_dir": "",              # 空 = 用 paths.default_output_dir()
    "ffmpeg_dir": "",              # 空 = 自动查找
    "theme": "light",
    "llm": {
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "timeout_seconds": 60,
    },
    # 视频/视觉大模型：参考片深度拆解逐镜看图用（上游 rea-video 的 REA_VLM_*）。
    # 留空 = 不启用视觉模型，只做离线确定性分析。
    "vlm": {
        "base_url": "",
        "api_key": "",
        "model": "",
        "media": "both",          # both | frames | video
        "timeout_seconds": 180,
    },
    # 配音（TTS）大模型：真正落盘到原引擎的「配音档案」（domain=tts），
    # 由原引擎的合成腿按 provider 决定协议，这里只是同一个档案的另一种填法。
    "tts": {
        "provider": "openai",     # ali | bailian | tencent | minimax | openai | crun | sapi
        "base_url": "",
        "api_key": "",
        "api_key2": "",
        "model": "",
        "voice": "",
        "timeout_seconds": 180,
    },
    # 视频生成大模型（出片）：与上面的 vlm 是两件事 —— vlm 是「看图说话」，
    # 这里是「出视频文件」。落盘到原引擎的视频档案（domain=video），
    # 由 bch_video 按 provider 决定协议（minimax 三段式 / dashscope 万相 / crun CreateTask）。
    "video": {
        "provider": "crun",       # minimax | dashscope | siliconflow | crun
        "base_url": "",
        "api_key": "",
        "model": "",
        "t2v_model": "",
        "i2v_model": "",
        "r2v_model": "",
        "default_duration": 6,
        "resolution": "720p",
        "aspect_ratio": "",
        "timeout_seconds": 900,
    },
    "limits": {
        "max_outputs": 20,
        "max_segments": 200,
        "max_target_seconds": 900,
        "event_buffer": 2000,
    },
}


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or paths.config_path())
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self.load()

    # ---------------- IO ----------------
    def load(self) -> dict[str, Any]:
        with self._lock:
            data = copy.deepcopy(DEFAULTS)
            if self.path.is_file():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        data = _deep_merge(data, raw)
                except Exception:
                    # 配置损坏不阻断启动：备份坏文件，走默认值
                    try:
                        self.path.replace(self.path.with_suffix(".corrupt.json"))
                    except OSError:
                        pass
            self._data = data
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    # ---------------- 访问 ----------------
    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._data = _deep_merge(self._data, patch or {})
            self.save()
            return copy.deepcopy(self._data)

    def output_dir(self) -> str:
        val = str(self.get("output_dir") or "").strip()
        return val or str(paths.default_output_dir())

    def ffmpeg_dir(self) -> str:
        return str(self.get("ffmpeg_dir") or "").strip()

    def public(self) -> dict[str, Any]:
        """给前端的配置：密钥只回显是否已配置，不回显明文。"""
        with self._lock:
            data = copy.deepcopy(self._data)
        llm = data.get("llm") or {}
        llm["api_key_set"] = bool(str(llm.get("api_key") or "").strip())
        llm["api_key"] = ""
        data["llm"] = llm
        # 视觉模型与配音一样处理：只给"配了没配"和掩码，明文绝不出后端。
        for section, keys in (("vlm", ("api_key",)), ("tts", ("api_key", "api_key2")),
                              ("video", ("api_key",))):
            conf = data.get(section) or {}
            for key in keys:
                value = str(conf.get(key) or "").strip()
                conf[key + "_set"] = bool(value)
                conf[key] = ""
                conf[key + "_masked"] = _mask(value)
            # provider_normalized_from 原样透出：它是「你填的协议名被程序改成了哪个」
            # 的唯一凭据，界面靠它把「我明明填的是 openai，怎么变成 minimax 了」说清楚。
            # public() 走 deepcopy，这一格本来就不会丢；这里只负责把空值清掉，
            # 免得界面渲染出一个空的「原填写：」。
            if "provider_normalized_from" in conf:
                original = str(conf.get("provider_normalized_from") or "").strip()
                if original:
                    conf["provider_normalized_from"] = original
                else:
                    conf.pop("provider_normalized_from")
            data[section] = conf
        data["output_dir"] = self.output_dir()
        # 模型配置中心与渠道插件中心里存着各渠道的明文密钥：只走专属脱敏接口，
        # 通用设置接口一个字都不带出去。
        data.pop("model_hub", None)
        data.pop("channel_hub", None)
        return data

    def vlm_env(self) -> dict[str, str]:
        """把视觉模型配置翻译成上游认的环境变量（只回已填的项）。"""
        conf = self.get("vlm") or {}
        out: dict[str, str] = {}
        base = str(conf.get("base_url") or "").strip().rstrip("/")
        key = str(conf.get("api_key") or "").strip()
        model = str(conf.get("model") or "").strip()
        if not (base and key and model):
            return {}
        out["REA_VLM_BASE_URL"] = base
        out["REA_VLM_API_KEY"] = key
        out["REA_VLM_MODEL"] = model
        media = str(conf.get("media") or "").strip()
        if media in ("both", "frames", "video"):
            out["REA_VLM_MEDIA"] = media
        try:
            timeout = float(conf.get("timeout_seconds") or 0)
        except (TypeError, ValueError):
            timeout = 0
        if timeout >= 10:
            out["REA_VLM_TIMEOUT"] = str(int(timeout))
        return out


def _mask(value: str) -> str:
    """密钥掩码：够长才露头尾，短的一律全遮。"""
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return text[:4] + "*" * (len(text) - 8) + text[-4:]
