import type { SubtitleCue } from '@/types/subtitle';

export const SUBTITLE_DUPLICATE_MIN_LENGTH = 6;

export interface SubtitleDuplicateCandidate {
  cueId: string;
  cueNumber: number;
  start: number;
  end: number;
  text: string;
}

export interface SubtitleDuplicateGroup {
  normalized: string;
  candidates: SubtitleDuplicateCandidate[];
}

export function normalizeSubtitleText(text: string): string {
  return String(text ?? '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[\p{P}\p{C}\s]/gu, character => '-/%=<>()[]{}'.includes(character) ? character : '');
}

function numberSignature(text: string): string {
  return (String(text ?? '').normalize('NFKC').match(/\d+(?:[.,]\d+)*/g) ?? []).join('|');
}

export function areSubtitleTextsDuplicate(left: string, right: string): boolean {
  const leftNormalized = normalizeSubtitleText(left);
  const rightNormalized = normalizeSubtitleText(right);
  if (Array.from(leftNormalized).length < SUBTITLE_DUPLICATE_MIN_LENGTH) return false;
  if (Array.from(rightNormalized).length < SUBTITLE_DUPLICATE_MIN_LENGTH) return false;
  if (numberSignature(left) !== numberSignature(right)) return false;
  return leftNormalized === rightNormalized;
}

export function findDuplicateSubtitles(cues: readonly SubtitleCue[]): SubtitleDuplicateGroup[] {
  const groups = new Map<string, SubtitleDuplicateGroup>();
  cues.forEach((cue, index) => {
    const text = String(cue?.text ?? '');
    const normalized = normalizeSubtitleText(text);
    if (Array.from(normalized).length < SUBTITLE_DUPLICATE_MIN_LENGTH) return;
    const signature = numberSignature(text);
    const key = `${signature}\u0000${normalized}`;
    const group = groups.get(key);
    const candidate: SubtitleDuplicateCandidate = {
      cueId: cue.cue_id, cueNumber: index + 1, start: cue.start, end: cue.end, text
    };
    if (group) group.candidates.push(candidate);
    else groups.set(key, { normalized, candidates: [candidate] });
  });
  return [...groups.values()].filter(group => group.candidates.length > 1);
}
