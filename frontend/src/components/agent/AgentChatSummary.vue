<script setup lang="ts">
/**
 * Agent 工作台里的「对话页当前进度」只读摘要（P2-5）。
 *
 * 工作台的「规划审阅 / 执行任务」读的是原引擎 Agent 子系统，对话页用的是 v2 会话，
 * 两套状态机各自有确认/执行规则，不能互相写。这里只读对话页当前选中的会话，
 * 让用户在工作台看到「对话里已经有方案 vN」，并一键回去继续，避免以为方案丢了。
 * 只读：不建会话、不改选择、读不到就不显示。
 */
import { onActivated, onMounted, ref } from 'vue';
import { MessageSquare } from 'lucide-vue-next';
import { agentSessionApi, type AgentSessionSnapshot } from '@/services/agent-session-api';
import { useAppStore } from '@/stores/app-state';

const appStore = useAppStore();
const snap = ref<AgentSessionSnapshot | null>(null);

let loading = false;
async function load() {
  // KeepAlive 里首次挂载 onMounted 和 onActivated 都会触发，只读一次
  if (loading) return;
  loading = true;
  try {
    const selection = await agentSessionApi.getSelection('agent');
    if (!selection?.session_id) { snap.value = null; return; }
    snap.value = await agentSessionApi.getSession(selection.session_id);
  } catch {
    snap.value = null; // 摘要是锦上添花，读不到不打扰用户
  } finally {
    loading = false;
  }
}

function summary(s: AgentSessionSnapshot): string {
  const parts: string[] = [];
  if (s.plan) {
    parts.push(`方案 v${s.plan.revision}（${s.plan.mode === 'shots' ? '逐镜' : '策略'}，${s.plan.shots?.length || 0} 镜）`);
  } else {
    parts.push('还没有方案');
  }
  const assets = s.manifest?.assets?.length || 0;
  if (assets) parts.push(`素材 ${assets} 个`);
  if (s.pending_confirmations?.length) parts.push(`${s.pending_confirmations.length} 项待确认`);
  if (s.watching_tasks?.length) parts.push(`${s.watching_tasks.length} 个任务出片中`);
  return parts.join(' · ');
}

// 工作台在 <KeepAlive> 里只挂载一次（App.vue）：每次切回来都要重读，
// 否则先开工作台再去对话，回来看到的永远是第一次读到的（或者什么都没有）。
onMounted(load);
onActivated(load);
</script>

<template>
  <div v-if="snap" class="chat-summary" data-testid="chat-summary">
    <MessageSquare :size="14" />
    <span class="chat-summary-text">
      Agent 对话进行中：{{ summary(snap) }}。对话里的方案和出片不在下面的列表里。
    </span>
    <button type="button" class="ghost-btn" @click="appStore.currentView = 'agent-chat'">去对话继续</button>
  </div>
</template>

<style scoped>
.chat-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  margin: 0 0 10px;
  border-radius: 8px;
  border: 1px solid var(--border-color, rgba(127, 127, 127, 0.25));
  background: var(--bg-secondary, rgba(127, 127, 127, 0.06));
  font-size: 13px;
}
.chat-summary-text { flex: 1; min-width: 0; }
</style>
