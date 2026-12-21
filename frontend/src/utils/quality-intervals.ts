export type IntervalKind = 'black' | 'silence';
export type IntervalStatus = 'completed' | 'partial' | 'not_applicable' | 'skipped' | 'timeout' | 'failed';
export interface QualityRange { start: number; end: number }
export interface IntervalStage {
  status: IntervalStatus;
  code: string;
  stream: string;
  thresholds: Record<string, number>;
  ranges: QualityRange[] | null;
  truncated: boolean;
}
export interface QualityIntervals {
  version: 1;
  source_sha256: string | null;
  timeout_seconds: number;
  elapsed_ms: number;
  max_intervals_per_kind: 200;
  black: IntervalStage;
  silence: IntervalStage;
}
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
const nonnegative = (value: unknown): value is number => finite(value) && value >= 0;
const object = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === 'object' && !Array.isArray(value);

export function readQualityIntervals(value: unknown, sha256: string | null, duration: number | null): QualityIntervals | null {
  if (value === undefined) return null;
  if (!object(value) || value.version !== 1 || value.source_sha256 !== sha256
    || (sha256 !== null && !/^[a-f\d]{64}$/i.test(sha256))
    || !nonnegative(value.timeout_seconds) || !nonnegative(value.elapsed_ms)
    || value.max_intervals_per_kind !== 200) throw new Error('区间检查数据格式无效，请重新检查成片。');
  for (const kind of ['black', 'silence'] as const) {
    const stage = value[kind];
    if (!object(stage) || !['completed', 'partial', 'not_applicable', 'skipped', 'timeout', 'failed'].includes(String(stage.status))
      || typeof stage.code !== 'string' || stage.stream !== (kind === 'black' ? '0:v:0' : '0:a:0')
      || typeof stage.truncated !== 'boolean' || !object(stage.thresholds)) throw new Error('区间检查数据格式无效，请重新检查成片。');
    if ((stage.status === 'partial' && !stage.truncated)
      || (stage.status === 'not_applicable' && (kind !== 'silence' || stage.code !== 'NO_AUDIO'))) {
      throw new Error('区间检查状态无效，请重新检查成片。');
    }
    const thresholds = stage.thresholds;
    if (!nonnegative(thresholds.min_seconds) || (kind === 'black'
      ? !nonnegative(thresholds.picture_black_ratio) || thresholds.picture_black_ratio > 1
        || !nonnegative(thresholds.pixel_black_threshold) || thresholds.pixel_black_threshold > 1
      : !finite(thresholds.noise_db))) throw new Error('区间检查阈值无效，请重新检查成片。');
    const usable = stage.status === 'completed' || stage.status === 'partial';
    if (usable) {
      if (!Array.isArray(stage.ranges) || stage.ranges.length > 200 || !sha256 || !finite(duration) || duration <= 0
        || (stage.status === 'completed' && stage.truncated)) throw new Error('区间检查数据格式无效，请重新检查成片。');
      let previousEnd = 0;
      for (const range of stage.ranges) {
        if (!object(range) || !nonnegative(range.start) || !nonnegative(range.end)
          || range.end <= range.start || range.start < previousEnd || range.end > duration + .25) throw new Error('区间时间码无效，请重新检查成片。');
        previousEnd = range.end;
      }
    } else if (stage.ranges !== null || stage.truncated) throw new Error('区间检查数据格式无效，请重新检查成片。');
  }
  return value as unknown as QualityIntervals;
}

export function intervalTime(seconds: number): string {
  const milliseconds = Math.round(seconds * 1000);
  return `${String(Math.floor(milliseconds / 3600000)).padStart(2, '0')}:${String(Math.floor(milliseconds / 60000) % 60).padStart(2, '0')}:${String(Math.floor(milliseconds / 1000) % 60).padStart(2, '0')}.${String(milliseconds % 1000).padStart(3, '0')}`;
}
