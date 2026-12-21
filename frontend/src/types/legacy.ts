/**
 * 原引擎能力在 v2 契约下的类型定义。
 *
 * 字段形状以 `legacy/app/src/bch_web_modules.py` 的 `F()` 为准：
 * `{key,label,type,default,tier,widget,min,max,step,unit,help,options,required}`。
 * 这里只做类型声明，不做语义改写——参数含义仍由原引擎决定。
 */

export type FieldTier = 'core' | 'adv' | 'hidden';

export type FieldType =
  | 'text'
  | 'number'
  | 'bool'
  | 'select'
  | 'textarea'
  | 'dirpath'
  | 'filepath'
  | 'int'
  | string;

export type FieldWidget =
  | 'slider'
  | 'stepper'
  | 'switch'
  | 'segmented'
  | 'color'
  | 'tags'
  | string;

export interface ModuleField {
  key: string;
  label: string;
  type: FieldType;
  default?: unknown;
  tier?: FieldTier;
  widget?: FieldWidget;
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  help?: string;
  options?: Record<string, string>;
  required?: boolean;
  models_kind?: string;
}

export interface ModuleGroup {
  title: string;
  fields: ModuleField[];
}

export interface ModuleBrief {
  id: string;
  name: string;
  desc: string;
  cat: string;
  icon: string;
  order: number;
  oneof: string;
  tags: string[];
  group_count: number;
  field_count: number;
  groups: ModuleGroup[];
}

export interface ModuleListResponse {
  modules: ModuleBrief[];
  total: number;
  categories: Record<string, number>;
}

export interface RunModuleResponse {
  job_id: string;
  queued: boolean;
  module_id: string;
}

export type LegacyJobStatus =
  | 'queued'
  | 'running'
  | 'done'
  | 'failed'
  | 'cancelled'
  | 'cancelling'
  | 'interrupted'
  | string;

/**
 * 旧引擎里「还在跑」的状态。
 *
 * 任务中心的「进行中」筛选和更新前的重启守卫共用这一份，避免两处对"在跑"的定义
 * 各写一套（守卫原先还猜了 `pending`/`executing`/`rendering` 等并不存在的名字）。
 * `cancelling` 必须算：取消清理中进程还活着，重启照样会掐断它。
 */
export const LEGACY_ACTIVE_STATES: readonly string[] = ['queued', 'running', 'cancelling'];

export interface LegacyJob {
  id: string;
  module_id: string;
  name: string;
  status: LegacyJobStatus;
  state: LegacyJobStatus;
  progress: number | null;
  message: string;
  created_at: string;
  started_at: string;
  finished_at: string;
  outputs: string[];
  result: unknown;
  error: string;
  interrupted: unknown;
  log_tail: string[];
}

export interface LegacyJobListResponse {
  jobs: LegacyJob[];
  total: number;
}

export interface JobLogResponse {
  job_id: string;
  after: number;
  next: number;
  lines: string[];
  eof: boolean;
}

export interface StoreIndexResponse {
  stores: Record<string, string[]>;
}

export interface StoreNamesResponse {
  store: string;
  names: string[];
}

export interface StoreItemResponse {
  store: string;
  name: string;
  value: unknown;
  revision?: number | null;
  versioned?: boolean;
}

export interface StorePutResponse {
  ok: boolean;
  versioned: boolean;
  version: number | null;
  conflict: boolean;
  current_revision: number | null;
  server_value: unknown;
}

export interface StoreVersion {
  v: number;
  ts?: string;
  [key: string]: unknown;
}

export interface StoreHistoryResponse {
  store: string;
  name: string;
  versions: StoreVersion[];
}

export interface AiProfile {
  name: string;
  provider: string;
  base_url: string;
  api_path?: string;
  model: string;
  image_model?: string;
  temperature?: number;
  max_tokens?: number;
  has_key: boolean;
  key_masked: string;
  key_url?: string;
  needs_key: boolean;
}

export interface AiSettingsResponse {
  profiles: AiProfile[];
  roles: Record<string, string>;
  role_labels: Record<string, string>;
  has_deepseek?: boolean;
  has_ali_token?: boolean;
  has_tc_id?: boolean;
  ali_voice?: string;
  tc_voice?: string;
}

export interface AiProvider {
  name?: string;
  label?: string;
  base_url?: string;
  key_url?: string;
  needs_key?: boolean;
  models?: string[];
  [key: string]: unknown;
}

export interface AiTestResult {
  ok?: boolean;
  message?: string;
  elapsed_ms?: number;
  status?: number;
  reply?: string;
  [key: string]: unknown;
}

export interface FsEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size?: number;
  mtime?: number;
}

export interface FsListResponse {
  path: string;
  parent: string;
  entries: FsEntry[];
  total: number;
  truncated: boolean;
}

export interface FsValidateResponse {
  ok?: boolean;
  exists?: boolean;
  is_dir?: boolean;
  message?: string;
  [key: string]: unknown;
}

export interface FsDefaultsResponse {
  [key: string]: unknown;
}

export interface AgentPlanSummary {
  id?: string;
  plan_id?: string;
  title?: string;
  status?: string;
  created_at?: string;
  [key: string]: unknown;
}

export interface AgentPlanListResponse {
  plans: AgentPlanSummary[];
  total: number;
}

export interface AgentTaskSummary {
  id?: string;
  task_id?: string;
  title?: string;
  state?: string;
  [key: string]: unknown;
}

export interface AgentTaskListResponse {
  tasks: AgentTaskSummary[];
  total: number;
}

export interface HypitExecutionStatus {
  [key: string]: unknown;
}

export interface StockSearchResponse {
  items: unknown[];
  raw: Record<string, unknown>;
}

export interface ImageCapability {
  ready: boolean;
  reason?: string;
  provider?: string;
  model?: string;
  profile?: string;
  provider_signature: string;
  sizes?: string[];
  idempotent_submission?: boolean;
  count_min?: number;
  count_max?: number;
}

export type CreationGenerationUse = 'chat' | 'image' | 'video_t2v' | 'video_i2v' | 'video_r2v';

export interface CreationGenerationSelection {
  use: CreationGenerationUse;
  provider_id: string;
  model_id: string;
  resolution?: string;
}

export interface CreationGenerationCapability extends CreationGenerationSelection {
  ready: boolean;
  reason?: string;
  protocol?: string;
  provider_signature: string;
  capability_token: string;
  expires_at: number;
  sizes?: string[];
  count_min?: number;
  count_max?: number;
  count_mode?: string;
  duration_values?: number[];
  duration_min?: number;
  duration_max?: number;
  duration_note?: string;
  resolution_values?: string[];
  default_resolution?: string;
  aspect_values?: string[];
}

export interface CreationGenerationSubmit {
  use: CreationGenerationUse;
  provider_id: string;
  model_id: string;
  provider_signature: string;
  capability_token: string;
  confirmed: true;
  prompt: string;
  output: string;
  client_request_id: string;
  size?: string;
  count?: number;
  duration?: number;
  resolution?: string;
  aspect?: string;
  reference?: string;
}

export interface CreationGenerationJob {
  job_id: string;
  duplicate: boolean;
}

export interface CreationGenerationRecovery {
  client_request_id: string;
  state: 'known' | 'unknown' | 'missing';
  job_id?: string;
  job?: LegacyJob;
}

export interface CreationGenerationChat extends CreationGenerationSelection {
  client_request_id: string;
  provider_signature: string;
  capability_token: string;
  confirmed: true;
  prompt: string;
  system?: string;
  max_tokens?: number;
}

export interface CreationGenerationChatResponse {
  ok: true;
  reply: string;
  provider_id: string;
  model_id: string;
}

export interface ImageJob {
  job_id: string;
  state: string;
  progress?: number | null;
  message?: string;
  error?: string;
  outputs?: string[];
  media_urls?: string[];
  [key: string]: unknown;
}

export interface ImageRequestLookup {
  client_request_id: string;
  job_id?: string;
  state: 'known' | 'unknown' | 'missing';
  job?: ImageJob;
}

export interface SkillEntry {
  name?: string;
  enabled?: boolean;
  desc?: string;
  [key: string]: unknown;
}
