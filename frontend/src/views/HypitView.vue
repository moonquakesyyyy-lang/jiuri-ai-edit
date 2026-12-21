<script setup lang="ts">
/**
 * 爆款复刻（Hypit 工程级复刻）——任务上下文驱动版。
 *
 * 这一版修复三件事（对应任务书 UX-03 / UX-04 / UX-05 / UX-06）：
 *  1) **每个请求都带业务上下文**：task_id 必填，preflight/approve/submit/observe/sync-local
 *     的 ref 只能用上一步真实回执里签发的值，页面不允许"手动跳过门禁"。
 *  2) **不再让用户填 JSON**：五步门禁改成业务表单，右侧显示真实请求体（只读、可复制）
 *     供专家核对；没有发出去的请求，不显示假的成功结果。
 *  3) **执行开关说人话**：`execution_enabled` 只读展示成「执行已开启/未开启 + 原因」，
 *     页面不会自动打开它，也不会因为 Agent 开关而冒充已开启。
 *
 * 运行时缺失时后端会如实报错，这里原样展示，不做"失败也当成功"的兜底。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import {
  AlertCircle,
  Boxes,
  Download,
  Eye,
  FileCode,
  FolderOpen,
  Loader2,
  Package,
  Play,
  RefreshCw,
  Send,
  ShieldCheck,
  XCircle,
  Zap,
  ArrowLeft,
} from 'lucide-vue-next';
import { legacyApi } from '@/services/legacy-api';
import { apiClient } from '@/services/api-client';
import { useAppStore } from '@/stores/app-state';
import type { AgentTaskSummary } from '@/types/legacy';

// 本页是「爆款复刻」的专家模式，入口在 ReplicateView；返回按钮回到那里
const appStore = useAppStore();
const props = defineProps<{ taskId?: string }>();
const emit = defineEmits<{ (e: 'close'): void }>();
function backToReplicate() {
  if (props.taskId) emit('close');
  else appStore.currentView = 'replicate';
}

type Payload = Record<string, unknown>;
type StepKey = 'preflight' | 'approve' | 'submit' | 'observe' | 'syncLocal';

function text(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value === null || value === undefined) return '';
  return String(value);
}

/** 只从真实回执里取 ref；取不到就返回空串，绝不拼一个看起来像的假 ref。 */
function pick(source: Payload | null | undefined, ...keys: string[]): string {
  if (!source) return '';
  for (const key of keys) {
    const value = source[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

// ---------------- 任务上下文 ----------------
const tasks = ref<AgentTaskSummary[]>([]);
const tasksLoading = ref(false);
const tasksError = ref('');
const selectedTaskId = ref('');

// ---------------- 制作环境（只读） ----------------
const envLoading = ref(false);
const envError = ref('');
const gateStatus = ref<Payload | null>(null);
const execStatus = ref<Payload | null>(null);

// ---------------- 工程内容 ----------------
const files = ref<Payload[]>([]);
const filesError = ref('');
const templates = ref<Payload[]>([]);
const templatesError = ref('');
const selectedTemplateId = ref('');
const templateDetail = ref<Payload | null>(null);
const templateError = ref('');
const templateLoading = ref(false);

// ---------------- 门禁引用链（只由服务端签发） ----------------
const draftId = ref('draft_001');
const draftRef = ref('');
const draftError = ref('');
const draftLoading = ref(false);
const preflightRef = ref('');
const approvalRef = ref('');
const operationRef = ref('');

const busy = ref<Record<StepKey, boolean>>({
  preflight: false,
  approve: false,
  submit: false,
  observe: false,
  syncLocal: false,
});
const stepResult = ref<Record<StepKey, Payload | null>>({
  preflight: null,
  approve: null,
  submit: null,
  observe: null,
  syncLocal: null,
});
const stepError = ref<Record<StepKey, string>>({
  preflight: '',
  approve: '',
  submit: '',
  observe: '',
  syncLocal: '',
});

// ---------------- 产物 ----------------
const artifacts = ref<Payload[]>([]);
const artifactsError = ref('');
const artifactsLoading = ref(false);
const artifactUrl = ref('');
const artifactError = ref('');
const artifactName = ref('');

const hasTask = computed(() => Boolean(selectedTaskId.value));
const gateEnabled = computed(() => execStatus.value?.enabled === true);
const readingTask = ref(false);
const inFlight = computed(() => readingTask.value || draftLoading.value || templateLoading.value || Object.values(busy.value).some(Boolean));
const gateReason = computed(
  () =>
    pick(execStatus.value, 'reason_text', 'reason', 'detail') ||
    pick(gateStatus.value, 'reason_text', 'reason') ||
    '引擎未返回原因'
);
const gateMode = computed(
  () => pick(execStatus.value, 'execution_mode', 'mode') || pick(gateStatus.value, 'execution_mode') || '未提供'
);

const steps = computed(() => [
  {
    key: 'preflight' as StepKey,
    title: '1. 预检',
    desc: '校验工程、运行时与草稿引用，给出可执行性结论。',
    need: draftRef.value ? `draft_ref = ${draftRef.value}` : '缺少 draft_ref：先做草稿校验',
    ready: Boolean(draftRef.value),
  },
  {
    key: 'approve' as StepKey,
    title: '2. 审批',
    desc: '用预检回执签发审批凭证。',
    need: preflightRef.value ? `preflight_ref = ${preflightRef.value}` : '缺少 preflight_ref：先通过预检',
    ready: Boolean(preflightRef.value),
  },
  {
    key: 'submit' as StepKey,
    title: '3. 提交',
    desc: '用审批凭证提交真实执行任务。',
    need: approvalRef.value ? `approval_ref = ${approvalRef.value}` : '缺少 approval_ref：先完成审批',
    ready: Boolean(approvalRef.value),
  },
  {
    key: 'observe' as StepKey,
    title: '4. 观察',
    desc: '只读查询执行进度与终态。',
    need: operationRef.value ? `operation_ref = ${operationRef.value}` : '缺少 operation_ref：先提交执行',
    ready: Boolean(operationRef.value),
  },
  {
    key: 'syncLocal' as StepKey,
    title: '5. 回传本地',
    desc: '本地模式执行时产物本来就在本机，这里做的是回传/落盘核对，不是"从云端下载"。',
    need: operationRef.value ? `operation_ref = ${operationRef.value}` : '缺少 operation_ref：先提交执行',
    ready: Boolean(operationRef.value),
  },
]);

/** 专家视图：把真实会发出去的请求体摊开（只读，不能改成别的任务）。 */
const requestPreview = computed(() => {
  const build = (body: Payload) => JSON.stringify(body, null, 2);
  return {
    preflight: build({ task_id: selectedTaskId.value, draft_ref: draftRef.value }),
    approve: build({ task_id: selectedTaskId.value, preflight_ref: preflightRef.value }),
    submit: build({ task_id: selectedTaskId.value, approval_ref: approvalRef.value }),
    observe: build({ task_id: selectedTaskId.value, operation_ref: operationRef.value }),
    syncLocal: build({ task_id: selectedTaskId.value, operation_ref: operationRef.value }),
  } as Record<StepKey, string>;
});

function resetChain() {
  draftRef.value = '';
  preflightRef.value = '';
  approvalRef.value = '';
  operationRef.value = '';
  artifacts.value = [];
  if (artifactUrl.value) URL.revokeObjectURL(artifactUrl.value);
  artifactUrl.value = '';
  artifactName.value = '';
  artifactError.value = '';
  (Object.keys(stepResult.value) as StepKey[]).forEach((key) => {
    stepResult.value[key] = null;
    stepError.value[key] = '';
  });
}

async function refreshTasks() {
  tasksLoading.value = true;
  tasksError.value = '';
  try {
    const res = await legacyApi.listAgentTasks(50);
    tasks.value = res.tasks || [];
    if (!selectedTaskId.value && tasks.value.length) {
      await selectTask(pick(tasks.value[0] as Payload, 'task_id', 'id'));
    }
  } catch (err) {
    tasks.value = [];
    tasksError.value = (err as Error).message;
  } finally {
    tasksLoading.value = false;
  }
}

async function selectTask(taskId: string) {
  if (inFlight.value || (props.taskId && taskId !== props.taskId)) return;
  const id = text(taskId).trim();
  selectedTaskId.value = id;
  resetChain();
  execStatus.value = null;
  files.value = [];
  templates.value = [];
  selectedTemplateId.value = '';
  templateDetail.value = null;
  if (!id) return;
  readingTask.value = true;
  try { await Promise.all([loadExecStatus(), loadProject(), loadTemplates()]); }
  finally { readingTask.value = false; }
}

async function checkEnvironment() {
  envLoading.value = true;
  envError.value = '';
  try {
    gateStatus.value = (await apiClient.getHypitStatus()) as unknown as Payload;
    if (hasTask.value && !readingTask.value) await loadExecStatus();
  } catch (err) {
    envError.value = (err as Error).message;
  } finally {
    envLoading.value = false;
  }
}

async function loadExecStatus() {
  if (!hasTask.value) return;
  const id = selectedTaskId.value;
  try {
    const status = await legacyApi.hypitExecutionStatus(id);
    if (id === selectedTaskId.value) execStatus.value = status;
  } catch (err) {
    if (id !== selectedTaskId.value) return;
    execStatus.value = null;
    envError.value = (err as Error).message;
  }
}

async function loadProject() {
  if (!hasTask.value) return;
  filesError.value = '';
  try {
    const res = await legacyApi.hypitProjectFiles(selectedTaskId.value);
    files.value = (res.files || []) as Payload[];
  } catch (err) {
    files.value = [];
    filesError.value = (err as Error).message;
  }
}

async function loadTemplates() {
  if (!hasTask.value) return;
  templatesError.value = '';
  try {
    const res = await legacyApi.hypitTemplates(selectedTaskId.value);
    templates.value = (res.templates || []) as Payload[];
  } catch (err) {
    templates.value = [];
    templatesError.value = (err as Error).message;
  }
}

async function pickTemplate(templateId: string) {
  if (inFlight.value) return;
  selectedTemplateId.value = templateId;
  templateDetail.value = null;
  templateError.value = '';
  if (!templateId || !hasTask.value) return;
  templateLoading.value = true;
  try {
    const response = await legacyApi.hypitProjectTemplate(selectedTaskId.value, templateId);
    templateDetail.value = response.template as Payload | null;
  } catch (err) {
    templateError.value = (err as Error).message;
  } finally {
    templateLoading.value = false;
  }
}

/** 草稿校验：bundle 只能来自真实模板响应；发布成功才拿到服务端派生的 draft_ref。 */
async function createDraftRef() {
  draftError.value = '';
  if (!hasTask.value) {
    draftError.value = '先选择任务：草稿校验按 task 授权，没有 task_id 会直接被拒。';
    return;
  }
  const bundle = (templateDetail.value?.bundle as Payload | undefined) || null;
  if (!bundle) {
    draftError.value = '模板响应里没有 bundle 字段：需要在 authoring 层生成草稿文件后再校验，'
      + '本页不会凭空拼一个 bundle 去骗过门禁。';
    return;
  }
  draftLoading.value = true;
  draftRef.value = '';
  preflightRef.value = '';
  approvalRef.value = '';
  try {
    const raw = await apiClient.requestLegacy<Payload>('/hypit/drafts/validate', {
      method: 'POST',
      body: JSON.stringify({
        task_id: selectedTaskId.value,
        draft_id: draftId.value.trim(),
        bundle,
      }),
      timeoutMs: 300000,
    });
    const inner = (raw.result as Payload | undefined) || {};
    draftRef.value = pick(inner, 'draft_ref') || pick((raw.registry as Payload) || {}, 'draft_ref');
    if (!draftRef.value) {
      draftError.value = `草稿校验未发布 draft_ref（reason=${pick(raw, 'reason') || '未知'}）`;
    }
  } catch (err) {
    draftError.value = (err as Error).message;
  } finally {
    draftLoading.value = false;
  }
}

async function runStep(key: StepKey) {
  if (inFlight.value || !steps.value.find(step => step.key === key)?.ready) return;
  if (['preflight', 'approve', 'submit'].includes(key) && !gateEnabled.value) return;
  if (!hasTask.value) {
    stepError.value[key] = '先选择任务：所有门禁请求都必须带 task_id。';
    return;
  }
  busy.value[key] = true;
  stepError.value[key] = '';
  try {
    let res: Payload;
    if (key === 'preflight') {
      preflightRef.value = '';
      approvalRef.value = '';
      res = await legacyApi.hypitPreflight({ task_id: selectedTaskId.value, draft_ref: draftRef.value.trim() });
      if (res.ok === true) preflightRef.value = pick(res.result as Payload, 'preflight_ref');
    } else if (key === 'approve') {
      approvalRef.value = '';
      res = await legacyApi.hypitApprove({
        task_id: selectedTaskId.value,
        preflight_ref: preflightRef.value.trim(),
      });
      if (res.ok === true) approvalRef.value = pick(res.result as Payload, 'approval_ref');
    } else if (key === 'submit') {
      res = await legacyApi.hypitSubmit({
        task_id: selectedTaskId.value,
        approval_ref: approvalRef.value.trim(),
      });
      if (res.ok === true) operationRef.value = pick(res.result as Payload, 'operation_ref');
    } else if (key === 'observe') {
      res = await legacyApi.hypitObserve({
        task_id: selectedTaskId.value,
        operation_ref: operationRef.value.trim(),
      });
    } else {
      res = await legacyApi.hypitSyncLocal({
        task_id: selectedTaskId.value,
        operation_ref: operationRef.value.trim(),
      });
    }
    stepResult.value[key] = res;
    if (res.ok !== true) stepError.value[key] = pick(res, 'reason_text', 'reason') || '请核对引擎回执';
    if (key === 'observe' || key === 'submit') void loadArtifacts();
  } catch (err) {
    stepResult.value[key] = null;
    stepError.value[key] = (err as Error).message;
  } finally {
    busy.value[key] = false;
  }
}

async function cancelExecution() {
  if (!hasTask.value) return;
  if (!operationRef.value) {
    stepError.value.observe = '取消也需要 operation_ref：先提交执行，拿到操作引用后才能取消。';
    return;
  }
  try {
    stepResult.value.observe = await legacyApi.hypitCancel({
      task_id: selectedTaskId.value,
      operation_ref: operationRef.value.trim(),
    });
  } catch (err) {
    stepError.value.observe = (err as Error).message;
  }
}

async function loadArtifacts() {
  if (!hasTask.value) return;
  if (!operationRef.value) {
    artifacts.value = [];
    artifactsError.value = '还没有 operation_ref：产物按（任务 + 操作）归属，提交成功后才可查。';
    return;
  }
  artifactsLoading.value = true;
  artifactsError.value = '';
  try {
    const res = await legacyApi.hypitArtifacts(selectedTaskId.value, operationRef.value.trim(), 100);
    artifacts.value = (res.artifacts || []) as Payload[];
  } catch (err) {
    artifacts.value = [];
    artifactsError.value = (err as Error).message;
  } finally {
    artifactsLoading.value = false;
  }
}

async function openArtifact(item: Payload) {
  const artifactId = pick(item, 'artifact_id', 'id');
  artifactError.value = '';
  if (!artifactId) {
    artifactError.value = '产物缺少 artifact_id，无法取字节。';
    return;
  }
  try {
    const blob = await legacyApi.hypitArtifactBlob(
      selectedTaskId.value,
      operationRef.value.trim(),
      artifactId
    );
    if (artifactUrl.value) URL.revokeObjectURL(artifactUrl.value);
    artifactUrl.value = URL.createObjectURL(blob);
    artifactName.value = pick(item, 'name', 'target', 'label') || artifactId;
  } catch (err) {
    artifactError.value = (err as Error).message;
  }
}

function pretty(value: Payload | null): string {
  if (!value) return '';
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

onMounted(() => {
  if (props.taskId) void selectTask(props.taskId);
  else void refreshTasks();
  void checkEnvironment();
});
onBeforeUnmount(() => { if (artifactUrl.value) URL.revokeObjectURL(artifactUrl.value); });
</script>

<template>
  <div class="hypit-view">
    <header class="view-head">
      <button
        class="btn btn-ghost btn-sm back-btn"
        data-testid="back-to-replicate"
        title="回到爆款复刻（导入参考片 → 分镜映射 → 出片）"
        @click="backToReplicate"
      >
        <ArrowLeft :size="14" />
        <span>{{ props.taskId ? '返回剪辑方案' : '返回爆款复刻' }}</span>
      </button>
      <span class="view-head-icon"><Zap :size="16" /></span>
      <div class="view-head-text">
        <h1>爆款复刻 · 专家模式</h1>
        <p>工程级复刻：按任务上下文走门禁，引用只由服务端签发。日常出片请返回「逐镜复刻」</p>
      </div>
    </header>

    <div class="notice-banner">
      <Boxes :size="16" class="notice-icon" />
      <p class="notice-text">
        爆款复刻依赖随包 1.7GB 运行时。运行时缺失或执行开关未开启时，每一步都会如实报错，
        页面不会把失败显示成成功，也不会自动帮你打开执行开关。
      </p>
    </div>

    <!-- 1. 任务上下文 -->
    <section class="panel">
      <header class="panel-head">
        <div class="panel-title">
          <Package :size="15" />
          <h2>任务上下文</h2>
          <span class="panel-hint">没有 task_id 的请求会被引擎直接拒绝</span>
        </div>
        <button v-if="!props.taskId" class="ghost-btn" :disabled="tasksLoading || inFlight" @click="refreshTasks">
          <Loader2 v-if="tasksLoading" :size="13" class="spin" />
          <RefreshCw v-else :size="13" />
          <span>刷新任务</span>
        </button>
      </header>

      <div v-if="props.taskId" class="task-row" data-testid="hypit-bound-task">当前任务：{{ selectedTaskId }}</div>
      <div v-else-if="tasksError" class="error-bar">
        <AlertCircle :size="14" class="bar-icon" />
        <span class="error-text">{{ tasksError }}</span>
      </div>
      <div v-else-if="!tasks.length && !tasksLoading" class="empty-row">
        还没有可复刻的任务：先在「Agent 工作台」或旧工作台创建任务，再回到这里。
      </div>
      <div v-else class="task-row">
        <label class="field-label">当前任务</label>
        <select
          class="field-input"
          :value="selectedTaskId"
          :disabled="inFlight"
          @change="selectTask(($event.target as HTMLSelectElement).value)"
        >
          <option value="">（未选择）</option>
          <option v-for="item in tasks" :key="text(item.task_id || item.id)" :value="text(item.task_id || item.id)">
            {{ text(item.title) || text(item.task_id || item.id) }} · {{ text(item.state) || '未知状态' }}
          </option>
        </select>
        <span class="hint">当前 task_id：{{ selectedTaskId || '未选择' }}</span>
      </div>
    </section>

    <!-- 2. 制作环境（只读） -->
    <section class="panel">
      <header class="panel-head">
        <div class="panel-title">
          <ShieldCheck :size="15" />
          <h2>制作环境</h2>
          <span class="panel-hint">只读检查，不会修改任何开关</span>
        </div>
        <button class="ghost-btn" :disabled="envLoading" @click="checkEnvironment">
          <Loader2 v-if="envLoading" :size="13" class="spin" />
          <RefreshCw v-else :size="13" />
          <span>检查制作环境</span>
        </button>
      </header>

      <div v-if="envError" class="error-bar">
        <AlertCircle :size="14" class="bar-icon" />
        <span class="error-text">{{ envError }}</span>
      </div>
      <div class="kv-grid">
        <div class="kv-cell">
          <span class="kv-key">执行开关</span>
          <span class="kv-value" :class="gateEnabled ? 'ok' : 'warn'">
            {{ gateEnabled ? '执行已开启' : '执行未开启（需要用户在设置里明确开启）' }}
          </span>
        </div>
        <div class="kv-cell">
          <span class="kv-key">执行模式</span>
          <span class="kv-value">{{ gateMode }}</span>
        </div>
        <div class="kv-cell">
          <span class="kv-key">引擎结论</span>
          <span class="kv-value">{{ gateReason }}</span>
        </div>
      </div>
    </section>

    <!-- 3. 工程内容 -->
    <section class="panel">
      <header class="panel-head">
        <div class="panel-title">
          <FolderOpen :size="15" />
          <h2>工程内容</h2>
          <span class="panel-hint">按当前任务读取真实工程文件与样例模板</span>
        </div>
        <button class="ghost-btn" :disabled="!hasTask || inFlight" @click="loadProject(); loadTemplates()">
          <RefreshCw :size="13" />
          <span>重新读取</span>
        </button>
      </header>

      <div v-if="filesError" class="error-bar">
        <AlertCircle :size="14" class="bar-icon" />
        <span class="error-text">工程文件：{{ filesError }}</span>
      </div>
      <div v-else-if="!files.length" class="empty-row">当前任务下没有可用的 SVML / SVRun / SVS 工程文件。</div>
      <ul v-else class="file-list">
        <li v-for="(item, index) in files" :key="index">
          <FileCode :size="13" />
          <span>{{ text(item.path || item.name || item.rel) }}</span>
        </li>
      </ul>

      <div v-if="templatesError" class="error-bar">
        <AlertCircle :size="14" class="bar-icon" />
        <span class="error-text">样例模板：{{ templatesError }}</span>
      </div>
      <div v-else-if="!templates.length" class="empty-row">没有可用样例模板。</div>
      <div v-else class="task-row">
        <label class="field-label">样例模板</label>
        <select
          class="field-input"
          :value="selectedTemplateId"
          :disabled="inFlight"
          @change="pickTemplate(($event.target as HTMLSelectElement).value)"
        >
          <option value="">（未选择）</option>
          <option v-for="item in templates" :key="text(item.template_id)" :value="text(item.template_id)">
            {{ text(item.title) || text(item.template_id) }}{{ item.valid === false ? '（不可用）' : '' }}
          </option>
        </select>
        <span v-if="templateLoading" class="hint"><Loader2 :size="12" class="spin" /> 正在载入模板…</span>
        <span v-else-if="templateError" class="hint warn">{{ templateError }}</span>
      </div>

      <div class="task-row">
        <label class="field-label">草稿 ID</label>
        <input v-model="draftId" class="field-input" placeholder="draft_001" />
        <button class="ghost-btn" :disabled="inFlight || !hasTask || !templateDetail?.bundle" @click="createDraftRef">
          <Loader2 v-if="draftLoading" :size="13" class="spin" />
          <ShieldCheck v-else :size="13" />
          <span>校验草稿并取回 draft_ref</span>
        </button>
        <span class="hint">{{ draftRef ? `draft_ref = ${draftRef}` : '尚未取得 draft_ref' }}</span>
      </div>
      <div v-if="draftError" class="error-bar">
        <AlertCircle :size="14" class="bar-icon" />
        <span class="error-text">{{ draftError }}</span>
      </div>
    </section>

    <!-- 4. 门禁流程 -->
    <section class="panel">
      <header class="panel-head">
        <div class="panel-title">
          <Play :size="15" />
          <h2>门禁流程</h2>
          <span class="panel-hint">预检 → 审批 → 提交 → 观察 → 回传本地；引用链不可跳过</span>
        </div>
        <button class="danger-btn" :disabled="!hasTask" @click="cancelExecution">
          <XCircle :size="13" />
          <span>取消执行</span>
        </button>
      </header>

      <div v-for="step in steps" :key="step.key" class="step-card">
        <div class="step-head">
          <div>
            <h3>{{ step.title }}</h3>
            <p class="step-desc">{{ step.desc }}</p>
          </div>
          <button
            class="step-btn"
            :disabled="inFlight || !hasTask || !step.ready || (['preflight', 'approve', 'submit'].includes(step.key) && !gateEnabled)"
            @click="runStep(step.key)"
          >
            <Loader2 v-if="busy[step.key]" :size="13" class="spin" />
            <Send v-else :size="13" />
            <span>{{ busy[step.key] ? '执行中…' : '执行' }}</span>
          </button>
        </div>
        <p class="step-need" :class="{ warn: !step.ready }">{{ step.need }}</p>

        <div v-if="stepError[step.key]" class="error-bar">
          <AlertCircle :size="14" class="bar-icon" />
          <span class="error-text">{{ stepError[step.key] }}</span>
        </div>
        <details v-if="stepResult[step.key]" class="detail-box">
          <summary>查看引擎真实回执</summary>
          <pre>{{ pretty(stepResult[step.key]) }}</pre>
        </details>
        <details class="detail-box">
          <summary>专家视图：这次会发出的请求体（只读）</summary>
          <pre>{{ requestPreview[step.key] }}</pre>
        </details>
      </div>
    </section>

    <!-- 5. 产物 -->
    <section class="panel">
      <header class="panel-head">
        <div class="panel-title">
          <Download :size="15" />
          <h2>已复核产物</h2>
          <span class="panel-hint">按（任务 + 操作）归属查询，字节流需要鉴权</span>
        </div>
        <button class="ghost-btn" :disabled="artifactsLoading || !operationRef" @click="loadArtifacts">
          <Loader2 v-if="artifactsLoading" :size="13" class="spin" />
          <RefreshCw v-else :size="13" />
          <span>刷新产物</span>
        </button>
      </header>

      <div v-if="artifactsError" class="error-bar">
        <AlertCircle :size="14" class="bar-icon" />
        <span class="error-text">{{ artifactsError }}</span>
      </div>
      <div v-else-if="!artifacts.length" class="empty-row">
        {{ operationRef ? '引擎没有返回已复核产物。' : '还没有操作引用：提交执行成功后才会有产物。' }}
      </div>
      <ul v-else class="file-list">
        <li v-for="(item, index) in artifacts" :key="index">
          <Eye :size="13" />
          <span>{{ text(item.name || item.target || item.artifact_id) }}</span>
          <button class="link-btn" @click="openArtifact(item)">预览</button>
        </li>
      </ul>

      <div v-if="artifactError" class="error-bar">
        <AlertCircle :size="14" class="bar-icon" />
        <span class="error-text">{{ artifactError }}</span>
      </div>
      <div v-if="artifactUrl" class="artifact-preview">
        <p class="hint">预览：{{ artifactName }}</p>
        <video :src="artifactUrl" controls playsinline style="max-width: 100%; border-radius: 8px;"></video>
      </div>
    </section>
  </div>
</template>

<style scoped>
.hypit-view {
  display: flex;
  flex-direction: column;
  gap: 14px;
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding-right: 4px;
}

.view-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.back-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.view-head h1 {
  font-size: 18px;
  margin: 0;
  color: var(--text-hero);
}

.view-head p {
  margin: 2px 0 0;
  font-size: 12.5px;
  color: var(--text-muted);
}

.notice-banner {
  display: flex;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text-muted);
  font-size: 12.5px;
}

.notice-text {
  margin: 0;
}

.panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--surface-card);
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.panel-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.panel-title h2 {
  font-size: 14px;
  margin: 0;
  color: var(--text-hero);
}

.panel-hint {
  font-size: 12px;
  color: var(--text-muted);
}

.ghost-btn,
.step-btn,
.danger-btn,
.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  font-size: 12.5px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text-main);
  cursor: pointer;
}

.danger-btn {
  border-color: var(--danger, #b45050);
  color: var(--danger, #b45050);
}

.link-btn {
  border: none;
  background: none;
  color: var(--accent, #4a7dff);
  padding: 0 4px;
}

.ghost-btn:disabled,
.step-btn:disabled,
.danger-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.task-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.field-label {
  font-size: 12.5px;
  color: var(--text-muted);
}

.field-input {
  min-width: 220px;
  padding: 6px 9px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text-main);
  font-size: 12.5px;
}

.hint {
  font-size: 12px;
  color: var(--text-muted);
}

.hint.warn,
.kv-value.warn {
  color: var(--danger, #b45050);
}

.kv-value.ok {
  color: var(--success, #3f9a63);
}

.kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px;
}

.kv-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-alt);
}

.kv-key {
  font-size: 11.5px;
  color: var(--text-muted);
}

.kv-value {
  font-size: 12.5px;
  color: var(--text-main);
  word-break: break-all;
}

.file-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 240px;
  overflow-y: auto;
}

.file-list li {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-main);
  word-break: break-all;
}

.step-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
}

.step-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.step-head h3 {
  margin: 0;
  font-size: 13px;
  color: var(--text-hero);
}

.step-desc,
.step-need {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}

.step-need.warn {
  color: var(--danger, #b45050);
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

.empty-row {
  font-size: 12.5px;
  color: var(--text-muted);
  padding: 6px 0;
}

.detail-box {
  font-size: 12px;
  color: var(--text-muted);
}

.detail-box pre {
  margin: 6px 0 0;
  padding: 8px;
  border-radius: 8px;
  background: var(--surface-sunken, #f7f7f8);
  color: var(--text-main);
  max-height: 220px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
}

.artifact-preview {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.spin {
  animation: hypit-spin 0.9s linear infinite;
}

@keyframes hypit-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
