# -*- coding: utf-8 -*-
"""请求校验：把契约里的「约定」变成可执行断言。

所有非法输入在创建任务时就被拒绝（422 + 稳定错误码），不等到渲染到一半才炸。
"""
from __future__ import annotations

import json
import hashlib
from copy import deepcopy
import math
from pathlib import Path
import re
import uuid
from typing import Any, NoReturn

from . import errors
from .engine.ffmpeg import EngineError

TASK_TYPES = ("mix", "replicate", "hypit_replicate", "agent_plan", "subtitle_export", "precut_render", "speech_render")
STATES = ("queued", "running", "cancelling", "succeeded", "failed", "cancelled")

#: Hypit 内置模板（施工契约 2.1）。先只放这三套：模板替换路线要稳，自由生成后开。
HYPIT_TEMPLATES = ("koubo", "ranking", "street")
HYPIT_DEFAULT_TEMPLATE = "koubo"
#: `inputs.hypit` 的字段白名单：出现其它键一律 422（fail closed，绝不透传给上游）。
HYPIT_KEYS = ("template_id", "replace", "draft_bundle")
HYPIT_MAX_REPLACE_KEYS = 20
HYPIT_MAX_REPLACE_VALUE = 200
HYPIT_REPLACE_KEY = re.compile(r"^[A-Za-z0-9_]{1,32}$")
#: draft_bundle 序列化（UTF-8）后的上限；给的是字节，不是字符。
HYPIT_MAX_DRAFT_BYTES = 256 * 1024

DEFAULT_OPTIONS = {
    "golden_three_seconds": True,
    "shuffle_shots": True,
    "micro_zoom": False,
    "width": 1080,
    "height": 1920,
    "fps": 30,
    "target_duration_seconds": 30,
    "output_count": 1,
}


def _fail(message: str, detail: str = "") -> NoReturn:
    raise EngineError(errors.E_VALIDATION, message, detail)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _as_int(value: Any, name: str, low: int, high: int, default: int) -> int:
    if value is None:
        return default
    try:
        v = int(value)
    except (TypeError, ValueError):
        _fail(f"{name} 必须是整数", repr(value))
    if not (low <= v <= high):
        _fail(f"{name} 超出范围 {low}~{high}", str(v))
    return v


def _as_float(value: Any, name: str, low: float, high: float, default: float) -> float:
    if value is None:
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        _fail(f"{name} 必须是数值", repr(value))
    if not (low <= v <= high):
        _fail(f"{name} 超出范围 {low}~{high}", str(v))
    return v


def _as_str(value: Any, name: str, required: bool = False, max_len: int = 4096) -> str:
    if value is None:
        if required:
            _fail(f"{name} 不能为空")
        return ""
    text = str(value).strip()
    if required and not text:
        _fail(f"{name} 不能为空")
    if len(text) > max_len:
        _fail(f"{name} 过长", f"{len(text)} > {max_len}")
    return text


def normalize_options(raw: dict | None, limits: dict | None = None) -> dict:
    raw = raw or {}
    limits = limits or {}
    max_outputs = int(limits.get("max_outputs") or 20)
    max_target = float(limits.get("max_target_seconds") or 900)
    opts = dict(DEFAULT_OPTIONS)
    opts["golden_three_seconds"] = _as_bool(raw.get("golden_three_seconds"),
                                            DEFAULT_OPTIONS["golden_three_seconds"])
    opts["shuffle_shots"] = _as_bool(raw.get("shuffle_shots"),
                                     DEFAULT_OPTIONS["shuffle_shots"])
    opts["micro_zoom"] = _as_bool(raw.get("micro_zoom"), DEFAULT_OPTIONS["micro_zoom"])
    opts["width"] = _as_int(raw.get("width"), "width", 256, 3840, DEFAULT_OPTIONS["width"])
    opts["height"] = _as_int(raw.get("height"), "height", 256, 3840, DEFAULT_OPTIONS["height"])
    if opts["width"] % 2 or opts["height"] % 2:
        _fail("width/height 必须是偶数（H.264 yuv420p 要求）",
              f"{opts['width']}x{opts['height']}")
    opts["fps"] = _as_int(raw.get("fps"), "fps", 1, 60, DEFAULT_OPTIONS["fps"])
    opts["target_duration_seconds"] = _as_float(
        raw.get("target_duration_seconds"), "target_duration_seconds",
        1.0, max_target, DEFAULT_OPTIONS["target_duration_seconds"])
    opts["output_count"] = _as_int(raw.get("output_count"), "output_count",
                                   1, max_outputs, DEFAULT_OPTIONS["output_count"])
    # 兼容扩展：复刻/混剪的可选覆盖项（不传就是默认行为）
    if "transition_seconds" in raw:
        opts["transition_seconds"] = _as_float(raw.get("transition_seconds"),
                                               "transition_seconds", 0.0, 2.0, 0.0)
    return opts


def normalize_hypit(raw: Any) -> dict:
    """`inputs.hypit` 白名单校验（施工契约 2.1）。

    fail closed：白名单外的键、模板不在枚举里、replace 键名/值不合规、
    draft_bundle 不是对象或序列化超 256 KiB，一律 422，不让脏数据进任务账本。
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        _fail("inputs.hypit 必须是对象", type(raw).__name__)
    extra = sorted(str(key) for key in raw if key not in HYPIT_KEYS)
    if extra:
        _fail("inputs.hypit 不接受这些字段：" + "、".join(extra[:10]),
              "允许：" + "、".join(HYPIT_KEYS))
    raw_template = raw.get("template_id")
    template_id = _as_str(raw_template, "inputs.hypit.template_id", max_len=32)
    if not template_id:
        if raw_template is not None:
            # 显式给了空串算非法输入，不能悄悄替换成默认模板（会出成模板不对的片）。
            _fail("inputs.hypit.template_id 不能为空串", repr(raw_template))
        template_id = HYPIT_DEFAULT_TEMPLATE
    if template_id not in HYPIT_TEMPLATES:
        _fail("inputs.hypit.template_id 必须是 %s 之一" % " / ".join(HYPIT_TEMPLATES),
              template_id)
    replace_raw = raw.get("replace")
    if replace_raw is None:
        replace_raw = {}
    if not isinstance(replace_raw, dict):
        _fail("inputs.hypit.replace 必须是对象", type(replace_raw).__name__)
    if len(replace_raw) > HYPIT_MAX_REPLACE_KEYS:
        _fail("inputs.hypit.replace 键过多",
              "%d > %d" % (len(replace_raw), HYPIT_MAX_REPLACE_KEYS))
    replace: dict[str, str] = {}
    for key, value in replace_raw.items():
        name = str(key)
        if not HYPIT_REPLACE_KEY.match(name):
            _fail("inputs.hypit.replace 键名不合法（只允许 [A-Za-z0-9_]，1~32 字符）",
                  name[:64])
        if not isinstance(value, str):
            _fail("inputs.hypit.replace.%s 的值必须是字符串" % name, type(value).__name__)
        if len(value) > HYPIT_MAX_REPLACE_VALUE:
            _fail("inputs.hypit.replace.%s 的值过长" % name,
                  "%d > %d" % (len(value), HYPIT_MAX_REPLACE_VALUE))
        replace[name] = value
    bundle = raw.get("draft_bundle")
    if bundle is not None:
        if not isinstance(bundle, dict):
            _fail("inputs.hypit.draft_bundle 必须是对象或 null", type(bundle).__name__)
        try:
            serialized = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            _fail("inputs.hypit.draft_bundle 无法序列化为 JSON", type(exc).__name__)
        size = len(serialized.encode("utf-8"))
        if size > HYPIT_MAX_DRAFT_BYTES:
            _fail("inputs.hypit.draft_bundle 过大",
                  "%d > %d 字节" % (size, HYPIT_MAX_DRAFT_BYTES))
    return {"template_id": template_id, "replace": replace, "draft_bundle": bundle}


def _normalize_shot(raw: dict, index: int) -> dict:
    if not isinstance(raw, dict):
        _fail(f"shot_mapping[{index}] 必须是对象")
    shot_id = _as_str(raw.get("shot_id"), f"shot_mapping[{index}].shot_id", required=True, max_len=64)
    asset_id = _as_str(raw.get("source_asset_id"), f"shot_mapping[{index}].source_asset_id",
                       required=True, max_len=64)
    rs = _as_float(raw.get("reference_start_seconds"),
                   f"shot_mapping[{index}].reference_start_seconds", 0.0, 24 * 3600, 0.0)
    re_ = _as_float(raw.get("reference_end_seconds"),
                    f"shot_mapping[{index}].reference_end_seconds", 0.0, 24 * 3600, 0.0)
    ss = _as_float(raw.get("source_start_seconds"),
                   f"shot_mapping[{index}].source_start_seconds", 0.0, 24 * 3600, 0.0)
    se = _as_float(raw.get("source_end_seconds"),
                   f"shot_mapping[{index}].source_end_seconds", 0.0, 24 * 3600, 0.0)
    if se - ss <= 0.05:
        _fail(f"shot_mapping[{index}] 源区间无效（source_end_seconds 必须大于 source_start_seconds）",
              f"{ss} → {se}")
    if re_ - rs < -0.001:
        _fail(f"shot_mapping[{index}] 参考区间无效", f"{rs} → {re_}")
    return {
        "shot_id": shot_id,
        "reference_start_seconds": round(rs, 3),
        "reference_end_seconds": round(re_, 3),
        "source_asset_id": asset_id,
        "source_start_seconds": round(ss, 3),
        "source_end_seconds": round(se, 3),
    }


def normalize_speech_payload(raw: Any) -> dict:
    keys = {'session_id', 'speech_id', 'revision', 'segments', 'video_fingerprint', 'burn_subtitles'}
    if not isinstance(raw, dict) or set(raw) != keys:
        _fail('口播成片确认字段无效')
    identifier = re.compile(r'^[A-Za-z0-9_-]{1,128}$')

    def identity(value, label):
        if not isinstance(value, str) or not identifier.fullmatch(value):
            _fail(f'{label}无效')
        return value

    def private_path(value):
        if (not isinstance(value, str) or not value or len(value) > 4096
                or any(ord(char) < 32 for char in value) or not Path(value).is_absolute()):
            _fail('口播成片私有路径无效')
        return value

    if type(raw['revision']) is not int or not 1 <= raw['revision'] <= 2**53 - 1:
        _fail('口播文稿版本无效')
    if type(raw['burn_subtitles']) is not bool:
        _fail('字幕烧录开关必须为布尔值')
    fingerprint = raw['video_fingerprint']
    if (not isinstance(fingerprint, dict)
            or set(fingerprint) != {'path', 'size_bytes', 'mtime_ns', 'sha256'}
            or type(fingerprint['size_bytes']) is not int or fingerprint['size_bytes'] <= 0
            or type(fingerprint['mtime_ns']) is not int or fingerprint['mtime_ns'] < 0
            or not isinstance(fingerprint['sha256'], str)
            or not re.fullmatch(r'[0-9a-fA-F]{64}', fingerprint['sha256'])):
        _fail('口播视频指纹无效')
    private_path(fingerprint['path'])
    segments = raw['segments']
    if not isinstance(segments, list) or not 1 <= len(segments) <= 240:
        _fail('口播成片须包含 1 到 240 个已采纳分段')
    normalized, seen_ids, seen_orders = [], set(), set()
    for segment in segments:
        if (not isinstance(segment, dict) or set(segment) != {
                'segment_id', 'order', 'text', 'asset_id', 'path', 'fingerprint', 'duration_seconds'}):
            _fail('口播成片分段字段无效')
        segment_id = segment['segment_id']
        if not isinstance(segment_id, str) or not re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,128}', segment_id):
            _fail('口播分段编号无效')
        identity(segment['asset_id'], '音轨资产编号')
        order, text, duration = segment['order'], segment['text'], segment['duration_seconds']
        if (type(order) is not int or not 0 <= order <= 2**31 - 1
                or order in seen_orders or segment_id in seen_ids):
            _fail('口播分段顺序或编号重复、无效')
        if not isinstance(text, str) or not text.strip() or len(text) > 4000 or '\x00' in text:
            _fail('口播分段文字须为 1 到 4000 字符')
        try:
            text.encode('utf-8')
        except UnicodeError:
            _fail('口播分段文字编码无效')
        if (type(duration) not in (int, float) or not 0 < duration <= 900
                or not math.isfinite(duration)):
            _fail('口播分段时长须大于 0 且不超过 900 秒')
        if (not isinstance(segment['fingerprint'], str)
                or not re.fullmatch(r'[0-9a-fA-F]{64}', segment['fingerprint'])):
            _fail('口播音轨指纹无效')
        private_path(segment['path'])
        seen_ids.add(segment_id)
        seen_orders.add(order)
        normalized.append({**segment, 'fingerprint': segment['fingerprint'].lower()})
    return {**raw, 'session_id': identity(raw['session_id'], '会话编号'),
            'speech_id': identity(raw['speech_id'], '口播文稿编号'),
            'segments': sorted(normalized, key=lambda item: item['order']),
            'video_fingerprint': {**fingerprint, 'sha256': fingerprint['sha256'].lower()}}


def _normalize_speech_render(raw: dict) -> dict:
    if set(raw) - {'schema_version', 'client_request_id', 'type', 'inputs', 'options', 'output_dir', 'speech'}:
        _fail('口播成片请求含有未定义字段')
    if type(raw.get('schema_version', 1)) is not int:
        _fail('口播成片 schema_version 必须为整数')
    if (not isinstance(raw.get('output_dir'), str)
            or not isinstance(raw.get('client_request_id', ''), str)):
        _fail('口播成片输出目录与请求编号必须为字符串')
    inputs = raw.get('inputs')
    if (not isinstance(inputs, dict) or set(inputs) != {'asset_ids'}
            or not isinstance(inputs['asset_ids'], list) or len(inputs['asset_ids']) != 1
            or not isinstance(inputs['asset_ids'][0], str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', inputs['asset_ids'][0])):
        _fail('口播成片须选择一个视频素材')
    options = raw.get('options', {})
    if not isinstance(options, dict) or set(options) - {'output_count', 'target_duration_seconds'}:
        _fail('口播成片 options 无效')
    if type(options.get('output_count', 1)) is not int or options.get('output_count', 1) != 1:
        _fail('口播成片每次输出一个视频')
    normalized_options = {'output_count': 1}
    if 'target_duration_seconds' in options:
        duration = options['target_duration_seconds']
        try:
            valid_duration = type(duration) in (int, float) and duration > 0 and math.isfinite(duration)
        except OverflowError:
            valid_duration = False
        if not valid_duration:
            _fail('口播视频时长无效')
        normalized_options['target_duration_seconds'] = float(duration)
    return {'schema_version': 1, 'type': 'speech_render',
            'client_request_id': _as_str(raw.get('client_request_id'), 'client_request_id', max_len=64) or 'srv-' + uuid.uuid4().hex,
            'inputs': {'asset_ids': list(inputs['asset_ids'])}, 'options': normalized_options,
            'output_dir': _as_str(raw.get('output_dir'), 'output_dir', required=True, max_len=1024),
            'speech': normalize_speech_payload(raw.get('speech'))}


def sentence_mapping_digest(shots):
    normalized = [_normalize_shot(shot, index) for index, shot in enumerate(shots)]
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def normalize_sentence_sources(raw, inputs):
    from .media_fingerprint import _check_binding, MediaFingerprintError
    if (not isinstance(raw, dict) or set(raw) != {'version', 'sources', 'mapping_digest'}
            or type(raw['version']) is not int or raw['version'] != 1
            or not isinstance(raw['sources'], dict) or not raw['sources']
            or not isinstance(raw['mapping_digest'], str)
            or re.fullmatch(r'[0-9a-f]{64}', raw['mapping_digest']) is None):
        _fail('选句来源冻结字段无效')
    shots = inputs.get('shot_mapping')
    if not isinstance(shots, list) or not 1 <= len(shots) <= 60:
        _fail('选句执行须有1至60个镜头')
    normalized = [_normalize_shot(shot, index) for index, shot in enumerate(shots)]
    used = {shot['source_asset_id'] for shot in normalized}
    if len({shot['shot_id'] for shot in normalized}) != len(normalized):
        _fail('选句镜头编号不得重复')
    timeline = 0.0
    for shot in normalized:
        duration = shot['source_end_seconds'] - shot['source_start_seconds']
        if (abs(shot['reference_start_seconds'] - timeline) > .001
                or abs(shot['reference_end_seconds'] - timeline - duration) > .001):
            _fail('选句时间线须连续且与来源区间一致')
        timeline = shot['reference_end_seconds']
    asset_ids = inputs.get('asset_ids')
    if (not isinstance(asset_ids, list) or any(not isinstance(item, str) for item in asset_ids)
            or len(asset_ids) != len(set(asset_ids)) or set(asset_ids) != used
            or set(raw['sources']) != used or inputs.get('reference_asset_id') is not None):
        _fail('选句来源须完整且仅覆盖实际镜头素材')
    if raw['mapping_digest'] != sentence_mapping_digest(normalized):
        _fail('选句执行映射与冻结摘要不一致')
    for binding in raw['sources'].values():
        if not isinstance(binding, dict) or set(binding) != {'version', 'kind', 'media'}:
            _fail('选句媒体绑定字段无效')
        try:
            _check_binding(binding)
        except MediaFingerprintError as exc:
            _fail('选句媒体证据缺失或无效', exc.code)
        if not Path(binding['media']['path']).is_absolute():
            _fail('选句媒体路径须为绝对路径')
    return deepcopy(raw)


def normalize_request(raw: dict | None, limits: dict | None = None) -> dict:
    if not isinstance(raw, dict):
        _fail("请求体必须是 JSON 对象")
    schema_version = raw.get("schema_version", 1)
    if schema_version != 1:
        _fail("不支持的 schema_version", str(schema_version))
    task_type = _as_str(raw.get("type"), "type", required=True, max_len=32)
    if task_type not in TASK_TYPES:
        _fail("type 必须是 " + " / ".join(TASK_TYPES), task_type)
    if 'sentence_sources' in raw and task_type != 'replicate':
        _fail('选句来源字段仅适用于replicate任务')
    if ('mix_resume' in raw or 'partial_mix' in raw) and task_type != 'mix':
        _fail('批量混剪续做字段仅适用于mix任务')
    if task_type == 'speech_render':
        return _normalize_speech_render(raw)

    client_request_id = _as_str(raw.get("client_request_id"), "client_request_id", max_len=64)
    if not client_request_id:
        client_request_id = "srv-" + uuid.uuid4().hex

    inputs = raw.get("inputs") or {}
    if not isinstance(inputs, dict):
        _fail("inputs 必须是对象")
    asset_ids = inputs.get("asset_ids") or []
    if not isinstance(asset_ids, list):
        _fail("inputs.asset_ids 必须是数组")
    asset_ids = [_as_str(a, "inputs.asset_ids[]", required=True, max_len=64) for a in asset_ids]
    # hypit_replicate 与 mix 一样要「用户素材 ≥1」；它与 replicate 的差别只在于
    # 不需要 shot_mapping（镜序由 Hypit 模板决定）。
    if task_type in ("mix", "agent_plan", "hypit_replicate") and not asset_ids:
        _fail("混剪/规划/Hypit 出片任务至少需要一个素材")
    if len(asset_ids) > 500:
        _fail("素材数量过多", str(len(asset_ids)))

    reference_asset_id = _as_str(inputs.get("reference_asset_id"),
                                 "inputs.reference_asset_id", max_len=64)
    shot_mapping_raw = inputs.get("shot_mapping") or []
    if not isinstance(shot_mapping_raw, list):
        _fail("inputs.shot_mapping 必须是数组")
    shot_mapping = [_normalize_shot(s, i) for i, s in enumerate(shot_mapping_raw)]
    if task_type in ("replicate", "precut_render") or (task_type == "mix" and shot_mapping):
        if task_type in ("replicate", "precut_render") and not shot_mapping:
            _fail("逐镜复刻必须提供 shot_mapping")
        if len(shot_mapping) > 300:
            _fail("分镜数量过多", str(len(shot_mapping)))
        missing = [s["shot_id"] for s in shot_mapping if s["source_asset_id"] not in asset_ids]
        if missing:
            _fail("shot_mapping 引用了未在 asset_ids 中出现的素材",
                  ", ".join(missing[:10]))
        if task_type == "mix":
            timeline = 0.0
            for shot in shot_mapping:
                duration = shot["source_end_seconds"] - shot["source_start_seconds"]
                if (abs(shot["reference_start_seconds"] - timeline) > .05
                        or abs(shot["reference_end_seconds"] - timeline - duration) > .05):
                    _fail("混剪镜头时间线必须连续且与源区间时长一致")
                timeline += duration

    hypit_inputs = normalize_hypit(inputs.get("hypit")) \
        if task_type == "hypit_replicate" else None

    output_dir = _as_str(raw.get("output_dir"), "output_dir", required=True, max_len=1024)
    options = normalize_options(raw.get("options"), limits)

    normalized_inputs: dict = {
        "asset_ids": asset_ids,
        "reference_asset_id": reference_asset_id or None,
        "shot_mapping": shot_mapping,
    }
    if hypit_inputs is not None:
        normalized_inputs["hypit"] = hypit_inputs

    normalized = {
        "schema_version": 1,
        "client_request_id": client_request_id,
        "type": task_type,
        "inputs": normalized_inputs,
        "options": options,
        "output_dir": output_dir,
    }
    if 'protected_outputs' in raw:
        from .media_fingerprint import _check_binding, MediaFingerprintError
        protected = raw['protected_outputs']
        if task_type != 'replicate' or 'sentence_sources' not in raw or not isinstance(protected, dict) or not 1 <= len(protected) <= 10:
            _fail('父批次保护清单无效')
        if set(protected) != {str(index) for index in range(len(protected))}:
            _fail('父批次保护清单编号无效')
        for binding in protected.values():
            try:
                _check_binding(binding)
            except MediaFingerprintError as exc:
                _fail('父批次保护证明无效', exc.code)
        normalized['protected_outputs'] = deepcopy(protected)
    if 'sentence_sources' in raw:
        normalized['sentence_sources'] = normalize_sentence_sources(raw['sentence_sources'], normalized_inputs)
    if task_type == "mix":
        normalized["seed"] = (_as_str(raw.get("seed"), "seed", max_len=64)
                               or uuid.uuid4().hex)
        if 'mix_resume' in raw:
            from .partial_mix import PartialMixError, normalize_resume
            try:
                normalized['mix_resume'] = normalize_resume(raw['mix_resume'], options['output_count'])
            except PartialMixError as exc:
                _fail(str(exc))
        if 'partial_mix' in raw:
            from .partial_mix import PartialMixError, normalize_resume
            try:
                resume = normalize_resume(raw['partial_mix'], options['output_count'])
            except PartialMixError as exc:
                _fail(str(exc))
            if ('mix_resume' not in normalized or resume != normalized['mix_resume']
                    or resume['source_task_id'] != raw['partial_mix'].get('source_task_id')):
                _fail('续做确认摘要与执行参数不一致')
            normalized['partial_mix'] = resume
        preview = raw.get("mix_preview")
        if preview is not None:
            if not isinstance(preview, dict) or set(preview) != {"plan_duration_seconds"}:
                _fail("mix_preview 必须包含 plan_duration_seconds")
            if options["output_count"] != 1:
                _fail("混剪预览每次只输出一条")
            full_options = normalize_options({**options, "target_duration_seconds":
                preview["plan_duration_seconds"]}, limits)
            full_duration = full_options["target_duration_seconds"]
            if full_duration < options["target_duration_seconds"]:
                _fail("混剪预览时长不能超过完整方案时长")
            normalized["mix_preview"] = {"plan_duration_seconds": full_duration}
    if task_type == "subtitle_export":
        from .subtitle_document import SubtitleDocumentError, normalize_cues
        subtitle = raw.get("subtitle")
        if not isinstance(subtitle, dict) or set(subtitle) != {"format", "document", "input_fingerprint"}:
            _fail("字幕导出须包含格式、已保存文档与源素材指纹")
        if subtitle["format"] not in ("srt", "video") or len(asset_ids) != 1 or shot_mapping:
            _fail("字幕导出须选择一个来源素材与 SRT 或视频格式")
        document = subtitle["document"]
        fingerprint = subtitle["input_fingerprint"]
        if (not isinstance(document, dict) or document.get("asset_id") != asset_ids[0]
                or not isinstance(document.get("session_id"), str)
                or not isinstance(document.get("document_id"), str)
                or type(document.get("revision")) is not int or document["revision"] < 1):
            _fail("字幕导出文档标识或版本无效")
        if (not isinstance(fingerprint, dict) or set(fingerprint) != {"path", "size_bytes", "mtime_ns"}
                or not isinstance(fingerprint["path"], str)
                or type(fingerprint["size_bytes"]) is not int or fingerprint["size_bytes"] <= 0
                or type(fingerprint["mtime_ns"]) is not int or fingerprint["mtime_ns"] < 0):
            _fail("字幕来源素材指纹无效")
        try:
            normalized_cues = normalize_cues(document.get("cues"), options["target_duration_seconds"])
        except SubtitleDocumentError as exc:
            _fail(exc.message, exc.detail)
        normalized["subtitle"] = {"format": subtitle["format"],
            "document": {**document, "cues": normalized_cues}, "input_fingerprint": dict(fingerprint)}
    if task_type == "precut_render":
        from .subtitle_document import SubtitleDocumentError, normalize_cues
        precut = raw.get("precut")
        if not isinstance(precut, dict) or set(precut) != {"source_fingerprint", "binding", "subtitle_cues", "source_binding", "subtitle_source_binding"}:
            _fail("精剪请求缺少来源指纹、候选绑定或字幕映射")
        binding, fingerprint = precut["binding"], precut["source_fingerprint"]
        if (not isinstance(binding, dict) or len(asset_ids) != 1 or binding.get("asset_id") != asset_ids[0]
                or set(binding) != {"document_id", "revision", "asset_id", "source_duration"}
                or not isinstance(binding.get("document_id"), str) or not binding["document_id"]
                or type(binding.get("revision")) is not int or binding["revision"] < 1):
            _fail("精剪候选文档归属无效")
        if (not isinstance(fingerprint, dict) or set(fingerprint) != {"path", "size_bytes", "mtime_ns"}
                or not isinstance(fingerprint["path"], str) or type(fingerprint["size_bytes"]) is not int
                or fingerprint["size_bytes"] <= 0 or type(fingerprint["mtime_ns"]) is not int or fingerprint["mtime_ns"] < 0):
            _fail("精剪来源指纹无效")
        if len(shot_mapping) > 60 or any(item['source_asset_id'] != asset_ids[0] for item in shot_mapping):
            _fail("精剪方案须为同一来源视频的最多 60 个区间")
        import math
        source_duration = binding["source_duration"]
        if type(source_duration) not in (int, float) or not math.isfinite(source_duration) or not 0 < source_duration <= 900:
            _fail("精剪来源时长无效")
        timeline = 0.0
        previous_end = 0.0
        for shot in shot_mapping:
            length = shot["source_end_seconds"] - shot["source_start_seconds"]
            if (shot["source_start_seconds"] < previous_end or shot["source_end_seconds"] > source_duration
                    or abs(shot["reference_start_seconds"] - timeline) > .001
                    or abs(shot["reference_end_seconds"] - timeline - length) > .001):
                _fail("精剪区间须在来源内有序且剪后时间线连续")
            previous_end = shot["source_end_seconds"]
            timeline += length
        if abs(timeline - options["target_duration_seconds"]) > .001:
            _fail("精剪目标时长与保留区间不一致")
        try:
            cues = normalize_cues(precut["subtitle_cues"], options["target_duration_seconds"])
        except SubtitleDocumentError as exc:
            _fail(exc.message, exc.detail)
        from .media_fingerprint import validate_source_binding, MediaFingerprintError
        try:
            source_binding = validate_source_binding(precut.get('source_binding'), fingerprint['path'])
            subtitle_source_binding = precut.get('subtitle_source_binding')
            if cues or subtitle_source_binding is not None:
                subtitle_source_binding = validate_source_binding(subtitle_source_binding, fingerprint['path'])
        except MediaFingerprintError as exc:
            _fail('精剪来源证据失效，请重新检测并核对字幕', exc.code)
        normalized["precut"] = {"source_fingerprint": dict(fingerprint), "binding": dict(binding), "subtitle_cues": cues,
                                'source_binding': source_binding, 'subtitle_source_binding': subtitle_source_binding}
    return normalized

