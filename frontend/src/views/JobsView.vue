<script setup lang="ts">
/**
 * 出片监视器（原引擎任务）。
 *
 * 任务列表走 SSE（后端把轮询适配成事件流），断线自动重连，
 * 连续失败降级为前端轮询；日志按 `after` 游标增量拉取，不重复不丢行。
 */
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue';
import {
  AlertCircle,
  Ban,
  Loader2,
  RefreshCw,
  Trash2,
  Wifi,
  WifiOff,
  ListVideo,
} from 'lucide-vue-next';
import type { LegacyJob } from '@/types/legacy';
import { LEGACY_ACTIVE_STATES } from '@/types/legacy';
import { legacyApi } from '@/services/legacy-api';
import { LegacyJobsStream, type StreamMode } from '@/services/legacy-jobs-stream';
import { useAppStore } from '@/stores/app-state';

const appStore = useAppStore();

const jobs = ref<LegacyJob[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const selectedId = ref('');
const statusFilter = ref<'all' | 'active' | 'done' | 'failed'>('all');
const mode = ref<StreamMode>('connecting');

const logLines = ref<string[]>([]);
const logCursor = ref(0);
const logEof = ref(false);
const logLoading = ref(false);
const acting = ref(false);

let stream: LegacyJobsStream | null = null;
let logTimer: ReturnType<typeof setInterval> | null = null;

// 「在跑」的定义与重启守卫共用一份，见 LEGACY_ACTIVE_STATES 的注释
const ACTIVE_STATES = LEGACY_ACTIVE_STATES;

const selected = computed<LegacyJob | null>(
  () => jobs.value.find((job) => job.id === selectedId.value) ?? null
);

const filtered = computed(() => {
  return jobs.value.filter((job) => {
    const state = job.state || job.status;
    if (statusFilter.value === 'active') return ACTIVE_STATES.includes(state);
    if (statusFilter.value === 'done') return state === 'done';
    if (statusFilter.value === 'failed') return state === 'failed' || state === 'cancelled';
    return true;
  });
});

const counts = computed(() => {
  let active = 0;
  let done = 0;
  let failed = 0;
  for (const job of jobs.value) {
    const state = job.state || job.status;
    if (ACTIVE_STATES.includes(state)) active += 1;
    else if (state === 'done') done += 1;
    else if (state === 'failed' || state === 'cancelled') failed += 1;
  }
  return { active, done, failed, total: jobs.value.length };
});

const modeLabel = computed(() => {
  switch (mode.value) {
    case 'sse':
      return '实时推送';
    case 'polling':
      return '轮询降级';
    case 'connecting':
      return '连接中';
    default:
      return '已停止';
  }
});

function statusText(job: LegacyJob): string {
  const state = job.state || job.status;
  const map: Record<string, string> = {
    queued: '排队中',
    running: '运行中',
    cancelling: '取消中',
    done: '已完成',
    failed: '失败',
    cancelled: '已取消',
    interrupted: '已中断',
  };
  return map[state] ?? state ?? '未知';
}

function statusClass(job: LegacyJob): string {
  const state = job.state || job.status;
  if (state === 'done') return 'ok';
  if (state === 'failed') return 'bad';
  if (state === 'cancelled' || state === 'interrupted') return 'muted';
  if (ACTIVE_STATES.includes(state)) return 'live';
  return 'muted';
}

function progressOf(job: LegacyJob): number {
  const raw = job.progress;
  if (typeof raw !== 'number' || !Number.isFinite(raw)) return 0;
  const pct = raw <= 1 ? raw * 100 : raw;
  return Math.max(0, Math.min(100, Math.round(pct)));
}

function onJobs(next: LegacyJob[]) {
  jobs.value = next;
  if (!selectedId.value && next.length > 0) {
    selectedId.value = next[0].id;
  }
}

async function loadOnce() {
  loading.value = true;
  error.value = null;
  try {
    const res = await legacyApi.listJobs();
    onJobs(res.jobs ?? []);
  } catch (err) {
    error.value = (err as Error).message;
  } finally {
    loading.value = false;
  }
}

function startStream() {
  stream?.stop();
  stream = new LegacyJobsStream({
    onJobs,
    onModeChange: (next) => {
      mode.value = next;
    },
    onError: (message) => {
      console.warn('[Jobs] 事件流异常:', message);
    },
  });
  stream.start();
}

async function fetchLog(reset = false) {
  const jobId = selectedId.value;
  if (!jobId) return;
  if (reset) {
    logLines.value = [];
    logCursor.value = 0;
    logEof.value = false;
  }
  if (logEof.value) return;
  logLoading.value = true;
  try {
    const res = await legacyApi.getJobLog(jobId, logCursor.value);
    if (jobId !== selectedId.value) return;
    if (res.lines.length > 0) {
      logLines.value.push(...res.lines);
    }
    logCursor.value = res.next ?? logCursor.value + res.lines.length;
    logEof.value = res.eof;
  } catch (err) {
    console.warn('[Jobs] 日志拉取失败:', (err as Error).message);
  } finally {
    logLoading.value = false;
  }
}

function stopLogTimer() {
  if (logTimer) {
    clearInterval(logTimer);
    logTimer = null;
  }
}

function syncLogTimer() {
  stopLogTimer();
  const job = selected.value;
  if (!job) return;
  const state = job.state || job.status;
  if (!ACTIVE_STATES.includes(state)) return;
  logTimer = setInterval(() => {
    void fetchLog(false);
  }, 1000);
}

async function cancelJob(job: LegacyJob) {
  acting.value = true;
  try {
    await legacyApi.cancelJob(job.id);
    appStore.addToast({ type: 'info', title: '已请求取消', message: job.name || job.id });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '取消失败', message: (err as Error).message });
  } finally {
    acting.value = false;
  }
}

async function deleteJob(job: LegacyJob) {
  if (!window.confirm(`删除任务「${job.name || job.id}」的记录？`)) return;
  acting.value = true;
  try {
    await legacyApi.deleteJob(job.id);
    jobs.value = jobs.value.filter((item) => item.id !== job.id);
    if (selectedId.value === job.id) selectedId.value = '';
    appStore.addToast({ type: 'success', title: '已删除任务记录' });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '删除失败', message: (err as Error).message });
  } finally {
    acting.value = false;
  }
}

watch(selectedId, () => {
  void fetchLog(true);
  syncLogTimer();
});

watch(
  () => selected.value?.state,
  () => {
    syncLogTimer();
    if (selected.value && !ACTIVE_STATES.includes(selected.value.state)) {
      void fetchLog(false);
    }
  }
);

onMounted(async () => {
  document.addEventListener('visibilitychange', onVisibilityChange);
  await loadOnce();
  startStream();
});

// KeepAlive：切到别的页面时停掉事件流和 1 秒一次的日志轮询（以前切走后仍一直在跑），
// 切回来再接上，并立刻补一次快照。
let deactivated = false;

/**
 * 窗口最小化/被挡住不算离开页面：任务在后台照跑，但没必要每秒拉日志、
 * 也不必维持事件流。先全停，回到前台补一次快照再接上，状态不会丢。
 */
let hiddenPaused = false;
function pauseForHidden() {
  hiddenPaused = true;
  stream?.stop();
  stream = null;
  stopLogTimer();
}
function onVisibilityChange() {
  if (deactivated) return;
  if (document.visibilityState === 'hidden') {
    if (!hiddenPaused) pauseForHidden();
    return;
  }
  if (!hiddenPaused) return;
  hiddenPaused = false;
  void loadOnce();
  startStream();
  syncLogTimer();
  void fetchLog(false);
}

onDeactivated(() => {
  deactivated = true;
  hiddenPaused = false;
  stream?.stop();
  stream = null;
  stopLogTimer();
});
onActivated(() => {
  if (!deactivated) return;      // 首次挂载也会触发 onActivated，那次由 onMounted 负责
  deactivated = false;
  // 在后台被切回来的页面不要偷偷恢复轮询，等窗口可见再一起恢复
  if (document.visibilityState === 'hidden') {
    pauseForHidden();
    return;
  }
  void loadOnce();
  startStream();
  syncLogTimer();
});

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', onVisibilityChange);
  stream?.stop();
  stream = null;
  stopLogTimer();
});
</script>

<template>
  <div class="jobs-view">
    <header class="head">
      <div class="head-left">
        <div class="head-icon">
          <ListVideo :size="18" />
        </div>
        <div>
          <h2 class="head-title">出片监视器</h2>
          <p class="head-sub">
            共 {{ counts.total }} 个任务 · 运行中 {{ counts.active }} · 完成 {{ counts.done }} ·
            异常 {{ counts.failed }}
          </p>
        </div>
      </div>
      <div class="head-right">
        <span class="mode-badge" :class="mode">
          <Wifi v-if="mode === 'sse'" :size="13" />
          <WifiOff v-else :size="13" />
          {{ modeLabel }}
        </span>
        <button type="button" class="ghost-btn" :disabled="loading" @click="loadOnce">
          <RefreshCw :size="14" :class="{ spin: loading }" />
          <span>刷新</span>
        </button>
      </div>
    </header>

    <div v-if="error" class="error-bar">
      <AlertCircle :size="15" />
      <span>{{ error }}</span>
      <button type="button" class="ghost-btn" @click="loadOnce">重试</button>
    </div>

    <div class="body">
      <aside class="list-pane">
        <div class="filter-row">
          <button
            v-for="opt in [
              { key: 'all', label: '全部' },
              { key: 'active', label: '进行中' },
              { key: 'done', label: '已完成' },
              { key: 'failed', label: '异常' },
            ]"
            :key="opt.key"
            type="button"
            class="chip"
            :class="{ active: statusFilter === opt.key }"
            @click="statusFilter = opt.key as typeof statusFilter"
          >
            {{ opt.label }}
          </button>
        </div>

        <ul class="job-list">
          <li
            v-for="job in filtered"
            :key="job.id"
            class="job-item"
            :class="{ active: job.id === selectedId }"
            @click="selectedId = job.id"
          >
            <div class="job-top">
              <span class="job-name">{{ job.name || job.module_id || job.id }}</span>
              <span class="status-dot" :class="statusClass(job)">{{ statusText(job) }}</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill" :class="statusClass(job)" :style="{ width: `${progressOf(job)}%` }"></div>
            </div>
            <div class="job-meta">
              <span>{{ job.created_at || '—' }}</span>
              <span>{{ progressOf(job) }}%</span>
            </div>
          </li>
          <li v-if="filtered.length === 0" class="empty-hint">
            {{ loading ? '加载中…' : '暂无任务' }}
          </li>
        </ul>
      </aside>

      <section class="detail-pane">
        <div v-if="!selected" class="empty-state">
          <ListVideo :size="22" />
          <p>从左侧选择一个任务查看详情与日志</p>
        </div>

        <template v-else>
          <div class="detail-head">
            <div class="detail-title">
              <h3>{{ selected.name || selected.module_id || selected.id }}</h3>
              <span class="status-dot" :class="statusClass(selected)">{{ statusText(selected) }}</span>
            </div>
            <div class="detail-actions">
              <button
                v-if="ACTIVE_STATES.includes(selected.state || selected.status)"
                type="button"
                class="ghost-btn danger"
                :disabled="acting"
                @click="cancelJob(selected)"
              >
                <Ban :size="14" />
                <span>取消</span>
              </button>
              <button
                v-else
                type="button"
                class="ghost-btn danger"
                :disabled="acting"
                @click="deleteJob(selected)"
              >
                <Trash2 :size="14" />
                <span>删除</span>
              </button>
            </div>
          </div>

          <div class="detail-grid">
            <div class="kv"><span>任务号</span><b>{{ selected.id }}</b></div>
            <div class="kv"><span>模块</span><b>{{ selected.module_id || '—' }}</b></div>
            <div class="kv"><span>开始</span><b>{{ selected.started_at || '—' }}</b></div>
            <div class="kv"><span>结束</span><b>{{ selected.finished_at || '—' }}</b></div>
          </div>

          <p v-if="selected.message" class="detail-message">{{ selected.message }}</p>
          <p v-if="selected.error" class="detail-error">{{ selected.error }}</p>

          <div v-if="selected.outputs && selected.outputs.length > 0" class="outputs">
            <span class="section-label">产出文件</span>
            <ul>
              <li v-for="(out, idx) in selected.outputs" :key="idx">{{ out }}</li>
            </ul>
          </div>

          <div class="log-block">
            <div class="log-head">
              <span class="section-label">运行日志</span>
              <span class="log-meta">
                {{ logLines.length }} 行
                <Loader2 v-if="logLoading" :size="12" class="spin" />
              </span>
            </div>
            <pre class="log-body">{{ logLines.length > 0 ? logLines.join('\n') : '暂无日志输出' }}</pre>
          </div>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.jobs-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: 12px;
}

.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.head-icon {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  color: var(--primary);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-md);
  flex-shrink: 0;
}

.head-title {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--text-hero);
}

.head-sub {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-sub);
}

.head-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.mode-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 9px;
  font-size: 11.5px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--border);
  color: var(--text-sub);
  background: var(--surface-alt);
  white-space: nowrap;
}

.mode-badge.sse {
  color: var(--success-text);
  background: var(--success-light);
  border-color: var(--success-border);
}

.mode-badge.polling {
  color: var(--warning-text);
  background: var(--warning-light);
  border-color: var(--warning-border);
}

.ghost-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 7px 12px;
  font-size: 12.5px;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
  font-family: inherit;
}

.ghost-btn:hover:not(:disabled) {
  border-color: var(--primary-border);
  color: var(--primary);
}

.ghost-btn.danger:hover:not(:disabled) {
  border-color: var(--danger-border);
  color: var(--danger-text);
}

.ghost-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.error-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  font-size: 12.5px;
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-sm);
  flex-shrink: 0;
}

.body {
  display: grid;
  grid-template-columns: minmax(280px, 360px) 1fr;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

.list-pane,
.detail-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  gap: 10px;
  padding: 12px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-sm);
}

.filter-row {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
}

.chip {
  padding: 4px 10px;
  font-size: 11.5px;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  cursor: pointer;
  transition: all 0.15s;
  font-family: inherit;
}

.chip.active {
  color: var(--primary-text);
  background: var(--primary-light);
  border-color: var(--primary);
  font-weight: 600;
}

.job-list {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.job-item {
  padding: 9px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--surface-alt);
  cursor: pointer;
  transition: all 0.15s;
}

.job-item:hover {
  border-color: var(--primary-border);
}

.job-item.active {
  border-color: var(--primary);
  background: var(--primary-light);
}

.job-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.job-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-title);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-dot {
  font-size: 10.5px;
  padding: 2px 7px;
  border-radius: var(--radius-pill);
  white-space: nowrap;
  border: 1px solid var(--border);
  color: var(--text-sub);
  background: var(--surface-card);
}

.status-dot.ok {
  color: var(--success-text);
  background: var(--success-light);
  border-color: var(--success-border);
}

.status-dot.bad {
  color: var(--danger-text);
  background: var(--danger-light);
  border-color: var(--danger-border);
}

.status-dot.live {
  color: var(--info-text);
  background: var(--info-light);
  border-color: var(--info-border);
}

.status-dot.muted {
  color: var(--text-muted);
}

.progress-track {
  height: 4px;
  margin: 7px 0 5px;
  background: var(--border-light);
  border-radius: var(--radius-pill);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: var(--primary);
  transition: width 0.3s ease;
}

.progress-fill.ok {
  background: var(--success);
}

.progress-fill.bad {
  background: var(--danger);
}

.job-meta {
  display: flex;
  justify-content: space-between;
  font-size: 10.5px;
  color: var(--text-muted);
}

.empty-hint {
  padding: 20px 8px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
}

.empty-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--text-muted);
  font-size: 12.5px;
}

.detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-shrink: 0;
}

.detail-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.detail-title h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--text-hero);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.detail-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 6px 14px;
  flex-shrink: 0;
}

.kv {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 11.5px;
}

.kv span {
  color: var(--text-muted);
}

.kv b {
  color: var(--text-body);
  font-weight: 600;
  word-break: break-all;
}

.detail-message {
  margin: 0;
  font-size: 12px;
  color: var(--text-sub);
}

.detail-error {
  margin: 0;
  padding: 8px 10px;
  font-size: 12px;
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-sm);
}

.outputs {
  flex-shrink: 0;
}

.section-label {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-sub);
}

.outputs ul {
  margin: 4px 0 0;
  padding-left: 16px;
  font-size: 11.5px;
  color: var(--text-body);
  max-height: 90px;
  overflow-y: auto;
}

.log-block {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  gap: 6px;
}

.log-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.log-meta {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: var(--text-muted);
}

.log-body {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 10px;
  overflow: auto;
  font-family: ui-monospace, Consolas, 'Courier New', monospace;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  white-space: pre-wrap;
  word-break: break-all;
}

.spin {
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 1080px) {
  .body {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(160px, 32%) 1fr;
  }
}
</style>
