<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { Check, ChevronRight, LoaderCircle, RotateCcw, ScanLine, Undo2 } from 'lucide-vue-next';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import type { PrecutDocument, PrecutReviewCue } from '@/types/precut';
import SemanticPrecutPanel from './SemanticPrecutPanel.vue';
import WorkspaceDraftRecovery from './WorkspaceDraftRecovery.vue';
import { sourceRecoveryMessage, toolResult, workspaceErrorMessage } from '@/utils/workspace-errors';
import { clearWorkspaceDraft, readWorkspaceDraft, writeWorkspaceDraft } from '@/utils/workspace-drafts';

withDefaults(defineProps<{ active?: boolean }>(), { active: true });
const emit = defineEmits<{ close: []; 'preview-position': [assetId: string, start: number]; 'plan-prepared': []; 'semantic-confirmation-created': [reviewId: string] }>();
const store = useAgentSessionStore();
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const requestId = () => `precut_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;
const assets = computed(() => store.snapshot?.session.session_id === store.sessionId
  ? (store.snapshot?.manifest?.assets ?? []).filter(asset => /\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(asset.name || asset.path || '')) : []);
const snapshotDraft = computed<PrecutDocument | null>(() => {
  const value = store.snapshot?.precut_draft;
  return store.snapshot?.session?.session_id === store.sessionId && value?.session_id === store.sessionId ? value : null;
});
const assetId = ref('');
const noiseDb = ref(-35);
const minSilence = ref(.4);
const paddingSeconds = ref(.1);
const draft = ref<PrecutDocument | null>(null);
const busy = ref(false);
const error = ref('');
const status = ref('');
type Mapping = { revision: number; subtitle_revision: number; asset_id: string; duration_seconds: number;
  keep_ranges: { source_start_seconds: number; source_end_seconds: number; timeline_start_seconds: number; timeline_end_seconds: number }[];
  subtitle_review?: { cues: PrecutReviewCue[]; duration_seconds: number; review_required: boolean }; removed_cue_ids: string[] };
const mapping = ref<Mapping | null>(null);
const reviewedCues = ref<PrecutReviewCue[]>([]);
const mappingStale = ref(false);
const replaceExistingPlan = ref(false);
const acknowledgeRemovedCues = ref(false);
const reviewedChecks = ref<Record<string, boolean>>({});
const previewTime = ref<number | null>(null);
let generation = 0;
let currentSession = '';
const storageNotice = ref('');
const buffers = new Map<string, { assetId: string; noiseDb: number; minSilence: number;
  paddingSeconds: number; draft: PrecutDocument | null; mapping: Mapping | null;
  cues: PrecutReviewCue[]; checks: Record<string, boolean>; acknowledge: boolean; stale: boolean; replace: boolean }>();
let hydrating = false;
let preserveStoredRecord = false;

const isRecord = (value: unknown): value is Record<string, any> => Boolean(value)
  && typeof value === 'object' && !Array.isArray(value);
const isFiniteNumber = (value: unknown): value is number => typeof value === 'number'
  && Number.isFinite(value);
const nonEmptyString = (value: unknown): value is string => typeof value === 'string'
  && value.length > 0;

type StoredPrecut = {
  schema_version: 1;
  draft: PrecutDocument | null;
  assetId: string;
  noiseDb: number;
  minSilence: number;
  paddingSeconds: number;
  mapping: Mapping | null;
  cues: PrecutReviewCue[];
  checks: Record<string, boolean>;
  acknowledge: boolean;
  stale: boolean;
  replace: boolean;
};

function validReviewCue(value: unknown): value is PrecutReviewCue {
  return isRecord(value) && nonEmptyString(value.cue_id)
    && typeof value.original_cue_id === 'string'
    && isFiniteNumber(value.start) && value.start >= 0
    && isFiniteNumber(value.end) && value.end >= value.start
    && typeof value.text === 'string' && value.text.length <= 20000
    && typeof value.needs_review === 'boolean';
}

function validMapping(value: unknown): value is Mapping {
  if (!isRecord(value) || !Number.isSafeInteger(value.revision) || value.revision < 0
    || !Number.isSafeInteger(value.subtitle_revision) || value.subtitle_revision < 0
    || typeof value.asset_id !== 'string' || !isFiniteNumber(value.duration_seconds)
    || value.duration_seconds < 0 || !Array.isArray(value.keep_ranges)
    || value.keep_ranges.length > 5000 || !Array.isArray(value.removed_cue_ids)
    || value.removed_cue_ids.length > 2000
    || !value.removed_cue_ids.every((id: unknown) => typeof id === 'string')) return false;
  if (!value.keep_ranges.every((range: unknown) => isRecord(range)
    && isFiniteNumber(range.source_start_seconds) && range.source_start_seconds >= 0
    && isFiniteNumber(range.source_end_seconds) && range.source_end_seconds >= range.source_start_seconds
    && isFiniteNumber(range.timeline_start_seconds) && range.timeline_start_seconds >= 0
    && isFiniteNumber(range.timeline_end_seconds) && range.timeline_end_seconds >= range.timeline_start_seconds)) return false;
  if (value.subtitle_review == null) return true;
  return isRecord(value.subtitle_review)
    && isFiniteNumber(value.subtitle_review.duration_seconds)
    && typeof value.subtitle_review.review_required === 'boolean'
    && Array.isArray(value.subtitle_review.cues)
    && value.subtitle_review.cues.length <= 5000
    && value.subtitle_review.cues.every(validReviewCue);
}

function validPrecutDraft(value: unknown): value is PrecutDocument {
  if (!isRecord(value) || !nonEmptyString(value.document_id) || !nonEmptyString(value.session_id)
    || !nonEmptyString(value.asset_id) || !Number.isSafeInteger(value.revision) || value.revision < 1
    || !isRecord(value.source_fingerprint) || typeof value.source_fingerprint.path !== 'string'
    || !isFiniteNumber(value.source_fingerprint.size_bytes) || value.source_fingerprint.size_bytes < 0
    || !isFiniteNumber(value.source_fingerprint.mtime_ns) || value.source_fingerprint.mtime_ns < 0
    || !isFiniteNumber(value.source_duration) || value.source_duration < 0
    || !isRecord(value.detector) || typeof value.detector.name !== 'string'
    || !['noise_db', 'min_silence', 'padding_seconds'].every(key => value.detector[key] === undefined
      || isFiniteNumber(value.detector[key]))
    || !Array.isArray(value.candidates) || value.candidates.length > 2000) return false;
  const ids = new Set<string>();
  return value.candidates.every((candidate: unknown) => {
    if (!isRecord(candidate) || !nonEmptyString(candidate.candidate_id)
      || ids.has(candidate.candidate_id) || !isFiniteNumber(candidate.start) || candidate.start < 0
      || !isFiniteNumber(candidate.end) || candidate.end <= candidate.start
      || !isFiniteNumber(candidate.duration) || candidate.duration < 0
      || !['silence', 'filler', 'repetition', 'false_start'].includes(candidate.reason)
      || !['pending', 'accept', 'reject'].includes(candidate.decision)) return false;
    ids.add(candidate.candidate_id);
    return true;
  });
}

function validStoredPrecut(value: unknown): StoredPrecut | null {
  if (!isRecord(value) || value.schema_version !== 1) return null;
  if (!(value.draft === null || validPrecutDraft(value.draft))) return null;
  if (typeof value.assetId !== 'string' || !isFiniteNumber(value.noiseDb)
    || !isFiniteNumber(value.minSilence) || value.minSilence <= 0
    || !isFiniteNumber(value.paddingSeconds) || value.paddingSeconds < 0
    || !(value.mapping === null || validMapping(value.mapping))
    || !Array.isArray(value.cues) || value.cues.length > 5000
    || !value.cues.every(validReviewCue)
    || !isRecord(value.checks) || !Object.values(value.checks).every(item => typeof item === 'boolean')
    || typeof value.acknowledge !== 'boolean' || typeof value.stale !== 'boolean'
    || typeof value.replace !== 'boolean') return null;
  return value as StoredPrecut;
}

function withHydration(action: () => void) {
  const previous = hydrating;
  hydrating = true;
  try { action(); }
  finally { hydrating = previous; }
}

const candidates = computed(() => draft.value?.candidates ?? []);
const silenceCandidates = computed(() => candidates.value.filter(candidate => candidate.source !== 'semantic'));
const currentRevision = computed(() => draft.value?.revision ?? 0);
const accepted = computed(() => candidates.value.filter(candidate => candidate.decision === 'accept').length);
const removedCueIds = computed<string[]>(() => mapping.value?.removed_cue_ids ?? []);
const reviewRequired = computed(() => mapping.value?.subtitle_review?.review_required === true || removedCueIds.value.length > 0);
const allCuesChecked = computed(() => reviewedCues.value.filter(cue => cue.needs_review).every(cue => reviewedChecks.value[cue.cue_id] === true));
const subtitleRevision = computed(() => store.snapshot?.session.session_id === store.sessionId ? Number(store.snapshot?.subtitle_draft?.revision ?? 0) : 0);
const planRevision = computed(() => store.snapshot?.session.session_id === store.sessionId ? Number(store.snapshot?.plan?.revision ?? store.snapshot?.session.plan_revision ?? 0) : 0);
const existingPlan = computed(() => store.snapshot?.session.session_id === store.sessionId && Boolean(store.snapshot?.plan));
const mappingCurrent = computed(() => mapping.value && mapping.value.revision === currentRevision.value
  && mapping.value.subtitle_revision === subtitleRevision.value && mapping.value.asset_id === draft.value?.asset_id);
const serverConflict = computed(() => Boolean(draft.value && snapshotDraft.value
  && snapshotDraft.value.revision > draft.value.revision));
const canPrepare = computed(() => Boolean(draft.value?.revision && mappingCurrent.value && (!existingPlan.value || replaceExistingPlan.value)
  && !serverConflict.value
  && (!reviewRequired.value || (allCuesChecked.value && (!removedCueIds.value.length || acknowledgeRemovedCues.value)))));

function load(value: PrecutDocument | null) {
  draft.value = value ? clone(value) : null;
  assetId.value = value?.asset_id ?? '';
  if (value) { noiseDb.value = value.detector.noise_db ?? -35; minSilence.value = value.detector.min_silence ?? .4; paddingSeconds.value = value.detector.padding_seconds ?? .1; }
  else { noiseDb.value = -35; minSilence.value = .4; paddingSeconds.value = .1; }
  mapping.value = null;
  reviewedCues.value = [];
  mappingStale.value = false;
  acknowledgeRemovedCues.value = false;
  reviewedChecks.value = {};
}
function persistDraft() {
  if (!currentSession || hydrating || preserveStoredRecord) return;
  const hasState = Boolean(draft.value || mapping.value || reviewedCues.value.length
    || Object.keys(reviewedChecks.value).length || assetId.value
    || noiseDb.value !== -35 || minSilence.value !== .4 || paddingSeconds.value !== .1
    || mappingStale.value || acknowledgeRemovedCues.value || replaceExistingPlan.value);
  if (!hasState) return;
  const content: StoredPrecut = {
    schema_version: 1,
    draft: clone(draft.value),
    assetId: assetId.value,
    noiseDb: Number(noiseDb.value),
    minSilence: Number(minSilence.value),
    paddingSeconds: Number(paddingSeconds.value),
    mapping: clone(mapping.value),
    cues: clone(reviewedCues.value),
    checks: clone(reviewedChecks.value),
    acknowledge: acknowledgeRemovedCues.value,
    stale: mappingStale.value,
    replace: replaceExistingPlan.value,
  };
  storageNotice.value = writeWorkspaceDraft<StoredPrecut>({
    scope: currentSession, document: 'precut', documentId: draft.value?.document_id,
    baseRevision: draft.value?.revision ?? 0, baseline: draft.value ? JSON.stringify(draft.value) : '',
    content,
  });
}
function restoreStoredPrecut(raw: unknown, sid: string): 'restored' | 'empty' | 'invalid' {
  const stored = validStoredPrecut(raw);
  if (!stored || (stored.draft && stored.draft.session_id !== sid)) return 'invalid';
  const meaningful = Boolean(stored.draft || stored.mapping || stored.cues.length
    || stored.assetId || stored.noiseDb !== -35 || stored.minSilence !== .4
    || stored.paddingSeconds !== .1 || stored.acknowledge || stored.stale || stored.replace);
  if (!meaningful) return 'empty';
  withHydration(() => {
    load(stored.draft ? clone(stored.draft) : null);
    assetId.value = stored.assetId;
    noiseDb.value = stored.noiseDb;
    minSilence.value = stored.minSilence;
    paddingSeconds.value = stored.paddingSeconds;
    if (!stored.draft) {
      status.value = '已恢复本地精剪检测参数';
      return;
    }
    const mappingUsable = Boolean(stored.mapping && stored.mapping.asset_id === stored.draft.asset_id);
    mapping.value = mappingUsable ? clone(stored.mapping) : null;
    const projected = new Map((stored.mapping?.subtitle_review?.cues ?? [])
      .map(cue => [cue.cue_id, cue]));
    reviewedCues.value = clone(stored.cues).filter(cue => {
      const item = projected.get(cue.cue_id);
      return Boolean(item && item.start === cue.start && item.end === cue.end
        && item.needs_review === cue.needs_review);
    });
    mappingStale.value = Boolean(stored.mapping) && (Boolean(stored.stale) || !mappingUsable
      || stored.mapping!.revision !== stored.draft.revision
      || stored.mapping!.subtitle_revision !== subtitleRevision.value);
    const reviewIds = new Set(reviewedCues.value.filter(cue => cue.needs_review)
      .map(cue => cue.cue_id));
    reviewedChecks.value = Object.fromEntries([...reviewIds]
      .map(cueId => [cueId, !mappingStale.value && stored.checks[cueId] === true]));
    acknowledgeRemovedCues.value = Boolean(mapping.value?.removed_cue_ids.length)
      && stored.acknowledge && !mappingStale.value;
    replaceExistingPlan.value = stored.replace && existingPlan.value;
    const server = snapshotDraft.value;
    status.value = server && server.document_id === stored.draft.document_id
      && server.revision > stored.draft.revision
      ? `已恢复本地精剪草稿 v${stored.draft.revision}；服务端当前 v${server.revision}，重新检测前会按本地基线校验。`
      : '已恢复本地精剪工作区';
  });
  return 'restored';
}
function retryPersist() {
  preserveStoredRecord = false;
  persistDraft();
}
function saveBuffer() {
  if (!currentSession) return;
  buffers.set(currentSession, { assetId: assetId.value, noiseDb: noiseDb.value,
    minSilence: minSilence.value, paddingSeconds: paddingSeconds.value, draft: clone(draft.value),
    mapping: clone(mapping.value), cues: clone(reviewedCues.value), checks: clone(reviewedChecks.value),
    acknowledge: acknowledgeRemovedCues.value, stale: mappingStale.value, replace: replaceExistingPlan.value });
}
function restoreBuffer(sid: string) {
  const buffer = buffers.get(sid);
  if (buffer) { assetId.value = buffer.assetId; noiseDb.value = buffer.noiseDb;
    minSilence.value = buffer.minSilence; paddingSeconds.value = buffer.paddingSeconds;
    draft.value = clone(buffer.draft);
    mapping.value = clone(buffer.mapping); reviewedCues.value = clone(buffer.cues); reviewedChecks.value = clone(buffer.checks);
    acknowledgeRemovedCues.value = buffer.acknowledge; mappingStale.value = buffer.stale; replaceExistingPlan.value = buffer.replace; }
  else load(snapshotDraft.value);
}
watch(() => store.sessionId, sid => {
  saveBuffer();
  generation += 1;
  currentSession = sid;
  preserveStoredRecord = false;
  storageNotice.value = '';
  withHydration(() => {
    busy.value = false; error.value = ''; status.value = ''; previewTime.value = null;
    replaceExistingPlan.value = false;
    restoreBuffer(sid);
    if (!buffers.has(sid)) {
      const restored = readWorkspaceDraft<unknown>(sid, 'precut');
      storageNotice.value = restored.notice;
      if (restored.draft) {
        const result = restoreStoredPrecut(restored.draft.content, sid);
        if (result === 'invalid') {
          preserveStoredRecord = true;
          storageNotice.value = '本地精剪草稿格式无法读取，原记录已保留；已从服务端候选恢复。';
        }
      }
    }
  });
}, { immediate: true, flush: 'sync' });
watch([assetId, noiseDb, minSilence, paddingSeconds, draft, mapping, reviewedCues, reviewedChecks,
  acknowledgeRemovedCues, mappingStale, replaceExistingPlan], persistDraft, { deep: true, flush: 'sync' });
function invalidateMapping() {
  mapping.value = null; reviewedChecks.value = {}; acknowledgeRemovedCues.value = false;
  mappingStale.value = reviewedCues.value.length > 0;
}
function adoptNewerDraft(value: PrecutDocument) {
  const savedCues = clone(reviewedCues.value);
  load(value);
  if (savedCues.length) { reviewedCues.value = savedCues; mappingStale.value = true; }
  status.value = `候选已更新为 v${value.revision}，请重新预览剪辑映射。`;
}
watch([snapshotDraft, busy], ([value, working]) => {
  if (working || !value || value.revision < currentRevision.value) return;
  if (value.revision > currentRevision.value) adoptNewerDraft(value);
  else if (draft.value && value.document_id === draft.value.document_id) draft.value = clone(value);
}, { deep: true });
watch(subtitleRevision, () => { if (mapping.value && mapping.value.subtitle_revision !== subtitleRevision.value) invalidateMapping(); });
watch(planRevision, () => { replaceExistingPlan.value = false; });

function ensureResult(response: any) {
  return toolResult(response, '精剪操作未完成，请重试。');
}
function returnedDocument(result: any, sid: string) {
  const value = result.precut_draft as PrecutDocument | undefined;
  if (!value || value.session_id !== sid) throw new Error('精剪结果与当前会话不一致，已保留当前选择。');
  return value;
}
function applyCandidateResult(result: any, sid: string, message: string) {
  const value = returnedDocument(result, sid);
  const latest = snapshotDraft.value;
  if (latest && latest.revision > value.revision) {
    if (latest.revision > currentRevision.value) adoptNewerDraft(latest);
    else status.value = `候选已更新为 v${currentRevision.value}，请重新预览剪辑映射。`;
    return;
  }
  if (value.revision < currentRevision.value) {
    status.value = `候选已更新为 v${currentRevision.value}，请重新预览剪辑映射。`;
    return;
  }
  const preserved = mappingStale.value ? clone(reviewedCues.value) : [];
  load(value);
  if (preserved.length) { reviewedCues.value = preserved; mappingStale.value = true; }
  status.value = `${message} v${value.revision}`;
}
async function perform(action: () => Promise<void>) {
  if (busy.value || !store.sessionId) return;
  const token = generation; busy.value = true; error.value = ''; status.value = '';
  try { await action(); } catch (cause) {
    if (token === generation) {
      if (sourceRecoveryMessage(cause)) invalidateMapping();
      error.value = workspaceErrorMessage(cause, 'precut');
    }
  }
  finally { if (token === generation) busy.value = false; }
}
async function detect() {
  if (!assetId.value) return;
  preserveStoredRecord = false;
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    if (!Number.isFinite(Number(noiseDb.value)) || !Number.isFinite(Number(minSilence.value)) || Number(minSilence.value) <= 0
      || !Number.isFinite(Number(paddingSeconds.value)) || Number(paddingSeconds.value) < 0) throw new Error('请填写有效检测参数，最短静音须大于0，两端保留须不小于0。');
    const result = ensureResult(await store.callTool('inspect_silence_candidates', { asset_id: assetId.value, noise_db: Number(noiseDb.value), min_silence: Number(minSilence.value), padding_seconds: Number(paddingSeconds.value), base_revision: currentRevision.value, client_request_id: requestId() }));
    if (sid !== store.sessionId || token !== generation) return;
    applyCandidateResult(result, sid, '已更新候选');
  });
}
async function decide(candidateId: string, decision: 'pending' | 'accept' | 'reject') {
  if (!draft.value) return;
  preserveStoredRecord = false;
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    const result = ensureResult(await store.callTool('decide_precut_candidates', { base_revision: currentRevision.value, decisions: [{ candidate_id: candidateId, decision }], client_request_id: requestId() }));
    if (sid !== store.sessionId || token !== generation) return;
    applyCandidateResult(result, sid, '已保存候选选择');
  });
}
function locate(start: number) { if (!draft.value?.asset_id || !Number.isFinite(Number(start))) return; previewTime.value = Number(start); emit('preview-position', draft.value.asset_id, Number(start)); }
function timestamp(value: number) { const ms = Math.round(Number(value) * 1000); return Number.isFinite(ms) ? `${String(Math.floor(ms / 60000)).padStart(2, '0')}:${String(Math.floor(ms / 1000) % 60).padStart(2, '0')}.${String(ms % 1000).padStart(3, '0')}` : '待填写'; }
async function previewMapping() {
  if (!draft.value || !draft.value.revision) return;
  preserveStoredRecord = false;
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    const result = ensureResult(await store.callTool('preview_precut_mapping', { revision: currentRevision.value, subtitle_revision: subtitleRevision.value }));
    if (sid !== store.sessionId || token !== generation) return;
    if (result.revision !== currentRevision.value || result.subtitle_revision !== subtitleRevision.value || result.asset_id !== draft.value?.asset_id) throw new Error('映射版本已变化，请重新预览。');
    const preserved = mappingStale.value ? reviewedCues.value : [];
    mapping.value = result as Mapping;
    reviewedCues.value = clone(result.subtitle_review?.cues ?? []).map((cue: PrecutReviewCue) => {
      const prior = preserved.find(item => item.cue_id === cue.cue_id
        && item.original_cue_id === cue.original_cue_id && item.start === cue.start && item.end === cue.end);
      return prior && cue.needs_review ? { ...cue, text: prior.text } : cue;
    });
    reviewedChecks.value = Object.fromEntries(reviewedCues.value.filter(cue => cue.needs_review).map(cue => [cue.cue_id, false]));
    mappingStale.value = false;
    acknowledgeRemovedCues.value = false;
    status.value = '映射预览已生成，请逐条核对字幕。';
  });
}
async function preparePlan() {
  if (!canPrepare.value) return;
  preserveStoredRecord = false;
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    if (mapping.value?.subtitle_review) {
      if (reviewedCues.value.some(cue => !String(cue.text ?? '').trim())) throw new Error('字幕文字不能为空，请补全后再生成方案。');
      const originalCues = mapping.value?.subtitle_review?.cues ?? [];
      const changedReadonlyText = reviewedCues.value.some(cue => {
        const original = originalCues.find(item => item.cue_id === cue.cue_id);
        return original && !original.needs_review && cue.text !== original.text;
      });
      if (changedReadonlyText) throw new Error('完整字幕保留原文，修改原字幕请回字幕工作区。');
      const changedTime = reviewedCues.value.some(cue => {
        const original = originalCues.find(item => item.cue_id === cue.cue_id);
        return original && (Number(cue.start) !== Number(original.start) || Number(cue.end) !== Number(original.end));
      });
      if (changedTime) throw new Error('分段字幕时间由映射确定，请保留当前起止时间。');
    }
    const result = ensureResult(await store.callTool('prepare_precut_plan', { base_revision: currentRevision.value, base_plan_revision: planRevision.value, replace_existing_plan: replaceExistingPlan.value, subtitle_revision: subtitleRevision.value, client_request_id: requestId(), reviewed_cues: clone(reviewedCues.value).map(cue => ({ cue_id: cue.cue_id, start: Number(cue.start), end: Number(cue.end), text: cue.text })), confirm_subtitle_review: reviewRequired.value ? allCuesChecked.value && (!removedCueIds.value.length || acknowledgeRemovedCues.value) : false }));
    if (sid !== store.sessionId || token !== generation) return;
    if (result.ready !== true || !result.plan) throw new Error(result.requirements?.map?.((item: string | { message?: string }) => typeof item === 'string' ? item : item.message || '').filter(Boolean).join('、') || result.message || '精剪方案暂未就绪。');
    if (result.plan.session_id !== sid) throw new Error('精剪方案与当前会话不一致，已保留当前核对内容。');
    status.value = '精剪方案已生成'; emit('plan-prepared');
  });
}
async function reload() {
  preserveStoredRecord = false;
  const sid = store.sessionId; const token = generation;
  await perform(async () => { const result = ensureResult(await store.callTool('get_precut_draft', {})); if (sid !== store.sessionId || token !== generation) return; load(returnedDocument(result, sid)); storageNotice.value = clearWorkspaceDraft(sid, 'precut'); status.value = `已重载精剪 v${draft.value?.revision ?? 0}`; });
}
</script>

<template>
  <section class="precut-workspace" data-testid="precut-workspace">
    <header><div><h2>真人精剪</h2><p>检测停顿候选，逐项确认后生成精剪方案。</p></div><button class="precut-button" @click="emit('close')">返回方案</button></header>
    <p v-if="!store.sessionId" class="precut-notice">进入具体会话后可整理精剪。</p>
    <p v-if="error" class="precut-error" role="alert" data-testid="precut-error">{{ error }}</p><p v-if="status" role="status" data-testid="precut-status">{{ status }}</p><WorkspaceDraftRecovery v-if="storageNotice" class="precut-notice" :scope="store.sessionId" document="precut" :notice="storageNotice" @retry="retryPersist" />
    <SemanticPrecutPanel v-if="assetId && subtitleRevision > 0" :active="active" :asset-id="assetId" @confirmation-created="emit('semantic-confirmation-created', $event)" @preview-position="(_assetId, start) => locate(start)" />
    <fieldset :disabled="busy || !store.sessionId" class="precut-fields">
      <label>视频素材<select v-model="assetId" data-testid="precut-asset"><option value="">请选择当前会话视频</option><option v-for="asset in assets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option></select></label>
      <div class="precut-grid"><label>噪声阈值（dB）<input v-model.number="noiseDb" type="number" step="1" data-testid="precut-noise" /></label><label>最短静音（秒）<input v-model.number="minSilence" type="number" min="0.1" step="0.1" data-testid="precut-min-silence" /></label><label>两端保留（秒）<input v-model.number="paddingSeconds" type="number" min="0" step="0.05" data-testid="precut-padding" /></label></div>
      <div class="precut-actions"><button class="precut-button primary" data-testid="precut-detect" :disabled="!assetId" @click="detect"><ScanLine :size="14" />{{ busy ? '处理中…' : '检测停顿候选' }}</button><button class="precut-button" data-testid="precut-reload" @click="reload"><RotateCcw :size="14" />重载</button></div>
      <p v-if="busy" class="precut-caption precut-actions" data-testid="precut-spinner"><LoaderCircle class="precut-spinner" :size="14" />正在处理，请稍候。</p>
      <section v-if="draft" class="precut-card"><div class="precut-meta"><strong>候选 v{{ draft.revision }}</strong><span>{{ accepted }} 个将剪除 · {{ candidates.length }} 个候选</span></div>
        <article v-for="candidate in silenceCandidates" :key="candidate.candidate_id" class="candidate" data-testid="precut-candidate"><div><strong>{{ timestamp(candidate.detected_start ?? candidate.start) }}–{{ timestamp(candidate.detected_end ?? candidate.end) }}</strong><span>建议剪除 {{ timestamp(candidate.start) }}–{{ timestamp(candidate.end) }}</span><small>静音停顿 · {{ candidate.decision === 'accept' ? '已采纳' : candidate.decision === 'reject' ? '已保留' : '待处理' }}</small></div><div class="precut-actions"><button class="precut-button" :class="{ selected: candidate.decision === 'accept' }" :data-testid="`precut-accept-${candidate.candidate_id}`" @click="decide(candidate.candidate_id, 'accept')"><Check :size="14" />采纳</button><button class="precut-button" :class="{ selected: candidate.decision === 'reject' }" :data-testid="`precut-reject-${candidate.candidate_id}`" @click="decide(candidate.candidate_id, 'reject')">保留</button><button class="precut-button" :data-testid="`precut-undo-${candidate.candidate_id}`" @click="decide(candidate.candidate_id, 'pending')"><Undo2 :size="14" />撤销</button><button class="precut-button" :data-testid="`precut-locate-${candidate.candidate_id}`" @click="locate(candidate.start)"><ChevronRight :size="14" />定位</button></div></article>
      </section>
      <p v-if="previewTime !== null" data-testid="precut-position">当前定位 {{ timestamp(previewTime) }}</p>
      <section v-if="draft" class="precut-card"><h3>字幕映射核对</h3><button class="precut-button" data-testid="precut-preview-mapping" :disabled="!draft.revision" @click="previewMapping">预览剪辑映射</button><p v-if="mappingStale" class="precut-notice" data-testid="precut-stale-mapping">版本已更新，当前字幕编辑仍保留；重新预览将更新映射。</p><p v-if="mapping" class="precut-caption">映射预览已生成，字幕修改将在生成方案时提交。起止时间按映射锁定。</p><div v-if="mapping" class="precut-mapping" data-testid="precut-mapping"><p>剪后时长 {{ timestamp(mapping.duration_seconds) }} · 保留 {{ mapping.keep_ranges?.length ?? 0 }} 段</p><p v-for="(range, index) in mapping.keep_ranges" :key="index">原片 {{ timestamp(range.source_start_seconds) }}–{{ timestamp(range.source_end_seconds) }} → 成片 {{ timestamp(range.timeline_start_seconds) }}–{{ timestamp(range.timeline_end_seconds) }}</p></div><article v-for="cue in reviewedCues" :key="cue.cue_id" class="cue"><div class="precut-grid"><label>起点<input :value="cue.start" type="number" disabled :data-testid="`precut-cue-start-${cue.cue_id}`" /></label><label>终点<input :value="cue.end" type="number" disabled :data-testid="`precut-cue-end-${cue.cue_id}`" /></label></div><label>字幕文字<textarea v-model="cue.text" :readonly="!cue.needs_review" @input="reviewedChecks[cue.cue_id] = false" rows="2" :data-testid="`precut-cue-text-${cue.cue_id}`" /></label><p v-if="!cue.needs_review" class="precut-caption">修改原字幕请回字幕工作区。</p><label v-if="cue.needs_review" class="precut-check"><input v-model="reviewedChecks[cue.cue_id]" type="checkbox" :data-testid="`precut-cue-check-${cue.cue_id}`" />已核对此条字幕</label></article><p v-if="mapping && removedCueIds.length" class="precut-notice" data-testid="precut-removed-cues">有 {{ removedCueIds.length }} 条字幕跨剪辑区间被移除，确认后才会提交。</p><label v-if="mapping && removedCueIds.length" class="precut-check"><input v-model="acknowledgeRemovedCues" type="checkbox" data-testid="precut-confirm-removed-cues" />我已确认移除上述字幕</label></section>
      <label v-if="draft && existingPlan" class="precut-check"><input v-model="replaceExistingPlan" type="checkbox" data-testid="precut-replace-plan" />替换现有精剪方案（当前方案会更新）</label>
    </fieldset>
    <footer class="precut-actions"><button class="precut-button primary" data-testid="precut-prepare" :disabled="busy || !canPrepare" @click="preparePlan">生成精剪方案</button></footer>
  </section>
</template>

<style scoped>
.precut-spinner{animation:precut-spin 1s linear infinite}@keyframes precut-spin{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.precut-spinner{animation:none}}.precut-workspace{display:flex;flex-direction:column;gap:12px;min-width:0;color:var(--text-body)}header,.precut-actions,.precut-meta{display:flex;flex-wrap:wrap;align-items:center;gap:8px}header,.precut-meta{justify-content:space-between}h2{margin:0;font-size:16px;color:var(--text-title)}h3{margin:0 0 8px;font-size:13px}p,.precut-caption,.precut-meta{font-size:12px;line-height:1.6}header p,.precut-caption{color:var(--text-muted)}.precut-fields{display:flex;flex-direction:column;gap:12px;min-width:0;border:0;padding:0;margin:0}.precut-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}label{display:flex;flex-direction:column;gap:5px;font-size:12px;min-width:0}input,select,textarea{box-sizing:border-box;width:100%;min-width:0;padding:8px;border:1px solid var(--border);border-radius:6px;font:inherit;color:var(--text-body);background:var(--surface-card)}textarea{resize:vertical;line-height:1.6}.precut-card{padding:12px;display:flex;flex-direction:column;gap:8px;border:1px solid var(--border);border-radius:8px;min-width:0}.candidate{display:flex;justify-content:space-between;gap:8px;align-items:center;border-top:1px solid var(--border);padding-top:8px}.candidate>div:first-child{display:flex;flex-direction:column;gap:2px;min-width:0}.candidate span,.candidate small{font-size:11px;color:var(--text-muted)}.precut-button{display:inline-flex;align-items:center;gap:5px;padding:7px 10px;border:1px solid var(--border);border-radius:6px;background:var(--surface-card);color:var(--text-body);font:inherit;font-size:12px;cursor:pointer}.precut-button:disabled{opacity:.5;cursor:default}.primary,.selected{border-color:var(--brand);color:var(--primary-text)}.precut-check{flex-direction:row;align-items:center}.precut-check input{width:auto}.precut-error{color:var(--danger);overflow-wrap:anywhere}.precut-notice{padding:10px;border:1px solid var(--border);border-radius:6px;font-size:12px}.cue{display:flex;flex-direction:column;gap:8px;border-top:1px solid var(--border);padding-top:8px}@media(max-width:680px){.precut-grid{grid-template-columns:minmax(0,1fr)}.candidate{align-items:flex-start;flex-direction:column}}
</style>
