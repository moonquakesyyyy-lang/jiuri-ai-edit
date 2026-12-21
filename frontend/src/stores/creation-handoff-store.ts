import { computed, ref, watch } from 'vue';
import { defineStore } from 'pinia';

export const CREATION_DRAFTS_STORAGE_KEY = 'jiuri_creation_drafts_v1';
export const CREATION_DRAFTS_CORRUPT_STORAGE_KEY = 'jiuri_creation_drafts_v1_corrupt';
export const MAX_HOME_DRAFT_LENGTH = 50_000;
export const MAX_DRAFT_TEXT_LENGTH = 20_000;
export const MAX_PROMPT_QUEUE = 20;
export const MAX_AGENT_DRAFT_SESSIONS = 100;
export const MAX_AGENT_DRAFT_SESSION_ID_LENGTH = 256;
export const MAX_SERIALIZED_DRAFT_LENGTH = 600_000;
export type CreationMode = 'generate' | 'canvas';

const STORAGE_UNAVAILABLE_MESSAGE = '草稿保存在当前窗口，恢复存储后可继续保存';
const HOME_DRAFT_TOO_LARGE_MESSAGE =
  `首页草稿超过 ${MAX_HOME_DRAFT_LENGTH} 字，已保留在当前窗口；缩短后可继续自动保存`;
const DRAFT_TOO_LARGE_MESSAGE =
  `草稿超过 ${MAX_DRAFT_TEXT_LENGTH} 字，已保留在当前窗口；缩短后可继续自动保存`;
const PROMPT_QUEUE_FULL_MESSAGE =
  `待接收草稿已达 ${MAX_PROMPT_QUEUE} 条，请先进入对话接收后再添加`;
const AGENT_DRAFT_LIMIT_MESSAGE =
  `最多保存 ${MAX_AGENT_DRAFT_SESSIONS} 个会话草稿，请先清理不用的会话草稿`;
const DRAFT_TOTAL_TOO_LARGE_MESSAGE =
  '草稿总量超过保存上限，已保留在当前窗口；精简草稿后可继续保存';
const INVALID_SESSION_ID_MESSAGE = '缺少会话标识，草稿未保存；请进入具体会话后重试';

interface CreationDraftsV1 {
  version: 1;
  homeDraft: string;
  prompts: string[];
  agentDrafts: Record<string, string>;
  materialRoot?: string;
  aspectRatio?: '' | '9:16' | '16:9' | '1:1';
  targetDuration?: string;
  researchWeb?: boolean;
  creationMode?: CreationMode;
}

function getStorage(): Storage | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isValidSessionId(sessionId: string): boolean {
  return sessionId.trim().length > 0 && sessionId.length <= MAX_AGENT_DRAFT_SESSION_ID_LENGTH;
}

function isCreationDraftsV1(value: unknown): value is CreationDraftsV1 {
  if (!isRecord(value) || value.version !== 1 || typeof value.homeDraft !== 'string') return false;
  if (value.homeDraft.length > MAX_HOME_DRAFT_LENGTH) return false;
  if (!Array.isArray(value.prompts) || !value.prompts.every((item) => typeof item === 'string')) {
    return false;
  }
  if (
    value.prompts.length > MAX_PROMPT_QUEUE ||
    value.prompts.some((item) => item.length > MAX_DRAFT_TEXT_LENGTH)
  ) {
    return false;
  }
  if (!isRecord(value.agentDrafts)) return false;
  if (value.creationMode !== undefined && value.creationMode !== 'generate' && value.creationMode !== 'canvas') return false;
  const entries = Object.entries(value.agentDrafts);
  return entries.length <= MAX_AGENT_DRAFT_SESSIONS && entries.every(([sessionId, item]) =>
    isValidSessionId(sessionId) &&
    typeof item === 'string' &&
    item.length <= MAX_DRAFT_TEXT_LENGTH
  );
}

function normalizeSessionId(sessionId: string): string {
  return sessionId.trim();
}

function createSafeDraftRecord(source: Record<string, string> = {}): Record<string, string> {
  const record = Object.create(null) as Record<string, string>;
  for (const [sessionId, text] of Object.entries(source)) {
    Object.defineProperty(record, sessionId, {
      configurable: true,
      enumerable: true,
      value: text,
      writable: true,
    });
  }
  return record;
}

function readOwnDraft(record: Record<string, string>, sessionId: string): string {
  if (!Object.prototype.hasOwnProperty.call(record, sessionId)) return '';
  const text = record[sessionId];
  return typeof text === 'string' ? text : '';
}

export const useCreationHandoffStore = defineStore('creationHandoff', () => {
  const conversationOpen = ref(false);
  const creationMode = ref<CreationMode>('generate');
  try { conversationOpen.value = getStorage()?.getItem('jiuri_creation_conversation_v1') === 'true'; } catch { /* 草稿状态仍可读取 */ }
  watch(conversationOpen, (open) => {
    try { getStorage()?.setItem('jiuri_creation_conversation_v1', String(open)); } catch { /* 当前窗口继续创作 */ }
  }, { flush: 'sync' });
  const homeDraft = ref('');
  const materialRoot = ref('');
  const aspectRatio = ref<'' | '9:16' | '16:9' | '1:1'>('');
  const targetDuration = ref('');
  const researchWeb = ref(false);
  const prompts = ref<string[]>([]);
  const agentDrafts = ref<Record<string, string>>(createSafeDraftRecord());
  const draftStorageError = ref('');
  const pendingPrompt = computed(() => prompts.value[0] ?? '');
  const requestedWorkspace = ref<'story' | 'subtitle' | 'precut' | null>(null);
  const pendingCount = computed(() => prompts.value.length);

  let pendingCorruptPayload: string | null = null;

  function hydrate(state: CreationDraftsV1): void {
    homeDraft.value = state.homeDraft;
    prompts.value = [...state.prompts];
    agentDrafts.value = createSafeDraftRecord(state.agentDrafts);
    materialRoot.value = typeof state.materialRoot === 'string' && state.materialRoot.length <= 4096 ? state.materialRoot : '';
    aspectRatio.value = state.aspectRatio === '9:16' || state.aspectRatio === '16:9' || state.aspectRatio === '1:1' ? state.aspectRatio : '';
    targetDuration.value = typeof state.targetDuration === 'string' && state.targetDuration.length < 32
      && Number.isFinite(Number(state.targetDuration)) && Number(state.targetDuration) > 0 ? state.targetDuration : '';
    researchWeb.value = state.researchWeb === true;
    creationMode.value = state.creationMode === 'canvas' ? 'canvas' : 'generate';
  }

  function preserveCorruptPayload(storage: Storage, raw: string): boolean {
    try {
      storage.setItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY, raw);
      storage.removeItem(CREATION_DRAFTS_STORAGE_KEY);
      pendingCorruptPayload = null;
      return true;
    } catch {
      pendingCorruptPayload = raw;
      return false;
    }
  }

  function reportCorruptPayload(raw: string, storage: Storage): void {
    if (preserveCorruptPayload(storage, raw)) {
      draftStorageError.value =
        '草稿存储内容损坏，原数据已备份，已从空白草稿恢复';
      return;
    }
    pendingCorruptPayload = raw;
    draftStorageError.value =
      '草稿存储内容损坏，已从空白草稿恢复；原数据仍保留在当前浏览器存储中';
  }

  function loadDrafts(): void {
    const storage = getStorage();
    if (!storage) return;

    let raw: string | null;
    try {
      raw = storage.getItem(CREATION_DRAFTS_STORAGE_KEY);
    } catch {
      draftStorageError.value = STORAGE_UNAVAILABLE_MESSAGE;
      return;
    }
    if (raw === null) return;
    if (raw.length > MAX_SERIALIZED_DRAFT_LENGTH) {
      reportCorruptPayload(raw, storage);
      return;
    }

    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      reportCorruptPayload(raw, storage);
      return;
    }
    if (!isCreationDraftsV1(parsed)) {
      reportCorruptPayload(raw, storage);
      return;
    }
    hydrate(parsed);
  }

  function ensureCorruptPayloadBackedUp(storage: Storage): boolean {
    if (pendingCorruptPayload === null) return true;
    return preserveCorruptPayload(storage, pendingCorruptPayload);
  }

  function buildPersistedState(): CreationDraftsV1 {
    return {
      version: 1,
      homeDraft: homeDraft.value,
      prompts: [...prompts.value],
      agentDrafts: agentDrafts.value,
      ...(materialRoot.value ? { materialRoot: materialRoot.value } : {}),
      ...(aspectRatio.value ? { aspectRatio: aspectRatio.value } : {}),
      ...(targetDuration.value ? { targetDuration: targetDuration.value } : {}),
      ...(researchWeb.value ? { researchWeb: researchWeb.value } : {}),
      ...(creationMode.value === 'canvas' ? { creationMode: 'canvas' } : {}),
    };
  }

  function validateMemoryState(): string {
    if (homeDraft.value.length > MAX_HOME_DRAFT_LENGTH) return HOME_DRAFT_TOO_LARGE_MESSAGE;
    if (
      prompts.value.length > MAX_PROMPT_QUEUE ||
      prompts.value.some((prompt) => prompt.length > MAX_DRAFT_TEXT_LENGTH)
    ) {
      return DRAFT_TOO_LARGE_MESSAGE;
    }
    const entries = Object.entries(agentDrafts.value);
    if (entries.length > MAX_AGENT_DRAFT_SESSIONS) return AGENT_DRAFT_LIMIT_MESSAGE;
    if (entries.some(([sessionId]) => !isValidSessionId(sessionId))) {
      return INVALID_SESSION_ID_MESSAGE;
    }
    if (entries.some(([, text]) => text.length > MAX_DRAFT_TEXT_LENGTH)) {
      return DRAFT_TOO_LARGE_MESSAGE;
    }
    return '';
  }

  function persistDraftState(): void {
    const validationError = validateMemoryState();
    if (validationError) {
      draftStorageError.value = validationError;
      return;
    }

    const storage = getStorage();
    if (!storage || !ensureCorruptPayloadBackedUp(storage)) {
      draftStorageError.value = STORAGE_UNAVAILABLE_MESSAGE;
      return;
    }

    const payload = buildPersistedState();
    const serialized = JSON.stringify(payload);
    if (serialized.length > MAX_SERIALIZED_DRAFT_LENGTH) {
      draftStorageError.value = DRAFT_TOTAL_TOO_LARGE_MESSAGE;
      return;
    }

    try {
      storage.setItem(CREATION_DRAFTS_STORAGE_KEY, serialized);
      draftStorageError.value = '';
    } catch {
      draftStorageError.value = STORAGE_UNAVAILABLE_MESSAGE;
    }
  }

  loadDrafts();

  function setHomeDraft(text: string): void {
    homeDraft.value = text;
    persistDraftState();
  }
  function setCreationPreferences(value: Partial<{ materialRoot: string; aspectRatio: '' | '9:16' | '16:9' | '1:1'; targetDuration: string; researchWeb: boolean }>): void {
    if (value.materialRoot !== undefined) materialRoot.value = value.materialRoot;
    if (value.aspectRatio !== undefined) aspectRatio.value = value.aspectRatio;
    if (value.targetDuration !== undefined) targetDuration.value = String(value.targetDuration);
    if (value.researchWeb !== undefined) researchWeb.value = value.researchWeb;
    persistDraftState();
  }

  watch(creationMode, persistDraftState, { flush: 'sync' });

  function stagePrompt(text: string): boolean {
    const prompt = text.trim();
    if (!prompt) return false;
    if (prompts.value.length >= MAX_PROMPT_QUEUE) {
      draftStorageError.value = PROMPT_QUEUE_FULL_MESSAGE;
      return false;
    }
    prompts.value.push(prompt);
    persistDraftState();
    return true;
  }

  function consumePrompt(): string {
    const prompt = prompts.value.shift() ?? '';
    if (prompt) persistDraftState();
    return prompt;
  }

  function getAgentDraft(sessionId: string): string {
    const normalizedId = normalizeSessionId(sessionId);
    return normalizedId ? readOwnDraft(agentDrafts.value, normalizedId) : '';
  }

  function setAgentDraft(sessionId: string, text: string): boolean {
    const normalizedId = normalizeSessionId(sessionId);
    if (!normalizedId) {
      draftStorageError.value = INVALID_SESSION_ID_MESSAGE;
      return false;
    }
    if (normalizedId.length > MAX_AGENT_DRAFT_SESSION_ID_LENGTH) {
      draftStorageError.value = INVALID_SESSION_ID_MESSAGE;
      return false;
    }
    if (
      !Object.prototype.hasOwnProperty.call(agentDrafts.value, normalizedId) &&
      Object.keys(agentDrafts.value).length >= MAX_AGENT_DRAFT_SESSIONS
    ) {
      draftStorageError.value = AGENT_DRAFT_LIMIT_MESSAGE;
      return false;
    }

    const next = createSafeDraftRecord(agentDrafts.value);
    if (text) {
      Object.defineProperty(next, normalizedId, {
        configurable: true,
        enumerable: true,
        value: text,
        writable: true,
      });
    } else {
      delete next[normalizedId];
    }
    agentDrafts.value = next;
    persistDraftState();
    return true;
  }

  function clearAgentDraft(sessionId: string): void {
    const normalizedId = normalizeSessionId(sessionId);
    if (!normalizedId || !Object.prototype.hasOwnProperty.call(agentDrafts.value, normalizedId)) {
      return;
    }
    const next = createSafeDraftRecord(agentDrafts.value);
    delete next[normalizedId];
    agentDrafts.value = next;
    persistDraftState();
  }

  function clear(): void {
    homeDraft.value = '';
    prompts.value = [];
    agentDrafts.value = createSafeDraftRecord();
    pendingCorruptPayload = null;
    draftStorageError.value = '';
    materialRoot.value = ''; aspectRatio.value = ''; targetDuration.value = ''; researchWeb.value = false;

    const storage = getStorage();
    if (!storage) return;
    try {
      storage.removeItem(CREATION_DRAFTS_STORAGE_KEY);
      storage.removeItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY);
    } catch {
      draftStorageError.value = STORAGE_UNAVAILABLE_MESSAGE;
    }
  }

  return {
    conversationOpen,
    creationMode,
    requestedWorkspace,
    homeDraft,
    materialRoot,
    aspectRatio,
    targetDuration,
    researchWeb,
    pendingPrompt,
    pendingCount,
    draftStorageError,
    setHomeDraft,
    setCreationPreferences,
    stagePrompt,
    consumePrompt,
    getAgentDraft,
    setAgentDraft,
    clearAgentDraft,
    clear,
  };
});
