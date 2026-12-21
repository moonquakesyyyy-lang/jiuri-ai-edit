<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import SpeechGenerationPanel from './SpeechGenerationPanel.vue';
import SpeechCompositionPanel from './SpeechCompositionPanel.vue';
import type { AgentManifestAsset } from '@/services/agent-session-api';
import type { ExecutionResult } from '@/stores/agent-session-store';
import type {
  SpeechAudioAsset,
  SpeechDraftContent,
  SpeechDraftDocument,
  SpeechGeneration,
  SpeechRenderRecord,
} from '@/types/speech';
import { clearWorkspaceDraft, readWorkspaceDraft, writeWorkspaceDraft } from '@/utils/workspace-drafts';
import WorkspaceDraftRecovery from './WorkspaceDraftRecovery.vue';

const SPEECH_DRAFT_STORAGE_KEY = 'jiuri_speech_drafts_v1';
const SPEECH_DRAFT_CORRUPT_STORAGE_KEY = 'jiuri_speech_drafts_v1_corrupt';
const MAX_SPEECH_DRAFT_SESSIONS = 100;
const MAX_SPEECH_DRAFT_SERIALIZED = 1_500_000;

withDefaults(defineProps<{ active?: boolean }>(), { active: true });
const emit = defineEmits<{
  close: [];
  'confirmation-created': [generationId: string];
  'speech-render-confirmation-created': [clientRequestId: string];
}>();
const store = useAgentSessionStore();

function emptyContent(): SpeechDraftContent {
  return {
    schema_version: 1,
    title: '',
    script: '',
    character_source: '',
    segments: [],
  };
}

const content = ref<SpeechDraftContent>(emptyContent());
const speechId = ref('');
const baseRevision = ref(0);
const baseline = ref(JSON.stringify(content.value));
const busy = ref(false);
const error = ref('');
const status = ref('');
const validation = ref<string[]>([]);
const replaceSegments = ref(false);
const replaceUnsavedOnReload = ref(false);
const storageNotice = ref('');
type PendingSave = { id: string; payload: Record<string, unknown> };
const pendingSave = ref<PendingSave | null>(null);
const dirty = computed(() => JSON.stringify(content.value) !== baseline.value);
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const requestId = (prefix: string) =>
  `${prefix}_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;

const snapshotDocument = computed(() => {
  if (store.snapshot?.session.session_id !== store.sessionId) return null;
  const document = store.snapshot?.speech_draft;
  return document?.session_id === store.sessionId ? document : null;
});
const generations = computed<SpeechGeneration[]>(() =>
  store.snapshot?.session.session_id === store.sessionId ? store.snapshot?.speech_generations ?? [] : []);
const audioAssets = computed<SpeechAudioAsset[]>(() =>
  store.snapshot?.session.session_id === store.sessionId ? store.snapshot?.speech_audio_assets ?? [] : []);
const manifestAssets = computed<AgentManifestAsset[]>(() =>
  store.snapshot?.session.session_id === store.sessionId ? store.snapshot?.manifest?.assets ?? [] : []);
const renderRecords = computed<SpeechRenderRecord[]>(() =>
  store.snapshot?.session.session_id === store.sessionId ? store.snapshot?.speech_renders ?? [] : []);
const executionResults = computed<ExecutionResult[]>(() =>
  (store as typeof store & { executionResults?: ExecutionResult[] }).executionResults ?? []);
const newerRevision = computed(() => snapshotDocument.value && snapshotDocument.value.revision > baseRevision.value
  ? snapshotDocument.value.revision : null);

type Buffer = { content: SpeechDraftContent; speechId: string; revision: number; baseline: string;
  pendingSave: PendingSave | null };
const buffers = new Map<string, Buffer>();
let activeSession = '';
let generation = 0;
let hydrating = false;

function withHydration(action: () => void) {
  const previous = hydrating;
  hydrating = true;
  try { action(); }
  finally { hydrating = previous; }
}

type StoredSpeechDraft = {
  baseRevision: number;
  speechId: string;
  content: SpeechDraftContent;
  updatedAt: string;
};

type StoredSpeechDraftState = {
  version: 1;
  records: Record<string, StoredSpeechDraft>;
};

function storage(): Storage | null {
  if (typeof window === 'undefined') return null;
  try { return window.localStorage; }
  catch { return null; }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function validPendingSave(value: unknown): value is PendingSave {
  return isRecord(value) && typeof value.id === 'string' && Boolean(value.id)
    && isRecord(value.payload);
}

function validSpeechContent(value: unknown): value is SpeechDraftContent {
  if (!isRecord(value) || value.schema_version !== 1) return false;
  if (typeof value.title !== 'string' || value.title.length > 200
    || typeof value.script !== 'string' || value.script.length > 100000
    || (value.character_source !== undefined
      && (typeof value.character_source !== 'string' || value.character_source.length > 2000))
    || !Array.isArray(value.segments) || value.segments.length > 240) return false;
  const ids = new Set<string>();
  const orders = new Set<number>();
  return value.segments.every(item => {
    if (!isRecord(item) || typeof item.segment_id !== 'string'
      || !item.segment_id || item.segment_id.length > 128
      || !Number.isSafeInteger(item.order) || Number(item.order) < 0
      || typeof item.text !== 'string' || item.text.length > 4000) return false;
    if (ids.has(item.segment_id) || orders.has(Number(item.order))) return false;
    ids.add(item.segment_id);
    orders.add(Number(item.order));
    return true;
  });
}

function normalizeStoredContent(value: SpeechDraftContent): SpeechDraftContent {
  return {
    schema_version: 1,
    title: value.title,
    script: value.script,
    character_source: value.character_source || '',
    segments: [...value.segments]
      .sort((left, right) => left.order - right.order)
      .map((item, order) => ({ ...item, order })),
  };
}

function normalizeBaseline(value: unknown): string | null {
  if (typeof value !== 'string' || !value) return null;
  try {
    const parsed = JSON.parse(value) as unknown;
    return validSpeechContent(parsed) ? JSON.stringify(normalizeStoredContent(parsed)) : null;
  } catch { return null; }
}

function safeRecords(source: Record<string, StoredSpeechDraft> = {}): Record<string, StoredSpeechDraft> {
  const records = Object.create(null) as Record<string, StoredSpeechDraft>;
  for (const [sessionId, value] of Object.entries(source)) {
    Object.defineProperty(records, sessionId, {
      configurable: true, enumerable: true, value, writable: true,
    });
  }
  return records;
}

function readStoredState(): StoredSpeechDraftState {
  const target = storage();
  if (!target) {
    storageNotice.value = '未保存口播文稿仅保留在当前窗口。';
    return { version: 1, records: safeRecords() };
  }
  let raw: string | null;
  try { raw = target.getItem(SPEECH_DRAFT_STORAGE_KEY); }
  catch {
    storageNotice.value = '未保存口播文稿仅保留在当前窗口。';
    return { version: 1, records: safeRecords() };
  }
  if (!raw) return { version: 1, records: safeRecords() };
  if (raw.length > MAX_SPEECH_DRAFT_SERIALIZED) {
    storageNotice.value = '口播草稿存储超过上限，已保留当前窗口输入。';
    return { version: 1, records: safeRecords() };
  }
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (!isRecord(parsed) || parsed.version !== 1 || !isRecord(parsed.records)) throw new Error('schema');
    const records = safeRecords();
    for (const [sessionId, value] of Object.entries(parsed.records)) {
      if (!sessionId.trim() || sessionId.length > 256 || !isRecord(value)
        || !Number.isSafeInteger(value.baseRevision) || Number(value.baseRevision) < 0
        || typeof value.speechId !== 'string' || value.speechId.length > 128
        || !validSpeechContent(value.content)) continue;
      Object.defineProperty(records, sessionId, {
        configurable: true, enumerable: true, writable: true,
        value: {
          baseRevision: Number(value.baseRevision),
          speechId: value.speechId,
          content: normalizeStoredContent(value.content),
          updatedAt: typeof value.updatedAt === 'string' ? value.updatedAt : '',
        },
      });
    }
    return { version: 1, records };
  } catch {
    try {
      target.setItem(SPEECH_DRAFT_CORRUPT_STORAGE_KEY, raw);
      target.removeItem(SPEECH_DRAFT_STORAGE_KEY);
    } catch { /* 当前窗口继续保留输入 */ }
    storageNotice.value = '口播草稿存储内容损坏，已从服务器文稿恢复。';
    return { version: 1, records: safeRecords() };
  }
}

function readStoredDraft(sessionId: string): StoredSpeechDraft | null {
  if (!sessionId) return null;
  const records = readStoredState().records;
  return Object.prototype.hasOwnProperty.call(records, sessionId) ? records[sessionId] : null;
}

function persistDraft(sessionId: string) {
  if (!sessionId || sessionId !== activeSession || hydrating || !dirty.value) return;
  if (!validSpeechContent(content.value)) {
    storageNotice.value = '口播草稿字段超过保存上限，当前输入仍保留在窗口。';
    return;
  }
  const target = storage();
  if (!target) {
    storageNotice.value = '未保存口播文稿仅保留在当前窗口。';
    return;
  }
  const value = readStoredState().records;
  if (!Object.prototype.hasOwnProperty.call(value, sessionId)
    && Object.keys(value).length >= MAX_SPEECH_DRAFT_SESSIONS) {
    storageNotice.value = '口播草稿会话数量已达上限，当前输入仍保留在窗口。';
    return;
  }
  const serializedContent = JSON.stringify(content.value);
  if (serializedContent.length > MAX_SPEECH_DRAFT_SERIALIZED) {
    storageNotice.value = '口播草稿超过保存上限，当前输入仍保留在窗口。';
    return;
  }
  const unifiedNotice = writeWorkspaceDraft({ scope: sessionId, document: 'speech', documentId: speechId.value,
    baseRevision: baseRevision.value, baseline: baseline.value, content: clone(content.value), pendingRequest: pendingSave.value });
  let legacyNotice = '';
  Object.defineProperty(value, sessionId, {
    configurable: true, enumerable: true, writable: true,
    value: {
      baseRevision: baseRevision.value,
      speechId: speechId.value,
      content: clone(content.value),
      updatedAt: new Date().toISOString(),
    },
  });
  try {
    target.setItem(SPEECH_DRAFT_STORAGE_KEY, JSON.stringify({ version: 1, records: value }));
  } catch {
    legacyNotice = '口播草稿保存在当前窗口，恢复存储后可继续保存。';
  }
  storageNotice.value = unifiedNotice || legacyNotice;
}

function clearStoredDraft(sessionId: string) {
  if (!sessionId || sessionId !== activeSession || hydrating) return;
  const target = storage();
  if (!target) return;
  const state = readStoredState();
  if (Object.prototype.hasOwnProperty.call(state.records, sessionId)) {
    delete state.records[sessionId];
    try { target.setItem(SPEECH_DRAFT_STORAGE_KEY, JSON.stringify(state)); }
    catch { /* 窗口草稿仍有效 */ }
  }
  storageNotice.value = clearWorkspaceDraft(sessionId, 'speech');
}

function retryDraftStorage() {
  if (!activeSession) return;
  storageNotice.value = '';
  persistDraft(activeSession);
}

function speechContent(document: SpeechDraftDocument | null): SpeechDraftContent {
  return document ? {
    schema_version: 1,
    title: document.title,
    script: document.script,
    character_source: document.character_source || '',
    segments: clone(document.segments),
  } : emptyContent();
}

function loadDocument(document: SpeechDraftDocument | null) {
  withHydration(() => {
    content.value = speechContent(document);
    speechId.value = document?.speech_id || '';
    baseRevision.value = document?.revision || 0;
    baseline.value = JSON.stringify(content.value);
    replaceSegments.value = false;
    replaceUnsavedOnReload.value = false;
  });
}

watch(() => store.sessionId, sid => {
  if (activeSession && (dirty.value || pendingSave.value)) {
    buffers.set(activeSession, {
      content: clone(content.value),
      speechId: speechId.value,
      revision: baseRevision.value,
      baseline: baseline.value,
      pendingSave: clone(pendingSave.value),
    });
  } else if (activeSession) {
    buffers.delete(activeSession);
  }
  withHydration(() => {
    activeSession = sid;
    generation += 1;
    busy.value = false;
    error.value = '';
    status.value = '';
    validation.value = [];
    storageNotice.value = '';
    pendingSave.value = null;
    replaceSegments.value = false;
    replaceUnsavedOnReload.value = false;
    const buffer = buffers.get(sid);
    if (buffer) {
      content.value = clone(buffer.content);
      speechId.value = buffer.speechId;
      baseRevision.value = buffer.revision;
      baseline.value = buffer.baseline;
      pendingSave.value = clone(buffer.pendingSave);
      return;
    }
    const server = snapshotDocument.value;
    const unified = readWorkspaceDraft<unknown>(sid, 'speech');
    storageNotice.value = unified.notice;
    const unifiedContent = unified.draft && validSpeechContent(unified.draft.content)
      ? normalizeStoredContent(unified.draft.content) : null;
    const legacy = unifiedContent ? null : readStoredDraft(sid);
    const stored = unifiedContent && unified.draft ? {
      baseRevision: unified.draft.baseRevision,
      speechId: unified.draft.documentId || '',
      content: unifiedContent,
      baseline: normalizeBaseline(unified.draft.baseline),
      pendingSave: validPendingSave(unified.draft.pendingRequest) ? clone(unified.draft.pendingRequest) : null,
    } : legacy ? {
      baseRevision: legacy.baseRevision,
      speechId: legacy.speechId,
      content: normalizeStoredContent(legacy.content),
      baseline: null,
      pendingSave: null,
    } : null;
    if (stored) {
      const sameServerRevision = Boolean(server && server.revision === stored.baseRevision
        && server.speech_id === stored.speechId);
      content.value = clone(stored.content);
      speechId.value = stored.speechId;
      baseRevision.value = stored.baseRevision;
      baseline.value = sameServerRevision
        ? JSON.stringify(speechContent(server))
        : stored.baseline ?? JSON.stringify(emptyContent());
      pendingSave.value = stored.pendingSave;
      status.value = '已恢复未保存口播文稿';
      return;
    }
    loadDocument(server);
  });
}, { immediate: true, flush: 'sync' });

watch(snapshotDocument, document => {
  if (hydrating || !document || busy.value) return;
  if (!dirty.value) { loadDocument(document); return; }
  if (document.revision > baseRevision.value) status.value = `服务端文稿已更新到 v${document.revision}，当前本地草稿保持原样。`;
}, { deep: true });

watch(content, () => {
  if (hydrating || !activeSession) return;
  if (dirty.value) persistDraft(activeSession);
  else clearStoredDraft(activeSession);
}, { deep: true, flush: 'sync' });

function normalizeOrders() {
  content.value.segments = content.value.segments.map((segment, index) => ({ ...segment, order: index }));
}

function edit() {
  status.value = '';
}

function splitScript() {
  error.value = '';
  status.value = '';
  if (content.value.segments.length && !replaceSegments.value) {
    error.value = '请先确认替换现有分段。';
    return;
  }
  const paragraphs = content.value.script
    .split(/\n\s*\n/)
    .map(item => item.trim())
    .filter(Boolean);
  const parts = paragraphs.length > 1 ? paragraphs : content.value.script
    .split(/\n+/)
    .map(item => item.trim())
    .filter(Boolean);
  if (!parts.length) {
    error.value = '请先填写口播文稿。';
    return;
  }
  if (parts.length > 240 || parts.some(item => item.length > 4000)) {
    error.value = '文稿分段超过 240 段或单段超过 4000 字，请精简后再分段。';
    return;
  }
  content.value.segments = parts.map((text, order) => ({
    segment_id: requestId('speech-segment'),
    order,
    text,
  }));
  replaceSegments.value = false;
  status.value = `已生成 ${parts.length} 段，保存后可准备配音。`;
}

function addSegment() {
  const order = content.value.segments.length;
  content.value.segments.push({
    segment_id: requestId('speech-segment'),
    order,
    text: '',
  });
  edit();
}

function removeSegment(index: number) {
  content.value.segments.splice(index, 1);
  normalizeOrders();
  edit();
}

function moveSegment(index: number, direction: -1 | 1) {
  const target = index + direction;
  if (target < 0 || target >= content.value.segments.length) return;
  const [segment] = content.value.segments.splice(index, 1);
  content.value.segments.splice(target, 0, segment);
  normalizeOrders();
  edit();
}

function assertContent(): SpeechDraftContent {
  const value = content.value;
  if (value.schema_version !== 1 || !value.title.trim() || !value.script.trim()
    || value.title.length > 200 || value.script.length > 100000
    || (value.character_source || '').length > 2000) {
    throw new Error('请填写标题与文稿，并核对长度限制。');
  }
  if (!value.segments.length) throw new Error('请按段落生成至少一个口播分段。');
  if (value.segments.length > 240) throw new Error('口播分段最多 240 段。');
  const ids = new Set<string>();
  for (const [index, segment] of value.segments.entries()) {
    if (!segment.segment_id || ids.has(segment.segment_id)) throw new Error('分段编号缺失或重复。');
    if (!segment.text.trim() || segment.text.length > 4000) throw new Error(`第 ${index + 1} 段文字不能为空且不超过 4000 字。`);
    ids.add(segment.segment_id);
  }
  normalizeOrders();
  return clone(content.value);
}

function resultDocument(response: any, sid: string): SpeechDraftDocument | null {
  const result = response?.result;
  const document = result?.speech_draft ?? result?.document ?? (result?.speech_id ? result : null);
  if (document && document.session_id !== sid) {
    throw new Error('口播文稿结果属于其他会话，当前输入已保留。');
  }
  return document?.session_id === sid ? document : null;
}

function assertResponse(response: any) {
  if (response?.ok === false) {
    throw new Error(response?.error?.message || response?.result?.message || '口播操作未完成，请重试。');
  }
}

async function save() {
  if (busy.value || !store.sessionId || !dirty.value) return;
  const sid = store.sessionId;
  const token = generation;
  busy.value = true;
  error.value = '';
  status.value = '';
  try {
    const submitted = assertContent();
    const submittedJson = JSON.stringify(submitted);
    if (!pendingSave.value || JSON.stringify(pendingSave.value.payload.content) !== submittedJson
      || pendingSave.value.payload.base_revision !== baseRevision.value) {
      pendingSave.value = { id: requestId('speech-draft'), payload: { content: submitted,
        base_revision: baseRevision.value, source_text: submitted.script } };
      persistDraft(sid);
    }
    const response = await store.callTool(baseRevision.value ? 'update_speech_draft' : 'prepare_speech_draft',
      { ...pendingSave.value.payload, client_request_id: pendingSave.value.id });
    if (token !== generation || sid !== store.sessionId) return;
    assertResponse(response);
    const document = resultDocument(response, sid) ?? snapshotDocument.value;
    if (!document || document.revision <= baseRevision.value) {
      throw new Error('保存结果尚未恢复，请重载文稿核对版本。');
    }
    if (JSON.stringify(content.value) === submittedJson) loadDocument(document);
    else {
      speechId.value = document.speech_id;
      baseRevision.value = document.revision;
      baseline.value = JSON.stringify({
        schema_version: 1,
        title: document.title,
        script: document.script,
        character_source: document.character_source || '',
        segments: clone(document.segments),
      });
    }
    buffers.delete(sid);
    pendingSave.value = null;
    if (dirty.value) persistDraft(sid);
    else clearStoredDraft(sid);
    status.value = `已保存文稿 v${document.revision}`;
  } catch (cause) {
    if (token === generation) error.value = (cause as Error).message;
  } finally {
    if (token === generation) busy.value = false;
  }
}

async function reload() {
  if (busy.value || !store.sessionId) return;
  if (dirty.value && !replaceUnsavedOnReload.value) {
    error.value = '请先勾选确认替换当前未保存文稿。';
    return;
  }
  const sid = store.sessionId;
  const token = generation;
  busy.value = true;
  error.value = '';
  status.value = '';
  try {
    const response = await store.callTool('get_speech_draft', {});
    if (token !== generation || sid !== store.sessionId) return;
    assertResponse(response);
    const document = resultDocument(response, sid) ?? snapshotDocument.value;
    if (!document) throw new Error('当前会话还没有已保存口播文稿。');
    loadDocument(document); pendingSave.value = null;
    buffers.delete(sid);
    clearStoredDraft(sid);
    status.value = `已重载文稿 v${document.revision}`;
  } catch (cause) {
    if (token === generation) error.value = (cause as Error).message;
  } finally {
    if (token === generation) busy.value = false;
  }
}

async function validate() {
  if (busy.value || !store.sessionId || !baseRevision.value || dirty.value) return;
  const sid = store.sessionId;
  const token = generation;
  busy.value = true;
  error.value = '';
  validation.value = [];
  try {
    const response = await store.callTool('validate_speech_draft', { revision: baseRevision.value });
    if (token !== generation || sid !== store.sessionId) return;
    assertResponse(response);
    const result = response?.result ?? {};
    const issues = result.issues ?? result.errors ?? [];
    validation.value = Array.isArray(issues)
      ? issues.map((issue: unknown) => typeof issue === 'string' ? issue
        : String((issue as { message?: string })?.message || JSON.stringify(issue)))
      : [String(issues)];
    status.value = validation.value.length || result.valid === false ? '文稿检查已完成，请查看待补充内容。' : '文稿检查通过';
  } catch (cause) {
    if (token === generation) error.value = (cause as Error).message;
  } finally {
    if (token === generation) busy.value = false;
  }
}
</script>

<template>
  <section class="speech-workspace" data-testid="speech-draft-workspace">
    <header class="speech-workspace-head">
      <div><h2>口播文稿与配音</h2><p>整理文稿和分段，保存后生成配音，试听确认再采纳音轨。</p></div>
      <button type="button" class="speech-workspace-button" @click="emit('close')">返回方案</button>
    </header>
    <p v-if="!store.sessionId" class="speech-workspace-notice">进入具体创作后可保存口播文稿。</p>
    <p v-if="error" class="speech-workspace-error" role="alert" data-testid="speech-draft-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="speech-draft-status">{{ status }}</p>
    <div v-if="storageNotice" class="speech-workspace-notice" role="status" data-testid="speech-draft-storage-notice">
      <WorkspaceDraftRecovery :scope="store.sessionId" document="speech" :notice="storageNotice" @retry="retryDraftStorage" />
    </div>
    <p v-if="newerRevision && dirty" class="speech-workspace-notice" data-testid="speech-draft-new-version">
      已收到文稿 v{{ newerRevision }}，当前编辑仍保留。重载将替换当前输入。
    </p>
    <fieldset :disabled="!store.sessionId" class="speech-workspace-fields" @input="edit">
      <div class="speech-workspace-meta"><span>{{ baseRevision ? `文稿 v${baseRevision}` : '新文稿' }} · {{ content.segments.length }} 段</span><span v-if="dirty" data-testid="speech-draft-unsaved">有未保存修改</span></div>
      <label>标题<input v-model="content.title" data-testid="speech-draft-title" placeholder="例如：家庭阅读口播" /></label>
      <label>口播文稿<textarea v-model="content.script" rows="7" data-testid="speech-draft-script" placeholder="按空行或换行整理口播段落。" /></label>
      <div class="speech-workspace-actions">
        <label v-if="content.segments.length" class="speech-workspace-check"><input v-model="replaceSegments" type="checkbox" data-testid="speech-draft-replace-segments" />替换现有分段</label>
        <button type="button" class="speech-workspace-button" data-testid="speech-draft-split" :disabled="busy" @click="splitScript">按段落生成分段</button>
      </div>
      <article v-for="(segment, index) in content.segments" :key="segment.segment_id" class="speech-segment-card" data-testid="speech-segment">
        <div class="speech-segment-head">
          <strong>第 {{ index + 1 }} 段 · {{ segment.text.length }} 字</strong>
          <div class="speech-workspace-actions">
            <button type="button" class="speech-workspace-button" :disabled="busy || index === 0" @click="moveSegment(index, -1)">上移</button>
            <button type="button" class="speech-workspace-button" :disabled="busy || index === content.segments.length - 1" @click="moveSegment(index, 1)">下移</button>
            <button type="button" class="speech-workspace-button" :disabled="busy" @click="removeSegment(index)">删除</button>
          </div>
        </div>
        <textarea v-model="segment.text" rows="3" :data-testid="`speech-segment-text-${segment.segment_id}`" />
      </article>
      <button type="button" class="speech-workspace-button" data-testid="speech-add-segment" :disabled="busy" @click="addSegment">新增分段</button>
    </fieldset>
    <ul v-if="validation.length" class="speech-workspace-validation" data-testid="speech-validation">
      <li v-for="(issue, index) in validation" :key="index">{{ issue }}</li>
    </ul>
    <SpeechGenerationPanel
      v-if="speechId && baseRevision"
      :session-id="store.sessionId"
      :speech-id="speechId"
      :draft-revision="baseRevision"
      :segments="content.segments"
      :dirty="dirty"
      :parent-busy="busy"
      :generations="generations"
      :audio-assets="audioAssets"
      :pending-confirmations="store.pendingConfirmations"
      @confirmation-created="generationId => emit('confirmation-created', generationId)"
    />
    <SpeechCompositionPanel
      v-if="speechId && baseRevision"
      :session-id="store.sessionId"
      :speech-id="speechId"
      :draft-revision="baseRevision"
      :segments="content.segments"
      :dirty="dirty"
      :parent-busy="busy"
      :videos="manifestAssets"
      :audio-assets="audioAssets"
      :generations="generations"
      :pending-confirmations="store.pendingConfirmations"
      :renders="renderRecords"
      :results="executionResults"
      @confirmation-created="clientRequestId => emit('speech-render-confirmation-created', clientRequestId)"
    />
    <footer class="speech-workspace-actions">
      <button type="button" class="speech-workspace-button primary" data-testid="speech-draft-save"
        :disabled="busy || !store.sessionId || !dirty" @click="save">{{ busy ? '处理中…' : baseRevision ? '保存文稿' : '创建文稿' }}</button>
      <button type="button" class="speech-workspace-button" data-testid="speech-draft-validate"
        :disabled="busy || !baseRevision || dirty || !store.sessionId" @click="validate">检查已保存文稿</button>
      <label v-if="dirty" class="speech-workspace-check"><input v-model="replaceUnsavedOnReload" type="checkbox"
        data-testid="speech-draft-confirm-reload" />确认重载并替换未保存内容</label>
      <button type="button" class="speech-workspace-button" data-testid="speech-draft-reload"
        :disabled="busy || !store.sessionId" @click="reload">重载文稿</button>
    </footer>
  </section>
</template>

<style scoped>
.speech-workspace { display: flex; flex-direction: column; gap: 12px; min-width: 0; color: var(--text-body); }
.speech-workspace-head, .speech-workspace-meta, .speech-workspace-actions, .speech-segment-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.speech-workspace-head, .speech-segment-head { justify-content: space-between; }.speech-workspace-head h2 { margin: 0; font-size: 16px; color: var(--text-title); }.speech-workspace-head p { margin: 4px 0 0; font-size: 12px; color: var(--text-muted); }
.speech-workspace-fields { display: flex; flex-direction: column; gap: 10px; min-width: 0; margin: 0; padding: 0; border: 0; }.speech-workspace-fields > label { display: flex; flex-direction: column; gap: 5px; min-width: 0; font-size: 12px; }
.speech-workspace input:not([type="checkbox"]), .speech-workspace textarea { box-sizing: border-box; width: 100%; min-width: 0; padding: 8px; border: 1px solid var(--border); border-radius: 6px; color: var(--text-body); background: var(--surface-card); font: inherit; }.speech-workspace textarea { resize: vertical; line-height: 1.6; }
.speech-workspace-button { padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-card); color: var(--text-body); font: inherit; font-size: 12px; cursor: pointer; }.speech-workspace-button.primary { border-color: var(--brand); color: var(--primary-text); }.speech-workspace-button:disabled { opacity: .5; cursor: default; }
.speech-workspace-check { flex-direction: row !important; align-items: center; }.speech-workspace-check input { width: auto; }
.speech-segment-card { display: flex; flex-direction: column; gap: 8px; padding: 10px; border: 1px solid var(--border); border-radius: 6px; }.speech-segment-head strong { font-size: 13px; color: var(--text-title); }
.speech-workspace-notice, .speech-workspace-validation { margin: 0; padding: 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 12px; }.speech-workspace-error { margin: 0; font-size: 12px; color: var(--danger, #b45050); overflow-wrap: anywhere; }
@media (max-width: 680px) { .speech-workspace-actions .speech-workspace-button { width: 100%; } }
</style>
