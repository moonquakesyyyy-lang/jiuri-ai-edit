from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from .agent_session_service import SessionError
from .creation_canvas_store import CreationCanvasStore
from .project_space_service import ProjectSpaceService


BACKEND_KINDS = {"task", "analysis", "generation", "creation_flow", "precut"}
RUNTIME_STATES = {"idle", "pending_confirmation", "queued", "running", "cancelling",
                  "succeeded", "failed", "interrupted", "cancelled", "unknown"}
ACTION_RE = re.compile(r"^(?:workflow\.(?:mix|replicate|precut)|gen\.(?:image|video_t2v|video_i2v|video_r2v))$")
RUN_ID_RE = re.compile(r"^canvas_[A-Za-z0-9_-]{1,128}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _record_digest(record: dict) -> str:
    return _digest({key: value for key, value in record.items() if key != "snapshot_digest"})


def _safe(value):
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()
                if str(key).casefold() not in {"api_key", "key", "token", "authorization", "endpoint_snapshot",
                                              "capability_token", "request_body", "private_key"}}
    if isinstance(value, list):
        return [_safe(item) for item in value]
    if isinstance(value, str):
        return value[:2000]
    if value is None or type(value) in (bool, int, float):
        return value
    return str(value)[:2000]


def _error_message(value):
    safe = _safe(value)
    if safe is None:
        return None
    if isinstance(safe, dict):
        code = str(safe.get("code") or "").strip()
        message = str(safe.get("message") or safe.get("error") or "任务执行失败").strip()
        return (f"{code}: {message}" if code else message)[:2000]
    return str(safe)[:2000]


def _outputs(value):
    if not isinstance(value, list):
        return []
    result = []
    for item in value[:100]:
        if isinstance(item, dict):
            result.append(_safe(item))
        elif isinstance(item, str):
            result.append({"path": item[:4096]})
    return result


def _state(value: str) -> str:
    aliases = {"done": "succeeded", "error": "failed", "submitting": "unknown"}
    result = aliases.get(str(value or "").lower(), str(value or "").lower())
    return result if result in RUNTIME_STATES else "unknown"


class CreationCanvasRunService:
    def __init__(self, ctx):
        self.ctx = ctx
        self.db = ctx.db
        self.canvases = getattr(ctx, "creation_canvases", None) or CreationCanvasStore(ctx.db, ctx)
        self.projects = ProjectSpaceService(ctx)
        self.sessions = ctx.agent_sessions
        self._lock = threading.RLock()

    @staticmethod
    def _validate_action(action_kind: str) -> str:
        if not isinstance(action_kind, str) or not ACTION_RE.fullmatch(action_kind):
            raise SessionError("E_CANVAS_ACTION", "画布动作不受支持", 422)
        return action_kind

    @staticmethod
    def _request_id(value) -> str:
        if not isinstance(value, str) or not REQUEST_ID_RE.fullmatch(value):
            raise SessionError("E_CANVAS_REQUEST_ID", "client_request_id 格式无效", 422)
        return value

    def _canvas(self, session_id: str, canvas_id: str, project_id: str) -> dict:
        snapshot = self.canvases.snapshot(session_id, canvas_id, project_id)
        if snapshot is None or snapshot.get("archived"):
            raise SessionError("E_CANVAS_NOT_FOUND", "画布不存在或已归档", 404)
        return snapshot

    @staticmethod
    def _node(snapshot: dict, node_id: str) -> dict:
        if not isinstance(node_id, str) or not node_id:
            raise SessionError("E_CANVAS_NODE", "node_id 无效", 422)
        node = next((item for item in snapshot["document"].get("nodes", []) if item.get("id") == node_id), None)
        if node is None:
            raise SessionError("E_CANVAS_NODE_NOT_FOUND", "画布节点不存在", 404)
        return node

    def _upstream(self, snapshot: dict, node_id: str) -> tuple[list[dict], str]:
        nodes = {node["id"]: node for node in snapshot["document"].get("nodes", [])}
        parents: dict[str, list[str]] = {key: [] for key in nodes}
        for edge in snapshot["document"].get("edges", []):
            if edge["target"] in parents:
                parents[edge["target"]].append(edge["source"])
        seen: set[str] = set()
        ordered: list[dict] = []

        def visit(current: str) -> None:
            for parent in parents.get(current, []):
                if parent not in seen:
                    visit(parent)
                    seen.add(parent)
                    ordered.append(nodes[parent])

        visit(node_id)
        source = [{"id": item["id"], "type": item["type"], "data": item["data"]} for item in ordered]
        return ordered, _digest(source)

    def _plan_inputs(self, session_id: str, canvas: dict, node: dict, action_kind: str, params: dict) -> dict:
        upstream, upstream_digest = self._upstream(canvas, node["id"])
        refs = node["data"].get("refs") or []
        manifest = self.sessions.manifest(session_id)
        manifest_assets = {item.get("asset_id") for item in manifest.get("assets", [])}
        referenced_assets = {str(value).removeprefix("asset:") for value in refs
                             if isinstance(value, str) and (value.startswith("asset:") or value in manifest_assets)}
        for parent in upstream:
            if parent["type"] == "asset":
                referenced_assets.update(str(value).removeprefix("asset:") for value in parent["data"].get("refs", []))
        referenced_assets &= manifest_assets

        if action_kind == "workflow.replicate" and node["type"] == "asset":
            if set(params) - {"analysis_id"}:
                raise SessionError("E_CANVAS_ANALYSIS_ARGS", "参考片拆解参数无效", 422)
            ref_id = str(params.get("analysis_id") or "")
            if not ref_id:
                asset_id = next((str(value).removeprefix("asset:") for value in refs
                                 if isinstance(value, str) and (value in manifest_assets or value.startswith("asset:"))), "")
                if not asset_id or asset_id not in manifest_assets:
                    raise SessionError("E_CANVAS_ASSET_SCOPE", "参考拆解节点须引用当前作品参考素材", 409)
                brief = self.sessions._creation_briefs().get(session_id)
                if brief["content"]["workflow"] != "replicate" or brief["content"].get("reference_asset_id") != asset_id:
                    raise SessionError("E_CANVAS_WORKFLOW", "参考素材与当前复刻档案不匹配", 409)
                from .analysis.runner import AnalysisMode
                existing_event = self.db.query_one(
                    "SELECT json_extract(payload,'$.result.analysis.analysis_id') AS analysis_id "
                    "FROM agent_session_events WHERE session_id=? AND event_type='tool_result' "
                    "AND json_extract(payload,'$.tool')='analyze_reference' "
                    "AND json_extract(payload,'$.result.analysis.reference_asset_id')=? "
                    "ORDER BY seq DESC LIMIT 1", (session_id, asset_id))
                if existing_event and existing_event["analysis_id"]:
                    ref_id = str(existing_event["analysis_id"])
                else:
                    ref_id = self.ctx.analysis.create(asset_id, mode=AnalysisMode.from_dict({"offline_only": True}),
                        client_request_id=f"agent:{session_id}:{canvas['canvas_id']}:{node['id']}")["analysis_id"]
                    self.sessions.append_event(session_id, "", "tool_result", {"tool": "analyze_reference", "ok": True,
                        "result": {"analysis": self.ctx.analysis._public(self.ctx.analysis.snapshot(ref_id)),
                                   "offline_only": True, "next_step": "observe_reference"}})
            analysis = self.ctx.analysis.snapshot(ref_id)
            if analysis.get("reference_asset_id") not in manifest_assets:
                raise SessionError("E_ANALYSIS_SCOPE", "参考分析不属于当前作品素材", 409)
            return {"backend_kind": "analysis", "ref_id": ref_id, "upstream_digest": upstream_digest,
                    "inputs": {"analysis_id": ref_id, "asset_id": analysis["reference_asset_id"],
                               "mode": analysis.get("mode"), "params": params},
                    "estimated_cost": {"amount": 0, "currency": "CNY", "source": "offline_analysis", "status": "known"},
                    "requires_confirmation": False, "warnings": ["参考分析使用本地离线流程"]}

        if action_kind in ("workflow.mix", "workflow.replicate", "workflow.precut"):
            if action_kind == "workflow.precut":
                allowed = {"base_revision", "subtitle_revision", "base_plan_revision", "client_request_id",
                           "replace_existing_plan", "confirm_subtitle_review", "reviewed_cues"}
                if set(params) - allowed:
                    raise SessionError("E_CANVAS_WORKFLOW_ARGS", "精剪参数无效", 422)
                from .precut_plan import prepare_precut_plan
                values = dict(params)
                for key in ("base_revision", "subtitle_revision", "base_plan_revision"):
                    if key in values and type(values[key]) is not int:
                        raise SessionError("E_CANVAS_WORKFLOW_ARGS", f"{key} 须为整数", 422)
                values.setdefault("base_revision", int((self.sessions._precut_documents().get(session_id) or {}).get("revision") or 0))
                subtitle = self.sessions._subtitle_documents().get(session_id)
                values.setdefault("subtitle_revision", int((subtitle or {}).get("revision") or 0))
                current = self.sessions.current_plan(session_id)
                values.setdefault("base_plan_revision", int((current or {}).get("revision") or 0))
                values.setdefault("client_request_id", self._request_id(values.get("client_request_id") or
                    "canvas-precut-" + hashlib.sha256((session_id + node["id"] + _digest(values)).encode()).hexdigest()[:32]))
                try:
                    result = prepare_precut_plan(self.sessions, session_id, values, run_id="canvas_prepare")
                except SessionError:
                    raise
                except Exception as exc:
                    raise SessionError("E_CANVAS_PRECUT_PREPARE", "无法准备现有精剪方案", 409) from exc
                if result.get("ready") is not True:
                    raise SessionError("E_CANVAS_PRECUT_CONFIRMATION", "精剪方案尚有待确认项", 409,
                                       _json({"requirements": result.get("requirements", [])}))
                plan = result.get("plan") or {}
                return {"backend_kind": "task", "ref_id": "", "upstream_digest": upstream_digest,
                    "inputs": {"plan_revision": int(plan.get("revision") or 0), "plan_digest": _digest(plan),
                        "node_id": node["id"], "canvas_revision": canvas["revision"],
                        "manifest_revision": int(self.sessions._row(session_id)["asset_manifest_revision"] or 0),
                        "workflow": "precut", "source_digest": _digest(plan.get("source") or {}),
                        "precut_binding_digest": _digest((plan.get("source") or {}).get("precut_binding") or {}),
                        "params": values},
                    "estimated_cost": {"amount": 0, "currency": "CNY", "source": "local_ffmpeg", "status": "known"},
                    "requires_confirmation": True, "warnings": ["精剪方案已锁定源文件指纹，渲染前须确认"],
                    "plan": plan}
            if set(params) - {"plan_revision"}:
                raise SessionError("E_CANVAS_WORKFLOW_ARGS", "工作流参数须先保存到创作方案", 422)
            if node["type"] not in ("storyboard", "generation", "review") and not any(
                    item["type"] == "storyboard" for item in upstream):
                raise SessionError("E_CANVAS_ACTION_NODE", "剪辑动作须从方案或其下游节点执行", 409)
            plan = self.sessions.current_plan(session_id)
            if not plan or not plan.get("shots"):
                raise SessionError("E_CANVAS_PLAN", "当前作品没有可执行的剪辑方案", 409)
            valid = self.sessions.validate_plan(session_id, plan)
            if not valid.get("ok"):
                raise SessionError("E_CANVAS_PLAN_STALE", "当前剪辑方案尚未通过来源与参数校验", 409,
                                   _json({"blockers": valid.get("blockers", [])[:8]}))
            brief = self.sessions._creation_briefs().get(session_id)
            workflow = brief["content"]["workflow"]
            if action_kind == "workflow.mix" and workflow != "mix":
                raise SessionError("E_CANVAS_WORKFLOW", "workflow.mix 需要混剪档案", 409)
            if action_kind == "workflow.replicate" and (workflow != "replicate" or
                    not ((plan.get("source") or {}).get("reference_binding"))):
                raise SessionError("E_CANVAS_WORKFLOW", "workflow.replicate 需要已确认并绑定的复刻方案", 409)
            if workflow == "replicate" and action_kind != "workflow.replicate":
                raise SessionError("E_CANVAS_WORKFLOW", "复刻档案须使用 workflow.replicate", 409)
            if action_kind == "workflow.replicate" and not ((plan.get("source") or {}).get("reference_binding")):
                raise SessionError("E_CANVAS_WORKFLOW", "复刻方案缺少确认映射", 409)
            if action_kind == "workflow.precut" and not ((plan.get("source") or {}).get("precut_binding")):
                raise SessionError("E_CANVAS_WORKFLOW", "workflow.precut 需要已确认并绑定的精剪方案", 409)
            if node["type"] == "storyboard" and not any(item["type"] == "asset" for item in upstream) and not referenced_assets:
                raise SessionError("E_CANVAS_UPSTREAM", "执行方案节点前须连接或引用素材节点", 409)
            if referenced_assets:
                plan_asset_ids = {item.get("asset_id") for item in plan["shots"]}
                if not referenced_assets.intersection(plan_asset_ids):
                    raise SessionError("E_CANVAS_UPSTREAM", "当前方案未使用连接节点引用的素材", 409)
            return {"backend_kind": "task", "ref_id": "", "upstream_digest": upstream_digest,
                    "inputs": {"plan_revision": int(plan["revision"]), "plan_digest": _digest(plan),
                               "manifest_revision": int(self.sessions._row(session_id)["asset_manifest_revision"] or 0),
                               "workflow": workflow, "source_digest": _digest(plan.get("source") or {}),
                               "params": params}, "estimated_cost": {"amount": 0, "currency": "CNY",
                               "source": "local_ffmpeg", "status": "known"},
                    "requires_confirmation": True, "warnings": ["本地 FFmpeg 渲染会占用 CPU 与磁盘；执行前需确认"],
                    "plan": plan}

        if action_kind.startswith("gen."):
            if node["type"] != "generation":
                raise SessionError("E_CANVAS_ACTION_NODE", "生成动作须从 generation 节点执行", 409)
            expected_use = action_kind.removeprefix("gen.")
            if params.get("use") != expected_use:
                raise SessionError("E_CANVAS_GENERATION_USE", "params.use 必须与 action_kind 一致", 422)
            allowed_params = {"use", "provider_id", "model_id", "resolution", "prompt", "output", "size",
                              "count", "duration", "aspect", "reference", "reference_asset_id"}
            if set(params) - allowed_params:
                raise SessionError("E_CANVAS_GENERATION_ARGS", "生成参数含未知字段", 422)
            if params.get("provider_id") != params.get("provider_id", "").strip() \
                    or params.get("model_id") != params.get("model_id", "").strip():
                raise SessionError("E_CANVAS_MODEL", "provider_id 或 model_id 无效", 422)
            output = Path(str(params.get("output") or ""))
            if (not output.is_absolute() or ".." in output.parts or
                    (output.suffix.lower() not in ({".png", ".jpg", ".jpeg"} if expected_use == "image" else {".mp4"}))):
                raise SessionError("E_CANVAS_GENERATION_OUTPUT", "生成输出须是有效绝对路径且扩展名与用途匹配", 422)
            from .creation_generation_api import _path
            try:
                _path(str(output), (".png", ".jpg", ".jpeg") if expected_use == "image" else (".mp4",))
            except Exception as exc:
                raise SessionError("E_CANVAS_GENERATION_OUTPUT", "生成输出路径不可用或包含重解析点", 422) from exc
            output_root = Path(str((self.sessions._row(session_id).get("output_dir") or "")).strip())
            if not output_root.is_absolute():
                output_root = Path(str(self.ctx.settings.get("output_dir") or ""))
            if not output_root.is_absolute():
                raise SessionError("E_CANVAS_GENERATION_OUTPUT", "当前作品尚未配置有效输出目录", 409)
            try:
                output.resolve(strict=False).relative_to(output_root.resolve(strict=False))
            except (ValueError, OSError):
                raise SessionError("E_CANVAS_GENERATION_OUTPUT", "生成输出必须位于当前作品输出目录", 409)
            required_assets = set()
            if expected_use in ("video_i2v", "video_r2v"):
                reference_id = str(params.get("reference_asset_id") or "")
                reference_path = str(params.get("reference") or "")
                if reference_path and not Path(reference_path).is_absolute():
                    raise SessionError("E_CANVAS_GENERATION_REFERENCE", "生成参考图路径必须是绝对路径", 422)
                if not reference_id and reference_path:
                    row = self.db.query_one("SELECT asset_id FROM agent_story_media_assets "
                        "WHERE session_id=? AND json_extract(record_json,'$.path')=?", (session_id, reference_path))
                    reference_id = str(row["asset_id"] or "") if row else ""
                if not reference_id:
                    raise SessionError("E_CANVAS_GENERATION_REFERENCE", "图生/参考生视频须指定已采纳关键帧图片", 409)
                row = self.db.query_one("SELECT record_json FROM agent_story_media_assets WHERE session_id=? AND asset_id=?",
                                        (session_id, reference_id))
                if not row:
                    raise SessionError("E_CANVAS_GENERATION_REFERENCE", "所选图片不是当前作品已采纳关键帧", 409)
                asset = json.loads(row["record_json"])
                if asset.get("media_kind") != "image" or asset.get("asset_role") != "keyframe" or not asset.get("path"):
                    raise SessionError("E_CANVAS_GENERATION_REFERENCE", "生成参考必须是已采纳关键帧图片", 409)
                required_assets.add(reference_id)
                params = {**params, "reference_asset_id": reference_id}
            elif params.get("reference") or params.get("reference_asset_id"):
                raise SessionError("E_CANVAS_GENERATION_ARGS", "文生/图片用途不能附带参考图", 422)
            hub = self.ctx.settings.get("model_hub") or {}
            providers = [item for item in hub.get("providers", []) if item.get("id") == params.get("provider_id")]
            if len(providers) != 1:
                raise SessionError("E_CANVAS_MODEL", "所选 ModelHub 服务商不存在", 409)
            provider = providers[0]
            models = [item for item in provider.get("models", []) if item.get("id") == params.get("model_id")]
            if len(models) != 1 or not self._model_supports(provider, params["model_id"], expected_use):
                raise SessionError("E_CANVAS_MODEL", "所选模型不支持当前画布生成用途", 422)
            selection, capability = self._generation_capability(params, expected_use)
            selection_body, model_snapshot = self._generation_selection_snapshot(params, expected_use)
            from .creation_generation_api import SubmitBody, _payload
            try:
                probe = {key: params[key] for key in ("use", "provider_id", "model_id", "resolution", "prompt",
                    "output", "size", "count", "duration", "aspect", "reference") if key in params}
                probe.update(provider_signature=capability["provider_signature"], capability_token="fixture-token",
                             confirmed=True, client_request_id="canvas-prepare")
                probe_body = SubmitBody.model_validate(probe)
                _payload(probe_body, capability)
                from .creation_generation_api import _path
                output_path = _path(str(probe_body.output),
                                    (".png", ".jpg", ".jpeg") if expected_use == "image" else (".mp4",))
                output_root_real = output_root.resolve(strict=False)
                if output_path.parent.resolve(strict=False) != output_root_real:
                    raise SessionError("E_CANVAS_GENERATION_OUTPUT", "输出文件必须直接位于当前作品输出目录", 409)
            except Exception as exc:
                if isinstance(exc, SessionError):
                    raise
                raise SessionError("E_CANVAS_GENERATION_ARGS", "生成参数与当前模型能力不匹配", 422) from exc
            return {"backend_kind": "generation", "ref_id": "", "upstream_digest": upstream_digest,
                    "inputs": {"use": expected_use, "provider_id": params["provider_id"],
                               "model_id": params["model_id"], "reference_asset_ids": sorted(required_assets),
                               "model_config_digest": _digest(model_snapshot),
                               "params": params, "provider_signature": capability["provider_signature"],
                               "capability_limits": {key: value for key, value in capability.items()
                                                     if key not in ("capability_token", "expires_at")}},
                "estimated_cost": {"amount": None, "currency": None,
                               "source": "provider_quote_unavailable", "status": "unknown"},
                    "requires_confirmation": True,
                    "warnings": ["当前没有可核验的服务商报价；执行前须核对费用并明确确认"],
                    "generation_selection": selection_body}

        raise SessionError("E_CANVAS_ACTION", "画布动作不受支持", 422)

    @staticmethod
    def _model_supports(provider: dict, model_id: str, use: str) -> bool:
        from . import model_hub
        return model_hub.model_supports(provider, model_id, use)

    def _generation_capability(self, params: dict, expected_use: str) -> tuple[dict, dict]:
        from .creation_generation_api import SelectionBody, _capability, _resolve
        from .legacy_api import LegacyGateway

        try:
            body = SelectionBody.model_validate({"use": expected_use,
                "provider_id": params["provider_id"], "model_id": params["model_id"],
                "resolution": params.get("resolution", "")})
            snapshot, protocol = _resolve(self.ctx, body)
            capability = _capability(self.ctx, LegacyGateway(self.ctx), body, snapshot, protocol)
        except SessionError:
            raise
        except Exception as exc:
            raise SessionError("E_CANVAS_GENERATION_CAPABILITY", "无法读取当前生成模型能力", 409) from exc
        if capability.get("ready") is not True or capability.get("use") != expected_use:
            raise SessionError("E_CANVAS_GENERATION_CAPABILITY", "当前生成模型不可用", 409)
        return body.model_dump(), capability

    def _generation_selection_snapshot(self, params: dict, expected_use: str) -> tuple[dict, dict]:
        from .creation_generation_api import SelectionBody, _resolve

        body = SelectionBody.model_validate({"use": expected_use, "provider_id": params["provider_id"],
            "model_id": params["model_id"], "resolution": params.get("resolution", "")})
        snapshot, _protocol = _resolve(self.ctx, body)
        return body.model_dump(), snapshot

    def _persist_snapshot(self, session_id: str, run_id: str, record: dict, request_id: str) -> dict:
        serialized = _json(record)
        with self.db.transaction() as tx:
            old = tx.query_one("SELECT snapshot_json FROM skill_run_snapshots WHERE session_id=? AND run_id=?",
                               (session_id, run_id))
            if old:
                try:
                    previous = json.loads(old["snapshot_json"])
                except (ValueError, TypeError):
                    raise SessionError("E_CANVAS_RUN_INTEGRITY", "运行快照存储内容无效", 500)
                if previous.get("client_request_id") != request_id:
                    raise SessionError("E_CANVAS_RUN_ID_CONFLICT", "运行编号已绑定其他请求", 409)
                if _record_digest(previous) != previous.get("snapshot_digest"):
                    raise SessionError("E_CANVAS_RUN_INTEGRITY", "运行快照摘要校验失败", 500)
                if previous.get("snapshot_digest") != record.get("snapshot_digest"):
                    raise SessionError("E_CANVAS_RUN_CONFLICT", "同一执行请求的画布输入已变化", 409)
                return previous
            tx.execute("INSERT INTO skill_run_snapshots(session_id,run_id,snapshot_json,created_at) VALUES(?,?,?,?)",
                       (session_id, run_id, serialized, _now()))
        return record

    def _read_snapshot(self, session_id: str, run_id: str) -> dict:
        if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
            raise SessionError("E_CANVAS_RUN_ID", "run_id 格式无效", 422)
        row = self.db.query_one("SELECT snapshot_json FROM skill_run_snapshots WHERE session_id=? AND run_id=?",
                                (session_id, run_id))
        if not row:
            raise SessionError("E_CANVAS_RUN_NOT_FOUND", "运行快照不存在", 404)
        try:
            record = json.loads(row["snapshot_json"])
        except (TypeError, ValueError) as exc:
            raise SessionError("E_CANVAS_RUN_INTEGRITY", "运行快照内容无效", 500) from exc
        if not isinstance(record, dict) or _record_digest(record) != record.get("snapshot_digest"):
            raise SessionError("E_CANVAS_RUN_INTEGRITY", "运行快照摘要校验失败", 500)
        if record.get("session_id") != session_id:
            raise SessionError("E_CANVAS_RUN_SCOPE", "运行快照不属于当前作品", 404)
        return record

    def prepare(self, session_id: str, canvas_id: str, body: dict) -> dict:
        with self._lock:
            return self._prepare(session_id, canvas_id, body)

    def _prepare(self, session_id: str, canvas_id: str, body: dict) -> dict:
        if not isinstance(body, dict) or set(body) - {"project_id", "canvas_revision", "node_id", "action_kind", "params", "client_request_id"}:
            raise SessionError("E_CANVAS_RUN_ARGS", "prepare 字段无效", 422)
        project_id = body.get("project_id")
        if project_id != session_id:
            raise SessionError("E_CANVAS_OWNER", "project_id 与 session_id 不匹配", 409)
        action_kind = self._validate_action(body.get("action_kind"))
        request_id = self._request_id(body.get("client_request_id"))
        params = body.get("params", {})
        if not isinstance(params, dict) or len(_json(params)) > 64000:
            raise SessionError("E_CANVAS_RUN_ARGS", "params 必须是小于 64 KB 的 JSON 对象", 422)
        forbidden = {"api_key", "key", "token", "authorization", "capability_token", "endpoint_snapshot",
                     "secret", "private_key"}
        stack = [params]
        while stack:
            current = stack.pop()
            if isinstance(current, dict):
                if any(str(key).casefold() in forbidden for key in current):
                    raise SessionError("E_CANVAS_RUN_SECRET", "params 不能包含凭据或 capability token", 422)
                stack.extend(current.values())
            elif isinstance(current, list):
                stack.extend(current)
        node_id = body.get("node_id")
        if not isinstance(node_id, str) or not node_id:
            raise SessionError("E_CANVAS_NODE", "node_id 无效", 422)
        stable = hashlib.sha256(f"{session_id}\0{canvas_id}\0{node_id}\0{request_id}".encode()).hexdigest()[:48]
        snapshot_id = "canvas_" + stable
        existing = self.db.query_one("SELECT snapshot_json FROM skill_run_snapshots WHERE session_id=? AND run_id=?",
                                     (session_id, snapshot_id))
        if existing:
            record = self._read_snapshot(session_id, snapshot_id)
            if record.get("action_kind") != action_kind or record.get("node_id") != node_id \
                    or record.get("params") != params:
                raise SessionError("E_CANVAS_RUN_CONFLICT", "同一 client_request_id 已用于不同的执行参数", 409)
            if record["backend_kind"] == "task" and not self._run_event(record).get("confirmation_id"):
                confirmation = self._confirmation_for_run(session_id, snapshot_id)
                if confirmation:
                    self._append_event(record, "canvas_run_prepared", {
                        "confirmation_id": confirmation["confirmation_id"], "runtime_state": "pending_confirmation"})
                elif self._run_event(record).get("event_type") == "canvas_run_prepare_started":
                    raise SessionError("E_CANVAS_RUN_UNKNOWN", "准备确认结果待核查；不会新建第二张确认单", 409)
                else:
                    result = self.sessions.call_tool(session_id, "start_render",
                        {"plan_revision": record["input_snapshot"]["plan_revision"]},
                        run_id=snapshot_id, origin="ui")
                    if not result.get("ok"):
                        detail = result.get("result") or {}
                        self._append_event(record, "canvas_run_prepare_failed", {"runtime_state": "failed",
                                            "error": _safe(detail)})
                        raise SessionError(str(detail.get("code") or "E_CANVAS_PREPARE"),
                                           str(detail.get("message") or "无法准备现有剪辑确认"), 409)
                    confirmation = (result.get("result") or {}).get("confirmation") or {}
                    if not confirmation.get("confirmation_id"):
                        raise SessionError("E_CANVAS_PREPARE", "现有执行服务没有创建确认单", 409)
                    self._append_event(record, "canvas_run_prepared", {"confirmation_id": confirmation["confirmation_id"],
                                        "runtime_state": "pending_confirmation"})
            return self._prepare_response(record)
        canvas = self._canvas(session_id, canvas_id, project_id)
        revision = body.get("canvas_revision")
        if type(revision) is not int or revision != canvas["revision"]:
            raise SessionError("E_CANVAS_REVISION_CONFLICT", "画布修订已变化，请重新读取", 409,
                               _json({"current_revision": canvas["revision"]}))
        node = self._node(canvas, body.get("node_id"))
        plan = self._plan_inputs(session_id, canvas, node, action_kind, params)
        record = {"schema_version": 1, "snapshot_id": snapshot_id, "run_id": snapshot_id,
                  "session_id": session_id, "project_id": project_id, "canvas_id": canvas_id,
                  "node_id": node["id"], "canvas_revision": canvas["revision"],
                  "node_revision": node["data"]["revision"], "action_kind": action_kind,
                  "node_digest": _digest({"type": node["type"], "data": node["data"]}),
                  "backend_kind": plan["backend_kind"], "ref_id": plan["ref_id"],
                  "client_request_id": request_id,
                  "backend_request_id": ("canvas_" + hashlib.sha256(
                      f"{session_id}\0{canvas_id}\0{node['id']}\0{request_id}".encode()).hexdigest()[:40]
                      if action_kind.startswith("gen.") else ""),
                  "params": params,
                  "upstream_digest": plan["upstream_digest"], "input_snapshot": plan["inputs"],
                  "runtime_state": "pending_confirmation" if plan["requires_confirmation"] else "idle",
                  "warnings": plan.get("warnings", []), "confirmation_id": "", "task_id": "",
                  "analysis_id": "", "generation_job_id": "",
                  "error": None, "outputs": [], "cost_summary": plan["estimated_cost"],
                  "created_at": _now(), "updated_at": _now()}
        record["snapshot_digest"] = _record_digest(record)
        record = self._persist_snapshot(session_id, snapshot_id, record, request_id)
        record["projection"] = {"runtime_state": "pending_confirmation" if plan["requires_confirmation"] else "idle"}
        if plan["backend_kind"] == "task":
            from .creation_flow import CreationFlowService
            flow = CreationFlowService(self.sessions).snapshot(session_id)
            if flow.get("plan_revision") != plan["inputs"]["plan_revision"]:
                raise SessionError("E_CANVAS_ACTION_BLOCKED", "当前方案修订与创作流程不一致", 409)
            if self.sessions._active.get(session_id):
                raise SessionError("E_CANVAS_ACTION_BLOCKED", "当前创作流程正在运行", 409)
            result = self.sessions.call_tool(session_id, "start_render",
                {"plan_revision": plan["inputs"]["plan_revision"]}, run_id=snapshot_id, origin="ui")
            if not result.get("ok"):
                detail = result.get("result") or {}
                self._append_event(record, "canvas_run_prepare_failed", {"runtime_state": "failed",
                                    "error": _safe(detail)})
                raise SessionError(str(detail.get("code") or "E_CANVAS_PREPARE"),
                                   str(detail.get("message") or "无法准备现有剪辑确认"), 409)
            confirmation = (result.get("result") or {}).get("confirmation") or {}
            confirmation_id = str(confirmation.get("confirmation_id") or "")
            if not confirmation_id:
                raise SessionError("E_CANVAS_PREPARE", "现有执行服务没有创建确认单", 409)
            record["projection"] = {"confirmation_id": confirmation_id, "runtime_state": "pending_confirmation"}
            self._append_event(record, "canvas_run_prepared", {"confirmation_id": confirmation_id,
                                "runtime_state": "pending_confirmation"})
        else:
            record["projection"] = {"runtime_state": "pending_confirmation"}
            self._append_event(record, "canvas_run_prepared", {"runtime_state": "pending_confirmation"})
        return self._prepare_response(record, plan.get("warnings", []))

    def _prepare_response(self, record: dict, warnings: list[str] | None = None) -> dict:
        projection = record.get("projection") or self._run_event(record)
        return {"snapshot_id": record["snapshot_id"], "canvas_revision": record["canvas_revision"],
                "upstream_digest": record["upstream_digest"], "backend_kind": record["backend_kind"],
                "ref_id": record.get("ref_id", ""),
                "requires_confirmation": bool(projection.get("confirmation_id") or record.get("backend_request_id")),
                "confirmation_id": projection.get("confirmation_id", ""),
                "estimated_cost": record["cost_summary"], "warnings": warnings if warnings is not None else record.get("warnings", []),
                "ready": True}

    def _confirmation_for_run(self, session_id: str, run_id: str) -> dict | None:
        rows = self.db.query("SELECT confirmation_id,action,args,digest,state,created_at,expires_at "
            "FROM agent_session_confirmations WHERE session_id=? AND run_id=? AND action='start_render' "
            "ORDER BY created_at DESC", (session_id, run_id))
        pending = [dict(row) for row in rows if row["state"] == "pending"]
        return pending[0] if len(pending) == 1 else None

    def _append_event(self, record: dict, event_type: str, data: dict) -> None:
        payload = {"snapshot_id": record["snapshot_id"], "canvas_id": record["canvas_id"],
                   "node_id": record["node_id"], "canvas_revision": record["canvas_revision"],
                   "action_kind": record["action_kind"], "backend_kind": record["backend_kind"],
                   "client_request_id": record["client_request_id"], **_safe(data)}
        self.sessions.append_event(record["session_id"], record["run_id"], event_type, payload)

    def _run_event(self, record: dict) -> dict:
        rows = self.db.query("SELECT event_type,payload,ts FROM agent_session_events WHERE session_id=? AND run_id=? "
                             "AND event_type LIKE 'canvas_run_%' ORDER BY seq", (record["session_id"], record["run_id"]))
        state = {}
        for row in rows:
            try:
                value = json.loads(row["payload"])
            except (TypeError, ValueError):
                continue
            if value.get("snapshot_id") == record["snapshot_id"]:
                state.update(value)
                state["event_type"] = row["event_type"]
                state["updated_at"] = row["ts"]
        return state

    def _run_rows(self, session_id: str, canvas_id: str) -> list[dict]:
        result = []
        for row in self.db.query("SELECT run_id,snapshot_json,created_at FROM skill_run_snapshots "
                                 "WHERE session_id=? ORDER BY created_at,rowid", (session_id,)):
            try:
                record = json.loads(row["snapshot_json"])
            except (TypeError, ValueError):
                continue
            if isinstance(record, dict) and record.get("canvas_id") == canvas_id:
                if _record_digest(record) != record.get("snapshot_digest"):
                    continue
                record["projection"] = self._run_event(record)
                result.append(record)
        return result

    def _live(self, record: dict) -> dict:
        projection = record.get("projection") or self._run_event(record)
        ref_id = str(projection.get("ref_id") or record.get("ref_id") or record.get("input_snapshot", {}).get("analysis_id") or "")
        backend = record["backend_kind"]
        error = projection.get("error", record.get("error"))
        outputs = projection.get("outputs", record.get("outputs") or [])
        updated_at = projection.get("updated_at") or record.get("created_at") or ""
        state = _state(projection.get("runtime_state") or record.get("runtime_state"))
        if backend == "task":
            request_id = projection.get("backend_request_id") or record.get("backend_request_id") or ""
            task = self.ctx.manager.find_by_client_request(request_id) if request_id else None
            if task:
                ref_id = task["task_id"]
                state = self._task_state(task)
                error = self._error_message(task.get("error"))
                outputs = _outputs((task.get("result") or {}).get("output_files") or [])
                updated_at = task.get("finished_at") or task.get("started_at") or task.get("created_at") or updated_at
            confirmation_id = projection.get("confirmation_id") or record.get("confirmation_id")
            if not task and confirmation_id:
                row = self.db.query_one("SELECT state,updated_at,result FROM agent_session_confirmations "
                    "WHERE session_id=? AND confirmation_id=?", (record["session_id"], confirmation_id))
                if row:
                    state = "pending_confirmation" if row["state"] == "pending" else (
                        "unknown" if row["state"] in ("submitting", "unknown") else state)
                    request_id = request_id or str(self.db.query_one(
                        "SELECT client_request_id FROM agent_session_confirmations WHERE session_id=? AND confirmation_id=?",
                        (record["session_id"], confirmation_id))["client_request_id"] or "")
                    task = self.ctx.manager.find_by_client_request(request_id) if request_id else None
                    if task:
                        ref_id = task["task_id"]
                        state = self._task_state(task)
            intent = self.db.query_one("SELECT task_id,state,kind FROM agent_submission_intents "
                "WHERE session_id=? AND client_request_id=?", (record["session_id"], request_id)) if request_id else None
            if intent and intent["task_id"]:
                ref_id = intent["task_id"]
                task = self.ctx.manager.find_by_client_request(request_id)
                if task:
                    state = self._task_state(task)
                    error = self._error_message(task.get("error"))
                    outputs = _outputs((task.get("result") or {}).get("output_files") or [])
                    updated_at = task.get("finished_at") or task.get("started_at") or task.get("created_at") or updated_at
        elif backend == "analysis":
            if ref_id:
                analysis = getattr(self.ctx, "analysis", None)
                try:
                    live = analysis.snapshot(ref_id) if analysis else None
                    if live:
                        state = _state(live.get("state"))
                        error = self._error_message(live.get("error"))
                        updated_at = live.get("updated_at") or updated_at
                except Exception:
                    state = "unknown"
        elif backend == "generation":
            request_id = record.get("backend_request_id") or ""
            if request_id:
                if projection.get("event_type") in ("canvas_run_submission_started", "canvas_run_unknown"):
                    state = "unknown"
                try:
                    from .creation_generation_api import _request_readback
                    from .legacy_api import LegacyGateway
                    use = record["input_snapshot"]["use"]
                    readback = _request_readback(self.ctx, LegacyGateway(self.ctx), request_id, use)
                    if readback.get("state") == "known":
                        job = readback.get("job") or {}
                        ref_id = str(readback.get("job_id") or job.get("job_id") or "")
                        state = _state(job.get("state") or job.get("status"))
                        error = self._error_message(job.get("error"))
                        outputs = _outputs(job.get("outputs") or [])
                        updated_at = job.get("created_at") or updated_at
                    elif readback.get("state") == "missing":
                        state = "unknown"
                except Exception:
                    state = "unknown"
        elif backend == "creation_flow":
            try:
                from .creation_flow import CreationFlowService
                flow = CreationFlowService(self.sessions).snapshot(record["session_id"])
                state = {"waiting_confirmation": "pending_confirmation", "ready": "idle",
                         "running": "running", "blocked": "unknown", "complete": "succeeded"}.get(flow["state"], "unknown")
                updated_at = _now()
            except Exception:
                state = "unknown"
        current = self._canvas(record["session_id"], record["canvas_id"], record["project_id"])
        node = next((item for item in current["document"].get("nodes", []) if item.get("id") == record["node_id"]), None)
        upstream_digest = ""
        input_stale = current["revision"] != record["canvas_revision"]
        if node:
            _, upstream_digest = self._upstream(current, node["id"])
            input_stale = input_stale or node.get("data", {}).get("revision") != record["node_revision"] or \
                _digest({"type": node["type"], "data": node["data"]}) != record.get("node_digest")
            if record["backend_kind"] == "generation":
                try:
                    _selection, current_snapshot = self._generation_selection_snapshot(
                        record["params"], record["input_snapshot"]["use"])
                    input_stale = input_stale or _digest(current_snapshot) != record["input_snapshot"].get("model_config_digest")
                except Exception:
                    input_stale = True
            else:
                try:
                    current_plan = self._plan_inputs(record["session_id"], current, node,
                                                     record["action_kind"], record["params"])
                    input_stale = input_stale or current_plan.get("inputs") != record.get("input_snapshot")
                except SessionError:
                    input_stale = True
        return {"node_id": record["node_id"], "canvas_revision": record["canvas_revision"],
                "upstream_digest": record["upstream_digest"],
                "is_stale": not node or input_stale or upstream_digest != record["upstream_digest"],
                "action_kind": record["action_kind"], "backend_kind": backend, "ref_id": ref_id,
                "client_request_id": record["client_request_id"], "runtime_state": state,
                "error": error, "outputs": outputs, "cost_summary": record["cost_summary"],
                "updated_at": updated_at}

    @staticmethod
    def _task_state(task: dict) -> str:
        error = task.get("error") or {}
        if task.get("state") == "failed" and isinstance(error, dict) and error.get("code") == "E_INTERRUPTED":
            return "interrupted"
        return _state(task.get("state"))

    def _error_message(self, value):
        message = _error_message(value)
        return self.sessions._redact_text(message) if isinstance(message, str) else message

    def projection(self, session_id: str, canvas_id: str, project_id: str) -> dict:
        canvas = self._canvas(session_id, canvas_id, project_id)
        records = self._run_rows(session_id, canvas_id)
        latest: dict[str, dict] = {}
        for item in records:
            latest[item["node_id"]] = item
        nodes = []
        for node in canvas["document"].get("nodes", []):
            record = latest.get(node["id"])
            if record:
                nodes.append(self._live(record))
            else:
                nodes.append({"node_id": node["id"], "canvas_revision": canvas["revision"],
                    "upstream_digest": self._upstream(canvas, node["id"])[1], "is_stale": False,
                    "action_kind": None, "backend_kind": None, "ref_id": "", "client_request_id": "",
                    "runtime_state": "idle", "error": None, "outputs": [],
                    "cost_summary": {"amount": None, "currency": None, "source": "unknown", "status": "unknown"},
                    "updated_at": ""})
        return {"canvas_id": canvas_id, "project_id": project_id, "session_id": session_id,
                "canvas_revision": canvas["revision"], "nodes": nodes}

    def execute(self, session_id: str, canvas_id: str, body: dict) -> dict:
        if not isinstance(body, dict) or set(body) - {"project_id", "snapshot_id", "client_request_id", "confirmed", "confirmation_id", "digest"}:
            raise SessionError("E_CANVAS_RUN_ARGS", "execute 字段无效", 422)
        project_id = body.get("project_id")
        if project_id != session_id:
            raise SessionError("E_CANVAS_OWNER", "project_id 与 session_id 不匹配", 409)
        record = self._read_snapshot(session_id, body.get("snapshot_id"))
        if record["canvas_id"] != canvas_id or record["project_id"] != project_id:
            raise SessionError("E_CANVAS_RUN_SCOPE", "运行快照不属于当前画布", 404)
        request_id = self._request_id(body.get("client_request_id"))
        if request_id != record["client_request_id"]:
            raise SessionError("E_CANVAS_REQUEST_ID_CONFLICT", "执行请求编号与运行快照不一致", 409)
        projection = self._run_event(record)
        confirmation_id = body.get("confirmation_id") or projection.get("confirmation_id") or record.get("confirmation_id")
        confirmation_row = self.db.query_one("SELECT state,client_request_id FROM agent_session_confirmations "
            "WHERE session_id=? AND confirmation_id=? AND run_id=?",
            (session_id, confirmation_id, record["snapshot_id"])) if confirmation_id else None
        if record["backend_kind"] == "task" and confirmation_row and confirmation_row["state"] in (
                "submitting", "unknown", "approved"):
            backend_request_id = str(confirmation_row["client_request_id"] or "")
            task = self.ctx.manager.find_by_client_request(backend_request_id) if backend_request_id else None
            if task:
                state = self._task_state(task)
                self._append_event(record, "canvas_run_linked", {"confirmation_id": confirmation_id,
                    "backend_request_id": backend_request_id, "ref_id": task["task_id"], "runtime_state": state})
                live = self._live({**record, "projection": self._run_event(record)})
                return {"run_id": record["snapshot_id"], "snapshot_id": record["snapshot_id"],
                        "node_id": record["node_id"], "backend_kind": record["backend_kind"],
                        "ref_id": task["task_id"], "runtime_state": state, "replayed": True,
                        "projection": live, "client_request_id": request_id}
            self._append_event(record, "canvas_run_unknown", {"confirmation_id": confirmation_id,
                "backend_request_id": backend_request_id, "runtime_state": "unknown"})
            raise SessionError("E_CANVAS_RUN_UNKNOWN", "确认执行结果未知；只能查询原请求，不能重新派发", 409)
        if projection.get("runtime_state") in ("queued", "running", "cancelling", "succeeded", "failed", "interrupted", "cancelled"):
            existing = self._live({**record, "projection": projection})
            return {"run_id": record["snapshot_id"], "snapshot_id": record["snapshot_id"],
                    "node_id": record["node_id"], "backend_kind": record["backend_kind"],
                    "client_request_id": request_id, "ref_id": existing["ref_id"],
                    "runtime_state": existing["runtime_state"], "replayed": True,
                    "projection": existing}
        if projection.get("event_type") == "canvas_run_submission_started" or projection.get("runtime_state") == "unknown":
            raise SessionError("E_CANVAS_RUN_UNKNOWN", "提交结果未知；只能查询原请求，不能重新派发", 409)
        if body.get("confirmed") is not True:
            raise SessionError("E_CANVAS_CONFIRMATION_REQUIRED", "请先完成当前操作确认", 409)
        if record["backend_kind"] != "generation" and (not isinstance(confirmation_id, str) or not confirmation_id):
            raise SessionError("E_CANVAS_CONFIRMATION", "confirmation_id 必须来自现有确认服务", 422)
        canvas = self._canvas(session_id, canvas_id, project_id)
        node = self._node(canvas, record["node_id"])
        _, upstream_digest = self._upstream(canvas, node["id"])
        if node["data"]["revision"] != record["node_revision"] or upstream_digest != record["upstream_digest"]:
            raise SessionError("E_CANVAS_UPSTREAM_STALE", "执行节点或上游来源已变化，请重新准备", 409)
        if _digest({"type": node["type"], "data": node["data"]}) != record.get("node_digest"):
            raise SessionError("E_CANVAS_NODE_STALE", "执行节点数据已变化，请重新准备", 409)
        if record["backend_kind"] == "generation":
            return self._execute_generation(record, body, projection)
        if record["backend_kind"] == "analysis":
            analysis_id = str(record["input_snapshot"].get("analysis_id") or record.get("ref_id") or "")
            if not analysis_id:
                raise SessionError("E_CANVAS_ANALYSIS_NOT_FOUND", "参考分析 ID 不存在", 404)
            snapshot = self.ctx.analysis.snapshot(analysis_id)
            if snapshot.get("reference_asset_id") not in {item.get("asset_id") for item in
                    self.sessions.manifest(session_id).get("assets", [])}:
                raise SessionError("E_ANALYSIS_SCOPE", "参考分析不属于当前作品", 404)
            self._append_event(record, "canvas_run_linked", {"ref_id": analysis_id,
                "runtime_state": _state(snapshot.get("state")), "backend_request_id": snapshot.get("client_request_id", "")})
            live = self._live({**record, "projection": self._run_event(record)})
            return {"run_id": record["snapshot_id"], "snapshot_id": record["snapshot_id"],
                "node_id": record["node_id"], "backend_kind": "analysis", "ref_id": analysis_id,
                "runtime_state": live["runtime_state"], "replayed": True, "projection": live}
        confirmation = self.db.query_one("SELECT action,state,digest FROM agent_session_confirmations "
            "WHERE session_id=? AND confirmation_id=? AND run_id=?",
            (session_id, confirmation_id, record["snapshot_id"]))
        if not confirmation or confirmation["state"] != "pending":
            raise SessionError("E_CANVAS_CONFIRMATION", "确认记录不存在或已处理", 409)
        action_kind = record["action_kind"]
        expected_actions = {"workflow.mix": {"start_render"}, "workflow.replicate": {"start_render"},
                            "workflow.precut": {"start_render"}}
        if action_kind.startswith("gen."):
            raise SessionError("E_CANVAS_GENERATION_READY_REQUIRED",
                "生成执行需先完成 ModelHub capability 确认并返回不可变 generation request snapshot", 409)
        if confirmation["action"] not in expected_actions.get(action_kind, set()):
            raise SessionError("E_CANVAS_CONFIRMATION_ACTION", "确认动作与画布执行类型不匹配", 409)
        self._append_event(record, "canvas_run_submission_started", {"confirmation_id": confirmation_id,
                            "backend_request_id": record.get("client_request_id", ""), "runtime_state": "unknown"})
        try:
            self.sessions.confirm(session_id, confirmation_id, "approve",
                                  str(body.get("digest") or confirmation["digest"]), origin="ui",
                                  cost_confirmed=True)
        except Exception as exc:
            fresh = self.db.query_one("SELECT state,client_request_id FROM agent_session_confirmations "
                "WHERE session_id=? AND confirmation_id=?", (session_id, confirmation_id))
            backend_request_id = (fresh["client_request_id"] if fresh else "") or ""
            intent = self.db.query_one("SELECT task_id,state FROM agent_submission_intents "
                "WHERE session_id=? AND client_request_id=?", (session_id, backend_request_id)) if backend_request_id else None
            task = self.ctx.manager.find_by_client_request(backend_request_id) if backend_request_id else None
            if task:
                self._append_event(record, "canvas_run_linked", {"confirmation_id": confirmation_id,
                    "backend_request_id": backend_request_id, "ref_id": task["task_id"],
                    "runtime_state": _state(task["state"])})
            elif intent or (fresh and fresh["state"] in ("submitting", "unknown", "approved")):
                self._append_event(record, "canvas_run_unknown", {"confirmation_id": confirmation_id,
                    "backend_request_id": backend_request_id, "runtime_state": "unknown",
                    "error": {"code": "E_CANVAS_RUN_UNKNOWN", "message": "提交结果未知，请查询原任务"}})
            else:
                self._append_event(record, "canvas_run_prepare_failed", {"confirmation_id": confirmation_id,
                    "runtime_state": "pending_confirmation"})
            if intent and intent["state"] in ("pending", "unknown") or (
                    fresh and fresh["state"] in ("submitting", "unknown", "approved")):
                raise SessionError("E_CANVAS_RUN_UNKNOWN", "提交结果未知；只能查询原请求，不能重新派发", 409) from exc
            raise
        fresh = self.db.query_one("SELECT state,client_request_id FROM agent_session_confirmations "
            "WHERE session_id=? AND confirmation_id=?", (session_id, confirmation_id))
        backend_request_id = str((fresh["client_request_id"] if fresh else "") or "")
        task = self.ctx.manager.find_by_client_request(backend_request_id) if backend_request_id else None
        if task:
            self._append_event(record, "canvas_run_linked", {"confirmation_id": confirmation_id,
                "backend_request_id": backend_request_id, "ref_id": task["task_id"],
                "runtime_state": _state(task["state"])})
        else:
            self._append_event(record, "canvas_run_unknown", {"confirmation_id": confirmation_id,
                "backend_request_id": backend_request_id, "runtime_state": "unknown"})
        live = self._live({**record, "projection": self._run_event(record)})
        return {"run_id": record["snapshot_id"], "snapshot_id": record["snapshot_id"],
                "node_id": record["node_id"], "backend_kind": record["backend_kind"],
                "ref_id": live["ref_id"], "runtime_state": live["runtime_state"], "replayed": False,
                "projection": live, "client_request_id": request_id,
                "confirmation_id": confirmation_id}

    def _execute_generation(self, record: dict, body: dict, projection: dict) -> dict:
        from .creation_generation_api import (SelectionBody, SubmitBody, _capability, _claims, _current,
            _engine, _payload, _request_readback, _resolve, _token, _fingerprint, TOKEN_TTL_SECONDS)
        from .legacy_api import LegacyGateway

        params = dict(record["input_snapshot"]["params"])
        expected_use = record["input_snapshot"]["use"]
        if body.get("confirmed") is not True:
            raise SessionError("E_CANVAS_CONFIRMATION_REQUIRED", "请明确确认本次生成的模型、参数与费用", 409)
        selection_data = {"use": expected_use, "provider_id": params["provider_id"],
                          "model_id": params["model_id"], "resolution": params.get("resolution", "")}
        selection = SelectionBody.model_validate(selection_data)
        snapshot, protocol = _resolve(self.ctx, selection)
        capability = _capability(self.ctx, LegacyGateway(self.ctx), selection, snapshot, protocol)
        if (capability.get("ready") is not True
                or capability.get("provider_signature") != record["input_snapshot"].get("provider_signature")
                or _digest(snapshot) != record["input_snapshot"].get("model_config_digest")):
            raise SessionError("E_CANVAS_GENERATION_CHANGED", "模型配置或能力已变化，请重新准备并确认", 409)
        expires_at = int(datetime.now(timezone.utc).timestamp()) + TOKEN_TTL_SECONDS
        claims = {"version": 1, **{key: capability[key] for key in
                  ("use", "provider_id", "model_id", "provider_signature")}, "expires_at": expires_at,
                  "snapshot_fingerprint": _fingerprint(self.ctx, snapshot),
                  "limits": {key: capability[key] for key in
                             ("sizes", "count_min", "count_max", "count_mode", "duration_values", "duration_min",
                              "duration_max", "duration_note", "resolution_values", "default_resolution", "aspect_values")
                             if key in capability}}
        capability_token = _token(self.ctx, claims)
        payload = {key: params[key] for key in ("use", "provider_id", "model_id", "resolution", "prompt", "output",
                    "size", "count", "duration", "aspect", "reference") if key in params}
        if expected_use in ("video_i2v", "video_r2v"):
            row = self.db.query_one("SELECT record_json FROM agent_story_media_assets WHERE session_id=? AND asset_id=?",
                                    (record["session_id"], record["input_snapshot"]["reference_asset_ids"][0]))
            if not row:
                raise SessionError("E_CANVAS_GENERATION_REFERENCE", "原引用关键帧已不可用", 409)
            reference = json.loads(row["record_json"])
            if reference.get("media_kind") != "image" or reference.get("asset_role") != "keyframe" or not reference.get("path"):
                raise SessionError("E_CANVAS_GENERATION_REFERENCE", "原引用关键帧已变化", 409)
            reference_path = Path(str(reference["path"]))
            if reference_path.is_symlink() or not reference_path.is_file():
                raise SessionError("E_CANVAS_GENERATION_REFERENCE", "原引用关键帧文件不可用", 409)
            payload["reference"] = str(reference_path)
        payload.update(provider_signature=claims["provider_signature"], capability_token=capability_token,
                       confirmed=True, client_request_id=record.get("backend_request_id") or record["client_request_id"])
        try:
            from .creation_generation_api import SubmitBody as GenerationSubmitBody
            request = GenerationSubmitBody.model_validate(payload)
            generation_payload = _payload(request, claims["limits"])
            generation_payload["endpoint_snapshot"] = snapshot
            backend_request_id = str(record.get("backend_request_id") or request.client_request_id)
            readback = _request_readback(self.ctx, LegacyGateway(self.ctx), backend_request_id, request.use)
            if readback.get("state") == "known":
                backend_request_id = str(record.get("backend_request_id") or request.client_request_id)
                readback = _request_readback(self.ctx, LegacyGateway(self.ctx), backend_request_id, request.use)
                job = readback.get("job") or {}
                result = {"job_id": readback.get("job_id") or job.get("job_id"), "duplicate": True}
            else:
                if projection.get("event_type") == "canvas_run_submission_started":
                    self._append_event(record, "canvas_run_unknown", {"runtime_state": "unknown",
                        "backend_request_id": backend_request_id})
                    raise SessionError("E_CANVAS_RUN_UNKNOWN", "原生成请求状态未知；禁止重提", 409)
                _current(self.ctx, LegacyGateway(self.ctx), request, _claims(self.ctx, request))
                self._append_event(record, "canvas_run_submission_started", {
                    "backend_request_id": backend_request_id, "runtime_state": "unknown"})
                raw = _engine(LegacyGateway(self.ctx), "/api/image/jobs" if request.use == "image" else "/api/video/gen",
                              "POST", generation_payload)
                result = {"job_id": str(raw.get("job_id") or ""), "duplicate": bool(raw.get("duplicate"))}
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", result["job_id"] or ""):
                raise SessionError("E_CANVAS_GENERATION_RESPONSE", "生成接口未返回有效任务编号", 502)
        except SessionError:
            raise
        except Exception as exc:
            self._append_event(record, "canvas_run_unknown", {"runtime_state": "unknown",
                "backend_request_id": record.get("backend_request_id") or record["client_request_id"],
                "error": {"code": "E_CANVAS_RUN_UNKNOWN", "message": "提交结果未知；查询原请求后继续"}})
            raise SessionError("E_CANVAS_RUN_UNKNOWN", "生成提交结果未知；只能查询原请求，不能重新派发", 409) from exc
        self._append_event(record, "canvas_run_linked", {"backend_request_id": record.get("backend_request_id") or record["client_request_id"],
            "ref_id": result["job_id"], "runtime_state": "queued"})
        projection = self._live({**record, "projection": self._run_event(record)})
        return {"run_id": record["snapshot_id"], "snapshot_id": record["snapshot_id"],
                "node_id": record["node_id"], "backend_kind": record["backend_kind"],
                "client_request_id": record["client_request_id"], "ref_id": result["job_id"],
                "runtime_state": projection["runtime_state"], "replayed": result["duplicate"],
                "projection": projection}

    def cancel(self, session_id: str, canvas_id: str, run_id: str) -> dict:
        record = self._read_snapshot(session_id, run_id)
        if record["canvas_id"] != canvas_id:
            raise SessionError("E_CANVAS_RUN_SCOPE", "运行快照不属于当前画布", 404)
        backend = record["backend_kind"]
        live = self._live(record)
        ref_id = live["ref_id"]
        if not ref_id:
            raise SessionError("E_CANVAS_CANCEL_UNSUPPORTED", "当前运行没有可取消的后端作业", 409)
        if backend == "task":
            return {"snapshot_id": run_id, "ref_id": ref_id, "runtime_state": _state(self.ctx.manager.cancel(ref_id)["state"]),
                    "accepted": True}
        if backend == "analysis":
            return {"snapshot_id": run_id, "ref_id": ref_id,
                    "runtime_state": _state(self.ctx.analysis.cancel(ref_id)["state"]), "accepted": True}
        if backend == "generation":
            from .legacy_api import LegacyAPIError, LegacyGateway
            try:
                raw = LegacyGateway(self.ctx).request(f"/api/jobs/{ref_id}/cancel", "POST", {})
            except LegacyAPIError as exc:
                if exc.status == 404:
                    raise SessionError("E_CANVAS_CANCEL_UNSUPPORTED", "原引擎未提供该生成任务的取消能力", 409) from exc
                raise SessionError("E_CANVAS_CANCEL_FAILED", "原引擎未能确认取消状态", exc.status) from exc
            if not isinstance(raw, dict) or raw.get("ok") is not True:
                raise SessionError("E_CANVAS_CANCEL_FAILED", "原引擎未确认取消请求", 502)
            return {"snapshot_id": run_id, "ref_id": ref_id, "runtime_state": "cancelling", "accepted": True}
        raise SessionError("E_CANVAS_CANCEL_UNSUPPORTED", "当前后端类型不支持取消", 409)

    def recover(self, session_id: str, canvas_id: str, run_id: str) -> dict:
        record = self._read_snapshot(session_id, run_id)
        if record["canvas_id"] != canvas_id:
            raise SessionError("E_CANVAS_RUN_SCOPE", "运行快照不属于当前画布", 404)
        live = self._live(record)
        if record["backend_kind"] == "generation":
            from .creation_generation_api import _request_readback
            from .legacy_api import LegacyGateway
            backend_request_id = str(record.get("backend_request_id") or record["client_request_id"])
            result = _request_readback(self.ctx, LegacyGateway(self.ctx), backend_request_id,
                                       record["input_snapshot"]["use"])
            if result.get("state") == "known":
                job = result.get("job") or {}
                record["generation_job_id"] = result.get("job_id") or job.get("job_id") or ""
                record["ref_id"] = record["generation_job_id"]
                record["runtime_state"] = _state(job.get("state") or job.get("status"))
                record["outputs"] = _outputs(job.get("outputs") or [])
                record["error"] = self._error_message(job.get("error"))
                self._append_event(record, "canvas_run_recovered", {"backend_request_id": backend_request_id,
                    "ref_id": record["ref_id"], "runtime_state": record["runtime_state"],
                    "outputs": record["outputs"], "error": record["error"]})
            elif result.get("state") == "missing":
                record["runtime_state"] = "unknown"
                record["error"] = {"code": "E_CANVAS_GENERATION_MISSING", "message": "原生成任务记录已清理"}
            else:
                record["runtime_state"] = "unknown"
                self._append_event(record, "canvas_run_unknown", {"runtime_state": "unknown",
                    "backend_request_id": backend_request_id})
        else:
            record["runtime_state"] = live["runtime_state"]
            record["ref_id"] = live["ref_id"]
            record["error"] = live["error"]
            record["outputs"] = live["outputs"]
            record["updated_at"] = live["updated_at"] or _now()
        projection = self._live({**record, "projection": self._run_event(record)})
        return {"run_id": run_id, "snapshot_id": run_id, "node_id": record["node_id"],
                "client_request_id": record["client_request_id"], "ref_id": record["ref_id"],
                "backend_kind": record["backend_kind"], "runtime_state": projection["runtime_state"],
                "error": projection["error"], "outputs": projection["outputs"],
                "replayed": True, "recovered": projection["runtime_state"] not in ("unknown", "pending_confirmation"),
                "projection": projection, "message": "原任务投影已刷新"}
