import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import { desktopBridge } from '@/services/desktop-bridge';
import { useAppStore } from '@/stores/app-state';
import { useTaskStore } from '@/stores/task-store';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { apiClient } from '@/services/api-client';
import { legacyApi } from '@/services/legacy-api';
import { isActiveAnalysisState } from '@/stores/analysis-store';
import type { UpdateState } from '@/types/bootstrap';
import { LEGACY_ACTIVE_STATES } from '@/types/legacy';
import type { TaskState } from '@/types/task';

const TERMINAL = new Set<TaskState>(['succeeded', 'failed', 'cancelled']);

/**
 * 任务是否还没结束（P3 第 4 条：`hypit_replicate` 必须算进非终态）。
 *
 * 判定以 state 为准：queued / running / cancelling 都算在跑，不用 type 白名单卡关 ——
 * 后端新增任务类型（例如此前的 `hypit_replicate`）时前端还没升级也不会漏数，
 * 从而避免「点重启并更新把正在渲染的 Hypit 任务打断」。
 */
export function isTaskInFlight(task: { state: TaskState; type?: string }): boolean {
  return !TERMINAL.has(task.state);
}

// 旧引擎任务状态是自由字符串：只认任务中心也认的那三个，暂停/结束/未知都不拦。
// 两份判定共用 LEGACY_ACTIVE_STATES，免得守卫和任务页对"在跑"各有一套说法。
function isLegacyActive(s: unknown): boolean {
  return typeof s === 'string' && LEGACY_ACTIVE_STATES.includes(s.toLowerCase());
}

/**
 * 自动更新的页面侧状态。真正的检查/下载/安装都在 Electron 主进程（updater.cjs），
 * 这里只镜像状态、给出提示，并在有任务在跑时拦住「重启并更新」。
 */
export const useUpdateStore = defineStore('update', () => {
  const state = ref<UpdateState | null>(null);
  const dismissedVersion = ref('');
  const appStore = useAppStore();
  const taskStore = useTaskStore();
  const agentSession = useAgentSessionStore();
  let dispose: (() => void) | null = null;
  let reportedResult = false;
  let lastStatus = '';

  const supported = computed(() => !!state.value && state.value.status !== 'disabled');
  const status = computed(() => state.value?.status ?? 'disabled');
  const latestVersion = computed(() => state.value?.latest?.version ?? '');
  const progress = computed(() => {
    const s = state.value;
    if (!s || !s.total) return 0;
    return Math.min(100, Math.round((s.received / s.total) * 100));
  });
  /** 本地缓存里未结束的任务（含 cancelling：取消清理中进程还活着）。只用于离线兜底。 */
  const busyTasks = computed(() => taskStore.taskList.filter((t) => isTaskInFlight(t)).length);

  /**
   * 重启前以后端为准数一遍未结束的任务：对话里的预览/出片不进任务中心缓存，
   * 只看本地缓存会漏掉正在渲染的任务。后端查不到时退回本地缓存。
   */
  async function countActiveWork(): Promise<number> {
    let tasks = 0;
    try {
      const { tasks: list } = await apiClient.getTasks();
      // 含 hypit_replicate：按 state 判定，不看 type 白名单
      tasks = list.filter((t) => isTaskInFlight(t)).length;
    } catch {
      tasks = busyTasks.value;
    }
    // 工作台的渲染走旧引擎网关，不在 /tasks 里；重启会连旧引擎一起停掉，也要数上。
    // 旧引擎没起（接口报错）就是没有在跑的。
    // 参考片深度拆解走独立队列（AnalysisService），同样不在 /tasks 里：只数任务列表
    // 会漏掉正在跑的分析，点「重启并更新」就把一次跑了几分钟的分析连根拔了。
    const [legacyTasks, legacyJobs, analysisActive] = await Promise.all([
      legacyApi.listAgentTasks(200).then((r) => r.tasks.filter((t) => isLegacyActive(t.state ?? t.status)).length, () => 0),
      legacyApi.listJobs(200).then((r) => r.jobs.filter((j) => isLegacyActive(j.state ?? j.status)).length, () => 0),
      apiClient
        .requestLegacy<{ analyses?: { state?: string }[] }>('/analyses?limit=200')
        .then((r) => (r.analyses ?? []).filter((a) => isActiveAnalysisState(a.state ?? '')).length, () => 0),
    ]);
    tasks += legacyTasks + legacyJobs + analysisActive;
    // 对话这一轮还在跑、或「预览/出片」请求还没回来（任务可能在后端快照之后才登记）：算 1 个。
    // 对话侧的在跑任务即使后端查到了也要算：预览/出片请求是在快照之后登记的，紧接着
    // pendingOps 就清零，这中间后端 /tasks 里还没有它。漏放一次的代价是重启打断一次
    // 正在进行的渲染，比"前面多拦一次更新"高得多——所以这里宁可重复计数。
    const chatTurn = agentSession.running || agentSession.pendingOps > 0;
    const chatWatch = agentSession.taskActive;
    return tasks + (chatTurn || chatWatch ? 1 : 0);
  }
  /** 页面顶部提示条：下好了、或者有新版但只能手动下 */
  const showBanner = computed(() => {
    const s = state.value;
    if (!s || !latestVersion.value || dismissedVersion.value === latestVersion.value) return false;
    return s.status === 'ready' || (s.status === 'available' && !s.canInstall);
  });

  function apply(next: UpdateState | null) {
    if (!next) return;
    const prev = lastStatus;
    state.value = next;
    lastStatus = next.status;
    if (next.lastResult && !reportedResult) {
      reportedResult = true;
      appStore.addToast(next.lastResult.ok
        ? { type: 'success', title: '更新完成', message: next.lastResult.message }
        : { type: 'error', title: '更新没有装上', message: next.lastResult.message });
    }
    if (next.status === 'ready' && prev && prev !== 'ready') {
      appStore.addToast({ type: 'info', title: `新版本 ${next.latest?.version} 已下载好`, message: '点页面顶部的「重启并更新」即可安装' });
    }
  }

  async function init() {
    if (dispose) return;
    dispose = desktopBridge.onUpdateState(apply);
    try {
      apply(await desktopBridge.getUpdateState());
    } catch (err) {
      console.warn('[update] 读取更新状态失败', err);
    }
  }

  async function check() {
    try {
      const next = await desktopBridge.checkForUpdate();
      apply(next);
      if (!next) return;
      if (next.status === 'up-to-date') appStore.addToast({ type: 'success', title: '已经是最新版', message: `当前 ${next.current}` });
      else if (next.status === 'error') appStore.addToast({ type: 'error', title: '检查更新失败', message: next.message });
    } catch (err) {
      appStore.addToast({ type: 'error', title: '检查更新失败', message: err instanceof Error ? err.message : String(err) });
    }
  }

  /** 返回 false 表示被拦住（有任务在跑），没有退出程序。 */
  async function install(): Promise<boolean> {
    const active = await countActiveWork();
    if (active > 0) {
      appStore.addToast({ type: 'warning', title: `还有 ${active} 个任务在跑`, message: '等它们跑完再更新，重启会中断正在渲染的任务' });
      return false;
    }
    try {
      await desktopBridge.installUpdate();
      return true;
    } catch (err) {
      appStore.addToast({ type: 'error', title: '没法开始更新', message: err instanceof Error ? err.message : String(err) });
      return false;
    }
  }

  async function openPage() {
    try {
      await desktopBridge.openUpdatePage();
    } catch (err) {
      appStore.addToast({ type: 'error', title: '打不开发布页', message: err instanceof Error ? err.message : String(err) });
    }
  }

  function dismiss() {
    dismissedVersion.value = latestVersion.value;
  }

  function stop() {
    if (dispose) dispose();
    dispose = null;
  }

  return {
    state, supported, status, latestVersion, progress, busyTasks, showBanner,
    init, check, install, openPage, dismiss, stop, apply,
  };
});
