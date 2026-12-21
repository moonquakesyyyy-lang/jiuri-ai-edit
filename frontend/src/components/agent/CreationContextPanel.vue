<script setup lang="ts">
import { computed } from 'vue';
import { ArrowUpRight, CheckCircle2, ClipboardList, Files, Film, History, WandSparkles, Wrench } from 'lucide-vue-next';
import { useAgentSessionStore, type ToolCard } from '@/stores/agent-session-store';
import { useTaskStore } from '@/stores/task-store';

const props = defineProps<{ selectedShotIndex?: number | null }>();
const emit = defineEmits<{
  'select-shot': [index: number];
  'focus-plan': [];
  'focus-task': [taskId: string];
  'use-shot': [index: number];
}>();
const sessionStore = useAgentSessionStore();
const taskStore = useTaskStore();
const snapshot = computed(() => sessionStore.sessionId
  && sessionStore.snapshot?.session.session_id === sessionStore.sessionId ? sessionStore.snapshot : null);
const plan = computed(() => {
  const candidate = snapshot.value?.plan;
  return candidate && candidate.session_id === sessionStore.sessionId ? candidate : null;
});
const shots = computed(() => plan.value?.shots.slice(0, 60).map((shot, index) => ({ ...shot, index })) ?? []);
const assets = computed(() => snapshot.value?.manifest.assets ?? []);
const confirmations = computed(() => snapshot.value?.pending_confirmations.length ?? 0);
const currentEvents = computed(() => sessionStore.events.filter(event => event.session_id === sessionStore.sessionId));
const toolPolicy = computed(() => snapshot.value?.tool_policy ?? null);
const availableToolCount = computed(() => toolPolicy.value?.tools?.length ?? 0);
const toolLabels = computed(() => new Map((snapshot.value?.tools ?? []).map(tool => [tool.name, tool.label])));
const unavailableTools = computed(() => (toolPolicy.value?.unavailable ?? [])
  .filter(item => item && typeof item.tool === 'string' && typeof item.reason === 'string' && item.reason.trim()));
const results = computed(() => {
  const keys = new Set(currentEvents.value.filter(event => event.type === 'execution_result')
    .map(event => `${event.seq}:${String(event.payload?.task_id || '')}`));
  return sessionStore.executionResults.filter(result => keys.has(`${result.seq}:${result.task_id}`));
});
const taskIds = computed(() => [...new Set([
  ...(snapshot.value?.watching_tasks ?? []), ...results.value.map(result => result.task_id),
].filter(Boolean))]);
const tasks = computed(() => taskIds.value.map(id => {
  const result = [...results.value].reverse().find(item => item.task_id === id);
  const task = taskStore.taskMap[id];
  const state = result?.state || task?.state || '';
  return { id, state, stage: task?.state === state ? task.stage : '' };
}));
const steps = computed(() => {
  const keys = new Set(currentEvents.value
    .filter(event => event.type === 'tool_started' || event.type === 'tool_result')
    .map(event => `${event.seq}:${String(event.payload?.tool_call_id || '')}`));
  return sessionStore.toolCards.filter(card => keys.has(`${card.seq}:${card.id}`)).slice(-6).reverse();
});
const selectedShot = computed(() => shots.value.find(shot => shot.index === props.selectedShotIndex));
const taskStates: Record<string, string> = {
  queued: '排队中', running: '执行中', cancelling: '取消中', succeeded: '已完成', failed: '失败', cancelled: '已取消',
};
const stepStates: Record<ToolCard['status'], string> = {
  running: '执行中', ok: '已完成', failed: '失败', unknown: '未收到结果',
};
const stageLabels: Record<string, string> = {
  empty: '等待需求',
  materials: '素材准备',
  plan: '方案设计',
  story: '故事分镜',
  speech: '口播配音',
  subtitle: '字幕处理',
  precut: '精剪准备',
  pending: '等待处理',
  unknown: '状态待确认',
  result: '查看结果',
  archived: '已归档',
  idle: '空闲', ready: '就绪',
  discover: '了解能力', research: '调研资料',
  inspect: '检查素材', prepare: '准备素材',
  planning: '方案设计', propose: '方案设计', design: '方案设计',
  edit: '调整方案', revise: '调整方案',
  preview: '预览成片',
  confirm: '等待确认', confirmation: '等待确认',
  render: '制作执行', rendering: '制作执行', execute: '制作执行', executing: '制作执行',
  run: '制作执行', running: '制作执行',
  review: '检查结果', verify: '检查结果', verifying: '检查结果',
  done: '已完成', complete: '已完成', completed: '已完成',
};
function stageText(value?: string): string {
  const stage = String(value ?? '').trim();
  if (!stage) return '阶段未知';
  if (/[\u3400-\u9fff]/.test(stage)) return stage;
  return stageLabels[stage.toLowerCase()] || '当前阶段';
}
function toolLabel(name: string): string {
  const label = toolLabels.value.get(name);
  const text = typeof label === 'string' ? label.trim() : '';
  return text && text.toLowerCase() !== 'unknown' ? text : '相关能力';
}
function sources(card: ToolCard) {
  if (card.tool !== 'research_web' || card.status !== 'ok' || !Array.isArray(card.result?.sources)) return [];
  return card.result.sources.flatMap((value: unknown) => {
    if (!value || typeof value !== 'object') return [];
    const source = value as Record<string, unknown>;
    if (typeof source.url !== 'string') return [];
    try {
      const url = new URL(source.url);
      if (!['http:', 'https:'].includes(url.protocol)) return [];
      return [{ url: url.href, title: typeof source.title === 'string' ? source.title : url.hostname }];
    } catch { return []; }
  }).slice(0, 3);
}
function stepTask(card: ToolCard): string {
  const id = card.result?.task_id ?? card.args.task_id;
  return typeof id === 'string' && taskIds.value.includes(id) ? id : '';
}
function isCurrentPlan(card: ToolCard): boolean {
  if (!plan.value || card.status !== 'ok') return false;
  const resultPlan = card.result?.plan as Record<string, unknown> | undefined;
  if (resultPlan) return resultPlan.plan_id === plan.value.plan_id && resultPlan.revision === plan.value.revision;
  return card.result?.plan_revision === plan.value.revision;
}
function seconds(value: number): string {
  return Number.isFinite(value) ? `${Number(value.toFixed(1))}s` : '—';
}
</script>

<template>
  <details class="creation-context" open data-testid="creation-context-panel">
    <summary class="context-summary">
      <span><ClipboardList :size="16" aria-hidden="true" />当前创作</span>
      <span class="summary-counts">{{ plan ? `方案 v${plan.revision}` : '待形成方案' }} · {{ assets.length }} 素材</span>
    </summary>
    <div class="context-content">
      <section class="context-section" data-testid="context-plan">
        <div class="section-heading"><h3><WandSparkles :size="14" aria-hidden="true" />当前方案</h3>
          <button v-if="plan" type="button" class="context-action" data-testid="context-focus-plan" @click="emit('focus-plan')">查看方案<ArrowUpRight :size="12" aria-hidden="true" /></button>
        </div>
        <template v-if="plan">
          <p class="context-value">{{ plan.mode === 'shots' ? '逐镜方案' : '策略方案' }} · v{{ plan.revision }} · {{ plan.shots.length }} 镜</p>
          <p v-if="plan.rationale" class="context-caption rationale">{{ plan.rationale }}</p>
        </template>
        <p v-else class="context-caption">在对话中描述目标，形成创作方案。</p>
      </section>

      <section v-if="toolPolicy" class="context-section tool-policy" data-testid="context-tool-policy">
        <div class="section-heading"><h3><Wrench :size="14" aria-hidden="true" />工具可用性</h3>
          <span class="context-caption" data-testid="context-tool-policy-count">可用 {{ availableToolCount }} 项</span>
        </div>
        <p class="context-value" data-testid="context-tool-policy-stage">当前阶段：{{ stageText(toolPolicy.stage) }}</p>
        <details v-if="unavailableTools.length" class="tool-unavailable" data-testid="context-tool-unavailable">
          <summary>查看 {{ unavailableTools.length }} 项不可用原因</summary>
          <ul class="tool-unavailable-list">
            <li v-for="(item, index) in unavailableTools" :key="`${item.tool}-${index}`">
              <span class="tool-label">{{ toolLabel(item.tool) }}</span>
              <span class="tool-reason">{{ item.reason }}</span>
            </li>
          </ul>
        </details>
        <p v-else-if="availableToolCount" class="context-caption">本地前提已满足。</p>
      </section>

      <section class="context-section" data-testid="context-shots">
        <div class="section-heading"><h3><Film :size="14" aria-hidden="true" />镜头导航</h3>
          <span v-if="selectedShot" class="context-caption" data-testid="context-selected-shot">当前第 {{ selectedShot.index + 1 }} 镜</span>
        </div>
        <ol v-if="plan && shots.length" class="shot-list">
          <li v-for="shot in shots" :key="`${plan.plan_id}-${plan.revision}-${shot.index}`">
            <button type="button" class="shot-button" :class="{ selected: selectedShotIndex === shot.index }"
              :aria-current="selectedShotIndex === shot.index ? 'true' : undefined" :data-shot-index="shot.index" :data-testid="`context-shot-${shot.index}`"
              @click="emit('select-shot', shot.index)">
              <span class="shot-number">{{ shot.index + 1 }}</span><span class="shot-name">{{ shot.asset_name || assets.find(asset => asset.asset_id === shot.asset_id)?.name || shot.asset_id }}</span>
              <span class="shot-time">{{ seconds(shot.timeline_end_seconds - shot.timeline_start_seconds) }}</span>
            </button>
          </li>
        </ol>
        <p v-else class="context-caption">逐镜方案生成后可在这里定位镜头。</p>
        <button v-if="selectedShot" type="button" class="context-action use-shot" data-testid="context-use-shot" @click="emit('use-shot', selectedShot.index)">围绕这一镜提需求<ArrowUpRight :size="12" aria-hidden="true" /></button>
      </section>

      <section class="context-section" data-testid="context-assets">
        <div class="section-heading"><h3><Files :size="14" aria-hidden="true" />素材清单</h3><span class="context-caption">{{ assets.length }} 个</span></div>
        <ul v-if="assets.length" class="asset-list"><li v-for="asset in assets.slice(0, 4)" :key="asset.asset_id" :title="asset.name">{{ asset.name }}</li></ul>
        <p v-else class="context-caption">选定素材后在这里查看清单。</p>
        <p v-if="assets.length > 4" class="context-caption">另有 {{ assets.length - 4 }} 个素材</p>
      </section>

      <section class="context-section" data-testid="context-confirmations">
        <div class="section-heading"><h3><CheckCircle2 :size="14" aria-hidden="true" />待确认</h3><span class="context-value" data-testid="context-confirmation-count">{{ confirmations }} 项</span></div>
        <p v-if="confirmations" class="context-caption">在对话中核对执行摘要后确认。</p>
      </section>

      <section class="context-section" data-testid="context-tasks">
        <div class="section-heading"><h3><ClipboardList :size="14" aria-hidden="true" />会话任务</h3><span class="context-caption">{{ tasks.length }} 个</span></div>
        <ul v-if="tasks.length" class="task-list"><li v-for="task in tasks.slice(-5).reverse()" :key="task.id">
          <button type="button" class="task-button" data-testid="context-focus-task" :data-task-id="task.id" :data-context-task="task.id" @click="emit('focus-task', task.id)">
            <span class="task-id" :title="task.id">{{ task.id }}</span><span class="status" :class="task.state">{{ taskStates[task.state] || task.state || '等待任务状态' }}</span>
            <span v-if="task.stage" class="task-stage">{{ task.stage }}</span>
          </button>
        </li></ul>
        <p v-else class="context-caption">执行任务关联后在这里查看。</p>
        <p v-if="tasks.length > 5" class="context-caption">显示最近 5 个任务</p>
      </section>

      <section class="context-section" data-testid="context-trace">
        <div class="section-heading"><h3><History :size="14" aria-hidden="true" />执行轨迹</h3><span class="context-caption">最近步骤</span></div>
        <ol v-if="steps.length" class="trace-list"><li v-for="step in steps" :key="step.key" :data-context-step="step.key">
          <div class="step-heading"><span class="step-label">{{ step.label }}</span><span class="status" :class="step.status">{{ stepStates[step.status] }}</span></div>
          <p v-if="step.error" class="context-caption step-error">{{ step.error }}</p>
          <ul v-if="sources(step).length" class="source-list"><li v-for="source in sources(step)" :key="source.url"><a :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.title || source.url }}<ArrowUpRight :size="11" aria-hidden="true" /></a></li></ul>
          <div v-if="isCurrentPlan(step) || stepTask(step)" class="step-actions">
            <button v-if="isCurrentPlan(step)" type="button" class="context-action" data-testid="trace-focus-plan" @click="emit('focus-plan')">定位方案</button>
            <button v-if="stepTask(step)" type="button" class="context-action" data-testid="trace-focus-task" @click="emit('focus-task', stepTask(step))">查看任务</button>
          </div>
        </li></ol>
        <p v-else class="context-caption">调研、方案调整与执行步骤会记录在这里。</p>
      </section>
    </div>
  </details>
</template>

<style scoped>
.creation-context { min-width: 0; border: 1px solid var(--border); border-radius: 10px; background: var(--surface-card); color: var(--text-body); }
.context-summary { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px; cursor: pointer; list-style: none; }
.context-summary::-webkit-details-marker { display: none; }
.context-summary > span:first-child, h3 { display: flex; align-items: center; gap: 6px; }
.context-summary > span:first-child { font-size: 13px; font-weight: 650; }
.summary-counts, .context-caption, .shot-time { font-size: 11px; color: var(--text-muted); }
.context-content { padding: 0 12px; }
.context-section { padding: 11px 0; border-top: 1px solid var(--border); }
.section-heading, .step-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
h3 { font-size: 12px; margin: 0; font-weight: 600; }
p { margin: 7px 0 0; line-height: 1.6; overflow-wrap: anywhere; }
.context-value { font-size: 12px; }
.tool-unavailable { margin-top: 6px; }
.tool-unavailable > summary { color: var(--text-muted); cursor: pointer; font-size: 11px; }
.tool-unavailable > summary:hover { color: var(--text-body); }
.tool-unavailable-list { list-style: none; margin: 6px 0 0; padding: 0; max-height: 150px; overflow-y: auto; }
.tool-unavailable-list li { display: grid; gap: 2px; padding: 6px 0; border-top: 1px dashed var(--border); }
.tool-label { font-size: 11px; font-weight: 600; }
.tool-reason { color: var(--text-muted); font-size: 11px; line-height: 1.5; }
.rationale { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
button, a { font: inherit; }
button { cursor: pointer; }
.context-action { display: inline-flex; align-items: center; gap: 3px; padding: 3px 0; border: 0; background: transparent; color: var(--primary-text); font-size: 11px; }
.context-action:hover, a:hover { text-decoration: underline; }
.shot-list, .asset-list, .task-list, .trace-list, .source-list { list-style: none; padding: 0; margin: 8px 0 0; }
.shot-list { max-height: 210px; overflow-y: auto; }
.shot-button { display: flex; align-items: center; gap: 7px; width: 100%; padding: 7px 5px; border: 1px solid transparent; border-radius: 6px; background: transparent; text-align: left; color: var(--text-body); font-size: 12px; }
.shot-button:hover, .task-button:hover { background: var(--hover-bg); }
.shot-button.selected { border-color: var(--border-focus); background: var(--active-bg); }
.shot-number { color: var(--text-muted); width: 18px; text-align: center; flex-shrink: 0; }
.shot-name, .task-id { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.shot-time { flex-shrink: 0; }
.use-shot { margin-top: 7px; }
.asset-list li { padding: 3px 0; font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-button { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; width: 100%; border: 0; border-radius: 5px; padding: 6px 3px; background: transparent; text-align: left; color: var(--text-body); font-size: 11px; }
.task-stage { width: 100%; color: var(--text-muted); overflow-wrap: anywhere; }
.status { color: var(--text-muted); font-size: 10px; flex-shrink: 0; }
.status.ok, .status.succeeded { color: var(--success, #16a34a); }
.status.failed, .step-error { color: var(--danger, #dc2626); }
.trace-list > li { padding: 8px 0; border-bottom: 1px dashed var(--border); }
.trace-list > li:last-child { border: 0; }
.step-label { min-width: 0; font-size: 11px; overflow-wrap: anywhere; }
.source-list a { display: inline-flex; align-items: baseline; gap: 3px; color: var(--primary-text); font-size: 11px; overflow-wrap: anywhere; }
.source-list li { margin-top: 4px; }
.step-actions { display: flex; gap: 12px; margin-top: 4px; }
button:focus-visible, a:focus-visible, summary:focus-visible { outline: 2px solid var(--border-focus); outline-offset: 2px; }
@media (max-width: 760px) {
  .context-summary { flex-wrap: wrap; }
  .context-summary::after { content: '展开 / 收起'; font-size: 10px; color: var(--text-muted); }
  .shot-list { max-height: 150px; }
}
</style>
