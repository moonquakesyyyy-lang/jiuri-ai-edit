<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue';
import {
  AlertCircle, CheckCircle2, FileText, Film, ListChecks, Loader2, Save,
} from 'lucide-vue-next';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useVisiblePoll } from '@/composables/useVisiblePoll';
import CreationFlowProgress from './CreationFlowProgress.vue';
import { ApiError } from '@/services/api-client';
import { clearWorkspaceDraft, readWorkspaceDraft, writeWorkspaceDraft } from '@/utils/workspace-drafts';
import WorkspaceDraftRecovery from './WorkspaceDraftRecovery.vue';
import {
  CreationContinueError, creationProjectApi, emptyBriefContent, normalizeBrief, normalizeBriefContent, normalizeFlow,
  type ContinueCreationRequest, type CreationActionKind, type CreationAspectRatio,
  type CreationBrief, type CreationBriefContent, type CreationFlow, type CreationFlowState,
  type CreationFlowStep, type CreationStepState, type CreationWorkflowId,
} from '@/services/creation-project-api';

const props = withDefaults(defineProps<{ active?: boolean; compact?: boolean; referenceTarget?: HTMLElement | null }>(), {
  active: true, compact: false, referenceTarget: null,
});
const emit = defineEmits<{
  'focus-plan': [];
  'focus-task': [taskId: string];
  'focus-confirmations': [];
  'open-reference': [];
  'open-materials': [];
  'reference-dirty': [dirty: boolean];
  'reference-save-pending': [pending: boolean];
  'reference-ready': [ready: boolean];
}>();

interface BriefForm {
  workflow: CreationWorkflowId;
  title: string;
  objective: string;
  audience: string;
  product_facts: string;
  style: string;
  constraints: string;
  output_count: string;
  target_duration_seconds: string;
  aspect_ratio: CreationAspectRatio;
  reference_asset_id: string;
}

interface SavedDraft {
  content: CreationBriefContent;
  revision: number;
  baseline: string;
  pendingSaveId: string;
  pendingSaveKey: string;
}

const store = useAgentSessionStore();
const form = reactive<BriefForm>(formFromContent(emptyBriefContent()));
const editorOpen = ref(!props.compact);
const editorElement = ref<HTMLDetailsElement | null>(null);
const serverBrief = ref<CreationBrief | null>(null);
const flow = ref<CreationFlow | null>(null);
const baseline = ref('');
const baseRevision = ref(0);
const loading = ref(false);
const saving = ref(false);
const continuing = ref(false);
const saveError = ref('');
const saveConflict = ref('');
const saveStatus = ref('');
const flowError = ref('');
const flowStatus = ref('');
const loadError = ref('');
const storageNotice = ref('');
const remoteUpdate = ref(false);
const staleFlow = ref(false);
const DRAFT_STORAGE_KEY = 'jiuri_creation_project_drafts_v1';
const loadedSessionId = ref('');
let loadToken = 0;
let hydrating = false;
let pendingSaveId = '';
let pendingSaveKey = '';
let pendingActionId = '';
let pendingActionKey = '';

const sessionId = computed(() => store.sessionId || '');
const content = computed(() => buildContent());
const contentKey = computed(() => JSON.stringify(content.value));
const dirty = computed(() => Boolean(sessionId.value && baseline.value && contentKey.value !== baseline.value));
const pendingCount = computed(() => Math.max(flow.value?.pending_confirmation_ids.length ?? 0,
  store.pendingConfirmations.length));
const busy = computed(() => store.running || store.taskActive || store.sending || store.pendingOps > 0
  || (store.snapshot?.session?.session_id === sessionId.value && store.snapshot.project_busy === true)
  || flow.value?.state === 'running' || pendingCount.value > 0);
const actionBusy = computed(() => saving.value || continuing.value);
const referenceAssets = computed(() => store.manifest.assets.filter(asset =>
  /\.(mp4|mov|mkv|flv|avi|webm|m4v|ts|mts|m2ts|wmv|3gp)$/i.test(asset.path || asset.name)));
const referenceAsset = computed(() => referenceAssets.value.find(asset => asset.asset_id === form.reference_asset_id));
const referenceUnavailable = computed(() => Boolean(form.reference_asset_id && !referenceAsset.value));
const referenceDisabled = computed(() => !sessionId.value || loading.value || !baseline.value || busy.value || actionBusy.value);
const referenceDirty = computed(() => {
  if (!dirty.value) return false;
  try {
    const saved = normalizeBriefContent(JSON.parse(baseline.value));
    return form.reference_asset_id !== saved.reference_asset_id
      || (Boolean(form.reference_asset_id) && form.workflow !== saved.workflow);
  } catch { return Boolean(form.reference_asset_id); }
});
const referenceReady = computed(() => !sessionId.value || (loadedSessionId.value === sessionId.value
  && Boolean(baseline.value) && !loading.value && !loadError.value));
const nextAction = computed(() => flow.value?.next_action ?? null);
const briefState = computed(() => {
  if (!sessionId.value) return '未开始';
  if (saving.value) return '保存中';
  if (saveConflict.value) return '版本冲突';
  if (dirty.value) return '草稿未保存';
  return baseRevision.value > 0 ? `档案 v${baseRevision.value}` : '待保存';
});
const flowStateLabel = computed(() => flow.value ? FLOW_STATE_LABELS[flow.value.state]
  : loading.value ? '正在读取' : '等待流程');

const FLOW_STATE_LABELS: Record<CreationFlowState, string> = {
  ready: '可开始', running: '执行中', waiting_confirmation: '等待确认', blocked: '需处理', complete: '已完成',
};
const STEP_STATE_LABELS: Record<CreationStepState, string> = {
  pending: '未开始', ready: '可开始', running: '执行中', waiting_confirmation: '等待确认', blocked: '需处理', complete: '完成',
};
const UI_ACTIONS = new Set<CreationActionKind>([
  'save_brief', 'review_plan', 'open_reference', 'confirm', 'review_outputs',
]);
const nextActionDisabled = computed(() => {
  const action = nextAction.value;
  if (!action || !action.enabled) return true;
  return UI_ACTIONS.has(action.kind) ? saving.value : actionBusy.value;
});
const showActionSpinner = computed(() => Boolean(
  nextAction.value && !UI_ACTIONS.has(nextAction.value.kind) && continuing.value
));

function formFromContent(value: CreationBriefContent): BriefForm {
  return {
    workflow: value.workflow,
    title: value.title,
    objective: value.objective,
    audience: value.audience,
    product_facts: value.product_facts,
    style: value.style,
    constraints: value.constraints,
    output_count: value.output_count === null ? '' : String(value.output_count),
    target_duration_seconds: value.target_duration_seconds === null ? '' : String(value.target_duration_seconds),
    aspect_ratio: value.aspect_ratio,
    reference_asset_id: value.reference_asset_id,
  };
}

function applyForm(value: CreationBriefContent) {
  Object.assign(form, formFromContent(normalizeBriefContent(value)));
}

function buildContent(): CreationBriefContent {
  const output = asText(form.output_count).trim();
  const duration = asText(form.target_duration_seconds).trim();
  return {
    schema_version: 1,
    workflow: form.workflow,
    title: form.title.trim(),
    objective: form.objective.trim(),
    audience: form.audience.trim(),
    product_facts: form.product_facts.trim(),
    style: form.style.trim(),
    constraints: form.constraints.trim(),
    output_count: output ? Number(output) : null,
    target_duration_seconds: duration ? Number(duration) : null,
    aspect_ratio: form.aspect_ratio,
    reference_asset_id: form.reference_asset_id,
  };
}

function asText(value: unknown): string {
  return value === null || value === undefined ? '' : String(value);
}

function validate(): string {
  if (!form.objective.trim()) return '请填写创作目标。';
  if (referenceUnavailable.value) return '参考视频已不在当前素材清单中，请重新选择。';
  const output = asText(form.output_count).trim();
  if (output) {
    const value = Number(output);
    if (!Number.isInteger(value) || value < 1 || value > 20) return '成片数量须为 1–20 的整数。';
  }
  const duration = asText(form.target_duration_seconds).trim();
  if (duration) {
    const value = Number(duration);
    if (!Number.isFinite(value) || value < 0.1 || value > 900) return '目标时长须在 0.1–900 秒之间。';
  }
  return '';
}

function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `creation-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function isConflict(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 409 || error.status === 412
    || /CONFLICT|REVISION|SOURCE_VERSION|STALE/i.test(error.code || '')
    || /source_version|版本.*(过期|更新|冲突)/i.test(error.message || ''));
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : '请求失败';
}

function withHydration(action: () => void) {
  const previous = hydrating;
  hydrating = true;
  try { action(); }
  finally { hydrating = previous; }
}

function rememberDraft(sid: string) {
  if (!sid) return;
  if (!dirty.value && !saveError.value && !saveConflict.value) return;
  writeStoredDraft(sid, {
    content: content.value,
    revision: baseRevision.value,
    baseline: baseline.value,
    pendingSaveId,
    pendingSaveKey,
  });
}

function storedDrafts(): Record<string, SavedDraft> {
  try {
    const raw = JSON.parse(localStorage.getItem(DRAFT_STORAGE_KEY) || '{}');
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
    const result: Record<string, SavedDraft> = {};
    for (const [sid, value] of Object.entries(raw)) {
      if (!sid || !value || typeof value !== 'object') continue;
      const draft = value as Record<string, unknown>;
      const revision = typeof draft.revision === 'number' && Number.isSafeInteger(draft.revision)
        && draft.revision >= 0 ? draft.revision : 0;
      result[sid] = {
        content: normalizeBriefContent(draft.content),
        revision,
        baseline: typeof draft.baseline === 'string' ? draft.baseline : '',
        pendingSaveId: typeof draft.pendingSaveId === 'string' ? draft.pendingSaveId : '',
        pendingSaveKey: typeof draft.pendingSaveKey === 'string' ? draft.pendingSaveKey : '',
      };
    }
    return result;
  } catch {
    return {};
  }
}

function readStoredDraft(sid: string): SavedDraft | undefined {
  return storedDrafts()[sid];
}

function pendingRequest(draft: SavedDraft): { id: string; payload: unknown } | null {
  if (!draft.pendingSaveId) return null;
  try {
    const payload = JSON.parse(draft.pendingSaveKey || '{}') as unknown;
    return payload && typeof payload === 'object' && !Array.isArray(payload)
      ? { id: draft.pendingSaveId, payload } : null;
  } catch { return null; }
}

function writeStoredDraft(sid: string, draft: SavedDraft) {
  let legacyNotice = '';
  try {
    const all = storedDrafts();
    all[sid] = draft;
    localStorage.setItem(DRAFT_STORAGE_KEY, JSON.stringify(all));
  } catch (error) {
    legacyNotice = `旧版创作档案保存失败：${errorText(error)}。当前输入已保留。`;
  }
  storageNotice.value = writeWorkspaceDraft({ scope: sid, document: 'creation-brief', baseRevision: draft.revision,
    baseline: draft.baseline, content: draft.content, pendingRequest: pendingRequest(draft) }) || legacyNotice;
}

function removeStoredDraft(sid: string) {
  let legacyNotice = '';
  try {
    const all = storedDrafts();
    if (sid in all) {
      delete all[sid];
      localStorage.setItem(DRAFT_STORAGE_KEY, JSON.stringify(all));
    }
  } catch (error) {
    legacyNotice = `旧版创作档案清理失败：${errorText(error)}。`;
  }
  storageNotice.value = clearWorkspaceDraft(sid, 'creation-brief') || legacyNotice;
}

function retryDraftStorage() {
  const sid = sessionId.value;
  if (!sid) return;
  storageNotice.value = '';
  rememberDraft(sid);
}

function resetForSession(sid: string) {
  withHydration(() => {
    loadToken += 1;
    loading.value = false;
    loadedSessionId.value = '';
    serverBrief.value = null;
    flow.value = null;
    baseline.value = '';
    baseRevision.value = 0;
    saveError.value = '';
    saveConflict.value = '';
    saveStatus.value = '';
    flowError.value = '';
    flowStatus.value = '';
    loadError.value = '';
    remoteUpdate.value = false;
    staleFlow.value = false;
    pendingSaveId = '';
    pendingSaveKey = '';
    pendingActionId = '';
    pendingActionKey = '';
    const restored = sid ? readWorkspaceDraft<CreationBriefContent>(sid, 'creation-brief') : { draft: null, notice: '' };
    storageNotice.value = restored.notice;
    const draft = restored.draft ? { content: normalizeBriefContent(restored.draft.content), revision: restored.draft.baseRevision,
      baseline: restored.draft.baseline, pendingSaveId: (restored.draft.pendingRequest as { id?: string } | null)?.id || '',
      pendingSaveKey: JSON.stringify((restored.draft.pendingRequest as { payload?: unknown } | null)?.payload ?? {}) }
      : (sid ? readStoredDraft(sid) : undefined);
    if (draft) {
      applyForm(draft.content);
      baseline.value = draft.baseline;
      baseRevision.value = draft.revision;
      pendingSaveId = draft.pendingSaveId;
      pendingSaveKey = draft.pendingSaveKey;
    } else {
      applyForm(emptyBriefContent());
    }
  });
}

function ingestBrief(brief: CreationBrief, force = false) {
  const sid = sessionId.value;
  if (!sid || (brief.session_id && brief.session_id !== sid)) return;
  withHydration(() => {
    serverBrief.value = brief;
    const incoming = normalizeBriefContent(brief.content);
    const incomingKey = JSON.stringify(incoming);
    const draft = readWorkspaceDraft<CreationBriefContent>(sid, 'creation-brief').draft ?? readStoredDraft(sid);
    if (force) {
      removeStoredDraft(sid);
      applyForm(incoming);
      baseline.value = incomingKey;
      baseRevision.value = brief.revision;
      remoteUpdate.value = false;
      saveConflict.value = '';
      saveError.value = '';
      pendingSaveId = '';
      pendingSaveKey = '';
      return;
    }
    if (draft) {
      remoteUpdate.value = brief.revision > ('baseRevision' in draft ? draft.baseRevision : draft.revision);
      return;
    }
    if (!dirty.value && !saving.value && !continuing.value) {
      applyForm(incoming);
      baseline.value = incomingKey;
      baseRevision.value = brief.revision;
      remoteUpdate.value = false;
      return;
    }
    if (brief.revision > baseRevision.value) remoteUpdate.value = true;
  });
}

async function load(force = false) {
  const sid = sessionId.value;
  if (!sid || !props.active || loading.value) return;
  const token = ++loadToken;
  loading.value = true;
  loadError.value = '';
  try {
    const view = await creationProjectApi.getCreation(sid);
    if (token !== loadToken || sid !== sessionId.value) return;
    loadedSessionId.value = sid;
    flow.value = normalizeFlow(view.flow);
    const normalizedBrief = normalizeBrief(view.brief);
    if (normalizedBrief) ingestBrief(normalizedBrief, force);
    else if (force || !baseline.value) {
      withHydration(() => {
        if (force) removeStoredDraft(sid);
        applyForm(emptyBriefContent());
        baseline.value = JSON.stringify(emptyBriefContent());
        baseRevision.value = 0;
      });
    }
  } catch (error) {
    if (token === loadToken && sid === sessionId.value) loadError.value = errorText(error);
  } finally {
    if (token === loadToken) loading.value = false;
  }
}

async function loadLatestBrief() {
  await load(true);
}

async function saveBrief() {
  const sid = sessionId.value;
  if (!sid || saving.value || busy.value) return;
  const invalid = validate();
  if (invalid) {
    saveError.value = invalid;
    return;
  }
  const payload = buildContent();
  const key = JSON.stringify(payload);
  if (pendingSaveKey !== key || !pendingSaveId) {
    pendingSaveId = newRequestId();
    pendingSaveKey = key;
  }
  const requestId = pendingSaveId;
  saving.value = true;
  saveError.value = '';
  saveConflict.value = '';
  saveStatus.value = '';
  try {
    const response = await creationProjectApi.saveBrief(sid, {
      content: payload,
      base_revision: baseRevision.value,
      client_request_id: requestId,
    });
    const saved = normalizeBrief(response);
    if (!saved) throw new Error('服务端返回的项目档案无效');
    if (sid !== sessionId.value) return;
    const savedContent = normalizeBriefContent(saved.content);
    withHydration(() => {
      serverBrief.value = saved;
      applyForm(savedContent);
      baseline.value = JSON.stringify(savedContent);
      baseRevision.value = saved.revision;
      pendingSaveId = '';
      pendingSaveKey = '';
      remoteUpdate.value = false;
      removeStoredDraft(sid);
    });
    saveStatus.value = `已保存 v${saved.revision}`;
    await refreshFlowAfterMutation(sid);
  } catch (error) {
    if (sid !== sessionId.value) return;
    if (isConflict(error)) {
      saveConflict.value = '档案已在其他位置更新（版本冲突）。当前草稿已保留，请载入最新版本核对后再保存。';
    } else {
      saveError.value = `${errorText(error)}。当前草稿已保留，可直接重试。`;
    }
  } finally {
    saving.value = false;
  }
}

async function refreshFlowAfterMutation(sid: string) {
  try {
    const view = await creationProjectApi.getCreation(sid);
    if (sid !== sessionId.value) return;
    const nextFlow = normalizeFlow(view.flow);
    if (nextFlow) flow.value = nextFlow;
    const nextBrief = normalizeBrief(view.brief);
    if (nextBrief) {
      serverBrief.value = nextBrief;
      if (nextBrief.revision > baseRevision.value) remoteUpdate.value = true;
    }
  } catch (error) {
    if (sid === sessionId.value && !saveError.value) {
      loadError.value = `档案已保存，但流程刷新失败：${errorText(error)}`;
    }
  }
}

function outputTaskId(): string {
  const steps = [...(flow.value?.steps ?? [])];
  const preferred = steps.reverse().find(step => ['review_outputs', 'render', 'preview'].includes(step.id) && step.task_id);
  return preferred?.task_id ?? steps.find(step => step.task_id)?.task_id ?? '';
}

async function runNextAction(checkpoint = false) {
  const action = nextAction.value;
  const resume = checkpoint ? flow.value?.checkpoint_resume : undefined;
  if (!action || (resume ? actionBusy.value : nextActionDisabled.value)) return;
  if (!resume && action.kind === 'save_brief') {
    await focusBrief();
    return;
  }
  if (!resume && action.kind === 'review_plan') {
    emit('focus-plan');
    return;
  }
  if (!resume && action.kind === 'open_reference') {
    emit('open-reference');
    return;
  }
  if (!resume && action.kind === 'confirm') {
    emit('focus-confirmations');
    return;
  }
  if (!resume && action.kind === 'review_outputs') {
    const taskId = outputTaskId();
    if (taskId) emit('focus-task', taskId);
    else flowError.value = '成片任务尚未生成可定位的任务记录。';
    return;
  }
  if (!resume && action.kind === 'none') return;
  if (!resume && UI_ACTIONS.has(action.kind)) return;

  const current = flow.value;
  const sid = sessionId.value;
  if (!current || !sid) return;
  const actionKey = `${current.source_version}:${action.kind}:${checkpoint}`;
  if (pendingActionKey !== actionKey || !pendingActionId) {
    pendingActionId = newRequestId();
    pendingActionKey = actionKey;
  }
  const request: ContinueCreationRequest = resume || {
    source_version: current.source_version,
    client_request_id: pendingActionId,
  };
  continuing.value = true;
  flowError.value = '';
  flowStatus.value = '';
  staleFlow.value = false;
  try {
    const result = checkpoint
      ? await creationProjectApi.continueCreation(sid, request, true)
      : await creationProjectApi.continueCreation(sid, request);
    if (sid !== sessionId.value) return;
    const nextFlow = normalizeFlow(result.flow);
    if (!nextFlow) throw new Error('服务端返回的创作流程无效');
    flow.value = nextFlow;
    pendingActionId = '';
    pendingActionKey = '';
    const message = result.result?.message;
    flowStatus.value = typeof message === 'string' && message ? message : `已推进到：${nextFlow.next_action.label}`;
    if (result.stop_reason === 'source_changed') flowStatus.value = '项目内容已变化，已停止连续推进，请核对当前方案。';
    if (result.stop_reason === 'cancelled') flowStatus.value = '连续推进已停止，已完成步骤保留。';
    await store.refresh();
    await store.backfill();
  } catch (error) {
    if (sid !== sessionId.value) return;
    if (error instanceof CreationContinueError) {
      if (error.flow) {
        const failedFlow = normalizeFlow(error.flow);
        if (failedFlow) flow.value = failedFlow;
        pendingActionId = '';
        pendingActionKey = '';
      }
      flowError.value = error.message;
      staleFlow.value = /SOURCE_VERSION|CONFLICT|REVISION/i.test(error.code);
      return;
    }
    if (isConflict(error)) {
      flowError.value = '流程版本已更新，请刷新后再继续。';
      staleFlow.value = true;
      pendingActionId = '';
      pendingActionKey = '';
    } else {
      flowError.value = `${errorText(error)}。可重试，本次继续请求会沿用同一请求号。`;
    }
  } finally {
    continuing.value = false;
  }
}

function stepStateLabel(step: CreationFlowStep): string {
  if (step.state === 'complete' && step.id.toLowerCase().includes('render')) return '成片待核对';
  return STEP_STATE_LABELS[step.state];
}

function onEditorToggle(event: Event) {
  editorOpen.value = (event.target as HTMLDetailsElement).open;
}

async function focusBrief() {
  editorOpen.value = true;
  await nextTick();
  editorElement.value?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  editorElement.value?.querySelector<HTMLTextAreaElement>('[data-testid="brief-objective"]')?.focus();
}

function referenceChanged() {
  if (form.reference_asset_id) form.workflow = 'replicate';
  saveStatus.value = '';
}

defineExpose({ focusBrief, referenceDirty });

watch(sessionId, (next, previous) => {
  if (previous) rememberDraft(previous);
  resetForSession(next);
  if (next && props.active) void load();
}, { immediate: true });

watch(() => props.active, (active) => {
  if (!active || !sessionId.value) return;
  if (!dirty.value && !actionBusy.value) resetForSession(sessionId.value);
  void load();
});

watch(() => store.snapshot?.events_seq, (seq, previous) => {
  if (seq !== previous && props.active && sessionId.value) void load();
});

watch(contentKey, () => {
  const sid = sessionId.value;
  if (hydrating || !sid || !dirty.value) return;
  writeStoredDraft(sid, {
    content: content.value,
    revision: baseRevision.value,
    baseline: baseline.value,
    pendingSaveId,
    pendingSaveKey,
  });
}, { flush: 'sync' });

watch(referenceDirty, (dirty) => emit('reference-dirty', dirty), { flush: 'sync', immediate: true });
watch(referenceReady, (ready) => emit('reference-ready', ready), { flush: 'sync', immediate: true });
watch(saving, (pending) => emit('reference-save-pending', pending), { flush: 'sync', immediate: true });

useVisiblePoll(async () => {
  if (!props.active || !sessionId.value || !busy.value || loading.value || actionBusy.value) return;
  await load();
}, 2000);

onBeforeUnmount(() => rememberDraft(sessionId.value));
</script>

<template>
  <Teleport v-if="props.referenceTarget" :to="props.referenceTarget">
    <section class="reference-slot" data-testid="creation-reference-slot" aria-label="参考视频">
      <Film :size="16" aria-hidden="true" />
      <label class="reference-field">
        <span>参考视频</span>
        <select v-model="form.reference_asset_id" data-testid="creation-reference-select"
          :disabled="referenceDisabled" @change="referenceChanged">
          <option value="">从当前素材选择</option>
          <option v-if="referenceUnavailable" :value="form.reference_asset_id" disabled>原参考视频待核对</option>
          <option v-for="asset in referenceAssets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option>
        </select>
      </label>
      <button v-if="sessionId && referenceAssets.length && !loading && baseline" type="button" class="reference-action"
        data-testid="creation-reference-edit-brief" @click="focusBrief">完善档案</button>
      <button v-else type="button" class="reference-action" data-testid="creation-reference-read-materials"
        @click="emit('open-materials')">读取素材</button>
      <p v-if="referenceUnavailable" role="status" data-testid="creation-reference-unavailable">参考视频已不在当前素材清单中，请重新选择。</p>
      <p v-else-if="busy" role="status">当前创作处理中或有待确认项，处理后可更换参考视频。</p>
      <p v-else-if="loading">正在读取当前项目档案…</p>
      <p v-else-if="referenceAsset" data-testid="creation-reference-status">{{ referenceAsset.name }} · {{ dirty ? '草稿待保存' : `档案 v${baseRevision}` }}</p>
      <p v-else>从素材目录读取视频后选择，完善并保存项目档案。</p>
    </section>
  </Teleport>
  <section class="creation-project" :class="{ compact: props.compact }" data-testid="creation-project-panel">
    <div class="panel-heading">
      <div>
        <h2><FileText :size="14" aria-hidden="true" />项目创作档案</h2>
        <p class="panel-summary" data-testid="creation-brief-summary">{{ briefState }}</p>
      </div>
      <span v-if="pendingCount" class="pending-count" data-testid="project-pending-count">{{ pendingCount }} 项待确认</span>
    </div>

    <p v-if="!sessionId" class="empty-note" data-testid="creation-no-session">开始创作后可保存项目档案</p>

    <template v-else>
      <details ref="editorElement" class="brief-editor" :open="editorOpen" data-testid="brief-editor" @toggle="onEditorToggle">
        <summary>
          <span>创作档案</span>
          <span class="summary-meta">{{ serverBrief?.revision ? `服务端 v${serverBrief.revision}` : '尚未保存' }}</span>
        </summary>
        <form class="brief-form" data-testid="creation-brief-form" @submit.prevent="saveBrief">
          <div class="brief-row workflow-row">
            <span class="field-label">创作方式</span>
            <div class="workflow-choice">
              <label><input v-model="form.workflow" type="radio" value="mix" data-testid="brief-workflow-mix" :disabled="saving" />混剪</label>
              <label><input v-model="form.workflow" type="radio" value="replicate" data-testid="brief-workflow-replicate" :disabled="saving" />复刻</label>
            </div>
          </div>
          <label class="field">
            <span>项目名称 <em>可选</em></span>
            <input v-model="form.title" data-testid="brief-title" :disabled="saving" placeholder="例如：三年级数学绘本带货" />
          </label>
          <label class="field">
            <span>创作目标 <em>必填</em></span>
            <textarea v-model="form.objective" data-testid="brief-objective" :disabled="saving" rows="3"
              placeholder="例如：用科普绘本素材做 5 条 30 秒竖屏带货视频，突出年级和知识卖点。" />
          </label>
          <label class="field">
            <span>目标受众</span>
            <textarea v-model="form.audience" data-testid="brief-audience" :disabled="saving" rows="2"
              placeholder="例如：小学三年级学生家长，关注同步练习与阅读兴趣。" />
          </label>
          <label class="field">
            <span>商品事实</span>
            <textarea v-model="form.product_facts" data-testid="brief-product-facts" :disabled="saving" rows="3"
              placeholder="书名、册数、适用年级、内容特色、价格或活动等可核对信息。" />
          </label>
          <label class="field">
            <span>风格</span>
            <textarea v-model="form.style" data-testid="brief-style" :disabled="saving" rows="2"
              placeholder="例如：真实课堂场景、轻快口播、字幕清晰。" />
          </label>
          <label class="field">
            <span>约束</span>
            <textarea v-model="form.constraints" data-testid="brief-constraints" :disabled="saving" rows="2"
              placeholder="必须保留或必须避免的内容、品牌措辞、素材限制。" />
          </label>
          <div class="field-grid">
            <label class="field">
              <span>成片数量</span>
              <input v-model="form.output_count" data-testid="brief-output-count" :disabled="saving"
                type="number" min="1" max="20" step="1" inputmode="numeric" placeholder="1–20" />
            </label>
            <label class="field">
              <span>单条时长（秒）</span>
              <input v-model="form.target_duration_seconds" data-testid="brief-duration" :disabled="saving"
                type="number" min="0.1" max="900" step="0.1" inputmode="decimal" placeholder="0.1–900" />
            </label>
            <label class="field">
              <span>画幅</span>
              <select v-model="form.aspect_ratio" data-testid="brief-aspect-ratio" :disabled="saving">
                <option value="">自动</option>
                <option value="9:16">9:16</option>
                <option value="16:9">16:9</option>
                <option value="1:1">1:1</option>
                <option value="4:3">4:3</option>
                <option value="3:4">3:4</option>
              </select>
            </label>
            <label class="field">
              <span>参考素材</span>
              <select v-model="form.reference_asset_id" data-testid="brief-reference" :disabled="referenceDisabled" @change="referenceChanged">
                <option value="">不指定</option>
                <option v-if="referenceUnavailable" :value="form.reference_asset_id" disabled>原参考视频待核对</option>
                <option v-for="asset in referenceAssets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option>
              </select>
            </label>
          </div>
          <div class="form-footer">
            <span v-if="saveStatus && !dirty" class="save-note" data-testid="brief-saved">{{ saveStatus }}</span>
            <span v-else-if="dirty" class="save-note dirty">有未保存修改</span>
            <button class="primary-action" type="submit" data-testid="save-brief"
              :disabled="saving || busy || !form.objective.trim()"
              :title="busy && !saving ? '当前创作处理中或有待确认项，暂不能保存档案' : ''">
              <Loader2 v-if="saving" :size="13" class="spin" aria-hidden="true" />
              <Save v-else :size="13" aria-hidden="true" />
              {{ saving ? '保存中…' : '保存档案' }}
            </button>
          </div>
        </form>
      </details>

      <p v-if="saveConflict" class="notice conflict" role="alert" data-testid="brief-conflict">
        <AlertCircle :size="13" aria-hidden="true" />{{ saveConflict }}
        <button type="button" data-testid="load-latest-brief" @click="loadLatestBrief">载入最新档案</button>
      </p>
      <p v-else-if="remoteUpdate" class="notice conflict" role="status" data-testid="brief-remote-update">
        服务端档案已更新到 v{{ serverBrief?.revision }}，当前草稿未被覆盖。
        <button type="button" data-testid="load-latest-brief" @click="loadLatestBrief">载入最新档案</button>
      </p>
      <p v-if="saveError" class="notice error" role="alert" data-testid="brief-error">{{ saveError }}</p>
      <div v-if="storageNotice" class="notice muted" role="status" data-testid="brief-storage-notice">
        <WorkspaceDraftRecovery :scope="sessionId" document="creation-brief" :notice="storageNotice" @retry="retryDraftStorage" />
      </div>
      <p v-if="loadError" class="notice error" role="alert" data-testid="flow-load-error">
        <AlertCircle :size="13" aria-hidden="true" />{{ loadError }}
        <button type="button" data-testid="reload-creation" @click="load()">重试</button>
      </p>

      <section class="flow-section" data-testid="creation-flow">
        <div class="flow-heading">
          <h3><ListChecks :size="14" aria-hidden="true" />创作流程</h3>
          <span class="flow-state" :class="flow?.state ?? 'ready'" data-testid="flow-state">{{ flowStateLabel }}</span>
        </div>
        <CreationFlowProgress v-if="flow?.steps.length" :steps="flow.steps"
          :next-action="flow.next_action.label" />
        <ol v-if="flow?.steps.length" class="step-list">
          <li v-for="step in flow.steps" :key="step.id" class="flow-step" :class="step.state"
            :data-testid="`flow-step-${step.id}`" :data-step-state="step.state">
            <span class="step-dot" aria-hidden="true">
              <CheckCircle2 v-if="step.state === 'complete'" :size="13" />
              <Loader2 v-else-if="step.state === 'running'" :size="13" class="spin" />
              <AlertCircle v-else-if="step.state === 'blocked' || step.state === 'waiting_confirmation'" :size="13" />
            </span>
            <div class="step-body">
              <div class="step-title">
                <span>{{ step.label }}</span>
                <span class="step-state" :data-testid="`flow-step-state-${step.id}`">{{ stepStateLabel(step) }}</span>
              </div>
              <p v-if="step.detail">{{ step.detail }}</p>
              <button v-if="step.task_id" type="button" class="task-link" :data-task-id="step.task_id"
                :data-testid="`flow-task-${step.id}`" @click="emit('focus-task', step.task_id)">
                任务 {{ step.task_id }}
              </button>
              <ul v-if="step.artifacts?.length" class="artifact-list">
                <li v-for="artifact in step.artifacts" :key="`${step.id}-${artifact.path}-${artifact.name}`"
                  :class="{ missing: !artifact.exists }" :title="artifact.path">
                  <span>{{ artifact.name || artifact.path }}</span>
                  <span class="artifact-state">{{ artifact.exists ? '存在' : '缺失' }}</span>
                </li>
              </ul>
            </div>
          </li>
        </ol>
        <p v-else class="empty-note">流程尚未返回步骤。</p>

        <div class="next-action">
          <button type="button" class="primary-action" data-testid="flow-next-action"
            :disabled="nextActionDisabled" @click="runNextAction()">
            <Loader2 v-if="showActionSpinner" :size="13" class="spin" aria-hidden="true" />
            <span>{{ nextAction?.label || '暂无下一步' }}</span>
          </button>
          <button v-if="flow?.checkpoint_resume || (flow?.state === 'ready' && nextAction && ['inspect_materials', 'propose_plan', 'preview', 'prepare_render'].includes(nextAction.kind))"
            type="button" class="primary-action" data-testid="flow-advance"
            :disabled="flow?.checkpoint_resume ? actionBusy : nextActionDisabled" @click="runNextAction(true)">{{ flow?.checkpoint_resume ? '核查并恢复连续推进' : '推进到下一检查点' }}</button>
          <p v-if="flow?.state === 'ready'" class="action-reason">连续完成素材检查和方案准备，遇到确认、运行中任务或缺项时等待。</p>
          <p v-if="nextAction?.reason" class="action-reason" data-testid="flow-action-reason">{{ nextAction.reason }}</p>
          <p v-if="flowError" class="notice error" role="alert" data-testid="flow-error">
            {{ flowError }}
            <button v-if="staleFlow" type="button" data-testid="refresh-flow" @click="load()">刷新流程</button>
          </p>
          <p v-if="flowStatus" class="notice ok" role="status" data-testid="flow-status">{{ flowStatus }}</p>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
.reference-slot { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; min-width: 0; padding: 8px 16px 10px; border-top: 1px solid var(--border-subtle); color: var(--text-sub); background: #ffffff; }
.reference-slot > svg { flex-shrink: 0; color: var(--brand); }
.reference-field { display: flex; flex: 1; align-items: center; gap: 8px; min-width: 0; font-size: 12px; }
.reference-field > span { flex-shrink: 0; color: var(--text-muted); font-size: 11.5px; }
.reference-field select { width: 100%; min-width: 0; max-width: 300px; height: 28px; padding: 0 8px; border: 1px solid transparent; border-radius: 7px; background: var(--surface-alt); color: var(--text-title); font: inherit; font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui); }
.reference-field select:hover:not(:disabled) { background: var(--surface-hover); }
.reference-field select:focus { background: var(--surface); border-color: var(--border-focus); outline: none; }
.reference-action { flex-shrink: 0; padding: 3px 8px; border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--brand); font: inherit; font-size: 11.5px; font-weight: 500; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui); }
.reference-action:hover { background: var(--brand-soft); }
.reference-slot > p { flex-basis: 100%; margin: 0; font-size: 11px; color: var(--text-muted); line-height: 1.45; overflow-wrap: anywhere; }
@media (max-width: 520px) { .reference-slot { gap: 4px 6px; padding: 7px 10px; } .reference-field select { padding: 0 6px; font-size: 11px; } .reference-slot > p { font-size: 10px; } }
.creation-project { min-width: 0; border: 1px solid var(--border); border-radius: var(--radius-card); background: var(--surface-card); color: var(--text-body); }
.panel-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; padding: 14px 16px 10px; }
.panel-heading h2, .flow-heading h3 { display: flex; align-items: center; gap: 6px; margin: 0; color: var(--text-hero); font-size: 12.5px; font-weight: 600; }
.panel-summary { margin: 3px 0 0; color: var(--text-muted); font-size: 11px; }
.pending-count { flex-shrink: 0; padding: 2px 7px; border-radius: 999px; background: var(--warning-light); color: var(--warning-text); font-size: 10.5px; font-weight: 500; }
.empty-note { margin: 0; padding: 0 16px 12px; color: var(--text-muted); font-size: 11.5px; line-height: 1.6; overflow-wrap: anywhere; }
.brief-editor { border-top: 1px solid var(--border-subtle); }
.brief-editor > summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 16px; color: var(--text-title); font-size: 12px; font-weight: 500; cursor: pointer; list-style: none; transition: background-color var(--dur-fast) var(--ease-ui); }
.brief-editor > summary:hover { background: var(--surface-alt); }
.brief-editor > summary::-webkit-details-marker { display: none; }
.brief-editor > summary::before { content: '▸'; margin-right: 2px; color: var(--text-muted); transition: transform .12s ease; }
.brief-editor[open] > summary::before { transform: rotate(90deg); }
.brief-editor > summary > span:first-of-type { flex: 1; }
.summary-meta { color: var(--text-muted); font-size: 10px; font-weight: 400; }
.brief-form { display: grid; gap: 9px; padding: 0 12px 12px; }
.field { display: flex; flex-direction: column; gap: 4px; min-width: 0; color: var(--text-sub); font-size: 11px; }
.field > span { display: flex; align-items: center; gap: 4px; }
.field em { color: var(--text-muted); font-size: 10px; font-style: normal; }
.field input, .field textarea, .field select { width: 100%; min-width: 0; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); color: var(--text-body); font: inherit; font-size: 12px; }
.field textarea { resize: vertical; line-height: 1.6; }
.field input:disabled, .field textarea:disabled, .field select:disabled { opacity: .65; }
.field-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; }
.workflow-row { gap: 5px; }
.workflow-choice { display: flex; flex-wrap: wrap; gap: 12px; }
.workflow-choice label { display: inline-flex; align-items: center; gap: 4px; color: var(--text-body); font-size: 12px; }
.workflow-choice input { width: auto; }
.form-footer { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; padding-top: 2px; }
.save-note { margin-right: auto; color: var(--success-text, #15803d); font-size: 11px; }
.save-note.dirty { color: var(--warning-text, #ad6800); }
.primary-action { display: inline-flex; align-items: center; justify-content: center; gap: 5px; min-height: 30px; max-width: 100%; padding: 6px 11px; border: 1px solid var(--primary); border-radius: var(--radius-md); background: var(--primary); color: var(--primary-fg); font: inherit; font-size: 12px; font-weight: 500; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), opacity var(--dur-fast) var(--ease-ui); }
.primary-action:hover:not(:disabled) { background: var(--primary-hover); }
.primary-action span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.primary-action:disabled { opacity: .45; background: var(--surface-alt); border-color: var(--border); color: var(--text-muted); cursor: default; }
.notice { display: flex; align-items: flex-start; flex-wrap: wrap; gap: 5px; margin: 0; padding: 7px 12px; font-size: 11px; line-height: 1.6; overflow-wrap: anywhere; }
.notice.error { color: var(--danger-text, #b91c1c); background: var(--danger-light, #fef2f2); }
.notice.conflict { color: var(--warning-text, #ad6800); background: var(--warning-light, #fff7e6); }
.notice.ok { color: var(--success-text, #15803d); background: var(--success-light, #f0fdf4); }
.notice button { border: 0; background: transparent; color: var(--primary-text, #2f6fed); font: inherit; font-size: 11px; cursor: pointer; text-decoration: underline; }
.flow-section { border-top: 1px solid var(--border-subtle); padding: 12px 16px 14px; }
.flow-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.flow-state { padding: 2px 7px; border-radius: 999px; background: var(--surface-alt); color: var(--text-sub); font-size: 10.5px; }
.flow-state.running { color: var(--warning-text, #ad6800); background: var(--warning-light, #fff7e6); }
.flow-state.waiting_confirmation, .flow-state.blocked { color: var(--danger-text, #b91c1c); background: var(--danger-light, #fef2f2); }
.flow-state.complete { color: var(--success-text, #15803d); background: var(--success-light, #f0fdf4); }
.step-list { list-style: none; display: grid; gap: 7px; margin: 0; padding: 0; }
.flow-step { display: flex; align-items: flex-start; gap: 7px; min-width: 0; padding: 6px 0; border-bottom: 1px dashed var(--border); }
.flow-step:last-child { border-bottom: 0; }
.step-dot { display: grid; place-items: center; width: 16px; height: 16px; flex-shrink: 0; color: var(--text-muted); }
.flow-step.complete .step-dot { color: var(--success-text, #15803d); }
.flow-step.running .step-dot { color: var(--warning-text, #ad6800); }
.flow-step.blocked .step-dot, .flow-step.waiting_confirmation .step-dot { color: var(--danger-text, #b91c1c); }
.step-body { flex: 1; min-width: 0; }
.step-title { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--text-body); }
.step-state { flex-shrink: 0; color: var(--text-muted); font-size: 10px; }
.step-body p { margin: 3px 0 0; color: var(--text-muted); font-size: 11px; line-height: 1.55; overflow-wrap: anywhere; }
.task-link { display: inline-block; max-width: 100%; margin-top: 4px; padding: 0; border: 0; background: transparent; color: var(--primary-text, #2f6fed); font: inherit; font-size: 10px; text-align: left; overflow-wrap: anywhere; cursor: pointer; }
.artifact-list { list-style: none; margin: 5px 0 0; padding: 0; display: grid; gap: 3px; }
.artifact-list li { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; min-width: 0; color: var(--text-sub); font-size: 10px; }
.artifact-list li span:first-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.artifact-state { flex-shrink: 0; color: var(--success-text, #15803d); }
.artifact-list li.missing .artifact-state { color: var(--danger-text, #b91c1c); }
.next-action { display: grid; gap: 5px; margin-top: 10px; }
.next-action .primary-action { width: 100%; }
.action-reason { margin: 0; color: var(--text-muted); font-size: 10px; line-height: 1.55; overflow-wrap: anywhere; }
.spin { animation: spin 1s linear infinite; }
.creation-project.compact { border-radius: 0; border: 0; }
button:focus-visible, input:focus-visible, textarea:focus-visible, select:focus-visible, summary:focus-visible { outline: 2px solid var(--border-focus); outline-offset: 2px; }
@keyframes spin { to { transform: rotate(360deg); } }
@media (max-width: 560px) {
  .field-grid { grid-template-columns: minmax(0, 1fr); }
  .form-footer { align-items: flex-end; }
  .form-footer .primary-action { width: 100%; }
}
@media (prefers-reduced-motion: reduce) {
  .spin { animation: none; }
  .brief-editor > summary::before { transition: none; }
}
</style>
