/**
 * 任务与事件数据契约 (对应公共通信契约 5.3 & 5.4)
 */

/**
 * 任务类型。`hypit_replicate` 是 P3 新增的「一键出片」（契约 §2.1，走同一个 POST /tasks）。
 */
export type TaskType = 'mix' | 'replicate' | 'agent_plan' | 'hypit_replicate' | 'subtitle_export' | 'precut_render' | 'speech_render';

export type TaskState =
  | 'queued'
  | 'running'
  | 'cancelling'
  | 'succeeded'
  | 'failed'
  | 'cancelled';

export interface ShotMappingItem {
  shot_id: string;
  reference_start_seconds: number;
  reference_end_seconds: number;
  source_asset_id: string;
  source_start_seconds: number;
  source_end_seconds: number;
}

export interface TaskOptions {
  golden_three_seconds: boolean;
  shuffle_shots: boolean;
  micro_zoom: boolean;
  width: number;
  height: number;
  fps: number;
  target_duration_seconds: number;
  output_count: number;
}

export interface CreateTaskInputs {
  asset_ids: string[];
  reference_asset_id: string | null;
  hypit?: {
    template_id: string;
    replace: Record<string, string>;
    draft_bundle?: Record<string, unknown> | null;
  };
  /**
   * `type=replicate` 必填；`type=hypit_replicate` **不要求**（契约 §2.1，
   * 那边改成 `inputs.hypit`，见 types/api.ts 的 `HypitReplicateTaskPayload`）。
   */
  shot_mapping?: ShotMappingItem[];
}

export interface CreateTaskPayload {
  schema_version: 1;
  client_request_id: string;
  type: TaskType;
  inputs: CreateTaskInputs;
  options: TaskOptions;
  output_dir: string;
  /** 后端生成并冻结的混剪种子；重试时用于复现同一分镜顺序。 */
  seed?: string;
}

export interface CreateTaskResponse {
  task_id: string;
  client_request_id: string;
  state: TaskState;
  created_at: string;
}

export interface TaskResult {
  output_files: string[];
  outputs?: Array<{
    path: string;
    name?: string;
    duration?: number;
    width?: number;
    height?: number;
    fps?: number;
    size_bytes?: number;
    segments?: number;
  }>;
  partial?: boolean;
  summary?: Record<string, unknown>;
  /** 与 output_files 一一对应的签名播放地址（相对路径），只有 GET /tasks/{id} 带 */
  output_media_urls?: string[];
  duration_seconds?: number;
  total_frames?: number;
}

export interface TaskError {
  code: string;
  message: string;
  /** 上游失败原文，不能被概括文案替代。 */
  detail?: string;
}

export interface TaskProject {
  session_id: string;
  title: string;
  archived: boolean;
}

export interface TaskCategory {
  category_id: string;
  name: string;
  revision: number;
  task_count: number;
}

export interface TaskSnapshot {
  task_id: string;
  client_request_id: string;
  type: TaskType;
  state: TaskState;
  stage: string;
  progress: number | null;
  seq: number;
  output_dir: string;
  result: TaskResult | null;
  error: TaskError | null;
  partial_resume?: PartialMixResume | null;
  request?: CreateTaskPayload;
  /** 当前任务队列中的位置。 */
  queue_position?: number;
  created_at: string;
  updated_at: string;
  /** 提交该任务的作品会话；历史任务为空串。 */
  session_id?: string;
  project_title?: string;
  projects?: TaskProject[];
  category_id?: string;
  category_name?: string;
  history_hidden?: boolean;
}

export interface PartialMixResume {
  version: 1;
  source_task_id: string;
  requested_outputs: number;
  remaining_output_indices: number[];
  completed_outputs: Array<{
    output_index: number;
    output: NonNullable<TaskResult['outputs']>[number];
    plan_snapshot: { output_index: number; seed: string; shots: Record<string, unknown>[] };
    source_binding: {
      version: 1;
      kind: 'user_declared';
      media: { path: string; size_bytes: number; mtime_ns: number; sha256: string; device: number; inode: number };
    };
  }>;
}

export interface TaskListQuery {
  limit?: number;
  offset?: number;
  query?: string;
  state?: string;
  session_id?: string;
  category_id?: string;
}

export interface TaskListResponse {
  tasks: TaskSnapshot[];
  count?: number;
  total?: number;
  has_more?: boolean;
}

export interface TaskCategoryListResponse {
  categories: TaskCategory[];
  projects: TaskProject[];
  total: number;
}

export interface TaskCategoryDeleteResponse {
  deleted: true;
  category_id: string;
}

export interface TaskCategoryAssignResponse {
  updated: string[];
  category_id: string;
}

export interface TaskRetainedFile {
  path: string;
  reason: string;
}

export type TaskCleanupError = string | { path?: string; message?: string };

export interface TaskDeletionResult {
  task_id: string;
  deleted: boolean;
  removed_files: string[];
  retained_files: TaskRetainedFile[];
  cleanup_errors: TaskCleanupError[];
}

export interface TaskDeleteResponse {
  deleted: string[];
  failed: Array<{ task_id: string; message: string }>;
  results: TaskDeletionResult[];
}

export interface TaskEventEnvelope {
  task_id: string;
  seq: number;
  timestamp: string;
  event_type: 'progress' | 'log' | 'status' | 'result' | 'error';
  state: TaskState;
  stage: string;
  progress: number | null;
  message: string;
  result: TaskResult | null;
  error: TaskError | null;
  queue_position?: number;
}
