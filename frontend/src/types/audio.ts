/**
 * 音频后处理（混剪成片）专用类型 —— 按 Lead 冻结的后端契约（2026-10-27 17:0x）。
 *
 * 只放 `/api/v1/remix/audio/*` 的请求/响应形状；`types/api.ts` 里的旧
 * `AudioProcessRequest` 属于「独立文件处理」老契约，不覆盖也不修改它。
 *
 * 语义约定（与 docs/evidence/audio-design-notes.md 一致）：
 * - `duck_db` 是**目标**压低量；实际压深看 `duck_measured_db`，两者不得混写。
 * - `loudnorm_mode` 是第二遍 loudnorm 的**实际**模式（linear / dynamic）。
 * - `voice_integrity_verified` 恒 false：没有预期文本/时序对齐，静音区间只是提示。
 */

export interface AudioSilenceSegment {
  start: number;
  end: number;
  duration: number;
}

export type AudioSource = 'task' | 'file';
export type AudioBgmFill = 'loop' | 'pad';
export type LoudnormMode = 'linear' | 'dynamic' | '';

export interface AudioPostRequest {
  source: AudioSource;
  /** source=task 时必填：消费该任务的成片产物 */
  task_id?: string;
  /** source=file 时的输入 */
  input_paths?: string[];
  /** 独立旁白轨：只作侧链键与静音检测来源，不重复混入 */
  narration_path?: string;
  bgm_path?: string;
  bgm_fill?: AudioBgmFill;
  preset?: string;
  normalize?: boolean;
  target_lufs?: number;
  true_peak_db?: number;
  lra?: number;
  duck_bgm?: boolean;
  duck_level?: number;
  validate_voice?: boolean;
  measure_duck?: boolean;
  detect_mixed_silence?: boolean;
  duration_policy?: 'video' | 'audio';
  sample_rate?: number;
  channels?: number;
  output_dir?: string;
}

export interface AudioPostItem {
  input: string;
  output: string;
  duration: number;
  has_video: boolean;

  // ---- 响度（两遍 loudnorm 做在最终混音上）
  loudness_before: number | null;
  loudness_after: number | null;
  loudness_target?: number | null;
  loudness_ok?: boolean | null;
  /** 第二遍 loudnorm 的实际模式 */
  loudnorm_mode?: string | null;
  /** 历史别名，后端新契约用 loudnorm_mode */
  normalization_type?: string | null;

  // ---- 压低
  duck_applied: boolean;
  duck_db: number;
  duck_mode: string;
  duck_measured_db?: number | null;
  duck_gap_db?: number | null;
  duck_measure_skipped?: string;
  duck_skipped?: boolean;
  duck_skipped_reason?: string;
  duck_skip_reason?: string;

  // ---- 旁白静音区间（只在独立旁白轨上测）
  narration_silence_segments?: AudioSilenceSegment[];
  narration_silence_total?: number;
  narration_source?: string;
  narration_note?: string;

  // ---- 混合轨静音（旧字段，保留；不代表旁白完整性）
  silence_segments: AudioSilenceSegment[];
  silence_total: number;

  voice_integrity_verified: boolean;
  voice_integrity_reason?: string;

  bgm?: { path?: string; present?: boolean; fill?: string; note?: string } | null;
  bgm_fill?: string;
  stage?: string;
  source_untouched?: boolean;
  size_bytes: number;
}

export interface AudioPostFailure {
  input: string;
  code: string;
  message: string;
  stage?: string;
  detail?: string;
}

export interface AudioPostApplied {
  source?: AudioSource;
  normalize?: boolean;
  target_lufs?: number;
  true_peak_db?: number;
  lra?: number;
  /** 第二遍 loudnorm 的实际模式 */
  loudnorm_mode?: string | null;
  duck_bgm?: boolean;
  duck_db?: number;
  duck_mode?: string;
  duck_skipped?: boolean;
  duck_skip_reason?: string;
  narration_present?: boolean;
  bgm_present?: boolean;
  voice_integrity_verified?: boolean;
  duration_policy?: 'video' | 'audio';
  bgm_fill?: string;
  validate_voice?: boolean;
  sample_rate?: number;
  channels?: number;
  [key: string]: unknown;
}

export interface AudioPostResponse {
  ok: boolean;
  source?: AudioSource;
  task_id?: string;
  output_dir: string;
  source_untouched?: boolean;
  applied: AudioPostApplied;
  processed: AudioPostItem[];
  failed: AudioPostFailure[];
  total: number;
  done: number;
  notes?: string[];
}
