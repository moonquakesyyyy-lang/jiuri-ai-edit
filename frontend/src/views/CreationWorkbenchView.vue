<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onActivated, onMounted, ref, watch } from 'vue';
import {
  ArrowUp, BriefcaseBusiness, CheckCircle2, ChevronRight, Clapperboard, ClipboardCheck, RefreshCw,
  Files, Film, FolderOpen, Layers3, MessageSquare, Scissors, Settings2, Images,
  Mic, MessageSquareText, PanelsTopLeft, Sparkles,
} from 'lucide-vue-next';
import RedrawnArrow from '@/components/common/RedrawnArrow.vue';
import { CREATION_WORKFLOWS, type CreationWorkflow, type CreationWorkflowId } from '@/data/creation-workflows';
import { useAppStore } from '@/stores/app-state';
import { restoreSelectedSession, useAgentSessionStore } from '@/stores/agent-session-store';
import { useTaskStore } from '@/stores/task-store';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import AgentChatView from '@/views/AgentChatView.vue';
import { deriveCreationModelCapabilities } from '@/utils/creation-model-capabilities';
import { apiClient } from '@/services/api-client';
import { desktopBridge } from '@/services/desktop-bridge';
import RecentProjects from '@/components/agent/RecentProjects.vue';
import CreationGenerationPanel from '@/components/agent/CreationGenerationPanel.vue';
import ProjectCreationPanel from '@/components/agent/ProjectCreationPanel.vue';
import { useProjectSpaceStore } from '@/stores/project-space-store';

const CreationCanvasWorkspace = defineAsyncComponent(
  () => import('@/components/creation-canvas/CreationCanvasWorkspace.vue'),
);

const appStore = useAppStore();
const sessionStore = useAgentSessionStore();
const taskStore = useTaskStore();
const handoffStore = useCreationHandoffStore();
const projectSpaceStore = useProjectSpaceStore();
const modelHub = ref<import('@/types/api').ModelHub | null>(null);
const modelHubError = ref('');
let modelHubLoad: Promise<void> | null = null;
type GenerationPurpose = 'agent' | import('@/types/legacy').CreationGenerationUse;
const generationPurpose = ref<GenerationPurpose>('agent');
const generationPanel = ref<{ prepare(): Promise<void> } | null>(null);
const generationPanelBusy = ref(false);
const generationUse = computed(() => generationPurpose.value === 'agent' ? null : generationPurpose.value);
const canSubmitHomePrompt = computed(() => !submitting.value && !generationPanelBusy.value
  && (!generationUse.value || modelState(generationUse.value).options.some(option => option.configured)));
const modelUseLabels = [
  { use: 'chat', label: '对话' }, { use: 'vision', label: '看图' }, { use: 'image', label: '文生图' },
  { use: 'video_t2v', label: '文生视频' }, { use: 'video_i2v', label: '图生视频' },
  { use: 'video_r2v', label: '参考生视频' }, { use: 'tts', label: '配音' },
] as const satisfies readonly { use: import('@/types/api').ModelUse; label: string }[];
const referenceTarget = ref<HTMLElement | null>(null);
const projectPanel = ref<{ focusBrief(): Promise<void> } | null>(null);
const referenceDirty = ref(false);
const referenceCommitPending = ref(false);
const projectReferenceReady = ref(false);
const projectSubmitBlocked = computed(() => referenceDirty.value || referenceCommitPending.value);
const inlineAgent = ref<{
  submitPrompt(text: string): Promise<boolean>;
  openSpeechWorkspace(): void;
  focusPlan(): Promise<void>;
  focusContextTask(taskId: string): Promise<void>;
  focusConfirmations(): Promise<void>;
  openReferencePanel(): Promise<void>;
  focusMaterials(): Promise<void>;
} | null>(null);
const submitting = ref(false);
const submitError = ref('');
const selectingDirectory = ref(false);
const materialRoot = computed({ get: () => handoffStore.materialRoot, set: (value: string) => handoffStore.setCreationPreferences({ materialRoot: value }) });
const aspectRatio = computed({ get: () => handoffStore.aspectRatio, set: (value: '' | '9:16' | '16:9' | '1:1') => handoffStore.setCreationPreferences({ aspectRatio: value }) });
const targetDuration = computed({ get: () => handoffStore.targetDuration, set: (value: string) => handoffStore.setCreationPreferences({ targetDuration: value }) });
const researchWeb = computed({ get: () => handoffStore.researchWeb, set: (value: boolean) => handoffStore.setCreationPreferences({ researchWeb: value }) });
const prompt = computed({
  get: () => handoffStore.homeDraft,
  set: (text: string) => handoffStore.setHomeDraft(text),
});
const selectedWorkflow = ref<CreationWorkflow | null>(null);
const creationMode = computed({
  get: () => handoffStore.creationMode,
  set: (mode: 'generate' | 'canvas') => { handoffStore.creationMode = mode; },
});
const canvasMounted = ref(creationMode.value === 'canvas');
watch(creationMode, (mode) => {
  if (mode === 'canvas') canvasMounted.value = true;
}, { immediate: true, flush: 'sync' });
const restoringContext = ref(false);
let contextRestore: Promise<void> | null = null;

function restoreContext() {
  if (contextRestore) return contextRestore;
  restoringContext.value = true;
  contextRestore = restoreSelectedSession().then(() => {}).finally(() => {
    restoringContext.value = false;
    contextRestore = null;
  });
  return contextRestore;
}

const workflowIcons = {
  free: MessageSquareText, mix: Layers3, replicate: Film, drama: Clapperboard,
  avatar: Mic, refine: Scissors,
};
const plannedSteps: Partial<Record<CreationWorkflowId, readonly string[]>> = {
  drama: ['梗概与剧本', '角色、场景与分镜', '关键帧与视频片段', '预览与成片'],
  avatar: ['编辑文稿与分段', '核对配音模型与费用', '试听采纳音轨', '视频配音、字幕与导出'],
  refine: ['导入真人素材', '语音、停顿与段落识别', '逐项采纳剪辑建议', '字幕、包装与导出'],
};
const selectedSteps = computed(() => selectedWorkflow.value
  ? plannedSteps[selectedWorkflow.value.id] ?? [] : []);
const assets = computed(() => sessionStore.manifest.assets);
const currentPlan = computed(() => sessionStore.plan);
const lastUserMessage = computed(() => {
  const messages = sessionStore.messages.filter(item => item.role === 'user');
  return messages[messages.length - 1]?.text ?? '';
});
const projectTitle = computed(() => sessionStore.snapshot?.session.title || lastUserMessage.value);
const sessionTaskIds = computed(() => new Set([
  ...(sessionStore.snapshot?.watching_tasks ?? []),
  ...sessionStore.executionResults.map(item => item.task_id),
].filter(Boolean)));
const sessionTasks = computed(() => taskStore.taskList.filter(item => sessionTaskIds.value.has(item.task_id)));
const latestToolCard = computed(() => sessionStore.toolCards.at(-1) ?? null);
const toolStateLabels: Record<string, string> = {
  running: '进行中', ok: '已完成', failed: '失败', unknown: '状态待核对',
};
const taskStates: Record<string, string> = {
  queued: '排队中', running: '执行中', cancelling: '取消中',
  succeeded: '已完成', failed: '失败', cancelled: '已取消',
};
const sessionState = computed(() => {
  if (!sessionStore.sessionId) return '从一个想法开始';
  if (sessionStore.running) return '正在处理创作请求';
  if (sessionStore.pendingConfirmations.length) return '等待确认';
  if (sessionStore.taskActive) return '正在等待任务结果';
  if (sessionStore.snapshot?.project_busy || sessionStore.pendingOps > 0) return '当前创作有待完成操作';
  return '可继续创作';
});

const canvasStages = computed(() => [
  { id: 'assets', label: '素材', detail: `${assets.value.length} 项`, ready: assets.value.length > 0 },
  { id: 'analysis', label: '分析', detail: latestToolCard.value?.label || '等待素材核对', ready: Boolean(latestToolCard.value) },
  { id: 'plan', label: '脚本与分镜', detail: currentPlan.value ? `v${currentPlan.value.revision} · ${currentPlan.value.shots.length} 镜` : '等待创作方案', ready: Boolean(currentPlan.value) },
  { id: 'review', label: '人工审核', detail: sessionStore.pendingConfirmations.length ? `${sessionStore.pendingConfirmations.length} 项待确认` : '确认后继续', ready: sessionStore.pendingConfirmations.length > 0 },
  { id: 'output', label: '任务与输出', detail: `${sessionTaskIds.value.size} 项关联任务`, ready: sessionTaskIds.value.size > 0 },
]);
type CanvasStageId = (typeof canvasStages.value)[number]['id'];
let modelHubLoadedAt = 0;
let modelHubDirtyFromSettings = false;
watch(() => appStore.currentView, (view) => {
  if (view === 'settings') modelHubDirtyFromSettings = true;
});
onMounted(() => {
  void restoreContext();
  void refreshModelHub();
});
onActivated(() => {
  void restoreContext();
  if (modelHubDirtyFromSettings || !modelHub.value || Boolean(modelHubError.value) || Date.now() - modelHubLoadedAt > 15_000) {
    modelHubDirtyFromSettings = false;
    void refreshModelHub();
  }
});

function refreshModelHub(): Promise<void> {
  if (modelHubLoad) return modelHubLoad;
  modelHubError.value = '';
  modelHubLoad = apiClient.getModelHub()
    .then(value => { modelHub.value = value; modelHubLoadedAt = Date.now(); modelHubDirtyFromSettings = false; })
    .catch(error => { modelHubError.value = (error as Error).message || '模型配置读取失败'; })
    .finally(() => { modelHubLoad = null; });
  return modelHubLoad;
}

function modelState(use: import('@/types/api').ModelUse) {
  return deriveCreationModelCapabilities(modelHub.value, use);
}

function openWorkflow(workflow: CreationWorkflow) {
  if (workflow.id === 'free') { openConversation(); return; }
  if (workflow.status === 'available' && workflow.targetView) {
    appStore.currentView = workflow.targetView;
    return;
  }
  selectedWorkflow.value = selectedWorkflow.value?.id === workflow.id ? null : workflow;
}

function openConversation() { handoffStore.conversationOpen = true; }
async function ensureInlineAgent() {
  await nextTick();
  return inlineAgent.value;
}
async function focusInlinePlan() {
  openConversation();
  await ensureInlineAgent();
  await inlineAgent.value?.focusPlan();
}
async function focusInlineConfirmations() {
  openConversation();
  await ensureInlineAgent();
  await inlineAgent.value?.focusConfirmations();
}
async function focusInlineTask(taskId: string) {
  openConversation();
  await ensureInlineAgent();
  await inlineAgent.value?.focusContextTask(taskId);
}
async function openInlineReference() {
  openConversation();
  await ensureInlineAgent();
  await inlineAgent.value?.openReferencePanel();
}
async function openInlineMaterials() {
  openConversation();
  await ensureInlineAgent();
  await inlineAgent.value?.focusMaterials();
}
async function openCanvasStage(stage: CanvasStageId) {
  if (stage === 'assets') {
    appStore.currentView = 'assets';
    return;
  }
  if (stage === 'output') {
    appStore.currentView = 'tasks';
    return;
  }
  if (stage === 'plan') {
    await focusInlinePlan();
    return;
  }
  if (stage === 'review') {
    await focusInlineConfirmations();
    return;
  }
  await openInlineReference();
}
async function openCurrentProjectDetails() {
  if (!sessionStore.sessionId || projectSpaceStore.loading) return;
  projectSpaceStore.resetSelection();
  await projectSpaceStore.open(sessionStore.sessionId);
  if (projectSpaceStore.selected?.session_id === sessionStore.sessionId) appStore.currentView = 'projects';
}
async function openSpeechWorkspace() {
  openConversation();
  await ensureInlineAgent();
  inlineAgent.value?.openSpeechWorkspace();
}
function openWorkspace(workspace: 'story' | 'subtitle' | 'precut') {
  handoffStore.requestedWorkspace = workspace;
  openConversation();
}
function stagePrompt(text: string) {
  const body = text.trim();
  if (!body) return;
  if (!handoffStore.stagePrompt(body)) return;
  if (body === prompt.value.trim()) handoffStore.setHomeDraft('');
  openConversation();
}
async function submitPrompt() {
  const body = prompt.value.trim();
  if (!body || submitting.value) return;
  if (generationPurpose.value !== 'agent') {
    if (!canSubmitHomePrompt.value) {
      submitError.value = '请先在模型设置中配置所选用途。';
      return;
    }
    submitError.value = '';
    await nextTick();
    await generationPanel.value?.prepare();
    return;
  }
  const panel = projectPanel.value;
  if (sessionStore.sessionId && (!projectReferenceReady.value || projectSubmitBlocked.value)) {
    handoffStore.conversationOpen = false;
    submitError.value = projectSubmitBlocked.value
      ? '参考视频草稿尚未保存，请先完善并保存项目档案。'
      : '项目档案尚未读取完成，请在右侧档案中重试读取后发送。';
    if (panel && projectReferenceReady.value) await panel.focusBrief();
    return;
  }
  const duration = String(targetDuration.value).trim();
  if (duration && (!Number.isFinite(Number(duration)) || Number(duration) <= 0)) {
    submitError.value = '目标时长须为正数秒，或留空由方案决定。'; return;
  }
  submitting.value = true; submitError.value = ''; openConversation();
  try {
    await ensureInlineAgent();
    if (!inlineAgent.value) throw new Error('创作区尚未就绪，请稍后重试。');
    const sent = await inlineAgent.value.submitPrompt(body);
    if (sent && prompt.value.trim() === body) handoffStore.setHomeDraft('');
    if (!sent) submitError.value = '发送未完成，草稿已保留，可继续创作。';
  } catch (cause) { submitError.value = (cause as Error).message || '发送未完成，草稿已保留。'; }
  finally { submitting.value = false; }
}
function onGenerationSubmitted(sentPrompt: string) {
  if (prompt.value.trim() === sentPrompt) handoffStore.setHomeDraft('');
}
function onGenerationPurposeChanged(value: string) {
  if (generationPanelBusy.value) return;
  if (['agent', 'chat', 'image', 'video_t2v', 'video_i2v', 'video_r2v'].includes(value)) {
    generationPurpose.value = value as GenerationPurpose;
    submitError.value = '';
  }
}
async function pickMaterialRoot() {
  if (selectingDirectory.value) return;
  selectingDirectory.value = true;
  try { const directory = await desktopBridge.pickDirectory(); if (directory) handoffStore.setCreationPreferences({ materialRoot: directory }); }
  catch (cause) { submitError.value = (cause as Error).message || '选择素材目录失败。'; }
  finally { selectingDirectory.value = false; }
}

function onComposerKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    void submitPrompt();
  }
}

</script>

<template>
  <main class="creation-home" :class="{ 'conversation-open': handoffStore.conversationOpen }" data-testid="creation-workbench">
    <div v-show="!handoffStore.conversationOpen" class="workbench-inner" data-testid="creation-start">
      <header class="workbench-topbar">
        <nav class="creation-mode-tabs" aria-label="创作模式" role="tablist">
          <button type="button" role="tab" :aria-selected="creationMode === 'generate'"
            :class="{ active: creationMode === 'generate' }" data-testid="creation-mode-generate"
            @click="creationMode = 'generate'">
            <MessageSquareText :size="15" aria-hidden="true" />生成
          </button>
          <button type="button" role="tab" :aria-selected="creationMode === 'canvas'"
            :class="{ active: creationMode === 'canvas' }" data-testid="creation-mode-canvas"
            @click="creationMode = 'canvas'">
            <PanelsTopLeft :size="15" aria-hidden="true" />画布
          </button>
        </nav>
        <nav class="utility-nav" aria-label="快捷入口">
          <button class="utility-link" data-testid="open-direct-gen" @click="appStore.currentView = 'direct-gen'">
            <Sparkles :size="14" aria-hidden="true" /><span>快速生成</span>
          </button>
          <button class="utility-link" data-testid="open-assets" @click="appStore.currentView = 'assets'">
            <FolderOpen :size="14" aria-hidden="true" /><span>素材库</span>
          </button>
          <button class="utility-link" data-testid="open-tasks" @click="appStore.currentView = 'tasks'">
            <ClipboardCheck :size="14" aria-hidden="true" /><span>任务</span>
            <span v-if="taskStore.taskList.length" class="nav-count">{{ taskStore.taskList.length }}</span>
          </button>
          <button class="utility-link" data-testid="open-project-space" @click="appStore.currentView = 'projects'">
            <BriefcaseBusiness :size="14" aria-hidden="true" /><span>作品空间</span>
          </button>
          <button class="utility-link" data-testid="open-settings" @click="appStore.currentView = 'settings'">
            <Settings2 :size="14" aria-hidden="true" /><span>设置</span>
          </button>
        </nav>
      </header>

      <div v-if="creationMode === 'generate'" class="workbench-grid" data-testid="creation-mode-panel-generate" role="tabpanel">
        <div class="creation-main">
          <section class="composer-section" aria-labelledby="composer-title">
            <h1 id="composer-title">今天想剪一条什么视频？</h1>
            <form class="creation-composer" @submit.prevent="submitPrompt">
              <label class="sr-only" for="creation-prompt">描述创作目标</label>
              <textarea id="creation-prompt" v-model="prompt" data-testid="creation-prompt" rows="4" :disabled="generationPanelBusy"
                placeholder="例如：用已有图书素材做 3 条 20 秒带货短视频，开头突出适合的年级，结尾引导进直播间。"
                @keydown="onComposerKeydown" />
              <div class="composer-controls">
                <label class="chip-control generation-purpose-field">
                  <span class="chip-label">用途</span>
                  <select :value="generationPurpose" name="creation_purpose" data-testid="creation-purpose"
                    :disabled="generationPanelBusy" @change="onGenerationPurposeChanged(($event.target as HTMLSelectElement).value)">
                    <option value="agent">对话剪辑</option>
                    <option value="chat">单次文字生成</option>
                    <option value="image">文生图</option>
                    <option value="video_t2v">文生视频</option>
                    <option value="video_i2v">图生视频</option>
                    <option value="video_r2v">参考生视频</option>
                  </select>
                </label>
                <div v-show="generationPurpose === 'agent'" class="creation-preferences" data-testid="creation-preferences">
                  <label class="chip-control chip-dir">
                    <span class="chip-label">素材</span>
                    <input v-model="materialRoot" data-testid="creation-material-root" placeholder="粘贴或选择文件夹" />
                  </label>
                  <button type="button" class="chip-btn" data-testid="creation-pick-material-root" @click="pickMaterialRoot">
                    <FolderOpen :size="13" aria-hidden="true" />{{ selectingDirectory ? '选择中…' : '选目录' }}
                  </button>
                  <label class="chip-control">
                    <span class="chip-label">画幅</span>
                    <select v-model="aspectRatio" name="aspect_ratio" data-testid="creation-aspect-ratio">
                      <option value="">自动</option><option value="9:16">9:16</option><option value="16:9">16:9</option><option value="1:1">1:1</option>
                    </select>
                  </label>
                  <label class="chip-control chip-num">
                    <span class="chip-label">时长</span>
                    <input v-model="targetDuration" data-testid="creation-target-duration" type="number" min="0.1" step="0.1" placeholder="秒" />
                  </label>
                  <label class="chip-control preference-check">
                    <input v-model="researchWeb" data-testid="creation-research" type="checkbox" /><span>联网资料</span>
                  </label>
                </div>
              </div>
              <CreationGenerationPanel v-if="generationUse" ref="generationPanel" :hub="modelHub"
                :use="generationUse" :prompt="prompt"
                :active="appStore.currentView === 'creation-home' && !handoffStore.conversationOpen && creationMode === 'generate'"
                @settings="appStore.currentView = 'settings'"
                @submitted="onGenerationSubmitted" @busy="generationPanelBusy = $event" />
              <div v-show="generationPurpose === 'agent'" id="creation-reference-target" ref="referenceTarget" />
              <div class="composer-footer">
                <span class="composer-hint"><kbd>Ctrl</kbd> + <kbd>Enter</kbd>{{ generationPurpose === 'agent' ? ' 发送' : ' 核对模型与费用' }}</span>
                <button class="btn btn-primary composer-submit" type="submit" data-testid="start-creation" :disabled="!prompt.trim() || !canSubmitHomePrompt">
                  {{ submitting || generationPanelBusy ? '处理中…' : generationPurpose === 'agent' ? '发送' : generationPurpose === 'chat' ? '准备单次对话' : '核对参数与费用' }}<ArrowUp :size="15" aria-hidden="true" />
                </button>
              </div>
            </form>
            <p v-if="submitError" class="restore-error" role="alert" data-testid="creation-start-error">{{ submitError }}</p>
            <p v-if="handoffStore.draftStorageError" class="restore-error" role="status" data-testid="draft-storage-warning">{{ handoffStore.draftStorageError }}</p>
            <div class="prompt-examples" aria-label="快捷示例">
              <span>快速填入</span>
              <button v-for="workflow in CREATION_WORKFLOWS.filter(item => item.status === 'available')"
                :key="workflow.id" :data-testid="`prompt-example-${workflow.id}`" @click="prompt = workflow.prompt">
                {{ workflow.title }}<ChevronRight :size="12" aria-hidden="true" />
              </button>
            </div>
          </section>

          <section class="workflow-section" aria-labelledby="workflow-title">
            <div class="section-heading"><h2 id="workflow-title">常用剪辑方式</h2></div>
            <div class="workflow-grid">
              <button v-for="workflow in CREATION_WORKFLOWS" :key="workflow.id" class="workflow-card"
                :class="{ selected: selectedWorkflow?.id === workflow.id }"
                :data-testid="`workflow-${workflow.id}`" :data-status="workflow.status"
                :aria-expanded="workflow.status === 'planned' ? selectedWorkflow?.id === workflow.id : undefined"
                :aria-controls="workflow.status === 'planned' ? 'workflow-details' : undefined"
                @click="openWorkflow(workflow)">
                <div class="workflow-card-top">
                  <span class="workflow-icon"><component :is="workflowIcons[workflow.id]" :size="20" aria-hidden="true" /></span>
                  <span class="status-badge" :class="workflow.status">{{ workflow.status === 'available' ? '可开始' : workflow.id === 'avatar' ? '文稿与配音可用' : workflow.id === 'drama' ? '草稿可编辑' : '流程规划中' }}</span>
                </div>
                <h3>{{ workflow.title }}</h3><p>{{ workflow.description }}</p>
                <span class="workflow-action">{{ workflow.actionLabel }}<RedrawnArrow :size="13" /></span>
              </button>
            </div>
            <section v-if="selectedWorkflow" id="workflow-details" class="workflow-details" data-testid="workflow-details"
              :aria-label="`${selectedWorkflow.title}准备指南`">
              <div class="detail-heading"><div><h3>{{ selectedWorkflow.title }} · 创作准备</h3><p>整理目标、文稿与素材，在当前创作中细化方案。</p></div>
                <button v-if="selectedWorkflow.id === 'drama'" class="btn btn-primary" data-testid="open-story-workspace"
                  @click="openWorkspace('story')">编辑剧本与分镜</button>
                <button v-if="selectedWorkflow.id === 'avatar'" class="btn btn-primary" data-testid="open-speech-workspace"
                  @click="openSpeechWorkspace">编辑口播文稿与配音</button>
                <button v-if="selectedWorkflow.id === 'refine'" class="btn btn-primary" data-testid="open-subtitle-workspace"
                  @click="openWorkspace('subtitle')">编辑字幕与精剪</button>
                <button v-if="selectedWorkflow.id === 'refine'" class="btn btn-primary" data-testid="open-precut-workspace"
                  @click="openWorkspace('precut')">检测停顿并精剪</button>
                <button class="btn btn-secondary" data-testid="stage-workflow-prompt" @click="stagePrompt(selectedWorkflow.prompt)">
                  完善创作需求<RedrawnArrow :size="13" />
                </button>
              </div>
              <div class="detail-columns"><div><h4>准备条件</h4><ul><li v-for="requirement in selectedWorkflow.requirements" :key="requirement">{{ requirement }}</li></ul></div>
                <div><h4>创作步骤</h4><ol><li v-for="step in selectedSteps" :key="step">{{ step }}</li></ol></div>
              </div>
            </section>
          </section>
          <RecentProjects />
        </div>

        <aside class="context-panel" aria-labelledby="context-title">
          <section class="context-card current-session">
            <div class="context-heading"><h2 id="context-title">当前创作</h2><span class="session-state-dot" :class="{ active: sessionStore.sessionId }" /></div>
            <p class="session-state">{{ sessionState }}</p>
            <p v-if="latestToolCard" class="activity-summary" :class="latestToolCard.status" data-testid="latest-agent-step">
              <span>{{ latestToolCard.status === 'running' ? '当前步骤' : '最近步骤' }}</span>
              <strong>{{ latestToolCard.label }}</strong>
              <small>{{ toolStateLabels[latestToolCard.status] ?? '状态同步中' }}</small>
            </p>
            <p v-if="restoringContext" class="context-caption" role="status">正在恢复当前创作…</p>
            <p v-if="sessionStore.error" class="restore-error" role="status" data-testid="context-restore-error">{{ sessionStore.error }}</p>
            <template v-if="sessionStore.sessionId">
              <p class="session-id" data-testid="current-session-id" :title="sessionStore.sessionId">会话 {{ sessionStore.sessionId }}</p>
              <p v-if="lastUserMessage" class="last-message" data-testid="last-creation-prompt">{{ lastUserMessage }}</p>
            </template>
            <p v-else class="empty-context">输入目标开始，或从左侧打开历史作品。</p>
            <button class="btn btn-secondary continue-button" data-testid="continue-session" @click="openConversation">
              <MessageSquare :size="14" aria-hidden="true" />
              {{ sessionStore.pendingConfirmations.length ? '查看待确认' : '继续创作' }}<RedrawnArrow :size="13" />
            </button>

            <div class="context-stats-grid">
              <section class="stat-tile" data-testid="plan-summary">
                <div class="stat-tile-head"><Clapperboard :size="13" aria-hidden="true" /><span>方案</span></div>
                <strong v-if="currentPlan" class="stat-value">v{{ currentPlan.revision }}</strong>
                <strong v-else class="stat-value muted">—</strong>
                <small v-if="currentPlan">{{ currentPlan.shots.length }} 镜</small>
                <small v-else>待生成</small>
              </section>
              <section class="stat-tile" data-testid="asset-summary">
                <div class="stat-tile-head"><Files :size="13" aria-hidden="true" /><span>素材</span></div>
                <strong class="stat-value">{{ assets.length }}</strong>
                <small v-if="assets.length" :title="assets[0]?.name">{{ assets[0]?.name }}</small>
                <small v-else>未导入</small>
              </section>
              <section class="stat-tile" data-testid="task-summary">
                <div class="stat-tile-head"><ClipboardCheck :size="13" aria-hidden="true" /><span>任务</span></div>
                <strong class="stat-value">{{ sessionTaskIds.size }}</strong>
                <small v-if="sessionTasks.length">{{ taskStates[sessionTasks[0].state] ?? sessionTasks[0].state }}</small>
                <small v-else>无记录</small>
              </section>
              <section class="stat-tile" :class="{ alert: sessionStore.pendingConfirmations.length > 0 }" data-testid="confirmation-summary">
                <div class="stat-tile-head"><CheckCircle2 :size="13" aria-hidden="true" /><span>待确认</span></div>
                <strong class="stat-value">{{ sessionStore.pendingConfirmations.length }}</strong>
                <small>{{ sessionStore.pendingConfirmations.length ? '等待核对' : '无待办' }}</small>
              </section>
            </div>

            <ul v-if="assets.length || sessionTasks.length" class="compact-list detail-preview-list">
              <li v-for="asset in assets.slice(0, 2)" :key="asset.asset_id" :title="asset.name">{{ asset.name }}</li>
              <li v-for="task in sessionTasks.slice(0, 2)" :key="task.task_id" class="task-preview-row">
                <span :title="task.task_id">{{ task.task_id }}</span>
                <span class="task-status" :class="task.state">{{ taskStates[task.state] ?? task.state }}</span>
              </li>
            </ul>
          </section>

          <div class="context-card context-card-flush">
            <ProjectCreationPanel ref="projectPanel" compact :reference-target="referenceTarget"
              :active="appStore.currentView === 'creation-home' && !handoffStore.conversationOpen"
              @focus-plan="focusInlinePlan" @focus-confirmations="focusInlineConfirmations"
              @focus-task="focusInlineTask" @open-reference="openInlineReference" @open-materials="openInlineMaterials"
              @reference-dirty="referenceDirty = $event" @reference-save-pending="referenceCommitPending = $event"
              @reference-ready="projectReferenceReady = $event" />
          </div>

          <section class="context-card model-status" data-testid="creation-model-status">
            <div class="model-status-heading">
              <h3><Settings2 :size="14" aria-hidden="true" />模型通道</h3>
              <div class="model-status-actions">
                <button type="button" class="model-settings-link" data-testid="open-model-settings"
                  @click="appStore.currentView = 'settings'">配置模型</button>
                <button type="button" class="model-refresh" data-testid="refresh-model-hub" title="刷新模型配置"
                  aria-label="刷新模型配置" @click="refreshModelHub"><RefreshCw :size="13" aria-hidden="true" /></button>
              </div>
            </div>
            <p v-if="modelHubError" class="model-error" role="status" data-testid="model-hub-error">{{ modelHubError }}
              <button type="button" class="model-settings-link" data-testid="open-model-settings" @click="appStore.currentView = 'settings'">打开设置</button>
            </p>
            <p v-else-if="!modelHub" class="context-caption" role="status">读取模型配置中…</p>
            <ul v-else class="model-use-list">
              <li v-for="item in modelUseLabels" :key="item.use" :data-testid="`model-use-${item.use}`">
                <span class="model-dot" :class="{ configured: modelState(item.use).configured }" aria-hidden="true" />
                <span class="model-use-name">{{ item.label }}</span>
                <span v-if="modelState(item.use).assignment" class="model-assignment"
                  :title="`${modelState(item.use).assignment?.providerName} · ${modelState(item.use).assignment?.modelId}`">
                  {{ modelState(item.use).assignment?.modelId || modelState(item.use).assignment?.providerName }}
                </span>
                <span v-else class="model-unassigned">{{ modelState(item.use).reason }}</span>
                <span class="model-config-state" :class="{ configured: modelState(item.use).configured }">
                  {{ modelState(item.use).configured ? '已配置' : '待配置' }}
                </span>
              </li>
            </ul>
            <p v-if="modelHub" class="model-status-note">状态仅反映本地配置，连通性以实际调用返回为准。</p>
          </section>
        </aside>
      </div>
      <section v-if="canvasMounted" v-show="creationMode === 'canvas'" class="canvas-overview" data-testid="creation-mode-panel-canvas" role="tabpanel">
        <header class="canvas-overview-header">
          <div><h2>创作画布</h2></div>
          <button v-if="sessionStore.sessionId" class="btn btn-secondary" data-testid="canvas-open-current-project"
            :disabled="projectSpaceStore.loading" @click="openCurrentProjectDetails">打开当前作品</button>
        </header>
        <div class="canvas-stage" :class="{ 'has-project': sessionStore.sessionId }" data-testid="creation-canvas-stage">
          <div v-if="sessionStore.sessionId" class="canvas-project-node" data-testid="canvas-current-project">
            <span class="canvas-node-icon"><BriefcaseBusiness :size="16" aria-hidden="true" /></span>
            <div><strong>{{ projectTitle || '当前作品' }}</strong>
              <span>{{ sessionStore.manifest.assets.length }} 项素材 · {{ sessionStore.plan?.shots.length ?? 0 }} 个镜头</span></div>
            <span class="canvas-node-state"><span class="brand-dot" />当前版本</span>
          </div>
          <div class="canvas-connector" aria-hidden="true" />
          <section class="canvas-workflow-nodes" aria-label="创作阶段">
            <button v-for="(stage, index) in canvasStages" :key="stage.id" type="button"
              class="canvas-workflow-node" :class="{ ready: stage.ready }"
              :data-canvas-stage="stage.id" :data-testid="`canvas-stage-open-${stage.id}`"
              @click="openCanvasStage(stage.id)">
              <span class="canvas-stage-number">{{ String(index + 1).padStart(2, '0') }}</span>
              <span>{{ stage.label }}</span><span>{{ stage.detail }}</span>
              <span class="canvas-stage-status">{{ stage.ready ? '已有内容' : '待整理' }}</span>
            </button>
          </section>
          <CreationCanvasWorkspace
            v-if="sessionStore.sessionId"
            :session-id="sessionStore.sessionId"
            :project-title="projectTitle || '当前作品'"
            :assets="assets"
            :plan="currentPlan"
            :confirmation-ids="sessionStore.pendingConfirmations.map(item => item.confirmation_id)"
            :task-ids="[...sessionTaskIds]"
          />
          <div v-if="!sessionStore.sessionId" class="canvas-empty" data-testid="canvas-empty-state">
            <Images :size="19" aria-hidden="true" /><strong>先定一个创作目标</strong>
            <span>发送需求或选好素材后，作品、素材与镜头节点会自动出现在画布里。</span>
            <button type="button" class="btn btn-secondary" data-testid="canvas-back-to-generate"
              @click="creationMode = 'generate'">去写需求</button>
          </div>
        </div>
      </section>
    </div>
    <section v-show="handoffStore.conversationOpen" class="inline-conversation" data-testid="creation-conversation">
      <header class="conversation-toolbar"><button class="btn btn-secondary" data-testid="back-to-creation-start" @click="handoffStore.conversationOpen = false">返回创作起点</button><span>当前创作</span></header>
      <p v-if="submitError" class="restore-error" role="alert" data-testid="creation-submit-error">{{ submitError }}</p>
      <AgentChatView ref="inlineAgent" embedded :active="handoffStore.conversationOpen" />
    </section>
  </main>
</template>

<style scoped>
/* 非会话态交由 App.vue .content-viewport 统一单层滚动，彻底消除双滚动条 */
.creation-home { flex: 1 0 auto; min-height: 0; background: var(--bg-app); }
.creation-home.conversation-open { flex: 1 1 0; height: 100%; display: flex; flex-direction: column; overflow: hidden; }
.inline-conversation { display: flex; flex-direction: column; flex: 1; min-height: 0; padding: 14px 20px; gap: 10px; }
.conversation-toolbar { display: flex; align-items: center; gap: 12px; flex-shrink: 0; }
.conversation-toolbar span { color: var(--text-sub); font-size: 12px; }
@media (max-width: 680px) { .inline-conversation { padding: 12px; } }
.workbench-inner { max-width: 1320px; margin: 0 auto; padding: 4px 8px 40px; }

/* 单行极简顶栏：左分段开关，右极轻文字入口，彻底去掉重复大 Logo 与噪音 */
.workbench-topbar { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 22px; }
.creation-mode-tabs { display: inline-flex; align-items: center; gap: 2px; padding: 3px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface-alt); }
.creation-mode-tabs button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-width: 84px; min-height: 30px; padding: 0 12px; border: 0; border-radius: 7px; background: transparent; color: var(--text-sub); font: inherit; font-size: 12.5px; font-weight: 500; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui), box-shadow var(--dur-fast) var(--ease-ui); }
.creation-mode-tabs button:hover:not(.active) { color: var(--text-title); }
.creation-mode-tabs button.active { background: var(--surface); color: var(--text-hero); font-weight: 600; box-shadow: var(--shadow-sm); }
.creation-mode-tabs button:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }

.utility-nav { display: flex; align-items: center; gap: 2px; flex-wrap: wrap; }
.utility-link { display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 9px; border: 0; border-radius: var(--radius-md); background: transparent; color: var(--text-sub); font: inherit; font-size: 12px; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui); }
.utility-link:hover { background: var(--hover-bg); color: var(--text-title); }
.nav-count, .section-count { font-size: 10.5px; font-variant-numeric: tabular-nums; color: var(--text-sub); background: var(--surface-alt); border-radius: var(--radius-sm); padding: 1px 5px; }

.workflow-card-top, .section-heading, .context-heading, .detail-heading { display: flex; align-items: center; }

/* 主内容 + 轻量状态侧栏 */
.workbench-grid { display: grid; grid-template-columns: minmax(0, 1fr) 292px; align-items: start; gap: 24px; }
.creation-main { min-width: 0; }
.composer-section { width: 100%; padding: 6px 0 0; }
.brand-dot { width: 6px; height: 6px; border-radius: var(--radius-full); background: var(--brand); }
h1, h2, h3, h4 { color: var(--text-title); }
.composer-section h1 { font-size: 27px; font-weight: 650; letter-spacing: -0.02em; line-height: 1.28; color: var(--text-hero); }
.section-description { margin-top: 6px; color: var(--text-sub); font-size: 13px; }

/* 16px 圆角悬浮大输入舱 */
.creation-composer { margin-top: 16px; background: var(--surface); border: 1px solid var(--border); border-radius: 16px; overflow: hidden; box-shadow: var(--shadow-composer); transition: border-color var(--dur-base) var(--ease-ui), box-shadow var(--dur-base) var(--ease-ui); }
.creation-composer:focus-within { border-color: var(--border-light); box-shadow: 0 0 0 3px rgba(24, 24, 27, 0.05), var(--shadow-composer); }
.creation-composer textarea { display: block; width: 100%; min-height: 104px; resize: none; padding: 18px 20px 12px; font: inherit; font-size: 14.5px; line-height: 1.7; color: var(--text-hero); background: transparent; border: 0; outline: 0; user-select: text; }
.creation-composer textarea::placeholder { color: var(--text-muted); }

/* 轻芯片控制行：取代 4 层原始表单框 */
.composer-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 0 16px 12px; }
.creation-preferences { display: contents; }
.chip-control { display: inline-flex; align-items: center; gap: 5px; height: 30px; padding: 0 9px; border-radius: 8px; background: rgba(244, 245, 247, 0.78); border: 1px solid rgba(15, 23, 42, 0.055); color: var(--text-body); font-size: 12px; box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.7); transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui), box-shadow var(--dur-fast) var(--ease-ui); }
.chip-control:hover { background: rgba(235, 237, 240, 0.85); border-color: rgba(15, 23, 42, 0.10); }
.chip-control:focus-within { background: #ffffff; border-color: rgba(15, 23, 42, 0.22); box-shadow: 0 0 0 2.5px rgba(15, 23, 42, 0.05); }
.chip-label { color: var(--text-muted); font-size: 11.5px; white-space: nowrap; }
.chip-control select,
.chip-control input { border: 0; background: transparent; color: var(--text-title); font: inherit; font-size: 12px; outline: 0; min-width: 0; }
.chip-control select { padding-right: 4px; }
.chip-dir { flex: 1 1 160px; max-width: 240px; min-width: 130px; }
.chip-dir input { width: 100%; }
.chip-num { width: 84px; }
.chip-num input { width: 100%; font-variant-numeric: tabular-nums; }
.chip-btn { display: inline-flex; align-items: center; gap: 5px; height: 30px; padding: 0 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); color: var(--text-title); font: inherit; font-size: 12px; font-weight: 500; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui); }
.chip-btn:hover { background: var(--surface-alt); border-color: var(--border-light); }
.preference-check { cursor: pointer; gap: 6px; padding: 0 10px; }
.preference-check input { width: 13px; height: 13px; margin: 0; cursor: pointer; }

.composer-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 14px 12px 18px; border-top: 1px solid var(--border-subtle); background: #ffffff; }
.composer-hint { display: inline-flex; align-items: center; gap: 4px; color: var(--text-muted); font-size: 11.5px; }
.composer-hint kbd { display: inline-flex; align-items: center; padding: 1px 5px; border: 1px solid var(--border); border-radius: 4px; background: var(--surface); color: var(--text-sub); font-family: inherit; font-size: 10.5px; line-height: 1.4; }
.composer-submit { height: 34px; gap: 6px; padding: 0 16px; border-radius: 9px; font-weight: 550; }
.restore-error { margin-top: 8px; font-size: 12px; color: var(--danger-text); }

.prompt-examples { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 12px; color: var(--text-muted); font-size: 11.5px; }
.prompt-examples button { display: inline-flex; align-items: center; gap: 3px; background: var(--surface); color: var(--text-sub); border: 1px solid var(--border); border-radius: 999px; padding: 4px 10px; font: inherit; font-size: 11.5px; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui); }
.prompt-examples button:hover { background: var(--surface); border-color: var(--border-light); color: var(--text-hero); box-shadow: var(--shadow-sm); }

/* 流程卡：柔和浮雕 3×2 卡片，去掉僵硬底部分割线 */
.workflow-section { margin-top: 28px; }
.section-heading { justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.section-heading h2 { font-size: 14px; font-weight: 600; color: var(--text-title); }
.section-heading > span { color: var(--text-muted); font-size: 11.5px; }
.workflow-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.workflow-card { text-align: left; display: flex; flex-direction: column; min-width: 0; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-card); padding: 15px 16px 14px; color: var(--text-body); font: inherit; cursor: pointer; box-shadow: var(--shadow-sm); transition: border-color var(--dur-fast) var(--ease-ui), box-shadow var(--dur-base) var(--ease-ui), background-color var(--dur-fast) var(--ease-ui); }
.workflow-card:hover { border-color: var(--border-light); box-shadow: var(--shadow-card); }
.workflow-card.selected { border-color: var(--border-focus); box-shadow: 0 0 0 1px var(--border-focus), var(--shadow-card); }
.workflow-card-top { justify-content: space-between; gap: 8px; margin-bottom: 11px; }
.workflow-icon { display: grid; place-items: center; width: 32px; height: 32px; border-radius: 9px; background: var(--surface-alt); color: var(--text-title); transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui); }
.workflow-card:hover .workflow-icon { background: var(--primary); color: var(--primary-fg); }
.status-badge { font-size: 10.5px; padding: 2px 7px; border-radius: 999px; line-height: 1.5; white-space: nowrap; }
.status-badge.available { color: var(--success-text); background: var(--success-light); }
.status-badge.planned { color: var(--text-sub); background: var(--surface-alt); }
.workflow-card h3 { font-size: 13.5px; font-weight: 600; margin-bottom: 5px; color: var(--text-hero); }
.workflow-card p { font-size: 12px; line-height: 1.6; color: var(--text-sub); margin-bottom: 12px; }
.workflow-action { display: inline-flex; align-items: center; gap: 4px; margin-top: auto; font-size: 11.5px; font-weight: 500; color: var(--text-sub); transition: color var(--dur-fast) var(--ease-ui); }
.workflow-card:hover .workflow-action { color: var(--text-hero); }

.workflow-details { margin-top: 12px; padding: 18px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-card); box-shadow: var(--shadow-card); }
.detail-heading { justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.detail-heading h3 { font-size: 14px; }.detail-heading p { font-size: 12px; color: var(--text-sub); margin-top: 4px; }
.detail-columns { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; margin-top: 16px; }
.detail-columns h4 { font-size: 12px; font-weight: 600; margin-bottom: 8px; }
.detail-columns ul, .detail-columns ol { padding-left: 18px; color: var(--text-sub); font-size: 12px; line-height: 1.85; }

/* 右侧轻量分卡侧栏：告别一根长白柱子切 8 个空盒子 */
.context-panel { display: flex; flex-direction: column; gap: 12px; }
.context-card { padding: 15px 16px; border: 1px solid var(--border); border-radius: var(--radius-card); background: var(--surface); box-shadow: var(--shadow-sm); }
.context-card-flush { padding: 0; overflow: hidden; }
.context-heading { justify-content: space-between; }
.context-heading h2 { font-size: 13px; font-weight: 600; color: var(--text-hero); }
.session-state-dot { width: 7px; height: 7px; background: var(--border-light); border-radius: var(--radius-full); }
.session-state-dot.active { background: var(--success); box-shadow: 0 0 0 3px var(--success-light); }
.session-state { color: var(--text-title); font-size: 12.5px; font-weight: 500; margin-top: 10px; }
.session-id { font-size: 11px; color: var(--text-muted); margin-top: 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; user-select: text; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.activity-summary { display: grid; grid-template-columns: 1fr auto; gap: 2px 8px; margin-top: 10px; padding: 8px 10px; border-radius: var(--radius-md); background: var(--surface-alt); font-size: 10.5px; }
.activity-summary > span { color: var(--text-muted); }.activity-summary strong { grid-column: 1; overflow: hidden; color: var(--text-title); font-size: 11.5px; font-weight: 550; text-overflow: ellipsis; white-space: nowrap; }
.activity-summary small { grid-column: 2; grid-row: 2; align-self: center; color: var(--text-sub); font-size: 10.5px; }.activity-summary.running small { color: var(--warning-text); }.activity-summary.failed small { color: var(--danger-text); }.activity-summary.ok small { color: var(--success-text); }
.last-message { margin-top: 8px; color: var(--text-sub); font-size: 12px; line-height: 1.6; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
.empty-context { color: var(--text-muted); margin-top: 6px; font-size: 12px; line-height: 1.6; }
.continue-button { display: flex; width: 100%; margin-top: 12px; font-size: 12px; height: 32px; }
.continue-button svg:last-child { margin-left: auto; }

/* 2×2 紧凑状态概览格 */
.context-stats-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px; margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border-subtle); }
.stat-tile { display: flex; flex-direction: column; gap: 3px; padding: 8px 10px; border-radius: 9px; background: var(--surface-alt); min-width: 0; }
.stat-tile.alert { background: var(--warning-light); }
.stat-tile-head { display: flex; align-items: center; gap: 5px; font-size: 11px; color: var(--text-sub); }
.stat-value { font-size: 16px; font-weight: 650; color: var(--text-hero); line-height: 1.25; font-variant-numeric: tabular-nums; }
.stat-value.muted { color: var(--text-muted); }
.stat-tile small { font-size: 10.5px; color: var(--text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stat-tile.alert .stat-value, .stat-tile.alert small { color: var(--warning-text); }

.detail-preview-list { margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--border-subtle); }
.compact-list { list-style: none; color: var(--text-body); font-size: 11.5px; display: grid; gap: 4px; }
.compact-list li { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-preview-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.task-preview-row > span:first-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-status { color: var(--text-sub); flex-shrink: 0; font-size: 11px; }.task-status.running { color: var(--warning-text); }.task-status.failed { color: var(--danger-text); }.task-status.succeeded { color: var(--success-text); }

/* 模型通道紧凑卡 */
.model-status-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.model-status-heading h3 { display: flex; align-items: center; gap: 6px; margin: 0; color: var(--text-hero); font-size: 12.5px; font-weight: 600; white-space: nowrap; }
.model-status-actions { display: inline-flex; align-items: center; gap: 6px; }
.model-refresh { display: inline-flex; width: 26px; height: 26px; padding: 0; border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--text-muted); align-items: center; justify-content: center; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui); }
.model-refresh:hover { background: var(--hover-bg); color: var(--text-title); }
.model-use-list { display: grid; gap: 6px; margin: 10px 0 0; padding: 0; list-style: none; }
.model-use-list li { display: grid; grid-template-columns: 6px 58px minmax(0, 1fr) auto; align-items: center; gap: 6px; min-width: 0; font-size: 11px; }
.model-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--border-light); }
.model-dot.configured { background: var(--success); }
.model-use-name { color: var(--text-sub); }
.model-assignment, .model-unassigned { overflow: hidden; color: var(--text-title); text-overflow: ellipsis; white-space: nowrap; }
.model-unassigned { color: var(--text-muted); font-size: 10.5px; }
.model-config-state { color: var(--text-muted); white-space: nowrap; font-size: 10.5px; }
.model-config-state.configured { color: var(--success-text); }
.model-settings-link { padding: 2px 6px; border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--brand); font: inherit; font-size: 11.5px; font-weight: 500; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui); }
.model-settings-link:hover { background: var(--brand-soft); }
.model-error { margin-top: 8px; color: var(--danger-text); font-size: 11.5px; line-height: 1.5; overflow-wrap: anywhere; }
.model-status-note { margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--border-subtle); color: var(--text-muted); font-size: 10.5px; line-height: 1.45; }
.context-caption { color: var(--text-muted); font-size: 11.5px; line-height: 1.6; overflow-wrap: anywhere; margin-top: 8px; }

/* 画布模式容器 */
.canvas-overview { max-width: 1380px; min-height: 640px; margin: 0 auto; padding: 18px 22px; border: 1px solid var(--border); border-radius: var(--radius-card); background: var(--surface); box-shadow: var(--shadow-sm); }
.canvas-overview, .canvas-stage, .canvas-workflow-node, .canvas-empty, .canvas-project-node { min-width: 0; }
.canvas-overview-header { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.canvas-overview-header h2 { font-size: 17px; font-weight: 650; }
.canvas-overview-header p { margin-top: 4px; color: var(--text-sub); font-size: 12px; }
.canvas-stage { position: relative; display: flex; flex-direction: column; align-items: center; gap: 16px; min-height: 520px; margin-top: 16px; padding: 26px; overflow: hidden; border: 1px solid var(--border-subtle); border-radius: 10px; background-color: var(--bg-app); background-image: radial-gradient(var(--border-light) .8px, transparent .8px); background-size: 22px 22px; }
.canvas-stage.has-project { align-items: stretch; gap: 10px; padding: 14px; }
.canvas-stage.has-project .canvas-project-node { width: 100%; min-height: 50px; padding: 8px 12px; }
.canvas-stage.has-project .canvas-connector { display: none; }
.canvas-stage.has-project .canvas-workflow-nodes { grid-template-columns: repeat(5, minmax(0, 1fr)); width: 100%; gap: 8px; }
.canvas-stage.has-project .canvas-workflow-node { grid-template-columns: 24px minmax(0, 1fr) auto; min-height: 42px; padding: 7px 10px; gap: 4px 6px; }
.canvas-stage.has-project .canvas-workflow-node > span:nth-child(3) { grid-column: 2 / 4; grid-row: 2; font-size: 10px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.canvas-stage.has-project .canvas-workflow-node .canvas-stage-status { grid-column: 3; grid-row: 1; padding-left: 0; font-size: 10px; }
.canvas-stage.has-project .canvas-stage-number { width: 22px; height: 22px; font-size: 9px; }
@media (max-width: 960px) { .canvas-stage.has-project .canvas-workflow-nodes { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 520px) { .canvas-stage.has-project .canvas-workflow-nodes { grid-template-columns: 1fr; } }
.canvas-project-node, .canvas-workflow-node { position: relative; z-index: 1; display: grid; grid-template-columns: 32px minmax(0, 1fr) auto; align-items: center; gap: 10px; width: min(100%, 600px); min-height: 60px; padding: 10px 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); box-shadow: var(--shadow-sm); }
.canvas-node-icon { display: grid; place-items: center; width: 32px; height: 32px; border-radius: 8px; background: var(--surface-alt); color: var(--brand); }
.canvas-project-node > div, .canvas-workflow-node > span:nth-child(2) { display: grid; gap: 4px; min-width: 0; }
.canvas-project-node strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-title); font-size: 12.5px; font-weight: 600; }
.canvas-project-node > div > span, .canvas-node-state, .canvas-workflow-node > span:nth-child(3), .canvas-stage-status { color: var(--text-sub); font-size: 11px; }
.canvas-node-state { display: flex; align-items: center; gap: 7px; white-space: nowrap; }
.canvas-connector { width: 1px; height: 22px; background: var(--border-light); }
.canvas-workflow-nodes { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; width: min(100%, 850px); }
.canvas-workflow-node { grid-template-columns: 32px minmax(0, 1fr) minmax(0, 1fr) auto; gap: 10px; width: auto; color: inherit; font: inherit; text-align: left; cursor: pointer; transition: border-color var(--dur-fast) var(--ease-ui), box-shadow var(--dur-fast) var(--ease-ui); }
.canvas-workflow-node:hover { border-color: var(--border-focus); box-shadow: var(--shadow-md); }
.canvas-workflow-node:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.canvas-stage-number { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 50%; background: var(--surface-alt); color: var(--text-muted); font-size: 10px; font-variant-numeric: tabular-nums; }
.canvas-workflow-node > span:nth-child(2) { color: var(--text-title); font-size: 12px; font-weight: 600; }
.canvas-workflow-node.ready { border-color: var(--border-light); }
.canvas-stage-status { justify-self: end; padding-left: 4px; white-space: nowrap; }
.canvas-workflow-node.ready .canvas-stage-status { color: var(--success-text); }
.canvas-empty { display: grid; justify-items: center; gap: 10px; width: min(100%, 420px); margin: 38px auto 0; padding: 28px 22px; border: 1px dashed var(--border-light); border-radius: var(--radius-card); background: var(--surface); text-align: center; }
.canvas-empty > svg { color: var(--brand); }
.canvas-empty strong { color: var(--text-hero); font-size: 14px; }
.canvas-empty > span { max-width: 320px; color: var(--text-sub); font-size: 12.5px; line-height: 1.7; }
.canvas-empty button { margin-top: 6px; }

button:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }

@media (max-width: 1180px) {
  .workbench-inner { padding: 4px 4px 32px; }
  .workbench-grid { grid-template-columns: minmax(0, 1fr) 264px; gap: 18px; }
  .workflow-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .creation-composer textarea { min-height: 88px; padding: 14px 16px 10px; }
  .composer-section h1 { font-size: 24px; }
}
@media (max-width: 850px) {
  .workbench-topbar { flex-wrap: wrap; gap: 10px; margin-bottom: 16px; }
  .workbench-grid { grid-template-columns: minmax(0, 1fr); }
  .context-panel { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .current-session { grid-column: 1 / -1; }
  .section-heading > span { display: none; }
  .canvas-overview { min-height: 570px; padding: 16px; }
  .canvas-stage { min-height: 450px; padding: 18px; }
}
@media (max-width: 520px) {
  .workbench-inner { padding: 2px 2px 24px; }
  .workbench-topbar { gap: 8px; margin-bottom: 12px; }
  .utility-nav { width: 100%; justify-content: space-between; }
  .utility-link { padding: 0 5px; font-size: 11px; gap: 3px; }
  .creation-mode-tabs button { min-width: 78px; }
  .workflow-grid, .detail-columns, .context-panel, .canvas-workflow-nodes { grid-template-columns: minmax(0, 1fr); }
  .composer-section h1 { font-size: 20px; line-height: 1.3; }
  .section-description { margin-top: 4px; font-size: 12px; }
  .creation-composer { margin-top: 12px; border-radius: 12px; }
  .creation-composer textarea { min-height: 76px; max-height: 140px; resize: none; padding: 12px 14px 8px; font-size: 13.5px; line-height: 1.55; }
  .composer-controls { padding: 0 10px 10px; gap: 5px; }
  .chip-control { height: 28px; padding: 0 7px; font-size: 11px; }
  .chip-dir { flex: 1 1 100%; max-width: none; }
  .chip-num { width: 76px; }
  .composer-footer { padding: 8px 10px; }
  .composer-hint { font-size: 10.5px; }
  .composer-submit { min-width: 70px; height: 32px; padding: 0 12px; gap: 5px; }
  .prompt-examples { margin-top: 8px; gap: 5px; }
  .prompt-examples button { padding: 3px 8px; font-size: 10.5px; }
  .workflow-section { margin-top: 18px; }
  .workflow-card { padding: 12px; }
  .canvas-overview { padding: 12px; }
  .canvas-stage { min-height: 430px; padding: 12px; }
  .canvas-project-node, .canvas-workflow-node { grid-template-columns: 30px minmax(0, 1fr); gap: 8px; padding: 9px; }
  .canvas-project-node > div, .canvas-workflow-node > span:nth-child(2) { grid-column: 2; }
  .canvas-node-state, .canvas-workflow-node > span:nth-child(3), .canvas-stage-status { grid-column: 2; justify-self: start; }
  .canvas-workflow-node > span:nth-child(3) { overflow-wrap: anywhere; }
  .canvas-overview-header { align-items: flex-start; flex-direction: column; }
}
@media (prefers-reduced-motion: reduce) { .workflow-card { transition: none; } }
</style>
