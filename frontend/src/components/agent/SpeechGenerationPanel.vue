<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { apiClient } from '@/services/api-client';
import type { AgentConfirmation } from '@/services/agent-session-api';
import type {
  SpeechAudioAsset,
  SpeechAudioOutput,
  SpeechGeneration,
  SpeechSegment,
} from '@/types/speech';

type Failure = Error & { code?: string; status?: number };

const props = defineProps<{
  sessionId: string;
  speechId: string;
  draftRevision: number;
  segments: SpeechSegment[];
  dirty: boolean;
  parentBusy?: boolean;
  generations?: SpeechGeneration[];
  audioAssets?: SpeechAudioAsset[];
  pendingConfirmations?: AgentConfirmation[];
}>();
const emit = defineEmits<{ 'confirmation-created': [generationId: string] }>();

const store = useAgentSessionStore();
const scope = ref<'whole_script' | 'segments'>('whole_script');
const selectedIds = ref<string[]>([]);
const busy = ref('');
const observing = ref('');
const adopting = ref('');
const error = ref('');
const status = ref('');
const feeAcknowledged = ref<Record<string, boolean>>({});
const unknown = ref<Record<string, boolean>>({});
const localGenerations = ref<Record<string, SpeechGeneration>>({});
const localConfirmations = ref<Record<string, AgentConfirmation>>({});
const previewBlobUrls = ref<Record<string, string>>({});
const previewMediaUrls = ref<Record<string, string>>({});
let activity = 0;
let activeSession = '';
let previewRequest = 0;

const requestId = (prefix: string) =>
  `${prefix}_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;

function object(value: unknown): Record<string, any> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, any>
    : {};
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : value == null ? '' : String(value);
}

function finite(value: unknown): number | undefined {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return undefined;
  const number = Number(value);
  return Number.isFinite(number) ? number : undefined;
}

function ensureResponse(response: any): Record<string, any> {
  if (response?.ok === false) {
    throw new Error(response?.error?.message || response?.result?.message || '配音操作未完成，请重试。');
  }
  return object(response?.result);
}

function normalizeOutput(raw: unknown, index: number): SpeechAudioOutput {
  const value = object(raw);
  return {
    index: finite(value.index) ?? index,
    segment_id: text(value.segment_id),
    order: finite(value.order) ?? index,
    name: text(value.name) || `配音 ${index + 1}`,
    media_kind: 'audio',
    mime_type: text(value.mime_type) || 'audio/mpeg',
    duration_seconds: finite(value.duration_seconds ?? value.duration) ?? 0,
    available: Boolean(value.available),
    media_url: text(value.media_url || value.url),
    asset_id: text(value.asset_id),
    imported: Boolean(value.imported),
  };
}

function normalizeGeneration(raw: unknown, fallback?: SpeechGeneration): SpeechGeneration | null {
  const value = object(raw);
  const id = text(value.generation_id || fallback?.generation_id);
  if (!id) return null;
  const estimate = object(value.estimate);
  const capabilityRequirements = Array.isArray(value.requirements)
    ? value.requirements.map((item: unknown) => {
      const requirement = object(item);
      return { code: text(requirement.code), message: text(requirement.message) };
    })
    : fallback?.requirements ?? [];
  const segments = Array.isArray(value.segments)
    ? value.segments.map((item: unknown) => {
      const segment = object(item);
      return {
        segment_id: text(segment.segment_id),
        order: finite(segment.order) ?? 0,
        text_digest: text(segment.text_digest),
        text: text(segment.text),
      };
    })
    : fallback?.segments ?? [];
  return {
    generation_id: id,
    session_id: text(value.session_id || fallback?.session_id || props.sessionId),
    speech_id: text(value.speech_id || fallback?.speech_id || props.speechId),
    draft_revision: finite(value.draft_revision ?? fallback?.draft_revision) ?? 0,
    segment_ids: Array.isArray(value.segment_ids)
      ? value.segment_ids.map(text)
      : fallback?.segment_ids ?? [],
    segments,
    stage: 'audio',
    kind: 'tts',
    artifact_role: 'voice_track',
    profile: text(value.profile || fallback?.profile),
    provider: text(value.provider || fallback?.provider),
    model: text(value.model || fallback?.model),
    voice: text(value.voice || fallback?.voice),
    provider_signature: text(value.provider_signature || fallback?.provider_signature),
    estimate: value.estimate === undefined ? fallback?.estimate ?? null : {
      amount: finite(estimate.amount) ?? null,
      currency: text(estimate.currency) || null,
      source: text(estimate.source || 'unavailable'),
      status: text(estimate.status || 'unavailable'),
    },
    requirements: capabilityRequirements,
    status: (text(value.status) || fallback?.status || 'draft') as SpeechGeneration['status'],
    request_state: text(value.request_state || fallback?.request_state || 'not_submitted'),
    job_id: text(value.job_id || fallback?.job_id),
    outputs: Array.isArray(value.outputs)
      ? value.outputs.map(normalizeOutput)
      : fallback?.outputs ?? [],
    draft_digest: text(value.draft_digest || fallback?.draft_digest),
    client_request_id: text(value.client_request_id || fallback?.client_request_id),
    fee_confirmed: typeof value.fee_confirmed === 'boolean' ? value.fee_confirmed : fallback?.fee_confirmed,
    output_asset_id: text(value.output_asset_id || fallback?.output_asset_id) || undefined,
    binding: object(value.binding).asset_id
      ? object(value.binding) as unknown as SpeechGeneration['binding']
      : fallback?.binding,
    error: text(value.error || fallback?.error) || undefined,
    created_at: text(value.created_at || fallback?.created_at) || undefined,
    updated_at: text(value.updated_at || fallback?.updated_at) || undefined,
  };
}

function generationFromResponse(result: Record<string, any>): SpeechGeneration | null {
  return normalizeGeneration(result.generation_draft ?? result.generation ?? result);
}

function assertOwnership(generation: SpeechGeneration, sid: string, speechId: string) {
  if (generation.session_id !== sid || generation.speech_id !== speechId) {
    throw new Error('配音目标与当前文稿不一致，已保留当前输入。');
  }
}

const allSegmentIds = computed(() => props.segments.map(item => item.segment_id));
const mergedGenerations = computed(() => {
  const values = new Map<string, SpeechGeneration>();
  for (const raw of props.generations ?? []) {
    const generation = normalizeGeneration(raw);
    if (generation) values.set(generation.generation_id, generation);
  }
  for (const [id, raw] of Object.entries(localGenerations.value)) {
    const local = normalizeGeneration(raw);
    if (!local) continue;
    const server = values.get(id);
    if (!server || preferLocalGeneration(local, server)) values.set(id, local);
  }
  return [...values.values()]
    .filter(item => item.session_id === props.sessionId && item.speech_id === props.speechId)
    .sort((left, right) => text(right.updated_at || right.created_at)
      .localeCompare(text(left.updated_at || left.created_at)));
});

function preferLocalGeneration(local: SpeechGeneration, server: SpeechGeneration): boolean {
  if (local.status === 'adopted' && server.status !== 'adopted') return true;
  if (server.status === 'adopted' && local.status !== 'adopted') return false;
  const terminal = new Set<SpeechGeneration['status']>([
    'done', 'succeeded', 'error', 'failed', 'cancelled', 'interrupted', 'rejected', 'adopted', 'unknown',
  ]);
  if (local.status === 'draft' && server.status !== 'draft') return false;
  if (terminal.has(server.status) && !terminal.has(local.status)) return false;
  if (terminal.has(local.status) && !terminal.has(server.status)) return true;
  return false;
}

const activeSubmission = computed(() => mergedGenerations.value.find(generation =>
  ['submitting', 'unknown', 'queued', 'running'].includes(generation.status)
  || (!['not_submitted'].includes(generation.request_state) && !isTerminalStatus(generation.status))));

function selectedSegmentIds(): string[] {
  return scope.value === 'whole_script' ? allSegmentIds.value : selectedIds.value;
}

function toggleSegment(id: string, checked: boolean) {
  const values = new Set(selectedIds.value);
  if (checked) values.add(id);
  else values.delete(id);
  selectedIds.value = props.segments.map(item => item.segment_id).filter(item => values.has(item));
}

function stateLabel(generation: SpeechGeneration): string {
  const labels: Record<string, string> = {
    draft: '待确认',
    submitting: '提交中',
    unknown: '提交结果待核对',
    queued: '排队中',
    running: '配音中',
    done: '配音已生成',
    succeeded: '配音已生成',
    error: '配音未完成',
    failed: '配音失败',
    cancelled: '配音已停止',
    interrupted: '配音已中断',
    rejected: '已取消提交',
    adopted: '已采纳音轨',
  };
  return labels[generation.status] || '状态待查询';
}

function isSuccessStatus(status: SpeechGeneration['status']): boolean {
  return status === 'done' || status === 'succeeded';
}

function isTerminalStatus(status: SpeechGeneration['status']): boolean {
  return isSuccessStatus(status)
    || ['error', 'failed', 'cancelled', 'interrupted', 'rejected', 'adopted'].includes(status);
}

function feeLabel(generation: SpeechGeneration): string {
  const amount = generation.estimate?.amount;
  if (typeof amount === 'number' && Number.isFinite(amount)) {
    return `${generation.estimate?.currency || ''}${amount} · 服务端参考`;
  }
  return '请到服务商页面核对实际费用';
}

function profileLabel(generation: SpeechGeneration): string {
  return [
    generation.profile || '已配置 TTS 档案',
    generation.provider,
    generation.model,
    generation.voice,
  ].filter(Boolean).join(' · ');
}

function segmentLabel(generation: SpeechGeneration): string {
  if (generation.segment_ids.length === props.segments.length) return `全部 ${generation.segment_ids.length} 段`;
  return `${generation.segment_ids.length} 段：${generation.segment_ids.join('、')}`;
}

function canPrepare(): boolean {
  return Boolean(props.sessionId && props.speechId && props.draftRevision && !props.dirty
    && !props.parentBusy && !busy.value && !activeSubmission.value
    && selectedSegmentIds().length > 0);
}

function confirmationFor(generation: SpeechGeneration): AgentConfirmation | null {
  const server = props.pendingConfirmations ?? [];
  const matching = server.find(confirmation => {
    if (confirmation.action !== 'speech_tts_generation' || confirmation.state !== 'pending') return false;
    const args = object(confirmation.args);
    const payload = object(confirmation.payload);
    return text(args.generation_id || payload.generation_id) === generation.generation_id;
  });
  if (matching || props.pendingConfirmations !== undefined) return matching ?? null;
  return localConfirmations.value[generation.generation_id] ?? null;
}

function canRequestConfirmation(generation: SpeechGeneration): boolean {
  return Boolean(!props.dirty && !props.parentBusy && !busy.value
    && generation.status === 'draft' && generation.draft_digest
    && generation.draft_revision === props.draftRevision
    && feeAcknowledged.value[generation.generation_id]
    && !confirmationFor(generation));
}

function assetFor(generation: SpeechGeneration, output: SpeechAudioOutput): SpeechAudioAsset | undefined {
  return (props.audioAssets ?? []).find(item => item.generation_id === generation.generation_id
    && item.segment_id === output.segment_id && item.order === output.order);
}

function canAdopt(generation: SpeechGeneration, output: SpeechAudioOutput): boolean {
  return Boolean(!props.dirty && !props.parentBusy && !busy.value
    && ['done', 'succeeded', 'adopted'].includes(generation.status)
    && output.available && !output.imported && !assetFor(generation, output)
    && output.segment_id && generation.draft_revision === props.draftRevision);
}

function rememberGeneration(generation: SpeechGeneration) {
  localGenerations.value = {
    ...localGenerations.value,
    [generation.generation_id]: generation,
  };
}

function markUnknown(generation: SpeechGeneration, cause: unknown): boolean {
  const failure = cause as Failure;
  const unknownFailure = [
    'E_SPEECH_SUBMIT_UNKNOWN',
    'E_SPEECH_UNKNOWN',
    'NETWORK_ERROR',
  ].includes(failure.code || '') || !failure.status || failure.status >= 500;
  if (!unknownFailure) return false;
  unknown.value = { ...unknown.value, [generation.generation_id]: true };
  rememberGeneration({ ...generation, status: 'unknown', request_state: 'unknown' });
  error.value = '配音提交结果待核对，请恢复原请求。';
  return true;
}

async function prepare() {
  if (!canPrepare()) return;
  const sid = props.sessionId;
  const speechId = props.speechId;
  const revision = props.draftRevision;
  const token = activity;
  busy.value = 'prepare';
  error.value = '';
  status.value = '';
  try {
    const ids = selectedSegmentIds();
    const result = ensureResponse(await store.callTool('prepare_speech_generation', {
      base_revision: revision,
      scope: scope.value,
      ...(scope.value === 'segments' ? { segment_ids: ids } : {}),
      client_request_id: requestId('speech-tts'),
    }));
    if (token !== activity || sid !== store.sessionId || speechId !== props.speechId
      || revision !== props.draftRevision) return;
    const missing = Array.isArray(result.requirements) ? result.requirements : [];
    if (!result.ready) {
      error.value = missing.map((item: any) => text(item.message)).filter(Boolean).join('；')
        || '请先配置可用的配音档案。';
      return;
    }
    const generation = generationFromResponse(result);
    if (!generation) throw new Error('配音准备结果不完整，请重试。');
    assertOwnership(generation, sid, speechId);
    rememberGeneration(generation);
    status.value = `配音参数已准备：${segmentLabel(generation)}。`;
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

async function requestSubmission(generation: SpeechGeneration) {
  if (!canRequestConfirmation(generation)) return;
  const sid = props.sessionId;
  const token = activity;
  busy.value = generation.generation_id;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('confirm_speech_generation', {
      generation_id: generation.generation_id,
      draft_digest: generation.draft_digest,
      cost_confirmed: true,
      client_request_id: requestId('speech-confirm'),
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const confirmation = object(result.confirmation);
    if (result.requires_confirmation) {
      const confirmationId = text(confirmation.confirmation_id);
      const digest = text(confirmation.digest);
      if (!confirmationId || !digest || confirmation.action !== 'speech_tts_generation') {
        throw new Error('配音费用确认单不完整，请重试。');
      }
      localConfirmations.value = {
        ...localConfirmations.value,
        [generation.generation_id]: {
          confirmation_id: confirmationId,
          action: 'speech_tts_generation',
          type: 'tts_generation',
          args: object(confirmation.args ?? confirmation.payload),
          digest,
          state: 'pending',
          expires_at: text(confirmation.expires_at) || undefined,
        },
      };
      status.value = '配音费用确认单已生成，请到对话核对并确认提交。';
    }
  } catch (cause) {
    if (token === activity && !markUnknown(generation, cause)) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

async function observeGeneration(generationId: string) {
  const generation = mergedGenerations.value.find(item => item.generation_id === generationId);
  if (!generation || observing.value || !props.sessionId) return;
  const sid = props.sessionId;
  const token = activity;
  observing.value = generationId;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('observe_speech_generation', { generation_id: generationId }));
    if (token !== activity || sid !== store.sessionId) return;
    const updated = normalizeGeneration(result.generation, generation);
    if (!updated) throw new Error('配音状态不完整，请稍后查询。');
    assertOwnership(updated, sid, props.speechId);
    rememberGeneration(updated);
    unknown.value = { ...unknown.value, [generationId]: updated.status === 'unknown' };
    status.value = `配音状态：${stateLabel(updated)}`;
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) observing.value = '';
  }
}

async function resumeGeneration(generation: SpeechGeneration) {
  if ((!unknown.value[generation.generation_id] && generation.status !== 'unknown')
    || !props.sessionId || busy.value) return;
  const sid = props.sessionId;
  const token = activity;
  busy.value = generation.generation_id;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('resume_speech_generation', {
      generation_id: generation.generation_id,
      client_request_id: generation.client_request_id,
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const updated = normalizeGeneration(result.generation ?? result, generation);
    if (updated) rememberGeneration(updated);
    unknown.value = { ...unknown.value, [generation.generation_id]: false };
    status.value = '原配音提交已恢复。';
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

function releasePreview(key: string) {
  const raw = previewMediaUrls.value[key];
  if (raw) apiClient.revokeBlobUrl(raw);
  const blobs = { ...previewBlobUrls.value };
  const sources = { ...previewMediaUrls.value };
  delete blobs[key];
  delete sources[key];
  previewBlobUrls.value = blobs;
  previewMediaUrls.value = sources;
}

function clearPreviews() {
  previewRequest += 1;
  for (const raw of Object.values(previewMediaUrls.value)) apiClient.revokeBlobUrl(raw);
  previewBlobUrls.value = {};
  previewMediaUrls.value = {};
}

async function showAudio(generation: SpeechGeneration, output: SpeechAudioOutput) {
  const key = `${generation.generation_id}:${output.index}`;
  const request = ++previewRequest;
  const sid = props.sessionId;
  const token = activity;
  releasePreview(key);
  error.value = '';
  try {
    if (!output.media_url) throw new Error('试听地址尚未返回，请稍后查询。');
    const url = await apiClient.getAuthenticatedBlobUrl(output.media_url, { strict: true });
    if (request !== previewRequest || token !== activity || sid !== store.sessionId
      || sid !== props.sessionId) {
      apiClient.revokeBlobUrl(output.media_url);
      return;
    }
    previewMediaUrls.value = { ...previewMediaUrls.value, [key]: output.media_url };
    previewBlobUrls.value = { ...previewBlobUrls.value, [key]: url };
  } catch {
    if (request === previewRequest && token === activity) error.value = '配音试听加载失败，请稍后重试。';
  }
}

async function adoptOutput(generation: SpeechGeneration, output: SpeechAudioOutput) {
  if (!canAdopt(generation, output)) return;
  const sid = props.sessionId;
  const token = activity;
  adopting.value = `${generation.generation_id}:${output.index}`;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('adopt_speech_generation', {
      generation_id: generation.generation_id,
      output_index: output.index,
      base_revision: props.draftRevision,
      segment_id: output.segment_id,
      client_request_id: requestId('speech-adopt'),
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const document = object(result.speech_draft);
    if (document.session_id !== sid) throw new Error('采纳结果与当前会话不一致，请重新核对。');
    const updated = normalizeGeneration(result.generation, generation);
    if (updated) rememberGeneration(updated);
    status.value = `第 ${output.order + 1} 段配音已采纳。`;
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) adopting.value = '';
  }
}

watch(() => [props.speechId, props.draftRevision, props.segments], () => {
  selectedIds.value = props.segments.map(item => item.segment_id);
}, { immediate: true, deep: true });

watch(() => [props.speechId, props.draftRevision], () => {
  activity += 1;
  busy.value = '';
  observing.value = '';
  adopting.value = '';
  error.value = '';
  status.value = '';
  feeAcknowledged.value = {};
  localConfirmations.value = {};
  unknown.value = {};
  clearPreviews();
}, { flush: 'sync' });

watch(() => store.sessionId, sid => {
  if (activeSession && activeSession !== sid) {
    activity += 1;
    busy.value = '';
    observing.value = '';
    adopting.value = '';
    error.value = '';
    status.value = '';
    localGenerations.value = {};
    localConfirmations.value = {};
    feeAcknowledged.value = {};
    unknown.value = {};
    clearPreviews();
  }
  activeSession = sid;
}, { immediate: true, flush: 'sync' });

onBeforeUnmount(clearPreviews);
</script>

<template>
  <section class="speech-generation" data-testid="speech-generation-panel">
    <header class="speech-generation-head">
      <div><h3>配音</h3><p>使用已配置的配音档案，按文稿或指定段落生成。</p></div>
      <span v-if="activeSubmission">正在处理一项配音提交</span>
    </header>
    <p v-if="dirty" class="speech-generation-notice" data-testid="speech-generation-dirty">先保存当前文稿，再准备或采纳配音。</p>
    <p v-if="error" class="speech-generation-error" role="alert" data-testid="speech-generation-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="speech-generation-status">{{ status }}</p>
    <div class="speech-scope">
      <label>生成范围
        <select v-model="scope" data-testid="speech-generation-scope" :disabled="Boolean(activeSubmission || busy || dirty)">
          <option value="whole_script">全部文稿</option>
          <option value="segments">指定段落</option>
        </select>
      </label>
      <div v-if="scope === 'segments'" class="speech-segment-picker" data-testid="speech-generation-segments">
        <label v-for="segment in segments" :key="segment.segment_id">
          <input type="checkbox" :checked="selectedIds.includes(segment.segment_id)"
            @change="toggleSegment(segment.segment_id, ($event.target as HTMLInputElement).checked)" />
          第 {{ segment.order + 1 }} 段 · {{ segment.text.slice(0, 28) }}{{ segment.text.length > 28 ? '…' : '' }}
        </label>
      </div>
      <button type="button" class="speech-generation-button primary" data-testid="speech-generation-prepare"
        :disabled="!canPrepare()" @click="prepare">
        {{ busy === 'prepare' ? '准备中…' : '准备配音' }}
      </button>
    </div>
    <div class="speech-generation-list">
      <article v-for="generation in mergedGenerations" :key="generation.generation_id" class="speech-generation-card"
        :data-testid="`speech-generation-draft-${generation.generation_id}`">
        <div class="speech-generation-summary">
          <span>{{ stateLabel(generation) }}</span>
          <span>{{ profileLabel(generation) }}</span>
          <span>{{ segmentLabel(generation) }}</span>
        </div>
        <small>文稿 v{{ generation.draft_revision }}</small>
        <p class="speech-generation-fee" :data-testid="`speech-generation-fee-${generation.generation_id}`">{{ feeLabel(generation) }}</p>
        <p v-if="typeof generation.estimate?.amount !== 'number'" class="speech-generation-caption">提交前请在服务商页面核对本次实际费用。</p>
        <div v-if="generation.status === 'draft'" class="speech-generation-submit">
          <label class="speech-generation-check"><input v-model="feeAcknowledged[generation.generation_id]" type="checkbox"
            :data-testid="`speech-generation-fee-check-${generation.generation_id}`" />已核对服务商实际费用</label>
          <button type="button" class="speech-generation-button primary" :disabled="!canRequestConfirmation(generation)"
            :data-testid="`speech-generation-confirm-${generation.generation_id}`" @click="requestSubmission(generation)">生成费用确认单</button>
        </div>
        <div v-if="confirmationFor(generation)" class="speech-generation-confirmation"
          :data-testid="`speech-generation-confirmation-${generation.generation_id}`">
          <strong>费用确认单已创建</strong>
          <p>{{ profileLabel(generation) }} · {{ segmentLabel(generation) }}</p>
          <p>费用请以服务商页面为准。</p>
          <button type="button" class="speech-generation-button" :data-testid="`speech-generation-focus-confirmation-${generation.generation_id}`"
            @click="emit('confirmation-created', generation.generation_id)">定位确认单</button>
        </div>
        <div v-if="unknown[generation.generation_id] || generation.status === 'unknown'" class="speech-generation-recovery">
          <p>结果待核对。查询或恢复均沿用原提交与费用确认记录。</p>
          <button type="button" class="speech-generation-button" :data-testid="`speech-generation-observe-unknown-${generation.generation_id}`"
            :disabled="observing === generation.generation_id" @click="observeGeneration(generation.generation_id)">查询原提交</button>
          <button type="button" class="speech-generation-button" :data-testid="`speech-generation-resume-${generation.generation_id}`"
            @click="resumeGeneration(generation)">恢复原提交</button>
        </div>
        <div v-if="generation.job_id || generation.status !== 'draft'" class="speech-generation-job">
          <span>任务 {{ generation.job_id || '正在恢复' }}</span>
          <button type="button" class="speech-generation-button" :data-testid="`speech-generation-observe-${generation.generation_id}`"
            :disabled="observing === generation.generation_id" @click="observeGeneration(generation.generation_id)">查询进度</button>
        </div>
        <p v-if="generation.error" class="speech-generation-error">{{ generation.error }}</p>
        <div v-if="generation.outputs.length" class="speech-audio-list">
          <article v-for="output in generation.outputs" :key="output.index" class="speech-audio-item">
            <div><strong>第 {{ output.order + 1 }} 段 · {{ output.name }}</strong><small>{{ output.duration_seconds.toFixed(2) }} 秒 · {{ output.mime_type }}</small></div>
            <div class="speech-generation-actions">
              <button type="button" class="speech-generation-button" :disabled="!output.available"
                :data-testid="`speech-generation-listen-${generation.generation_id}-${output.index}`" @click="showAudio(generation, output)">试听</button>
              <button type="button" class="speech-generation-button primary"
                :disabled="!canAdopt(generation, output)"
                :data-testid="`speech-generation-adopt-${generation.generation_id}-${output.index}`" @click="adoptOutput(generation, output)">
                {{ assetFor(generation, output) || output.imported ? '已采纳' : adopting === `${generation.generation_id}:${output.index}` ? '采纳中…' : '采纳' }}
              </button>
            </div>
            <audio v-if="previewBlobUrls[`${generation.generation_id}:${output.index}`]"
              :src="previewBlobUrls[`${generation.generation_id}:${output.index}`]" controls preload="metadata"></audio>
            <small v-if="assetFor(generation, output)" class="speech-audio-asset" :data-testid="`speech-generation-asset-${generation.generation_id}-${output.index}`">
              已采纳音轨 {{ assetFor(generation, output)?.asset_id }}
            </small>
          </article>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.speech-generation { display: flex; flex-direction: column; gap: 10px; min-width: 0; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
.speech-generation-head, .speech-generation-summary, .speech-generation-actions, .speech-generation-job { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.speech-generation-head { justify-content: space-between; }.speech-generation-head h3 { margin: 0; font-size: 14px; color: var(--text-title); }
.speech-generation-head p, .speech-generation-caption, .speech-generation-notice, .speech-generation-fee, .speech-generation-head > span { margin: 0; font-size: 12px; line-height: 1.6; color: var(--text-muted); }
.speech-generation-list, .speech-scope, .speech-audio-list, .speech-audio-item { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.speech-scope, .speech-generation-card, .speech-generation-confirmation, .speech-generation-recovery, .speech-audio-item { padding: 10px; border: 1px solid var(--border); border-radius: 6px; }
.speech-scope label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; }.speech-scope select { box-sizing: border-box; width: 100%; max-width: 240px; padding: 7px 8px; border: 1px solid var(--border); border-radius: 6px; color: var(--text-body); background: var(--surface-card); font: inherit; }
.speech-segment-picker { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }.speech-segment-picker label, .speech-generation-check { flex-direction: row; align-items: center; }.speech-segment-picker input, .speech-generation-check input { width: auto; }
.speech-generation-summary span { padding: 3px 7px; border-radius: 999px; background: var(--surface-muted, var(--surface-card)); font-size: 11px; }
.speech-generation-button { padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-card); color: var(--text-body); font: inherit; font-size: 12px; cursor: pointer; }.speech-generation-button.primary { border-color: var(--brand); color: var(--primary-text); }.speech-generation-button:disabled { opacity: .5; cursor: default; }
.speech-generation-submit { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }.speech-generation-submit label { display: flex; gap: 6px; font-size: 12px; }
.speech-generation-error { margin: 0; font-size: 12px; color: var(--danger, #b45050); overflow-wrap: anywhere; }.speech-generation-job { justify-content: space-between; font-size: 12px; }
.speech-audio-item > div:first-child { display: flex; flex-direction: column; gap: 2px; }.speech-audio-item small { font-size: 11px; color: var(--text-muted); }.speech-audio-item audio { width: 100%; }
@media (max-width: 680px) { .speech-segment-picker { grid-template-columns: minmax(0, 1fr); }.speech-generation-button { width: 100%; } }
</style>
