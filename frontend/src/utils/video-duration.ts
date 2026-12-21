export function videoDurationError(capability: Record<string, unknown> | null, seconds: number): string {
  if (!Number.isInteger(seconds) || seconds < 1 || seconds > 30) return '生成时长需为 1～30 秒的整数';
  const values = Array.isArray(capability?.duration_values)
    ? capability.duration_values.filter((value): value is number => typeof value === 'number' && Number.isFinite(value)) : [];
  const low = typeof capability?.duration_min === 'number' ? capability.duration_min : 1;
  const high = typeof capability?.duration_max === 'number' ? capability.duration_max : 30;
  if ((values.length && !values.includes(seconds)) || seconds < low || seconds > high) {
    return String(capability?.duration_note || '当前时长超出模型支持范围，请调整生成时长');
  }
  return '';
}

export function suggestedVideoDuration(capability: Record<string, unknown> | null, seconds: number): number | null {
  if (!videoDurationError(capability, seconds)) return null;
  const values = Array.isArray(capability?.duration_values)
    ? capability.duration_values.filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
      .sort((a, b) => a - b) : [];
  if (values.length) return values.find(value => value >= seconds) ?? values[values.length - 1];
  const low = capability?.duration_min;
  if (typeof low === 'number' && seconds < low) return low;
  const high = capability?.duration_max;
  return typeof high === 'number' && seconds > high ? high : null;
}

export function videoResolutionError(capability: Record<string, unknown> | null, resolution: string): string {
  if (typeof capability?.resolution_error === 'string') return capability.resolution_error;
  const selected = resolution.trim();
  const values = Array.isArray(capability?.resolution_values)
    ? capability.resolution_values.filter((value): value is string => typeof value === 'string') : [];
  if (selected && values.length && !values.some(value => value.toLowerCase() === selected.toLowerCase())) {
    return `当前模型不支持 ${selected}，请选择 ${values.join(' / ')}`;
  }
  return '';
}
