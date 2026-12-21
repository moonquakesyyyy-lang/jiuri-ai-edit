import type { AnalysisResult, AnalysisShot, AnalysisAspectFields } from '../types/analysis';
import type { ShotMappingItem } from '../types/task';

function aspect(fields?: AnalysisAspectFields): string {
  return [...new Set(Object.values(fields || {}).filter(
    (value): value is string => typeof value === 'string' && Boolean(value.trim()),
  ))].join('，');
}

export function shotGenerationDraft(
  mapping: ShotMappingItem, referenceId: string | null, result: AnalysisResult | null,
): { prompt: string; note: string; shot?: AnalysisShot } {
  const empty = { prompt: '', note: '填写本镜的主体、动作和运镜；也可先完成参考片深度拆解并确认镜头。' };
  if (!referenceId || result?.reference_asset_id !== referenceId ||
      !['succeeded', 'partial'].includes(result.state || '')) return empty;
  const shot = result.shots?.find((item) => item.shot_id === mapping.shot_id &&
    mapping.reference_start_seconds >= item.start - 0.05 &&
    mapping.reference_end_seconds <= item.end + 0.05);
  if (!shot) return empty;
  if (shot.needs_confirmation && !result.confirmation?.confirmed_shot_ids?.includes(shot.shot_id)) {
    return { prompt: '', note: '本镜分析待确认，请在深度拆解中确认后使用，或直接填写生成提示词。' };
  }
  const parts: string[] = [];
  const videoPrompt = shot.replication_hint?.video_prompt?.trim();
  if (videoPrompt) {
    return { prompt: videoPrompt,
      note: `草案来自本镜复刻提示词 · ${shot.shot_id}，提交前请核对主体、动作与运镜。`, shot };
  }
  const subject = shot.description?.trim() ? [shot.description.trim()]
    : (shot.material?.items || []).map((item) => item.description?.trim()).filter(Boolean);
  if (!subject.length) {
    return { prompt: '', note: '本镜已确认时间区间，分析未提供主体与动作。请看参考帧后填写生成提示词。', shot };
  }
  if (subject.length) parts.push(`画面主体与动作：${[...new Set(subject)].join('；')}`);
  for (const [label, fields] of [
    ['构图景别', shot.visual?.framing], ['镜头运动', shot.visual?.camera],
    ['光线', shot.visual?.lighting], ['色彩', shot.visual?.grade],
  ] as [string, AnalysisAspectFields | undefined][]) {
    const text = aspect(fields);
    if (text) parts.push(`${label}：${text}`);
  }
  if (!parts.length) return empty;
  parts.push(`连续镜头，时长约 ${(mapping.reference_end_seconds - mapping.reference_start_seconds).toFixed(1)} 秒`);
  return { prompt: parts.join('\n'),
    note: `草案来自参考片分析 ${result.analysis_id || ''} · ${shot.shot_id}，提交前可修改主体和动作。`, shot };
}
