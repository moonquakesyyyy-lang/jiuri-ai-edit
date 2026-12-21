/**
 * 参考片深度拆解（`jiuri.reference_analysis.v1`）前端契约。
 *
 * 唯一契约来源（后端，只读，前端不改）：
 * - `backend/jiuri/analysis_api.py`：全部 HTTP 接口与返回包装（`{analysis: ...}` / 裸结果）；
 * - `backend/jiuri/analysis/schema.py`：状态枚举、降级码、制作方式枚举；
 * - `backend/jiuri/analysis/adapter.py`：标准结果与逐镜字段的真实形状。
 *
 * 三条纪律（和后端一致的底线）：
 * 1. **五态必须分开**：`succeeded` / `partial` / `failed` / `cancelled` 是四件不同的事，
 *    再加上"有待人工确认的镜头"这一独立标记。把 `partial` 画成"成功"是欺骗用户。
 * 2. **不显示任何本地路径**。后端能力探测响应里带了 `source_root` / `models_dir` /
 *    `python` / `ffmpeg` 这些绝对路径字段，本文件**故意不声明**它们：前端不读、不显示。
 * 3. **预览图只走签名相对地址**，由前端拼 `apiBaseUrl`；拼不出来就显示占位，不破图。
 *
 * 本文件只放"契约 + 展示映射 + 纯格式化"，不放状态机逻辑（那些在 analysis-store.ts）。
 */
import type { ShotMappingItem } from './task';

/** 标准结果 schema 标识。与后端 `schema.SCHEMA` 一致，不兼容就拒绝渲染。 */
export const ANALYSIS_SCHEMA = 'jiuri.reference_analysis.v1';

/** 分析任务状态。与后端 `schema.STATES` 一一对应。 */
export type AnalysisState =
  | 'queued'
  | 'running'
  | 'cancelling'
  | 'succeeded'
  | 'partial'
  | 'failed'
  | 'cancelled';

/** 终态：轮询到这里必须停。 */
export const ANALYSIS_TERMINAL_STATES: readonly AnalysisState[] = [
  'succeeded',
  'partial',
  'failed',
  'cancelled',
];

/**
 * 状态中文名。**`partial` 不写成"成功"**：它表示"有结果但有降级"，
 * 用户据此决定要不要重新分析（比如打开视觉模型）。
 */
export const ANALYSIS_STATE_LABELS: Record<AnalysisState, string> = {
  queued: '排队中',
  running: '分析中',
  cancelling: '正在取消',
  succeeded: '分析完成',
  partial: '分析完成（有降级）',
  failed: '分析失败',
  cancelled: '已取消',
};

/** 阶段中文名。后端 `stage` 是稳定英文串，前端按表翻译。 */
export const ANALYSIS_STAGE_LABELS: Record<string, string> = {
  queued: '排队中',
  starting: '准备分析器',
  probing: '读取视频信息',
  analyzing: '逐镜分析',
  adapting: '整理标准结果',
  done: '已完成',
  cancelled: '已取消',
  cancelling: '正在取消',
  failed: '失败',
  interrupted: '服务重启中断',
};

/**
 * 逐镜"为什么要人工确认"的中文原因。
 * 后端 `confirmation_reasons` 给的是稳定英文码（见 `adapter._confirmation_reasons`），
 * 文案由前端映射；未知码原样展示，不吞掉。
 */
export const CONFIRMATION_REASON_LABELS: Record<string, string> = {
  confidence_below_threshold: '置信度偏低',
  upstream_uncertain: '上游标记不确定',
  readers_disagree: '多种判断不一致',
  unknown_label: '制作方式未识别',
  no_visual_model: '缺少本镜看图证据',
  visual_text_incomplete: '看图结果缺少具体描述',
  shots_suspicious: '切点可能整片漏检',
};

/** 制作方式分组 → 复刻策略说明（与后端 `_STRATEGY_ZH` 同义，只用于提示语）。 */
export const PRODUCTION_GROUP_LABELS: Record<string, string> = {
  film: '实拍',
  generate: '需要生成',
  render: '代码重建',
  static: '静态图重建',
  unknown: '待确认',
};

/** 画面维度里常见字段 → 中文标签。上游 `aspects[*].result` 的键是英文，值是中文。 */
export const ASPECT_KEY_LABELS: Record<string, string> = {
  shot_size: '景别',
  size: '景别',
  framing: '构图',
  composition: '构图',
  subject: '主体',
  support: '机位',
  support_zh: '机位',
  movement: '运镜',
  movement_zh: '运镜',
  move: '运镜',
  motion: '运镜',
  angle: '角度',
  angle_zh: '角度',
  height: '机位高度',
  height_zh: '机位高度',
  lens: '镜头',
  stabilization: '稳定方式',
  quality: '光质',
  quality_zh: '光质',
  direction: '光位',
  direction_zh: '光位',
  contrast: '对比',
  mood: '氛围',
  mood_zh: '氛围',
  tone: '色调',
  temperature: '色温',
  tempo: '节奏',
  tempo_zh: '节奏',
  rhythm: '节奏',
  pacing: '节奏',
  cut: '剪辑',
};

/** 各画面维度在界面上的标题。 */
export const ASPECT_TITLES: Record<string, string> = {
  framing: '景别',
  camera: '机位/运镜',
  lighting: '打光',
  grade: '调色',
  editing: '剪辑',
};

// ---------------------------------------------------------------------------
// 能力探测
// ---------------------------------------------------------------------------
export interface AnalysisCapabilityMode {
  available?: boolean;
  note?: string;
}

/**
 * `GET /api/v1/analyses/capability` 的可用部分（2026-11-03 定稿结构）。
 *
 * 纪律：这里**没有任何路径字段**。后端已把 `source_root` / `models_dir` 删掉，
 * `source` 与 `ffmpeg` 都是枚举（`env`/`bundled`、`system`/`bundled`），`python` 是版本号。
 * 前端只按枚举显示"随包 / 系统"，绝不拼路径。
 */
export interface AnalysisCapability {
  /** 依赖齐不齐。`false` → 整个深度拆解不可用（按钮禁用 + 原文 reason）。 */
  available: boolean;
  /** 分析器能不能真跑。`false` → 只能做离线分析，视觉模型勾选框必须禁用。 */
  ready: boolean;
  /** python 版本号（如 `3.12.10`），不是路径。 */
  python?: string;
  /** 分析器来源枚举：`env`（开发环境自带）/ `bundled`（随包）。 */
  source?: 'env' | 'bundled' | string;
  /** 人脸模型是否已预置。未预置 ⇒ 首次分析会联网下载。 */
  models_prepared?: boolean;
  vlm_configured?: boolean;
  missing_modules?: string[];
  optional_missing?: string[];
  /** ffmpeg 来源枚举：`system` / `bundled`，不是路径。 */
  ffmpeg?: 'system' | 'bundled' | string;
  /** ffmpeg 能否写入工作目录。`false` = 真实故障（不是可重试的软错误），直接禁用整块功能。 */
  ffmpeg_write_ok?: boolean;
  /** 分析器版本（不是路径，可以显示）。 */
  version?: string;
  /** 不可用/降级原因，**原文展示**，前端不自己编文案。 */
  reason?: string;
  modes?: {
    offline?: AnalysisCapabilityMode;
    vlm?: AnalysisCapabilityMode;
  };
}

/** 分析器来源枚举 → 中文（未知值不显示，绝不把原值当路径展示）。 */
export const ANALYZER_SOURCE_LABELS: Record<string, string> = {
  env: '开发环境自带',
  bundled: '随包',
};

/** ffmpeg 来源枚举 → 中文。 */
export const FFMPEG_SOURCE_LABELS: Record<string, string> = {
  system: '系统 ffmpeg',
  bundled: '随包 ffmpeg',
};

// ---------------------------------------------------------------------------
// 任务元数据（GET /analyses/{id}）
// ---------------------------------------------------------------------------
export interface AnalysisDegradation {
  code?: string;
  message?: string;
  detail?: string;
}

export interface AnalysisErrorInfo {
  code?: string;
  message?: string;
  detail?: string;
}

export interface AnalysisModeUsed {
  vlm?: boolean;
  ocr?: boolean;
  packaging?: boolean;
  stems?: boolean;
  workers?: number;
  engine?: string;
}

export interface AnalysisSummaryBrief {
  verdict?: string;
  shot_count?: number;
  confidence?: number;
  pending_shots?: number;
}

/** 分析任务元数据。不含任何真实物理路径（后端 `_public` 已剔除目录字段）。 */
export interface AnalysisMeta {
  analysis_id: string;
  client_request_id?: string;
  reference_asset_id?: string;
  reference_name?: string;
  reference_duration?: number;
  state: AnalysisState;
  stage?: string;
  progress?: number | null;
  message?: string;
  mode?: AnalysisModeUsed;
  created_at?: string;
  started_at?: string | null;
  finished_at?: string | null;
  updated_at?: string;
  error?: AnalysisErrorInfo | null;
  degradations?: AnalysisDegradation[];
  /** `GET /analyses/{id}` 用这个名字 */
  summary_brief?: AnalysisSummaryBrief;
  /**
   * `GET /analyses`（列表）里这项的叫法。
   * 后端列表接口只给摘要、不给 stage/progress（`store.list_analyses`），
   * 两处字段名不同，前端两个都认，避免历史下拉框的镜头数永远是 0。
   */
  summary?: AnalysisSummaryBrief;
  /** 列表接口只给降级码，不给逐条说明 */
  degradation_codes?: string[];
  elapsed_seconds?: number;
}

// ---------------------------------------------------------------------------
// 标准结果（GET /analyses/{id}/result）
// ---------------------------------------------------------------------------
export type AnalysisAspectValue = string | number | boolean;
/** `aspects[*].result` 是上游人话化结论，键不固定：按普通字典处理，缺就缺。 */
export type AnalysisAspectFields = Record<string, AnalysisAspectValue>;

export interface AnalysisMotion {
  temporal_family?: string;
  zoom_per_s?: number;
  pan_px_per_s?: number;
  pan_dir_deg?: number;
  rot_deg_per_s?: number;
}

export interface AnalysisVisual {
  framing?: AnalysisAspectFields;
  camera?: AnalysisAspectFields;
  lighting?: AnalysisAspectFields;
  grade?: AnalysisAspectFields;
  editing?: AnalysisAspectFields;
  motion?: AnalysisMotion;
  faces?: number;
}

export interface AnalysisOverlayLayer {
  kind?: string;
  kind_zh?: string;
  texts?: string[];
  bbox?: number[];
}

export interface AnalysisOverlay {
  layers?: AnalysisOverlayLayer[];
  kinds?: string[];
  text_coverage?: number;
}

export interface AnalysisMaterialItem {
  kind?: string;
  kind_zh?: string;
  region?: string;
  real_material?: boolean;
  description?: string;
}

export interface AnalysisMaterialReference {
  kind?: string;
  kind_zh?: string;
  description?: string;
}

export interface AnalysisMaterial {
  origin?: string;
  origin_zh?: string;
  has_real_material?: boolean;
  items?: AnalysisMaterialItem[];
  references?: AnalysisMaterialReference[];
}

export interface AnalysisProduction {
  label?: string;
  label_zh?: string;
  group?: string;
  confidence?: number;
  /** deterministic（纯像素统计）/ fused（与视觉模型融合）/ user（用户纠正） */
  decided_by?: string;
  evidence?: string[];
  uncertain?: string | null;
  disputed?: string | null;
  label_probs?: Record<string, number>;
}

export interface AnalysisReplicationHint {
  executor?: string;
  rule?: string;
  route?: string[];
  note?: string;
  generation_type?: string | null;
  suggested_seconds?: number | null;
  needs_split?: boolean;
  video_prompt?: string;
  image_prompt?: string;
  prompt_source?: string;
}

/** 预览图：`urls` 是后端补的签名**相对**地址；`sheet/first/last` 是相对引用。 */
export interface AnalysisPreview {
  sheet?: string;
  first?: string;
  last?: string;
  urls?: {
    sheet?: string;
    first?: string;
    last?: string;
  };
}

export interface AnalysisShot {
  shot_id: string;
  index?: number;
  start: number;
  end: number;
  duration?: number;
  description?: string;
  visual_evidence?: {
    observed?: boolean;
    source?: 'review' | 'vlm' | 'deterministic';
    description_available?: boolean;
  };
  transition_in?: string;
  production?: AnalysisProduction;
  visual?: AnalysisVisual;
  overlay?: AnalysisOverlay;
  material?: AnalysisMaterial;
  verdict?: string;
  replication_hint?: AnalysisReplicationHint;
  preview?: AnalysisPreview;
  needs_confirmation?: boolean;
  confirmation_reasons?: string[];
}

export interface AnalysisConfirmationSummary {
  pending_shots?: number;
  total_shots?: number;
  threshold?: number;
  confirmed?: boolean;
  confirmed_shot_ids?: string[];
  adopted_count?: number;
}

export interface AnalysisSource {
  filename?: string;
  duration?: number;
  width?: number;
  height?: number;
  fps?: number;
  aspect_ratio?: string;
  vcodec?: string;
  has_audio?: boolean;
}

export interface AnalysisProductionMixItem {
  label?: string;
  label_zh?: string;
  seconds?: number;
  ratio?: number;
}

export interface AnalysisSummary {
  verdict?: string;
  shot_count?: number;
  avg_shot_seconds?: number;
  confidence?: number;
  pacing?: string;
  hook?: string;
  production_mix?: AnalysisProductionMixItem[];
  overlay_kinds?: string[];
  aspects?: string[];
  packaging?: string[];
  vlm_note?: string;
}

export interface AnalysisArtifactEntry {
  path?: string;
  url?: string;
}

export interface AnalysisTimelineIssue {
  level?: string;
  code?: string;
  message?: string;
}

export interface AnalysisTextCue {
  start: number;
  end: number;
  kind?: string;
  kind_zh?: string;
  text: string;
}

export interface AnalysisResult {
  schema?: string;
  schema_version?: number;
  analysis_id?: string;
  reference_asset_id?: string;
  state?: AnalysisState;
  analyzer?: {
    name?: string;
    version?: string;
    commit?: string;
    upstream_schema?: string;
    mode?: AnalysisModeUsed;
    elapsed_seconds?: number;
    visual_coverage?: {
      observed_shots: number;
      total_shots: number;
      described_shots: number;
      status?: string;
    };
  };
  source?: AnalysisSource;
  summary?: AnalysisSummary;
  packaging?: {
    present?: boolean;
    text_cues?: AnalysisTextCue[];
    summary?: string[];
  };
  shots?: AnalysisShot[];
  confirmation?: AnalysisConfirmationSummary;
  degradations?: AnalysisDegradation[];
  artifacts?: Record<string, AnalysisArtifactEntry>;
  timeline_issues?: AnalysisTimelineIssue[];
  created_at?: string;
}

// ---------------------------------------------------------------------------
// 确认
// ---------------------------------------------------------------------------
/** 用户可改的采用区间（秒）。 */
export interface AnalysisShotRange {
  start: number;
  end: number;
}

export interface ConfirmAdoptedShot {
  shot_id: string;
  reference_start_seconds: number;
  reference_end_seconds: number;
}

/** `POST /analyses/{id}/confirm` 的请求体（字段名与后端 `store.write_confirmation` 一致）。 */
export interface ConfirmRequestPayload {
  confirmed_shot_ids: string[];
  adopted_shots: ConfirmAdoptedShot[];
}

export interface AnalysisConfirmationRecord {
  schema?: string;
  analysis_id?: string;
  confirmed_shot_ids?: string[];
  adopted_shots?: ConfirmAdoptedShot[];
  note?: string;
  confirmed_at?: string;
}

// ---------------------------------------------------------------------------
// 采用计划（GET /analyses/{id}/adopt-plan）
// ---------------------------------------------------------------------------
export interface AdoptPlanBlocked {
  shot_id?: string;
  /** unconfirmed / range_invalid / out_of_bounds */
  reason?: string;
  message?: string;
}

export interface AdoptPlanShot {
  shot_id: string;
  reference_start_seconds: number;
  reference_end_seconds: number;
  production?: {
    label?: string;
    label_zh?: string;
    group?: string;
    confidence?: number;
  };
  /** user_asset / generate / render / static / undecided */
  source_strategy?: string;
  source_strategy_hint?: string;
  needs_confirmation?: boolean;
  confirmed?: boolean;
  required_material?: string[];
  warnings?: string[];
}

/**
 * 采用计划。`shot_mapping` 里的 `source_asset_id` **一律是空串**：
 * 分析只给时间区间，用哪条素材必须用户自己选。
 */
export interface AdoptPlan {
  analysis_id?: string;
  reference_asset_id?: string;
  reference_duration?: number;
  ready?: boolean;
  ready_count?: number;
  blocked?: AdoptPlanBlocked[];
  shots?: AdoptPlanShot[];
  shot_mapping?: ShotMappingItem[];
  note?: string;
}

// ---------------------------------------------------------------------------
// 纯展示工具（无状态、无请求）
// ---------------------------------------------------------------------------
/** 秒 → 两位小数（时间轴统一口径）。 */
export function formatSeconds(value: unknown, digits = 2): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return '0.00';
  return n.toFixed(digits);
}

/** 0~1 置信度 → 百分比整数；非数值返回空串（界面显示"—"）。 */
export function confidencePercent(value: unknown): string {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return '';
  return `${Math.round(n * 100)}%`;
}

/** 确认原因码 → 中文；未知码原样返回，不吞信息。 */
export function confirmationReasonLabel(reason: unknown): string {
  const code = String(reason || '').trim();
  if (!code) return '';
  return CONFIRMATION_REASON_LABELS[code] || code;
}

/** 阶段码 → 中文；未知码原样返回。 */
export function stageLabel(stage: unknown): string {
  const code = String(stage || '').trim();
  if (!code) return '';
  return ANALYSIS_STAGE_LABELS[code] || code;
}

/**
 * 相对签名地址 → 可直接给 `<img>` 用的地址。
 *
 * 三种情况：
 * - 已经是 http(s)：原样返回；
 * - 空串：返回空串（调用方显示占位，不生成半截 URL）；
 * - Windows 绝对路径 / UNC（`D:\...`、`C:/...`、`\\host\share`）：返回空串。
 *   这是防线：界面绝不出现本地路径，也不该把它们拼进 `<img>`。
 */
export function resolveSignedUrl(apiBaseUrl: string, relative: unknown): string {
  const rel = String(relative || '').trim();
  if (!rel) return '';
  if (/^https?:\/\//i.test(rel)) return rel;
  if (/^[A-Za-z]:[\\/]/.test(rel) || rel.startsWith('\\\\')) return '';
  const base = String(apiBaseUrl || '').replace(/\/+$/, '');
  const path = rel.startsWith('/') ? rel : `/${rel}`;
  return `${base}${path}`;
}
