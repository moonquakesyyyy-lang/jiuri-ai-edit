<script setup lang="ts">
/**
 * 透明 Agent（对话 + 右侧方案工作台）。
 *
 * 这一页存在的意义：让「一句话生成」变成「看得见依据、看得见改动、看得见执行」。
 * 因此：
 *  - 每条助手结论都由服务端工具结果拼出来，界面同时展示工具卡（真实入参/结果）；
 *  - 右侧方案的每个字段都能在渲染引擎里找到消费点，逐镜模式下不生效的开关会明确列出；
 *  - 「开始制作」必须点服务端签发的确认摘要，前端没有"直接开跑"的捷径。
 */
import { computed, defineAsyncComponent, nextTick, onActivated, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { AlertCircle, CheckCircle2, FolderOpen, HelpCircle, Loader2, Play, Plus, RefreshCw, Send, Settings2, Sparkles, XCircle } from 'lucide-vue-next';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useAppStore } from '@/stores/app-state';
import { useReplicateStore } from '@/stores/replicate-store';
import { useAnalysisStore } from '@/stores/analysis-store';
import { useVideoGenerationStore } from '@/stores/video-generation-store';
import { desktopBridge } from '@/services/desktop-bridge';
import { apiClient } from '@/services/api-client';
import type { AgentConfirmation } from '@/services/agent-session-api';
import { creationProjectApi, normalizeBrief } from '@/services/creation-project-api';
import type { ExecutionResult } from '@/stores/agent-session-store';
import VideoPreviewModal from '@/components/common/VideoPreviewModal.vue';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import CreationContextPanel from '@/components/agent/CreationContextPanel.vue';
import ProjectKnowledgePanel from '@/components/agent/ProjectKnowledgePanel.vue';
import SpecialistPanel from '@/components/agent/SpecialistPanel.vue';
import ProjectCreationPanel from '@/components/agent/ProjectCreationPanel.vue';
import StoryDraftWorkspace from '@/components/agent/StoryDraftWorkspace.vue';
import SubtitleWorkspace from '@/components/agent/SubtitleWorkspace.vue';
import SentenceEditWorkspace from '@/components/agent/SentenceEditWorkspace.vue';
import PrecutWorkspace from '@/components/agent/PrecutWorkspace.vue';
import SpeechDraftWorkspace from '@/components/agent/SpeechDraftWorkspace.vue';
import AgentActivityPanel from '@/components/agent/AgentActivityPanel.vue';
import AgentRunChanges from '@/components/agent/AgentRunChanges.vue';
import VideoInspectionCard from '@/components/agent/VideoInspectionCard.vue';

const props = withDefaults(defineProps<{ embedded?: boolean; active?: boolean }>(), {
  embedded: false, active: true,
});
const chatSurfaceActivated = ref(!props.embedded || props.active);
watch(() => props.active, (active) => {
  if (active) chatSurfaceActivated.value = true;
}, { immediate: true, flush: 'sync' });
const isChatSurface = computed(() => props.active && (appStore.currentView === 'agent-chat'
  || (props.embedded && appStore.currentView === 'creation-home')));

const store = useAgentSessionStore();
const replicateStore = useReplicateStore();
const ReferenceWorkspace = defineAsyncComponent(() => import('@/components/replicate/AgentReferenceWorkspace.vue'));
const referenceWorkspaceOpen = ref(useVideoGenerationStore().target?.returnView === 'agent-chat');
const AudioPostPanel = defineAsyncComponent(() => import('@/components/remix/AudioPostPanel.vue'));
const audioDraft = ref<{ taskId: string; initialPreset: 'original' | 'voice_clear' | 'voice_priority' } | null>(null);
const audioWorkspaceOpen = ref(false);
const audioBusy = ref(false);
const HypitWorkspace = defineAsyncComponent(() => import('@/views/HypitView.vue'));
const hypitTaskId = ref('');
const hypitWorkspaceOpen = ref(false);

function openHypitDraft(result: any) {
  const taskId = result?.hypit_draft?.task_id;
  if (typeof taskId !== 'string' || !taskId) return;
  hypitTaskId.value = taskId;
  hypitWorkspaceOpen.value = true;
  precutWorkspaceOpen.value = false;
  storyWorkspaceOpen.value = false;
  speechWorkspaceOpen.value = false;
  subtitleWorkspaceOpen.value = false;
  audioWorkspaceOpen.value = false;
  referenceWorkspaceOpen.value = false;
}

async function openAudio(taskId: string, preset?: string) {
  if (audioBusy.value || operationBusy.value) return;
  toolBusy.value = 'prepare_audio_post';
  actionError.value = '';
  try {
    const prepared = await store.callTool('prepare_audio_post', { task_id: taskId, preset: preset || 'voice_clear' });
    const draft = prepared?.result?.audio_draft;
    if (!prepared?.ok || !draft) {
      actionError.value = prepared?.result?.message || '音频面板准备失败，请重试';
      return;
    }
    audioDraft.value = { taskId: draft.task_id, initialPreset: draft.preset };
    audioWorkspaceOpen.value = true;
    precutWorkspaceOpen.value = false;
    storyWorkspaceOpen.value = false;
    speechWorkspaceOpen.value = false;
    subtitleWorkspaceOpen.value = false;
    referenceWorkspaceOpen.value = false;
    hypitWorkspaceOpen.value = false;
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

function openAudioDraft(result: any) {
  const draft = result?.audio_draft;
  if (draft?.task_id) void openAudio(draft.task_id, draft.preset);
}
const appStore = useAppStore();
const draft = ref('');
const creationHandoff = useCreationHandoffStore();
const storyWorkspaceOpen = ref(false);
const speechWorkspaceOpen = ref(false);
const subtitleWorkspaceOpen = ref(false);
const precutWorkspaceOpen = ref(false);
const sentenceWorkspaceOpen = ref(false);
watch([precutWorkspaceOpen, subtitleWorkspaceOpen, storyWorkspaceOpen, speechWorkspaceOpen,
  referenceWorkspaceOpen, audioWorkspaceOpen, hypitWorkspaceOpen], (values) => {
  if (values.some(Boolean)) sentenceWorkspaceOpen.value = false;
});

function openSentenceWorkspace() {
  precutWorkspaceOpen.value = false;
  subtitleWorkspaceOpen.value = false;
  storyWorkspaceOpen.value = false;
  speechWorkspaceOpen.value = false;
  referenceWorkspaceOpen.value = false;
  audioWorkspaceOpen.value = false;
  hypitWorkspaceOpen.value = false;
  sentenceWorkspaceOpen.value = true;
}
watch(() => [isChatSurface.value, creationHandoff.requestedWorkspace], () => {
  if (isChatSurface.value && creationHandoff.requestedWorkspace === 'precut') {
    precutWorkspaceOpen.value = true;
    subtitleWorkspaceOpen.value = false;
    storyWorkspaceOpen.value = false;
    speechWorkspaceOpen.value = false;
    referenceWorkspaceOpen.value = false;
    audioWorkspaceOpen.value = false;
    hypitWorkspaceOpen.value = false;
    creationHandoff.requestedWorkspace = null;
  }
  if (isChatSurface.value && creationHandoff.requestedWorkspace === 'subtitle') {
    precutWorkspaceOpen.value = false;
    subtitleWorkspaceOpen.value = true;
    storyWorkspaceOpen.value = false;
    speechWorkspaceOpen.value = false;
    referenceWorkspaceOpen.value = false;
    audioWorkspaceOpen.value = false;
    hypitWorkspaceOpen.value = false;
    creationHandoff.requestedWorkspace = null;
  }
  if (isChatSurface.value && creationHandoff.requestedWorkspace === 'story') {
    precutWorkspaceOpen.value = false;
    subtitleWorkspaceOpen.value = false;
    storyWorkspaceOpen.value = true;
    speechWorkspaceOpen.value = false;
    referenceWorkspaceOpen.value = false;
    audioWorkspaceOpen.value = false;
    hypitWorkspaceOpen.value = false;
    creationHandoff.requestedWorkspace = null;
  }
}, { immediate: true });
const draftSessionId = ref('');

function restoreSessionDraft() {
  const sid = store.sessionId;
  if (draftSessionId.value === sid) return;
  if (draftSessionId.value) creationHandoff.setAgentDraft(draftSessionId.value, draft.value);
  draftSessionId.value = sid;
  draft.value = sid ? creationHandoff.getAgentDraft(sid) : '';
}

watch(() => store.sessionId, restoreSessionDraft, { immediate: true, flush: 'sync' });
watch(draft, (text) => {
  if (draftSessionId.value) creationHandoff.setAgentDraft(draftSessionId.value, text);
}, { flush: 'sync' });

function receiveCreationPrompt(append = false) {
  if (!isChatSurface.value || !store.sessionId || !creationHandoff.pendingPrompt) return;
  restoreSessionDraft();
  if (draft.value.trim() && !append) return;
  const text = creationHandoff.pendingPrompt;
  const combined = append && draft.value.trim() ? `${draft.value}\n\n${text}` : text;
  if (!creationHandoff.setAgentDraft(store.sessionId, combined)) return;
  draft.value = combined;
  creationHandoff.consumePrompt();
}

watch(() => [creationHandoff.pendingPrompt, isChatSurface.value, store.sessionId], () => receiveCreationPrompt(), { immediate: true });
onActivated(() => {
  restoreSessionDraft();
  receiveCreationPrompt();
});
const materialRoot = computed({
  get: () => creationHandoff.materialRoot,
  set: (value: string) => creationHandoff.setCreationPreferences({ materialRoot: value }),
});
const aspectRatio = computed({ get: () => creationHandoff.aspectRatio, set: (value: '' | '9:16' | '16:9' | '1:1') => creationHandoff.setCreationPreferences({ aspectRatio: value }) });
const targetDuration = computed({ get: () => creationHandoff.targetDuration, set: (value: string) => creationHandoff.setCreationPreferences({ targetDuration: value }) });
const researchWeb = computed({ get: () => creationHandoff.researchWeb, set: (value: boolean) => creationHandoff.setCreationPreferences({ researchWeb: value }) });
const submitInFlight = ref(false);
watch(() => store.snapshot?.session.material_root, value => {
  if (!creationHandoff.materialRoot && store.snapshot?.session.session_id === store.sessionId && value) materialRoot.value = value;
}, { immediate: true });
const actionError = ref('');
const executionStatus = ref('');
const observedTaskId = ref('');
const retryStatus = ref(false);
const recoveredTaskStatus = ref(false);
const speechRenderRetryClientIds = new Map<string, string>();
const executionStatusText = computed(() => {
  if (!executionStatus.value) return '';
  const result = store.executionResults.find(item => item.task_id === observedTaskId.value);
  if (!result) return executionStatus.value;
  if (retryStatus.value) return retryTaskStatus({ task_id: result.task_id, state: result.state });
  return result.state === 'succeeded' ? '任务已完成。'
    : result.state === 'failed' ? '任务失败，原因见结果卡。'
    : result.state === 'cancelled' ? '任务已取消。' : executionStatus.value;
});
const booting = ref(false);
const recoveryFailed = ref(false);
const bootFailed = ref(false);
const confirmClearSession = ref(false);
const selectionCleared = ref(false);
const toolBusy = ref('');
const semanticFeeConfirmed = ref<Record<string, boolean>>({});
const operationBusy = computed(() => booting.value || Boolean(toolBusy.value) || store.pendingOps > 0 || store.sending);
const optionDraft = ref<Record<string, string>>({});
const shotEdits = ref<Record<number, { start: string; end: string; assetId: string }>>({});
const selectedShotIndex = ref<number | null>(null);
const planElement = ref<HTMLElement | null>(null);
const selectedShotScope = computed(() => `${store.sessionId}:${store.plan?.plan_id ?? ''}:${store.plan?.revision ?? ''}`);
watch(selectedShotScope, () => { selectedShotIndex.value = null; });

async function focusPlan() {
  sentenceWorkspaceOpen.value = false;
  precutWorkspaceOpen.value = false;
  subtitleWorkspaceOpen.value = false;
  storyWorkspaceOpen.value = false;
  speechWorkspaceOpen.value = false;
  referenceWorkspaceOpen.value = false;
  audioWorkspaceOpen.value = false;
  hypitWorkspaceOpen.value = false;
  await nextTick();
  planElement.value?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
}

async function focusConfirmations() {
  await focusPlan();
  await nextTick();
  const card = planElement.value?.querySelector<HTMLElement>('[data-testid="execution-confirmation"]');
  card?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  card?.querySelector<HTMLElement>('[data-testid="confirm-execution"]')?.focus({ preventScroll: true });
}

async function openReferencePanel() {
  const sid = store.sessionId;
  if (!sid) return;
  actionError.value = '';
  try {
    const view = await creationProjectApi.getCreation(sid);
    if (sid !== store.sessionId) return;
    const brief = normalizeBrief(view.brief);
    const referenceAssetId = brief?.content.reference_asset_id.trim() || '';
    if (brief?.content.workflow !== 'replicate' || !referenceAssetId) {
      actionError.value = '当前项目档案没有可打开的复刻参考片。';
      return;
    }
    const card = [...store.toolCards].reverse().find(item =>
      ['analyze_reference', 'observe_reference'].includes(item.tool)
      && item.status === 'ok'
      && String((item.result?.analysis as Record<string, unknown> | undefined)?.reference_asset_id || '') === referenceAssetId);
    if (!card) {
      actionError.value = '当前会话没有与项目档案匹配的最新参考片拆解，请先在对话中拆解参考片。';
      return;
    }
    await openReferenceAnalysis(card.result, true);
  } catch (error) {
    actionError.value = `打开项目参考片失败：${(error as Error).message}`;
  }
}

function openSpeechWorkspace() {
  precutWorkspaceOpen.value = false;
  subtitleWorkspaceOpen.value = false;
  storyWorkspaceOpen.value = false;
  referenceWorkspaceOpen.value = false;
  audioWorkspaceOpen.value = false;
  hypitWorkspaceOpen.value = false;
  speechWorkspaceOpen.value = true;
}

const materialInput = ref<HTMLInputElement | null>(null);
async function focusMaterials() {
  await nextTick();
  materialInput.value?.scrollIntoView?.({ block: 'nearest' });
  materialInput.value?.focus({ preventScroll: true });
}

async function focusStoryConfirmation(generationId: string) {
  await focusPlan();
  await nextTick();
  const confirmation = store.pendingConfirmations.find(item =>
    item.action === 'story_shot_generation'
    && String(item.args?.generation_id || '') === generationId);
  if (!confirmation) return;
  const cards = [...(planElement.value?.querySelectorAll<HTMLElement>('[data-testid="execution-confirmation"]') ?? [])];
  const card = cards.find(item => item.dataset.confirmationId === confirmation.confirmation_id);
  card?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  card?.querySelector<HTMLElement>('[data-testid="confirm-execution"]')?.focus({ preventScroll: true });
}

async function focusSpeechConfirmation(generationId: string) {
  await focusPlan();
  await nextTick();
  const confirmation = store.pendingConfirmations.find(item =>
    item.action === 'speech_tts_generation'
    && String(item.args?.generation_id || '') === generationId);
  if (!confirmation) return;
  const cards = [...(planElement.value?.querySelectorAll<HTMLElement>('[data-testid="execution-confirmation"]') ?? [])];
  const card = cards.find(item => item.dataset.confirmationId === confirmation.confirmation_id);
  card?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  card?.querySelector<HTMLElement>('[data-testid="confirm-execution"]')?.focus({ preventScroll: true });
}

async function focusSpeechRenderConfirmation(clientRequestId: string) {
  await focusPlan();
  await nextTick();
  const confirmation = store.pendingConfirmations.find(item =>
    item.action === 'speech_render'
    && String(item.args?.client_request_id || '') === clientRequestId);
  if (!confirmation) return;
  const cards = [...(planElement.value?.querySelectorAll<HTMLElement>('[data-testid="execution-confirmation"]') ?? [])];
  const card = cards.find(item => item.dataset.confirmationId === confirmation.confirmation_id);
  card?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  card?.querySelector<HTMLElement>('[data-testid="confirm-execution"]')?.focus({ preventScroll: true });
}

async function focusSemanticReviewConfirmation(reviewId: string) {
  await focusPlan();
  await nextTick();
  const confirmation = store.pendingConfirmations.find(item =>
    item.action === 'precut_semantic_analysis'
    && String(item.args?.review_id || '') === reviewId);
  if (!confirmation) return;
  const cards = [...(planElement.value?.querySelectorAll<HTMLElement>('[data-testid="execution-confirmation"]') ?? [])];
  const card = cards.find(item => item.dataset.confirmationId === confirmation.confirmation_id);
  card?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  card?.querySelector<HTMLElement>('[data-testid="confirm-execution"]')?.focus({ preventScroll: true });
}

function storyShotConfirmationTitle(confirmation: AgentConfirmation) {
  const args = confirmation.args || {};
  const document = store.snapshot?.story_draft;
  const shotIndex = document?.content?.shots?.findIndex(shot => shot.shot_id === args.shot_id) ?? -1;
  const shot = shotIndex >= 0 ? `分镜 ${shotIndex + 1}` : `镜头 ${String(args.shot_id || '待核对')}`;
  return `${shot} · 故事 v${String(args.story_revision || '待核对')}`;
}

function storyShotConfirmationSummary(confirmation: AgentConfirmation): string[] {
  const args = confirmation.args || {};
  const options = args.options && typeof args.options === 'object' ? args.options as Record<string, unknown> : {};
  const estimate = args.estimate && typeof args.estimate === 'object' ? args.estimate as Record<string, unknown> : {};
  const image = args.kind === 'image' || args.stage === 'keyframe';
  const model = [args.provider, args.model].filter(Boolean).join(' · ') || (image ? '已配置图像模型' : '已配置视频模型');
  const parameters = image ? `${String(options.size || '默认尺寸')} · 1 张` : [
    options.duration ? `${String(options.duration)} 秒` : '',
    options.aspect ? String(options.aspect) : '',
    options.resolution ? String(options.resolution) : '',
  ].filter(Boolean).join(' · ') || '使用服务端准备参数';
  const amount = typeof estimate.amount === 'number' && Number.isFinite(estimate.amount) ? estimate.amount : null;
  const fee = amount === null
    ? '费用：请到服务商页面核对实际费用'
    : `费用参考：${String(estimate.currency || '')}${amount} · ${String(estimate.source || '服务端估价')}`;
  return [
    ...(image ? ['内容：分镜关键帧'] : args.kind === 'i2v' ? ['内容：使用已采纳关键帧生成视频'] : []),
    `模型：${model}`,
    `参数：${parameters}`,
    fee,
    '已核对服务商实际费用，确认后开始生成。',
  ];
}

function speechConfirmationTitle(confirmation: AgentConfirmation) {
  const args = confirmation.args || {};
  return `口播文稿 v${String(args.draft_revision || '待核对')}`;
}

function speechConfirmationSummary(confirmation: AgentConfirmation): string[] {
  const args = confirmation.args || {};
  const ids = Array.isArray(args.segment_ids) ? args.segment_ids : [];
  const estimate = args.estimate && typeof args.estimate === 'object'
    ? args.estimate as Record<string, unknown> : {};
  const profile = [args.profile, args.provider, args.model, args.voice].filter(Boolean).join(' · ')
    || '已配置 TTS 档案';
  const amount = typeof estimate.amount === 'number' && Number.isFinite(estimate.amount)
    ? estimate.amount : null;
  return [
    `声线：${profile}`,
    `分段：${ids.length} 段`,
    amount === null ? '费用：请到服务商页面核对实际费用'
      : `费用参考：${String(estimate.currency || '')}${amount}`,
    '已核对服务商实际费用，确认后开始生成配音。',
  ];
}

function speechRenderConfirmationTitle(confirmation: AgentConfirmation): string {
  const sourceTaskId = String(confirmation.args?.source_task_id || '');
  return sourceTaskId
    ? `按原配置重试口播成片 · 原任务 ${sourceTaskId}`
    : `本地口播成片 · 文稿 v${String(confirmation.args?.base_revision || '待核对')}`;
}

function speechRenderConfirmationSummary(confirmation: AgentConfirmation): string[] {
  const args = confirmation.args || {};
  const summary = args.summary && typeof args.summary === 'object'
    ? args.summary as Record<string, unknown> : {};
  const audioIds = Array.isArray(args.audio_asset_ids) ? args.audio_asset_ids : [];
  const duration = (value: unknown) => typeof value === 'number' && Number.isFinite(value)
    ? `${value.toFixed(2)} 秒` : '待核对';
  return [
    ...(args.source_task_id ? [`原任务：${String(args.source_task_id)}`] : []),
    `视频：${String(summary.video_name || args.video_asset_id || '待核对')}`,
    `音轨：${String(summary.segment_count || audioIds.length || 0)} 段，配音 ${duration(summary.total_audio_duration)}，视频 ${duration(summary.video_duration)}`,
    `声音：${String(summary.voice_description || '原视频音轨替换为分段配音')}`,
    `字幕：${summary.burn_subtitles ? '粗分段字幕烧录到成片' : String(summary.subtitle_description || '保留成片画面，同时输出 SRT 字幕')}`,
    '费用：0 元 · 本机 FFmpeg 制作',
    '确认后开始本地制作。',
  ];
}

function semanticConfirmationEstimate(confirmation: AgentConfirmation): { cueCount: number; textChars: number; profile: string } {
  const args = confirmation.args || {};
  const estimate = args.estimate && typeof args.estimate === 'object'
    ? args.estimate as Record<string, unknown> : {};
  const provider = args.provider && typeof args.provider === 'object'
    ? args.provider as Record<string, unknown> : {};
  return { cueCount: Number(estimate.cue_count || 0), textChars: Number(estimate.text_chars || 0),
    profile: String(provider.profile || provider.model || '当前对话模型') };
}

async function selectContextShot(index: number) {
  if (!Number.isInteger(index) || index < 0 || index >= Math.min(store.plan?.shots.length ?? 0, 60)) return;
  selectedShotIndex.value = index;
  await focusPlan();
  await nextTick();
  const row = planElement.value?.querySelector<HTMLElement>(`[data-testid="agent-shot-${index}"]`);
  row?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  row?.focus({ preventScroll: true });
}

async function useContextShot(index: number) {
  if (!Number.isInteger(index) || index !== selectedShotIndex.value || index < 0
    || index >= Math.min(store.plan?.shots.length ?? 0, 60) || store.plan?.session_id !== store.sessionId) return;
  selectedShotIndex.value = index;
  const shot = store.plan!.shots[index];
  const request = `请修改当前方案 v${store.plan!.revision} 的第 ${index + 1} 镜（素材 ${shot.asset_name || shot.asset_id}，${shot.source_start_seconds}–${shot.source_end_seconds} 秒），我的要求是：`;
  draft.value = draft.value.trim() ? `${draft.value}\n\n${request}` : request;
  await nextTick();
}

async function focusContextTask(taskId: string) {
  observedTaskId.value = taskId;
  const result = Array.from(document.querySelectorAll<HTMLElement>('[data-testid="execution-result"]'))
    .find(element => element.dataset.taskId === taskId);
  if (result) {
    result.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
    result.focus({ preventScroll: true });
  } else {
    executionStatus.value = `当前会话任务 ${taskId}，可点击“查询制作进度”读取最新状态。`;
  }
}

const OPTION_FIELDS = [
  { key: 'golden_three_seconds', label: '黄金三秒', type: 'bool' },
  { key: 'shuffle_shots', label: '乱序重排', type: 'bool' },
  { key: 'micro_zoom', label: '轻微变焦', type: 'bool' },
  { key: 'width', label: '宽', type: 'number' },
  { key: 'height', label: '高', type: 'number' },
  { key: 'fps', label: '帧率', type: 'number' },
  { key: 'target_duration_seconds', label: '目标时长(秒)', type: 'number' },
  { key: 'output_count', label: '成片数量', type: 'number' },
] as const;

const plan = computed(() => store.plan);
const storyBinding = computed(() => plan.value?.source?.story_binding);
const storyPlanIsOlder = computed(() => Boolean(storyBinding.value && store.snapshot?.story_draft
  && storyBinding.value.story_id === store.snapshot.story_draft.story_id
  && storyBinding.value.story_revision !== store.snapshot.story_draft.revision));
const precutBinding = computed(() => plan.value?.source?.precut_binding as { document_id: string; revision: number } | undefined);
const outputDerivation = computed(() => plan.value?.source?.output_derivation as { parent_task_id: string; output_index: number } | undefined);
const precutPlanIsOlder = computed(() => Boolean(precutBinding.value && store.snapshot?.precut_draft
  && precutBinding.value.document_id === store.snapshot.precut_draft.document_id
  && precutBinding.value.revision !== store.snapshot.precut_draft.revision));
const shots = computed(() => (plan.value?.shots || []).slice(0, 60));
const manifestAssets = computed(() => store.manifest.assets || []);
const inspectionAssetId = ref('');
watch(() => store.sessionId, () => { inspectionAssetId.value = ''; });

async function inspectVideo() {
  if (operationBusy.value || store.running || !manifestAssets.value.some(asset => asset.asset_id === inspectionAssetId.value)) return;
  toolBusy.value = 'inspect_video';
  actionError.value = '';
  try { await store.callTool('inspect_video', { asset_id: inspectionAssetId.value, max_shots: 6 }); }
  catch (cause) { actionError.value = (cause as Error).message; }
  finally { toolBusy.value = ''; }
}
function researchSources(result: any): { title: string; url: string; snippet: string }[] {
  if (!Array.isArray(result?.sources)) return [];
  return result.sources.filter((source: any) => {
    try { return ['https:', 'http:'].includes(new URL(source.url).protocol); }
    catch { return false; }
  });
}

async function copySource(url: string) {
  try {
    if (window.jiuriDesktop?.copyText) await window.jiuriDesktop.copyText(url);
    else await navigator.clipboard.writeText(url);
    appStore.addToast({ type: 'success', title: '来源链接已复制' });
  } catch {
    actionError.value = `复制失败，请从来源链接复制地址：${url}`;
  }
}

async function openReferenceAnalysis(result: any, inline = false) {
  const meta = result?.analysis;
  if (!meta?.analysis_id || !meta?.reference_asset_id) return;
  actionError.value = '';
  try {
    const replicate = useReplicateStore();
    if (replicate.referenceAssetId && replicate.referenceAssetId !== meta.reference_asset_id) {
      actionError.value = '逐镜复刻中已有另一份参考片草稿，请先完成当前草稿再打开本次拆解。';
      return;
    }
    replicate.referenceAssetId = meta.reference_asset_id;
    replicate.subMode = 'quick';
    await replicate.restoreDraftAssets();
    await useAnalysisStore().selectAnalysis(meta.analysis_id);
    speechWorkspaceOpen.value = false;
    if (inline) {
      precutWorkspaceOpen.value = false;
      storyWorkspaceOpen.value = false;
      subtitleWorkspaceOpen.value = false;
      referenceWorkspaceOpen.value = true;
      audioWorkspaceOpen.value = false;
      hypitWorkspaceOpen.value = false;
    }
    else appStore.currentView = 'replicate';
  } catch (err) {
    actionError.value = `打开参考片拆解失败：${(err as Error).message}`;
  }
}

async function prepareReferenceGeneration(result: any) {
  const draft = result?.generation_draft;
  const video = useVideoGenerationStore();
  if (video.active && !video.job) await video.refresh();
  if (!draft || video.busy) {
    actionError.value = '请先完成或恢复当前视频任务，再准备下一镜。';
    return;
  }
  await openReferenceAnalysis(result, true);
  if (actionError.value) return;
  const analysis = useAnalysisStore();
  if (analysis.currentMeta?.analysis_id !== result.analysis.analysis_id || analysis.pollError) {
    actionError.value = analysis.pollError || '参考片分析读取失败，请重试。';
    return;
  }
  const replicate = useReplicateStore();
  const current = await analysis.loadAdoptPlan();
  const confirmedMapping = current?.shot_mapping?.find(shot => shot.shot_id === draft.shot_id);
  const mapping = replicate.shots.find(shot => shot.shot_id === draft.shot_id);
  if (!current?.ready || !confirmedMapping ||
      confirmedMapping.reference_start_seconds !== draft.reference_start_seconds ||
      confirmedMapping.reference_end_seconds !== draft.reference_end_seconds ||
      !mapping || mapping.reference_start_seconds !== draft.reference_start_seconds ||
      mapping.reference_end_seconds !== draft.reference_end_seconds ||
      !analysis.confirmedShotIds.has(draft.shot_id)) {
    actionError.value = '请先确认并采用当前镜头区间，再准备本镜生成。';
    return;
  }
  video.prepareShot(mapping, 'agent-chat');
  video.prompt = draft.prompt;
}

function startResearch() {
  draft.value = '上网调研图书短视频的开头和节奏，附来源，再结合当前素材提出剪辑方案';
}

function startReference() {
  draft.value = '列出当前素材，帮我选择参考片并做离线拆镜，完成后进入逐镜复刻';
}
const stateLabel = computed(() => {
  const state = store.session?.state || 'idle';
  if (state === 'running') return '正在处理这一轮…';
  if (state === 'interrupted') return '上一轮因服务重启中断（可以重新发起）';
  return '空闲';
});
const canRender = computed(() => Boolean(plan.value?.shots?.length));

function syncDraftFromPlan() {
  const options = plan.value?.options || {};
  const next: Record<string, string> = {};
  for (const field of OPTION_FIELDS) {
    next[field.key] = String(options[field.key] ?? '');
  }
  optionDraft.value = next;
}

function shotDraft(index: number) {
  const shot = (plan.value?.shots || [])[index];
  if (!shot) return { start: '', end: '', assetId: '' };
  return {
    start: String(shot.source_start_seconds),
    end: String(shot.source_end_seconds),
    assetId: shot.asset_id,
  };
}

let bootPromise: Promise<void> | null = null;
function boot(): Promise<void> {
  if (bootPromise) return bootPromise;
  bootPromise = runBoot().finally(() => { bootPromise = null; });
  return bootPromise;
}

async function runBoot() {
  booting.value = true;
  actionError.value = '';
  executionStatus.value = '';
  confirmClearSession.value = false;
  try {
    const currentWorkspace = (store.session?.workspace || store.workspace || 'agent') as 'agent' | 'mix' | 'replicate' | 'hypit';
    const ready = await store.ensureSession(currentWorkspace, materialRoot.value.trim());
    if (!ready && !store.sessionId && !store.error && store.invalidSelection === null) {
      await store.ensureSession(currentWorkspace, materialRoot.value.trim());
    }
    // refresh 将请求错误写入 store.error 而不是抛出；不能把 404 当作会话不存在。
    recoveryFailed.value = Boolean(store.sessionId && store.error);
    if (!store.error) {
      selectionCleared.value = false;
      syncDraftFromPlan();
    }
  } catch (err) {
    actionError.value = (err as Error).message;
    recoveryFailed.value = Boolean(store.sessionId) || store.invalidSelection !== null;
    // 会话从没建起来时也要给出「重试」入口，否则只剩一行原始报错
    bootFailed.value = !recoveryFailed.value;
  } finally {
    booting.value = false;
  }
  if (store.sessionId && !store.error) bootFailed.value = false;
}

/** 需要会话的操作先确保会话存在；建不成就留下可见提示，不能静默返回。 */
async function ensureReady(): Promise<boolean> {
  if (store.sessionId) return true;
  await boot();
  if (store.sessionId) return true;
  if (!actionError.value) actionError.value = '会话还没建立，暂时不能执行这个操作';
  if (!recoveryFailed.value) bootFailed.value = true;
  return false;
}

async function clearLocalSession() {
  if (!confirmClearSession.value || booting.value) return;
  booting.value = true;
  try {
    await store.reset();
    actionError.value = '';
    recoveryFailed.value = false;
    confirmClearSession.value = false;
    selectionCleared.value = true;
    optionDraft.value = {};
    shotEdits.value = {};
  } catch (err) {
    actionError.value = `清除会话选择失败：${(err as Error).message}`;
  } finally {
    booting.value = false;
  }
}

/**
 * 新建会话（P2-7）：清掉本工作区的会话选择再建一个新的，旧会话历史留在服务端。
 * 出片/处理中不让点，免得用户以为任务被丢了。
 */
const canStartNew = computed(() => !booting.value && !store.running && !store.taskActive
  && !store.sending && store.pendingOps === 0 && !toolBusy.value && !audioBusy.value);
async function startNewSession() {
  if (!canStartNew.value) return;
  const previous = store.sessionId;
  booting.value = true;
  try {
    await store.reset();
  } catch (err) {
    actionError.value = `新建会话失败：${(err as Error).message}`;
    return;
  } finally {
    booting.value = false;
  }
  draft.value = '';
  optionDraft.value = {};
  shotEdits.value = {};
  selectionCleared.value = false;
  recoveryFailed.value = false;
  await boot();
  if (previous && store.sessionId === previous) {
    actionError.value = '另一个窗口刚选中了这个会话，没有新建；可以稍后再试';
  } else if (store.sessionId) {
    appStore.addToast({ type: 'success', title: '已新建会话', message: '之前的对话记录仍保存在服务端' });
  }
}

/** 模型配置在统一设置页；对话页报模型错误时提供直接入口。 */
function goToModelSettings() {
  appStore.currentView = 'settings';
}
/**
 * 最近一轮回复有没有用上模型：看服务端每轮回复事件 message_delta 里的结构化字段
 * generated_by（_run_turn 写入，'model' 或 'local_rules'），不去匹配回复正文。
 * 没带这个字段的 message_delta（素材缺失提示等）不算一轮回复，跳过。
 */
const showModelFix = computed(() => {
  const list = store.events;
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const ev = list[i];
    if (ev.type !== 'message_delta') continue;
    const by = ev.payload?.generated_by;
    if (typeof by !== 'string' || !by) continue;
    return by !== 'model';
  }
  return false;
});

async function pickRoot() {
  try { const dir = await desktopBridge.pickDirectory(); if (dir) creationHandoff.setCreationPreferences({ materialRoot: dir }); }
  catch (cause) { actionError.value = (cause as Error).message || '选择素材目录失败。'; }
}

async function readMaterials() {
  if (operationBusy.value) return;
  const blocked = materialChangeBlocked();
  if (blocked) { actionError.value = blocked; return; }
  toolBusy.value = 'inspect_materials';
  try {
    if (!(await ensureReady())) return;
    actionError.value = '';
    const inspected = await store.callTool('inspect_materials', {
      root: materialRoot.value.trim() || undefined,
      max_depth: 2,
      max_files: 200,
    });
    if (!inspected?.ok) throw new Error(inspected?.result?.message || '素材目录读取失败。');
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}
function materialChangeBlocked() {
  if (store.pendingConfirmations.length) return '当前有待确认的制作，请处理后再更换素材。';
  if (store.running || store.taskActive) return '当前创作正在执行，请完成或停止后再更换素材。';
  return '';
}

async function proposePlan(mode: 'strategy' | 'shots') {
  if (operationBusy.value) return;
  toolBusy.value = 'propose_plan';
  try {
    if (!(await ensureReady())) return;
    actionError.value = '';
    await store.callTool('propose_plan', { mode });
    syncDraftFromPlan();
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

async function applyOptions() {
  if (!plan.value || operationBusy.value) return;
  const patch: Record<string, number | boolean> = {};
  for (const field of OPTION_FIELDS) {
    const raw = String(optionDraft.value[field.key] ?? '').trim();
    if (!raw) continue;
    if (field.type === 'bool') {
      if ((raw === 'true') !== plan.value.options[field.key]) patch[field.key] = raw === 'true';
    } else {
      const value = Number(raw);
      if (Number.isFinite(value) && value !== plan.value.options[field.key]) patch[field.key] = value;
    }
  }
  if (!Object.keys(patch).length) {
    actionError.value = '参数没有变化：改完再点应用';
    return;
  }
  toolBusy.value = 'apply_plan_patch';
  actionError.value = '';
  try {
    await store.callTool('apply_plan_patch', {
      base_plan_revision: plan.value.revision,
      options_patch: patch,
    });
    syncDraftFromPlan();
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

async function applyShot(index: number) {
  if (!plan.value || operationBusy.value) return;
  const shot = plan.value.shots[index];
  const edit = shotEdits.value[index] || shotDraft(index);
  const operations: Record<string, unknown>[] = [];
  if (edit.assetId && edit.assetId !== shot.asset_id) {
    operations.push({ op: 'replace', shot_index: index, asset_id: edit.assetId });
  }
  if (
    Number(edit.start) !== shot.source_start_seconds ||
    Number(edit.end) !== shot.source_end_seconds
  ) {
    operations.push({
      op: 'retime',
      shot_index: index,
      source_start_seconds: Number(edit.start),
      source_end_seconds: Number(edit.end),
    });
  }
  if (!operations.length) {
    actionError.value = `第 ${index + 1} 镜没有改动`;
    return;
  }
  toolBusy.value = 'edit_shots';
  actionError.value = '';
  try {
    await store.callTool('edit_shots', {
      base_plan_revision: plan.value.revision,
      operations,
    });
    delete shotEdits.value[index];
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

async function validatePlan() {
  if (operationBusy.value) return;
  toolBusy.value = 'validate_plan';
  actionError.value = '';
  try {
    await store.callTool('validate_plan', {});
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

async function preview() {
  if (operationBusy.value) return;
  toolBusy.value = 'render_preview';
  actionError.value = '';
  try {
    await store.callTool('render_preview', { seconds: 10, explicit: true });
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

async function startRender() {
  if (operationBusy.value) return;
  toolBusy.value = 'start_render';
  actionError.value = '';
  executionStatus.value = '';
  try {
    await store.callTool('start_render', {});
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

async function sendMessage() {
  const text = draft.value.trim();
  if (!text || store.sending || toolBusy.value || booting.value || store.pendingOps > 0) return;
  await submitPrompt(text);
}

async function submitPrompt(text: string): Promise<boolean> {
  const body = text.trim();
  if (!body || submitInFlight.value || store.sending || toolBusy.value || store.pendingOps > 0) return false;
  const duration = targetDuration.value.trim();
  if (duration && (!Number.isFinite(Number(duration)) || Number(duration) <= 0)) {
    actionError.value = '目标时长须为正数秒，或留空由方案决定。'; return false;
  }
  submitInFlight.value = true;
  try {
    if (!store.sessionId || store.snapshot?.session.session_id !== store.sessionId || recoveryFailed.value || bootFailed.value || bootPromise) await boot();
    if (!store.sessionId || store.error || store.sending || toolBusy.value || store.pendingOps > 0) return false;
    const sid = store.sessionId;
    const previousDraft = draft.value;
    actionError.value = '';
    const root = materialRoot.value.trim();
    const normalizePath = (value: string) => {
      const normalized = value.trim().replace(/\\/g, '/').replace(/\/+$/, '');
      return /^[a-z]:\//i.test(normalized) || normalized.startsWith('//') ? normalized.toLowerCase() : normalized;
    };
    if (root && (normalizePath(store.snapshot?.session.material_root || '') !== normalizePath(root) || !store.manifest.revision)) {
      const blocked = materialChangeBlocked();
      if (blocked) {
        actionError.value = blocked;
        draft.value = previousDraft.trim() && previousDraft.trim() !== body ? `${previousDraft}\n\n${body}` : body;
        return false;
      }
      toolBusy.value = 'inspect_materials';
      try {
        const inspected = await store.callTool('inspect_materials', { root, max_depth: 2, max_files: 200 });
        if (!inspected?.ok) throw new Error(inspected?.result?.message || '素材目录读取失败。');
      } catch (cause) {
        actionError.value = (cause as Error).message || '素材目录读取失败。';
        draft.value = previousDraft.trim() && previousDraft.trim() !== body ? `${previousDraft}\n\n${body}` : body;
        return false;
      } finally { toolBusy.value = ''; }
      if (sid !== store.sessionId) return false;
    }
    const preferenceLines = [
      aspectRatio.value ? `画幅：${aspectRatio.value}` : '',
      targetDuration.value ? `目标时长：${targetDuration.value} 秒` : '',
      researchWeb.value ? '先补充联网资料并附来源' : '',
    ].filter(Boolean);
    const accepted = await store.send(preferenceLines.length ? `${body}\n\n创作偏好：\n${preferenceLines.join('\n')}` : body);
    if (sid !== store.sessionId) return accepted;
    if (!accepted) {
      draft.value = previousDraft.trim() && previousDraft.trim() !== body ? `${previousDraft}\n\n${body}` : body;
    } else if (draft.value.trim() === body) {
      draft.value = '';
    }
    return accepted;
  } finally { submitInFlight.value = false; }
}

defineExpose({ submitPrompt, openSpeechWorkspace, focusPlan, focusContextTask, focusConfirmations, openReferencePanel, focusMaterials });

async function decide(id: string, digest: string, decision: 'approve' | 'reject') {
  if (operationBusy.value) return;
  const confirmation = store.pendingConfirmations.find(item => item.confirmation_id === id);
  if (confirmation?.action === 'precut_semantic_analysis' && decision === 'reject') {
    semanticFeeConfirmed.value[id] = false;
  }
  toolBusy.value = 'confirmation';
  actionError.value = '';
  try {
    const costConfirmed = confirmation?.action === 'precut_semantic_analysis'
      && decision === 'approve' && semanticFeeConfirmed.value[id] === true;
    const response = costConfirmed
      ? await store.decide(id, digest, decision, true)
      : await store.decide(id, digest, decision);
    if (response.ok === false) throw new Error(String(response.message || '确认操作失败，请查询制作进度'));
    if (confirmation?.action === 'retry_execution') {
      if (decision === 'reject') {
        observedTaskId.value = '';
        executionStatus.value = '已取消本次重试。';
      } else {
        showRetryStatus((response.result || response) as Record<string, unknown>);
      }
    } else if (confirmation?.action === 'speech_render' && confirmation.args?.source_task_id) {
      if (decision === 'reject') executionStatus.value = '已取消本次口播成片重试。';
      else executionStatus.value = '已确认按原配置重试口播成片，正在提交本地制作。';
    } else if (confirmation?.action === 'precut_semantic_analysis' && decision === 'approve') {
      executionStatus.value = '已开始一次语义分析，候选返回后会显示在精剪工作区。';
    }
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

function retryTaskStatus(result: Record<string, unknown>): string {
  if (result.observed === 'unknown' || result.state === 'unknown') {
    return '重试任务提交结果待核查，请先点击「查询制作进度」。';
  }
  const state = String(result.state || '');
  const labels: Record<string, string> = {
    queued: '正在排队', running: '制作中', succeeded: '已完成', failed: '失败，原因见结果卡', cancelled: '已取消',
  };
  const label = recoveredTaskStatus.value ? '已找到待核查任务'
    : result.created === false ? '已有重试任务' : '重试任务';
  return `${label} ${String(result.task_id || '')}：${labels[state] || '正在同步状态'}。`;
}

function showRetryStatus(result: Record<string, unknown>) {
  retryStatus.value = true;
  recoveredTaskStatus.value = !result.source_task_id && ['recovered', 'explicit', 'binding'].includes(String(result.observed || ''));
  observedTaskId.value = String(result.task_id || '');
  executionStatus.value = result.requires_confirmation
    ? '已准备按原方案重试，请确认右侧执行摘要。'
    : retryTaskStatus(result);
}

function speechRenderRetryClientId(sourceTaskId: string): string {
  const existing = speechRenderRetryClientIds.get(sourceTaskId);
  if (existing) return existing;
  const id = `speech-retry-ui_${globalThis.crypto?.randomUUID?.()
    ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;
  speechRenderRetryClientIds.set(sourceTaskId, id);
  return id;
}

async function retryExecution(item: ExecutionResult) {
  if (operationBusy.value || store.running || item.state !== 'failed' || item.error?.code !== 'E_INTERRUPTED') return;
  const speechRender = item.kind === 'speech_render';
  toolBusy.value = speechRender ? 'retry_speech_render' : 'retry_execution';
  actionError.value = '';
  executionStatus.value = '';
  try {
    if (speechRender) {
      const requestedClientId = speechRenderRetryClientId(item.task_id);
      const response = await store.callTool('retry_speech_render', {
        source_task_id: item.task_id,
        client_request_id: requestedClientId,
      });
      if (!response.ok) throw new Error(String(response.result?.message || '口播成片重试准备失败。'));
      const result = response.result || {};
      const confirmation = result.confirmation && typeof result.confirmation === 'object'
        ? result.confirmation as Record<string, any> : {};
      const args = confirmation.args && typeof confirmation.args === 'object'
        ? confirmation.args as Record<string, any> : {};
      if (!result.requires_confirmation || confirmation.action !== 'speech_render'
        || args.type !== 'speech_render' || String(args.source_task_id || '') !== item.task_id) {
        throw new Error('口播成片重试确认单不完整，请稍后重试。');
      }
      executionStatus.value = '已准备按原配置重试口播成片，请在确认卡核对后开始本地制作。';
      await focusSpeechRenderConfirmation(String(args.client_request_id || requestedClientId));
      return;
    }
    const response = await store.callTool('retry_execution', { task_id: item.task_id });
    if (!response.ok) throw new Error(String(response.result?.message || '重试失败，请查询制作进度'));
    showRetryStatus(response.result);
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

function retryConfirmationTitle(confirmation: AgentConfirmation): string {
  return `按原方案重试${confirmation.args.kind === 'preview' ? '预览' : '成片'}`;
}

function retryConfirmationSummary(confirmation: AgentConfirmation): string[] {
  const args = confirmation.args;
  const request = (args.source_request || {}) as Record<string, any>;
  const options = request.options || {};
  const shots = request.inputs?.shot_mapping;
  const lines = [`原任务：${String(args.source_task_id || '')}`, `原方案 v${String(args.plan_revision || '')}`];
  if (Array.isArray(shots)) lines.push(`镜头：${shots.length} 个`);
  if (options.width && options.height) lines.push(`画面：${options.width} × ${options.height}${options.fps ? ` · ${options.fps} fps` : ''}`);
  if (options.target_duration_seconds) lines.push(`目标时长：${options.target_duration_seconds} 秒`);
  lines.push(`输出目录：${String(args.output_dir || request.output_dir || '')}`);
  return lines;
}

async function observeExecution() {
  if (!store.sessionId || booting.value || toolBusy.value || store.pendingOps > 0 || store.sending) return;
  toolBusy.value = 'observe_execution';
  actionError.value = '';
  executionStatus.value = '';
  retryStatus.value = false;
  try {
    const taskId = observedTaskId.value;
    const isCurrentTask = taskId && (store.snapshot?.watching_tasks?.includes(taskId)
      || store.events.some(event => event.session_id === store.sessionId && event.type === 'execution_result'
        && event.payload?.task_id === taskId));
    const { result } = await store.callTool('observe_execution', isCurrentTask ? { task_id: taskId } : {});
    observedTaskId.value = String(result.task_id || '');
    executionStatus.value = result.observed === 'unknown'
      ? '任务账本尚未查到本次提交，稍后再次查询制作进度。'
      : result.state === 'succeeded' ? '任务已完成。'
      : result.state === 'failed' ? '任务失败，原因见结果卡。'
      : result.state === 'cancelled' ? '任务已取消，结果正在同步。'
      : '已找到原任务，正在等待结果。';
  } catch (err) {
    actionError.value = (err as Error).message;
  } finally {
    toolBusy.value = '';
  }
}

async function cancelRun() {
  if (booting.value || toolBusy.value || store.pendingOps > 0) return;
  try {
    await store.cancel();
  } catch (err) {
    actionError.value = (err as Error).message;
  }
}

function focusActivityStep(id: string) {
  const card = [...document.querySelectorAll<HTMLElement>('[data-tool-call-id]')]
    .find(element => element.dataset.toolCallId === id);
  card?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  card?.focus({ preventScroll: true });
}

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

// ---- 等待进度：这一轮在跑时显示已等待秒数（不编造进度，只计时） ----
const running = computed(() => store.session?.state === 'running' || store.sending);
const runningSeconds = ref(0);
let runningTimer: ReturnType<typeof setInterval> | null = null;
watch(running, (now) => {
  if (runningTimer) clearInterval(runningTimer);
  runningTimer = null;
  runningSeconds.value = 0;
  if (now) {
    const started = Date.now();
    runningTimer = setInterval(() => {
      runningSeconds.value = Math.floor((Date.now() - started) / 1000);
    }, 1000);
  }
}, { immediate: true });

// 方案换版本（对话里生成/改参数）后，参数输入框跟着显示当前值
watch(() => plan.value?.revision, () => syncDraftFromPlan());
watch(() => store.sessionId, () => {
  closePreview();
  observedTaskId.value = '';
  executionStatus.value = '';
  retryStatus.value = false;
  recoveredTaskStatus.value = false;
  speechRenderRetryClientIds.clear();
  if (!audioBusy.value) {
    audioDraft.value = null;
    audioWorkspaceOpen.value = false;
  }
  hypitTaskId.value = '';
  hypitWorkspaceOpen.value = false;
});

// ---- 出片结果：播放预览复用签名流，打开文件夹走桌面桥 ----
const previewOpen = ref(false);
const previewUrl = ref('');
const previewPath = ref('');
const previewError = ref('');
const previewLoading = ref(false);
const previewInitialTime = ref(0);
let previewGeneration = 0;

async function previewSubtitlePosition(assetId: string, second: number) {
  if (!Number.isFinite(second) || second < 0 || !manifestAssets.value.some(asset => asset.asset_id === assetId)) return;
  const sid = store.sessionId;
  const generation = ++previewGeneration;
  previewOpen.value = true;
  previewLoading.value = true;
  previewError.value = '';
  previewUrl.value = '';
  previewInitialTime.value = second;
  try {
    const asset = await apiClient.getAsset(assetId);
    if (generation !== previewGeneration || sid !== store.sessionId) return;
    previewPath.value = asset.path;
    previewUrl.value = asset.media_url || '';
  } catch (err) { if (generation === previewGeneration && sid === store.sessionId) previewError.value = (err as Error).message; }
  finally { if (generation === previewGeneration && sid === store.sessionId) previewLoading.value = false; }
}

async function showExportConfirmation() {
  await focusPlan();
  await nextTick();
  planElement.value?.querySelector<HTMLElement>('[data-testid="execution-confirmation"]')
    ?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
}

async function previewOutput(taskId: string, index: number, path: string) {
  const sid = store.sessionId;
  const generation = ++previewGeneration;
  previewInitialTime.value = 0;
  previewPath.value = path;
  previewUrl.value = '';
  previewError.value = '';
  previewLoading.value = true;
  previewOpen.value = true;
  try {
    const url = await apiClient.getOutputMediaUrl(taskId, index);
    if (generation !== previewGeneration || sid !== store.sessionId) return;
    if (!url) previewError.value = '没拿到这条成片的播放地址，可以用系统播放器打开';
    previewUrl.value = url;
  } catch (err) {
    if (generation !== previewGeneration || sid !== store.sessionId) return;
    previewError.value = `读取播放地址失败：${(err as Error).message}`;
  } finally {
    if (generation === previewGeneration && sid === store.sessionId) previewLoading.value = false;
  }
}

function closePreview() {
  previewGeneration += 1;
  previewOpen.value = false;
  previewUrl.value = '';
  previewError.value = '';
  previewLoading.value = false;
}

async function openFolder(dir: string) {
  try {
    await desktopBridge.openPath(dir);
  } catch (err) {
    actionError.value = `打开文件夹失败：${(err as Error).message}`;
  }
}

onMounted(() => {
  if (!props.embedded || props.active) void boot();
});

watch(() => props.active, (active) => {
  if (props.embedded && active) void boot();
});

onBeforeUnmount(() => {
  store.stopEventStream();
  if (runningTimer) clearInterval(runningTimer);
});
</script>

<template>
  <div class="agent-chat">
    <header class="chat-head">
      <div>
        <h1><Sparkles :size="16" /> {{ props.embedded ? '当前创作' : 'Agent 剪辑助手' }}</h1>
        <p>{{ stateLabel }} · 会话 {{ store.sessionId || '未创建' }}</p>
      </div>
      <div class="head-actions">
        <button class="ghost-btn" data-testid="observe-execution"
          :disabled="!store.sessionId || booting || Boolean(toolBusy) || store.pendingOps > 0 || store.sending"
          @click="observeExecution">
          <RefreshCw :size="13" /> {{ toolBusy === 'observe_execution' ? '正在查询…' : '查询制作进度' }}
        </button>
        <button class="ghost-btn" :disabled="(!store.running && !store.taskActive) || booting || Boolean(toolBusy) || store.pendingOps > 0" data-testid="cancel-run" @click="cancelRun">
          <XCircle :size="13" /> 停止等待
        </button>
        <button class="ghost-btn" :disabled="!store.sessionId" @click="store.refresh()">
          <RefreshCw :size="13" /> 刷新
        </button>
        <button
          class="ghost-btn"
          data-testid="new-session"
          :disabled="!canStartNew"
          :title="canStartNew ? '开一个新对话，之前的记录仍保存在服务端' : '正在处理或出片，结束后才能新建'"
          @click="startNewSession"
        >
          <Plus :size="13" /> 新建会话
        </button>
        <button class="ghost-btn" data-testid="model-settings" title="打开模型配置中心" @click="goToModelSettings">
          <Settings2 :size="13" /> 模型设置
        </button>
      </div>
    </header>
    <div v-if="showModelFix" class="error-bar model-fix" data-testid="model-fix">
      <AlertCircle :size="14" />
      上一轮没用上大模型（原因见助手回复）。
      <button class="link-btn" @click="goToModelSettings">去配置模型</button>
    </div>

    <section v-if="recoveryFailed" class="recovery-panel" role="alert">
      <p v-if="store.invalidSelection !== null">保存的会话不存在或不属于当前工作区；选择已保留，只有确认后才会清除。</p>
      <p v-else>会话恢复失败，原因可能是网络、服务或接口问题；当前工作区会话选择已保留。</p>
      <div class="head-actions">
        <button class="ghost-btn" :disabled="booting" @click="boot">重试恢复</button>
        <button v-if="!confirmClearSession" class="ghost-btn" :disabled="booting" @click="confirmClearSession = true">
          重新开始 / 清除当前工作区会话选择
        </button>
      </div>
      <div v-if="confirmClearSession">
        <p>只清除当前工作区会话选择和当前页面数据，不会删除服务器历史。清除后可另行建立会话。</p>
        <div class="head-actions">
          <button class="ghost-btn" :disabled="booting" @click="clearLocalSession">确认清除会话选择</button>
          <button class="ghost-btn" @click="confirmClearSession = false">取消</button>
        </div>
      </div>
    </section>
    <section v-if="bootFailed && !recoveryFailed && !store.sessionId" class="recovery-panel" role="alert">
      <p>会话没有建立成功（原因见下方提示），读取素材、发送、生成方案都需要会话。</p>
      <div class="head-actions">
        <button class="ghost-btn" :disabled="booting" @click="boot">重试建立会话</button>
      </div>
    </section>
    <section v-if="selectionCleared" class="recovery-panel">
      <p>已请求清除原会话选择；如其他窗口已更改选择，新选择会保留。服务器历史未删除。</p>
      <button class="ghost-btn" :disabled="booting" @click="boot">建立或恢复会话</button>
    </section>
    <p v-if="executionStatusText" class="hint" role="status" data-testid="execution-status">{{ executionStatusText }}</p>
    <AgentActivityPanel v-if="store.sessionId" :summary="store.activitySummary" @focus-confirmations="focusConfirmations"
      @focus-step="focusActivityStep" />
    <AgentRunChanges v-if="store.sessionId && store.snapshot?.session.last_run_id"
      :session-id="store.sessionId" :run-id="store.snapshot.session.last_run_id"
      :active-run-id="store.snapshot.active_run_id || ''" :project-busy="Boolean(store.snapshot.project_busy)"
      @applied="store.refresh()" />
    <div v-if="actionError" class="error-bar"><AlertCircle :size="14" /> {{ actionError }}</div>
    <div v-if="store.error" class="error-bar"><AlertCircle :size="14" /> {{ store.error }}</div>
    <p v-if="creationHandoff.draftStorageError" class="hint" role="status" data-testid="draft-storage-warning">{{ creationHandoff.draftStorageError }}</p>
    <div class="chat-body">
      <!-- 左：对话与工具痕迹 -->
      <section class="chat-col">
        <div class="material-row">
          <input ref="materialInput" v-model="materialRoot" class="field-input" data-testid="agent-material-root" placeholder="素材目录（可粘贴路径）" />
          <button class="ghost-btn" data-testid="agent-pick-material-root" @click="pickRoot">选目录</button>
          <button class="ghost-btn" :disabled="operationBusy || store.running" @click="readMaterials">
            <Loader2 v-if="toolBusy === 'inspect_materials'" :size="13" class="spin" />
            <RefreshCw v-else :size="13" />
            读取素材
          </button>
          <span class="hint">
            清单 v{{ store.manifest.revision }} · {{ manifestAssets.length }} 个素材
          </span>
        </div>

        <div v-if="manifestAssets.length" class="material-row" data-testid="inspect-video-entry">
          <select v-model="inspectionAssetId" class="field-input" aria-label="待检查视频" data-testid="inspect-video-asset">
            <option value="">选择要检查的视频</option><option v-for="asset in manifestAssets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option>
          </select>
          <button type="button" class="ghost-btn" data-testid="inspect-video-submit" :disabled="!inspectionAssetId || operationBusy || store.running" @click="inspectVideo">
            {{ toolBusy === 'inspect_video' ? '检查中…' : '检查镜头与关键帧' }}
          </button>
        </div>
        <div class="messages">
          <div v-for="message in store.messages" :key="message.message_id" class="msg" :class="message.role">
            <span class="msg-role">{{ message.role === 'user' ? '你' : '助手' }}</span>
            <p class="msg-text">{{ message.text }}</p>
          </div>

          <div v-for="card in store.toolCards" :key="card.key" class="tool-card" :data-tool-call-id="card.id" tabindex="-1">
            <div class="tool-head">
              <span class="tool-label">{{ card.label }}</span>
              <span class="tool-status" :class="card.status">
                <Loader2 v-if="card.status === 'running'" :size="12" class="spin" />
                <CheckCircle2 v-else-if="card.status === 'ok'" :size="12" />
                <HelpCircle v-else-if="card.status === 'unknown'" :size="12" />
                <XCircle v-else :size="12" />
                {{ card.status === 'running' ? `执行中 ${runningSeconds}s`
                  : card.status === 'ok' ? `完成 ${card.elapsedMs || 0}ms`
                  : card.status === 'unknown' ? '未收到结果'
                  : '失败' }}
              </span>
            </div>
            <VideoInspectionCard v-if="card.tool === 'inspect_video' && card.status === 'ok'" :result="card.result"
              :asset-ids="manifestAssets.map(asset => asset.asset_id)" :active="isChatSurface" @preview-position="previewSubtitlePosition" />
            <ul v-if="card.tool === 'research_web' && card.status === 'ok'" class="research-sources">
              <li v-for="source in researchSources(card.result)" :key="source.url">
                <a :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.title || source.url }}</a>
                <button class="ghost-btn" data-testid="copy-research-source" @click="copySource(source.url)">复制链接</button>
                <p class="hint">{{ source.snippet }}</p>
              </li>
            </ul>
            <button v-if="['analyze_reference', 'observe_reference'].includes(card.tool) && card.status === 'ok'"
              class="ghost-btn" data-testid="open-reference-inline" @click="openReferenceAnalysis(card.result, true)">
              在对话内确认镜头与生成
            </button>
            <button v-if="card.tool === 'prepare_reference_shot' && card.status === 'ok'"
              class="ghost-btn" data-testid="prepare-reference-generation" @click="prepareReferenceGeneration(card.result)">
              核对本镜提示词与生成费用
            </button>
            <button v-if="card.tool === 'prepare_audio_post' && card.status === 'ok'"
              class="ghost-btn" data-testid="open-audio-draft" :disabled="audioBusy"
              @click="openAudioDraft(card.result)">
              核对成片音频参数
            </button>
            <button v-if="card.tool === 'prepare_hypit_project' && card.status === 'ok'"
              class="ghost-btn" data-testid="open-hypit-draft" @click="openHypitDraft(card.result)">
              核对 Hypit 工程与执行条件
            </button>
            <button v-if="['analyze_reference', 'observe_reference'].includes(card.tool) && card.status === 'ok'"
              class="ghost-btn" data-testid="open-reference-analysis" @click="openReferenceAnalysis(card.result)">
              打开逐镜复刻 · 查看拆解与生成
            </button>
            <details>
              <summary>入参与结果</summary>
              <pre>{{ pretty({ args: card.args, result: card.result, error: card.error }) }}</pre>
            </details>
          </div>

          <div
            v-for="item in store.executionResults"
            :key="`result-${item.seq}`"
            class="result-card"
            :class="item.state"
            data-testid="execution-result"
            :data-task-id="item.task_id"
            tabindex="-1"
          >
            <div class="tool-head">
                <span class="tool-label" data-testid="execution-result-summary">
                <CheckCircle2 v-if="item.state === 'succeeded'" :size="13" />
                <XCircle v-else :size="13" />
                  {{ item.state === 'succeeded' ? item.kind === 'speech_render' ? '已完成 · 1 条口播视频 + SRT' : `已完成 · ${item.files.length} 条${item.kind === 'preview' ? '预览' : item.kind === 'subtitle_srt' ? 'SRT 字幕' : item.kind === 'subtitle_video' ? '字幕视频' : '成片'}`
                  : item.state === 'cancelled' ? '已取消' : '出片失败' }}
              </span>
              <button v-if="item.output_dir" class="ghost-btn" @click="openFolder(item.output_dir)">
                <FolderOpen :size="13" /> 打开文件夹
              </button>
            </div>
            <p v-if="item.state !== 'succeeded'" class="msg-text">
              {{ item.error?.message || item.text }}
            </p>
            <button v-if="item.state === 'failed' && item.error?.code === 'E_INTERRUPTED' && !item.kind.startsWith('subtitle_')"
              class="ghost-btn" :data-testid="item.kind === 'speech_render' ? 'retry-speech-render' : 'retry-execution'"
              :disabled="operationBusy || store.running" @click="retryExecution(item)">
              <RefreshCw :size="13" /> {{ toolBusy === (item.kind === 'speech_render' ? 'retry_speech_render' : 'retry_execution') ? '正在准备重试…' : item.kind === 'speech_render' ? '按原配置重试' : '按原方案重试' }}
            </button>
            <button v-if="item.state === 'failed' && item.kind.startsWith('subtitle_')" class="ghost-btn"
              data-testid="retry-subtitle-export" @click="subtitleWorkspaceOpen = true; storyWorkspaceOpen = false; speechWorkspaceOpen = false; referenceWorkspaceOpen = false; audioWorkspaceOpen = false; hypitWorkspaceOpen = false">重新核对字幕并准备导出</button>
            <ul v-if="item.state === 'succeeded'" class="result-files">
              <li v-for="file in item.files" :key="file.path">
                <span class="result-path" :title="file.path">{{ file.path }}</span>
                <button
                  v-if="!file.name.toLowerCase().endsWith('.srt')"
                  class="ghost-btn"
                  :disabled="!file.exists"
                  data-testid="result-preview"
                  @click="previewOutput(item.task_id, file.index, file.path)"
                >
                  <Play :size="12" /> 播放预览
                </button>
                <button v-else class="ghost-btn" :disabled="!file.exists" data-testid="result-open-subtitle" @click="openFolder(file.path)">打开字幕文件</button>
              </li>
            </ul>
            <button v-if="item.state === 'succeeded' && item.kind !== 'subtitle_srt' && item.files.length" class="ghost-btn"
              data-testid="result-audio" :disabled="operationBusy || audioBusy"
              @click="openAudio(item.task_id)">处理成片音频</button>
          </div>

          <div v-if="running && runningSeconds >= 5" class="running-row" data-testid="running-progress">
            <Loader2 :size="12" class="spin" /> 正在处理这一轮，已等待 {{ runningSeconds }}s
          </div>

          <div v-if="!store.messages.length && !store.toolCards.length" class="empty-row">
            选择素材目录后，描述想做的视频；也可以先联网调研或拆解参考片。
            <div class="head-actions">
              <button class="ghost-btn" @click="draft = '选清晰的素材，生成一条20秒竖屏剪辑方案'">素材混剪</button>
              <button class="ghost-btn" @click="startReference">参考片复刻</button>
              <button class="ghost-btn" @click="startResearch">联网调研</button>
            </div>
          </div>
        </div>

        <div v-if="creationHandoff.pendingPrompt" class="hint" data-testid="creation-handoff-pending">
          <p>工作台需求待接收：{{ creationHandoff.pendingPrompt }}</p>
          <button class="ghost-btn" data-testid="append-creation-prompt" @click="receiveCreationPrompt(true)">追加到当前输入</button>
        </div>
        <div class="composer-preferences">
          <label>画幅<select v-model="aspectRatio" class="field-input" data-testid="agent-aspect-ratio"><option value="">自动</option><option value="9:16">9:16</option><option value="16:9">16:9</option><option value="1:1">1:1</option></select></label>
          <label>目标时长<input v-model="targetDuration" class="field-input" data-testid="agent-target-duration" type="number" min="0.1" step="0.1" placeholder="秒" /></label>
          <label class="composer-pref-check"><input v-model="researchWeb" data-testid="agent-research" type="checkbox" />补充联网资料</label>
        </div>
        <div class="composer">
          <textarea
            v-model="draft"
            data-testid="agent-message-input"
            :disabled="booting || !store.sessionId"
            rows="2"
            class="field-input"
            placeholder="描述剪辑需求、指定参考片，或让助手上网调研；需要出片就说「开始制作」"
            @keydown.enter.exact.prevent="sendMessage"
          ></textarea>
          <button class="send-btn" :disabled="submitInFlight || store.sending || Boolean(toolBusy) || booting || store.pendingOps > 0 || !draft.trim()" @click="sendMessage">
            <Loader2 v-if="store.sending" :size="14" class="spin" />
            <Send v-else :size="14" />
            发送
          </button>
        </div>
      </section>

      <!-- 右：方案工作台（首页嵌入未打开前不挂载重型面板树，首次进入对话同步激活并保活） -->
      <section v-if="chatSurfaceActivated" class="plan-col">
        <CreationContextPanel :selected-shot-index="selectedShotIndex"
          @select-shot="selectContextShot" @focus-plan="focusPlan" @focus-task="focusContextTask" @use-shot="useContextShot" />
        <ProjectKnowledgePanel :active="isChatSurface" />
        <SpecialistPanel :active="isChatSurface" />
        <ProjectCreationPanel :active="isChatSurface" @focus-plan="focusPlan" @focus-task="focusContextTask"
          @focus-confirmations="focusConfirmations" @open-reference="openReferencePanel" />
        <div class="head-actions">
          <button class="ghost-btn" data-testid="show-sentence-workspace" @click="openSentenceWorkspace">按句剪辑与去重</button>
          <button class="ghost-btn" data-testid="show-precut-workspace"
            @click="precutWorkspaceOpen = true; subtitleWorkspaceOpen = false; storyWorkspaceOpen = false; speechWorkspaceOpen = false; referenceWorkspaceOpen = false; audioWorkspaceOpen = false; hypitWorkspaceOpen = false">停顿与精剪</button>
          <button class="ghost-btn" data-testid="show-subtitle-workspace"
            @click="precutWorkspaceOpen = false; subtitleWorkspaceOpen = true; storyWorkspaceOpen = false; speechWorkspaceOpen = false; referenceWorkspaceOpen = false; audioWorkspaceOpen = false; hypitWorkspaceOpen = false">字幕与精剪</button>
          <button class="ghost-btn" data-testid="show-story-draft"
            @click="precutWorkspaceOpen = false; subtitleWorkspaceOpen = false; storyWorkspaceOpen = true; speechWorkspaceOpen = false; referenceWorkspaceOpen = false; audioWorkspaceOpen = false; hypitWorkspaceOpen = false">剧本与分镜</button>
          <button class="ghost-btn" data-testid="show-speech-workspace" @click="openSpeechWorkspace">口播配音</button>
          <button class="ghost-btn" data-testid="show-agent-plan"
            @click="sentenceWorkspaceOpen = false; precutWorkspaceOpen = false; subtitleWorkspaceOpen = false; storyWorkspaceOpen = false; speechWorkspaceOpen = false; referenceWorkspaceOpen = false; audioWorkspaceOpen = false; hypitWorkspaceOpen = false">剪辑方案</button>
          <button v-if="replicateStore.referenceAssetId" class="ghost-btn" data-testid="show-agent-reference"
            @click="precutWorkspaceOpen = false; subtitleWorkspaceOpen = false; storyWorkspaceOpen = false; speechWorkspaceOpen = false; referenceWorkspaceOpen = true; audioWorkspaceOpen = false; hypitWorkspaceOpen = false">参考片与逐镜生成</button>
          <button v-if="audioDraft" class="ghost-btn" data-testid="show-agent-audio"
            @click="precutWorkspaceOpen = false; subtitleWorkspaceOpen = false; storyWorkspaceOpen = false; speechWorkspaceOpen = false; audioWorkspaceOpen = true; referenceWorkspaceOpen = false; hypitWorkspaceOpen = false">成片音频</button>
          <button v-if="hypitTaskId" class="ghost-btn" data-testid="show-agent-hypit"
            @click="openHypitDraft({ hypit_draft: { task_id: hypitTaskId } })">Hypit 工程</button>
        </div>
        <StoryDraftWorkspace v-show="storyWorkspaceOpen" @close="storyWorkspaceOpen = false" @plan-prepared="focusPlan"
          @confirmation-created="focusStoryConfirmation" />
        <SpeechDraftWorkspace v-show="speechWorkspaceOpen" @close="speechWorkspaceOpen = false"
          @confirmation-created="focusSpeechConfirmation"
          @speech-render-confirmation-created="focusSpeechRenderConfirmation" />
        <SubtitleWorkspace v-show="subtitleWorkspaceOpen" :active="subtitleWorkspaceOpen && isChatSurface"
          @close="subtitleWorkspaceOpen = false" @confirm-export="showExportConfirmation"
          @preview-position="previewSubtitlePosition" @export-result="focusContextTask" />
        <SentenceEditWorkspace v-if="sentenceWorkspaceOpen" :active="isChatSurface"
          @close="sentenceWorkspaceOpen = false" @preview-position="previewSubtitlePosition" @focus-plan="focusPlan" />
        <PrecutWorkspace v-show="precutWorkspaceOpen" :active="precutWorkspaceOpen && isChatSurface"
          @semantic-confirmation-created="focusSemanticReviewConfirmation"
          @close="precutWorkspaceOpen = false" @preview-position="previewSubtitlePosition" @plan-prepared="focusPlan" />
        <HypitWorkspace v-if="hypitTaskId" v-show="hypitWorkspaceOpen" :key="hypitTaskId"
          :task-id="hypitTaskId" @close="hypitWorkspaceOpen = false" />
        <AudioPostPanel v-if="audioDraft" v-show="audioWorkspaceOpen" v-bind="audioDraft" @busy="audioBusy = $event" />
        <ReferenceWorkspace v-if="referenceWorkspaceOpen && !audioWorkspaceOpen" />
        <div ref="planElement" v-show="!sentenceWorkspaceOpen && !precutWorkspaceOpen && !subtitleWorkspaceOpen && !storyWorkspaceOpen && !speechWorkspaceOpen && !referenceWorkspaceOpen && !audioWorkspaceOpen && !hypitWorkspaceOpen" data-testid="agent-plan-workspace">
        <div class="plan-head">
          <div>
            <h2>当前方案</h2>
            <p class="hint">
              <template v-if="plan">
                v{{ plan.revision }} · {{ plan.mode === 'shots' ? '逐镜（replicate 引擎）' : '策略（mix 引擎）' }}
                · 生成方式 {{ plan.generated_by || 'rules' }}
              </template>
              <template v-else>还没有方案</template>
            </p>
            <p v-if="storyBinding" class="hint" data-testid="story-plan-provenance">
              来自故事 v{{ storyBinding.story_revision }}
              <span v-if="storyPlanIsOlder"> · 当前故事已有新修订，可回到剧本与分镜重新核对素材区间</span>
            </p>
            <p v-if="precutBinding" class="hint" data-testid="precut-plan-provenance">
              来自精剪候选 v{{ precutBinding.revision }}
              <span v-if="precutPlanIsOlder"> · 当前候选已有新修订，请重新核对后生成方案</span>
            </p>
            <p v-if="outputDerivation" class="hint" data-testid="derived-plan-provenance">
              来自批次 {{ outputDerivation.parent_task_id }} 的第 {{ outputDerivation.output_index + 1 }} 条。
              可调整原来源素材的镜头区间与顺序，确认后生成独立新成片；原批次文件保留。
            </p>
          </div>
          <div class="head-actions">
            <button class="ghost-btn" :disabled="operationBusy" @click="proposePlan('shots')">
              生成逐镜方案
            </button>
            <button class="ghost-btn" :disabled="operationBusy" @click="proposePlan('strategy')">
              生成策略方案
            </button>
          </div>
        </div>

        <div v-if="plan" class="unsupported" v-show="plan.unsupported?.length">
          <p v-for="(item, index) in plan.unsupported" :key="index">注意：{{ item }}</p>
        </div>

        <div v-if="plan" class="options-grid">
          <label v-for="field in OPTION_FIELDS" :key="field.key" class="option-item">
            <span>{{ field.label }}</span>
            <select v-if="field.type === 'bool'" v-model="optionDraft[field.key]" class="field-input">
              <option value="true">开</option>
              <option value="false">关</option>
            </select>
            <input v-else v-model="optionDraft[field.key]" class="field-input" type="number" />
          </label>
          <button class="ghost-btn" :disabled="operationBusy" @click="applyOptions">
            应用参数修改
          </button>
        </div>

        <div v-if="plan?.shots?.length" class="shots">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>素材</th>
                <th>起点</th>
                <th>终点</th>
                <th>时间线</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(shot, index) in shots" :key="shot.index" :data-testid="`agent-shot-${index}`"
                :data-selected="selectedShotIndex === index" tabindex="-1" :class="{ 'selected-shot': selectedShotIndex === index }">
                <td>{{ index + 1 }}</td>
                <td>
                  <select
                    class="field-input"
                    :value="(shotEdits[index] || shotDraft(index)).assetId"
                    @change="shotEdits[index] = { ...(shotEdits[index] || shotDraft(index)), assetId: ($event.target as HTMLSelectElement).value }"
                  >
                    <option v-for="asset in manifestAssets" :key="asset.asset_id" :value="asset.asset_id">
                      {{ asset.name }}
                    </option>
                  </select>
                </td>
                <td>
                  <input
                    class="field-input small"
                    type="number"
                    step="0.1"
                    :value="(shotEdits[index] || shotDraft(index)).start"
                    @input="shotEdits[index] = { ...(shotEdits[index] || shotDraft(index)), start: ($event.target as HTMLInputElement).value }"
                  />
                </td>
                <td>
                  <input
                    class="field-input small"
                    type="number"
                    step="0.1"
                    :value="(shotEdits[index] || shotDraft(index)).end"
                    @input="shotEdits[index] = { ...(shotEdits[index] || shotDraft(index)), end: ($event.target as HTMLInputElement).value }"
                  />
                </td>
                <td>{{ shot.timeline_start_seconds.toFixed(1) }}→{{ shot.timeline_end_seconds.toFixed(1) }}s</td>
                <td>
                  <button class="link-btn" :disabled="operationBusy" @click="applyShot(index)">
                    应用
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="plan" class="plan-actions">
          <button class="ghost-btn" :disabled="operationBusy" @click="validatePlan">
            校验方案
          </button>
          <button class="ghost-btn" :disabled="!canRender || operationBusy" @click="preview">
            <Play :size="13" /> 渲染前 10 秒预览
          </button>
          <button class="primary-btn" :disabled="!canRender || operationBusy" @click="startRender">
            开始制作（需确认）
          </button>
        </div>

        <div v-for="confirmation in store.pendingConfirmations" :key="confirmation.confirmation_id" class="confirm-card"
          data-testid="execution-confirmation" :data-confirmation-id="confirmation.confirmation_id"
          :data-semantic-review-id="confirmation.action === 'precut_semantic_analysis' ? String(confirmation.args.review_id || '') : undefined"
          :data-generation-id="['story_shot_generation', 'speech_tts_generation'].includes(confirmation.action) ? String(confirmation.args.generation_id || '') : undefined"
          :data-render-request-id="confirmation.action === 'speech_render' ? String(confirmation.args.client_request_id || '') : undefined">
          <p class="confirm-title">需要你确认：{{ confirmation.action === 'retry_execution' ? retryConfirmationTitle(confirmation) : confirmation.action === 'export_subtitle' ? '字幕导出' : confirmation.action === 'story_shot_generation' ? '确认生成短剧镜头' : confirmation.action === 'speech_tts_generation' ? '确认生成口播配音' : confirmation.action === 'speech_render' ? confirmation.args.source_task_id ? '确认按原配置重试口播成片' : '确认本地口播成片制作' : confirmation.action === 'precut_semantic_analysis' ? '确认语义精剪分析' : confirmation.action }}</p>
          <div v-if="confirmation.action === 'retry_execution'" class="hint">
            <p v-for="line in retryConfirmationSummary(confirmation)" :key="line" class="msg-text">{{ line }}</p>
          </div>
          <div v-else-if="confirmation.action === 'export_subtitle'" class="hint" data-testid="subtitle-confirmation-summary">
            <p>字幕 v{{ confirmation.args.revision }} · {{ confirmation.args.format === 'srt' ? 'SRT 文件' : '烧录字幕的视频' }}</p>
            <p>素材：{{ manifestAssets.find(asset => asset.asset_id === confirmation.args.asset_id)?.name || confirmation.args.asset_id }}</p>
            <p>确认后使用本机资源导出，原素材保留。</p>
          </div>
          <div v-else-if="confirmation.action === 'story_shot_generation'" class="hint" data-testid="story-confirmation-summary">
            <p>{{ storyShotConfirmationTitle(confirmation) }}</p>
            <p v-for="line in storyShotConfirmationSummary(confirmation)" :key="line">{{ line }}</p>
          </div>
          <div v-else-if="confirmation.action === 'speech_tts_generation'" class="hint" data-testid="speech-confirmation-summary">
            <p>{{ speechConfirmationTitle(confirmation) }}</p>
            <p v-for="line in speechConfirmationSummary(confirmation)" :key="line">{{ line }}</p>
          </div>
          <div v-else-if="confirmation.action === 'speech_render'" class="hint" data-testid="speech-render-confirmation-summary">
            <p>{{ speechRenderConfirmationTitle(confirmation) }}</p>
            <p v-for="line in speechRenderConfirmationSummary(confirmation)" :key="line">{{ line }}</p>
          </div>
          <div v-else-if="confirmation.action === 'precut_semantic_analysis'" class="hint" data-testid="semantic-confirmation-summary">
            <p>字幕 v{{ confirmation.args.subtitle_revision }} · {{ semanticConfirmationEstimate(confirmation).cueCount }} 条 · {{ semanticConfirmationEstimate(confirmation).textChars }} 字</p>
            <p>{{ semanticConfirmationEstimate(confirmation).profile }} · 1 次分析请求</p>
            <p>模型价格未知，请核对服务商实际价格。</p>
            <label class="semantic-fee-check"><input type="checkbox" :checked="semanticFeeConfirmed[confirmation.confirmation_id] === true" @change="semanticFeeConfirmed[confirmation.confirmation_id] = ($event.target as HTMLInputElement).checked" :data-testid="`semantic-confirm-fee-${confirmation.confirmation_id}`" />已核对服务商费用并授权本次请求</label>
          </div>
          <pre v-else>{{ pretty(confirmation.args) }}</pre>
          <div class="head-actions">
            <button class="primary-btn" data-testid="confirm-execution" :disabled="operationBusy || (confirmation.action === 'precut_semantic_analysis' && semanticFeeConfirmed[confirmation.confirmation_id] !== true)" @click="decide(confirmation.confirmation_id, confirmation.digest, 'approve')">
              {{ confirmation.action === 'story_shot_generation' || confirmation.action === 'speech_tts_generation' ? '确认生成' : confirmation.action === 'speech_render' ? confirmation.args.source_task_id ? '确认重试' : '确认制作' : '确认执行' }}
            </button>
            <button class="ghost-btn" :disabled="operationBusy" @click="decide(confirmation.confirmation_id, confirmation.digest, 'reject')">
              取消
            </button>
          </div>
        </div>
        </div>
      </section>
    </div>

    <VideoPreviewModal
      :is-open="previewOpen"
      :asset="null"
      :video-url="previewUrl"
      :file-path="previewPath"
      :loading="previewLoading"
      :error="previewError"
      :initial-time="previewInitialTime"
      @close="closePreview"
    />
  </div>
</template>

<style scoped>
.agent-chat {
  display: flex;
  flex-direction: column;
  gap: 10px;
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
}

.chat-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.chat-head h1 {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 17px;
  color: var(--text-hero);
}

.chat-head p {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}

.head-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.chat-body {
  display: flex;
  gap: 14px;
  flex: 1 1 auto;
  min-height: 0;
}

.chat-col,
.plan-col {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  min-height: 0;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-card);
  padding: 12px;
}

.chat-col {
  flex: 1 1 420px;
}

.plan-col {
  flex: 1 1 480px;
  overflow-y: auto;
}

.material-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.composer-preferences { display:flex; flex-wrap:wrap; gap:8px; align-items:end; padding-top:8px; }
.composer-preferences label { display:flex; flex-direction:column; gap:4px; color:var(--text-sub); font-size:11px; }
.composer-preferences input[type=number] { width:100px; }
.composer-preferences .composer-pref-check { flex-direction:row; align-items:center; padding:7px 0; }

.messages {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.msg {
  display: flex;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 8px;
  background: var(--surface-alt);
  font-size: 12.5px;
}

.msg.user {
  background: rgba(74, 125, 255, 0.08);
}

.msg-role {
  color: var(--text-muted);
  flex: 0 0 auto;
}

.msg-text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.result-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 12px;
}
.result-card.succeeded { border-color: var(--success, #2e9d5b); }
.result-card.failed { border-color: var(--danger, #d14343); }
.result-files {
  list-style: none;
  margin: 6px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.result-files li {
  display: flex;
  align-items: center;
  gap: 8px;
}
.result-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.running-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
}

.tool-card {
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 6px 8px;
  font-size: 12px;
  color: var(--text-muted);
}

.tool-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.tool-label {
  color: var(--text-main);
}

.tool-status {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.tool-status.ok {
  color: var(--success, #3f9a63);
}

.tool-status.failed {
  color: var(--danger, #b45050);
}

pre {
  margin: 6px 0 0;
  padding: 8px;
  border-radius: 8px;
  background: var(--surface-sunken, #f7f7f8);
  color: var(--text-main);
  max-height: 200px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
  font-size: 11.5px;
}

.composer {
  display: flex;
  gap: 8px;
  align-items: flex-end;
}

.composer textarea {
  flex: 1 1 auto;
  resize: vertical;
  min-height: 54px;
}

.plan-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.plan-head h2 {
  margin: 0;
  font-size: 14px;
  color: var(--text-hero);
}

.unsupported {
  border-radius: 8px;
  padding: 7px 9px;
  background: rgba(200, 150, 60, 0.12);
  color: var(--text-main);
  font-size: 12px;
}

.unsupported p {
  margin: 0 0 4px;
}

.options-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 6px;
  align-items: end;
}

.option-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
  color: var(--text-muted);
}

.shots {
  max-height: 320px;
  overflow: auto;
}

@media (max-width: 1000px) {
  .chat-body { flex-direction: column; overflow-y: auto; }
  .chat-col, .plan-col { flex: 0 0 auto; }
  .messages { max-height: 360px; flex: 0 1 auto; }
  .plan-col { overflow-y: visible; }
}

.shots table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.shots tr.selected-shot {
  outline: 2px solid var(--border-focus);
  outline-offset: -2px;
  background: var(--hover-bg);
}

.shots th,
.shots td {
  padding: 4px 6px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  color: var(--text-main);
}

.plan-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.confirm-card {
  border: 1px solid var(--accent, #4a7dff);
  border-radius: 10px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.confirm-title {
  margin: 0;
  font-size: 13px;
  color: var(--text-hero);
}

.field-input {
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text-main);
  font-size: 12.5px;
}

.field-input.small {
  width: 78px;
}

.ghost-btn,
.primary-btn,
.send-btn,
.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 10px;
  border-radius: 7px;
  font-size: 12.5px;
  cursor: pointer;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text-main);
}

.primary-btn {
  border-color: var(--accent, #4a7dff);
  background: var(--accent, #4a7dff);
  color: #fff;
}

.link-btn {
  border: none;
  background: none;
  color: var(--accent, #4a7dff);
  padding: 0 2px;
}

.ghost-btn:disabled,
.primary-btn:disabled,
.send-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.recovery-panel {
  padding: 8px 10px;
  border: 1px solid var(--danger, #b45050);
  border-radius: 8px;
  color: var(--text-main);
  font-size: 12.5px;
}

.recovery-panel p {
  margin: 0 0 8px;
}

.error-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  border-radius: 8px;
  border: 1px solid var(--danger, #b45050);
  background: rgba(180, 80, 80, 0.08);
  color: var(--danger, #b45050);
  font-size: 12.5px;
}

.empty-row,
.hint {
  font-size: 12px;
  color: var(--text-muted);
}

.spin {
  animation: agent-spin 0.9s linear infinite;
}

@keyframes agent-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
