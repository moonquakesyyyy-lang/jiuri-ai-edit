<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import TaskListView from '@/components/tasks/TaskListView.vue';
import TaskDetailView from '@/components/tasks/TaskDetailView.vue';
import VideoPreviewModal from '@/components/common/VideoPreviewModal.vue';
import { apiClient } from '@/services/api-client';
import { useTaskStore } from '@/stores/task-store';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useAppStore } from '@/stores/app-state';
import { useProjectSpaceStore } from '@/stores/project-space-store';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import { useOutputDerivationStore, type PendingOutputDerivation } from '@/stores/output-derivation-store';
import { outputDerivationApi, type OutputDerivationPreparation, type OutputDerivationRequest,
  type OutputDerivationResult } from '@/services/output-derivation-api';
import { isSubmissionUncertain, workspaceErrorMessage } from '@/utils/workspace-errors';

const previewVideoUrl = ref('');
const previewPath = ref('');
const previewError = ref('');
const previewLoading = ref(false);
const isPreviewOpen = ref(false);
const props = defineProps<{ detailOnly?: boolean }>();
const taskStore = useTaskStore();
const sessionStore = useAgentSessionStore();
const appStore = useAppStore();
const projectSpace = useProjectSpaceStore();
const handoff = useCreationHandoffStore();
const derivations = useOutputDerivationStore();
const previewInitialTime = ref(0);
const deriveSelection = ref<{ taskId: string; outputIndex: number } | null>(null);
const deriveReplaceConfirmed = ref(false);
const deriveMessage = ref('');
const deriveOpeningProject = ref('');
const deriveProjectError = ref('');
const derivePrepared = ref<OutputDerivationPreparation | null>(null);
const deriveBaseRevision = ref<number | null>(null);
const deriveBusy = ref(false);
const derivePending = ref<{ body: string; result?: OutputDerivationResult } | null>(null);
let deriveGeneration = 0;
let previewGeneration = 0;
watch(() => taskStore.activeTaskId, handleClosePreview, { flush: 'sync' });
watch(() => taskStore.activeTaskId, () => closeDeriveDialog(), { flush: 'sync' });
onBeforeUnmount(handleClosePreview);
watch(() => sessionStore.sessionId, closeDeriveDialog, { flush: 'sync' });
watch(() => appStore.currentView, closeDeriveDialog, { flush: 'sync' });
onBeforeUnmount(closeDeriveDialog);

function closeDeriveDialog() {
  deriveGeneration++;
  deriveSelection.value = null;
  deriveReplaceConfirmed.value = false;
  deriveMessage.value = '';
  deriveOpeningProject.value = '';
  deriveProjectError.value = '';
  derivePrepared.value = null;
  deriveBaseRevision.value = null;
  deriveBusy.value = false;
  derivePending.value = null;
}

function openDeriveDialog(taskId: string, outputIndex: number) {
  const selectedTask = taskStore.taskMap[taskId];
  if (!Number.isSafeInteger(outputIndex) || outputIndex < 0
      || selectedTask?.task_id !== taskStore.activeTaskId || selectedTask.type !== 'mix'
      || selectedTask.state !== 'succeeded' || !selectedTask.result?.output_files?.[outputIndex]) return;
  closeDeriveDialog();
  deriveSelection.value = { taskId, outputIndex };
  derivePending.value = derivations.get(deriveKey()) ?? null;
}

const deriveTask = computed(() => deriveSelection.value
  ? taskStore.taskMap[deriveSelection.value.taskId] ?? null : null);
const deriveFile = computed(() => deriveSelection.value
  ? deriveTask.value?.result?.output_files?.[deriveSelection.value.outputIndex] ?? '' : '');
const activeSessionId = computed(() => sessionStore.sessionId || '');
const activePlanRevision = computed(() => {
  const snapshot = sessionStore.snapshot;
  if (!snapshot || snapshot.session.session_id !== activeSessionId.value) return null;
  const revision = snapshot.plan?.revision ?? snapshot.session.plan_revision;
  if (!Number.isSafeInteger(revision) || revision < 0
    || (snapshot.plan && snapshot.plan.session_id !== activeSessionId.value)) return null;
  return revision;
});
const activeSessionIsLinked = computed(() => Boolean(activeSessionId.value
  && deriveTask.value?.projects?.some(project => project.session_id === activeSessionId.value)));
watch(activePlanRevision, () => {
  if (!derivePending.value) {
    derivePrepared.value = null;
    deriveBaseRevision.value = null;
    deriveReplaceConfirmed.value = false;
  }
}, { flush: 'sync' });

function deriveKey() {
  return JSON.stringify([activeSessionId.value, deriveSelection.value?.taskId, deriveSelection.value?.outputIndex]);
}

function deriveIsCurrent(token: number, sessionId: string) {
  return token === deriveGeneration && Boolean(deriveSelection.value)
    && sessionId === activeSessionId.value && activeSessionIsLinked.value;
}

async function openLinkedDeriveProject(sessionId: string) {
  if (deriveOpeningProject.value || !deriveTask.value?.projects?.some(project => project.session_id === sessionId)) return;
  deriveOpeningProject.value = sessionId;
  deriveProjectError.value = '';
  const token = deriveGeneration;
  try {
    await projectSpace.open(sessionId);
    if (token !== deriveGeneration) return;
    if (projectSpace.error || projectSpace.selected?.session_id !== sessionId) {
      throw new Error(projectSpace.error || '关联作品详情未能加载。');
    }
    appStore.currentView = 'projects';
    closeDeriveDialog();
  } catch (error) {
    if (token === deriveGeneration) deriveProjectError.value = workspaceErrorMessage(error);
  } finally {
    if (token === deriveGeneration) deriveOpeningProject.value = '';
  }
}

async function prepareDeriveOutputPlan() {
  if (!deriveSelection.value || !activeSessionIsLinked.value || activePlanRevision.value === null
    || deriveBusy.value || derivePending.value) return;
  const token = ++deriveGeneration;
  const sessionId = activeSessionId.value;
  const revision = activePlanRevision.value;
  const selection = { parent_task_id: deriveSelection.value.taskId, output_index: deriveSelection.value.outputIndex };
  deriveBusy.value = true;
  deriveMessage.value = '';
  deriveReplaceConfirmed.value = false;
  try {
    const prepared = await outputDerivationApi.prepare(sessionId, selection);
    if (!deriveIsCurrent(token, sessionId)) return;
    if (activePlanRevision.value !== revision) throw new Error('当前方案已更新，请重新核验来源。');
    derivePrepared.value = prepared;
    deriveBaseRevision.value = revision;
  } catch (error) {
    if (deriveIsCurrent(token, sessionId)) deriveMessage.value = workspaceErrorMessage(error);
  } finally {
    if (token === deriveGeneration) deriveBusy.value = false;
  }
}

async function confirmDeriveOutputPlan() {
  if (!deriveSelection.value || !activeSessionIsLinked.value || deriveBusy.value) return;
  const sessionId = activeSessionId.value;
  const key = deriveKey();
  let pending: PendingOutputDerivation | undefined = derivations.get(key);
  if (!pending) {
    if (!derivePrepared.value || deriveBaseRevision.value === null
      || deriveBaseRevision.value !== activePlanRevision.value
      || (deriveBaseRevision.value > 0 && !deriveReplaceConfirmed.value)) return;
    const body: OutputDerivationRequest = {
      parent_task_id: deriveSelection.value.taskId,
      output_index: deriveSelection.value.outputIndex,
      source_version: derivePrepared.value.source_version,
      base_plan_revision: deriveBaseRevision.value,
      replace_existing_plan: deriveBaseRevision.value > 0 && deriveReplaceConfirmed.value,
      client_request_id: crypto.randomUUID(),
    };
    pending = derivations.remember(key, JSON.stringify(body));
  }
  derivePending.value = pending;
  const token = ++deriveGeneration;
  deriveBusy.value = true;
  deriveMessage.value = '';
  try {
    await derivations.submit(sessionId, pending);
    if (!deriveIsCurrent(token, sessionId)) return;
    derivePending.value = { ...pending };
    const result = pending.result!;
    await sessionStore.refresh();
    if (!deriveIsCurrent(token, sessionId)) return;
    const snapshot = sessionStore.snapshot;
    if (sessionStore.error || snapshot?.session.session_id !== sessionId
      || snapshot.plan?.session_id !== result.plan.session_id
      || snapshot.plan?.revision !== result.plan.revision
      || snapshot.session.plan_revision !== result.plan.revision
      || (result.plan.plan_id && snapshot.plan?.plan_id !== result.plan.plan_id)) {
      throw new Error(sessionStore.error || '派生方案已保存，当前作品方案版本尚未核对成功，请重试核对。');
    }
    derivations.forget(key, pending);
    handoff.conversationOpen = true;
    appStore.currentView = 'creation-home';
    closeDeriveDialog();
  } catch (error) {
    const status = (error as { status?: number })?.status;
    if (!pending.result && status !== 408 && status !== 429 && !isSubmissionUncertain(error)) {
      derivations.forget(key, pending);
    }
    if (!deriveIsCurrent(token, sessionId)) return;
    if (!derivations.get(key)) {
      derivePending.value = null;
      derivePrepared.value = null;
      deriveBaseRevision.value = null;
      deriveReplaceConfirmed.value = false;
      deriveMessage.value = workspaceErrorMessage(error);
    } else {
      deriveMessage.value = `${workspaceErrorMessage(error)} ${pending.result
        ? '点击“重试核对方案”刷新作品。' : '提交结果待核对，请使用原请求重试。'}`;
    }
  } finally {
    if (token === deriveGeneration) deriveBusy.value = false;
  }
}

/**
 * 成片路径是本机文件，<video> 直接用 file:// 会被浏览器拦下（黑屏、无提示）。
 * 这里换成后端签名流地址；拿不到就在弹窗里说清楚，并留「用系统播放器打开」。
 */
async function handlePreviewVideo(path: string, taskId: string, index: number, initialTime = 0) {
  if (!Number.isFinite(initialTime) || initialTime < 0) return;
  const token = ++previewGeneration;
  previewInitialTime.value = initialTime;
  previewPath.value = path;
  previewVideoUrl.value = '';
  previewError.value = '';
  previewLoading.value = true;
  isPreviewOpen.value = true;
  try {
    const url = await apiClient.getOutputMediaUrl(taskId, index);
    if (token !== previewGeneration) return;
    if (!url) previewError.value = '没拿到这条成片的播放地址，可以用系统播放器打开';
    previewVideoUrl.value = url;
  } catch (err) {
    if (token === previewGeneration) previewError.value = `读取播放地址失败：${(err as Error).message}`;
  } finally {
    if (token === previewGeneration) previewLoading.value = false;
  }
}

function handleClosePreview() {
  previewGeneration++;
  isPreviewOpen.value = false;
  previewVideoUrl.value = '';
  previewError.value = '';
  previewLoading.value = false;
  previewPath.value = '';
  previewInitialTime.value = 0;
}
</script>

<template>
  <div class="view-container">
    <div class="tasks-layout">
      <div v-if="!props.detailOnly" class="tasks-sidebar">
        <TaskListView />
      </div>
      <div class="tasks-main">
        <TaskDetailView @preview-video="handlePreviewVideo" @derive-output-plan="openDeriveDialog" />
      </div>
    </div>

    <div v-if="deriveSelection" class="derive-backdrop" data-testid="derive-output-plan-dialog" role="presentation"
      @click.self="closeDeriveDialog">
      <section class="derive-dialog" role="dialog" aria-modal="true" aria-labelledby="derive-title">
        <header><h2 id="derive-title">派生此条方案</h2>
          <button type="button" class="derive-close" aria-label="关闭派生方案" @click="closeDeriveDialog">×</button></header>
        <dl>
          <dt>父任务</dt><dd data-testid="derive-parent-task">{{ deriveSelection.taskId }}</dd>
          <dt>产物序号</dt><dd data-testid="derive-output-index">第 {{ deriveSelection.outputIndex + 1 }} 条</dd>
          <dt>产物</dt><dd data-testid="derive-output-name">{{ deriveFile.split(/[\\/]/).pop() }}</dd>
          <dt>当前作品</dt><dd data-testid="derive-current-session">{{ activeSessionId || '未选择作品' }}</dd>
          <dt>当前方案</dt><dd data-testid="derive-plan-revision">{{ activePlanRevision === null ? '版本未读取' : `v${activePlanRevision}` }}</dd>
        </dl>
        <div v-if="!activeSessionIsLinked" class="derive-notice" role="status" data-testid="derive-linked-project-required">
          当前作品未关联此任务。请先查看一个关联作品，再选择“派生此条方案”；不会自动切换作品。
        </div>
        <div v-if="deriveTask?.projects?.length" class="derive-project-links">
          <button v-for="project in deriveTask.projects" :key="project.session_id" type="button"
            class="btn btn-secondary btn-sm" :disabled="Boolean(deriveOpeningProject)"
            :data-testid="`derive-open-project-${project.session_id}`" @click="openLinkedDeriveProject(project.session_id)">
            {{ deriveOpeningProject === project.session_id ? '正在打开…' : `查看关联作品 ${project.title || project.session_id}` }}
          </button>
        </div>
        <p v-if="deriveProjectError" role="alert" data-testid="derive-project-error">{{ deriveProjectError }}</p>
        <dl v-if="derivePrepared" data-testid="derive-summary">
          <dt>实际镜头</dt><dd>{{ derivePrepared.summary.shots }} 镜 / {{ derivePrepared.summary.duration }} 秒</dd>
          <dt>画面规格</dt><dd>{{ derivePrepared.summary.width }} × {{ derivePrepared.summary.height }} / {{ derivePrepared.summary.fps }} fps</dd>
          <dt>成片 SHA256</dt><dd>{{ derivePrepared.summary.output_sha256 }}</dd>
        </dl>
        <p class="derive-notice" data-testid="derive-scope">
          按所选成片的实际镜头快照编辑，来源核验以本次读取的素材内容为准。可调整原素材的镜头时间，使用的素材限原方案来源。保存后进入镜头编辑，预览并确认制作一条独立新成片，原批次成片保留。
        </p>
        <label v-if="derivePrepared && (deriveBaseRevision ?? 0) > 0" class="derive-confirm-row">
          <input v-model="deriveReplaceConfirmed" data-testid="derive-replace-confirm" type="checkbox"
            :disabled="deriveBusy || Boolean(derivePending)" />
          确认替换当前作品的 v{{ deriveBaseRevision }} 方案
        </label>
        <p v-if="deriveMessage" role="status" data-testid="derive-status">{{ deriveMessage }}</p>
        <footer>
          <button type="button" class="btn btn-secondary btn-sm" @click="closeDeriveDialog">取消</button>
          <button v-if="!derivePrepared && !derivePending" type="button" class="btn btn-primary btn-sm" data-testid="derive-prepare-confirm"
            :disabled="!activeSessionIsLinked || activePlanRevision === null || deriveBusy"
            @click="prepareDeriveOutputPlan">{{ deriveBusy ? '正在核验来源…' : '核验来源并准备方案' }}</button>
          <button v-else type="button" class="btn btn-primary btn-sm" data-testid="derive-plan-confirm"
            :disabled="deriveBusy || !activeSessionIsLinked || (!derivePending && (deriveBaseRevision ?? 0) > 0 && !deriveReplaceConfirmed)"
            @click="confirmDeriveOutputPlan">{{ deriveBusy ? '正在核对方案…' : derivePending?.result ? '重试核对方案' : derivePending ? '使用原请求重试' : '保存方案并编辑镜头' }}</button>
        </footer>
      </section>
    </div>

    <!-- 产物视频预览弹窗 -->
    <VideoPreviewModal
      :is-open="isPreviewOpen"
      :asset="null"
      :video-url="previewVideoUrl"
      :file-path="previewPath"
      :loading="previewLoading"
      :error="previewError"
      :initial-time="previewInitialTime"
      @close="handleClosePreview"
    />
  </div>
</template>

<style scoped>
.view-container {
  height: 100%;
  display: flex;
  flex-direction: column;
}

.derive-backdrop { position: fixed; inset: 0; z-index: 1200; display: grid; place-items: center; padding: 20px; background: rgba(24, 24, 27, .42); }
.derive-dialog { width: min(520px, 100%); max-height: 90vh; overflow: auto; padding: 18px; background: var(--surface-card); color: var(--text-body); border: 1px solid var(--border-light); border-radius: var(--radius-md); box-shadow: 0 16px 48px rgb(0 0 0 / 24%); }
.derive-dialog header, .derive-dialog footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.derive-dialog h2 { margin: 0; font-size: 16px; }
.derive-close { width: 32px; height: 32px; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--surface-alt); color: inherit; cursor: pointer; }
.derive-dialog dl { display: grid; grid-template-columns: 95px minmax(0, 1fr); gap: 8px; margin: 16px 0; font-size: 12px; }
.derive-dialog dt { color: var(--text-muted); }
.derive-dialog dd { margin: 0; overflow-wrap: anywhere; }
.derive-notice { padding: 10px; border: 1px solid var(--border-subtle); background: var(--surface-alt); font-size: 12px; }
.derive-project-links { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.derive-confirm-row { display: flex; align-items: flex-start; gap: 8px; margin: 16px 0; font-size: 12px; }

.tasks-layout {
  display: flex;
  gap: 16px;
  height: 100%;
  min-height: 0;
}

.tasks-sidebar {
  height: 100%;
  flex: none;
}

.tasks-main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  height: 100%;
  overflow-y: auto;
}

@media (max-width: 1000px) {
  .view-container {
    overflow-y: auto;
  }

  .tasks-layout {
    flex-direction: column;
    height: auto;
    min-height: 100%;
    gap: 12px;
  }

  .tasks-sidebar {
    width: 100%;
    height: auto;
  }

  .tasks-main {
    width: 100%;
    height: auto;
    min-height: 320px;
    flex: none;
    overflow: visible;
  }
}
</style>
