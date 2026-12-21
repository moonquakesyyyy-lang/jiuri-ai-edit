<script setup lang="ts">
import { computed, onBeforeUnmount, onDeactivated, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { apiClient } from '@/services/api-client';
import type { AgentConfirmation } from '@/services/agent-session-api';
import type {
  StoryDraftContent,
  StoryImageGenerationOptions,
  StoryMediaAsset,
  StoryGenerationOutput,
  StoryGenerationRequirement,
  StoryShotGeneration,
  StoryShotGenerationKind,
  StoryVideoGenerationOptions,
} from '@/types/story-draft';

type StoryShot = StoryDraftContent['shots'][number];
type Failure = Error & { code?: string; status?: number };
type LocalConfirmation = AgentConfirmation & { type?: 'image_generation' | 'video_generation' };
type PrepareSettings = StoryVideoGenerationOptions;
type ImagePrepareSettings = Pick<StoryImageGenerationOptions, 'size'>;
type GenerationCard = {
  shotId: string;
  shot: StoryShot | null;
  index: number;
  generations: StoryShotGeneration[];
  current: boolean;
};

const props = defineProps<{
  sessionId: string;
  storyId: string;
  storyRevision: number;
  shots: StoryShot[];
  dirty: boolean;
  parentBusy?: boolean;
  generations?: StoryShotGeneration[];
  pendingConfirmations?: AgentConfirmation[];
  currentBindings?: Record<string, { assetId: string; start: number | string; end: number | string }>;
}>();

const MAX_CACHED_PREVIEWS = 4;
const emit = defineEmits<{ 'confirmation-created': [generationId: string] }>();

const store = useAgentSessionStore();
const busy = ref('');
const observing = ref('');
const adopting = ref('');
const error = ref('');
const status = ref('');
const requirements = ref<Record<string, StoryGenerationRequirement[]>>({});
const localGenerations = ref<Record<string, StoryShotGeneration>>({});
const localConfirmations = ref<Record<string, LocalConfirmation>>({});
const feeAcknowledged = ref<Record<string, boolean>>({});
const prepareSettings = ref<Record<string, PrepareSettings>>({});
const imagePrepareSettings = ref<Record<string, ImagePrepareSettings>>({});
const unknown = ref<Record<string, boolean>>({});
const previewGeneration = ref<Record<string, string>>({});
const previewMediaUrls = ref<Record<string, string>>({});
const previewOrder = ref<string[]>([]);
const playingPreviews = ref<string[]>([]);
const previewElements = new Map<string, HTMLMediaElement>();
const previewLoading = ref(false);
const historyPages = ref<Record<string, number>>({});
const historyPageSize = 10;

function visibleHistory(card: GenerationCard) {
  const page = Math.min(historyPages.value[card.shotId] || 1, Math.max(1, Math.ceil(card.generations.length / historyPageSize)));
  return card.generations.slice((page - 1) * historyPageSize, page * historyPageSize);
}

function changeHistoryPage(card: GenerationCard, offset: number) {
  clearPreviews();
  historyPages.value = { ...historyPages.value, [card.shotId]: Math.max(1,
    Math.min(Math.ceil(card.generations.length / historyPageSize), (historyPages.value[card.shotId] || 1) + offset)) };
}
const storyMediaAssets = computed<StoryMediaAsset[]>(() => {
  if (store.snapshot?.session.session_id !== store.sessionId) return [];
  return store.snapshot.story_media_assets ?? [];
});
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

function array<T>(value: unknown): T[] {
  return Array.isArray(value) ? value as T[] : [];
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
    throw new Error(response?.error?.message || response?.result?.message || '镜头操作未完成，请重试。');
  }
  return object(response?.result);
}

function normalizeOutput(raw: unknown, fallbackIndex = 0): StoryGenerationOutput {
  const value = object(raw);
  const mimeType = text(value.mime_type);
  const mediaKind = text(value.media_kind) || (mimeType.startsWith('image/') ? 'image' : 'video');
  return {
    index: finite(value.index) ?? fallbackIndex,
    name: text(value.name) || `${mediaKind === 'image' ? '关键帧' : '镜头视频'} ${fallbackIndex + 1}`,
    media_kind: mediaKind,
    available: Boolean(value.available),
    duration: finite(value.duration ?? value.duration_seconds),
    media_url: text(value.media_url || value.preview_url || value.url),
    asset_id: text(value.asset_id) || undefined,
    mime_type: mimeType || undefined,
    width: finite(value.width),
    height: finite(value.height),
    imported: typeof value.imported === 'boolean' ? value.imported : undefined,
  };
}

function normalizeGeneration(raw: unknown, fallback?: StoryShotGeneration): StoryShotGeneration | null {
  const value = object(raw);
  const id = text(value.generation_id || value.id || fallback?.generation_id);
  if (!id) return null;
  const kindValue = text(value.kind || fallback?.kind);
  const kind: StoryShotGenerationKind = ['image', 'i2v'].includes(kindValue) ? kindValue as StoryShotGenerationKind : 't2v';
  const options = object(value.options);
  const fallbackOptions = object(fallback?.options);
  const estimate = object(value.estimate);
  const outputs = array<unknown>(value.outputs).map((item, index) => normalizeOutput(item, index));
  const references = array<unknown>(value.reference_assets ?? fallback?.reference_assets)
    .map(item => object(item))
    .filter(item => text(item.asset_id))
    .map(item => ({
      asset_id: text(item.asset_id),
      asset_role: text(item.asset_role) || 'keyframe',
      source_generation_id: text(item.source_generation_id) || undefined,
      fingerprint: text(item.fingerprint) || undefined,
      width: finite(item.width),
      height: finite(item.height),
    }));
  const capability = object(value.capability);
  const shared = {
    generation_id: id,
    session_id: text(value.session_id || fallback?.session_id || props.sessionId),
    story_id: text(value.story_id || fallback?.story_id || props.storyId),
    story_revision: finite(value.story_revision ?? fallback?.story_revision) ?? 0,
    shot_id: text(value.shot_id || fallback?.shot_id),
    shot_digest: text(value.shot_digest || fallback?.shot_digest),
    draft_digest: text(value.draft_digest || fallback?.draft_digest),
    provider: text(value.provider || fallback?.provider),
    model: text(value.model || fallback?.model),
    provider_signature: text(value.provider_signature || fallback?.provider_signature),
    prompt: text(value.prompt || fallback?.prompt),
    reference_assets: references,
    capability: Object.keys(capability).length ? {
      ready: typeof capability.ready === 'boolean' ? capability.ready : undefined,
      protocol: text(capability.protocol) || undefined,
      sizes: array<string>(capability.sizes).filter(item => typeof item === 'string'),
      idempotent_submission: typeof capability.idempotent_submission === 'boolean'
        ? capability.idempotent_submission : undefined,
    } : fallback?.capability,
    estimate: value.estimate === undefined ? fallback?.estimate ?? null : {
      amount: finite(estimate.amount) ?? null,
      currency: text(estimate.currency) || null,
      source: text(estimate.source || 'unavailable'),
      status: text(estimate.status || 'unavailable'),
    },
    fee_confirmation: object(value.fee_confirmation).required === undefined
      ? fallback?.fee_confirmation
      : {
        required: Boolean(value.fee_confirmation?.required),
        reason: text(value.fee_confirmation?.reason),
        message: text(value.fee_confirmation?.message) || undefined,
        enforcement: text(value.fee_confirmation?.enforcement) || undefined,
      },
    status: (text(value.status) || fallback?.status || 'draft') as StoryShotGeneration['status'],
    request_state: text(value.request_state || fallback?.request_state || 'not_submitted'),
    job_id: text(value.job_id || fallback?.job_id),
    client_request_id: text(value.client_request_id || fallback?.client_request_id),
    fee_confirmed: typeof value.fee_confirmed === 'boolean' ? value.fee_confirmed : fallback?.fee_confirmed,
    outputs,
    output_asset_id: text(value.output_asset_id || fallback?.output_asset_id) || undefined,
    binding: Object.keys(object(value.binding)).length
      ? object(value.binding) as StoryShotGeneration['binding']
      : fallback?.binding,
    error: text(value.error || fallback?.error) || undefined,
    created_at: text(value.created_at || fallback?.created_at) || undefined,
    updated_at: text(value.updated_at || fallback?.updated_at) || undefined,
  };
  if (kind === 'image') {
    return {
      ...shared,
      kind,
      stage: 'keyframe',
      artifact_role: 'keyframe',
      options: {
        size: text(options.size || fallbackOptions.size) || '1024x1536',
        count: 1,
      },
      binding: shared.binding && 'asset_role' in shared.binding
        && shared.binding.asset_role === 'keyframe' ? shared.binding : undefined,
    };
  }
  return {
    ...shared,
    kind,
    stage: 'video',
    artifact_role: 'shot_video',
    options: {
      duration: finite(options.duration ?? fallbackOptions.duration) ?? 0,
      aspect: text(options.aspect || fallbackOptions.aspect),
      resolution: text(options.resolution || fallbackOptions.resolution),
    },
    binding: shared.binding && 'source_start_seconds' in shared.binding
      ? shared.binding : undefined,
  };
}

function generationFromResponse(result: Record<string, any>): StoryShotGeneration | null {
  return normalizeGeneration(result.generation_draft ?? result.generation ?? result);
}

function assertOwnership(generation: StoryShotGeneration, sid: string, storyId: string, shotId: string) {
  if (generation.session_id !== sid || generation.story_id !== storyId || generation.shot_id !== shotId) {
    throw new Error('生成目标与当前草稿不一致，已保留当前输入。');
  }
}

const currentShots = computed(() => new Map(props.shots.map((shot, index) => [shot.shot_id, { shot, index }])));
const mergedGenerations = computed(() => {
  const values = new Map<string, StoryShotGeneration>();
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
    .filter(generation => generation.session_id === props.sessionId && generation.story_id === props.storyId)
    .sort((left, right) => text(right.updated_at || right.created_at).localeCompare(text(left.updated_at || left.created_at)));
});

function preferLocalGeneration(local: StoryShotGeneration, server: StoryShotGeneration): boolean {
  if (local.status === 'adopted' && server.status !== 'adopted') return true;
  if (server.status === 'adopted' && local.status !== 'adopted') return false;
  const terminal = new Set<StoryShotGeneration['status']>([
    'done', 'succeeded', 'error', 'failed', 'cancelled', 'interrupted', 'rejected', 'adopted', 'unknown',
  ]);
  if (local.status === 'draft' && server.status !== 'draft') return false;
  if (terminal.has(server.status) && !terminal.has(local.status)) return false;
  if (terminal.has(local.status) && !terminal.has(server.status)) return true;
  return false;
}

const generationCards = computed(() => {
  const knownShotIds = new Set(props.shots.map(shot => shot.shot_id));
  const groups = new Map<string, StoryShotGeneration[]>();
  for (const generation of mergedGenerations.value) {
    const group = groups.get(generation.shot_id) ?? [];
    group.push(generation);
    groups.set(generation.shot_id, group);
  }
  const cards: GenerationCard[] = props.shots.map((shot, index) => ({
    shotId: shot.shot_id,
    shot,
    index,
    generations: groups.get(shot.shot_id) ?? [],
    current: true,
  }));
  for (const [shotId, generations] of groups) {
    if (knownShotIds.has(shotId)) continue;
    cards.push({ shotId, shot: null, index: cards.length, generations, current: false });
  }
  return cards;
});

const activeSubmission = computed(() => mergedGenerations.value.find(generation =>
  ['submitting', 'unknown', 'queued', 'running'].includes(generation.status)
  || (!['not_submitted'].includes(generation.request_state) && !isTerminalStatus(generation.status))));

function requirementsFor(shotId: string) {
  return requirements.value[shotId] ?? [];
}

function settingsFor(shotId: string): PrepareSettings {
  const existing = prepareSettings.value[shotId];
  if (existing) return existing;
  const current = currentShots.value.get(shotId);
  return {
    duration: Math.max(1, Math.ceil(current?.shot.duration_seconds ?? 1)),
    aspect: '9:16',
    resolution: '720p',
  };
}

function imageSettingsFor(shotId: string): ImagePrepareSettings {
  return imagePrepareSettings.value[shotId] ?? { size: '1024x1536' };
}

function updateImageSetting(shotId: string, size: string) {
  imagePrepareSettings.value = {
    ...imagePrepareSettings.value,
    [shotId]: { size },
  };
}

function updateSetting(shotId: string, key: keyof PrepareSettings, value: string | number) {
  prepareSettings.value = {
    ...prepareSettings.value,
    [shotId]: { ...settingsFor(shotId), [key]: value },
  };
}

function stateLabel(generation: StoryShotGeneration): string {
  if (generation.kind !== 'image' && isCurrentOutput(generation)) return '当前采用版本';
  const image = generation.kind === 'image';
  const labels: Record<string, string> = {
    draft: '待确认',
    submitting: '提交中',
    unknown: '提交结果待核对',
    queued: '排队中',
    running: '生成中',
    done: image ? '关键帧已生成' : '视频已生成',
    succeeded: image ? '关键帧已生成' : '视频已生成',
    error: '生成未完成',
    failed: '生成失败',
    cancelled: '生成已停止',
    interrupted: '生成已中断',
    rejected: '已取消提交',
    adopted: image ? '关键帧已关联到分镜' : '历史已采纳',
  };
  return labels[generation.status] || '状态待查询';
}

function isSuccessStatus(status: StoryShotGeneration['status']): boolean {
  return status === 'done' || status === 'succeeded' || status === 'adopted';
}

function isTerminalStatus(status: StoryShotGeneration['status']): boolean {
  return isSuccessStatus(status) || ['error', 'failed', 'cancelled', 'interrupted', 'rejected', 'adopted'].includes(status);
}

function modelLabel(generation: StoryShotGeneration): string {
  if (generation.provider && generation.model) return `${generation.provider} · ${generation.model}`;
  return generation.model || generation.provider || '使用已配置模型';
}

function optionLabel(generation: StoryShotGeneration): string {
  if (generation.kind === 'image') {
    return `${generation.options.size} · ${generation.options.count} 张`;
  }
  return [
    generation.options.duration ? `${generation.options.duration} 秒` : '',
    generation.options.aspect,
    generation.options.resolution,
  ].filter(Boolean).join(' · ');
}

function generationKindLabel(generation: StoryShotGeneration): string {
  if (generation.kind === 'image') return '关键帧图片';
  return generation.kind === 'i2v' ? '图生视频' : '文生视频';
}

function hasGenerationKind(card: GenerationCard, kind: StoryShotGenerationKind): boolean {
  return card.generations.some(generation => generation.kind === kind);
}

function outputMetaLabel(output: StoryGenerationOutput): string {
  if (output.media_kind === 'image') {
    return [
      output.width && output.height ? `${output.width}×${output.height}` : '',
      output.mime_type,
      output.imported ? '已关联到分镜' : output.available ? '可预览' : '生成中',
    ].filter(Boolean).join(' · ');
  }
  return [output.duration ? `${output.duration} 秒` : '', output.available ? '可预览' : '生成中']
    .filter(Boolean).join(' · ');
}

function feeLabel(generation: StoryShotGeneration): string {
  const amount = generation.estimate?.amount;
  const currency = generation.estimate?.currency;
  if (typeof amount === 'number' && Number.isFinite(amount)) {
    return `${currency || ''}${amount} · ${generation.estimate?.source === 'unavailable' ? '服务端参考' : (generation.estimate?.source || '服务端估价')}`;
  }
  return '请到服务商页面核对实际费用';
}

function confirmationFor(generation: StoryShotGeneration): AgentConfirmation | null {
  const server = props.pendingConfirmations ?? [];
  const matching = server.find(confirmation => {
    if (confirmation.action !== 'story_shot_generation' || confirmation.state !== 'pending') return false;
    const args = object(confirmation.args);
    const payload = object(args.payload);
    return text(args.generation_id || payload.generation_id) === generation.generation_id;
  });
  if (matching || props.pendingConfirmations !== undefined) return matching ?? null;
  return localConfirmations.value[generation.generation_id] ?? null;
}

function confirmationSummary(confirmation: AgentConfirmation): string {
  const payload = object(confirmation.args);
  const options = object(payload.options);
  if (payload.kind === 'image') {
    return [
      text(payload.model) || '已配置模型',
      text(options.size) || '关键帧尺寸',
      '1 张关键帧',
    ].filter(Boolean).join(' · ');
  }
  return [
    text(payload.model) || '已配置模型',
    options.duration ? `${options.duration} 秒` : '',
    text(options.aspect),
    text(options.resolution),
  ].filter(Boolean).join(' · ');
}

function feeIsUnknown(generation: StoryShotGeneration): boolean {
  return typeof generation.estimate?.amount !== 'number';
}

function generationAssetId(generation: StoryShotGeneration): string {
  if (generation.kind === 'image') {
    return text(generation.output_asset_id
      || (generation.binding?.asset_role === 'keyframe' ? generation.binding.asset_id : '')
      || generation.outputs.find(output => output.asset_id)?.asset_id);
  }
  return text(generation.output_asset_id || generation.binding?.asset_id
    || generation.outputs.find(output => output.asset_id)?.asset_id);
}

function isCurrentOutput(generation: StoryShotGeneration): boolean {
  if (generation.kind === 'image') return false;
  const assetId = generationAssetId(generation);
  return Boolean(assetId && props.currentBindings?.[generation.shot_id]?.assetId === assetId);
}

function adoptedKeyframeFor(card: GenerationCard) {
  if (!card.current || !card.shot) return null;
  const generation = card.generations.find(item =>
    item.kind === 'image'
    && item.status === 'adopted'
    && Boolean(generationAssetId(item)));
  if (!generation || generation.kind !== 'image') return null;
  const assetId = generationAssetId(generation);
  const media = storyMediaAssets.value.find(item => item.asset_id === assetId
    && item.source_generation_id === generation.generation_id
    && item.shot_id === card.shotId);
  return { generation, assetId, media };
}

function keyframeReferenceLabel(card: GenerationCard): string {
  const adopted = adoptedKeyframeFor(card);
  if (adopted) {
    const size = adopted.media?.width && adopted.media?.height
      ? `${adopted.media.width}×${adopted.media.height}`
      : '尺寸待核对';
    return `参考关键帧 ${adopted.assetId} · ${size}`;
  }
  const stale = card.generations.find(item => item.kind === 'image' && item.status === 'adopted');
  return stale ? `关键帧来自草稿 v${storyNumber(stale)}，请重新采纳当前目标。` : '先采纳关键帧，再用它生成视频。';
}

function canPrepare(card: GenerationCard, kind: StoryShotGenerationKind = 't2v'): boolean {
  return Boolean(card.shot && props.sessionId && props.storyId && props.storyRevision && !props.dirty
    && !props.parentBusy && !busy.value && !activeSubmission.value
    && (kind !== 'i2v' || adoptedKeyframeFor(card)));
}

function canRequestConfirmation(generation: StoryShotGeneration): boolean {
  return Boolean(props.sessionId && props.storyId && props.storyRevision && !props.dirty && !props.parentBusy
    && !busy.value && generation.status === 'draft' && generation.draft_digest
    && generation.story_id === props.storyId && storyNumber(generation) === props.storyRevision
    && feeAcknowledged.value[generation.generation_id] && !confirmationFor(generation));
}

function canAdopt(generation: StoryShotGeneration, output: StoryGenerationOutput): boolean {
  const adoptedBinding = isCurrentOutput(generation);
  return Boolean(!adoptedBinding && !props.dirty && !props.parentBusy && !busy.value && isSuccessStatus(generation.status)
    && output.available && output.index >= 0 && currentShots.value.has(generation.shot_id));
}

function storyNumber(generation: StoryShotGeneration): number {
  return finite(generation.story_revision) ?? 0;
}

function ownershipLabel(generation: StoryShotGeneration): string {
  const shot = currentShots.value.get(generation.shot_id);
  const shotLabel = shot ? `分镜 ${shot.index + 1}` : '已移除分镜';
  if (storyNumber(generation) && storyNumber(generation) !== props.storyRevision) {
    return `${shotLabel} · 生成自草稿 v${storyNumber(generation)} · 当前 v${props.storyRevision || '新'}`;
  }
  return `${shotLabel} · 草稿 v${storyNumber(generation) || props.storyRevision || '新'}`;
}

function rememberGeneration(generation: StoryShotGeneration) {
  localGenerations.value = {
    ...localGenerations.value,
    [generation.generation_id]: generation,
  };
}

function forgetConfirmation(generationId: string) {
  if (!localConfirmations.value[generationId]) return;
  const next = { ...localConfirmations.value };
  delete next[generationId];
  localConfirmations.value = next;
}

function markUnknown(generation: StoryShotGeneration, cause: unknown) {
  const failure = cause as Failure;
  const code = failure.code || '';
  const isUnknown = [
    'E_STORY_GENERATION_SUBMISSION_UNKNOWN',
    'E_STORY_GENERATION_SUBMIT_UNKNOWN',
    'E_STORY_GENERATION_UNKNOWN',
    'NETWORK_ERROR',
  ].includes(code) || !failure.status || failure.status === 0 || failure.status >= 500;
  if (!isUnknown) return false;
  unknown.value = { ...unknown.value, [generation.generation_id]: true };
  rememberGeneration({ ...generation, status: 'unknown', request_state: 'unknown' });
  error.value = '提交结果待核对，请恢复原提交。';
  return true;
}

async function prepareGeneration(card: GenerationCard, kind: StoryShotGenerationKind) {
  if (!canPrepare(card, kind) || !card.shot) return;
  const sid = props.sessionId;
  const storyId = props.storyId;
  const revision = props.storyRevision;
  const shot = card.shot;
  const token = activity;
  const busyKey = `${kind}:${shot.shot_id}`;
  busy.value = busyKey;
  error.value = '';
  status.value = '';
  requirements.value = { ...requirements.value, [shot.shot_id]: [] };
  try {
    let options: Record<string, unknown>;
    let referenceAssetIds: string[] = [];
    if (kind === 'image') {
      const imageOptions = imageSettingsFor(shot.shot_id);
      options = { size: imageOptions.size, count: 1 };
    } else {
      const videoOptions = settingsFor(shot.shot_id);
      options = {
        duration: videoOptions.duration,
        aspect: videoOptions.aspect,
        resolution: videoOptions.resolution,
      };
      if (kind === 'i2v') {
        const adopted = adoptedKeyframeFor(card);
        if (!adopted) throw new Error('请先采纳当前镜头关键帧。');
        referenceAssetIds = [adopted.assetId];
      }
    }
    const result = ensureResponse(await store.callTool('prepare_story_shot_generation', {
      base_story_revision: revision,
      shot_id: shot.shot_id,
      kind,
      reference_asset_ids: referenceAssetIds,
      options,
      client_request_id: requestId(kind === 'image' ? 'story-keyframe' : 'story-shot'),
    }));
    if (token !== activity || sid !== store.sessionId || storyId !== props.storyId || revision !== props.storyRevision) return;
    const missing = array<StoryGenerationRequirement>(result.requirements);
    requirements.value = { ...requirements.value, [shot.shot_id]: missing };
    if (!result.ready) {
      status.value = '请补齐镜头条件后再准备生成。';
      return;
    }
    const generation = generationFromResponse(result);
    if (!generation) throw new Error('镜头生成草稿不完整，请重新准备。');
    assertOwnership(generation, sid, storyId, shot.shot_id);
    if (generation.kind !== kind) throw new Error('生成类型与当前环节不一致，请重新准备。');
    rememberGeneration(generation);
    status.value = kind === 'image'
      ? `分镜 ${card.index + 1} 的关键帧参数已准备，请核对模型、尺寸与费用。`
      : `分镜 ${card.index + 1} 的视频参数已准备，请核对模型与费用。`;
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

function prepare(card: GenerationCard) {
  return prepareGeneration(card, 't2v');
}

function prepareImage(card: GenerationCard) {
  return prepareGeneration(card, 'image');
}

function prepareI2v(card: GenerationCard) {
  return prepareGeneration(card, 'i2v');
}

async function requestSubmission(generation: StoryShotGeneration) {
  if (!canRequestConfirmation(generation)) return;
  const sid = props.sessionId;
  const token = activity;
  const generationId = generation.generation_id;
  busy.value = generationId;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('confirm_story_shot_generation', {
      generation_id: generation.generation_id,
      draft_digest: generation.draft_digest,
      cost_confirmed: true,
      client_request_id: requestId('story-shot-confirm'),
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const confirmation = object(result.confirmation);
    if (result.requires_confirmation) {
      const confirmationId = text(confirmation.confirmation_id);
      const digest = text(confirmation.digest);
      if (!confirmationId || !digest || confirmation.action !== 'story_shot_generation') {
        throw new Error('费用确认单不完整，请重新准备。');
      }
      localConfirmations.value = {
        ...localConfirmations.value,
        [generationId]: {
          confirmation_id: confirmationId,
          action: 'story_shot_generation',
          args: object(confirmation.args ?? confirmation.payload),
          digest,
          state: 'pending',
          expires_at: text(confirmation.expires_at) || undefined,
        },
      };
      status.value = '费用确认单已生成，请到对话核对并确认提交。';
      return;
    }
    const updated = generationFromResponse(result);
    if (updated) rememberGeneration(updated);
    status.value = '生成提交状态已核对。';
  } catch (cause) {
    if (token === activity && !markUnknown(generation, cause)) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

function generationById(id: string): StoryShotGeneration | null {
  return mergedGenerations.value.find(generation => generation.generation_id === id) ?? null;
}

async function observeGeneration(id: string) {
  const generation = generationById(id);
  if (!generation || !props.sessionId || observing.value) return;
  const sid = props.sessionId;
  const token = activity;
  observing.value = id;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('observe_story_generation', { generation_id: id }));
    if (token !== activity || sid !== store.sessionId) return;
    const updated = normalizeGeneration(result.generation ?? result.generation_draft, generation)
      ?? normalizeGeneration(result, generation);
    if (!updated) throw new Error('镜头状态不完整，请稍后查询。');
    assertOwnership(updated, sid, props.storyId, updated.shot_id);
    rememberGeneration(updated);
    const wasUnknown = unknown.value[id];
    unknown.value = { ...unknown.value, [id]: updated.status === 'unknown' || updated.request_state === 'unknown' };
    status.value = wasUnknown && !unknown.value[id]
      ? '原提交已核对，任务状态已恢复。'
      : `镜头状态：${stateLabel(updated)}`;
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) observing.value = '';
  }
}

async function resumeSubmission(generation: StoryShotGeneration) {
  if ((!unknown.value[generation.generation_id] && generation.status !== 'unknown')
    || !props.sessionId || busy.value) return;
  const sid = props.sessionId;
  const token = activity;
  busy.value = generation.generation_id;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('resume_story_generation', {
      generation_id: generation.generation_id,
      client_request_id: generation.client_request_id || requestId('story-shot-resume'),
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const updated = normalizeGeneration(result.generation ?? result, generation);
    if (updated) rememberGeneration(updated);
    if (updated && updated.status !== 'unknown') unknown.value = { ...unknown.value, [generation.generation_id]: false };
    status.value = '原提交已恢复。';
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

function releasePreview(key: string) {
  const mediaUrl = previewMediaUrls.value[key];
  if (playingPreviews.value.includes(key)) return false;
  const element = previewElements.get(key);
  if (element) {
    element.pause();
    element.removeAttribute('src');
    element.load();
  }
  if (mediaUrl) apiClient.revokeBlobUrl(mediaUrl);
  const previews = { ...previewGeneration.value };
  const mediaUrls = { ...previewMediaUrls.value };
  delete previews[key];
  delete mediaUrls[key];
  previewGeneration.value = previews;
  previewMediaUrls.value = mediaUrls;
  previewOrder.value = previewOrder.value.filter(item => item !== key);
  playingPreviews.value = playingPreviews.value.filter(item => item !== key);
  return true;
}

function markPreviewPlaying(key: string, playing: boolean) {
  if (playing) {
    for (const activeKey of playingPreviews.value) {
      if (activeKey === key) continue;
      const element = previewElements.get(activeKey);
      element?.pause();
    }
    playingPreviews.value = [key];
  } else {
    playingPreviews.value = playingPreviews.value.filter(item => item !== key);
  }
}

function clearPreviews() {
  previewRequest += 1;
  for (const key of Object.keys(previewMediaUrls.value)) {
    const element = previewElements.get(key);
    if (element) {
      element.pause();
      element.removeAttribute('src');
      element.load();
    }
    playingPreviews.value = [];
    apiClient.revokeBlobUrl(previewMediaUrls.value[key]);
  }
  previewGeneration.value = {};
  previewMediaUrls.value = {};
  previewOrder.value = [];
  previewElements.clear();
}

async function showOutput(generation: StoryShotGeneration, output: StoryGenerationOutput) {
  const key = `${generation.generation_id}:${output.index}`;
  if (previewGeneration.value[key]) {
    previewOrder.value = [...previewOrder.value.filter(item => item !== key), key];
    return;
  }
  if (previewLoading.value) return;
  previewLoading.value = true;
  const sid = props.sessionId;
  const token = activity;
  const request = ++previewRequest;
  error.value = '';
  status.value = '';
  try {
    if (!output.media_url) throw new Error('播放地址尚未返回，请稍后查询。');
    if (previewOrder.value.length >= MAX_CACHED_PREVIEWS) {
      const evictable = previewOrder.value.find(item => !playingPreviews.value.includes(item));
      if (!evictable) throw new Error('请先暂停一个预览后继续查看。');
      releasePreview(evictable);
    }
    const previewUrl = await apiClient.getAuthenticatedBlobUrl(output.media_url, { strict: true });
    if (request !== previewRequest || token !== activity || sid !== store.sessionId || sid !== props.sessionId) {
      if (output.media_url) apiClient.revokeBlobUrl(output.media_url);
      return;
    }
    if (!previewUrl) throw new Error('播放器加载失败，请稍后重试。');
    previewMediaUrls.value = { ...previewMediaUrls.value, [key]: output.media_url };
    previewGeneration.value = { ...previewGeneration.value, [key]: previewUrl };
    previewOrder.value = [...previewOrder.value.filter(item => item !== key), key];
    while (previewOrder.value.length > MAX_CACHED_PREVIEWS) {
      const evictable = previewOrder.value.find(item => !playingPreviews.value.includes(item));
      if (!evictable) break;
      releasePreview(evictable);
    }
  } catch (cause) {
    if (request !== previewRequest || token !== activity || sid !== store.sessionId || sid !== props.sessionId) {
      if (output.media_url) apiClient.revokeBlobUrl(output.media_url);
      return;
    }
    error.value = '播放器加载失败，请稍后重试。';
  } finally {
    previewLoading.value = false;
  }
}

async function adoptOutput(generation: StoryShotGeneration, output: StoryGenerationOutput) {
  if (!canAdopt(generation, output)) return;
  const sid = props.sessionId;
  const token = activity;
  const generationId = generation.generation_id;
  adopting.value = `${generationId}:${output.index}`;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('adopt_story_generation', {
      generation_id: generation.generation_id,
      output_index: output.index,
      base_story_revision: props.storyRevision,
      shot_id: generation.shot_id,
      client_request_id: requestId('story-shot-adopt'),
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const document = object(result.story_draft);
    if (document.session_id !== sid) throw new Error('采纳结果与当前会话不一致，请重新核对。');
    const binding = object(result.binding);
    const asset = object(result.asset);
    const updated = normalizeGeneration(result.generation, generation);
    if (updated) {
      if (Object.keys(binding).length) updated.binding = binding as StoryShotGeneration['binding'];
      if (text(asset.asset_id)) updated.output_asset_id = text(asset.asset_id);
      rememberGeneration(updated);
    }
    status.value = generation.kind === 'image'
      ? `关键帧 ${text(binding.asset_id || asset.asset_id)} 已关联到分镜。`
      : binding.asset_id
        ? `已采纳到分镜，素材 ${text(binding.asset_id)} 已加入会话。`
        : '已采纳到分镜。';
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) adopting.value = '';
  }
}

watch(() => store.sessionId, sid => {
  if (activeSession && activeSession !== sid) {
    activity += 1;
    busy.value = '';
    observing.value = '';
    adopting.value = '';
    error.value = '';
    status.value = '';
    requirements.value = {};
    localGenerations.value = {};
    localConfirmations.value = {};
    feeAcknowledged.value = {};
    prepareSettings.value = {};
    imagePrepareSettings.value = {};
    unknown.value = {};
    clearPreviews();
  }
  activeSession = sid;
}, { immediate: true, flush: 'sync' });

watch(() => `${props.storyId}:${props.storyRevision}`, () => {
  activity += 1;
  busy.value = '';
  observing.value = '';
  adopting.value = '';
  error.value = '';
  status.value = '';
  requirements.value = {};
  localConfirmations.value = {};
  feeAcknowledged.value = {};
  prepareSettings.value = {};
  imagePrepareSettings.value = {};
  clearPreviews();
}, { flush: 'sync' });

watch(mergedGenerations, generations => {
  const valid = new Set(generations.map(generation => generation.generation_id));
  unknown.value = Object.fromEntries(Object.entries(unknown.value).filter(([id, value]) =>
    value && valid.has(id) && generations.find(generation => generation.generation_id === id)?.status === 'unknown'));
  const confirmations = { ...localConfirmations.value };
  for (const id of Object.keys(confirmations)) {
    const current = generations.find(generation => generation.generation_id === id);
    if (current && current.status !== 'draft') delete confirmations[id];
  }
  localConfirmations.value = confirmations;
}, { deep: true });

onBeforeUnmount(() => { activity += 1; clearPreviews(); });
onDeactivated(clearPreviews);
</script>

<template>
  <section class="shot-generation" data-testid="story-shot-generation-panel">
    <header class="generation-header">
      <div>
        <h3>生成镜头视频</h3>
        <p>先核对模型、参数和费用，再由你确认提交。</p>
      </div>
      <span>{{ shots.length }} 个分镜</span>
    </header>
    <p v-if="dirty" class="generation-notice" data-testid="story-generation-dirty">当前修改保存后可准备或采纳生成结果。</p>
    <p v-if="activeSubmission" class="generation-notice" data-testid="story-generation-active">
      分镜生成正在处理，完成或恢复后再准备新的提交。
    </p>
    <p v-if="error" class="generation-error" role="alert" data-testid="story-generation-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="story-generation-status">{{ status }}</p>
    <div class="generation-list">
      <article v-for="card in generationCards" :key="card.shotId" class="shot-card" :data-testid="`story-generation-shot-${card.shotId}`">
        <div class="shot-heading">
          <div>
            <strong v-if="card.current">分镜 {{ card.index + 1 }} · {{ card.shot?.duration_seconds }} 秒</strong>
            <strong v-else>已移除分镜的历史结果</strong>
            <small v-if="card.generations.length">已记录 {{ card.generations.length }} 个生成版本</small>
          </div>
        </div>
        <div v-if="card.shot" class="generation-actions generation-start-actions">
          <button type="button" class="generation-button" :data-testid="`story-generation-prepare-image-${card.shotId}`"
            :disabled="!canPrepare(card, 'image')" @click="prepareImage(card)">
            {{ busy === `image:${card.shotId}` ? '准备中…' : '生成关键帧' }}
          </button>
          <button type="button" class="generation-button" :data-testid="`story-generation-prepare-${card.shotId}`"
            aria-label="准备文生视频"
            :disabled="!canPrepare(card, 't2v')" @click="prepare(card)">
            {{ busy === `t2v:${card.shotId}` ? '准备中…' : hasGenerationKind(card, 't2v') ? '重新准备' : '准备生成' }}
          </button>
          <button type="button" class="generation-button primary" :data-testid="`story-generation-prepare-i2v-${card.shotId}`"
            :disabled="!canPrepare(card, 'i2v')" @click="prepareI2v(card)">
            {{ busy === `i2v:${card.shotId}` ? '准备中…' : '关键帧生成视频' }}
          </button>
        </div>
        <p v-if="card.shot" class="generation-caption" :data-testid="`story-generation-keyframe-ref-${card.shotId}`">
          {{ keyframeReferenceLabel(card) }}
        </p>
        <section v-if="card.shot" class="generation-lane-settings">
          <h4>关键帧</h4>
          <label>
            图片尺寸与比例
            <select :value="imageSettingsFor(card.shotId).size"
              :data-testid="`story-generation-image-size-${card.shotId}`"
              @change="updateImageSetting(card.shotId, ($event.target as HTMLSelectElement).value)">
              <option value="1024x1536">1024×1536 · 2:3 竖图</option>
              <option value="1536x1024">1536×1024 · 3:2 横图</option>
              <option value="1024x1024">1024×1024 · 1:1 方图</option>
            </select>
          </label>
        </section>
        <section v-if="card.shot" class="generation-lane-settings">
          <h4>镜头视频</h4>
          <div class="generation-settings">
            <label>
              生成时长（秒）
              <input :value="settingsFor(card.shotId).duration" type="number" min="1" max="30" step="1"
                :data-testid="`story-generation-duration-${card.shotId}`"
                @input="updateSetting(card.shotId, 'duration', Number(($event.target as HTMLInputElement).value))" />
            </label>
            <label>
              画幅
              <select :value="settingsFor(card.shotId).aspect" :data-testid="`story-generation-aspect-${card.shotId}`"
                @change="updateSetting(card.shotId, 'aspect', ($event.target as HTMLSelectElement).value)">
                <option value="9:16">9:16 竖屏</option>
                <option value="16:9">16:9 横屏</option>
                <option value="1:1">1:1 方形</option>
                <option value="4:3">4:3</option>
                <option value="3:4">3:4</option>
                <option value="21:9">21:9</option>
              </select>
            </label>
            <label>
              分辨率
              <input :value="settingsFor(card.shotId).resolution"
                :data-testid="`story-generation-resolution-${card.shotId}`" placeholder="例如 720p"
                @input="updateSetting(card.shotId, 'resolution', ($event.target as HTMLInputElement).value)" />
            </label>
          </div>
        </section>
        <ul v-if="card.shot && requirementsFor(card.shotId).length" class="generation-requirements" :data-testid="`story-generation-requirements-${card.shotId}`">
          <li v-for="item in requirementsFor(card.shotId)" :key="`${item.code}:${item.message}`">{{ item.message }}</li>
        </ul>
        <div v-if="card.generations.length > historyPageSize" class="generation-actions" :data-testid="`story-history-pages-${card.shotId}`">
          <button type="button" class="generation-button" :disabled="(historyPages[card.shotId] || 1) <= 1" @click="changeHistoryPage(card, -1)">上一页</button>
          <span>{{ historyPages[card.shotId] || 1 }} / {{ Math.ceil(card.generations.length / historyPageSize) }}</span>
          <button type="button" class="generation-button" :disabled="(historyPages[card.shotId] || 1) >= Math.ceil(card.generations.length / historyPageSize)" @click="changeHistoryPage(card, 1)">下一页</button>
        </div>
        <section v-for="generation in visibleHistory(card)" :key="generation.generation_id" class="generation-card"
          :data-testid="`story-generation-draft-${generation.generation_id}`">
          <div class="generation-summary">
            <span>{{ generationKindLabel(generation) }}</span>
            <span>{{ stateLabel(generation) }}</span>
            <span>{{ modelLabel(generation) }}</span>
            <span>{{ optionLabel(generation) }}</span>
          </div>
          <small>{{ ownershipLabel(generation) }}</small>
          <p v-if="generation.kind === 'i2v' && generation.reference_assets.length" class="generation-caption"
            :data-testid="`story-generation-reference-${generation.generation_id}`">
            参考关键帧 {{ generation.reference_assets[0].asset_id }}
          </p>
          <p v-if="generation.kind === 'image' && generation.status === 'adopted'"
            class="generation-caption" :data-testid="`story-generation-media-binding-${generation.generation_id}`">
            当前草稿关键帧 {{ generationAssetId(generation) || '资产待刷新' }} 已关联此分镜。
          </p>
          <p class="generation-fee" :data-testid="`story-generation-fee-${generation.generation_id}`">{{ feeLabel(generation) }}</p>
          <p v-if="feeIsUnknown(generation)" class="generation-caption">提交前请在服务商页面核对本次实际费用。</p>
          <div v-if="generation.status === 'draft'" class="generation-submit">
            <label class="generation-check">
              <input v-model="feeAcknowledged[generation.generation_id]" type="checkbox"
                :data-testid="`story-generation-fee-check-${generation.generation_id}`" />
              已核对服务商实际费用
            </label>
            <button type="button" class="generation-button primary"
              :data-testid="`story-generation-submit-${generation.generation_id}`"
              :disabled="!canRequestConfirmation(generation) || busy === generation.generation_id"
              @click="requestSubmission(generation)">
              生成费用确认单
            </button>
          </div>
          <div v-if="confirmationFor(generation)" class="generation-confirmation"
            :data-testid="`story-generation-confirmation-${generation.generation_id}`">
            <strong>费用确认单已创建</strong>
            <p>{{ confirmationSummary(confirmationFor(generation)!) }}</p>
            <p>费用请以服务商页面为准。</p>
            <div class="generation-actions">
              <button type="button" class="generation-button primary"
                :data-testid="`story-generation-focus-confirmation-${generation.generation_id}`"
                :disabled="dirty || parentBusy" @click="emit('confirmation-created', generation.generation_id)">
                定位确认单
              </button>
              <button type="button" class="generation-button" :disabled="Boolean(busy)"
                @click="forgetConfirmation(generation.generation_id)">
                稍后确认
              </button>
            </div>
          </div>
          <div v-if="unknown[generation.generation_id] || generation.status === 'unknown'" class="generation-recovery">
            <p>原提交结果待核对。查询或恢复均沿用原提交与费用确认记录。</p>
            <div class="generation-actions">
              <button type="button" class="generation-button"
                :disabled="observing === generation.generation_id"
                :data-testid="`story-generation-observe-unknown-${generation.generation_id}`"
                @click="observeGeneration(generation.generation_id)">
                {{ observing === generation.generation_id ? '查询中…' : '查询原提交' }}
              </button>
              <button type="button" class="generation-button" :disabled="Boolean(busy)"
                :data-testid="`story-generation-resume-${generation.generation_id}`"
                @click="resumeSubmission(generation)">
                恢复原提交
              </button>
            </div>
          </div>
          <div v-if="generation.job_id || generation.status !== 'draft'" class="generation-job">
            <span>任务 {{ generation.job_id || '正在恢复' }}</span>
            <button type="button" class="generation-button"
              :data-testid="`story-generation-observe-${generation.generation_id}`"
              :disabled="observing === generation.generation_id"
              @click="observeGeneration(generation.generation_id)">
              {{ observing === generation.generation_id ? '查询中…' : '查询进度' }}
            </button>
          </div>
          <p v-if="generation.error" class="generation-error">{{ generation.error }}</p>
          <p v-if="generation.kind === 'image' && isSuccessStatus(generation.status)
            && storyNumber(generation) !== storyRevision" class="generation-caption">
            关键帧来自草稿 v{{ storyNumber(generation) }}，请回对应修订核对后再采纳。
          </p>
          <div v-if="generation.outputs.length" class="generation-outputs">
            <article v-for="output in generation.outputs" :key="output.index" class="generation-output">
              <div>
                <strong>{{ output.name }}</strong>
                <small>{{ outputMetaLabel(output) }}</small>
              </div>
              <div class="generation-actions">
                <button type="button" class="generation-button" :disabled="!output.available || previewLoading"
                  :data-testid="`story-generation-view-${generation.generation_id}-${output.index}`"
                  @click="showOutput(generation, output)">
                  查看
                </button>
                <button type="button" class="generation-button primary"
                  :disabled="!canAdopt(generation, output) || adopting === `${generation.generation_id}:${output.index}`"
                  :data-testid="`story-generation-adopt-${generation.generation_id}-${output.index}`"
                  @click="adoptOutput(generation, output)">
                  {{ adopting === `${generation.generation_id}:${output.index}` ? '采纳中…' : generation.kind === 'image' ? '采纳为关键帧' : '采纳到分镜' }}
                </button>
              </div>
              <video v-if="output.media_kind !== 'image' && previewGeneration[`${generation.generation_id}:${output.index}`]"
                :ref="element => { const key = `${generation.generation_id}:${output.index}`; if (element) previewElements.set(key, element as HTMLMediaElement); else previewElements.delete(key); }"
                :src="previewGeneration[`${generation.generation_id}:${output.index}`]"
                controls playsinline preload="none" loading="lazy" data-generation-preview="true"
                :data-preview-key="`${generation.generation_id}:${output.index}`"
                @play="markPreviewPlaying(`${generation.generation_id}:${output.index}`, true)"
                @pause="markPreviewPlaying(`${generation.generation_id}:${output.index}`, false)"
                @ended="markPreviewPlaying(`${generation.generation_id}:${output.index}`, false)"></video>
              <img v-else-if="output.media_kind === 'image' && previewGeneration[`${generation.generation_id}:${output.index}`]"
                :src="previewGeneration[`${generation.generation_id}:${output.index}`]"
                :alt="output.name" loading="lazy" decoding="async" data-generation-preview="true" />
            </article>
          </div>
          <p v-if="!card.current && !dirty" class="generation-caption">此结果保留原镜头归属，恢复对应草稿后可继续采纳。</p>
        </section>
      </article>
      <p v-if="!generationCards.length" class="generation-caption">保存分镜后可准备镜头视频。</p>
    </div>
  </section>
</template>

<style scoped>
.shot-generation { display: flex; flex-direction: column; gap: 10px; min-width: 0; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
.generation-header, .shot-heading, .generation-summary, .generation-actions, .generation-job { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.generation-header, .shot-heading { justify-content: space-between; }
.generation-header h3 { margin: 0; font-size: 14px; color: var(--text-title); }
.generation-header p, .generation-caption, .generation-fee, .generation-notice, .generation-confirmation p, .generation-recovery p { margin: 0; font-size: 12px; line-height: 1.6; color: var(--text-muted); }
.generation-header > span, .shot-heading small { font-size: 12px; color: var(--text-muted); }
.generation-list, .shot-card, .generation-card, .generation-outputs, .generation-output { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.shot-card { padding-top: 10px; border-top: 1px solid var(--border); }
.shot-heading > div { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.shot-heading strong, .generation-confirmation strong, .generation-output strong { font-size: 13px; color: var(--text-title); }
.generation-card, .generation-confirmation, .generation-recovery, .generation-output, .generation-lane-settings { padding: 10px; border: 1px solid var(--border); border-radius: 6px; }
.generation-start-actions { align-items: center; }
.generation-lane-settings { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
.generation-lane-settings h4 { width: 100%; margin: 0; font-size: 12px; color: var(--text-title); }
.generation-summary span { padding: 3px 7px; border-radius: 999px; background: var(--surface-muted, var(--surface-card)); font-size: 11px; }
.generation-button { padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-card); color: var(--text-body); font: inherit; font-size: 12px; cursor: pointer; }
.generation-button.primary { border-color: var(--brand); color: var(--primary-text); }
.generation-button:disabled { opacity: .5; cursor: default; }
.generation-settings, .generation-submit { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
.generation-settings label, .generation-submit label { display: flex; flex-direction: column; gap: 5px; min-width: 0; font-size: 12px; }
.generation-settings input, .generation-settings select, .generation-submit input { box-sizing: border-box; width: 150px; max-width: 100%; padding: 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-card); color: var(--text-body); font: inherit; }
.generation-submit .generation-check { flex-direction: row; align-items: center; }
.generation-check input { width: auto; }
.generation-requirements { margin: 0; padding-left: 18px; font-size: 12px; color: var(--text-muted); }
.generation-notice { padding: 9px 10px; border: 1px solid var(--border); border-radius: 6px; }
.generation-error { margin: 0; font-size: 12px; color: var(--danger, #b45050); overflow-wrap: anywhere; }
.generation-job { justify-content: space-between; font-size: 12px; }
.generation-output { background: var(--surface-muted, transparent); }
.generation-output > div:first-child { display: flex; flex-direction: column; gap: 2px; }
.generation-output small { font-size: 11px; color: var(--text-muted); }
.generation-output video { width: 100%; max-height: 260px; border-radius: 6px; background: var(--surface-alt); }
.generation-output img { display: block; width: 100%; max-height: 420px; object-fit: contain; border-radius: 6px; background: var(--surface-muted, var(--surface-card)); }
@media (max-width: 680px) { .generation-settings, .generation-submit, .generation-actions, .generation-lane-settings { align-items: stretch; } .generation-settings input, .generation-settings select, .generation-lane-settings label, .generation-lane-settings select, .generation-submit input, .generation-button { width: 100%; } }
</style>
