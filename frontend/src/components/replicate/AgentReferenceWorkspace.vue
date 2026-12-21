<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue';
import { useReplicateStore } from '@/stores/replicate-store';
import { useVideoGenerationStore } from '@/stores/video-generation-store';
import ReferenceAnalysisPanel from './ReferenceAnalysisPanel.vue';
import ShotMappingEditor from './ShotMappingEditor.vue';
import { useTaskStore } from '@/stores/task-store';
import { useAnalysisStore } from '@/stores/analysis-store';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { ApiError } from '@/services/api-client';
import {
  CreationReferencePlanError, creationProjectApi, normalizeBrief, type CreationBrief,
} from '@/services/creation-project-api';

const VideoGeneration = defineAsyncComponent(() => import('@/views/ToolsView.vue'));
const TaskResult = defineAsyncComponent(() => import('@/views/TaskMonitorView.vue'));
const replicate = useReplicateStore();
const video = useVideoGenerationStore();
const tasks = useTaskStore();
const analysis = useAnalysisStore();
const agent = useAgentSessionStore();
const syncing = ref(false);
const syncError = ref('');
const projectBrief = ref<CreationBrief | null>(null);
const projectLoading = ref(false);
const projectError = ref('');
const planBusy = ref(false);
const planError = ref('');
const planStatus = ref('');
const replaceExistingPlan = ref(false);
let projectRequest = 0;
let planRequestId = '';
let planRequestKey = '';
async function syncAnalysis() {
  const id = analysis.currentMeta?.analysis_id;
  if (!id || syncing.value) return;
  syncing.value = true;
  syncError.value = '';
  try { await agent.callTool('observe_reference', { analysis_id: id }); }
  catch (error) { syncError.value = (error as Error).message; }
  finally { syncing.value = false; }
}
const showProjectBridge = computed(() => projectBrief.value?.content.workflow === 'replicate');
const briefReference = computed(() => projectBrief.value?.content.reference_asset_id.trim() || '');
const hasExistingPlan = computed(() => Boolean(agent.plan && agent.plan.session_id === agent.sessionId));
const referencesMatch = computed(() => Boolean(
  briefReference.value
  && replicate.referenceAssetId === briefReference.value
  && analysis.currentMeta?.reference_asset_id === briefReference.value
  && analysis.currentMeta?.analysis_id
));
const bridgeDisabled = computed(() => planBusy.value || projectLoading.value || !referencesMatch.value
  || (hasExistingPlan.value && !replaceExistingPlan.value));
const bridgeHint = computed(() => {
  if (projectLoading.value) return '正在读取项目档案…';
  if (!briefReference.value) return '项目档案尚未选择参考素材。';
  if (!analysis.currentMeta?.analysis_id) return '请先选择要采用的参考片拆解。';
  if (!referencesMatch.value) return '当前参考页与项目档案的参考素材不一致，请先切换到匹配的拆解。';
  if (hasExistingPlan.value && !replaceExistingPlan.value) return '已有项目方案，请勾选用当前映射创建新方案版本。';
  return '';
});

async function loadProjectBrief() {
  const sid = agent.sessionId;
  if (!sid) {
    projectBrief.value = null;
    return;
  }
  const token = ++projectRequest;
  projectLoading.value = true;
  projectError.value = '';
  try {
    const view = await creationProjectApi.getCreation(sid);
    if (token !== projectRequest || sid !== agent.sessionId) return;
    projectBrief.value = normalizeBrief(view.brief);
  } catch (error) {
    if (token === projectRequest && sid === agent.sessionId) {
      projectBrief.value = null;
      projectError.value = `读取项目档案失败：${(error as Error).message}`;
    }
  } finally {
    if (token === projectRequest) projectLoading.value = false;
  }
}

function isPlanConflict(error: unknown): boolean {
  if (error instanceof ApiError) {
    return error.status === 409 || error.status === 412
      || /CONFLICT|REVISION|CAS/i.test(error.code || '');
  }
  return error instanceof CreationReferencePlanError
    && /CONFLICT|REVISION|CAS/i.test(error.code);
}

async function adoptReferencePlan() {
  if (bridgeDisabled.value || planBusy.value) return;
  const sid = agent.sessionId;
  const brief = projectBrief.value;
  const analysisId = analysis.currentMeta?.analysis_id || '';
  const referenceAssetId = briefReference.value;
  if (!sid || !brief || !analysisId || !referenceAssetId) return;
  const key = JSON.stringify({
    sid, brief: brief.revision, plan: agent.plan?.revision ?? 0, analysisId, referenceAssetId,
    shots: replicate.shots, options: replicate.options, replace: replaceExistingPlan.value,
  });
  if (planRequestKey !== key || !planRequestId) {
    planRequestId = newRequestId();
    planRequestKey = key;
  }
  planBusy.value = true;
  planError.value = '';
  planStatus.value = '';
  try {
    const result = await creationProjectApi.createReferencePlan(sid, {
      analysis_id: analysisId,
      reference_asset_id: referenceAssetId,
      shots: replicate.shots.map(shot => ({ ...shot })),
      options: { ...replicate.options },
      base_plan_revision: agent.plan?.revision ?? 0,
      brief_revision: brief.revision,
      client_request_id: planRequestId,
      replace_existing_plan: replaceExistingPlan.value,
    });
    if (sid !== agent.sessionId) return;
    if (!result.ready) throw new Error('项目方案尚未就绪');
    planRequestId = '';
    planRequestKey = '';
    planStatus.value = '已进入流程预览，镜头映射已采用。';
    await agent.refresh();
    await agent.backfill();
  } catch (error) {
    if (sid !== agent.sessionId) return;
    if (isPlanConflict(error)) {
      planError.value = '当前方案版本已更新，请刷新后重试；当前镜头映射已保留。';
    } else {
      planError.value = `${(error as Error).message || '项目方案创建失败'}。当前镜头映射已保留，可重试。`;
    }
  } finally {
    planBusy.value = false;
  }
}

function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `reference-plan-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

const showVideo = computed(() => video.target?.returnView === 'agent-chat' || Boolean(video.pendingRequest || video.jobId));
const showTask = computed(() => tasks.activeTask?.type === 'replicate' &&
  tasks.activeTask.request?.inputs.reference_asset_id === replicate.referenceAssetId);
watch(() => agent.sessionId, () => {
  replaceExistingPlan.value = false;
  planError.value = '';
  planStatus.value = '';
  planRequestId = '';
  planRequestKey = '';
  void loadProjectBrief();
});
onMounted(() => {
  void replicate.restoreDraftAssets();
  void replicate.loadDefaultOutputDir();
  void loadProjectBrief();
});
</script>

<template>
  <div class="reference-workspace" data-testid="agent-reference-workspace">
    <h2>参考片逐镜复刻</h2>
    <p>确认拆解区间，采用到分镜表；逐镜生成并回填，核对映射后合成。</p>
    <ReferenceAnalysisPanel />
    <button v-if="analysis.currentResult" type="button" class="btn btn-secondary"
      data-testid="sync-reference-to-agent" :disabled="syncing" @click="syncAnalysis">
      {{ syncing ? '正在同步拆解…' : '将当前拆解同步到对话' }}
    </button>
    <p v-if="syncError" role="alert">{{ syncError }}</p>
    <p v-if="projectError" role="alert" data-testid="reference-plan-brief-error">{{ projectError }}</p>
    <section v-if="showProjectBridge" class="project-plan-bridge" data-testid="reference-plan-bridge">
      <div class="bridge-heading">
        <h3>项目方案</h3>
        <span>档案 v{{ projectBrief?.revision ?? 0 }}</span>
      </div>
      <p>把当前已确认、已采用的镜头映射交给项目创作流程。</p>
      <label v-if="hasExistingPlan" class="replace-check">
        <input v-model="replaceExistingPlan" type="checkbox" data-testid="reference-plan-replace-existing" />
        用当前映射创建新方案版本
      </label>
      <button type="button" class="btn btn-primary" data-testid="reference-plan-adopt"
        :disabled="bridgeDisabled" @click="adoptReferencePlan">
        {{ planBusy ? '正在创建方案…' : '采用镜头映射到项目方案' }}
      </button>
      <p v-if="bridgeHint" class="bridge-hint" data-testid="reference-plan-hint">{{ bridgeHint }}</p>
      <p v-if="planError" class="bridge-error" role="alert" data-testid="reference-plan-error">{{ planError }}</p>
      <p v-if="planStatus" class="bridge-ok" role="status" data-testid="reference-plan-status">{{ planStatus }}</p>
    </section>
    <ShotMappingEditor embedded />
    <VideoGeneration v-if="showVideo" video-only />
    <TaskResult v-if="showTask" detail-only />
  </div>
</template>

<style scoped>
.reference-workspace { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
h2 { font-size: 15px; margin: 0; }
p { font-size: 12px; color: var(--text-muted); margin: 0; }
.project-plan-bridge { display: flex; flex-direction: column; gap: 8px; min-width: 0; padding: 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-card); }
.bridge-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.bridge-heading h3 { margin: 0; color: var(--text-title); font-size: 12px; }
.bridge-heading span { color: var(--text-muted); font-size: 10px; }
.replace-check { display: flex; align-items: center; gap: 6px; color: var(--text-body); font-size: 11px; }
.replace-check input { flex-shrink: 0; }
.project-plan-bridge .btn { align-self: flex-start; max-width: 100%; }
.bridge-hint { font-size: 10px; line-height: 1.55; overflow-wrap: anywhere; }
.bridge-error { color: var(--danger-text, #b91c1c); font-size: 11px; line-height: 1.55; overflow-wrap: anywhere; }
.bridge-ok { color: var(--success-text, #15803d); font-size: 11px; line-height: 1.55; overflow-wrap: anywhere; }
</style>
