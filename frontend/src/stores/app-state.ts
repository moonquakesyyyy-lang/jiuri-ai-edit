import { defineStore } from 'pinia';
import { ref, computed } from 'vue';
import type { HealthCheckResponse, LegacyServiceInfo } from '../types/api';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { BUILD_API_VERSION, BUILD_APP_VERSION } from '../build-info';

export type ViewType =
  | 'workbench'
  | 'creation-home'
  | 'direct-gen'
  | 'mix'
  | 'replicate'
  | 'agent'
  | 'agent-work'
  | 'agent-chat'
  | 'tools'
  | 'jobs'
  | 'tasks'
  | 'assets'
  | 'projects'
  | 'stores'
  | 'hypit'
  | 'local-ops'
  | 'settings'
  | 'legacy';
export type ThemeMode = 'light' | 'dark';

export interface ToastMessage {
  id: string;
  type: 'info' | 'success' | 'warning' | 'error';
  title: string;
  message?: string;
  duration?: number;
}

export const useAppStore = defineStore('appState', () => {
  const currentView = ref<ViewType>('creation-home');

  const LOCKED_THEME: ThemeMode = 'light';
  const theme = ref<ThemeMode>(LOCKED_THEME);

  const isDark = computed(() => false);

  function applyTheme() {
    if (typeof document === 'undefined') return;
    document.body.classList.remove('theme-dark');
    document.body.classList.add('theme-light');
  }

  function setTheme(_mode?: ThemeMode) {
    theme.value = LOCKED_THEME;
    try { localStorage.setItem('jiuri_theme', LOCKED_THEME); } catch {}
    applyTheme();
  }

  setTheme();

  function toggleTheme() {
    setTheme();
  }

  // 3. 全局 Toast 提示
  const toasts = ref<ToastMessage[]>([]);

  function addToast(toast: Omit<ToastMessage, 'id'>) {
    const id = `toast_${Date.now()}_${Math.random().toString(36).substring(2, 6)}`;
    const fullToast: ToastMessage = { ...toast, id };
    toasts.value.push(fullToast);

    const duration = toast.duration ?? 4000;
    if (duration > 0) {
      setTimeout(() => {
        removeToast(id);
      }, duration);
    }
  }

  function removeToast(id: string) {
    toasts.value = toasts.value.filter((t) => t.id !== id);
  }

  // 4. 后端服务与引擎健康状态
  const health = ref<HealthCheckResponse | null>(null);
  /** 前后端版本不一致的说明（空串 = 一致或无法判断）。 */
  const versionMismatch = ref('');
  /** 出方案门禁（/agent/status）：null = 还没查到。 */
  const aiReady = ref<{ ready: boolean; reason: string } | null>(null);

  /**
   * 安装包前后端错配（10/30 验收 R1）：前端新、后端旧时缺接口，界面却显示「引擎就绪」。
   * 构建时注入的版本与 health 对比；任一侧未知（空串）就跳过，不误报。
   */
  function detectVersionMismatch(res: HealthCheckResponse): string {
    const parts: string[] = [];
    const backendApp = String(res.app_version || '').replace(/^v/i, '');
    const frontApp = BUILD_APP_VERSION.replace(/^v/i, '');
    if (backendApp && frontApp && backendApp !== frontApp) {
      parts.push(`界面 ${frontApp} / 引擎 ${backendApp}`);
    }
    // normalizeHealth 缺字段时会回落成 'v1'，那不是后端真实值，不参与比较
    const backendApi = String(res.api_version || '').replace(/^v/i, '');
    if (BUILD_API_VERSION && backendApi && res.api_version !== 'v1' && backendApi !== BUILD_API_VERSION) {
      parts.push(`接口版本 ${BUILD_API_VERSION} / ${backendApi}`);
    }
    return parts.join('，');
  }

  async function checkAiReady() {
    try {
      const status = await apiClient.getAgentStatus();
      if (typeof status?.configured !== 'boolean') { aiReady.value = null; return; }
      aiReady.value = {
        ready: status.ready === true && status.configured === true,
        reason: String(status.reason || ''),
      };
    } catch (err) {
      aiReady.value = { ready: false, reason: (err as Error).message };
    }
  }
  const healthLoading = ref(false);
  const healthError = ref<string | null>(null);
  const isMockMode = ref(apiClient.isMockEnabled());

  // 严格安全限制：仅非生产环境允许显示/切换 Mock
  const canToggleMock = computed(() => !import.meta.env.PROD);

  /**
   * @param opts.silent 后台定时复查用：不切 healthLoading，页头不会每 5s 闪一次「服务探查中」。
   *
   * 同一时刻只跑一轮：挂载、页头点击、设置页保存、后台复查经常前后脚同时触发，
   * 以前会并发打 3~4 组「health + legacy/status + agent/status」，后面的结果还会覆盖前面的。
   */
  let healthInFlight: Promise<void> | null = null;
  function checkHealth(opts: { silent?: boolean } = {}): Promise<void> {
    if (healthInFlight) {
      // 合并到正在跑的那一轮；手动触发的要看到「探查中」，并在这一轮结束时收起
      if (opts.silent) return healthInFlight;
      healthLoading.value = true;
      return healthInFlight.finally(() => { healthLoading.value = false; });
    }
    healthInFlight = runHealthCheck(opts).finally(() => {
      healthInFlight = null;
    });
    return healthInFlight;
  }

  async function runHealthCheck(opts: { silent?: boolean } = {}) {
    const silent = opts.silent === true;
    if (!silent) {
      healthLoading.value = true;
      healthError.value = null;
    }
    // 同步检测一次桌面桥就绪状态
    desktopBridge.checkReady();
    try {
      const res = await apiClient.getHealth();
      healthError.value = null;
      health.value = res;
      versionMismatch.value = detectVersionMismatch(res);
      // 同步探测 Legacy 兼容服务状态
      await checkLegacyStatus();
      await checkAiReady();
    } catch (err) {
      const msg = (err as Error).message || '后端服务离线';
      healthError.value = msg;
      // 必须清理过期的健康缓存，避免界面残留虚假的“引擎就绪”状态
      health.value = null;
      // 生产环境绝对禁止自动切换 Mock 模式！严格保持真实服务模式，显示错误和重试入口
      console.warn('[AppStore] 真实服务健康检查失败:', msg);
    } finally {
      if (!silent) healthLoading.value = false;
    }
  }

  /**
   * 页头「引擎就绪」三件套：后端在线 + 原引擎已连接 + 出方案的模型可用。
   * 冷启动时原引擎往往比后端晚几十秒才起来，以前只在挂载时查一次，
   * 页头会一直停在「基础剪辑可用 · AI 未就绪」直到用户手动点（10/31 验收 P2-1）。
   */
  const engineFullyReady = computed(
    () => !!health.value && !healthError.value
      && legacyStatus.value?.available === true && aiReady.value?.ready === true
  );

  const HEALTH_POLL_NOT_READY_MS = 5000;
  /**
   * 原引擎已连上、只是出方案模型没配好（全新安装最常见）：变化只能来自用户保存设置，
   * 保存本身会主动复查，所以不用 5 秒一探。每轮是 health + legacy + agent 三次本机请求，
   * 15 秒一档能把常驻开销降到三分之一，又不至于让外部改动等太久。
   */
  const HEALTH_POLL_PARTIAL_MS = 15000;
  const HEALTH_POLL_READY_MS = 60000;
  let healthPollTimer: ReturnType<typeof setTimeout> | null = null;
  let healthPollActive = false;

  function scheduleHealthPoll() {
    if (healthPollTimer) clearTimeout(healthPollTimer);
    healthPollTimer = null;
    if (!healthPollActive) return;
    // 三档：原引擎还没起来（冷启动，等 20 秒是常态）→ 5 秒；
    // 原引擎已连上但 AI 没配好 → 15 秒；全部就绪 → 60 秒。
    const delay = engineFullyReady.value
      ? HEALTH_POLL_READY_MS
      : legacyStatus.value?.available === true
        ? HEALTH_POLL_PARTIAL_MS
        : HEALTH_POLL_NOT_READY_MS;
    healthPollTimer = setTimeout(async () => {
      healthPollTimer = null;
      if (!healthPollActive) return;
      // 窗口最小化/被挡住时不复查：回到前台由 visibilitychange 立即补一次
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        healthPollMissed = true;
        return;
      }
      // 手动检查正在进行就跳过这一轮，避免并发请求互相覆盖
      if (!healthLoading.value) {
        try { await checkHealth({ silent: true }); } catch { /* checkHealth 自己兜底 */ }
      }
      scheduleHealthPoll();
    }, delay);
  }

  let healthPollMissed = false;
  function onVisibilityChange() {
    if (!healthPollActive || document.visibilityState === 'hidden' || !healthPollMissed) return;
    healthPollMissed = false;
    void checkHealth({ silent: true }).finally(scheduleHealthPoll);
  }

  /** 未就绪每 5s 复查一次，就绪后降到 60s（掉线也能自己发现）。重复调用只保留一个定时器。 */
  function startHealthAutoRefresh() {
    healthPollActive = true;
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      document.addEventListener('visibilitychange', onVisibilityChange);
    }
    scheduleHealthPoll();
  }

  function stopHealthAutoRefresh() {
    healthPollActive = false;
    healthPollMissed = false;
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityChange);
    }
    if (healthPollTimer) clearTimeout(healthPollTimer);
    healthPollTimer = null;
  }

  function toggleMockMode(enable?: boolean) {
    // 生产环境严禁开启 Mock 模式
    if (import.meta.env.PROD) {
      console.warn('[AppStore] 生产环境已禁用 Mock 契约模式');
      isMockMode.value = false;
      apiClient.setMockEnabled(false);
      addToast({
        type: 'error',
        title: '操作受限',
        message: '生产正式版本已禁用 Mock 模式，仅连接本地真实服务',
        duration: 3000,
      });
      return;
    }

    const nextVal = typeof enable === 'boolean' ? enable : !isMockMode.value;
    isMockMode.value = nextVal;
    apiClient.setMockEnabled(nextVal);
    if (nextVal) {
      addToast({
        type: 'warning',
        title: '已开启开发 Mock 模式',
        message: '当前通过本地内存契约引擎提供服务响应',
        duration: 3000,
      });
      checkHealth();
    } else {
      addToast({
        type: 'info',
        title: '已切回真实后端服务',
        message: '正在尝试连接 127.0.0.1 真实服务接口',
        duration: 3000,
      });
      checkHealth();
    }
  }

  // 5. 桌面桥状态（响应式监听 pywebviewready 事件与探针变化）
  const isDesktopBridgeReady = ref(desktopBridge.isAvailable());
  desktopBridge.onReadyChange((ready) => {
    isDesktopBridgeReady.value = ready;
  });

  // 6. 完整专业工作台（Legacy 兼容服务）状态追踪
  const legacyStatus = ref<LegacyServiceInfo | null>(null);
  const legacyChecking = ref(false);

  async function checkLegacyStatus() {
    if (legacyChecking.value) return;
    legacyChecking.value = true;
    try {
      const res = await apiClient.getLegacyStatus();
      legacyStatus.value = res;
    } catch (err) {
      legacyStatus.value = {
        available: false,
        status: 'error',
        error: (err as Error).message,
      };
    } finally {
      legacyChecking.value = false;
    }
  }

  return {
    currentView,
    theme,
    isDark,
    applyTheme,
    setTheme,
    toggleTheme,
    toasts,
    addToast,
    removeToast,
    health,
    versionMismatch,
    aiReady,
    checkAiReady,
    healthLoading,
    healthError,
    checkHealth,
    engineFullyReady,
    startHealthAutoRefresh,
    stopHealthAutoRefresh,
    legacyStatus,
    legacyChecking,
    checkLegacyStatus,
    isMockMode,
    canToggleMock,
    toggleMockMode,
    isDesktopBridgeReady,
  };
});
