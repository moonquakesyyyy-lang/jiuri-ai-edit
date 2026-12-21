<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue';
import { useTaskStore } from '@/stores/task-store';
import { useAppStore } from '@/stores/app-state';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import { useProjectSpaceStore } from '@/stores/project-space-store';
import { apiClient } from '@/services/api-client';
import LogViewer from './LogViewer.vue';
import OutputQualityCheck from './OutputQualityCheck.vue';
import {
  CheckCircle2,
  AlertCircle,
  XCircle,
  Clock,
  Loader2,
  FolderOpen,
  Play,
  RotateCcw,
  StopCircle,
  Film,
  Layers,
  Sparkles,
  FileVideo,
} from 'lucide-vue-next';

const emit = defineEmits<{
  (e: 'preview-video', path: string, taskId: string, index: number, initialTime?: number): void;
  (e: 'derive-output-plan', taskId: string, index: number): void;
}>();

const taskStore = useTaskStore();
const appStore = useAppStore();
const agentSession = useAgentSessionStore();
const creationHandoff = useCreationHandoffStore();
const space = useProjectSpaceStore();
const openingProject = ref('');
const projectError = ref('');
let projectGeneration = 0;

const task = computed(() => taskStore.activeTask);
watch(() => task.value?.task_id, () => {
  projectGeneration++; openingProject.value = ''; projectError.value = '';
}, { flush: 'sync' });
onBeforeUnmount(() => { projectGeneration++; });
async function viewProject(sessionId: string) {
  if (openingProject.value || !task.value?.projects?.some(project => project.session_id === sessionId)) return;
  const token = ++projectGeneration;
  const taskId = task.value.task_id;
  const view = appStore.currentView;
  openingProject.value = sessionId; projectError.value = '';
  try {
    await space.open(sessionId);
    if (token !== projectGeneration || task.value?.task_id !== taskId || appStore.currentView !== view) return;
    if (space.error) throw new Error(space.error);
    if (space.selected?.session_id !== sessionId) throw new Error('作品详情未能加载，请重试。');
    appStore.currentView = 'projects';
  } catch (cause) {
    if (token === projectGeneration) projectError.value = cause instanceof Error ? cause.message : '作品详情读取失败，请重试。';
  } finally {
    if (token === projectGeneration) openingProject.value = '';
  }
}
function previewInterval(taskId: string, index: number, start: number) {
  const filePath = task.value?.result?.output_files[index];
  if (task.value?.task_id !== taskId || !filePath || !Number.isFinite(start) || start < 0) return;
  emit('preview-video', filePath, taskId, index, start);
}

// 页头的提交时间：拿不到或解析不了就不显示，不拿当前时间顶替
const submittedAt = computed(() => {
  const d = new Date(task.value?.created_at ?? '');
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString('zh-CN', { hour12: false });
});
const logs = computed(() => taskStore.activeLogs);

const isCancelling = computed(() => {
  if (!task.value) return false;
  return task.value.state === 'cancelling' || taskStore.cancellingTasks.has(task.value.task_id);
});

const isRunning = computed(() => task.value?.state === 'running');
const isQueued = computed(() => task.value?.state === 'queued');
const isSucceeded = computed(() => task.value?.state === 'succeeded');
const isFailed = computed(() => task.value?.state === 'failed');
const isCancelled = computed(() => task.value?.state === 'cancelled');

const typeLabel = computed(() => {
  if (task.value?.type === 'mix') return '批量混剪';
  if (task.value?.type === 'replicate') return '逐镜复刻';
  if (task.value?.type === 'agent_plan') return 'Agent 规划';
  if (task.value?.type === 'hypit_replicate') return '爆款复刻（Hypit）';
  return '未知任务';
});

// 取消任务
async function handleCancel() {
  if (!task.value) return;
  await taskStore.cancelTask(task.value.task_id);
}

// 打开输出目录
async function handleOpenDir() {
  await taskStore.openOutputDir(task.value?.output_dir);
}

// 从任务冻结请求重跑，确保重试参数与原任务一致
async function handleRetry() {
  if (!task.value) return;
  try {
    const taskId = await taskStore.retryTask(task.value.task_id);
    if (!taskId) {
      appStore.addToast({
        type: 'error',
        title: '无法重新发起任务',
        message: '任务请求快照不存在或任务状态不允许重试',
      });
    }
  } catch (err) {
    appStore.addToast({
      type: 'error',
      title: '重新发起失败',
      message: (err as Error).message || '读取原任务参数失败',
    });
  }
}

const partialResume = computed(() => task.value?.partial_resume ?? null);
const partialResumeBusy = ref(false);

async function handleResumePartialMix() {
  if (!task.value || !partialResume.value || partialResumeBusy.value) return;
  partialResumeBusy.value = true;
  try {
    const snapshot = await apiClient.getTaskSnapshot(task.value.task_id);
    if (snapshot.task_id !== task.value.task_id || snapshot.state !== 'failed'
      || snapshot.error?.code !== 'E_INTERRUPTED' || !snapshot.partial_resume) {
      throw new Error('任务续做来源已变化，请刷新任务后重新核对。');
    }
    const project = (snapshot.projects || []).find(item => !item.archived);
    if (!project?.session_id) throw new Error('请先在作品空间恢复原作品，再继续剩余成片。');
    await space.open(project.session_id);
    if (space.error || space.selected?.session_id !== project.session_id) {
      throw new Error(space.error || '原作品详情未能加载。');
    }
    const opened = await agentSession.openProject(project.session_id, 'agent');
    if (!opened || agentSession.sessionId !== project.session_id) {
      throw new Error(agentSession.error || '原作品会话未能恢复。');
    }
    const result = await agentSession.callTool('retry_execution', { task_id: snapshot.task_id }) as {
      ok?: boolean;
      error?: { message?: string };
      result?: Record<string, any>;
    };
    const payload = result?.result;
    if (result?.ok !== true || payload?.requires_confirmation !== true
      || (payload.confirmation as { action?: string } | undefined)?.action !== 'retry_execution') {
      throw new Error(String(result?.error?.message || payload?.message || '续做确认未能准备。'));
    }
    await agentSession.refresh();
    if (agentSession.error || agentSession.snapshot?.session.session_id !== project.session_id
      || !agentSession.pendingConfirmations.some(item => item.confirmation_id ===
        (payload.confirmation as { confirmation_id: string }).confirmation_id)) {
      throw new Error(agentSession.error || '续做确认未能载入原作品，请刷新后核对。');
    }
    creationHandoff.conversationOpen = true;
    appStore.currentView = 'creation-home';
    await nextTick();
    document.querySelector<HTMLElement>('[data-testid="execution-confirmation"]')
      ?.querySelector<HTMLElement>('[data-testid="confirm-execution"]')?.focus({ preventScroll: true });
  } catch (error) {
    appStore.addToast({ type: 'error', title: '无法续做剩余成片', message: (error as Error).message });
  } finally {
    partialResumeBusy.value = false;
  }
}
</script>

<template>
  <div v-if="task" class="task-detail-container">
    <!-- 任务信息头 -->
    <div class="task-meta-header glass-card">
      <div class="header-main">
        <div class="type-tag" :class="`tag-${task.type}`">
          <Film v-if="task.type === 'mix'" :size="13" />
          <Layers v-else-if="task.type === 'replicate'" :size="13" />
          <Sparkles v-else :size="13" />
          <span>{{ typeLabel }}</span>
        </div>
        <h2 class="task-title">{{ task.task_id }}</h2>
        <span v-if="submittedAt" class="request-id" :title="`提交编号：${task.client_request_id}`">
          {{ submittedAt }} 提交
        </span>
      </div>

      <!-- 状态与操作按钮 -->
      <div class="header-actions">
        <!-- 取消操作 -->
        <button
          v-if="isRunning || isQueued || isCancelling"
          class="btn btn-danger btn-sm"
          :disabled="isCancelling"
          @click="handleCancel"
        >
          <Loader2 v-if="isCancelling" class="spin-icon" :size="14" />
          <StopCircle v-else :size="14" />
          <span>{{ isCancelling ? '正在取消中...' : '终止任务' }}</span>
        </button>

        <!-- 打开输出目录 -->
        <button
          v-if="isSucceeded"
          class="btn btn-secondary btn-sm"
          @click="handleOpenDir"
        >
          <FolderOpen :size="14" />
          <span>打开输出目录</span>
        </button>

        <!-- 重新发起 -->
        <button
          v-if="isFailed || isCancelled"
          class="btn btn-primary btn-sm"
          @click="handleRetry"
        >
          <RotateCcw :size="14" />
          <span>重新发起出片</span>
        </button>
      </div>
    </div>

    <section v-if="task.projects?.length" data-testid="task-linked-projects">
      <p>查看关联作品</p>
      <div class="header-actions">
        <button v-for="project in task.projects" :key="project.session_id" type="button"
          class="btn btn-secondary btn-sm" :data-testid="`task-project-${project.session_id}`"
          :disabled="Boolean(openingProject)" @click="viewProject(project.session_id)">
          {{ openingProject === project.session_id ? '读取中…' : project.title || project.session_id }}{{ project.archived ? '（已归档）' : '' }}
        </button>
      </div>
      <p v-if="projectError" role="alert" data-testid="task-project-error">{{ projectError }}</p>
    </section>

    <!-- 状态机进度监视看板 -->
    <div class="progress-dashboard glass-card">
      <!-- 状态时间线节点 -->
      <div class="state-stepper">
        <div class="step-node" :class="{ completed: isRunning || isSucceeded, current: isQueued }">
          <div class="node-circle"><Clock :size="12" /></div>
          <span class="node-text">已提交排队</span>
        </div>
        <div class="step-line" :class="{ filled: isRunning || isSucceeded }"></div>

        <div class="step-node" :class="{ completed: isSucceeded, current: isRunning }">
          <div class="node-circle"><Loader2 class="spin-icon" :size="12" /></div>
          <span class="node-text">渲染处理中</span>
        </div>
        <div class="step-line" :class="{ filled: isSucceeded }"></div>

        <div
          class="step-node"
          :class="{
            completed: isSucceeded,
            error: isFailed,
            cancelled: isCancelled || isCancelling,
            current: isSucceeded,
          }"
        >
          <div class="node-circle">
            <CheckCircle2 v-if="isSucceeded" :size="13" />
            <AlertCircle v-else-if="isFailed" :size="13" />
            <XCircle v-else-if="isCancelled || isCancelling" :size="13" />
            <Clock v-else :size="12" />
          </div>
          <span class="node-text">
            {{ isFailed ? '渲染失败' : isCancelled ? '任务已取消' : isCancelling ? '取消中' : '渲染完成' }}
          </span>
        </div>
      </div>

      <!-- 真实进度条与阶段 -->
      <div class="progress-info-row">
        <div class="stage-desc">
          <span class="stage-label">当前阶段：</span>
          <span class="stage-val">{{ task.stage || '等待引擎调度' }}</span>
        </div>
        <div class="percentage-val">
          <span v-if="task.progress !== null">{{ task.progress.toFixed(1) }}%</span>
          <span v-else class="indeterminate-text">计算进度中...</span>
        </div>
      </div>

      <div v-if="isQueued" class="queue-status" data-testid="task-queue-status">
        <Clock :size="14" />
        <span>当前排队第 {{ task.queue_position || 1 }} 位</span>
      </div>

      <!-- 进度条轨道 -->
      <div class="progress-bar-track">
        <div
          v-if="task.progress !== null"
          class="progress-bar-fill"
          :class="{
            'is-success': isSucceeded,
            'is-error': isFailed,
            'is-cancel': isCancelled || isCancelling,
          }"
          :style="{ width: `${Math.min(task.progress, 100)}%` }"
        ></div>
        <div v-else class="progress-bar-indeterminate"></div>
      </div>

      <!-- 错误原因详情展示 (若失败) -->
      <div v-if="task.error" class="error-detail-box">
        <AlertCircle :size="16" class="err-icon" />
        <div class="err-body">
          <div class="err-code">错误代码: {{ task.error.code }}</div>
          <div class="err-msg">{{ task.error.message }}</div>
          <div v-if="task.error.detail" class="err-detail">{{ task.error.detail }}</div>
        </div>
      </div>

      <section v-if="partialResume" class="partial-resume-box" data-testid="partial-mix-resume">
        <strong>已完成 {{ partialResume.completed_outputs.length }} / {{ partialResume.requested_outputs }} 条</strong>
        <span>保留已完成成片，继续生成剩余 {{ partialResume.remaining_output_indices.length }} 条。</span>
        <button class="btn btn-primary btn-sm" :disabled="partialResumeBusy"
          data-testid="resume-partial-mix" @click="handleResumePartialMix">
          <RotateCcw :size="14" />
          {{ partialResumeBusy ? '正在准备确认…' : '继续剩余成片' }}
        </button>
      </section>

      <!-- 产物列表 (若成功) -->
      <div v-if="task.result?.output_files?.length" class="output-files-box">
        <div class="box-title">
          <FileVideo :size="15" />
          <span>{{ task.result.partial ? '已完成产物' : '本次渲染生成产物' }} (共 {{ task.result.output_files.length }} 个成片)：</span>
        </div>
        <div class="files-list">
          <div
            v-for="(filePath, fIdx) in task.result.output_files"
            :key="fIdx"
            class="file-item"
          >
            <Film :size="14" class="film-ic" />
            <span class="file-name" :title="filePath">第 {{ fIdx + 1 }} 条 · {{ filePath.split(/[\\/]/).pop() }}</span>
            <span class="file-path" :title="filePath">{{ filePath }}</span>
            <button class="btn btn-ghost btn-xs" @click="emit('preview-video', filePath, task.task_id, fIdx)">
              <Play :size="12" />
              <span>播放预览</span>
            </button>
            <button class="btn btn-secondary btn-xs" @click="taskStore.revealOutputFile(filePath)">
              <FolderOpen :size="12" />
              <span>打开目录</span>
            </button>
            <button v-if="isSucceeded && task.type === 'mix'" class="btn btn-secondary btn-xs"
              :data-testid="`derive-output-plan-${fIdx}`" @click="emit('derive-output-plan', task.task_id, fIdx)">
              <Layers :size="12" />
              <span>派生此条方案</span>
            </button>
            <OutputQualityCheck v-if="isSucceeded" :task-id="task.task_id" :index="fIdx" @preview-interval="previewInterval" />
          </div>
        </div>
      </div>
    </div>

    <!-- 实时执行日志面板 -->
    <LogViewer :logs="logs" />
  </div>

  <div v-else class="empty-task-placeholder glass-card">
    <Clock :size="48" class="placeholder-icon" />
    <h3>未选择任何任务</h3>
    <p>请从左侧任务列表选择一项，或前往「批量混剪 / 逐镜复刻」提交新任务</p>
  </div>
</template>

<style scoped>
.task-detail-container {
  display: flex;
  flex-direction: column;
  gap: 16px;
  height: 100%;
  min-width: 0;
}

.task-meta-header {
  padding: 14px 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.header-main {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 240px;
  flex-wrap: wrap;
}

.type-tag {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  font-weight: 600;
  padding: 3px 8px;
  border-radius: var(--radius-pill);
}

.tag-mix { background: var(--primary-light); color: var(--primary-text); }
.tag-replicate { background: var(--primary-light); color: var(--primary-text); }
.tag-agent_plan { background: #dcfce7; color: #15803d; }

.task-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-hero);
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.request-id {
  font-size: 11px;
  color: var(--text-muted);
  overflow-wrap: anywhere;
}

.header-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.btn-sm {
  height: 32px;
  padding: 0 12px;
  font-size: 12px;
}

.btn-xs {
  height: 24px;
  padding: 0 8px;
  font-size: 11px;
}

.progress-dashboard {
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.state-stepper {
  display: flex;
  align-items: center;
  justify-content: space-between;
  max-width: 480px;
  margin: 0 auto 10px;
  width: 100%;
}

.step-node {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}

.node-circle {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: var(--surface-alt);
  border: 1px solid var(--border-light);
  color: var(--text-muted);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: all 0.2s ease;
}

.node-text {
  font-size: 11px;
  color: var(--text-muted);
}

.step-node.completed .node-circle {
  background: var(--primary);
  border-color: var(--primary);
  color: #ffffff;
}
.step-node.completed .node-text {
  color: var(--primary);
  font-weight: 600;
}

.step-node.current .node-circle {
  border-color: var(--primary);
  box-shadow: 0 0 0 3px var(--primary-glow);
  color: var(--primary);
}

.step-node.error .node-circle {
  background: var(--danger);
  border-color: var(--danger);
  color: #ffffff;
}
.step-node.error .node-text {
  color: var(--danger);
}

.step-node.cancelled .node-circle {
  background: var(--warning);
  border-color: var(--warning);
  color: #ffffff;
}

.step-line {
  flex: 1;
  height: 2px;
  background: var(--border-light);
  margin: 0 10px;
  margin-bottom: 16px;
  transition: background 0.3s ease;
}

.step-line.filled {
  background: var(--primary);
}

.progress-info-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
}

.stage-label {
  color: var(--text-muted);
}

.stage-val {
  font-weight: 600;
  color: var(--text-hero);
}

.percentage-val {
  font-weight: 700;
  font-size: 15px;
  color: var(--primary);
}

.indeterminate-text {
  font-size: 12px;
  color: var(--text-muted);
}

.progress-bar-track {
  width: 100%;
  height: 8px;
  border-radius: 4px;
  background: var(--surface-alt);
  overflow: hidden;
  position: relative;
}

.progress-bar-fill {
  height: 100%;
  background: var(--primary);
  border-radius: 4px;
  transition: width 0.3s cubic-bezier(0.16, 1, 0.3, 1);
}

.progress-bar-fill.is-success {
  background: var(--success);
}

.progress-bar-fill.is-error {
  background: var(--danger);
}

.progress-bar-fill.is-cancel {
  background: var(--warning);
}

.progress-bar-indeterminate {
  width: 40%;
  height: 100%;
  background: var(--primary);
  border-radius: 4px;
  position: absolute;
  animation: indeterminate-move 1.5s infinite linear;
}

@keyframes indeterminate-move {
  0% { left: -40%; }
  100% { left: 100%; }
}

.error-detail-box {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  color: var(--danger-text);
  font-size: 12px;
  min-width: 0;
  overflow-wrap: anywhere;
}

.queue-status {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  border: 1px solid var(--border-subtle);
  background: var(--surface-alt);
  color: var(--text-sub);
  font-size: 12px;
}

.err-body,
.err-code,
.err-msg {
  min-width: 0;
  overflow-wrap: anywhere;
}

.err-detail {
  margin-top: 4px;
  color: var(--text-muted);
  font-size: 11px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.err-icon {
  flex-shrink: 0;
  margin-top: 1px;
}

.err-code {
  font-weight: 600;
  margin-bottom: 2px;
}

.output-files-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-radius: var(--radius-md);
  background: var(--success-light);
  border: 1px solid var(--success-border);
  min-width: 0;
}

.box-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--success-text);
  min-width: 0;
  flex-wrap: wrap;
}

.files-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.file-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
  min-width: 0;
  flex-wrap: wrap;
}

.film-ic {
  color: var(--success);
}

.file-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-hero);
  white-space: nowrap;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}

.file-path {
  font-size: 11px;
  color: var(--text-muted);
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.empty-task-placeholder {
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--text-muted);
  text-align: center;
  padding: 40px;
  min-width: 0;
  overflow-wrap: anywhere;
}

.placeholder-icon {
  opacity: 0.4;
}

.spin-icon {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
