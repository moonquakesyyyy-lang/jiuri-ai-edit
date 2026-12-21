/**
 * API 数据契约 (对应公共通信契约 5.2 & 5.3，严格对齐后端真实数据结构)
 */
import type { TaskOptions } from './task';

export interface CapabilityStatus {
  available: boolean;
  reason: string | null;
  [key: string]: any;
}

export interface EngineStatus {
  ffmpeg_available: boolean;
  ffprobe_available: boolean;
  ffmpeg?: string;
  ffprobe?: string;
  ffmpeg_version?: string;
  ffprobe_version?: string;
}

export interface HealthCheckResponse {
  status: string;
  app_version: string;
  api_version: string;
  desktop: boolean;
  ffmpeg_available: boolean;
  ffprobe_available: boolean;
  engine?: EngineStatus;
  capabilities: {
    mix: CapabilityStatus;
    replicate: CapabilityStatus;
    agent_plan: CapabilityStatus;
  };
  [key: string]: any;
}

export interface VideoAsset {
  /** 统一素材标识符（对齐后端 asset_id 与前端 id） */
  id: string;
  /** 后端原始素材唯一标识符 */
  asset_id: string;
  /** 本地磁盘绝对路径 */
  path: string;
  /** 文件名 */
  name: string;
  /** 时长（秒，浮点数） */
  duration: number;
  /** 兼容别名：时长（秒） */
  duration_seconds: number;
  /** 画面宽度（像素） */
  width: number;
  /** 画面高度（像素） */
  height: number;
  /** 帧率 (FPS) */
  fps: number;
  /** 文件字节大小 */
  size_bytes: number;
  /** 本地缩略图物理路径 */
  thumbnail?: string;
  /** 可在浏览器 <img> 标签直接加载的 HTTP 缩略图服务地址 (含有效签名) */
  thumbnail_url?: string;
  /** 可供工作台内嵌 <video> 标签播放的流媒体读取通道 (支持 Range 与拖拽 seek) */
  media_url?: string;
  /** 是否包含音频轨 */
  has_audio?: boolean;
  /** 视频编码格式 */
  video_codec?: string;
  /** 创建时间 */
  created_at?: string;
}

/** 参考视频自动拆分镜头结果（POST /assets/{id}/shots） */
export interface DetectShotsResponse {
  asset_id: string;
  /** scene：按画面切换检测；interval：没检测到切点或检测失败，按固定间隔 */
  method: 'scene' | 'interval';
  /** interval 时说明原因 */
  note: string;
  duration: number;
  cut_count: number;
  detector?: string;
  threshold?: number;
  min_shot_seconds?: number;
  max_shot_seconds?: number;
  shots: { start: number; end: number; source?: 'start' | 'detected' | 'duration_split' | 'fixed_interval' }[];
}

export interface AssetQuality {
  asset_id: string;
  analyzer_version: string;
  cache_key: string;
  sample_count: number;
  blur_score: number | null;
  brightness_score?: number | null;
  black_frame_ratio: number;
  blur_analysis_available?: boolean;
  black_analysis_available?: boolean;
  brightness_analysis_available?: boolean;
  width: number;
  height: number;
  aspect_ratio: number | null;
  fps: number;
  has_audio: boolean;
  warnings: string[];
  duration_ms: number;
  cached?: boolean;
  error?: { code: string; message: string; detail?: string };
}

export interface ImportErrorItem {
  path: string;
  code: string;
  message: string;
}

export interface ImportAssetsResponse {
  items: VideoAsset[];
  errors: ImportErrorItem[];
}

export interface LLMSettings {
  base_url: string;
  model: string;
  api_key?: string;
  api_key_set?: boolean;
  api_key_masked?: string;
  timeout_seconds?: number;
  clear_api_key?: boolean;
}

// ---------------- 模型配置中心（服务商 + 显式协议 + 用途分配） ----------------

/** 用途：对话 / 看图 / 配音 / 文生视频 / 图生视频 / 参考生视频。 */
export type ModelUse = 'chat' | 'vision' | 'tts' | 'video_t2v' | 'video_i2v' | 'video_r2v' | 'image';

export interface HubModel {
  id: string;
  /** 这个模型能承担哪些用途（拉取时按名字猜，用户可改）。 */
  kinds: ModelUse[];
  /** 模型级接口协议；旧档案为空时沿用服务商默认协议。 */
  protocol?: string;
  /** 厂商已公布停用日期的常见模型：只在预设清单里出现，不跟着保存进档案。 */
  deprecated?: { until: string; note?: string };
}

export interface HubProvider {
  original_id?: string;
  /** Editor-only snapshot used to prevent reusing stored credentials after endpoint changes. */
  original_base_url?: string;
  original_protocol?: string;
  /** 用户起的标识：小写字母开头，只能有小写字母、数字、连字符。 */
  id: string;
  name: string;
  base_url: string;
  /** 用户显式选的接口协议；程序不会因为地址陌生而改它。 */
  protocol: string;
  /** 这个服务商拉模型列表用哪种接口；auto = 跟随服务商协议。 */
  list_models?: boolean;
  list_protocol?: string;
  api_key?: string;
  api_key_set?: boolean;
  api_key_masked?: string;
  api_key2?: string;
  api_key2_set?: boolean;
  api_key2_masked?: string;
  clear_api_key?: boolean;
  clear_api_key2?: boolean;
  models: HubModel[];
}

export interface HubProtocol {
  id: string;
  label: string;
  hint: string;
  uses: ModelUse[];
  list_models: boolean;
  list_optional?: boolean;
  list_header?: string;
  base_example: string;
  key_label?: string;
  key2_label?: string;
  needs_base?: boolean;
  needs_key?: boolean;
  /** false = 按音色合成，没有模型名（阿里 NLS / 腾讯 TC3 / 本机语音）。 */
  needs_model?: boolean;
}

export interface HubAssignment {
  provider: string;
  model: string;
  voice?: string;
}

export interface ModelHub {
  providers: HubProvider[];
  assignments: Partial<Record<ModelUse, HubAssignment>>;
  uses: { id: ModelUse; label: string }[];
  protocols: HubProtocol[];
  presets: Record<string, HubModel[]>;
  migrated?: boolean;
  /** 保存回包：原引擎是否在线、哪些链路已写入。 */
  attached?: boolean;
  written?: string[];
}

export interface HubFetchResult {
  models: HubModel[];
  presets: HubModel[];
  error: string | null;
}

/** 视频（视觉）大模型：参考片深度拆解逐镜看图用。 */
export interface VLMSettings {
  base_url: string;
  model: string;
  api_key?: string;
  api_key_set?: boolean;
  api_key_masked?: string;
  /** both = 视频+关键帧；frames = 只送关键帧；video = 只送视频。 */
  media?: 'both' | 'frames' | 'video';
  timeout_seconds?: number;
  clear_api_key?: boolean;
}

/** 配音（TTS）大模型：真正落盘到原引擎的配音档案。 */
export interface TTSSettings {
  provider: 'ali' | 'bailian' | 'tencent' | 'minimax' | 'openai' | 'crun' | 'sapi';
  base_url: string;
  model: string;
  voice: string;
  api_key?: string;
  api_key_set?: boolean;
  api_key_masked?: string;
  /** 第二凭据：腾讯 SecretKey / 阿里 AccessToken 之类，多数服务商留空。 */
  api_key2?: string;
  api_key2_set?: boolean;
  api_key2_masked?: string;
  timeout_seconds?: number;
  clear_api_key?: boolean;
  clear_api_key2?: boolean;
  /** 写入原引擎后的档案名。 */
  profile?: string;
  /**
   * 用户填的服务商名被程序改写时，这里留着原值（如填了 `my-relay`，实际按 openai 走）。
   * 界面要把它显示出来 —— 「我明明填的是 X，怎么变成 Y 了」必须能解释，不能悄悄改。
   */
  provider_normalized_from?: string;
}

/** 配音连通检查结果（不真发合成请求，避免按字符计费）。 */
export interface TTSProbeResult {
  ok: boolean;
  profile?: string;
  provider_name?: string;
  protocol?: string;
  endpoint?: string;
  model?: string;
  note?: string;
  error_message?: string;
}

/** 视频生成大模型：真正出片（与 vlm 的"看图"是两件事）。 */
export interface VideoSettings {
  provider: 'minimax' | 'minimax_v2' | 'dashscope' | 'siliconflow' | 'crun';
  base_url: string;
  /** 通用模型名；三条角色留空时用它。 */
  model: string;
  /** 三条角色各自的模型名（同服务商下常是三个不同模型）。 */
  t2v_model: string;
  i2v_model: string;
  r2v_model: string;
  default_duration?: number;
  resolution?: string;
  aspect_ratio?: string;
  timeout_seconds?: number;
  api_key?: string;
  api_key_set?: boolean;
  api_key_masked?: string;
  clear_api_key?: boolean;
  /** 写入原引擎后的三条档案名。 */
  profiles?: Record<string, string>;
  /** 用户填的服务商名被程序改写时留着原值；界面要显示出来，不能悄悄改。 */
  provider_normalized_from?: string;
}

/** 视频档案解析结果（不真发单，出片是按秒计费的）。 */
export interface VideoProbeResult {
  ok: boolean;
  role?: string;
  profile?: string;
  provider_name?: string;
  protocol?: string;
  endpoint?: string;
  model?: string;
  note?: string;
  error_message?: string;
}

export interface AppSettings {
  schema_version?: number;
  output_dir: string;
  ffmpeg_dir: string;
  theme: 'dark' | 'light' | 'system';
  llm: LLMSettings;
  vlm?: VLMSettings;
  tts?: TTSSettings;
  video?: VideoSettings;
  limits?: {
    max_outputs: number;
    max_segments: number;
    max_target_seconds: number;
    event_buffer: number;
  };
}

export interface LegacyServiceInfo {
  available: boolean;
  url?: string;
  /** 原工作台入口：带一次会话换取，装载后旧页面自身的 fetch 才不会被 401。 */
  workbench_url?: string;
  session_auth?: boolean;
  port?: number;
  status: 'idle' | 'starting' | 'running' | 'error' | 'stopped';
  version?: string;
  /** 原引擎（sourceVersion）：`legacy/status` 原样转发的上游版本号 */
  source_version?: string;
  /** 兼容层版本（compatLayerVersion）：由 desktop/legacy_supervisor.py 提供 */
  compat_layer_version?: string;
  module_count?: number;
  modules?: string[];
  error?: string;
}

export interface LegacyModuleItem {
  id: string;
  name: string;
  desc: string;
  category: 'edit' | 'convert' | 'graphics' | 'ai' | 'audio';
  groupCount: number;
}

export interface AIConnectionTestResult {
  ok: boolean;
  latency_ms?: number;
  response_text?: string;
  model?: string;
  error_message?: string;
  status_code?: number;
}

export interface AgentPlanRequest {
  idea: string;
  video_dir?: string;
  save_dir?: string;
  target_sec?: number;
  ratio?: string;
  voice?: string;
  provider_tts?: string;
  music_mode?: string;
  variants?: number;
  material_source?: 'local' | 'stock' | 'auto';
  reference_video?: string;
}

export interface AgentPlanScene {
  index: number;
  duration: number;
  title: string;
  voiceover: string;
  visual_intent: string;
  recommended_effect?: string;
  source_asset?: string;
}

export interface AgentPlanData {
  plan_id: string;
  idea: string;
  title: string;
  rationale: string;
  total_duration_seconds: number;
  scenes: AgentPlanScene[];
  bgm_mood?: string;
  pacing?: string;
  created_at?: string;
}

export interface HypitStatusResponse {
  ok: boolean;
  enabled: boolean;
  reason?: string;
  capabilities?: Record<string, any>;
  verification_scope?: string;
  vendor_present?: boolean;
}

export interface HypitDraftValidateRequest {
  draft_id: string;
  bundle: Record<string, any>;
  task_id?: string;
}

export interface HypitDraftValidateResponse {
  ok: boolean;
  accepted: boolean;
  compile_verified?: boolean;
  draft_ref?: string;
  registry?: {
    published: boolean;
    reason?: string;
    draft_ref?: string;
  };
  error?: string;
}

// ---------------- Hypit 主力化（P5 前端，契约 §2.1 / §3.1） ----------------

/** 三套内置模板，取值与后端白名单一致（枚举之外一律 422）。 */
export type HypitTemplateId = 'koubo' | 'ranking' | 'street';

/** 浏览器自检明细（P1 产出）：`false` 时 `code` 一般是 `E_HYPIT_BROWSER_ACL`。 */
export interface HypitBrowserHealth {
  ok: boolean;
  code?: string | null;
  detail?: string | null;
}

/**
 * `GET /api/v1/hypit/health`（P1 自检结果）。
 * 老后端没有这个路由，前端必须能 catch 后优雅退回 `getHypitStatus()`。
 */
export interface HypitHealthResponse {
  ok: boolean;
  enabled: boolean;
  reason?: string | null;
  /** 总体失败码，多数情况等于 `browser.code` 或运行时错误码 */
  code?: string | null;
  browser?: HypitBrowserHealth | null;
  runtime?: { ok?: boolean; missing?: string[]; detail?: string | null } | null;
  [key: string]: unknown;
}

/**
 * 页面顶部黄条用的统一判定结果：`health` 与 `status` 合并后的结论。
 * 由 `apiClient.resolveHypitAvailability()` 产出，**永远不会抛错**（黄条必须能渲染）。
 */
export interface HypitAvailability {
  /** 能不能按 Hypit 路线出片（运行时 + 浏览器自检 + 执行开关三者都过） */
  ok: boolean;
  enabled: boolean;
  /** 不可用的中文原因；`ok=true` 时为空串 */
  reason: string;
  /** 失败码（`E_HYPIT_*`），拿不到就是 null */
  code: string | null;
  browser: HypitBrowserHealth | null;
  /** health 接口是否真的存在（false = 老后端，只有 status 的粗结论） */
  healthAvailable: boolean;
}

/** `inputs.hypit` 白名单（fail closed：出现其它键后端 422）。 */
export interface HypitReplicateHypitInput {
  template_id: HypitTemplateId;
  /** 模板占位替换，≤20 键；键名 `[A-Za-z0-9_]{1,32}`，值 str ≤200 字符 */
  replace: Record<string, string>;
  /** 可空；给了就跳过 Agent 生成直接 validate（≤256 KiB） */
  draft_bundle?: Record<string, unknown> | null;
}

/**
 * `POST /api/v1/tasks` 的 Hypit 变体：`type=hypit_replicate` 时**不要求** `shot_mapping`，
 * 但 `asset_ids` 至少 1 个（契约 §2.1）。`inputs.hypit` 里 `draft_bundle` 传 dict 或 null，
 * **不要**传字符串化后的 JSON 字符串（后端按 dict 校验，序列化 ≤256 KiB）。
 *
 * 结构上是 `CreateTaskPayload` 的同构变体（`shot_mapping` 换成 `hypit`），所以可以
 * 直接交给 `apiClient.createTask()` —— 同一个端点、同一条路径，不另开接口。
 */
export interface HypitReplicateTaskPayload {
  schema_version: 1;
  client_request_id: string;
  type: 'hypit_replicate';
  inputs: {
    asset_ids: string[];
    reference_asset_id: string | null;
    hypit: HypitReplicateHypitInput;
  };
  options: TaskOptions;
  output_dir: string;
}

/** `hypit_replicate` 任务事件里的 `stage` 取值（契约 §2.2），前端按此映射中文文案。 */
export type HypitStage =
  | 'starting'
  | 'hypit-validate'
  | 'hypit-preflight'
  | 'hypit-approve'
  | 'hypit-submit'
  | 'hypit-observe'
  | 'hypit-sync'
  | 'publishing';

// ---------------- Hypit 费用与付费能力（/api/v1/hypit/cost|providers） ----------------

/**
 * 费用明细的一行。`kind` 由后端给（如 `local` / `cloud`），前端只用它决定
 * 「本地渲染」这类中性说明，不做价格计算。
 */
export interface HypitCostBreakdownItem {
  item: string;
  cost: number;
  kind?: string;
}

/**
 * `GET /api/v1/hypit/cost/estimate?template_id=xxx` 的响应（P4）。
 *
 * 价格**只认后端**：`total` 是唯一金额来源，前端不写死 0；
 * `billable=false` 表示这一单不会产生任何云服务费用。
 */
export interface HypitCostEstimateResponse {
  currency: string;
  total: number;
  billable: boolean;
  breakdown: HypitCostBreakdownItem[];
  paid_providers: string[];
  note?: string;
  template_id?: string;
}

/**
 * 一个可选的付费生成模型。**只有展示信息**：不带 path / 密钥 / 端点，
 * 后端也不该回这些字段（P4 契约：响应里不应有路径与密钥）。
 */
export interface HypitProviderItem {
  id: string;
  name: string;
  kind?: string;
  enabled?: boolean;
  configured?: boolean;
  /** 一句话说明它干什么、大概什么价 */
  cost_hint?: string;
}

/**
 * `GET /api/v1/hypit/providers` 的响应（P4，只读）。
 * `enabled=false` 时设置页只显示「未启用」+ `reason`，不给可点的假开关。
 */
export interface HypitProvidersResponse {
  enabled: boolean;
  configured: boolean;
  items: HypitProviderItem[];
  reason?: string;
}

export interface AgentStatus {
  ready: boolean;
  configured: boolean;
  reason?: string | null;
  /** 出方案用到、但没有可用档案的角色（后端 legacy_api.agent_status） */
  missing_roles?: Array<{ role: string; label: string; profile: string; problem?: string }>;
}

export interface AgentJob {
  id: string;
  status: 'queued' | 'running' | 'done' | 'error' | 'cancelled' | 'interrupted';
  result?: { plan_id?: string; [key: string]: unknown } | null;
  log_tail?: string[] | string;
  outputs?: string[];
  error?: string | null;
}

// ---------------- 模型档案（/api/v1/models/*） ----------------
/**
 * 一次候选探测的结果（契约 §3 attempts）。
 * `url` 已由后端脱敏（去掉 key/token 类查询参数）。
 */
export interface ProbeAttempt {
  url: string;
  http_status?: number | null;
  content_type?: string;
  /** html / empty / non_json / 404 / ok 之类的后端判定 */
  verdict?: string;
}

export interface ModelProfile {
  name: string;
  provider: string;
  base_url: string;
  api_path: string;
  model: string;
  image_model?: string;
  has_key: boolean;
  key_masked: string;
  key_url?: string;
  needs_key: boolean;
  /** 后端记录的探测结论，null/缺省 = 从未测试（契约 §8.4） */
  tested?: boolean | null;
  /** 最近一次探测时间（ISO 字符串） */
  tested_at?: string;
  /** 「已验证 + 证据」风格的探测证据（沿用 v2_role_bindings 的字段习惯） */
  test_evidence?: ModelTestEvidence;
  /** 兼容旧后端：code / request_url / resolved_base_url 平铺时的兜底读取 */
  test_code?: string;
  resolved_base_url?: string;
  request_url?: string;
}

/** 一次探测留下的证据：错误码 + 地址 + 状态 + 候选轨迹。 */
export interface ModelTestEvidence {
  code?: string;
  message?: string;
  http_status?: number | null;
  content_type?: string;
  request_url?: string;
  resolved_base_url?: string;
  request_id?: string;
  attempts?: ProbeAttempt[];
  tested_at?: string;
  latency_ms?: number;
}

export interface ModelPreset {
  id: string;
  label: string;
  base_url: string;
  model: string;
  api_path: string;
}

export interface ModelsListResponse {
  ok: boolean;
  attached: boolean;
  reason?: string;
  profiles: ModelProfile[];
  active: string;
  roles: Record<string, string>;
  role_labels?: Record<string, string>;
  presets: ModelPreset[];
}

export interface ModelSaveRequest {
  name: string;
  provider?: string;
  base_url?: string;
  model?: string;
  api_path?: string;
  api_key?: string;
  activate?: boolean;
  /**
   * 同名档案是否覆盖。后端对「同名且未带 overwrite」返回 409，避免「新建 A」静默
   * 换掉「原来的 A」；编辑已有档案时必须显式 true，否则每次保存都会被 409 拦住。
   */
  overwrite?: boolean;
}

/**
 * 探测请求（契约 §2）。字段与 `/api/ai/probe` 一一对应，
 * 前端只做透传，不再自行拼 `/chat/completions`。
 */
export interface ModelProbeRequest {
  /** 档案名：用于取存量密钥与兜底字段 */
  profile?: string;
  profile_name?: string;
  provider?: string;
  base_url?: string;
  api_path?: string;
  model?: string;
  /** 临时密钥：测试用，不落盘；空或 *** 时用档案已存密钥 */
  api_key?: string;
  prompt?: string;
  timeout_seconds?: number;
  resolve_path?: boolean;
  probe_capabilities?: boolean;
}

/**
 * 探测响应（契约 §3 / §6 / §8.4）。
 * 契约字段全部按可选处理：旧后端只回 ok/model/message/latency_ms，
 * 前端不得因为缺字段而崩溃，只是少显示几行诊断。
 */
export interface ModelTestResponse {
  ok: boolean;
  /** 契约 §6 错误码：ok / E_BAD_URL / E_NO_KEY / E_AUTH / E_FORBIDDEN /
   *  E_NOT_FOUND / E_RATE_LIMIT / E_SERVER / E_TIMEOUT / E_DNS / E_TLS /
   *  E_NON_JSON / E_EMPTY / E_SHAPE / E_SDK / E_ENGINE */
  code?: string;
  profile?: string;
  model?: string;
  message?: string;
  latency_ms?: number;
  http_status?: number | null;
  content_type?: string;
  request_url?: string;
  resolved_base_url?: string;
  request_id?: string;
  reply?: string;
  attempts?: ProbeAttempt[];
  capabilities?: { chat?: boolean | null; json?: boolean | null; tools?: boolean | null };
  /** 测试成功后应落库的结论；后端写入后 models/list 也会带 */
  tested?: boolean;
  tested_at?: string;
}

// ---------------- 混剪音频处理（/api/v1/remix/audio/*） ----------------
export interface AudioPreset {
  id: string;
  label: string;
  loudness_lufs: number;
  duck_bgm: boolean;
  duck_db: number;
  validate_voice: boolean;
  desc?: string;
}

export interface AudioSilenceSegment {
  start: number;
  end: number;
  duration: number;
}

export interface AudioProcessedItem {
  input: string;
  output: string;
  duration: number;
  has_video: boolean;
  loudness_before: number | null;
  loudness_after: number | null;
  duck_applied: boolean;
  duck_db: number;
  duck_mode: string;
  silence_segments: AudioSilenceSegment[];
  silence_total: number;
  size_bytes: number;
}

export interface AudioProcessRequest {
  input_paths: string[];
  output_dir?: string;
  preset?: string;
  normalize?: boolean;
  target_lufs?: number;
  duck_bgm?: boolean;
  duck_level?: number;
  bgm_path?: string;
  validate_voice?: boolean;
  sample_rate?: number;
  channels?: number;
  voice_silence_db?: number;
  voice_min_silence_s?: number;
}

export interface AudioProcessResponse {
  ok: boolean;
  output_dir: string;
  applied: Record<string, unknown>;
  processed: AudioProcessedItem[];
  failed: Array<{ input: string; code: string; message: string; detail?: string }>;
  total: number;
  done: number;
}
