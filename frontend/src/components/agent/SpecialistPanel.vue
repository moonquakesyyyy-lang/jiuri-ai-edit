<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { AlertCircle, CheckCircle2, ChevronRight, Loader2, Users } from 'lucide-vue-next';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import {
  SPECIALIST_ROLES, specialistApi, type SpecialistRole, type SpecialistRun,
} from '@/services/specialist-api';

const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true });
const store = useAgentSessionStore();
const selected = ref<SpecialistRole[]>(['research', 'script']);
const objective = ref('');
const confirmed = ref(false);
const running = ref(false);
const loading = ref(false);
const error = ref('');
const status = ref('');
const runs = ref<SpecialistRun[]>([]);
const opened = ref(false);
let loadToken = 0;
let requestId = '';
let requestKey = '';

const sessionId = computed(() => store.sessionId || '');
const canRun = computed(() => Boolean(sessionId.value && objective.value.trim()
  && selected.value.length && confirmed.value && !running.value && !store.running));
const disabledReason = computed(() => {
  if (!sessionId.value) return '开始创作后可使用专家协作。';
  if (!objective.value.trim()) return '先填写本次分析目标。';
  if (!selected.value.length) return '请选择至少一个专家角色。';
  if (!confirmed.value) return '请先确认模型调用会按服务商计费。';
  if (store.running) return '当前对话正在执行，请稍后再试。';
  return '';
});

function toggleRole(role: SpecialistRole) {
  selected.value = selected.value.includes(role)
    ? selected.value.filter(item => item !== role)
    : [...selected.value, role].slice(0, 3);
}

function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `specialist-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function togglePanel(event: Event) {
  const next = Boolean((event.target as HTMLDetailsElement | null)?.open);
  opened.value = next;
  if (next) void load();
}

async function load() {
  const sid = sessionId.value;
  if (!sid || !props.active) {
    runs.value = [];
    return;
  }
  const token = ++loadToken;
  loading.value = true;
  error.value = '';
  try {
    const result = await specialistApi.list(sid);
    if (token === loadToken && sid === sessionId.value) runs.value = result;
  } catch (err) {
    if (token === loadToken && sid === sessionId.value) {
      error.value = `读取专家分析失败：${(err as Error).message}`;
    }
  } finally {
    if (token === loadToken) loading.value = false;
  }
}

async function run() {
  const sid = sessionId.value;
  const text = objective.value.trim();
  if (!sid || !text || !selected.value.length || !confirmed.value || running.value || store.running) return;
  const key = JSON.stringify({ sid, text, roles: selected.value });
  if (key !== requestKey || !requestId) {
    requestId = newRequestId();
    requestKey = key;
  }
  running.value = true;
  error.value = '';
  status.value = '';
  try {
    const result = await specialistApi.run(sid, {
      roles: selected.value,
      objective: text,
      client_request_id: requestId,
      confirm_model_calls: true,
    });
    if (sid !== sessionId.value) return;
    runs.value = [result, ...runs.value.filter(item => item.subtask_id !== result.subtask_id)].slice(0, 10);
    requestId = '';
    requestKey = '';
    confirmed.value = false;
    status.value = result.all_failed
      ? '专家分析未完成，请查看失败原因后重试。'
      : result.partial ? '部分专家未完成，已保留其他分析结果。' : `已完成 ${result.reports.length} 位专家的分析。`;
    await store.refresh();
    await store.backfill();
  } catch (err) {
    const message = err instanceof Error ? err.message : '专家分析失败';
    error.value = `${message}。当前输入已保留。`;
    if (/请求编号|失败/.test(message)) {
      requestId = '';
      requestKey = '';
    }
  } finally {
    running.value = false;
  }
}

watch(sessionId, () => {
  runs.value = [];
  error.value = '';
  status.value = '';
  requestId = '';
  requestKey = '';
  if (opened.value) void load();
}, { immediate: true });
watch(() => props.active, active => { if (active && opened.value) void load(); });
</script>

<template>
  <details class="specialist-panel" data-testid="specialist-panel" @toggle="togglePanel">
    <summary>
      <span class="specialist-title"><Users :size="15" aria-hidden="true" />专业协作</span>
      <span class="specialist-meta">{{ runs.length }} 次分析</span>
    </summary>
    <div class="specialist-body">
      <p class="specialist-intro">让独立专家复核资料、脚本、素材或成片；结果会进入当前项目的对话上下文。</p>
      <div class="specialist-roles" data-testid="specialist-roles">
        <button v-for="item in SPECIALIST_ROLES" :key="item.id" type="button" class="specialist-role"
          :class="{ on: selected.includes(item.id) }" :disabled="running"
          :data-testid="`specialist-role-${item.id}`" @click="toggleRole(item.id)">
          <CheckCircle2 v-if="selected.includes(item.id)" :size="12" aria-hidden="true" />
          {{ item.label }}
        </button>
      </div>
      <textarea v-model="objective" data-testid="specialist-objective" rows="2" :disabled="running"
        placeholder="例如：检查这套绘本素材能否支持 30 秒竖屏开场，并指出缺什么。" />
      <label class="specialist-confirm">
        <input v-model="confirmed" data-testid="specialist-confirm-cost" type="checkbox" :disabled="running" />
        使用当前对话模型运行专家分析（按服务商计费）
      </label>
      <div class="specialist-actions">
        <span v-if="disabledReason && !running" class="specialist-reason" data-testid="specialist-disabled-reason">{{ disabledReason }}</span>
        <button type="button" class="specialist-run" data-testid="specialist-run" :disabled="!canRun" @click="run">
          <Loader2 v-if="running" :size="13" class="spin" aria-hidden="true" />
          <Users v-else :size="13" aria-hidden="true" />
          {{ running ? '专家分析中…' : '开始专家分析' }}
        </button>
      </div>
      <p v-if="loading" class="specialist-note">正在读取已有分析…</p>
      <p v-if="error" class="specialist-error" role="alert" data-testid="specialist-error"><AlertCircle :size="13" />{{ error }}</p>
      <p v-if="status" class="specialist-ok" role="status" data-testid="specialist-status">{{ status }}</p>

      <article v-for="run in runs" :key="run.subtask_id" class="specialist-run-card" :data-testid="`specialist-run-${run.subtask_id}`">
        <header>
          <strong>{{ run.objective }}</strong>
          <span>{{ run.created_at }}</span>
        </header>
        <p v-if="run.evidence_stale" class="specialist-warning">分析期间项目证据已变化，请核对最新资料。</p>
        <p v-if="run.all_failed" class="specialist-error">所有角色均未完成。</p>
        <details v-for="item in run.reports" :key="item.role" class="specialist-report" :open="run.reports.length === 1">
          <summary>
            <span>{{ item.label }}</span>
            <span v-if="item.ok" class="specialist-confidence">{{ item.report?.confidence || 'low' }}</span>
            <span v-else class="specialist-failed">未完成</span>
            <ChevronRight :size="12" aria-hidden="true" />
          </summary>
          <template v-if="item.ok && item.report">
            <p class="specialist-summary">{{ item.report.summary }}</p>
            <ul class="specialist-findings">
              <li v-for="(finding, index) in item.report.findings" :key="index" :class="`severity-${finding.severity}`">
                <strong>{{ finding.point }}</strong>
                <span v-if="finding.evidence">{{ finding.evidence }}</span>
                <small v-if="finding.source_ids.length">来源：{{ finding.source_ids.join('、') }}</small>
              </li>
            </ul>
            <p v-if="item.report.next_actions.length" class="specialist-next"><strong>下一步：</strong>{{ item.report.next_actions.join('；') }}</p>
            <p v-if="item.report.limitations" class="specialist-limitations">限制：{{ item.report.limitations }}</p>
          </template>
          <p v-else class="specialist-error">{{ item.error?.message || '专家未返回有效结果' }}</p>
        </details>
      </article>
    </div>
  </details>
</template>

<style scoped>
.specialist-panel { border: 1px solid #e6e8ec; border-radius: 12px; background: #fff; color: #1f2328; overflow: hidden; }
.specialist-panel > summary { display: flex; align-items: center; justify-content: space-between; padding: 11px 14px; cursor: pointer; list-style: none; font-size: 13px; font-weight: 600; }
.specialist-panel > summary::-webkit-details-marker { display: none; }
.specialist-title { display: inline-flex; gap: 6px; align-items: center; }
.specialist-meta { font-size: 11px; color: #8b929c; font-weight: 400; }
.specialist-body { padding: 0 14px 13px; border-top: 1px solid #f0f1f3; }
.specialist-intro { margin: 10px 0; font-size: 12px; line-height: 1.5; color: #6b7280; }
.specialist-roles { display: flex; flex-wrap: wrap; gap: 5px; }
.specialist-role { display: inline-flex; align-items: center; gap: 3px; border: 1px solid #e3e6ea; background: #fafbfc; color: #667085; border-radius: 999px; padding: 4px 8px; font-size: 11px; cursor: pointer; }
.specialist-role.on { border-color: #2f6fed; color: #2f6fed; background: #eef4ff; }
.specialist-role:disabled { opacity: .6; cursor: wait; }
.specialist-body textarea { width: 100%; box-sizing: border-box; margin-top: 8px; padding: 7px 9px; border: 1px solid #e3e6ea; border-radius: 8px; font: inherit; font-size: 12px; resize: vertical; }
.specialist-confirm { display: flex; gap: 6px; align-items: flex-start; margin-top: 7px; font-size: 11px; color: #6b7280; line-height: 1.4; }
.specialist-actions { display: flex; align-items: center; justify-content: flex-end; gap: 8px; margin-top: 8px; }
.specialist-reason { margin-right: auto; font-size: 11px; color: #9aa1ab; }
.specialist-run { display: inline-flex; gap: 5px; align-items: center; border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; background: var(--surface); color: var(--text-body); font-size: 11px; cursor: pointer; }
.specialist-run:disabled { opacity: .45; cursor: not-allowed; }
.specialist-note { font-size: 11px; color: #8b929c; }
.specialist-error { display: flex; gap: 5px; align-items: flex-start; font-size: 11px; color: #b42318; line-height: 1.4; }
.specialist-ok { font-size: 11px; color: #067647; }
.specialist-warning { font-size: 11px; color: #b54708; }
.specialist-run-card { margin-top: 10px; padding-top: 9px; border-top: 1px dashed #e6e8ec; }
.specialist-run-card > header { display: flex; gap: 7px; justify-content: space-between; font-size: 11px; color: #8b929c; }
.specialist-run-card > header strong { color: #344054; font-size: 12px; font-weight: 600; }
.specialist-report { margin-top: 6px; font-size: 11px; }
.specialist-report > summary { display: flex; align-items: center; gap: 5px; cursor: pointer; list-style: none; color: #475467; }
.specialist-report > summary::-webkit-details-marker { display: none; }
.specialist-report > summary svg { margin-left: auto; }
.specialist-report[open] > summary svg { transform: rotate(90deg); }
.specialist-confidence { color: #2f6fed; }
.specialist-failed { color: #b42318; }
.specialist-summary { margin: 6px 0; color: #475467; line-height: 1.5; }
.specialist-findings { margin: 0; padding-left: 16px; color: #667085; }
.specialist-findings li { margin: 3px 0; line-height: 1.45; }
.specialist-findings li span { display: block; }
.specialist-findings li small { color: #98a2b3; }
.specialist-findings .severity-warning strong { color: #b54708; }
.specialist-findings .severity-critical strong { color: #b42318; }
.specialist-next, .specialist-limitations { margin: 5px 0 0; color: #667085; line-height: 1.45; }
.specialist-limitations { color: #98a2b3; }
.spin { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
