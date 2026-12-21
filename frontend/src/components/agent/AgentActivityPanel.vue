<script setup lang="ts">
import { ref, watch } from 'vue';
import type { AgentActivitySummary } from '@/utils/agent-activity';

const props = defineProps<{ summary: AgentActivitySummary }>();
const emit = defineEmits<{ 'focus-confirmations': []; 'focus-step': [id: string] }>();
const expanded = ref(false);
const stateLabels = { running: '执行中', ok: '已完成', failed: '失败', unknown: '结果待核对', waiting: '等待确认', idle: '待开始' };
watch(() => props.summary.runId, () => { expanded.value = false; });
</script>

<template>
  <section v-if="summary.steps.length || summary.taskCount || summary.pendingConfirmations" class="activity-panel"
    data-testid="agent-activity-summary" aria-label="本轮执行摘要">
    <div class="activity-head">
      <button type="button" :aria-expanded="expanded" data-testid="activity-toggle" @click="expanded = !expanded">
        <strong>{{ summary.currentLabel }}</strong><span :class="summary.currentStatus">{{ stateLabels[summary.currentStatus] }}</span>
      </button>
      <button v-if="summary.pendingConfirmations" type="button" data-testid="activity-confirmations" @click="emit('focus-confirmations')">查看待确认</button>
    </div>
    <p>本轮工具：{{ summary.completedTools }} 项完成 · {{ summary.failedTools }} 项失败 · {{ summary.pendingTools }} 项执行中或待核对 · 关联任务 {{ summary.taskCount }} 项</p>
    <ol v-if="expanded" class="activity-steps">
      <li v-for="step in summary.steps" :key="step.id">
        <button type="button" @click="emit('focus-step', step.id)"><span>{{ step.label }}</span><span :class="step.status">{{ stateLabels[step.status] }}</span></button>
        <small v-if="step.error">{{ step.error }}</small>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.activity-panel{flex-shrink:0;padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius-card);background:var(--surface);font-size:12px}
.activity-head,.activity-head>button,.activity-steps button{display:flex;align-items:center;gap:12px;justify-content:space-between}
.activity-head>button:first-child{flex:1;min-width:0}.activity-panel button{border:0;background:transparent;color:var(--text-body);font:inherit;text-align:left;cursor:pointer;padding:4px}.activity-panel button:focus-visible{outline:2px solid var(--brand)}
.activity-panel strong{overflow-wrap:anywhere}.activity-panel p{font-size:11px;color:var(--text-sub);margin-top:4px}.activity-steps{list-style:none;margin:6px 0 0;padding:0;max-height:180px;overflow:auto}.activity-steps button{width:100%}.activity-steps small{color:var(--danger-text);overflow-wrap:anywhere}
.activity-panel .failed{color:var(--danger-text)}.activity-panel .running,.activity-panel .waiting,.activity-panel .unknown{color:var(--warning-text)}.activity-panel .ok{color:var(--success-text)}
</style>
