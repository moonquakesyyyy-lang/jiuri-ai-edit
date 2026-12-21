import type { ShotMappingItem, TaskOptions } from '../types/task';

export const REPLICATE_DRAFT_KEY = 'jiuri_replicate_draft_v1';
export const VIDEO_TARGET_KEY = 'jiuri_video_generation_target_v1';

export interface ReplicateDraft {
  version: 1;
  referenceAssetId: string;
  shots: ShotMappingItem[];
  options: TaskOptions;
  outputDir: string;
  subMode: 'hypit' | 'quick';
  shotSources: Record<string, string>;
}

export interface VideoShotTarget {
  referenceId: string | null;
  shot: ShotMappingItem;
  returnView?: 'agent-chat';
}

export function isShotMapping(value: unknown): value is ShotMappingItem {
  if (!value || typeof value !== 'object') return false;
  const shot = value as Record<string, unknown>;
  return typeof shot.shot_id === 'string' && Boolean(shot.shot_id) &&
    typeof shot.source_asset_id === 'string' &&
    ['reference_start_seconds', 'reference_end_seconds', 'source_start_seconds', 'source_end_seconds']
      .every(key => typeof shot[key] === 'number' && Number.isFinite(shot[key]));
}

export function readReplicateDraft(): ReplicateDraft | null {
  try {
    const value = JSON.parse(localStorage.getItem(REPLICATE_DRAFT_KEY) || 'null');
    if (!value || value.version !== 1 || typeof value.referenceAssetId !== 'string' ||
        !value.referenceAssetId || !Array.isArray(value.shots) || value.shots.length > 10000 ||
        !value.shots.every(isShotMapping) ||
        new Set(value.shots.map((shot: ShotMappingItem) => shot.shot_id)).size !== value.shots.length ||
        typeof value.outputDir !== 'string' || !['hypit', 'quick'].includes(value.subMode)) return null;
    const options = value.options;
    if (!options || ['golden_three_seconds', 'shuffle_shots', 'micro_zoom']
      .some(key => typeof options[key] !== 'boolean') ||
      ['width', 'height', 'fps', 'target_duration_seconds', 'output_count']
        .some(key => typeof options[key] !== 'number' || !Number.isFinite(options[key]))) return null;
    return { ...value, shotSources: Object.fromEntries(Object.entries(value.shotSources || {})
      .filter((entry): entry is [string, string] => typeof entry[1] === 'string')) };
  } catch {
    return null;
  }
}

export function readVideoTarget(): VideoShotTarget | null {
  try {
    const value = JSON.parse(localStorage.getItem(VIDEO_TARGET_KEY) || 'null');
    return value && (value.referenceId === null || typeof value.referenceId === 'string') &&
      isShotMapping(value.shot) ? value : null;
  } catch {
    return null;
  }
}
