<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { paginateItems } from '@/stores/analysis-store';
import { useVisiblePoll } from '@/composables/useVisiblePoll';
import { findDuplicateSubtitles } from '@/utils/subtitle-duplicates';
import { isSubmissionUncertain, toolResult, workspaceErrorMessage } from '@/utils/workspace-errors';
import { clearWorkspaceDraft, readWorkspaceDraft, writeWorkspaceDraft } from '@/utils/workspace-drafts';
import type { SubtitleCue, SubtitleDraftDocument } from '@/types/subtitle';
import WorkspaceDraftRecovery from './WorkspaceDraftRecovery.vue';

const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true });
const emit = defineEmits<{ close: []; 'export-result': [taskId: string]; 'confirm-export': []; 'preview-position': [assetId: string, start: number] }>();
const store = useAgentSessionStore();
const cues = ref<SubtitleCue[]>([]);
const pageSize = 50;
const page = ref(1);
const pagedCues = computed(() => paginateItems(cues.value, page.value, pageSize));
const pageOffset = computed(() => (pagedCues.value.page - 1) * pageSize);
const cueList = ref<HTMLElement | null>(null);
const locatedCueId = ref('');
const assetId = ref('');
const baseRevision = ref(0);
const baseline = ref('[]');
const srtText = ref('');
const language = ref<'zh' | 'en' | 'auto'>('zh');
const modelSize = ref<'tiny' | 'base' | 'small'>('base');
const allowDownload = ref(false);
const replaceUnsaved = ref(false);
const busy = ref(false);
const observing = ref(false);
const error = ref('');
const status = ref('');
const job = ref<{ job_id: string; state: string; asset_id: string; error?: unknown; srt_available?: boolean } | null>(null);
const waiting = ref(false);
type PendingTranscription = { id: string; assetId: string; language: 'zh' | 'en' | 'auto'; modelSize: 'tiny' | 'base' | 'small'; allowDownload: boolean };
const pendingTranscription = ref<PendingTranscription | null>(null);
const storageNotice = ref('');
const submissionUnknown = ref(false);
const unknownMessage = '提交结果待核对，请先恢复原作业';
const undo = ref<{ cues: SubtitleCue[]; assetId: string; page: number } | null>(null);
const previewTime = ref<number | null>(null);
const exportTaskId = ref('');
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
type PendingSave = { id: string; payload: Record<string, unknown> };
type SubtitleDraftContent = { cues: SubtitleCue[]; assetId: string; srtText: string;
  pendingTranscription: PendingTranscription | null };
const snapshotDocument = computed(() => {
  if (store.snapshot?.session.session_id !== store.sessionId) return null;
  const document = store.snapshot?.subtitle_draft;
  return document?.session_id === store.sessionId ? document : null;
});
const assets = computed(() => store.snapshot?.session.session_id === store.sessionId
  ? (store.snapshot?.manifest?.assets ?? []).filter(asset => /\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(asset.name || asset.path || '')) : []);
const savedAssetId = ref('');
const dirty = computed(() => JSON.stringify(cues.value) !== baseline.value || assetId.value !== savedAssetId.value);
const duplicateGroups = computed(() => findDuplicateSubtitles(cues.value));
const importReplacesEdits = computed(() => JSON.stringify(cues.value) !== baseline.value || (baseRevision.value > 0 && assetId.value !== savedAssetId.value));
const newerRevision = computed(() => snapshotDocument.value && snapshotDocument.value.revision > baseRevision.value
  ? snapshotDocument.value.revision : null);
const stateNames: Record<string, string> = { unknown: '状态待查询', queued: '排队中', pending: '等待中', running: '识别中', succeeded: '识别完成', completed: '识别完成', failed: '识别失败', interrupted: '识别中断', cancelled: '已停止' };
const terminalStates = ['succeeded', 'completed', 'failed', 'cancelled', 'interrupted', 'unknown'];
let generation = 0;
let activeSession = '';
let hydrating = false;
const pendingSave = ref<PendingSave | null>(null);
type Buffer = { cues: SubtitleCue[]; page: number; assetId: string; baseRevision: number; baseline: string; savedAssetId: string; srtText: string; job: typeof job.value;
  pending: PendingTranscription | null; pendingSave: PendingSave | null; unknown: boolean };
const buffers = new Map<string, Buffer>();

function withHydration(action: () => void) {
  const previous = hydrating;
  hydrating = true;
  try { action(); }
  finally { hydrating = previous; }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function validCues(value: unknown): SubtitleCue[] | null {
  if (!Array.isArray(value) || value.length > 100000) return null;
  const result: SubtitleCue[] = [];
  for (const item of value) {
    if (!isRecord(item) || typeof item.cue_id !== 'string' || !item.cue_id || item.cue_id.length > 256
      || typeof item.text !== 'string' || item.text.length > 10000) return null;
    const start = Number(item.start);
    const end = Number(item.end);
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end < 0) return null;
    result.push({ cue_id: item.cue_id, start, end, text: item.text });
  }
  return result;
}

function normalizePendingTranscription(value: unknown): PendingTranscription | null {
  if (!isRecord(value) || typeof value.id !== 'string' || !value.id
    || typeof value.assetId !== 'string' || !value.assetId
    || !['zh', 'en', 'auto'].includes(String(value.language))
    || !['tiny', 'base', 'small'].includes(String(value.modelSize))
    || typeof value.allowDownload !== 'boolean') return null;
  return { id: value.id, assetId: value.assetId, language: value.language as PendingTranscription['language'],
    modelSize: value.modelSize as PendingTranscription['modelSize'], allowDownload: value.allowDownload };
}

function normalizeContent(value: unknown): SubtitleDraftContent | null {
  if (!isRecord(value)) return null;
  const storedCues = validCues(value.cues);
  if (!storedCues || (value.assetId !== undefined && typeof value.assetId !== 'string')
    || (value.srtText !== undefined && typeof value.srtText !== 'string')) return null;
  return {
    cues: storedCues,
    assetId: typeof value.assetId === 'string' ? value.assetId : '',
    srtText: typeof value.srtText === 'string' ? value.srtText : '',
    pendingTranscription: normalizePendingTranscription(value.pendingTranscription),
  };
}

function normalizeBaseline(value: unknown): { cues: SubtitleCue[]; assetId?: string } | null {
  if (typeof value !== 'string' || !value) return null;
  try {
    const parsed = JSON.parse(value) as unknown;
    if (Array.isArray(parsed)) {
      const storedCues = validCues(parsed);
      return storedCues ? { cues: storedCues } : null;
    }
    if (!isRecord(parsed) || (parsed.assetId !== undefined && typeof parsed.assetId !== 'string')) return null;
    const storedCues = validCues(parsed.cues);
    return storedCues ? { cues: storedCues, assetId: typeof parsed.assetId === 'string' ? parsed.assetId : undefined } : null;
  } catch { return null; }
}

function validPendingSave(value: unknown): value is PendingSave {
  return isRecord(value) && typeof value.id === 'string' && Boolean(value.id)
    && isRecord(value.payload);
}

function loadDocument(document: SubtitleDraftDocument | null, resetPage = true) {
  withHydration(() => {
    cues.value = clone(document?.cues ?? []);
    page.value = resetPage ? 1 : pagedCues.value.page;
    locatedCueId.value = '';
    baseRevision.value = document?.revision ?? 0;
    assetId.value = document?.asset_id ?? '';
    savedAssetId.value = assetId.value;
    baseline.value = JSON.stringify(cues.value);
    undo.value = null;
    replaceUnsaved.value = false;
  });
}
function serverBaseline(): string {
  const saved = normalizeBaseline(baseline.value);
  return JSON.stringify({ cues: saved?.cues ?? [], assetId: saved?.assetId ?? savedAssetId.value });
}
function hasLocalState() {
  return dirty.value || Boolean(srtText.value) || Boolean(pendingTranscription.value) || Boolean(pendingSave.value);
}
function persistDraft(sid: string) {
  if (!sid || sid !== activeSession || hydrating) return;
  if (!hasLocalState()) {
    storageNotice.value = clearWorkspaceDraft(sid, 'subtitle');
    return;
  }
  storageNotice.value = writeWorkspaceDraft({ scope: sid, document: 'subtitle', documentId: savedAssetId.value,
    baseRevision: baseRevision.value, baseline: serverBaseline(),
    content: { cues: clone(cues.value), assetId: assetId.value, srtText: srtText.value, pendingTranscription: pendingTranscription.value },
    pendingRequest: pendingSave.value });
}
function retryDraftStorage() {
  if (!activeSession) return;
  storageNotice.value = '';
  persistDraft(activeSession);
}
function restoreLatestJob() {
  if (store.snapshot?.session.session_id !== store.sessionId || activeSession !== store.sessionId || waiting.value || observing.value) return;
  const latest = store.snapshot?.subtitle_transcription_latest;
  const pending = store.snapshot?.subtitle_transcription_pending;
  if (pending?.client_request_id) {
    pendingTranscription.value = { id: pending.client_request_id, assetId: pending.asset_id,
      language: language.value, modelSize: modelSize.value, allowDownload: false };
    submissionUnknown.value = true;
    return;
  }
  if (latest?.job_id && (!job.value || job.value.job_id === latest.job_id || submissionUnknown.value)) {
    if (!pendingTranscription.value || pendingTranscription.value.assetId === latest.asset_id) {
      if (!job.value || submissionUnknown.value) { job.value = { ...latest }; waiting.value = false; }
      pendingTranscription.value = null; submissionUnknown.value = false;
      if (error.value === unknownMessage) error.value = '';
      return;
    }
  }
}
async function recoverSubmission() {
  const token = generation;
  await perform(async () => { await store.refresh(); if (token === generation) { restoreLatestJob(); if (submissionUnknown.value) status.value = unknownMessage; } });
}
watch(() => store.sessionId, sid => {
  if (activeSession) buffers.set(activeSession, { cues: clone(cues.value), page: pagedCues.value.page, assetId: assetId.value, baseRevision: baseRevision.value,
    baseline: baseline.value, savedAssetId: savedAssetId.value, srtText: srtText.value, job: clone(job.value),
    pending: clone(pendingTranscription.value), pendingSave: clone(pendingSave.value), unknown: submissionUnknown.value });
  withHydration(() => {
    activeSession = sid;
    generation += 1;
    busy.value = false; observing.value = false; waiting.value = false; error.value = ''; status.value = '';
    exportTaskId.value = ''; previewTime.value = null; undo.value = null; allowDownload.value = false;
    locatedCueId.value = '';
    replaceUnsaved.value = false;
    pendingTranscription.value = null; pendingSave.value = null; submissionUnknown.value = false;
    const restored = readWorkspaceDraft<unknown>(sid, 'subtitle');
    storageNotice.value = restored.notice;
    const buffer = buffers.get(sid);
    const server = snapshotDocument.value;
    if (buffer) {
      cues.value = clone(buffer.cues); page.value = buffer.page; assetId.value = buffer.assetId; baseRevision.value = buffer.baseRevision;
      baseline.value = buffer.baseline; savedAssetId.value = buffer.savedAssetId; srtText.value = buffer.srtText; job.value = clone(buffer.job);
      pendingTranscription.value = clone(buffer.pending); pendingSave.value = clone(buffer.pendingSave); submissionUnknown.value = buffer.unknown;
    } else if (restored.draft) {
      const saved = restored.draft;
      const storedContent = normalizeContent(saved.content);
      if (storedContent) {
        const baselineValue = normalizeBaseline(saved.baseline);
        const storedAssetId = baselineValue?.assetId ?? saved.documentId ?? '';
        const matchesServer = Boolean(server && baselineValue && server.revision === saved.baseRevision
          && server.asset_id === baselineValue.assetId && JSON.stringify(server.cues) === JSON.stringify(baselineValue.cues));
        const matchesRevision = Boolean(server && !baselineValue && server.revision === saved.baseRevision
          && server.asset_id === storedAssetId);
        cues.value = clone(storedContent.cues);
        assetId.value = storedContent.assetId;
        savedAssetId.value = storedAssetId || (matchesRevision ? server?.asset_id ?? '' : '');
        baseRevision.value = saved.baseRevision;
        baseline.value = JSON.stringify(matchesServer ? server?.cues ?? []
          : baselineValue?.cues ?? (matchesRevision ? server?.cues ?? [] : []));
        srtText.value = storedContent.srtText;
        job.value = null;
        pendingTranscription.value = clone(storedContent.pendingTranscription);
        pendingSave.value = validPendingSave(saved.pendingRequest) ? clone(saved.pendingRequest) : null;
        submissionUnknown.value = Boolean(pendingTranscription.value);
        status.value = '已恢复本地字幕草稿';
      } else {
        loadDocument(server);
        srtText.value = '';
        job.value = null;
      }
    } else { loadDocument(server); srtText.value = ''; job.value = null; }
    restoreLatestJob();
  });
}, { immediate: true, flush: 'sync' });
watch([() => JSON.stringify(cues.value), assetId, srtText, pendingTranscription, pendingSave], () => {
  if (!hydrating) persistDraft(activeSession);
}, { flush: 'sync', deep: true });
watch(snapshotDocument, document => {
  if (hydrating || !document || busy.value) return;
  if (!dirty.value) {
    loadDocument(document, false);
    persistDraft(activeSession);
  }
  else if (document.revision > baseRevision.value) status.value = `服务端字幕已更新到 v${document.revision}，当前本地草稿保持原样。`;
}, { deep: true });
watch(() => cues.value.length, () => { page.value = pagedCues.value.page; });
watch(() => pagedCues.value.page, () => {
  if (cueList.value) cueList.value.scrollTop = 0;
}, { flush: 'post' });
watch(() => store.snapshot, restoreLatestJob, { deep: true });
const requestId = () => `subtitle_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;
function ensureResponse(response: any) {
  return toolResult(response, '字幕操作未完成，请重试。');
}
function returnedDocument(result: any, sid: string): SubtitleDraftDocument {
  const document = result.subtitle_draft;
  if (!document || document.session_id !== sid) throw new Error('字幕结果与当前会话不一致，已保留当前输入。');
  return document;
}
async function perform(action: () => Promise<void>) {
  if (busy.value || !store.sessionId) return;
  busy.value = true; error.value = ''; status.value = '';
  const token = generation;
  try { await action(); }
  catch (cause) { if (generation === token) error.value = workspaceErrorMessage(cause); }
  finally { if (generation === token) busy.value = false; }
}
async function startTranscription() {
  if (!assetId.value || !allowDownload.value || submissionUnknown.value) return;
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    if (!pendingTranscription.value) pendingTranscription.value = { id: requestId(), assetId: assetId.value,
      language: language.value, modelSize: modelSize.value, allowDownload: allowDownload.value };
    const submitted = pendingTranscription.value;
    try {
      const result = ensureResponse(await store.callTool('start_subtitle_transcription', { asset_id: submitted.assetId,
        language: submitted.language, model_size: submitted.modelSize, allow_model_download: submitted.allowDownload, client_request_id: submitted.id }));
      if (generation !== token || sid !== store.sessionId) return;
      if (!result.job_id) throw new Error('识别作业标识缺失');
      job.value = { job_id: result.job_id, state: result.state, asset_id: result.asset_id || submitted.assetId };
      pendingTranscription.value = null; submissionUnknown.value = false;
      waiting.value = !terminalStates.includes(result.state);
      status.value = '本地识别已提交，可等待结果或手动查询。';
    } catch (cause) {
      if (generation !== token || sid !== store.sessionId) return;
      if (!isSubmissionUncertain(cause)) {
        pendingTranscription.value = null; submissionUnknown.value = false; throw cause;
      }
      submissionUnknown.value = true; restoreLatestJob();
      if (submissionUnknown.value) throw new Error(unknownMessage);
    }
  });
}
async function observe() {
  if (!job.value || observing.value || !store.sessionId) return;
  const sid = store.sessionId; const token = generation; const jobId = job.value.job_id;
  observing.value = true;
  try {
    const result = ensureResponse(await store.callTool('observe_subtitle_transcription', { job_id: jobId }));
    if (generation !== token || sid !== store.sessionId || job.value?.job_id !== jobId) return;
    job.value = { ...job.value, ...result };
    if (terminalStates.includes(result.state)) waiting.value = false;
    if (result.error) error.value = typeof result.error === 'string' ? result.error : workspaceErrorMessage(result.error) || '本地识别失败';
  } catch (cause) { if (generation === token) { error.value = workspaceErrorMessage(cause); waiting.value = false; } }
  finally { if (generation === token) observing.value = false; }
}
useVisiblePoll(async () => { if (props.active && waiting.value && !busy.value) await observe(); }, 1500);
function stopWaiting() { waiting.value = false; status.value = '已停止自动等待，识别作业继续运行；可手动查询结果。'; }
async function importText() {
  if (!assetId.value || !srtText.value.trim()) return;
  if (importReplacesEdits.value && !replaceUnsaved.value) { error.value = '请先确认替换当前未保存字幕。'; return; }
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    const result = ensureResponse(await store.callTool('import_subtitle_text', { asset_id: assetId.value, text: srtText.value,
      base_revision: baseRevision.value, client_request_id: requestId() }));
    if (generation !== token || sid !== store.sessionId) return;
    loadDocument(returnedDocument(result, sid)); pendingSave.value = null; persistDraft(sid);
    status.value = `已导入字幕 v${baseRevision.value}`;
  });
}
async function importTranscription() {
  if (!job.value || !job.value.srt_available) return;
  if (importReplacesEdits.value && !replaceUnsaved.value) { error.value = '请先确认替换当前未保存字幕。'; return; }
  if (baseRevision.value > 0 && job.value.asset_id !== savedAssetId.value) { error.value = '识别作业属于其他素材，请在新会话整理该视频字幕。'; return; }
  const sid = store.sessionId; const token = generation; const jobId = job.value.job_id;
  await perform(async () => {
    const result = ensureResponse(await store.callTool('import_subtitle_transcription', { job_id: jobId, artifact_index: 0,
      base_revision: baseRevision.value, client_request_id: requestId() }));
    if (generation !== token || sid !== store.sessionId) return;
    loadDocument(returnedDocument(result, sid)); pendingSave.value = null; persistDraft(sid);
    status.value = `已导入识别字幕 v${baseRevision.value}`;
  });
}
function goPage(next: number) { page.value = paginateItems(cues.value, next, pageSize).page; }
function checkpoint() { undo.value = { cues: clone(cues.value), assetId: assetId.value, page: pagedCues.value.page }; status.value = ''; }
function undoEdit() { if (undo.value) { cues.value = clone(undo.value.cues); page.value = undo.value.page; assetId.value = undo.value.assetId; undo.value = null; } }
function addCue() {
  checkpoint(); cues.value.push({ cue_id: requestId(), start: 0, end: 1, text: '' });
  goPage(pagedCues.value.totalPages);
}
function removeCue(index: number) { checkpoint(); cues.value.splice(index, 1); }
async function save() {
  const sid = store.sessionId; const token = generation;
  if (!assetId.value || !dirty.value) return;
  await perform(async () => {
    if (cues.value.some(cue => !String(cue.start ?? '').trim() || !String(cue.end ?? '').trim()
      || !Number.isFinite(Number(cue.start)) || !Number.isFinite(Number(cue.end)) || Number(cue.start) < 0 || Number(cue.end) <= Number(cue.start))) {
      throw new Error('请填写有效字幕区间，终点须大于起点。');
    }
    const submittedCues = clone(cues.value);
    const payload = { asset_id: assetId.value, cues: submittedCues, base_revision: baseRevision.value };
    if (!pendingSave.value || JSON.stringify(pendingSave.value.payload) !== JSON.stringify(payload)) {
      pendingSave.value = { id: requestId(), payload };
      persistDraft(sid);
    }
    const request = pendingSave.value;
    if (!request) throw new Error('字幕保存请求丢失，请重试。');
    const result = ensureResponse(await store.callTool('save_subtitle_draft', { ...request.payload,
      client_request_id: request.id }));
    if (generation !== token || sid !== store.sessionId) return;
    const document = returnedDocument(result, sid);
    const unchanged = JSON.stringify(cues.value) === JSON.stringify(submittedCues)
      && assetId.value === payload.asset_id;
    if (unchanged) loadDocument(document, false);
    else {
      baseRevision.value = document.revision;
      savedAssetId.value = document.asset_id;
      baseline.value = JSON.stringify(document.cues);
    }
    pendingSave.value = null;
    persistDraft(sid);
    status.value = `已保存字幕 v${document.revision}`;
  });
}
async function reload() {
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    const result = ensureResponse(await store.callTool('get_subtitle_draft', {}));
    if (generation !== token || sid !== store.sessionId) return;
    loadDocument(returnedDocument(result, sid)); pendingSave.value = null;
    persistDraft(sid);
    status.value = `已重载字幕 v${baseRevision.value}`;
  });
}
async function exportSubtitle(format: 'srt' | 'video') {
  if (!baseRevision.value || dirty.value) return;
  const sid = store.sessionId; const token = generation;
  await perform(async () => {
    const result = ensureResponse(await store.callTool('export_subtitle', { revision: baseRevision.value, format, client_request_id: requestId() }));
    if (generation !== token || sid !== store.sessionId) return;
    if (result.requires_confirmation) { status.value = '导出摘要已准备，请在对话中确认执行。'; emit('confirm-export'); return; }
    if (!result.task_id) throw new Error('导出任务标识缺失，请重试。');
    exportTaskId.value = result.task_id; status.value = '导出任务已提交，可在任务记录查看结果。'; emit('export-result', result.task_id);
  });
}
async function locateCue(start: number, cueId: string) {
  if (!assetId.value || !Number.isFinite(Number(start)) || Number(start) < 0) return;
  const index = cues.value.findIndex(cue => cue.cue_id === cueId);
  if (index < 0) return;
  const token = generation;
  goPage(Math.floor(index / pageSize) + 1);
  locatedCueId.value = cueId;
  previewTime.value = Number(start); emit('preview-position', assetId.value, Number(start));
  await nextTick();
  if (token !== generation || locatedCueId.value !== cueId) return;
  cueList.value?.querySelector<HTMLElement>(`[data-cue-index="${index}"]`)?.scrollIntoView?.({ block: 'nearest' });
}
function timestamp(value: number) {
  if (!Number.isFinite(Number(value))) return '待填写';
  const milliseconds = Math.round(Number(value) * 1000);
  return `${String(Math.floor(milliseconds / 60000)).padStart(2, '0')}:${String(Math.floor(milliseconds / 1000) % 60).padStart(2, '0')}.${String(milliseconds % 1000).padStart(3, '0')}`;
}
</script>

<template>
  <section class="subtitle-workspace" data-testid="subtitle-workspace">
    <header><div><h2>字幕与精剪</h2><p>导入字幕或识别本地视频，逐条核对时间和文字。</p></div><button class="subtitle-button" @click="emit('close')">返回方案</button></header>
    <p v-if="!store.sessionId" class="subtitle-notice">进入具体会话后可整理字幕。</p>
    <p v-if="error" class="subtitle-error" role="alert" data-testid="subtitle-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="subtitle-status">{{ status }}</p>
    <div v-if="storageNotice" class="subtitle-notice" role="status" data-testid="subtitle-storage-notice">
      <WorkspaceDraftRecovery :scope="store.sessionId" document="subtitle" :notice="storageNotice" @retry="retryDraftStorage" />
    </div>
    <p v-if="newerRevision && dirty" class="subtitle-notice" data-testid="subtitle-new-version">已收到字幕 v{{ newerRevision }}，当前编辑仍保留。重载将替换当前输入。</p>
    <fieldset :disabled="busy || !store.sessionId" class="subtitle-fields">
      <label>视频素材<select v-model="assetId" :disabled="baseRevision > 0" data-testid="subtitle-asset" @change="status = ''"><option value="">请选择当前会话视频</option><option v-for="asset in assets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option></select></label><p v-if="baseRevision > 0" class="subtitle-caption">当前字幕绑定已保存素材，整理其他视频请新建会话。</p><label v-if="importReplacesEdits" class="subtitle-check"><input v-model="replaceUnsaved" type="checkbox" data-testid="subtitle-replace-unsaved" />替换当前未保存字幕</label>
      <section class="subtitle-card"><h3>本地语音识别</h3><div class="subtitle-grid"><label>语言<select v-model="language" data-testid="subtitle-language"><option value="zh">中文</option><option value="en">英文</option><option value="auto">自动识别</option></select></label><label>模型<select v-model="modelSize" data-testid="subtitle-model"><option value="tiny">tiny · 轻量</option><option value="base">base · 标准</option><option value="small">small · 精细</option></select></label></div><p>使用已有本地模型，缺少运行时或权重时提示配置。指定模型目录时使用该目录模型；识别结果需逐句核对。</p><label class="subtitle-check"><input v-model="allowDownload" type="checkbox" data-testid="subtitle-allow-download" />确认加载本地模型并开始识别</label><button class="subtitle-button" data-testid="subtitle-transcribe" :disabled="!assetId || !allowDownload || submissionUnknown" @click="startTranscription">开始本地识别</button>
        <div v-if="submissionUnknown" class="subtitle-notice" data-testid="subtitle-submit-unknown"><p>{{ unknownMessage }}</p><button class="subtitle-button" data-testid="subtitle-recover-submission" @click="recoverSubmission">恢复原作业</button></div><div v-if="job" class="subtitle-job" data-testid="subtitle-job"><p>{{ stateNames[job.state] || job.state }} · {{ job.job_id }}</p><div class="subtitle-actions"><button class="subtitle-button" data-testid="subtitle-observe" :disabled="observing" @click="observe">查询识别状态</button><button v-if="waiting" class="subtitle-button" data-testid="subtitle-stop-waiting" @click="stopWaiting">停止等待</button><button v-else-if="!terminalStates.includes(job.state)" class="subtitle-button" data-testid="subtitle-resume-waiting" @click="waiting = true">继续等待</button><button class="subtitle-button" data-testid="subtitle-import-job" :disabled="!job.srt_available" @click="importTranscription">导入识别字幕</button></div></div>
      </section>
      <details class="subtitle-card"><summary>粘贴SRT字幕</summary><textarea v-model="srtText" rows="7" data-testid="subtitle-srt-text" placeholder="1&#10;00:00:00,000 --> 00:00:02,000&#10;字幕内容" /><button class="subtitle-button" data-testid="subtitle-import-text" :disabled="!assetId || !srtText.trim()" @click="importText">导入SRT</button></details>
      <div class="subtitle-meta"><span>{{ baseRevision ? `字幕 v${baseRevision}` : '新字幕' }} · {{ cues.length }} 条</span><span v-if="dirty" data-testid="subtitle-unsaved">有未保存修改</span></div>
      <section class="subtitle-card" data-testid="subtitle-duplicates"><h3>疑似重复字幕（仅文本相似）</h3><p v-if="!duplicateGroups.length" class="subtitle-caption" data-testid="subtitle-duplicates-empty">未识别到文本相似的已加载字幕；本检查只比较文字，不代表没有重复，请人工核对。</p><div v-for="group in duplicateGroups" :key="group.candidates[0].cueId" class="subtitle-actions" data-testid="subtitle-duplicate-group"><span>字幕 {{ group.candidates.map(item => item.cueNumber).join('、') }} 文字相似</span><button v-for="item in group.candidates" :key="item.cueId" class="subtitle-button" data-testid="subtitle-duplicate-locate" @click="locateCue(item.start, item.cueId)">定位字幕 {{ item.cueNumber }}</button></div></section>
      <nav v-if="pagedCues.totalPages > 1" class="subtitle-actions" aria-label="字幕分页" data-testid="subtitle-pagination">
        <button type="button" class="subtitle-button" data-testid="subtitle-prev-page" :disabled="pagedCues.page <= 1" @click="goPage(pagedCues.page - 1)">上一页</button>
        <label>跳转页码<select :value="pagedCues.page" data-testid="subtitle-page" @change="goPage(Number(($event.target as HTMLSelectElement).value))">
          <option v-for="number in pagedCues.totalPages" :key="number" :value="number">第 {{ number }} 页</option>
        </select></label>
        <span data-testid="subtitle-page-info">第 {{ pagedCues.page }} / {{ pagedCues.totalPages }} 页 · 字幕 {{ pageOffset + 1 }}–{{ pageOffset + pagedCues.items.length }} / {{ cues.length }} 条</span>
        <button type="button" class="subtitle-button" data-testid="subtitle-next-page" :disabled="pagedCues.page >= pagedCues.totalPages" @click="goPage(pagedCues.page + 1)">下一页</button>
      </nav>
      <div ref="cueList" class="subtitle-cue-list" :class="{ 'subtitle-cue-list-paged': pagedCues.totalPages > 1 }">
        <article v-for="(cue, index) in pagedCues.items" :key="cue.cue_id" class="subtitle-card" :class="{ 'subtitle-cue-located': locatedCueId === cue.cue_id }" :data-cue-index="pageOffset + index" data-testid="subtitle-cue"><div class="subtitle-cue-heading"><strong>字幕 {{ pageOffset + index + 1 }}</strong><button class="subtitle-button" @click="removeCue(pageOffset + index)">删除</button></div><div class="subtitle-grid"><label>起点（秒）<input v-model.number="cue.start" type="number" min="0" step="0.01" data-testid="subtitle-cue-start" @focus="checkpoint" /></label><label>终点（秒）<input v-model.number="cue.end" type="number" min="0" step="0.01" data-testid="subtitle-cue-end" @focus="checkpoint" /></label></div><label>字幕文字<textarea v-model="cue.text" rows="2" data-testid="subtitle-cue-text" @focus="checkpoint" /></label><button class="subtitle-button" data-testid="subtitle-locate" @click="locateCue(cue.start, cue.cue_id)">定位时间 {{ timestamp(cue.start) }}</button></article>
      </div>
      <p v-if="previewTime !== null" data-testid="subtitle-position">当前定位 {{ timestamp(previewTime) }}</p>
      <div class="subtitle-actions"><button class="subtitle-button" data-testid="subtitle-add-cue" @click="addCue">新增字幕</button><button class="subtitle-button" data-testid="subtitle-undo" :disabled="!undo" @click="undoEdit">撤销上一步</button></div>
    </fieldset>
    <footer class="subtitle-actions"><button class="subtitle-button primary" data-testid="subtitle-save" :disabled="busy || !store.sessionId || !assetId || !dirty" @click="save">保存字幕</button><button class="subtitle-button" data-testid="subtitle-reload" :disabled="busy || !store.sessionId" @click="reload">重载已保存字幕</button><button class="subtitle-button" data-testid="subtitle-export-srt" :disabled="busy || !baseRevision || dirty" @click="exportSubtitle('srt')">导出SRT</button><button class="subtitle-button" data-testid="subtitle-export-video" :disabled="busy || !baseRevision || dirty" @click="exportSubtitle('video')">导出字幕视频</button></footer>
    <p v-if="exportTaskId" data-testid="subtitle-export-task">导出任务 {{ exportTaskId }}</p>
    <p class="subtitle-caption">已保存字幕可刷新恢复，未保存编辑保留在当前窗口。</p>
  </section>
</template>

<style scoped>
.subtitle-cue-list { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.subtitle-cue-list-paged { max-height: 65vh; overflow-y: auto; }
.subtitle-cue-list > .subtitle-card { flex-shrink: 0; }
.subtitle-cue-located { border-color: var(--brand); }
.subtitle-workspace { display: flex; flex-direction: column; gap: 12px; min-width: 0; color: var(--text-body); }header, .subtitle-actions, .subtitle-meta, .subtitle-cue-heading { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }header, .subtitle-cue-heading { justify-content: space-between; }h2 { margin: 0; font-size: 16px; color: var(--text-title); }h3 { margin: 0 0 8px; font-size: 13px; }p, .subtitle-caption, .subtitle-meta { font-size: 12px; line-height: 1.6; }header p, .subtitle-card p, .subtitle-caption { color: var(--text-muted); }.subtitle-fields { display: flex; flex-direction: column; gap: 12px; min-width: 0; border: 0; padding: 0; margin: 0; }.subtitle-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; min-width: 0; }input, select, textarea { box-sizing: border-box; width: 100%; min-width: 0; padding: 8px; border: 1px solid var(--border); border-radius: 6px; font: inherit; color: var(--text-body); background: var(--surface-card); }textarea { resize: vertical; line-height: 1.6; }.subtitle-card { padding: 12px; display: flex; flex-direction: column; gap: 8px; border: 1px solid var(--border); border-radius: 8px; min-width: 0; }.subtitle-button { padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-card); color: var(--text-body); font: inherit; font-size: 12px; cursor: pointer; }.subtitle-button:disabled { opacity: .5; cursor: default; }.primary { border-color: var(--brand); color: var(--primary-text); }.subtitle-check { flex-direction: row; align-items: center; }.subtitle-check input { width: auto; }.subtitle-error { color: var(--danger); overflow-wrap: anywhere; }.subtitle-notice { padding: 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 12px; }summary { cursor: pointer; font-size: 13px; }@media (max-width: 680px) { .subtitle-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
