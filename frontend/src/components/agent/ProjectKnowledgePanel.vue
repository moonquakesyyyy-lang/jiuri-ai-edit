<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import {
  AlertCircle, BookOpen, CheckCircle2, ExternalLink, Loader2, Save, Trash2,
} from 'lucide-vue-next';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { ApiError } from '@/services/api-client';
import { clearWorkspaceDraft, readWorkspaceDraft, writeWorkspaceDraft } from '@/utils/workspace-drafts';
import {
  normalizeKnowledgeContent, projectKnowledgeApi,
  type ProjectKnowledgeDocument, type ProjectKnowledgeEntry, type ProjectKnowledgeSnapshot,
  type ProjectKnowledgeSource, type ProjectKnowledgeSourceFull,
} from '@/services/project-knowledge-api';

const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true });
const store = useAgentSessionStore();

interface StoredKnowledgeDraft {
  entries: ProjectKnowledgeEntry[];
  notes: string;
  baseRevision: number;
  baseline: string;
  pendingSaveId: string;
  pendingSaveKey: string;
  documentId?: string;
  conflictCopy?: { entries: ProjectKnowledgeEntry[]; notes: string; baseRevision: number } | null;
}

const document = ref<ProjectKnowledgeDocument | null>(null);
const sources = ref<ProjectKnowledgeSource[]>([]);
const entries = ref<ProjectKnowledgeEntry[]>([]);
const notes = ref('');
const baseRevision = ref(0);
const baseline = ref('');
const readUrl = ref('');
const claim = ref('');
const quote = ref('');
const selectedSourceId = ref('');
const fullSource = ref<ProjectKnowledgeSourceFull | null>(null);
const loading = ref(false);
const reading = ref(false);
const saving = ref(false);
const loadingSourceId = ref('');
const loadError = ref('');
const readError = ref('');
const sourceError = ref('');
const saveError = ref('');
const saveConflict = ref('');
const saveStatus = ref('');
const remoteUpdate = ref(false);
let loadToken = 0;
let loadedSessionId = '';
let pendingSaveId = '';
let pendingSaveKey = '';
let applyingServer = false;
const drafts = new Map<string, StoredKnowledgeDraft>();
const storageNotice = ref('');

const sessionId = computed(() => store.sessionId || '');
const projectBusy = computed(() => store.snapshot?.project_busy === true);
const archived = computed(() => store.snapshot?.tool_policy?.stage === 'archived');
const sourceMap = computed(() => new Map(sources.value.map(item => [item.source_id, item])));
const selectedSource = computed(() => sourceMap.value.get(selectedSourceId.value) ?? null);
const entrySourceIds = computed(() => new Set(entries.value.map(item => item.source_id)));
const sourceChanged = computed(() => sources.value.some(item => item.source_changed === true
  && entrySourceIds.value.has(item.source_id)));
const content = computed(() => ({ entries: entries.value, notes: notes.value }));
const contentKey = computed(() => JSON.stringify(content.value));
const dirty = computed(() => Boolean(sessionId.value && baseline.value && contentKey.value !== baseline.value));
const hasDraftContent = computed(() => entries.value.length > 0 || notes.value !== '');
const shouldKeepDraft = computed(() => dirty.value || (!baseline.value && hasDraftContent.value)
  || Boolean(saveConflict.value) || Boolean(saveError.value));
const saveDisabled = computed(() => !sessionId.value || saving.value || loading.value
  || projectBusy.value || archived.value);
const retainedHint = computed(() => entries.value.length > 0 && sourceChanged.value);
const confirmedHint = computed(() => entries.value.length > 0 && (document.value?.revision ?? 0) > 0);
const draftCopy = ref<{ entries: ProjectKnowledgeEntry[]; notes: string; baseRevision: number } | null>(null);
const draftCopyOpen = ref(false);
const draftCopyText = computed(() => {
  if (!draftCopy.value) return '';
  const lines = draftCopy.value.entries.map(item => `事实：${item.claim}\n引用：${item.quote}`);
  if (draftCopy.value.notes) lines.push(`备注：${draftCopy.value.notes}`);
  return lines.join('\n\n');
});

function readStoredDraft(sid: string): StoredKnowledgeDraft | undefined {
  return drafts.get(sid);
}

function writeStoredDraft(sid: string, draft: StoredKnowledgeDraft) {
  drafts.set(sid, {
    ...draft,
    entries: draft.entries.map(item => ({ ...item })),
  });
  storageNotice.value = writeWorkspaceDraft({ scope: sid, document: 'knowledge', documentId: document.value?.knowledge_id ?? '',
    baseRevision: draft.baseRevision, baseline: draft.baseline, content: { entries: draft.entries, notes: draft.notes, conflictCopy: draftCopy.value },
    pendingRequest: draft.pendingSaveId ? { id: draft.pendingSaveId, payload: JSON.parse(draft.pendingSaveKey || '{}') } : null });
}

function removeStoredDraft(sid: string) {
  drafts.delete(sid);
  storageNotice.value = clearWorkspaceDraft(sid, 'knowledge');
}

function rememberDraft(sid: string) {
  if (!sid || !shouldKeepDraft.value) return;
  writeStoredDraft(sid, {
    entries: entries.value,
    notes: notes.value,
    baseRevision: baseRevision.value,
    baseline: baseline.value,
    pendingSaveId,
    pendingSaveKey,
  });
}

function resetForSession(sid: string) {
  applyingServer = true;
  loadToken += 1;
  loading.value = false;
  reading.value = false;
  saving.value = false;
  loadingSourceId.value = '';
  loadedSessionId = '';
  document.value = null;
  sources.value = [];
  fullSource.value = null;
  selectedSourceId.value = '';
  readUrl.value = '';
  claim.value = '';
  quote.value = '';
  loadError.value = '';
  readError.value = '';
  sourceError.value = '';
  saveError.value = '';
  saveConflict.value = '';
  saveStatus.value = '';
  remoteUpdate.value = false;
  draftCopy.value = null;
  draftCopyOpen.value = false;
  pendingSaveId = '';
  pendingSaveKey = '';
  const restored = sid ? readWorkspaceDraft<{ entries: ProjectKnowledgeEntry[]; notes: string;
    conflictCopy?: { entries: ProjectKnowledgeEntry[]; notes: string; baseRevision: number } | null }>(sid, 'knowledge') : { draft: null, notice: '' };
  storageNotice.value = restored.notice;
  const draft = restored.draft ? { entries: restored.draft.content.entries, notes: restored.draft.content.notes,
    baseRevision: restored.draft.baseRevision, baseline: restored.draft.baseline, conflictCopy: restored.draft.content.conflictCopy,
    pendingSaveId: (restored.draft.pendingRequest as { id?: string } | null)?.id || '',
    pendingSaveKey: JSON.stringify((restored.draft.pendingRequest as { payload?: unknown } | null)?.payload ?? {}),
    documentId: restored.draft.documentId }
    : (sid ? readStoredDraft(sid) : undefined);
  if (draft) {
    entries.value = draft.entries.map(item => ({ ...item }));
    notes.value = draft.notes;
    baseline.value = draft.baseline;
    baseRevision.value = draft.baseRevision;
    pendingSaveId = draft.pendingSaveId;
    pendingSaveKey = draft.pendingSaveKey;
    draftCopy.value = draft.conflictCopy ?? null;
    if (draft.documentId) document.value = { session_id: sid, knowledge_id: draft.documentId,
      revision: draft.baseRevision, content: { entries: draft.entries, notes: draft.notes } } as ProjectKnowledgeDocument;
  } else {
    entries.value = [];
    notes.value = '';
    baseline.value = '';
    baseRevision.value = 0;
  }
  applyingServer = false;
}

function ingestSnapshot(snapshot: ProjectKnowledgeSnapshot, force = false) {
  applyingServer = true;
  try {
  const sid = sessionId.value;
  if (!sid) return;
  sources.value = snapshot.sources;
  const incoming = snapshot.document;
  if (!incoming || (incoming.session_id && incoming.session_id !== sid)) return;
  document.value = incoming;
  const incomingContent = normalizeKnowledgeContent(incoming.content);
  const incomingKey = JSON.stringify(incomingContent);
  const draft = readStoredDraft(sid);
  if (force) {
    removeStoredDraft(sid);
    entries.value = incomingContent.entries;
    notes.value = incomingContent.notes;
    baseline.value = incomingKey;
    baseRevision.value = incoming.revision;
    pendingSaveId = '';
    pendingSaveKey = '';
    remoteUpdate.value = false;
    saveConflict.value = '';
    saveError.value = '';
    return;
  }
  if (draft) {
    remoteUpdate.value = incoming.revision > draft.baseRevision;
    return;
  }
  if (!dirty.value && !saving.value) {
    entries.value = incomingContent.entries;
    notes.value = incomingContent.notes;
    baseline.value = incomingKey;
    baseRevision.value = incoming.revision;
    remoteUpdate.value = false;
    return;
  }
  if (incoming.revision > baseRevision.value) remoteUpdate.value = true;
  } finally {
    applyingServer = false;
  }
}

async function load(force = false) {
  const sid = sessionId.value;
  if (!sid || !props.active || loading.value) return;
  const token = ++loadToken;
  loading.value = true;
  loadError.value = '';
  try {
    const snapshot = await projectKnowledgeApi.getKnowledge(sid);
    if (token !== loadToken || sid !== sessionId.value) return;
    loadedSessionId = sid;
    ingestSnapshot(snapshot, force);
  } catch (error) {
    if (token === loadToken && sid === sessionId.value) loadError.value = errorText(error);
  } finally {
    if (token === loadToken) loading.value = false;
  }
}

async function loadLatest() {
  if (shouldKeepDraft.value && !draftCopy.value) keepDraftCopy();
  await load(true);
  if (draftCopy.value) saveStatus.value = '已载入最新知识；冲突草稿副本可恢复。';
}

function safeHttpUrl(value: string): string {
  const candidate = value.trim();
  if (!candidate) return '';
  try {
    const url = new URL(candidate);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : '';
  } catch {
    return '';
  }
}

function sourceHref(item: ProjectKnowledgeSource): string {
  return safeHttpUrl(item.final_url) || safeHttpUrl(item.url);
}

function sourceTitle(item: ProjectKnowledgeSource): string {
  return item.title || item.final_url || item.url || '未命名来源';
}

function formatTime(value: string): string {
  if (!value) return '时间未知';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} `
    + `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : '请求失败';
}

function isConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409
    && error.code === 'E_KNOWLEDGE_REVISION_CONFLICT';
}

function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `knowledge-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

async function readSource() {
  const sid = sessionId.value;
  if (!sid || reading.value || archived.value) return;
  const url = safeHttpUrl(readUrl.value);
  if (!url) {
    readError.value = '请输入公开 http(s) URL。';
    return;
  }
  reading.value = true;
  readError.value = '';
  saveStatus.value = '';
  try {
    const loaded = await projectKnowledgeApi.readSource(sid, { url });
    if (sid !== sessionId.value) return;
    selectedSourceId.value = loaded.source_id;
    fullSource.value = loaded;
    readUrl.value = '';
    saveStatus.value = '已读取来源正文。';
    try {
      const snapshot = await projectKnowledgeApi.getKnowledge(sid);
      if (sid === sessionId.value) ingestSnapshot(snapshot);
    } catch (error) {
      if (sid === sessionId.value) readError.value = `来源已读取，但列表刷新失败：${errorText(error)}`;
    }
  } catch (error) {
    if (sid === sessionId.value) readError.value = errorText(error);
  } finally {
    if (sid === sessionId.value) reading.value = false;
  }
}

async function viewSource(item: ProjectKnowledgeSource) {
  const sid = sessionId.value;
  if (!sid || loadingSourceId.value) return;
  selectedSourceId.value = item.source_id;
  loadingSourceId.value = item.source_id;
  sourceError.value = '';
  fullSource.value = null;
  try {
    const full = await projectKnowledgeApi.getSource(sid, item.source_id);
    if (sid !== sessionId.value || selectedSourceId.value !== item.source_id) return;
    fullSource.value = full;
  } catch (error) {
    if (sid === sessionId.value) sourceError.value = errorText(error);
  } finally {
    if (sid === sessionId.value && loadingSourceId.value === item.source_id) loadingSourceId.value = '';
  }
}

function addEntry() {
  if (!selectedSource.value) {
    sourceError.value = '请先查看一个来源原文。';
    return;
  }
  const claimText = claim.value.trim();
  const quoteText = quote.value.trim();
  if (!claimText || !quoteText) {
    sourceError.value = '请填写项目事实和引用原文。';
    return;
  }
  if (fullSource.value && !fullSource.value.text.includes(quoteText)) {
    sourceError.value = '引文须为来源原文中的连续片段。';
    return;
  }
  entries.value = [...entries.value, {
    id: `entry_${newRequestId()}`,
    claim: claimText,
    source_id: selectedSource.value.source_id,
    quote: quoteText,
  }];
  claim.value = '';
  quote.value = '';
  sourceError.value = '';
  saveStatus.value = '已加入草稿，保存后生效。';
}

function removeEntry(id: string) {
  entries.value = entries.value.filter(item => item.id !== id);
}

function keepDraftCopy(open = false) {
  draftCopy.value = {
    entries: entries.value.map(item => ({ ...item })),
    notes: notes.value,
    baseRevision: baseRevision.value,
  };
  draftCopyOpen.value = open;
  saveStatus.value = '已保留当前草稿副本。';
}

async function copyDraft() {
  if (!draftCopyText.value) return;
  try {
    await navigator.clipboard.writeText(draftCopyText.value);
    saveStatus.value = '草稿副本已复制。';
  } catch {
    draftCopyOpen.value = true;
    saveStatus.value = '已展开草稿副本，可手动复制。';
  }
}

function restoreDraftCopy() {
  if (!draftCopy.value) return;
  entries.value = draftCopy.value.entries.map(item => ({ ...item }));
  notes.value = draftCopy.value.notes;
  draftCopyOpen.value = false;
  saveConflict.value = '';
  saveStatus.value = '已恢复冲突草稿副本，请核对最新版本后保存。';
}

function toggleDraftCopy() {
  draftCopyOpen.value = !draftCopyOpen.value;
}

function discardDraftCopy() {
  draftCopy.value = null;
  draftCopyOpen.value = false;
}

async function saveKnowledge() {
  const sid = sessionId.value;
  if (!sid || saving.value || projectBusy.value || archived.value) return;
  if (entries.value.some(item => !item.claim.trim() || !item.quote.trim())) {
    saveError.value = '每条知识都需要项目事实和引用原文。';
    return;
  }
  const payload = {
    content: normalizeKnowledgeContent(content.value),
    base_revision: baseRevision.value,
  };
  const requestKey = JSON.stringify(payload);
  if (pendingSaveKey !== requestKey || !pendingSaveId) {
    pendingSaveId = newRequestId();
    pendingSaveKey = requestKey;
    writeStoredDraft(sid, { entries: entries.value, notes: notes.value, baseRevision: baseRevision.value,
      baseline: baseline.value, pendingSaveId, pendingSaveKey });
  }
  writeStoredDraft(sid, { entries: entries.value, notes: notes.value, baseRevision: baseRevision.value,
    baseline: baseline.value, pendingSaveId, pendingSaveKey });
  saving.value = true;
  saveError.value = '';
  saveConflict.value = '';
  saveStatus.value = '';
  try {
    const saved = await projectKnowledgeApi.saveKnowledge(sid, {
      ...payload,
      client_request_id: pendingSaveId,
    });
    if (sid !== sessionId.value) return;
    const savedContent = normalizeKnowledgeContent(saved.content);
    document.value = saved;
    entries.value = savedContent.entries;
    notes.value = savedContent.notes;
    baseline.value = JSON.stringify(savedContent);
    baseRevision.value = saved.revision;
    pendingSaveId = '';
    pendingSaveKey = '';
    remoteUpdate.value = false;
    draftCopy.value = null;
    draftCopyOpen.value = false;
    removeStoredDraft(sid);
    saveStatus.value = `已保存 v${saved.revision}`;
  } catch (error) {
    if (sid !== sessionId.value) return;
    if (isConflict(error)) {
      saveConflict.value = '知识已在其他位置更新（版本冲突）。当前草稿已保留；相同草稿重试会沿用同一请求号；若仍冲突，请载入最新版。';
      keepDraftCopy();
    } else {
      saveError.value = `${errorText(error)}。当前草稿已保留，可直接重试。`;
    }
  } finally {
    if (sid === sessionId.value) saving.value = false;
  }
}

watch(sessionId, (next, previous) => {
  if (previous) rememberDraft(previous);
  resetForSession(next);
  if (next && props.active) void load();
}, { immediate: true });

watch(() => props.active, (active) => {
  if (active && sessionId.value && loadedSessionId !== sessionId.value) void load();
});

watch(contentKey, () => {
  const sid = sessionId.value;
  if (!sid || applyingServer || !shouldKeepDraft.value) return;
  writeStoredDraft(sid, {
    entries: entries.value,
    notes: notes.value,
    baseRevision: baseRevision.value,
    baseline: baseline.value,
    pendingSaveId,
    pendingSaveKey,
  });
}, { flush: 'sync' });

watch(() => store.lastSeq, (next, previous) => {
  if (next <= previous || !props.active || !sessionId.value
      || loading.value || loadedSessionId !== sessionId.value) return;
  const relevant = store.events.some(event => event.session_id === sessionId.value
    && event.seq > previous && event.seq <= next
    && ['source_updated', 'knowledge_updated', 'project_source_saved', 'project_knowledge_saved'].includes(event.type));
  if (relevant) void load();
});

onBeforeUnmount(() => rememberDraft(sessionId.value));
</script>

<template>
  <details class="knowledge-panel" data-testid="project-knowledge-panel">
    <summary>
      <span class="summary-title"><BookOpen :size="15" aria-hidden="true" />项目知识</span>
      <span class="summary-meta">
        {{ document ? `v${document.revision}` : '未保存' }} · {{ sources.length }} 来源
      </span>
    </summary>
    <div class="knowledge-body">
      <p v-if="!sessionId" class="empty-note">开始创作后可读取来源并保存项目事实。</p>
      <div v-else class="knowledge-session">
        <p v-if="archived" class="notice muted" data-testid="knowledge-archived">已归档作品只读。</p>
        <form class="read-form" novalidate @submit.prevent="readSource">
          <input v-model="readUrl" data-testid="knowledge-url" type="url" :disabled="reading || archived"
            placeholder="公开来源 URL，例如 https://example.com/article" />
          <button type="button" data-testid="knowledge-read" @click="readSource"
            :disabled="reading || archived || !readUrl.trim()">
            <Loader2 v-if="reading" :size="12" class="spin" aria-hidden="true" />
            {{ reading ? '读取中…' : '读取来源' }}
          </button>
        </form>
        <p v-if="readError" class="notice error" role="alert" data-testid="knowledge-error">{{ readError }}</p>
        <p v-if="loadError" class="notice error" role="alert" data-testid="knowledge-load-error">
          {{ loadError }}<button type="button" @click="load()">重试</button>
        </p>

        <section class="knowledge-section">
          <div class="section-heading">
            <h3>来源</h3>
            <span>{{ sources.length }}</span>
          </div>
          <p v-if="!sources.length" class="empty-inline">尚未读取来源。</p>
          <ul v-else class="source-list">
            <li v-for="item in sources" :key="item.source_id" :data-testid="`knowledge-source-${item.source_id}`">
              <div class="source-head">
                <a v-if="sourceHref(item)" :href="sourceHref(item)" target="_blank" rel="noopener noreferrer">
                  {{ sourceTitle(item) }}<ExternalLink :size="11" aria-hidden="true" />
                </a>
                <span v-else class="source-title">{{ sourceTitle(item) }}</span>
                <span v-if="item.source_changed" class="source-changed" data-testid="knowledge-source-changed">
                  来源已更新
                </span>
              </div>
              <p class="source-meta">抓取 {{ formatTime(item.retrieved_at) }} · 来源 v{{ item.revision }}</p>
              <button type="button" class="text-action" data-testid="knowledge-view-source"
                :disabled="loadingSourceId === item.source_id" @click="viewSource(item)">
                <Loader2 v-if="loadingSourceId === item.source_id" :size="11" class="spin" aria-hidden="true" />
                {{ loadingSourceId === item.source_id ? '读取原文…' : '查看原文' }}
              </button>
            </li>
          </ul>
          <p v-if="sourceError" class="notice error" role="alert" data-testid="knowledge-source-error">{{ sourceError }}</p>
        </section>

        <section v-if="fullSource" class="knowledge-section">
          <div class="section-heading"><h3>来源原文</h3><span>{{ sourceTitle(fullSource) }}</span></div>
          <pre class="source-text" data-testid="knowledge-source-text">{{ fullSource.text }}</pre>
        </section>

        <section class="knowledge-section entry-form">
          <div class="section-heading"><h3>引用原文</h3><span>保存前核对</span></div>
          <p v-if="selectedSource" class="selected-source" data-testid="knowledge-selected-source">
            当前来源：{{ sourceTitle(selectedSource) }}
          </p>
          <p v-else class="empty-inline">先查看一个来源原文，再摘录连续片段。</p>
          <textarea v-model="quote" data-testid="knowledge-quote" rows="2" :disabled="archived"
            placeholder="粘贴来源中的连续原文" />
          <input v-model="claim" data-testid="knowledge-claim" :disabled="archived"
            placeholder="写成可核对的项目事实" />
          <button type="button" class="secondary-action" data-testid="knowledge-add-entry"
            :disabled="archived || !selectedSource" @click="addEntry">加入草稿</button>
        </section>

        <section class="knowledge-section">
          <div class="section-heading"><h3>知识与引用</h3><span>{{ entries.length }} 条</span></div>
          <p v-if="dirty" class="draft-state">草稿未保存</p>
          <ul v-if="entries.length" class="entry-list" data-testid="knowledge-entries">
            <li v-for="item in entries" :key="item.id" :data-testid="`knowledge-entry-${item.id}`">
              <div class="entry-head">
                <strong>{{ item.claim }}</strong>
                <button type="button" class="icon-action" :disabled="archived" title="移除"
                  @click="removeEntry(item.id)"><Trash2 :size="12" aria-hidden="true" /></button>
              </div>
              <blockquote>{{ item.quote }}</blockquote>
              <p class="entry-source">引用：{{ sourceMap.get(item.source_id) ? sourceTitle(sourceMap.get(item.source_id)!) : '来源已不在列表' }}</p>
            </li>
          </ul>
          <p v-else class="empty-inline">尚未形成项目知识。</p>
          <p v-if="retainedHint" class="notice retained" data-testid="knowledge-retained">
            引用的来源已更新，旧引用仍保留，不会自动改写。
          </p>
          <p v-else-if="confirmedHint" class="notice retained" data-testid="knowledge-confirmed-retained">
            已确认知识保留当时引用原文。
          </p>
        </section>

        <label class="notes-field">
          <span>项目备注</span>
          <textarea v-model="notes" data-testid="knowledge-notes" rows="3" :disabled="archived"
            placeholder="补充必须保留的事实、口径或限制。" />
        </label>

        <p v-if="saveConflict" class="notice conflict" role="alert" data-testid="knowledge-conflict">
          <AlertCircle :size="13" aria-hidden="true" />{{ saveConflict }}
          <button type="button" data-testid="knowledge-copy-draft" @click="copyDraft">复制草稿</button>
          <button type="button" data-testid="knowledge-load-latest" @click="loadLatest">
            载入最新（替换当前，副本可恢复）
          </button>
        </p>
        <p v-else-if="remoteUpdate" class="notice conflict" role="status" data-testid="knowledge-remote-update">
          服务端知识已更新到 v{{ document?.revision }}，当前草稿未被覆盖。
          <button type="button" data-testid="knowledge-load-latest" @click="loadLatest">
            载入最新（替换当前草稿）
          </button>
        </p>
        <div v-if="draftCopy" class="draft-copy" data-testid="knowledge-draft-copy">
          <p>冲突草稿副本已保留，可复制、恢复或清除。</p>
          <div class="draft-copy-actions">
            <button type="button" @click="toggleDraftCopy">{{ draftCopyOpen ? '收起副本' : '查看副本' }}</button>
            <button type="button" data-testid="knowledge-restore-copy" @click="restoreDraftCopy">恢复草稿副本</button>
            <button type="button" @click="discardDraftCopy">清除副本</button>
          </div>
          <textarea v-if="draftCopyOpen" readonly :value="draftCopyText"
            data-testid="knowledge-draft-copy-text" rows="4" />
        </div>
        <p v-if="saveError" class="notice error" role="alert" data-testid="knowledge-save-error">{{ saveError }}</p>
        <p v-if="storageNotice" class="notice muted" role="status" data-testid="knowledge-storage-notice">{{ storageNotice }}</p>
        <p v-if="saveStatus" class="notice ok" role="status" data-testid="knowledge-status">
          <CheckCircle2 :size="13" aria-hidden="true" />{{ saveStatus }}
        </p>

        <div class="knowledge-footer">
          <span data-testid="knowledge-revision">{{ document ? `知识 v${document.revision}` : '尚未保存' }}</span>
          <button type="button" class="primary-action" data-testid="knowledge-save"
            :disabled="saveDisabled" :title="projectBusy ? '当前创作处理中，暂不能保存知识' : (archived ? '已归档作品只读' : '')"
            @click="saveKnowledge">
            <Loader2 v-if="saving" :size="12" class="spin" aria-hidden="true" />
            <Save v-else :size="12" aria-hidden="true" />
            {{ saving ? '保存中…' : '保存知识与引用' }}
          </button>
        </div>
      </div>
    </div>
  </details>
</template>

<style scoped>
.knowledge-panel { min-width: 0; border: 1px solid var(--border); border-radius: 10px; background: var(--surface-card); color: var(--text-body); }
.knowledge-panel > summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 11px 12px; cursor: pointer; list-style: none; }
.knowledge-panel > summary::-webkit-details-marker { display: none; }
.summary-title { display: inline-flex; align-items: center; gap: 6px; color: var(--text-title); font-size: 13px; font-weight: 650; }
.summary-meta { color: var(--text-muted); font-size: 10px; }
.knowledge-body { padding: 0 12px 12px; border-top: 1px solid var(--border); }
.read-form { display: flex; gap: 6px; margin-top: 10px; }
.read-form input { flex: 1; min-width: 0; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); color: var(--text-body); font: inherit; font-size: 11px; }
.read-form button, .secondary-action, .primary-action { display: inline-flex; align-items: center; justify-content: center; gap: 4px; border-radius: 6px; font: inherit; font-size: 11px; cursor: pointer; }
.read-form button { padding: 6px 9px; border: 1px solid var(--border); background: var(--surface-alt); color: var(--text-body); white-space: nowrap; }
.knowledge-section { padding: 10px 0; border-bottom: 1px dashed var(--border); }
.section-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.section-heading h3 { margin: 0; color: var(--text-title); font-size: 12px; font-weight: 600; }
.section-heading > span, .source-meta, .empty-inline, .draft-state, .entry-source { color: var(--text-muted); font-size: 10px; }
.source-list, .entry-list { list-style: none; display: grid; gap: 7px; margin: 7px 0 0; padding: 0; }
.source-list li { min-width: 0; padding: 7px 0; border-top: 1px dashed var(--border); }
.source-list li:first-child { border-top: 0; }
.source-head, .entry-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 6px; min-width: 0; }
.source-head a, .source-title { display: inline-flex; align-items: center; gap: 3px; min-width: 0; color: var(--primary-text); font-size: 11px; overflow-wrap: anywhere; text-decoration: none; }
.source-head a:hover { text-decoration: underline; }
.source-changed { flex-shrink: 0; padding: 1px 5px; border-radius: 4px; background: var(--warning-light, #fff7e6); color: var(--warning-text, #ad6800); font-size: 9px; }
.source-meta { margin: 3px 0 0; }
.text-action { margin-top: 3px; padding: 0; border: 0; background: transparent; color: var(--primary-text); font: inherit; font-size: 10px; cursor: pointer; }
.source-text { max-height: 190px; margin: 7px 0 0; padding: 8px; overflow: auto; border-radius: 6px; background: var(--surface-alt); color: var(--text-body); font: inherit; font-size: 11px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; }
.entry-form textarea, .entry-form input, .notes-field textarea { width: 100%; box-sizing: border-box; margin-top: 6px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); color: var(--text-body); font: inherit; font-size: 11px; resize: vertical; }
.selected-source { margin: 6px 0 0; color: var(--text-sub); font-size: 10px; overflow-wrap: anywhere; }
.secondary-action { margin-top: 6px; padding: 5px 9px; border: 1px solid var(--border); background: var(--surface-alt); color: var(--text-body); }
.entry-list li { padding: 7px 0; border-top: 1px dashed var(--border); }
.entry-list li:first-child { border-top: 0; }
.entry-head strong { min-width: 0; color: var(--text-title); font-size: 11px; font-weight: 600; overflow-wrap: anywhere; }
.entry-list blockquote { margin: 4px 0 0; padding-left: 8px; border-left: 2px solid var(--border-focus); color: var(--text-body); font-size: 11px; line-height: 1.55; overflow-wrap: anywhere; }
.entry-source { margin: 4px 0 0; overflow-wrap: anywhere; }
.icon-action { display: inline-grid; place-items: center; flex-shrink: 0; width: 20px; height: 20px; border: 0; border-radius: 4px; background: transparent; color: var(--text-muted); cursor: pointer; }
.icon-action:hover { background: var(--hover-bg); color: var(--danger-text, #b91c1c); }
.notes-field { display: grid; gap: 4px; padding: 10px 0 0; color: var(--text-sub); font-size: 11px; }
.notice { display: flex; align-items: flex-start; flex-wrap: wrap; gap: 5px; margin: 7px 0 0; padding: 6px 8px; border-radius: 6px; font-size: 10px; line-height: 1.55; overflow-wrap: anywhere; }
.notice.error { color: var(--danger-text, #b91c1c); background: var(--danger-light, #fef2f2); }
.notice.conflict { color: var(--warning-text, #ad6800); background: var(--warning-light, #fff7e6); }
.notice.ok { color: var(--success-text, #15803d); background: var(--success-light, #f0fdf4); }
.notice.muted, .notice.retained { color: var(--text-muted); background: var(--surface-alt); }
.notice button { border: 0; background: transparent; color: var(--primary-text); font: inherit; font-size: 10px; cursor: pointer; text-decoration: underline; }
.draft-copy { margin-top: 7px; padding: 7px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-alt); }
.draft-copy p { margin: 0; color: var(--text-sub); font-size: 10px; }
.draft-copy-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 4px; }
.draft-copy-actions button { padding: 0; border: 0; background: transparent; color: var(--primary-text); font: inherit; font-size: 10px; cursor: pointer; text-decoration: underline; }
.draft-copy textarea { width: 100%; box-sizing: border-box; margin-top: 6px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); color: var(--text-body); font: inherit; font-size: 10px; line-height: 1.55; resize: vertical; }
.knowledge-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding-top: 10px; }
.knowledge-footer > span { color: var(--text-muted); font-size: 10px; }
.primary-action { min-height: 29px; padding: 5px 10px; border: 1px solid var(--border-focus, #2f6fed); background: var(--primary, #2f6fed); color: #fff; }
button:disabled { opacity: .55; cursor: default; }
.spin { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@media (max-width: 760px) {
  .read-form { flex-wrap: wrap; }
  .read-form input { flex-basis: 100%; }
}
</style>
