<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  agentRunChangesApi,
  type AgentRunChange,
  type AgentRunChangeUndoResult,
} from '@/services/agent-run-changes-api';

const props = withDefaults(defineProps<{
  sessionId: string;
  runId: string;
  activeRunId?: string;
  projectBusy?: boolean;
  archived?: boolean;
  disabled?: boolean;
}>(), {
  activeRunId: '',
  projectBusy: false,
  archived: false,
  disabled: false,
});

const emit = defineEmits<{
  applied: [result: AgentRunChangeUndoResult];
  error: [message: string];
}>();

const changes = ref<AgentRunChange[]>([]);
const loading = ref(false);
const error = ref('');
const undoing = ref('');
const loadedRun = ref('');
let loadToken = 0;

const undoableCount = computed(() => changes.value.filter((item) => canUndo(item)).length);

function describe(change: AgentRunChange): string {
  if (change.kind === 'plan') {
    const changed = change.summary.options_changed?.length || 0;
    return `${change.summary.mode || '方案'} · ${change.summary.shot_count || 0} 镜`
      + (changed ? ` · 参数变更 ${changed} 项` : '');
  }
  if (change.kind === 'story_draft') {
    return `${change.summary.title || '未命名'} · ${change.summary.episode_count || 0} 集`
      + ` · ${change.summary.shot_count || 0} 镜`;
  }
  return `${change.summary.title || '未命名'} · ${change.summary.segment_count || 0} 段`;
}

function blockedReason(change: AgentRunChange): string {
  if (props.archived) return '作品已归档，恢复后才能撤销';
  if (props.projectBusy) return '当前作品有任务或确认待处理，完成后再撤销';
  if (props.activeRunId) return '本轮或当前作品仍在执行，结束后才能撤销';
  if (props.disabled) return '当前面板暂不可操作';
  return change.undo_blocked_reason || '该变更当前不可撤销';
}

function canUndo(change: AgentRunChange): boolean {
  return change.reversible && !props.archived && !props.projectBusy
    && !props.activeRunId && !props.disabled && !undoing.value;
}

function requestId(): string {
  return `undo_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

async function load(): Promise<void> {
  const sessionId = props.sessionId;
  const runId = props.runId;
  const token = ++loadToken;
  if (!sessionId || !runId) {
    changes.value = [];
    loadedRun.value = '';
    loading.value = false;
    error.value = '';
    return;
  }
  loading.value = true;
  error.value = '';
  try {
    const data = await agentRunChangesApi.list(sessionId, runId);
    if (token !== loadToken) return;
    changes.value = data.changes || [];
    loadedRun.value = runId;
  } catch (err) {
    if (token !== loadToken) return;
    changes.value = [];
    error.value = (err as Error).message || '读取本轮修改失败';
  } finally {
    if (token === loadToken) loading.value = false;
  }
}

async function undo(change: AgentRunChange): Promise<void> {
  if (!canUndo(change)) return;
  undoing.value = change.change_id;
  error.value = '';
  try {
    const result = await agentRunChangesApi.undo(
      props.sessionId, props.runId, change.change_id,
      {
        expected_revision: change.after_revision,
        client_request_id: requestId(),
        confirm_undo: true,
      }
    );
    emit('applied', result);
    await load();
  } catch (err) {
    error.value = (err as Error).message || '撤销失败';
    emit('error', error.value);
  } finally {
    undoing.value = '';
  }
}

watch([() => props.sessionId, () => props.runId], () => { void load(); }, { immediate: true });
</script>

<template>
  <section class="run-changes" data-testid="agent-run-changes" aria-label="本轮修改与撤销">
    <header>
      <strong>本轮修改</strong>
      <span v-if="changes.length">{{ undoableCount }} / {{ changes.length }} 项可撤销</span>
      <span v-else-if="loading">读取中</span>
    </header>
    <p class="hint">撤销会新增一个修订，不删除历史；任务、媒体和确认记录不变。</p>
    <p v-if="error" class="error" role="alert" data-testid="run-change-error">{{ error }}</p>
    <p v-if="loading" class="muted" data-testid="run-change-loading">正在读取本轮修改…</p>
    <p v-else-if="!changes.length" class="muted" data-testid="run-change-empty">
      {{ loadedRun ? '本轮没有可证明归属的修改' : '选择一轮对话后查看修改' }}
    </p>
    <ul v-else class="change-list">
      <li v-for="change in changes" :key="change.change_id" data-testid="run-change">
        <div class="change-head">
          <strong>{{ change.label }}</strong>
          <span class="rev">当前 v{{ change.current_revision }}</span>
        </div>
        <p>{{ describe(change) }}</p>
        <div class="change-foot">
          <small v-if="!canUndo(change)" data-testid="run-change-blocked">{{ blockedReason(change) }}</small>
          <small v-else>证据：{{ change.evidence.event_type }} #{{ change.evidence.event_seq }}</small>
          <button type="button" data-testid="run-change-undo"
            :disabled="!canUndo(change)" @click="undo(change)">
            {{ undoing === change.change_id ? '撤销中…' : '撤销此项' }}
          </button>
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.run-changes{display:flex;flex-direction:column;gap:6px;padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius-card);background:var(--surface);font-size:12px}
header,.change-head,.change-foot{display:flex;align-items:center;gap:8px;justify-content:space-between}
header span,.rev,.muted{color:var(--text-sub);font-size:11px}
.hint{color:var(--text-sub);font-size:11px}
.error{color:var(--danger-text);overflow-wrap:anywhere}
.change-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.change-list li{padding:8px;border:1px solid var(--border);border-radius:8px;background:var(--surface-raised,transparent)}
.change-list p{margin:2px 0 6px;color:var(--text-body)}
.change-foot small{overflow-wrap:anywhere;color:var(--warning-text)}
.change-foot button{border:1px solid var(--border);border-radius:6px;background:transparent;color:var(--text-body);font:inherit;padding:4px 8px;cursor:pointer}
.change-foot button:disabled{opacity:.45;cursor:not-allowed}
.change-foot button:focus-visible{outline:2px solid var(--brand)}
</style>
