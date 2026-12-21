# -*- coding: utf-8 -*-
"""参考片深度拆解 HTTP 层。

接口分三组，刻意放在一条链上但**只允许单向流动**：

    创建/查询/取消（分析任务）
        → 读结果（标准结果、镜头表、摘要）
        → 确认（用户说"我信这几镜"）
        → 采用计划（把确认过的区间交给现有逐镜复刻）

纪律：
- 任何接口都不返回真实物理路径。产物图走签名 URL（和素材缩略图同一套），
  前端 `<img>` 不需要带 Authorization 头，也不接触磁盘路径。
- "分析完成" 不等于 "可以出片"。只有 `confirm` 之后 `adopt-plan` 才会放行对应镜头；
  未确认镜头永远在 `blocked` 里，且不会被写进任何任务请求。
- 采用计划只产出 `ShotMappingItem` 的时间区间，`source_asset_id` 一律留空：
  素材必须由用户显式选择，分析绝不替用户决定"用哪条素材"。
"""
from __future__ import annotations

import re
import time

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import FileResponse

from .analysis import runner, schema, store, summary as summary_mod

#: 产物读取 URL 有效期（与素材媒体一致：6 小时）。
ARTIFACT_TTL_SECONDS = 6 * 3600
#: 允许通过接口读的产物种类（白名单）。绝不接受任意相对路径。
ARTIFACT_KINDS = ("storyboard", "audio_timeline", "packaging_timeline",
                  "report_md", "report_html")
#: 脱敏：把 Windows 绝对路径整段抹掉。日志是要给人看的，不是要漏路径的。
_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"',;)*]*")

#: 制作方式分组 → 这一镜复刻时"先按什么来"。
#: 注意：`generate` 不等于"自动生成"。第一阶段不自动调用付费模型，
#: 这里只是把"这镜原片是生成的，你需要自己出画面"如实告诉用户。
_GROUP_STRATEGY = {
    "film": "user_asset",       # 自己的实拍素材
    "generate": "generate",     # 需要用视频模型生成（或用户自备）
    "render": "render",         # 代码/图文重建
    "static": "static",         # 静态图本地重建
    "unknown": "undecided",
}
_STRATEGY_ZH = {
    "user_asset": "用你自己的实拍素材替换",
    "generate": "需要视频生成或自备生成好的画面",
    "render": "用代码/图文模板重建画面",
    "static": "用静态图本地重建",
    "undecided": "先确认这一镜怎么做，再决定替换方式",
}


def redact_paths(text: str) -> str:
    """抹掉绝对路径，保留可读的其余内容。"""
    if not text:
        return ""
    return _ABS_PATH_RE.sub("<本地路径>", text)


def _service(ctx):
    service = getattr(ctx, "analysis", None)
    if service is None:
        raise schema.AnalysisError("E_ANALYZER_MISSING", "参考片分析服务未启用")
    return service


def create_analysis_router(ctx, media_signer=None) -> APIRouter:
    """`media_signer(kind, exp) -> sig`：复用 api.py 的会话令牌签名，别在这里另造一套。"""
    router = APIRouter()

    def _sign(analysis_id: str, artifact: str, exp: int) -> str:
        """签名主体 = `analysis:<分析id>:<产物>`。与素材/成片用的是同一把会话令牌。

        绑定 analysis_id 的好处：拿到一条分析里某张图的签名，换不了别的分析的同名产物。
        """
        if media_signer is None:
            return ""
        return media_signer("analysis:%s:%s" % (analysis_id, artifact), "analysis", exp)

    # ---------------- 能力 ----------------
    @router.get("/api/v1/analyses/capability")
    def analysis_capability() -> dict:
        """分析器是否可用。**不抛错**：不可用是常态（绿色包可能没带分析器）。"""
        try:
            probe = _service(ctx).capability()
        except schema.AnalysisError as exc:
            return {"available": False, "ready": False, "reason": exc.message,
                    "missing_modules": [], "optional_missing": []}
        probe["modes"] = {
            "offline": {"available": True,
                        "note": "离线确定性分析：切镜、抽帧、节奏、包装层，不调用任何模型"},
            "vlm": {"available": bool(probe.get("ready")) and bool(probe.get("vlm_configured")),
                    "configured": bool(probe.get("vlm_configured")),
                    "note": ("视觉模型已配置：逐镜看图判断制作方式"
                             if probe.get("vlm_configured")
                             else "视觉模型未配置：在「模型设置」里填视频大模型的地址/密钥/模型名")},
        }
        return probe

    # ---------------- 创建/列表 ----------------
    @router.post("/api/v1/analyses")
    def create_analysis(payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        asset_id = str(body.get("reference_asset_id") or "").strip()
        if not asset_id:
            raise schema.AnalysisError("E_VALIDATION", "reference_asset_id 不能为空")
        raw_mode = body.get("mode")
        if raw_mode is not None and not isinstance(raw_mode, dict):
            raise schema.AnalysisError("E_VALIDATION", "mode 必须是对象")
        raw_mode = dict(raw_mode or {})
        if "offline_only" in body:
            raw_mode["offline_only"] = body["offline_only"]
        mode = runner.AnalysisMode.from_dict(raw_mode)
        if mode.vlm and body.get("visual_fee_confirmed") is not True:
            raise schema.AnalysisError("E_VISUAL_FEE_CONFIRM", "请核对视觉模型与服务商报价，确认本次分析费用后开始")
        client_request_id = str(body.get("client_request_id") or "").strip()[:64]
        service = _service(ctx)
        meta = service.create(asset_id, mode=mode, client_request_id=client_request_id)
        return {"analysis": service._public(meta)}

    @router.get("/api/v1/analyses")
    def list_analyses(limit: int = Query(50, ge=1, le=200),
                      reference_asset_id: str = Query(""),
                      state: str = Query("")) -> dict:
        items = _service(ctx).list(limit=limit,
                                  reference_asset_id=reference_asset_id.strip(),
                                  state=state.strip())
        return {"analyses": items, "count": len(items)}

    @router.get("/api/v1/analyses/latest")
    def latest_analysis(reference_asset_id: str = Query(...)) -> dict:
        item = store.latest_for_asset(reference_asset_id.strip())
        return {"analysis": item}

    # ---------------- 单条 ----------------
    @router.get("/api/v1/analyses/{analysis_id}")
    def get_analysis(analysis_id: str, with_result: bool = Query(False)) -> dict:
        snapshot = _service(ctx).snapshot(analysis_id, with_result=with_result)
        # `with_result=true` 里的结果同样要补签名 URL：不补的话前端拿到的预览图全是
        # 空 src，看起来像"分析没出图"。宁可多算两次 HMAC，也不要让两种入口给出不同的图。
        if with_result and isinstance(snapshot.get("analysis"), dict):
            snapshot = dict(snapshot)
            snapshot["analysis"] = _decorate_result(ctx, analysis_id, snapshot["analysis"])
        return {"analysis": snapshot}

    @router.post("/api/v1/analyses/{analysis_id}/cancel")
    def cancel_analysis(analysis_id: str) -> dict:
        return {"analysis": _service(ctx).cancel(analysis_id)}

    @router.get("/api/v1/analyses/{analysis_id}/result")
    def get_result(analysis_id: str) -> dict:
        """完整的九日标准结果。前端只需要这一个接口就能渲染整块拆解面板。"""
        store.validate_analysis_id(analysis_id)
        result = store.read_analysis(analysis_id)
        return _decorate_result(ctx, analysis_id, result)

    @router.get("/api/v1/analyses/{analysis_id}/shots")
    def get_shots(analysis_id: str, pending_only: bool = Query(False)) -> dict:
        store.validate_analysis_id(analysis_id)
        result = store.read_analysis(analysis_id)
        shots = result.get("shots") or []
        if pending_only:
            # `needs_confirmation` 是分析器盖的章，用户确认之后**不会**消失；已确认的
            # 镜头单独记在 confirmation.confirmed_shot_ids 里。只看前者会把确认过的
            # 镜头照样报成待确认。
            confirmed = set((result.get("confirmation") or {}).get("confirmed_shot_ids") or [])
            shots = [s for s in shots
                     if s.get("needs_confirmation") and s.get("shot_id") not in confirmed]
        return {"analysis_id": analysis_id, "shots": shots, "count": len(shots),
                "confirmation": result.get("confirmation")}

    @router.get("/api/v1/analyses/{analysis_id}/digest")
    def get_digest(analysis_id: str) -> dict:
        """参考片摘要：给文案/分镜规划用（也可人工阅读）。"""
        digest = _service(ctx).digest(analysis_id)
        return {"digest": digest, "prompt": summary_mod.digest_to_prompt(digest)}

    @router.get("/api/v1/analyses/{analysis_id}/log")
    def get_log(analysis_id: str, tail: int = Query(200, ge=1, le=2000)) -> dict:
        store.validate_analysis_id(analysis_id)
        return {"analysis_id": analysis_id, "log": redact_paths(store.read_log(analysis_id, tail))}

    # ---------------- 确认 ----------------
    @router.post("/api/v1/analyses/{analysis_id}/confirm")
    def confirm_analysis(analysis_id: str, payload: dict = Body(default={})) -> dict:
        body = payload if isinstance(payload, dict) else {}
        service = _service(ctx)
        record = service.confirm(analysis_id, body)
        # 一并回更新后的快照：确认会改变 pending_shots，让前端为看新数字再拉一次没必要。
        return {"confirmation": record, "analysis": service.snapshot(analysis_id)}

    @router.get("/api/v1/analyses/{analysis_id}/confirmation")
    def get_confirmation(analysis_id: str) -> dict:
        store.validate_analysis_id(analysis_id)
        return {"confirmation": store.read_confirmation(analysis_id)}

    # ---------------- 采用计划 ----------------
    @router.get("/api/v1/analyses/{analysis_id}/adopt-plan")
    def get_adopt_plan(analysis_id: str) -> dict:
        """把"确认过的镜头"翻译成现有逐镜复刻能吃的区间草案。

        这里**只给时间区间和素材要求**，不给"用哪条素材"：那是用户的选择。

        采用语义是**整条全有或全无**：只要还有一镜没确认，`ready` 就是 false，
        `shot_mapping` 直接给空数组。半条片子进渲染会让用户以为整条都核对过了，
        等出片才发现没确认的镜头是猜的——代价比让他多确认两镜高得多。
        `ready_count` 仍然给已就绪的镜数，前端据此提示"还差 N 镜"。
        """
        store.validate_analysis_id(analysis_id)
        result = store.read_analysis(analysis_id)
        confirmation = store.read_confirmation(analysis_id) or {}
        confirmed_ids = set(confirmation.get("confirmed_shot_ids") or [])
        adopted = {item["shot_id"]: item for item in (confirmation.get("adopted_shots") or [])}
        duration = float((result.get("source") or {}).get("duration") or 0)

        shots_out: list[dict] = []
        blocked: list[dict] = []
        for shot in result.get("shots") or []:
            production = shot.get("production") or {}
            strategy = _GROUP_STRATEGY.get(production.get("group") or "unknown", "undecided")
            shot_id = shot["shot_id"]
            confirmed = shot_id in confirmed_ids or shot_id in adopted
            override = adopted.get(shot_id) or {}
            item = {
                "shot_id": shot_id,
                "reference_start_seconds": override.get("reference_start_seconds", shot["start"]),
                "reference_end_seconds": override.get("reference_end_seconds", shot["end"]),
                "production": {"label": production.get("label"),
                               "label_zh": production.get("label_zh"),
                               "group": production.get("group"),
                               "confidence": production.get("confidence")},
                "source_strategy": strategy,
                "source_strategy_hint": _STRATEGY_ZH.get(strategy, ""),
                "needs_confirmation": bool(shot.get("needs_confirmation")),
                "confirmed": bool(confirmed),
                "required_material": [i.get("kind_zh") or i.get("kind")
                                      for i in ((shot.get("material") or {}).get("items") or [])
                                      if i.get("real_material")],
                "warnings": [],
            }
            if not confirmed:
                blocked.append({"shot_id": shot_id,
                                "reason": "unconfirmed",
                                "message": "这一镜还没确认，不能带进出片流程"})
            if item["reference_end_seconds"] <= item["reference_start_seconds"]:
                blocked.append({"shot_id": shot_id, "reason": "range_invalid",
                                "message": "镜头区间非法"})
            if duration and item["reference_end_seconds"] > duration + 0.5:
                blocked.append({"shot_id": shot_id, "reason": "out_of_bounds",
                                "message": "镜头区间超出参考片时长"})
            if strategy == "generate":
                item["warnings"].append("可用「生成本镜素材」准备画面，确认单次费用后提交；也可选择已有素材")
            if strategy == "undecided":
                item["warnings"].append("制作方式待确认，无法给出替换建议")
            if item["required_material"]:
                item["warnings"].append("需要准备：" + "、".join(item["required_material"]))
            shots_out.append(item)

        blocked_ids = {b["shot_id"] for b in blocked}
        ready_shots = [s for s in shots_out if s["shot_id"] not in blocked_ids]
        # 整条全有或全无：判据是"还有没有阻塞项"（一镜可能同时未确认且区间越界），
        # 与 ready_shots 的条数无关。
        fully_ready = bool(shots_out) and not blocked
        return {
            "analysis_id": analysis_id,
            "reference_asset_id": result.get("reference_asset_id"),
            "reference_duration": duration,
            "ready": fully_ready,
            "ready_count": len(ready_shots),
            "blocked": blocked,
            "shots": shots_out,
            "shot_mapping": [
                {"shot_id": s["shot_id"],
                 "reference_start_seconds": round(s["reference_start_seconds"], 3),
                 "reference_end_seconds": round(s["reference_end_seconds"], 3),
                 # 素材必须用户自己选：这里留空，前端不填就不许提交
                 "source_asset_id": "",
                 "source_start_seconds": 0.0,
                 "source_end_seconds": round(max(0.1, s["reference_end_seconds"]
                                                 - s["reference_start_seconds"]), 3)}
                for s in shots_out] if fully_ready else [],
            "note": ("全部镜头已确认，可带进逐镜复刻；源素材仍需你逐镜选择"
                     if fully_ready else
                     "还有 %d 处阻塞未解决（未确认或区间异常），整条片子不放行"
                     % len(blocked)),
        }

    # ---------------- 产物 ----------------
    @router.get("/api/v1/analyses/{analysis_id}/artifacts/{kind}")
    def get_artifact(analysis_id: str, kind: str, request: Request,
                     exp: int = Query(0), sig: str = Query("")):
        """产物文件（故事板/报告）。走签名 URL：`<img>` 不能带 Authorization 头。"""
        store.validate_analysis_id(analysis_id)
        if kind not in ARTIFACT_KINDS:
            raise schema.AnalysisError("E_VALIDATION", "不支持的产物类型", kind[:32])
        if not _artifact_allowed(ctx, analysis_id, kind, exp, sig):
            raise schema.AnalysisError("E_VALIDATION", "产物链接无效或已过期")
        result = store.read_analysis(analysis_id)
        relative = (result.get("artifacts") or {}).get(kind) or ""
        if not relative:
            raise schema.AnalysisError("E_ANALYSIS_MISSING", "该分析没有这个产物", kind)
        path = store.artifact_path(analysis_id, "raw/" + relative)
        if not path.is_file():
            raise schema.AnalysisError("E_ANALYSIS_MISSING", "产物文件已被移动或删除", kind)
        media_type = _media_type(path.name)
        return FileResponse(str(path), media_type=media_type,
                            headers={"Cache-Control": "private, max-age=300"})

    def _decorate_result(ctx_, analysis_id: str, result: dict) -> dict:
        """给产物与逐镜预览补签名 URL，其余字段原样（结果本身已经是相对引用）。

        逐镜预览单独走 `/shots/{shot_id}/preview`：一条 60 镜的片子会产生 180 张图，
        全塞进 `artifacts` 会让结果体膨胀几十 KB 而前端只用当时可见的那几张。
        """
        exp = int(time.time()) + ARTIFACT_TTL_SECONDS
        # 没有签名器时**不返回 url 字段**：给一个 `sig=` 为空的链接等于给前端一个
        # 必然 400 的地址，界面上会变成一片破图。宁可不给，让前端走"无预览图"占位。
        can_sign = media_signer is not None
        artifacts = {}
        for kind, relative in (result.get("artifacts") or {}).items():
            if kind not in ARTIFACT_KINDS:
                continue
            entry = {"path": relative}
            if can_sign:
                entry["url"] = ("/api/v1/analyses/%s/artifacts/%s?exp=%d&sig=%s"
                                % (analysis_id, kind, exp, _sign(analysis_id, kind, exp)))
            artifacts[kind] = entry
        shots = []
        for shot in result.get("shots") or []:
            shot = dict(shot)
            shot_id = str(shot.get("shot_id") or "")
            preview = dict(shot.get("preview") or {})
            preview["urls"] = ({
                key: ("/api/v1/analyses/%s/shots/%s/preview?kind=%s&exp=%d&sig=%s"
                      % (analysis_id, shot_id, key, exp,
                         _sign(analysis_id, "shot:%s:%s" % (shot_id, key), exp)))
                for key in ("sheet", "first", "last") if preview.get(key)
            } if can_sign else {})
            shot["preview"] = preview
            shots.append(shot)
        out = dict(result)
        out["artifacts"] = artifacts
        out["shots"] = shots
        return out

    @router.get("/api/v1/analyses/{analysis_id}/shots/{shot_id}/preview")
    def get_shot_preview(analysis_id: str, shot_id: str, kind: str = Query("first"),
                         exp: int = Query(0), sig: str = Query("")):
        """单镜预览图（故事板拼图 / 首帧 / 末帧）。签名绑定分析+镜头+种类。"""
        store.validate_analysis_id(analysis_id)
        if kind not in ("sheet", "first", "last"):
            raise schema.AnalysisError("E_VALIDATION", "不支持的预览类型", kind[:16])
        expected = _sign(analysis_id, "shot:%s:%s" % (shot_id, kind), exp)
        import hmac
        if (not sig or not exp or exp < int(time.time())
                or not expected or not hmac.compare_digest(sig, expected)):
            raise schema.AnalysisError("E_VALIDATION", "预览链接无效或已过期")
        result = store.read_analysis(analysis_id)
        target = next((s for s in (result.get("shots") or [])
                       if str(s.get("shot_id")) == shot_id), None)
        if target is None:
            raise schema.AnalysisError("E_ANALYSIS_MISSING", "没有这个镜头", shot_id[:40])
        relative = ((target.get("preview") or {}).get(kind) or "")
        if not relative:
            raise schema.AnalysisError("E_ANALYSIS_MISSING", "该镜头没有这张预览图", kind)
        path = store.artifact_path(analysis_id, "raw/" + relative)
        if not path.is_file():
            raise schema.AnalysisError("E_ANALYSIS_MISSING", "预览图文件已被移动或删除", kind)
        return FileResponse(str(path), media_type=_media_type(path.name),
                            headers={"Cache-Control": "private, max-age=300"})

    def _artifact_allowed(ctx_, analysis_id: str, kind: str, exp: int, sig: str) -> bool:
        """签名校验。与素材媒体同一套：绑定 分析id+产物类型+过期时间。"""
        if not sig or not exp:
            return False
        if exp < int(time.time()):
            return False
        import hmac
        expected = _sign(analysis_id, kind, exp)
        return bool(expected) and hmac.compare_digest(sig, expected)

    return router


def _media_type(name: str) -> str:
    lower = name.lower()
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".jpg") or lower.endswith(".jpeg"):
        return "image/jpeg"
    if lower.endswith(".html"):
        return "text/html; charset=utf-8"
    if lower.endswith(".md"):
        return "text/markdown; charset=utf-8"
    if lower.endswith(".json"):
        return "application/json"
    return "application/octet-stream"
