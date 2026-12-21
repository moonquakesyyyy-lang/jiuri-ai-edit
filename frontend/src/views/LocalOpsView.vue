<script setup lang="ts">
import { computed, onActivated, onMounted, ref } from 'vue';
import {
  Activity,
  AlertTriangle,
  Cpu,
  FileSearch,
  ListChecks,
  RefreshCw,
  Settings2,
  ShieldCheck,
  Square,
} from 'lucide-vue-next';
import RedrawnArrow from '@/components/common/RedrawnArrow.vue';
import { useHorizontalWheelGlide } from '@/composables/useHorizontalWheelGlide';
import { useAppStore } from '@/stores/app-state';
import { localOpsApi } from '@/services/local-ops-api';
import type {
  LocalOpsAuditResponse,
  LocalOpsFailureTaxonomyResponse,
  LocalOpsOverview,
  LocalOpsTasksResponse,
} from '@/types/local-ops';

type OpsTab = 'overview' | 'tasks' | 'models' | 'audit' | 'cost-taxonomy';

const appStore = useAppStore();
const activeTab = ref<OpsTab>('overview');
const loading = ref(false);
const error = ref('');
const actionMessage = ref('');
const taskStateFilter = ref('');
const modelUseFilter = ref('');
const cancellingTaskId = ref('');
const pendingCancelId = ref('');

const overview = ref<LocalOpsOverview | null>(null);
const tasksRes = ref<LocalOpsTasksResponse>({ total: 0, items: [] });
const auditRes = ref<LocalOpsAuditResponse>({ total: 0, events: [], usage_note: '' });
const taxonomyRes = ref<LocalOpsFailureTaxonomyResponse>({ categories: [], total_annotations: 0, annotations: [] });
const newFailCategory = ref('misread_intent');
const newFailTargetType = ref('agent_session');
const newFailTargetId = ref('');
const newFailSummary = ref('');
const newFailNote = ref('');
const savingAnnotation = ref(false);
const tasksTableRef = ref<HTMLElement | null>(null);
const modelsTableRef = ref<HTMLElement | null>(null);
const auditTableRef = ref<HTMLElement | null>(null);
useHorizontalWheelGlide(tasksTableRef);
useHorizontalWheelGlide(modelsTableRef);
useHorizontalWheelGlide(auditTableRef);

const taskStateLabels: Record<string, string> = {
  queued: '排队中',
  running: '运行中',
  cancelling: '取消中',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '重启中断',
};

const filteredUses = computed(() => {
  const uses = overview.value?.models.uses ?? [];
  if (!modelUseFilter.value) return uses;
  return uses.filter(item => item.use === modelUseFilter.value);
});

const activeTasksCount = computed(() => {
  const t = overview.value?.tasks;
  if (!t) return 0;
  return t.queued + t.running + t.cancelling;
});

const assistantFindings = computed(() => {
  const list: Array<{ level: 'ok' | 'warn' | 'info'; text: string }> = [];
  const data = overview.value;
  if (!data) return list;

  if (!data.runtime.db_ok) {
    list.push({ level: 'warn', text: '本机服务或数据库健康状态异常，建议先核对后端连接。' });
  } else {
    const schemaText = data.runtime.db_schema_version !== null
      ? `SQLite schema v${data.runtime.db_schema_version}`
      : 'SQLite 已连接';
    list.push({ level: 'ok', text: `本机引擎 ${data.runtime.app_version} 运行正常（${schemaText}）。` });
  }

  if (data.pending.unknown_submissions > 0) {
    list.push({ level: 'warn', text: `有 ${data.pending.unknown_submissions} 条状态未知提交，请先查回原作业，切勿重复发起扣费。` });
  }
  if (data.tasks.interrupted > 0) {
    list.push({ level: 'warn', text: `检测到 ${data.tasks.interrupted} 个因服务重启中断的任务，可到任务队列核对并按需重试。` });
  }
  if (data.models.unconfigured_uses > 0) {
    const missing = data.models.uses.filter(u => !u.configured).map(u => u.label).join('、');
    list.push({ level: 'info', text: `ModelHub 尚有 ${data.models.unconfigured_uses} 项用途未配置：${missing}。` });
  } else if (data.models.uses.length > 0) {
    list.push({ level: 'ok', text: 'ModelHub 全部基础用途均已配置。' });
  }
  if (!data.usage.ledger_available) {
    list.push({ level: 'info', text: '当前账本无真实计费字段，所有费用均诚实标记为「未知」，不按请求数推算。' });
  }
  return list;
});

function formatDuration(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms)) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function formatCost(cost: number | null): string {
  if (cost === null || !Number.isFinite(cost)) return '未知';
  return `¥${cost.toFixed(4)}`;
}

function formatTokens(tokens: number | null): string {
  if (tokens === null || !Number.isFinite(tokens)) return '未知';
  return tokens.toLocaleString();
}

async function refreshTaxonomy() {
  if (typeof localOpsApi.getFailureTaxonomy !== 'function') return;
  try {
    taxonomyRes.value = await localOpsApi.getFailureTaxonomy(50);
  } catch {
    // 失败分类接口降级不阻塞主总览
  }
}

async function refreshAll() {
  if (loading.value) return;
  loading.value = true;
  error.value = '';
  try {
    const [ov, ts, au] = await Promise.all([
      localOpsApi.getOverview(),
      localOpsApi.getTasks(taskStateFilter.value),
      localOpsApi.getAudit(50),
    ]);
    overview.value = ov;
    tasksRes.value = ts;
    auditRes.value = au;
    void refreshTaxonomy();
  } catch (cause) {
    error.value = (cause as Error).message || '读取本地运维数据失败';
  } finally {
    loading.value = false;
  }
}

async function refreshTasksOnly() {
  try {
    tasksRes.value = await localOpsApi.getTasks(taskStateFilter.value);
  } catch (cause) {
    error.value = (cause as Error).message || '读取任务队列失败';
  }
}

async function confirmCancelTask(taskId: string) {
  if (cancellingTaskId.value) return;
  cancellingTaskId.value = taskId;
  actionMessage.value = '';
  try {
    await localOpsApi.cancelTask(taskId);
    pendingCancelId.value = '';
    actionMessage.value = `已向 TaskManager 请求取消任务 ${taskId}。`;
    await refreshAll();
  } catch (cause) {
    actionMessage.value = (cause as Error).message || '取消任务失败';
  } finally {
    cancellingTaskId.value = '';
  }
}

async function submitFailureAnnotation() {
  if (!newFailSummary.value.trim() || savingAnnotation.value) return;
  savingAnnotation.value = true;
  actionMessage.value = '';
  try {
    taxonomyRes.value = await localOpsApi.addFailureAnnotation({
      category: newFailCategory.value,
      target_type: newFailTargetType.value,
      target_id: newFailTargetId.value.trim(),
      summary: newFailSummary.value.trim(),
      note: newFailNote.value.trim(),
    });
    newFailTargetId.value = '';
    newFailSummary.value = '';
    newFailNote.value = '';
    actionMessage.value = '已记录 Agent 失败归因标签。';
  } catch (cause) {
    actionMessage.value = (cause as Error).message || '保存失败归因标签出错';
  } finally {
    savingAnnotation.value = false;
  }
}

async function removeFailureAnnotation(id: string) {
  try {
    taxonomyRes.value = await localOpsApi.deleteFailureAnnotation(id);
  } catch (cause) {
    actionMessage.value = (cause as Error).message || '删除标注失败';
  }
}

onMounted(() => {
  void refreshAll();
});
onActivated(() => {
  void refreshAll();
});
</script>

<template>
  <section class="local-ops-view" data-testid="local-ops-view" aria-label="本地 AI 运维台">
    <header class="ops-header">
      <div class="ops-title-group">
        <button
          type="button"
          class="ops-btn ops-btn-ghost"
          data-testid="ops-back-workbench"
          @click="appStore.currentView = 'creation-home'"
        >
          <RedrawnArrow :size="13" direction="left" />返回工作台
        </button>
        <div>
          <div class="ops-title-row">
            <h1>本地 AI 运维台</h1>
            <span class="ops-scope-badge" data-testid="ops-scope-badge">单机本机模式</span>
          </div>
          <p>实时观测本机 TaskManager 队列、ModelHub 通道与真实审计账本（不虚构团队、积分或支付数据）</p>
        </div>
      </div>
      <div class="ops-header-actions">
        <button
          type="button"
          class="ops-btn"
          data-testid="ops-open-settings"
          @click="appStore.currentView = 'settings'"
        >
          <Settings2 :size="14" aria-hidden="true" />打开模型设置
        </button>
        <button
          type="button"
          class="ops-btn ops-btn-primary"
          data-testid="ops-refresh"
          :disabled="loading"
          @click="refreshAll"
        >
          <RefreshCw :size="14" aria-hidden="true" />{{ loading ? '刷新中…' : '刷新数据' }}
        </button>
      </div>
    </header>

    <p v-if="error" class="ops-alert ops-alert-error" role="alert" data-testid="ops-error">{{ error }}</p>
    <p v-if="actionMessage" class="ops-alert ops-alert-info" role="status" data-testid="ops-action-message">
      {{ actionMessage }}
    </p>

    <nav class="ops-tabs" role="tablist" aria-label="本地运维视图">
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'overview'"
        :class="{ active: activeTab === 'overview' }"
        data-testid="ops-tab-overview"
        @click="activeTab = 'overview'"
      >
        <Activity :size="14" aria-hidden="true" />总览
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'tasks'"
        :class="{ active: activeTab === 'tasks' }"
        data-testid="ops-tab-tasks"
        @click="activeTab = 'tasks'"
      >
        <ListChecks :size="14" aria-hidden="true" />任务队列 ({{ tasksRes.total }})
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'models'"
        :class="{ active: activeTab === 'models' }"
        data-testid="ops-tab-models"
        @click="activeTab = 'models'"
      >
        <Cpu :size="14" aria-hidden="true" />模型与通道
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'audit'"
        :class="{ active: activeTab === 'audit' }"
        data-testid="ops-tab-audit"
        @click="activeTab = 'audit'"
      >
        <FileSearch :size="14" aria-hidden="true" />用量与审计
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'cost-taxonomy'"
        :class="{ active: activeTab === 'cost-taxonomy' }"
        data-testid="ops-tab-cost-taxonomy"
        @click="activeTab = 'cost-taxonomy'"
      >
        <AlertTriangle :size="14" aria-hidden="true" />成本账本与失败复盘
      </button>
    </nav>

    <div class="ops-layout">
      <div class="ops-main">
        <section v-if="activeTab === 'overview'" class="ops-panel" data-testid="ops-panel-overview">
          <div class="ops-metric-grid">
            <article class="ops-metric-card" data-testid="ops-metric-active">
              <span>活跃任务</span>
              <strong>{{ activeTasksCount }}</strong>
              <small>排队 {{ overview?.tasks.queued ?? 0 }} · 运行 {{ overview?.tasks.running ?? 0 }}</small>
            </article>
            <article class="ops-metric-card" data-testid="ops-metric-completed">
              <span>已完成 / 失败</span>
              <strong>{{ overview?.tasks.succeeded ?? 0 }} / {{ overview?.tasks.failed ?? 0 }}</strong>
              <small>中断 {{ overview?.tasks.interrupted ?? 0 }} · 取消 {{ overview?.tasks.cancelled ?? 0 }}</small>
            </article>
            <article class="ops-metric-card" data-testid="ops-metric-models">
              <span>已配置模型用途</span>
              <strong>{{ overview?.models.configured_uses ?? 0 }} / {{ overview?.models.uses.length ?? 0 }}</strong>
              <small>服务商 {{ overview?.models.total_providers ?? 0 }} 个（唯一源 ModelHub）</small>
            </article>
            <article class="ops-metric-card" data-testid="ops-metric-usage">
              <span>累计参考费用</span>
              <strong>{{ formatCost(overview?.usage.total_cost_cny ?? null) }}</strong>
              <small>Token：{{ formatTokens(overview?.usage.total_tokens ?? null) }}</small>
            </article>
          </div>

          <div class="ops-usage-note" data-testid="ops-usage-note">
            {{ overview?.usage.note || '等待读取本机账本摘要…' }}
          </div>
        </section>

        <section v-else-if="activeTab === 'tasks'" class="ops-panel" data-testid="ops-panel-tasks">
          <div class="ops-toolbar">
            <label>
              <span>状态筛选</span>
              <select v-model="taskStateFilter" data-testid="ops-task-filter" @change="refreshTasksOnly">
                <option value="">全部</option>
                <option value="queued">排队中</option>
                <option value="running">运行中</option>
                <option value="succeeded">已完成</option>
                <option value="failed">失败</option>
                <option value="interrupted">重启中断</option>
                <option value="cancelled">已取消</option>
              </select>
            </label>
          </div>
          <div v-if="!tasksRes.items.length" class="ops-empty" data-testid="ops-tasks-empty">
            当前筛选条件下暂无任务记录。
          </div>
          <div v-else ref="tasksTableRef" class="ops-table-wrap">
            <table class="ops-table">
              <thead>
                <tr>
                  <th>任务 ID</th>
                  <th>类型</th>
                  <th>状态</th>
                  <th>耗时</th>
                  <th>说明 / 错误</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="task in tasksRes.items" :key="task.task_id" :data-testid="`ops-task-row-${task.task_id}`">
                  <td><code>{{ task.task_id }}</code></td>
                  <td>{{ task.type }}</td>
                  <td>
                    <span class="ops-state-pill" :data-state="task.stage === 'interrupted' ? 'interrupted' : task.state">
                      {{ taskStateLabels[task.stage === 'interrupted' ? 'interrupted' : task.state] ?? task.state }}
                    </span>
                  </td>
                  <td>{{ formatDuration(task.duration_ms) }}</td>
                  <td class="ops-msg-cell">{{ task.error_message || task.message || '—' }}</td>
                  <td>
                    <template v-if="task.can_cancel">
                      <button
                        v-if="pendingCancelId !== task.task_id"
                        type="button"
                        class="ops-btn ops-btn-danger"
                        :data-testid="`ops-cancel-trigger-${task.task_id}`"
                        @click="pendingCancelId = task.task_id"
                      >
                        <Square :size="12" aria-hidden="true" />取消
                      </button>
                      <span v-else class="ops-confirm-inline">
                        <button
                          type="button"
                          class="ops-btn ops-btn-danger"
                          :data-testid="`ops-cancel-confirm-${task.task_id}`"
                          :disabled="cancellingTaskId === task.task_id"
                          @click="confirmCancelTask(task.task_id)"
                        >
                          确认取消
                        </button>
                        <button type="button" class="ops-btn" @click="pendingCancelId = ''">返回</button>
                      </span>
                    </template>
                    <span v-else class="ops-muted">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section v-else-if="activeTab === 'models'" class="ops-panel" data-testid="ops-panel-models">
          <div class="ops-toolbar">
            <label>
              <span>按用途筛选</span>
              <select v-model="modelUseFilter" data-testid="ops-model-filter">
                <option value="">全部用途</option>
                <option v-for="u in overview?.models.uses ?? []" :key="u.use" :value="u.use">
                  {{ u.label }}
                </option>
              </select>
            </label>
            <button type="button" class="ops-btn" @click="appStore.currentView = 'settings'">
              前往 ModelHub 修改配置
            </button>
          </div>
          <div ref="modelsTableRef" class="ops-table-wrap">
            <table class="ops-table">
              <thead>
                <tr>
                  <th>用途</th>
                  <th>状态</th>
                  <th>服务商</th>
                  <th>模型 ID</th>
                  <th>协议 / 缺口说明</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="item in filteredUses" :key="item.use" :data-testid="`ops-model-row-${item.use}`">
                  <td><strong>{{ item.label }}</strong></td>
                  <td>
                    <span class="ops-state-pill" :data-state="item.configured ? 'succeeded' : 'pending'">
                      {{ item.configured ? '已配置' : '待配置' }}
                    </span>
                  </td>
                  <td>{{ item.provider_name || '—' }}</td>
                  <td><code>{{ item.model_id || '—' }}</code></td>
                  <td>{{ item.configured ? (item.protocol || '标准') : (item.gap_reason || '未绑定模型') }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section v-else class="ops-panel" data-testid="ops-panel-audit">
          <p class="ops-usage-note" data-testid="ops-audit-note">
            {{ auditRes.usage_note || '仅展示有真实账本记录的操作事件；缺少计费字段显示为未知。' }}
          </p>
          <div v-if="!auditRes.events.length" class="ops-empty" data-testid="ops-audit-empty">
            暂无可展示的本机审计事件。
          </div>
          <div v-else ref="auditTableRef" class="ops-table-wrap">
            <table class="ops-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>来源</th>
                  <th>事件</th>
                  <th>摘要</th>
                  <th>Token / 费用</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="ev in auditRes.events" :key="ev.id">
                  <td>{{ ev.created_at }}</td>
                  <td>{{ ev.source }}</td>
                  <td><code>{{ ev.event_type }}</code></td>
                  <td class="ops-msg-cell">{{ ev.summary }}</td>
                  <td>{{ formatTokens(ev.usage_tokens) }} / {{ formatCost(ev.cost_cny) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- Phase 4：插件直出成本账本 + Agent 11 类失败分类复盘 -->
        <section v-if="activeTab === 'cost-taxonomy'" class="ops-panel ops-ct-panel" data-testid="ops-panel-cost-taxonomy">
          <div class="ops-ct-section">
            <header class="ops-ct-head">
              <h3>插件直出预估成本账本</h3>
              <span class="ops-ct-total" data-testid="ops-gen-ledger-total">
                累计预估：¥{{ (overview?.generation_ledger?.total_estimated_cost ?? 0).toFixed(2) }}
                （{{ overview?.generation_ledger?.record_count ?? 0 }} 次调用 · 成功 {{ overview?.generation_ledger?.job_stats.succeeded ?? 0 }} / 失败 {{ overview?.generation_ledger?.job_stats.failed ?? 0 }} / 状态未知 {{ overview?.generation_ledger?.job_stats.submit_unknown ?? 0 }}）
              </span>
            </header>
            <div v-if="overview?.generation_ledger?.by_model?.length" class="ops-table-wrap">
              <table class="ops-table">
                <thead>
                  <tr>
                    <th>模型</th>
                    <th>渠道</th>
                    <th>能力</th>
                    <th>提交次数 / 格数</th>
                    <th>累计预估成本</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="m in overview.generation_ledger.by_model" :key="`${m.channel_key}-${m.model_key}`">
                    <td><strong>{{ m.model_label }}</strong></td>
                    <td><code>{{ m.channel_key }}</code></td>
                    <td>{{ m.kind }}</td>
                    <td>{{ m.calls }} 次 / {{ m.slots }} 格</td>
                    <td>¥{{ m.estimated_cost.toFixed(3) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="ops-ct-empty">暂无插件直出生成记录；在「快速生成」发起生成后将按模型定价自动汇总。</p>
          </div>

          <div class="ops-ct-section">
            <header class="ops-ct-head">
              <h3>Agent 11 类失败分类复盘</h3>
              <span class="ops-ct-total" data-testid="ops-taxonomy-total">累计归因 {{ taxonomyRes.total_annotations }} 条</span>
            </header>

            <div class="ops-tax-grid" data-testid="ops-taxonomy-grid">
              <button
                v-for="cat in taxonomyRes.categories"
                :key="cat.code"
                type="button"
                class="ops-tax-chip"
                :class="{ selected: newFailCategory === cat.code, nonzero: cat.count > 0 }"
                :data-testid="`ops-tax-cat-${cat.code}`"
                :title="cat.hint"
                @click="newFailCategory = cat.code"
              >
                <span class="ops-tax-label">{{ cat.label }}</span>
                <span class="ops-tax-code">{{ cat.code }}</span>
                <strong class="ops-tax-count">{{ cat.count }}</strong>
              </button>
            </div>

            <form class="ops-tax-form" @submit.prevent="submitFailureAnnotation">
              <select v-model="newFailCategory" data-testid="ops-fail-cat-select">
                <option v-for="cat in taxonomyRes.categories" :key="cat.code" :value="cat.code">
                  {{ cat.label }}（{{ cat.code }}）
                </option>
              </select>
              <select v-model="newFailTargetType">
                <option value="agent_session">Agent 会话</option>
                <option value="generation_job">直出生成任务</option>
                <option value="replicate">爆款复刻</option>
                <option value="task">剪辑任务</option>
              </select>
              <input v-model="newFailTargetId" type="text" placeholder="会话/任务 ID（可选）" />
              <input v-model="newFailSummary" type="text" data-testid="ops-fail-summary-input" placeholder="一句话记录触发场景与现象（必填）" />
              <input v-model="newFailNote" type="text" placeholder="Prompt / 工具描述改进建议（可选）" />
              <button
                type="submit"
                class="ops-btn ops-btn-primary"
                data-testid="ops-fail-submit-btn"
                :disabled="savingAnnotation || !newFailSummary.trim()"
              >
                {{ savingAnnotation ? '保存中…' : '记录归因' }}
              </button>
            </form>

            <ul v-if="taxonomyRes.annotations.length" class="ops-ann-list" data-testid="ops-annotations-list">
              <li v-for="ann in taxonomyRes.annotations" :key="ann.annotation_id" class="ops-ann-row">
                <span class="ops-ann-tag">{{ ann.category }}</span>
                <div class="ops-ann-body">
                  <strong>{{ ann.summary }}</strong>
                  <small>{{ ann.target_type }} {{ ann.target_id }} · {{ ann.note || '无补充建议' }}</small>
                </div>
                <button type="button" class="ops-btn" @click="removeFailureAnnotation(ann.annotation_id)">删除</button>
              </li>
            </ul>
          </div>
        </section>
      </div>

      <aside class="ops-assistant" data-testid="ops-readonly-assistant" aria-label="右侧只读页面助手">
        <header class="ops-assistant-head">
          <ShieldCheck :size="16" aria-hidden="true" />
          <h2>本机状态诊断</h2>
        </header>
        <p class="ops-assistant-desc">
          只读查看当前运行状态，不会自动改配置、删服务商或停任务。
        </p>
        <ul class="ops-findings">
          <li v-for="(item, idx) in assistantFindings" :key="idx" :data-level="item.level">
            <AlertTriangle v-if="item.level === 'warn'" :size="13" aria-hidden="true" />
            <span>{{ item.text }}</span>
          </li>
        </ul>
        <footer class="ops-boundary-note" data-testid="ops-boundary-note">
          多用户权限、积分与支付结算属于后续托管团队版规划，当前桌面端不展示虚构运营数据。
        </footer>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.local-ops-view {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-width: 1440px;
  width: 100%;
  margin: 0 auto;
  min-width: 0;
}
.ops-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}
.ops-title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.ops-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ops-title-row h1 {
  margin: 0;
  font-size: 19px;
  font-weight: 650;
  color: var(--text-title, #18181b);
}
.ops-title-group p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-sub, #71717a);
}
.ops-scope-badge {
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  font-size: 11px;
  font-weight: 500;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  color: var(--text-body);
}
.ops-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ops-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 32px;
  padding: 5px 12px;
  border: 1px solid var(--border-light);
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--text-title);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui);
}
.ops-ct-panel { display: flex; flex-direction: column; gap: 18px; }
.ops-ct-section { display: flex; flex-direction: column; gap: 10px; }
.ops-ct-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.ops-ct-head h3 { margin: 0; font-size: 14px; font-weight: 650; }
.ops-ct-total { font-size: 12px; color: var(--text-sub, #64748b); font-variant-numeric: tabular-nums; }
.ops-ct-empty { margin: 0; font-size: 12.5px; color: var(--text-muted, #94a3b8); padding: 14px 0; }
.ops-tax-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(156px, 1fr)); gap: 8px; }
.ops-tax-chip {
  display: flex; flex-direction: column; align-items: flex-start; gap: 2px;
  padding: 8px 10px; border-radius: 10px; border: 1px solid var(--border);
  background: var(--surface); cursor: pointer; text-align: left; position: relative;
}
.ops-tax-chip:hover { border-color: var(--border-focus); background: var(--surface-alt); }
.ops-tax-chip.selected { border-color: #2563eb; background: #eff6ff; }
.ops-tax-chip.nonzero .ops-tax-count { color: #b91c1c; }
.ops-tax-label { font-size: 12.5px; font-weight: 600; color: var(--text-title); }
.ops-tax-code { font-size: 10.5px; color: var(--text-muted); font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.ops-tax-count { position: absolute; right: 10px; top: 8px; font-size: 14px; font-variant-numeric: tabular-nums; }
.ops-tax-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 8px; align-items: center; }
.ops-tax-form select,
.ops-tax-form input {
  height: 32px; padding: 0 9px; border-radius: 8px; border: 1px solid var(--border-light);
  background: var(--surface); color: var(--text-title); font: inherit; font-size: 12px;
}
.ops-ann-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
.ops-ann-row {
  display: flex; align-items: center; gap: 10px; padding: 9px 11px;
  border-radius: 10px; border: 1px solid var(--border); background: var(--surface);
}
.ops-ann-tag {
  font-size: 11px; font-weight: 600; color: #9a3412; background: #ffedd5;
  padding: 2px 7px; border-radius: 6px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
}
.ops-ann-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.ops-ann-body strong { font-size: 12.5px; color: var(--text-title); }
.ops-ann-body small { font-size: 11px; color: var(--text-sub); }
.ops-btn:hover:not(:disabled) {
  background: var(--surface-alt);
  border-color: var(--border-focus);
}
.ops-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.ops-btn-primary {
  border-color: var(--primary);
  background: var(--primary);
  color: var(--primary-fg);
}
.ops-btn-primary:hover:not(:disabled) {
  border-color: var(--primary-hover);
  background: var(--primary-hover);
}
.ops-btn-danger {
  border-color: var(--danger-border);
  background: var(--danger-light);
  color: var(--danger-text);
}
.ops-btn-danger:hover:not(:disabled) {
  border-color: var(--danger);
  background: var(--danger-light);
}
.ops-btn-ghost {
  background: transparent;
  border-color: transparent;
}
.ops-btn-ghost:hover:not(:disabled) {
  background: var(--hover-bg);
  border-color: transparent;
}
.ops-alert {
  margin: 0;
  padding: 9px 12px;
  border-radius: var(--radius-md);
  font-size: 12px;
}
.ops-alert-error {
  background: var(--danger-light);
  color: var(--danger-text);
  border: 1px solid var(--danger-border);
}
.ops-alert-info {
  background: var(--surface-alt);
  color: var(--text-title);
  border: 1px solid var(--border-light);
}
.ops-tabs {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px;
  width: fit-content;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface-alt);
}
.ops-tabs button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  padding: 4px 12px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-sub);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui), box-shadow var(--dur-fast) var(--ease-ui);
}
.ops-tabs button:hover:not(.active) {
  color: var(--text-title);
  background: var(--hover-bg);
}
.ops-tabs button.active {
  background: var(--surface);
  color: var(--text-hero);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}
.ops-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 16px;
  align-items: start;
}
.ops-main {
  min-width: 0;
}
.ops-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px;
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
  box-shadow: var(--shadow-sm);
}
.ops-metric-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
.ops-metric-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px;
  border: 1px solid var(--border-subtle);
  border-radius: 11px;
  background: var(--surface-alt);
}
.ops-metric-card span {
  font-size: 12px;
  color: var(--text-sub);
}
.ops-metric-card strong {
  font-size: 22px;
  font-weight: 650;
  color: var(--text-hero);
  font-variant-numeric: tabular-nums;
  line-height: 1.25;
}
.ops-metric-card small {
  font-size: 11px;
  color: var(--text-muted);
}
.ops-usage-note {
  padding: 10px 14px;
  border-radius: 10px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  font-size: 12px;
  color: var(--text-sub);
  margin: 0;
}
.ops-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.ops-toolbar label {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #52525b;
}
.ops-toolbar select {
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--border-light);
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--text-title);
  font: inherit;
  font-size: 12px;
  transition: border-color var(--dur-fast) var(--ease-ui);
}
.ops-toolbar select:focus {
  border-color: var(--border-focus);
  outline: none;
}
.ops-table-wrap {
  width: 100%;
  overflow-x: auto;
  overscroll-behavior-x: contain;
}
.ops-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.ops-table th,
.ops-table td {
  text-align: left;
  padding: 9px 10px;
  border-bottom: 1px solid var(--border-subtle);
  vertical-align: middle;
}
.ops-table tbody tr {
  transition: background-color var(--dur-fast) var(--ease-ui);
}
.ops-table tbody tr:hover {
  background: var(--surface-alt);
}
.ops-table th {
  color: var(--text-sub);
  font-weight: 600;
  white-space: nowrap;
}
.ops-table code {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 11px;
}
.ops-msg-cell {
  max-width: 300px;
  overflow-wrap: anywhere;
}
.ops-state-pill {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 4px;
  font-size: 11px;
  background: #f4f4f5;
  color: #52525b;
  white-space: nowrap;
}
.ops-state-pill[data-state="succeeded"] {
  background: #eef7f1;
  color: #1f6f43;
}
.ops-state-pill[data-state="running"],
.ops-state-pill[data-state="queued"] {
  background: #eff6ff;
  color: #1d4ed8;
}
.ops-state-pill[data-state="failed"],
.ops-state-pill[data-state="interrupted"] {
  background: #fef2f2;
  color: #b91c1c;
}
.ops-confirm-inline {
  display: inline-flex;
  gap: 4px;
}
.ops-empty,
.ops-muted {
  color: #71717a;
  font-size: 12px;
}
.ops-assistant {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px;
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
  box-shadow: var(--shadow-sm);
}
.ops-assistant-head {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #18181b;
}
.ops-assistant-head h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
}
.ops-assistant-desc {
  margin: 0;
  font-size: 12px;
  color: #52525b;
  line-height: 1.55;
}
.ops-findings {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  gap: 8px;
}
.ops-findings li {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.5;
  background: #fafafa;
  color: #3f3f46;
}
.ops-findings li[data-level="warn"] {
  background: #fff7ed;
  color: #9a3412;
}
.ops-findings li[data-level="ok"] {
  background: #eef7f1;
  color: #1f6f43;
}
.ops-boundary-note {
  padding-top: 8px;
  border-top: 1px solid #f4f4f5;
  font-size: 11px;
  color: #71717a;
  line-height: 1.5;
}
@media (max-width: 1024px) {
  .ops-layout {
    grid-template-columns: 1fr;
  }
  .ops-metric-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 520px) {
  .ops-metric-grid {
    grid-template-columns: 1fr;
  }
}
</style>
