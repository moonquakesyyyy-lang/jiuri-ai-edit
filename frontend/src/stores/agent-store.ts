import { defineStore } from 'pinia';
import { ref, computed, watch } from 'vue';
import { useAppStore } from './app-state';
import { useAssetStore } from './asset-store';
import { apiClient } from '../services/api-client';
import type { AgentPlanData, AgentStatus, AgentJob } from '../types/api';
import type { MaterialScanResponse } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';

export function parentDirectory(path: string): string {
  const index = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
  if (index < 0) return '';
  return path.slice(0, index + (index === 0 || /^[A-Za-z]:[\\/]/.test(path) && index === 2 ? 1 : 0));
}

function delay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(new Error('本地轮询已停止，后台任务可能仍在运行')); };
    const timer = setTimeout(() => { signal.removeEventListener('abort', abort); resolve(); }, ms);
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) abort();
  });
}

export const useAgentStore = defineStore('agent', () => {
  const ideaPrompt = ref('');
  const targetDuration = ref(30);
  const videoRatio = ref('9:16');
  const selectedVoice = ref('xiaoyun');
  const ttsProvider = ref('阿里');
  const materialSource = ref<'local' | 'stock' | 'auto'>('local');
  const referenceVideoPath = ref('');
  const materialDirectory = ref('');
  /** 目录扫描状态机：idle→picking→scanning→ready|empty|partial|error，界面上必须看得见 */
  const materialScanState = ref<'idle' | 'picking' | 'scanning' | 'ready' | 'empty' | 'partial' | 'error'>('idle');
  const materialScan = ref<MaterialScanResponse | null>(null);
  const materialScanError = ref<string | null>(null);
  /** 只丢弃过期扫描结果：切目录时旧请求的返回不许覆盖新目录 */
  let scanTicket = 0;
  let scanController: AbortController | null = null;
  const status = ref<'idle' | 'planning' | 'finished' | 'executing' | 'error' | 'cancelled'>('idle');
  const currentJobId = ref<string | null>(null);
  const planResult = ref<AgentPlanData | null>(null);
  const planHistory = ref<AgentPlanData[]>([]);
  const errorMessage = ref<string | null>(null);
  const statusLog = ref<string[]>([]);
  const outputs = ref<string[]>([]);
  const agentStatus = ref<AgentStatus | null>(null);
  const appStore = useAppStore();
  const assetStore = useAssetStore();
  const isBusy = computed(() => status.value === 'planning' || status.value === 'executing');
  const isAiConfigured = computed(() => agentStatus.value?.ready === true && agentStatus.value?.configured === true);
  const aiMissingReason = computed(() => agentStatus.value?.reason || '请检查 Agent 服务与旧引擎模型凭据（本地免 Key 模型由服务端确认）');
  /**
   * 冷启动时后端先回 ready=false + 「原引擎启动中」：这是等待，不是配置故障。
   * 标题、颜色和按钮提示都按这个口径区分，各页面共用同一判断。
   */
  const engineWarmingUp = computed(() =>
    agentStatus.value !== null
    && !isAiConfigured.value
    && /启动中|starting/i.test(agentStatus.value.reason || ''));
  const scanRunning = computed(() => materialScanState.value === 'scanning' || materialScanState.value === 'picking');
  /** 实际会传给后台的素材目录：显式选择的优先，其次是素材库首个文件所在目录。 */
  const resolvedMaterialDir = computed(() =>
    materialDirectory.value.trim() || (assetStore.assets.length ? parentDirectory(assetStore.assets[0]?.path || '') : ''));
  /** `source` 必须在界面上明示，不能靠「留空就用某个目录」的隐式规则。 */
  const materialDirSource = computed<'user' | 'library' | 'none'>(() => {
    if (materialDirectory.value.trim()) return 'user';
    if (assetStore.assets.length) return 'library';
    return 'none';
  });
  let controller: AbortController | null = null;
  let statusController: AbortController | null = null;

  async function refreshAgentStatus(signal?: AbortSignal) {
    try {
      agentStatus.value = await apiClient.getAgentStatus(signal);
    } catch (err) {
      // 冷启动时本请求会一直重试到原引擎就绪；initialize 的 15 秒超时会主动中断它。
      // 浏览器的 abort 文案（"signal is aborted without reason"）不能直接给用户看。
      const aborted = signal?.aborted === true || (err as Error)?.name === 'AbortError';
      agentStatus.value = {
        ready: false,
        configured: false,
        reason: aborted ? '原引擎启动中，就绪后会自动复查' : (err as Error).message,
      };
    }
  }

  /**
   * 页头和 Agent 卡片必须同源（第 3 轮验收 P2-9）：页头的 aiReady 每 5s 复查一次，
   * 卡片的 agentStatus 以前只在挂载/保存模型时读，冷启动后会一直停在「原引擎启动中」。
   * 页头结论一变（尤其是变成就绪），卡片跟着重读一次。
   * 另一条触发：原引擎从「未连接」变「已连接」时，即使 aiReady 一直是 false（本机没配模型），
   * 卡片也要重读——否则会永远停在冷启动中断留下的「原引擎启动中」。
   */
  watch(
    () => [appStore.legacyStatus?.available === true, appStore.aiReady?.ready] as const,
    ([legacyReady, ready], before) => {
      if (isBusy.value) return;
      const legacyTurnedOn = legacyReady && !before[0];
      const readyFlipped = ready !== undefined && ready !== before[1];
      if (!legacyTurnedOn && !readyFlipped) return;
      if (legacyTurnedOn && isAiConfigured.value) return;
      if (readyFlipped && ready === isAiConfigured.value) return;
      void refreshAgentStatus();
    },
  );

  async function initialize() {
    statusController?.abort();
    const active = new AbortController();
    statusController = active;
    const timer = setTimeout(() => active.abort(), 15000);
    try { await refreshAgentStatus(active.signal); }
    finally { clearTimeout(timer); if (statusController === active) statusController = null; }
  }

  async function pollJob(id: string, signal: AbortSignal): Promise<AgentJob> {
    for (;;) {
      if (signal.aborted) throw new Error('本地轮询已停止，后台任务可能仍在运行');
      const job = await apiClient.getAgentJob(id, signal);
      if (job.id !== id) throw new Error('后台返回的任务 ID 不匹配');
      const log = job.log_tail;
      if (log) statusLog.value = Array.isArray(log) ? log : log.split('\n');
      if (job.status === 'done') return job;
      if (job.status === 'error' || job.status === 'cancelled' || job.status === 'interrupted') {
        status.value = job.status === 'cancelled' ? 'cancelled' : 'error';
        throw new Error(job.error || (job.status === 'cancelled' ? '后台任务已取消' : job.status === 'interrupted' ? '后台任务因服务重启而中断' : '后台任务失败'));
      }
      if (!['queued', 'running'].includes(job.status)) throw new Error(`未知任务状态: ${job.status}`);
      await delay(1000, signal);
    }
  }

  async function run(kind: 'planning' | 'executing'): Promise<string | null> {
    if (isBusy.value) return null;
    if (kind === 'planning' && !ideaPrompt.value.trim()) return null;
    if (kind === 'executing' && !planResult.value?.plan_id) return null;
    const active = new AbortController();
    controller = active;
    const timeout = setTimeout(() => active.abort(), kind === 'planning' ? 10 * 60_000 : 30 * 60_000);
    status.value = kind;
    currentJobId.value = null;
    errorMessage.value = null;
    outputs.value = [];
    statusLog.value = [kind === 'planning' ? '正在检查真实 Agent 凭据并提交规划…' : '正在提交成片任务…'];
    try {
      if (kind === 'planning') {
        planResult.value = null;
        await refreshAgentStatus(active.signal);
        if (!isAiConfigured.value) throw new Error(aiMissingReason.value);
      }
      const res = kind === 'planning'
        ? await apiClient.requestAgentPlan({
          idea: ideaPrompt.value.trim(), target_sec: Number(targetDuration.value) || 30,
          ratio: videoRatio.value, voice: selectedVoice.value, provider_tts: ttsProvider.value,
          material_source: materialSource.value, reference_video: referenceVideoPath.value || undefined,
          video_dir: resolvedMaterialDir.value,
        }, active.signal)
        : await apiClient.executeAgentPlan(planResult.value!.plan_id, active.signal);
      if (!res.job_id) throw new Error('后台未返回有效 job_id');
      currentJobId.value = res.job_id;
      const job = await pollJob(res.job_id, active.signal);
      if (kind === 'planning') {
        const planId = job.result?.plan_id;
        if (!planId) throw new Error('规划任务完成但 result 缺少 plan_id');
        planResult.value = await apiClient.getAgentPlan(planId, active.signal);
      }
      outputs.value = job.outputs || [];
      status.value = 'finished';
      statusLog.value.push(kind === 'planning' ? '已读取后台真实方案' : '后台成片任务已完成');
      appStore.addToast({ type: 'success', title: kind === 'planning' ? 'Agent 规划完成' : 'Agent 执行完成' });
      return res.job_id;
    } catch (err) {
      if ((status.value as string) !== 'cancelled') status.value = 'error';
      errorMessage.value = active.signal.aborted
        ? '本地等待已停止（离开页面或达到超时）；后台任务状态尚未确认，请在旧工作台运行记录查看'
        : (err as Error).message;
      statusLog.value.push(errorMessage.value);
      return null;
    } finally {
      clearTimeout(timeout);
      if (controller === active) controller = null;
    }
  }

  /** 真实目录扫描：一个坏文件不影响其余；失败原因逐项保留。 */
  async function scanMaterials(root?: string): Promise<MaterialScanResponse | null> {
    const target = (root ?? materialDirectory.value).trim();
    if (!target) {
      materialScanState.value = 'error';
      materialScanError.value = '请先选择或输入素材目录';
      return null;
    }
    materialDirectory.value = target;
    const ticket = ++scanTicket;
    scanController?.abort();
    const active = new AbortController();
    scanController = active;
    materialScanState.value = 'scanning';
    materialScanError.value = null;
    try {
      const result = await apiClient.scanAssets(target, { signal: active.signal });
      if (ticket !== scanTicket) return null;
      materialScan.value = result;
      materialScanState.value = result.state === 'idle' ? 'empty' : result.state;
      if (result.state === 'error') materialScanError.value = result.message || '扫描失败';
      return result;
    } catch (err) {
      if (ticket !== scanTicket || active.signal.aborted) return null;
      materialScanState.value = 'error';
      materialScanError.value = (err as Error).message;
      return null;
    } finally {
      if (scanController === active) scanController = null;
    }
  }

  /** 选目录后立刻扫描；取消选择则回到上一个状态，不假装成功。 */
  async function pickAndScanMaterials(): Promise<void> {
    materialScanState.value = 'picking';
    const dir = await desktopBridge.pickDirectory();
    if (!dir) {
      materialScanState.value = materialScan.value && materialScan.value.state !== 'idle'
        ? materialScan.value.state
        : 'idle';
      return;
    }
    await scanMaterials(dir);
  }

  async function generatePlan(): Promise<void> { await run('planning'); }
  async function executeCurrentPlan(): Promise<string | null> { return run('executing'); }
  function stopPolling() { controller?.abort(); statusController?.abort(); }
  async function fetchPlanHistory() {
    try { planHistory.value = await apiClient.getAgentPlans(); }
    catch (err) { errorMessage.value = (err as Error).message; }
  }

  return {
    ideaPrompt, targetDuration, videoRatio, selectedVoice, ttsProvider, materialSource,
    referenceVideoPath, materialDirectory, status, currentJobId, planResult, planHistory,
    errorMessage, statusLog, outputs, agentStatus, isBusy, isAiConfigured, aiMissingReason, engineWarmingUp,
    materialScanState, materialScan, materialScanError, scanRunning,
    resolvedMaterialDir, materialDirSource,
    scanMaterials, pickAndScanMaterials,
    generatePlan, executeCurrentPlan, fetchPlanHistory, refreshAgentStatus, initialize, stopPolling,
  };
});
