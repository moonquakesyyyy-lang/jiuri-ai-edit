<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { findDuplicateSubtitles } from '@/utils/subtitle-duplicates';
import WorkspaceDraftRecovery from './WorkspaceDraftRecovery.vue';
import {
  sentenceEditApi,
  type ImportSubtitleRequest,
  type SaveSentenceDocumentRequest,
  type SentenceCue,
  type SentenceDocument,
  type SentencePlanRequest,
  type SentenceSourceFingerprint,
} from '@/services/sentence-edit-api';
import { readWorkspaceDraft, writeWorkspaceDraft } from '@/utils/workspace-drafts';

withDefaults(defineProps<{ active?: boolean }>(), { active: true });
const emit = defineEmits<{
  close: [];
  'preview-position': [assetId: string, start: number];
  'focus-plan': [];
}>();
const store = useAgentSessionStore();

type AssetDraft = {
  text: string;
  baseline: string;
  baseRevision: number;
  saveRequest: Readonly<SaveSentenceDocumentRequest> | null;
};
type SelectedSentence = {
  assetId: string;
  revision: number;
  cueId: string;
  start: number;
  end: number;
  text: string;
};
type FlatCue = SentenceCue & {
  assetId: string;
  revision: number;
};
type SessionBuffer = {
  documents: SentenceDocument[];
  selectionVersion: string;
  drafts: Record<string, AssetDraft>;
  selections: SelectedSentence[];
  activeAssetId: string;
  replaceExistingPlan: boolean;
  pendingPlanRequest: SentencePlanRequest | null;
  planRequestBlocked: boolean;
  importRequest: Readonly<ImportSubtitleRequest> | null;
};

const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const requestId = (prefix: string) =>
  `${prefix}_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;

const documents = ref<SentenceDocument[]>([]);
const selectionVersion = ref('');
const drafts = ref<Record<string, AssetDraft>>({});
const selections = ref<SelectedSentence[]>([]);
const activeAssetId = ref('');
const replaceExistingPlan = ref(false);
const loading = ref(false);
const saving = ref(false);
const planning = ref(false);
const importing = ref(false);
const replaceUnsaved = ref(false);
const importRequest = ref<Readonly<ImportSubtitleRequest> | null>(null);
const error = ref('');
const status = ref('');
const previewTime = ref<number | null>(null);
const planValidation = ref<string[]>([]);
const pendingPlanRequest = ref<SentencePlanRequest | null>(null);
const planRequestBlocked = ref(false);
const buffers = new Map<string, SessionBuffer>();
let activeSession = '';
let generation = 0;
let loadToken = 0;
const storageNotice = ref('');
let hydrating = false;
let restoredSelectionNotice = false;
let restoredWorkspaceNotice = false;
let preserveStoredRecord = false;
onBeforeUnmount(() => { generation++; loadToken++; });

const isRecord = (value: unknown): value is Record<string, any> => Boolean(value)
  && typeof value === 'object' && !Array.isArray(value);
const isFiniteNumber = (value: unknown): value is number => typeof value === 'number'
  && Number.isFinite(value);
const nonEmptyString = (value: unknown): value is string => typeof value === 'string'
  && value.length > 0;

type StoredSentence = {
  schema_version: 1;
  documents: SentenceDocument[];
  selectionVersion: string;
  drafts: Record<string, AssetDraft>;
  selections: SelectedSentence[];
  activeAssetId: string;
  pendingPlanRequest: SentencePlanRequest | null;
  planRequestBlocked: boolean;
  importRequest: ImportSubtitleRequest | null;
};

function withHydration(action: () => void) {
  const previous = hydrating;
  hydrating = true;
  try { action(); }
  finally { hydrating = previous; }
}

function validFingerprint(value: unknown): value is SentenceSourceFingerprint {
  return isRecord(value) && nonEmptyString(value.path)
    && isFiniteNumber(value.size) && value.size >= 0
    && isFiniteNumber(value.mtime_ns) && value.mtime_ns >= 0
    && (value.sha256 === undefined || typeof value.sha256 === 'string');
}

function validDocument(value: unknown): value is SentenceDocument {
  if (!isRecord(value) || !nonEmptyString(value.asset_id)
    || !Number.isSafeInteger(value.revision) || value.revision < 0
    || !Array.isArray(value.cues) || value.cues.length > 5000
    || !validFingerprint(value.source_fingerprint)) return false;
  const ids = new Set<string>();
  return value.cues.every((cue: unknown) => {
    if (!isRecord(cue) || !nonEmptyString(cue.cue_id) || ids.has(cue.cue_id)
      || !isFiniteNumber(cue.start) || cue.start < 0
      || !isFiniteNumber(cue.end) || cue.end <= cue.start
      || typeof cue.text !== 'string' || cue.text.length > 20000) return false;
    ids.add(cue.cue_id);
    return true;
  });
}

function validSaveRequest(value: unknown): value is SaveSentenceDocumentRequest {
  return isRecord(value) && typeof value.text === 'string' && value.text.length <= 500000
    && Number.isSafeInteger(value.base_revision) && value.base_revision >= 0
    && nonEmptyString(value.client_request_id);
}

function validAssetDraft(value: unknown): value is AssetDraft {
  return isRecord(value) && typeof value.text === 'string' && value.text.length <= 500000
    && typeof value.baseline === 'string' && value.baseline.length <= 500000
    && Number.isSafeInteger(value.baseRevision) && value.baseRevision >= 0
    && (value.saveRequest === null || validSaveRequest(value.saveRequest));
}

function validSelection(value: unknown): value is SelectedSentence {
  return isRecord(value) && nonEmptyString(value.assetId)
    && Number.isSafeInteger(value.revision) && value.revision >= 0
    && nonEmptyString(value.cueId) && isFiniteNumber(value.start) && value.start >= 0
    && isFiniteNumber(value.end) && value.end > value.start
    && typeof value.text === 'string' && value.text.length <= 20000;
}

function validPlanRequest(value: unknown): value is SentencePlanRequest {
  return isRecord(value) && typeof value.selection_version === 'string'
    && value.selection_version.length > 0 && value.selection_version.length <= 500
    && Number.isSafeInteger(value.base_plan_revision) && value.base_plan_revision >= 0
    && typeof value.replace_existing_plan === 'boolean'
    && nonEmptyString(value.client_request_id)
    && Array.isArray(value.selections) && value.selections.length > 0
    && value.selections.length <= 5000
    && value.selections.every((item: unknown) => isRecord(item)
      && nonEmptyString(item.asset_id)
      && Number.isSafeInteger(item.revision) && item.revision >= 0
      && nonEmptyString(item.cue_id));
}

function validImportRequest(value: unknown): value is ImportSubtitleRequest {
  return isRecord(value) && nonEmptyString(value.asset_id)
    && Number.isSafeInteger(value.subtitle_revision) && value.subtitle_revision >= 1
    && Number.isSafeInteger(value.base_revision) && value.base_revision >= 0
    && nonEmptyString(value.client_request_id);
}

function validStoredSentence(value: unknown): StoredSentence | null {
  if (!isRecord(value) || value.schema_version !== 1) return null;
  if (!Array.isArray(value.documents) || value.documents.length > 100
    || !value.documents.every(validDocument)
    || typeof value.selectionVersion !== 'string' || value.selectionVersion.length > 500
    || !isRecord(value.drafts) || Object.keys(value.drafts).length > 100
    || !Object.entries(value.drafts).every(([assetId, draft]) => nonEmptyString(assetId)
      && validAssetDraft(draft))
    || !Array.isArray(value.selections) || value.selections.length > 5000
    || !value.selections.every(validSelection)
    || typeof value.activeAssetId !== 'string' || value.activeAssetId.length > 500
    || !(value.pendingPlanRequest === null || validPlanRequest(value.pendingPlanRequest))
    || typeof value.planRequestBlocked !== 'boolean'
    || !(value.importRequest === null || validImportRequest(value.importRequest))) return null;
  return value as StoredSentence;
}

function freezePlanRequest(request: SentencePlanRequest): SentencePlanRequest {
  request.selections.forEach(selection => Object.freeze(selection));
  Object.freeze(request.selections);
  return Object.freeze(request);
}

function resetPlanRequest() {
  if (busy.value) return;
  preserveStoredRecord = false;
  pendingPlanRequest.value = null;
  planRequestBlocked.value = false;
}

const manifestAssets = computed(() => store.snapshot?.session?.session_id === store.sessionId
  ? store.snapshot?.manifest?.assets ?? [] : []);
const assetOptions = computed(() => {
  const result = new Map<string, string>();
  manifestAssets.value.forEach(asset => result.set(asset.asset_id, asset.name || asset.asset_id));
  documents.value.forEach(document => {
    if (!result.has(document.asset_id)) result.set(document.asset_id, document.asset_id);
  });
  return [...result].map(([asset_id, name]) => ({ asset_id, name }));
});
const activeDraft = computed<AssetDraft | null>(() => activeAssetId.value
  ? drafts.value[activeAssetId.value] ?? null : null);
const activeDocument = computed<SentenceDocument | null>(() => documents.value.find(
  document => document.asset_id === activeAssetId.value
) ?? null);
const activeDirty = computed(() => Boolean(activeDraft.value
  && activeDraft.value.text !== activeDraft.value.baseline));
const activeConflict = computed(() => Boolean(activeDraft.value && activeDocument.value
  && (activeDirty.value || Boolean(activeDraft.value.saveRequest))
  && activeDraft.value.baseRevision !== activeDocument.value.revision));
const planRevision = computed(() => store.snapshot?.session?.session_id === store.sessionId
  ? Number(store.snapshot?.plan?.revision ?? store.snapshot?.session?.plan_revision ?? 0) : 0);
const hasExistingPlan = computed(() => planRevision.value > 0 || Boolean(store.plan));
const busy = computed(() => loading.value || saving.value || planning.value || importing.value);
const savedSubtitle = computed(() => {
  if (!store.sessionId || store.snapshot?.session?.session_id !== store.sessionId) return null;
  const subtitle = store.snapshot.subtitle_draft;
  return subtitle?.session_id === store.sessionId && subtitle.asset_id === activeAssetId.value
    && manifestAssets.value.some(asset => asset.asset_id === subtitle.asset_id)
    && Number.isSafeInteger(subtitle.revision) && subtitle.revision > 0 ? subtitle : null;
});
const importContext = computed(() => JSON.stringify([
  store.sessionId, activeAssetId.value, savedSubtitle.value?.revision ?? null,
  activeDocument.value?.revision ?? activeDraft.value?.baseRevision ?? 0,
  activeDraft.value?.text, activeDraft.value?.baseline,
]));
const canImport = computed(() => Boolean(savedSubtitle.value && !busy.value
  && (!activeDirty.value || replaceUnsaved.value)));
const anyDraftDirty = computed(() => Object.values(drafts.value).some(
  draft => draft.text !== draft.baseline
));
const canPlan = computed(() => Boolean(store.sessionId && !busy.value && !anyDraftDirty.value
  && !planRequestBlocked.value && (pendingPlanRequest.value || (selectionVersion.value && selections.value.length))));
const totalDuration = computed(() => selections.value.reduce(
  (total, sentence) => total + Math.max(0, sentence.end - sentence.start), 0
));
const flatCues = computed<FlatCue[]>(() => documents.value.flatMap(document => document.cues.map(cue => ({
  ...cue,
  cue_id: `${document.asset_id}\u0000${cue.cue_id}`,
  assetId: document.asset_id,
  revision: document.revision,
}))));
const flatCueMap = computed(() => new Map(flatCues.value.map(cue => [cue.cue_id, cue])));
const duplicateGroups = computed(() => findDuplicateSubtitles(flatCues.value));

function assetName(assetId: string): string {
  return assetOptions.value.find(asset => asset.asset_id === assetId)?.name || assetId;
}

function emptyDraft(): AssetDraft {
  return { text: '', baseline: '', baseRevision: 0, saveRequest: null };
}

function ensureDraft(assetId: string, document?: SentenceDocument): AssetDraft {
  if (!drafts.value[assetId]) {
    drafts.value[assetId] = { ...emptyDraft(), baseRevision: document?.revision ?? 0 };
  }
  return drafts.value[assetId];
}

function formatTime(value: number): string {
  if (!Number.isFinite(Number(value))) return '待核对';
  const milliseconds = Math.max(0, Math.round(Number(value) * 1000));
  return `${String(Math.floor(milliseconds / 60000)).padStart(2, '0')}:${String(Math.floor(milliseconds / 1000) % 60).padStart(2, '0')}.${String(milliseconds % 1000).padStart(3, '0')}`;
}

function srtTime(value: number): string {
  const milliseconds = Math.max(0, Math.round(Number(value) * 1000));
  return `${String(Math.floor(milliseconds / 3600000)).padStart(2, '0')}:${String(Math.floor(milliseconds / 60000) % 60).padStart(2, '0')}:${String(Math.floor(milliseconds / 1000) % 60).padStart(2, '0')},${String(milliseconds % 1000).padStart(3, '0')}`;
}

function formatSrt(cues: SentenceCue[]): string {
  return cues.map((cue, index) => `${index + 1}\n${srtTime(cue.start)} --> ${srtTime(cue.end)}\n${cue.text}`).join('\n\n');
}

function fingerprintLabel(fingerprint: SentenceSourceFingerprint): string {
  return `${(fingerprint.size / 1024 / 1024).toFixed(1)} MB · ${fingerprint.sha256 ? '内容指纹已绑定' : '文件信息已绑定'}`;
}

function applyDocuments(nextDocuments: SentenceDocument[], version: string) {
  documents.value = nextDocuments;
  selectionVersion.value = version;
  nextDocuments.forEach(document => {
    const draft = ensureDraft(document.asset_id, document);
    const formatted = formatSrt(document.cues);
    const dirty = Boolean(draft.text || draft.baseline) && draft.text !== draft.baseline;
    if (!dirty && !draft.saveRequest) {
      draft.text = formatted;
      draft.baseline = formatted;
      draft.baseRevision = document.revision;
      draft.saveRequest = null;
    }
  });
  assetOptions.value.forEach(asset => ensureDraft(asset.asset_id));
  const valid = new Set(nextDocuments.flatMap(document => document.cues.map(
    cue => `${document.asset_id}\u0000${document.revision}\u0000${cue.cue_id}`
  )));
  const beforeSelections = selections.value.length;
  selections.value = selections.value.filter(sentence => valid.has(
    `${sentence.assetId}\u0000${sentence.revision}\u0000${sentence.cueId}`
  ));
  if (restoredSelectionNotice && selections.value.length < beforeSelections) {
    status.value = '本地选句属于旧版句段，已失效，请重新勾选。';
  }
  restoredSelectionNotice = false;
}

function isSelected(document: SentenceDocument, cue: SentenceCue): boolean {
  return selections.value.some(sentence => sentence.assetId === document.asset_id
    && sentence.revision === document.revision && sentence.cueId === cue.cue_id);
}

function setSelection(document: SentenceDocument, cue: SentenceCue, checked: boolean) {
  if (busy.value) return;
  preserveStoredRecord = false;
  const index = selections.value.findIndex(sentence => sentence.assetId === document.asset_id
    && sentence.revision === document.revision && sentence.cueId === cue.cue_id);
  if (checked && index < 0) {
    selections.value.push({
      assetId: document.asset_id,
      revision: document.revision,
      cueId: cue.cue_id,
      start: cue.start,
      end: cue.end,
      text: cue.text,
    });
  } else if (!checked && index >= 0) {
    selections.value.splice(index, 1);
  } else return;
  resetPlanRequest();
}

function moveSelected(index: number, direction: -1 | 1) {
  if (busy.value) return;
  preserveStoredRecord = false;
  const target = index + direction;
  if (target < 0 || target >= selections.value.length) return;
  const [sentence] = selections.value.splice(index, 1);
  selections.value.splice(target, 0, sentence);
  resetPlanRequest();
}

function removeSelected(index: number) {
  if (busy.value) return;
  preserveStoredRecord = false;
  selections.value.splice(index, 1);
  resetPlanRequest();
}

function locate(assetId: string, start: number) {
  if (!assetId || !Number.isFinite(Number(start)) || Number(start) < 0) return;
  previewTime.value = Number(start);
  emit('preview-position', assetId, Number(start));
}

function locateDuplicate(cueId: string) {
  const cue = flatCueMap.value.get(cueId);
  if (cue) locate(cue.assetId, cue.start);
}

function duplicateSource(cueId: string): string {
  const cue = flatCueMap.value.get(cueId);
  return cue ? `${assetName(cue.assetId)} ${formatTime(cue.start)}` : '未知来源';
}

function setDraftText(value: string) {
  if (!activeAssetId.value) return;
  preserveStoredRecord = false;
  const draft = ensureDraft(activeAssetId.value);
  draft.text = value;
  if (draft.saveRequest?.text !== value) draft.saveRequest = null;
}

function saveBuffer(sessionId: string) {
  if (!sessionId) return;
  buffers.set(sessionId, {
    documents: clone(documents.value),
    selectionVersion: selectionVersion.value,
    drafts: clone(drafts.value),
    selections: clone(selections.value),
    activeAssetId: activeAssetId.value,
    replaceExistingPlan: replaceExistingPlan.value,
    pendingPlanRequest: clone(pendingPlanRequest.value),
    planRequestBlocked: planRequestBlocked.value,
    importRequest: clone(importRequest.value),
  });
}

function restoreBuffer(sessionId: string) {
  const buffer = buffers.get(sessionId);
  if (!buffer) {
    documents.value = [];
    selectionVersion.value = '';
    drafts.value = {};
    selections.value = [];
    activeAssetId.value = '';
    replaceExistingPlan.value = false;
    pendingPlanRequest.value = null;
    planRequestBlocked.value = false;
    importRequest.value = null;
    return;
  }
  documents.value = clone(buffer.documents);
  selectionVersion.value = buffer.selectionVersion;
  drafts.value = clone(buffer.drafts);
  Object.values(drafts.value).forEach(draft => {
    if (draft.saveRequest) draft.saveRequest = Object.freeze(draft.saveRequest);
  });
  selections.value = clone(buffer.selections);
  activeAssetId.value = buffer.activeAssetId;
  replaceExistingPlan.value = buffer.replaceExistingPlan;
  pendingPlanRequest.value = buffer.pendingPlanRequest ? freezePlanRequest(clone(buffer.pendingPlanRequest)) : null;
  planRequestBlocked.value = buffer.planRequestBlocked;
  importRequest.value = buffer.importRequest ? Object.freeze(clone(buffer.importRequest)) : null;
}

function persistSentence() {
  if (!activeSession || activeSession !== store.sessionId || hydrating
    || preserveStoredRecord) return;
  const meaningful = documents.value.length > 0 || Boolean(selectionVersion.value)
    || selections.value.length > 0 || Boolean(pendingPlanRequest.value)
    || Boolean(importRequest.value)
    || Object.values(drafts.value).some(draft => Boolean(draft.text || draft.baseline || draft.saveRequest));
  if (!meaningful) return;
  const content: StoredSentence = {
    schema_version: 1,
    documents: clone(documents.value),
    selectionVersion: selectionVersion.value,
    drafts: clone(drafts.value),
    selections: clone(selections.value),
    activeAssetId: activeAssetId.value,
    pendingPlanRequest: clone(pendingPlanRequest.value),
    planRequestBlocked: planRequestBlocked.value,
    importRequest: clone(importRequest.value),
  };
  storageNotice.value = writeWorkspaceDraft<StoredSentence>({
    scope: activeSession,
    document: 'sentence',
    documentId: activeAssetId.value || undefined,
    baseRevision: activeDraft.value?.baseRevision ?? activeDocument.value?.revision ?? 0,
    baseline: activeDraft.value?.baseline ?? '',
    content,
    pendingRequest: pendingPlanRequest.value
      ? { id: pendingPlanRequest.value.client_request_id, payload: clone(pendingPlanRequest.value) }
      : null,
  });
}

function restoreStoredSentence(sessionId: string): 'restored' | 'empty' | 'invalid' {
  const restored = readWorkspaceDraft<unknown>(sessionId, 'sentence');
  storageNotice.value = restored.notice;
  if (!restored.draft) return 'empty';
  const stored = validStoredSentence(restored.draft.content);
  if (!stored) return 'invalid';
  withHydration(() => {
    documents.value = clone(stored.documents);
    selectionVersion.value = stored.selectionVersion;
    drafts.value = clone(stored.drafts);
    Object.values(drafts.value).forEach(draft => {
      if (draft.saveRequest) draft.saveRequest = Object.freeze(draft.saveRequest);
    });
    selections.value = clone(stored.selections);
    activeAssetId.value = stored.activeAssetId;
    replaceExistingPlan.value = false;
    replaceUnsaved.value = false;
    pendingPlanRequest.value = stored.pendingPlanRequest
      ? freezePlanRequest(clone(stored.pendingPlanRequest)) : null;
    planRequestBlocked.value = stored.planRequestBlocked;
    importRequest.value = stored.importRequest
      ? Object.freeze(clone(stored.importRequest)) : null;
    restoredSelectionNotice = stored.selections.length > 0;
    restoredWorkspaceNotice = true;
  });
  return 'restored';
}
function retryPersist() {
  preserveStoredRecord = false;
  persistSentence();
}

async function loadSentences(silent = false, discardAssetId = '') {
  const sessionId = store.sessionId;
  if (!sessionId) return;
  const token = generation;
  const run = ++loadToken;
  loading.value = true;
  if (!silent) {
    error.value = '';
    status.value = '';
  }
  try {
    const response = await sentenceEditApi.getSessionSentences(sessionId);
    if (token !== generation || sessionId !== store.sessionId || run !== loadToken) return;
    if (discardAssetId) drafts.value[discardAssetId] = emptyDraft();
    applyDocuments(response.documents, response.selection_version);
    if (restoredWorkspaceNotice) {
      if (!status.value) status.value = '已恢复本地句段草稿与选句';
      restoredWorkspaceNotice = false;
    }
  } catch (cause) {
    if (token === generation && sessionId === store.sessionId && run === loadToken) {
      const message = (cause as Error).message;
      if (silent) status.value = `句段已保存，但选择版本刷新失败：${message}。请重载后再生成计划。`;
      else error.value = message;
    }
  } finally {
    if (run === loadToken && token === generation) loading.value = false;
  }
}

async function reloadSentences() {
  if (busy.value) return;
  const assetId = activeAssetId.value;
  if (activeDirty.value && !window.confirm('放弃当前素材未保存的句段修改，并重载已保存版本？请先复制需要保留的文字。')) return;
  preserveStoredRecord = false;
  await loadSentences(false, assetId);
}

async function saveActiveAsset() {
  if (busy.value) return;
  const assetId = activeAssetId.value;
  const draft = activeDraft.value;
  if (!assetId || !draft || !draft.text.trim() || saving.value || !store.sessionId) return;
  const sessionId = store.sessionId;
  const token = generation;
  preserveStoredRecord = false;
  if (!draft.saveRequest) {
    draft.saveRequest = Object.freeze({
      text: draft.text,
      base_revision: draft.baseRevision,
      client_request_id: requestId('sentence-save'),
    });
  }
  const submitted = draft.saveRequest;
  saving.value = true;
  error.value = '';
  status.value = '';
  try {
    const document = await sentenceEditApi.saveAssetSentences(sessionId, assetId, submitted);
    if (token !== generation || sessionId !== store.sessionId) return;
    if (document.asset_id !== assetId) {
      throw new Error('保存结果属于其他素材，当前输入已保留。');
    }
    const existing = documents.value.find(item => item.asset_id === assetId);
    if (existing) {
      const index = documents.value.indexOf(existing);
      documents.value.splice(index, 1, document);
    } else {
      documents.value.push(document);
    }
    draft.baseRevision = document.revision;
    draft.baseline = submitted.text;
    if (draft.text === submitted.text && draft.saveRequest === submitted) {
      draft.saveRequest = null;
    }
    selections.value = selections.value.filter(sentence => sentence.assetId !== assetId);
    selectionVersion.value = '';
    pendingPlanRequest.value = null;
    planRequestBlocked.value = false;
    status.value = `已保存 ${assetName(assetId)} 句段 v${document.revision}`;
    await loadSentences(true);
  } catch (cause) {
    if (token === generation && sessionId === store.sessionId) {
      const failure = cause as Error & { status?: number };
      error.value = failure.status === 409
        ? '保存版本冲突，当前输入已保留。请先复制需要保留的文字，再点“重载句段”，核对最新内容后重新编辑保存。'
        : failure.message;
    }
  } finally {
    if (token === generation) saving.value = false;
  }
}

async function importSavedSubtitle() {
  if (!canImport.value || !savedSubtitle.value) return;
  const sessionId = store.sessionId;
  const token = generation;
  const assetId = activeAssetId.value;
  preserveStoredRecord = false;
  if (!importRequest.value) {
    importRequest.value = Object.freeze({
      asset_id: assetId,
      subtitle_revision: savedSubtitle.value.revision,
      base_revision: activeDocument.value?.revision ?? activeDraft.value?.baseRevision ?? 0,
      client_request_id: requestId('sentence-import'),
    });
  }
  const submitted = importRequest.value;
  importing.value = true;
  error.value = '';
  status.value = '';
  try {
    const document = await sentenceEditApi.importSubtitle(sessionId, submitted);
    if (token !== generation || sessionId !== store.sessionId) return;
    if (document.asset_id !== assetId) throw new Error('导入结果属于其他素材，当前输入已保留。');
    const index = documents.value.findIndex(item => item.asset_id === assetId);
    if (index >= 0) documents.value.splice(index, 1, document);
    else documents.value.push(document);
    const formatted = formatSrt(document.cues);
    drafts.value[assetId] = {
      ...emptyDraft(), text: formatted, baseline: formatted, baseRevision: document.revision,
    };
    selections.value = selections.value.filter(sentence => sentence.assetId !== assetId);
    selectionVersion.value = '';
    pendingPlanRequest.value = null;
    planRequestBlocked.value = false;
    importRequest.value = null;
    replaceUnsaved.value = false;
    status.value = `已导入已保存字幕 v${submitted.subtitle_revision}，句段 v${document.revision}`;
    await loadSentences(true);
  } catch (cause) {
    if (token === generation && sessionId === store.sessionId) error.value = (cause as Error).message;
  } finally {
    if (token === generation) importing.value = false;
  }
}

function validationMessages(value: unknown): string[] {
  if (value == null) return [];
  if (typeof value === 'string') return value.trim() ? [value] : [];
  if (Array.isArray(value)) return value.flatMap(validationMessages);
  if (typeof value === 'object') {
    const source = value as Record<string, unknown>;
    if (Array.isArray(source.blockers) || Array.isArray(source.checks)) {
      const blockers = Array.isArray(source.blockers)
        ? source.blockers.flatMap(validationMessages) : [];
      const failedChecks = Array.isArray(source.checks)
        ? source.checks.filter(check => check && typeof check === 'object'
          && (check as Record<string, unknown>).ok === false).flatMap(validationMessages)
        : [];
      const messages = [...blockers, ...failedChecks].filter(Boolean);
      if (messages.length) return [...new Set(messages)];
      if (source.ok === false) return ['计划检查未通过，请查看服务端返回的校验项。'];
      return [];
    }
    if (Array.isArray(source.issues) || Array.isArray(source.errors)) {
      return validationMessages(source.issues ?? source.errors);
    }
    if (typeof source.message === 'string') return source.message.trim() ? [source.message] : [];
    if (typeof source.valid === 'boolean') return source.valid ? [] : ['计划检查未通过，请查看服务端返回的校验项。'];
  }
  return [];
}

async function generatePlan() {
  if (busy.value || !store.sessionId || planRequestBlocked.value) return;
  error.value = '';
  status.value = '';
  planValidation.value = [];
  if (anyDraftDirty.value) {
    error.value = '有未保存的句段修改，请先保存后再生成计划。';
    return;
  }
  if (!pendingPlanRequest.value) {
    if (!selections.value.length) {
      error.value = '请先勾选至少一句。';
      return;
    }
    if (!selectionVersion.value) {
      error.value = '句段选择版本尚未加载，请先重载。';
      return;
    }
    if (hasExistingPlan.value && !replaceExistingPlan.value) {
      error.value = `请先勾选替换当前剪辑方案 v${planRevision.value}。`;
      return;
    }
    const currentDocuments = new Map(documents.value.map(document => [document.asset_id, document]));
    const stale = selections.value.some(sentence => {
      const document = currentDocuments.get(sentence.assetId);
      return !document || document.revision !== sentence.revision
        || !document.cues.some(cue => cue.cue_id === sentence.cueId);
    });
    if (stale) {
      applyDocuments(documents.value, selectionVersion.value);
      error.value = '部分句子属于旧版字幕，已从已选列表移除，请重新勾选。';
      return;
    }
    pendingPlanRequest.value = freezePlanRequest({
      selection_version: selectionVersion.value,
      base_plan_revision: planRevision.value,
      replace_existing_plan: replaceExistingPlan.value,
      client_request_id: requestId('sentence-plan'),
      selections: selections.value.map(sentence => ({
        asset_id: sentence.assetId, revision: sentence.revision, cue_id: sentence.cueId,
      })),
    });
  }
  const sessionId = store.sessionId;
  const token = generation;
  const submitted = pendingPlanRequest.value;
  planning.value = true;
  let received = false;
  try {
    const response = await sentenceEditApi.planSentences(sessionId, submitted);
    if (token !== generation || sessionId !== store.sessionId) return;
    received = true;
    const planSession = response.plan.session_id;
    if (typeof planSession === 'string' && planSession !== sessionId) {
      error.value = '返回方案属于其他项目，本次结果已丢弃。';
      return;
    }
    await store.refresh();
    if (token !== generation || sessionId !== store.sessionId) return;
    await store.backfill();
    if (token !== generation || sessionId !== store.sessionId) return;
    const current = store.snapshot?.plan;
    const receiptRevision = response.plan.revision;
    if (store.error || store.snapshot?.session?.session_id !== sessionId || !current
      || !Number.isSafeInteger(receiptRevision) || typeof receiptRevision !== 'number'
      || receiptRevision < 1 || !Number.isSafeInteger(current.revision)
      || current.session_id !== sessionId
      || current.revision < receiptRevision) {
      throw new Error('已收到计划回执，当前方案刷新未完成。请恢复原计划请求以重新核对。');
    }
    pendingPlanRequest.value = null;
    planRequestBlocked.value = false;
    planValidation.value = current.revision === receiptRevision ? validationMessages(response.validation) : [];
    status.value = `计划请求已核对，当前剪辑方案 v${current.revision}。`;
    emit('focus-plan');
  } catch (cause) {
    if (token === generation && sessionId === store.sessionId) {
      const failure = cause as { message?: string; status?: number; code?: string } | null;
      const code = failure?.code || '';
      if (!received && code.includes('IDEMPOTENCY')) {
        planRequestBlocked.value = true;
        error.value = '计划请求编号与参数冲突，原请求已保留。请核对当前方案；需要新计划时，明确调整选句、顺序或替换选项后再提交。';
      } else {
        if (!received && typeof failure?.status === 'number' && failure.status >= 400 && failure.status < 500
          && ![408, 429].includes(failure.status)
          && !['NETWORK_ERROR', 'E_EXECUTION_UNKNOWN'].includes(code)) {
          pendingPlanRequest.value = null;
          replaceExistingPlan.value = false;
        }
        error.value = failure?.message || '计划请求未完成，请恢复原请求核对。';
      }
    }
  } finally {
    if (token === generation) planning.value = false;
  }
}

watch(() => store.sessionId, sessionId => {
  if (activeSession) saveBuffer(activeSession);
  activeSession = sessionId;
  generation += 1;
  loadToken += 1;
  restoredSelectionNotice = false;
  restoredWorkspaceNotice = false;
  preserveStoredRecord = false;
  storageNotice.value = '';
  withHydration(() => {
    loading.value = false;
    saving.value = false;
    planning.value = false;
    importing.value = false;
    importRequest.value = null;
    replaceUnsaved.value = false;
    error.value = '';
    status.value = '';
    previewTime.value = null;
    planValidation.value = [];
    restoreBuffer(sessionId);
    if (!buffers.has(sessionId)) {
      const result = restoreStoredSentence(sessionId);
      if (result === 'invalid') {
        preserveStoredRecord = true;
        storageNotice.value = '本地句段草稿格式无法读取，原记录已保留；已从服务器句段恢复。';
      }
    }
  });
  void loadSentences();
}, { immediate: true, flush: 'sync' });

watch(assetOptions, options => {
  if (!activeAssetId.value || !options.some(asset => asset.asset_id === activeAssetId.value)) {
    activeAssetId.value = options[0]?.asset_id ?? '';
  }
  options.forEach(asset => ensureDraft(asset.asset_id));
}, { immediate: true, deep: true });

watch(planRevision, () => {
  replaceExistingPlan.value = false;
});

watch(importContext, () => {
  if (hydrating) return;
  importRequest.value = null;
  replaceUnsaved.value = false;
}, { flush: 'sync' });

watch([documents, selectionVersion, drafts, selections, activeAssetId, replaceExistingPlan,
  pendingPlanRequest, planRequestBlocked, importRequest], persistSentence, {
  deep: true, flush: 'sync',
});
</script>

<template>
  <section class="sentence-workspace" data-testid="sentence-edit-workspace">
    <header class="sentence-head">
      <div><h2>按句剪辑</h2><p>逐素材整理句子，勾选后排序生成剪辑计划。</p></div>
      <button type="button" class="sentence-button" @click="emit('close')">返回方案</button>
    </header>
    <p v-if="!store.sessionId" class="sentence-notice">进入具体会话后可整理句段。</p>
    <p v-if="error" class="sentence-error" role="alert" data-testid="sentence-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="sentence-status">{{ status }}</p>
    <WorkspaceDraftRecovery v-if="storageNotice" class="sentence-notice" :scope="store.sessionId" document="sentence" :notice="storageNotice" @retry="retryPersist" />

    <fieldset :disabled="busy || !store.sessionId" class="sentence-fields">
      <label>当前素材
        <select v-model="activeAssetId" data-testid="sentence-asset">
          <option value="">请选择当前会话素材</option>
          <option v-for="asset in assetOptions" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option>
        </select>
      </label>
      <div class="sentence-meta">
        <span>{{ activeDocument ? `句段 v${activeDocument.revision}` : '尚未保存句段' }}</span>
        <span v-if="activeDirty" data-testid="sentence-unsaved">有未保存修改</span>
      </div>
      <p v-if="activeConflict" class="sentence-notice" data-testid="sentence-save-conflict">远端句段版本已变化，当前输入仍基于 v{{ activeDraft?.baseRevision }}。请先复制需要保留的文字，再点“重载句段”并核对最新内容。</p>
      <label>粘贴 SRT
        <textarea :value="activeDraft?.text ?? ''" rows="7" spellcheck="false" data-testid="sentence-srt-text"
          placeholder="1&#10;00:00:00,000 --> 00:00:02,000&#10;第一句内容" @input="setDraftText(($event.target as HTMLTextAreaElement).value)" />
      </label>
      <div class="sentence-actions">
        <button v-if="savedSubtitle" type="button" class="sentence-button"
          data-testid="sentence-import-subtitle" :disabled="!canImport" @click="importSavedSubtitle">
          {{ importing ? '导入中…' : `导入已保存字幕 v${savedSubtitle.revision}` }}
        </button>
        <button type="button" class="sentence-button primary" data-testid="sentence-save"
          :disabled="saving || !activeAssetId || !activeDraft?.text.trim() || (!activeDirty && !activeDraft?.saveRequest)" @click="saveActiveAsset">
          {{ saving ? '保存中…' : '保存该素材句段' }}
        </button>
        <button type="button" class="sentence-button" data-testid="sentence-reload" :disabled="busy || !store.sessionId" @click="reloadSentences">重载句段</button>
      </div>
      <label v-if="savedSubtitle && activeDirty" class="sentence-check">
        <input v-model="replaceUnsaved" type="checkbox" data-testid="sentence-import-replace" :disabled="busy" />
        确认用已保存字幕替换当前素材未保存的句段修改
      </label>
    </fieldset>

    <section class="sentence-card" data-testid="sentence-documents">
      <h3>句子列表</h3>
      <p v-if="loading" class="sentence-caption">正在读取句段…</p>
      <p v-else-if="!documents.length" class="sentence-caption">当前会话还没有已保存句段，先粘贴 SRT 并保存。</p>
      <article v-for="document in documents" :key="document.asset_id" class="sentence-document" data-testid="sentence-document">
        <div class="sentence-document-head">
          <strong>{{ assetName(document.asset_id) }}</strong>
          <span>来源 {{ document.asset_id }}</span>
          <span>v{{ document.revision }}</span>
          <span>{{ document.cues.length }} 句</span>
        </div>
        <p class="sentence-caption" data-testid="sentence-source-fingerprint">{{ fingerprintLabel(document.source_fingerprint) }}</p>
        <div v-for="(cue, index) in document.cues" :key="cue.cue_id" class="sentence-cue" data-testid="sentence-cue">
          <label class="sentence-check">
            <input type="checkbox" :checked="isSelected(document, cue)"
              :disabled="busy"
              :data-testid="`sentence-cue-check-${document.asset_id}-${cue.cue_id}`"
              @change="setSelection(document, cue, ($event.target as HTMLInputElement).checked)" />
            <span class="sentence-source" data-testid="sentence-cue-source">{{ assetName(document.asset_id) }}</span>
            <span class="sentence-time" data-testid="sentence-cue-time">{{ formatTime(cue.start) }}–{{ formatTime(cue.end) }}</span>
            <span class="sentence-text">{{ index + 1 }}. {{ cue.text }}</span>
          </label>
          <button type="button" class="sentence-button" data-testid="sentence-locate" @click="locate(document.asset_id, cue.start)">定位</button>
        </div>
      </article>
      <p v-if="previewTime !== null" data-testid="sentence-position">当前定位 {{ formatTime(previewTime) }}</p>
    </section>

    <section class="sentence-card" data-testid="sentence-duplicates">
      <h3>重复候选（只比较文字）</h3>
      <p v-if="!duplicateGroups.length" class="sentence-caption" data-testid="sentence-duplicates-empty">未发现文本相同的已加载句子；结果仅供人工核对。</p>
      <div v-for="group in duplicateGroups" :key="group.candidates[0].cueId" class="sentence-duplicate" data-testid="sentence-duplicate-group">
        <p>{{ group.candidates.map(item => duplicateSource(item.cueId)).join('、') }} 文字相似</p>
        <div class="sentence-actions">
          <button v-for="item in group.candidates" :key="item.cueId" type="button" class="sentence-button"
            data-testid="sentence-duplicate-locate" @click="locateDuplicate(item.cueId)">定位 {{ formatTime(item.start) }}</button>
        </div>
      </div>
    </section>

    <section class="sentence-card" data-testid="sentence-selection">
      <div class="sentence-selection-head">
        <h3>已选 {{ selections.length }} 句 · 总时长 {{ formatTime(totalDuration) }}</h3>
        <span v-if="selectionVersion" class="sentence-caption">已绑定当前字幕版本</span>
      </div>
      <p v-if="!selections.length" class="sentence-caption">勾选句子后在此调整顺序。</p>
      <article v-for="(sentence, index) in selections" :key="`${sentence.assetId}-${sentence.revision}-${sentence.cueId}`"
        class="sentence-selected" data-testid="sentence-selected-item">
        <div>
          <strong>{{ assetName(sentence.assetId) }} · {{ formatTime(sentence.start) }}–{{ formatTime(sentence.end) }}</strong>
          <p>{{ sentence.text }}</p>
        </div>
        <div class="sentence-actions">
          <button type="button" class="sentence-button" data-testid="sentence-move-up" :disabled="busy || index === 0" @click="moveSelected(index, -1)">上移</button>
          <button type="button" class="sentence-button" data-testid="sentence-move-down" :disabled="busy || index === selections.length - 1" @click="moveSelected(index, 1)">下移</button>
          <button type="button" class="sentence-button" data-testid="sentence-remove-selected" :disabled="busy" @click="removeSelected(index)">移除</button>
        </div>
      </article>
    </section>

    <section class="sentence-card sentence-plan" data-testid="sentence-plan-panel">
      <h3>生成剪辑计划</h3>
      <p class="sentence-notice" data-testid="sentence-review-warning">ASR 可能误字，切点位置需试听确认；请先核对文字与首尾时间。</p>
      <p v-if="anyDraftDirty" class="sentence-notice" data-testid="sentence-plan-dirty">有未保存的句段修改，保存后才能生成计划。</p>
      <label v-if="hasExistingPlan" class="sentence-check">
        <input v-model="replaceExistingPlan" type="checkbox" data-testid="sentence-replace-plan" :disabled="busy" @change="resetPlanRequest" />
        替换现有剪辑方案 v{{ planRevision }}
      </label>
      <ul v-if="planValidation.length" class="sentence-validation" data-testid="sentence-plan-validation">
        <li v-for="(message, index) in planValidation" :key="index">{{ message }}</li>
      </ul>
      <p v-if="pendingPlanRequest" class="sentence-notice" data-testid="sentence-plan-pending">原计划请求已保留，恢复时提交原选句与参数。明确调整选句、顺序或替换选项后，将创建新请求。</p>
      <button type="button" class="sentence-button primary" data-testid="sentence-plan" :disabled="!canPlan" @click="generatePlan">
        {{ planning ? '核对中…' : pendingPlanRequest ? '恢复计划请求' : '生成剪辑计划' }}
      </button>
    </section>
  </section>
</template>

<style scoped>
.sentence-workspace { display: flex; flex-direction: column; gap: 12px; min-width: 0; color: var(--text-body); }
.sentence-head, .sentence-actions, .sentence-meta, .sentence-selection-head, .sentence-document-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.sentence-head, .sentence-selection-head, .sentence-document-head { justify-content: space-between; }
.sentence-head h2 { margin: 0; font-size: 16px; color: var(--text-title); }
.sentence-head p, .sentence-caption, .sentence-meta, .sentence-document-head span { margin: 0; font-size: 12px; color: var(--text-muted); line-height: 1.6; }
.sentence-fields { display: flex; flex-direction: column; gap: 10px; min-width: 0; margin: 0; padding: 0; border: 0; }
.sentence-fields > label { display: flex; flex-direction: column; gap: 5px; min-width: 0; font-size: 12px; }
.sentence-workspace input:not([type="checkbox"]), .sentence-workspace select, .sentence-workspace textarea { box-sizing: border-box; width: 100%; min-width: 0; padding: 8px; border: 1px solid var(--border); border-radius: 6px; color: var(--text-body); background: var(--surface-card); font: inherit; }
.sentence-workspace textarea { resize: vertical; line-height: 1.6; }
.sentence-card, .sentence-document { display: flex; flex-direction: column; gap: 8px; min-width: 0; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
.sentence-card h3 { margin: 0 0 4px; font-size: 13px; }
.sentence-document { padding: 0; border: 0; border-radius: 0; }
.sentence-cue, .sentence-selected { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding-top: 8px; border-top: 1px solid var(--border); }
.sentence-check { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; min-width: 0; font-size: 12px; }
.sentence-check input { width: auto; }
.sentence-source { color: var(--text-muted); }
.sentence-time { font-variant-numeric: tabular-nums; color: var(--text-title); }
.sentence-text { min-width: 0; overflow-wrap: anywhere; }
.sentence-button { padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-card); color: var(--text-body); font: inherit; font-size: 12px; cursor: pointer; }
.sentence-button.primary { border-color: var(--brand); color: var(--primary-text); }
.sentence-button:disabled { opacity: .5; cursor: default; }
.sentence-notice, .sentence-validation { margin: 0; padding: 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 12px; }
.sentence-validation { padding-left: 24px; }
.sentence-error { margin: 0; font-size: 12px; color: var(--danger, #b45050); overflow-wrap: anywhere; }
.sentence-selected > div:first-child { min-width: 0; }
.sentence-selected strong { font-size: 12px; }
.sentence-selected p { margin: 4px 0 0; font-size: 12px; overflow-wrap: anywhere; }
.sentence-plan { align-items: flex-start; }
@media (max-width: 680px) { .sentence-actions .sentence-button { width: 100%; } }
</style>
