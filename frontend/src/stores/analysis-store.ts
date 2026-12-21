/**
 * 参考片深度拆解状态管理。
 *
 * 设计要点（照抄会踩的坑都写在注释里）：
 * 1. **分析结果不进深层响应式**：`analysis.json` 可能有几百个镜头、上百条证据，
 *    整个塞进 `ref()` 会让 Vue 递归代理它（内存与首帧都吃亏）。这里用 `shallowRef`，
 *    结果整体替换时才触发更新。
 * 2. **轮询用 setTimeout 链，不用 setInterval**：一次请求没回来时不会叠请求；
 *    终态立即停；组件卸载时必须调 `stopPolling()`（面板 `onBeforeUnmount` 已接）。
 * 3. **进度 ≠ 结果**：轮询只更新 `currentMeta`（小对象）。结果只在终态拉一次，
 *    避免每 2 秒重解析一遍大 JSON。
 * 4. **采用只写参考区间**：`GET adopt-plan` 的 `shot_mapping.source_asset_id` 恒为空串，
 *    写进 replicate-store 时**绝不替用户选素材**；同名镜头已选过的素材原样保留。
 * 5. **失败/取消没有结果文件**（后端 `GET /result` 会 404），这不是错误：清空结果即可。
 */
import { defineStore } from 'pinia';
import { computed, ref, shallowRef, watch } from 'vue';
import { apiClient } from '../services/api-client';
import { useAppStore } from './app-state';
import { useReplicateStore } from './replicate-store';
import type { ShotMappingItem } from '../types/task';
import type {
  AdoptPlan,
  AnalysisCapability,
  AnalysisMeta,
  AnalysisResult,
  AnalysisShot,
  AnalysisShotRange,
  AnalysisState,
  ConfirmAdoptedShot,
  ConfirmRequestPayload,
} from '../types/analysis';
import {
  ANALYSIS_STATE_LABELS,
  ANALYSIS_TERMINAL_STATES,
  formatSeconds,
} from '../types/analysis';

/** 轮询间隔：任务书要求 2 秒一次。 */
export const ANALYSIS_POLL_INTERVAL_MS = 2000;
/** 60 镜以内全渲染，超过分页（长内容不撑破主工作台）。 */
export const ANALYSIS_SHOT_PAGE_SIZE = 60;
/** 能力探测缓存（后端自身也有 60 秒缓存，这里跟着走，避免重复起子进程）。 */
export const ANALYSIS_CAPABILITY_TTL_MS = 60_000;

function clampProgress(value: unknown): number {
  const n = Number(value);
  if (!Number.isFinite(n)) return 0;
  return Math.min(100, Math.max(0, Math.round(n)));
}

function round3(n: number): number {
  return Math.round(n * 1000) / 1000;
}

function errorMessage(err: unknown): string {
  const message = (err as Error)?.message;
  return String(message || '').trim() || '网络异常，请稍后重试';
}

// ---------------------------------------------------------------------------
// 纯逻辑（单测覆盖，不依赖 pinia）
// ---------------------------------------------------------------------------
export function isTerminalAnalysisState(state: unknown): boolean {
  return ANALYSIS_TERMINAL_STATES.includes(String(state || '') as AnalysisState);
}

export function isActiveAnalysisState(state: unknown): boolean {
  const value = String(state || '');
  return value === 'queued' || value === 'running' || value === 'cancelling';
}

export function analysisStateLabel(state: unknown): string {
  const value = String(state || '') as AnalysisState;
  return ANALYSIS_STATE_LABELS[value] || String(state || '');
}

/** 五态 + "待人工确认"的展示模型。界面只认这个，不在模板里写 if 链。 */
export type AnalysisStatusKind = 'running' | 'succeeded' | 'partial' | 'failed' | 'cancelled';

export interface AnalysisStatusView {
  kind: AnalysisStatusKind;
  title: string;
  message: string;
  /** `partial` 时把后端给的中文降级说明全列出来（原文，不自编）。 */
  degradations: string[];
  errorCode: string;
  errorMessage: string;
  /** `confirmation.pending_shots > 0`：待人工确认的镜头数。与 state 独立。 */
  pendingCount: number;
  hasPending: boolean;
  stage: string;
  progress: number;
}

/**
 * 把 meta + result 合成"这块面板现在该显示什么"。
 *
 * `partial` 永远不等于 `succeeded`：有降级列表就按"完成但有降级"显示，
 * 哪怕某个后端分支把 state 标成了 succeeded（宁可更保守）。
 */
export function buildAnalysisStatusView(
  meta: AnalysisMeta | null,
  result: AnalysisResult | null,
): AnalysisStatusView | null {
  if (!meta && !result) return null;
  const state = String(result?.state || meta?.state || 'queued') as AnalysisState;
  const degradations = (result?.degradations?.length
    ? result.degradations
    : meta?.degradations || []
  )
    .map((item) => String(item?.message || '').trim())
    .filter(Boolean);
  const pendingCount = Math.max(
    0,
    Number(
      result?.confirmation?.pending_shots
      ?? meta?.summary_brief?.pending_shots
      ?? meta?.summary?.pending_shots
      ?? 0,
    ) || 0,
  );
  const errorCode = String(meta?.error?.code || '').trim();
  const errorMessage = String(meta?.error?.message || '').trim();
  const stage = String(meta?.stage || '').trim();
  const progress = clampProgress(meta?.progress ?? (isTerminalAnalysisState(state) ? 100 : 0));
  const baseMessage = String(meta?.message || '').trim();

  const view: AnalysisStatusView = {
    kind: 'running',
    title: analysisStateLabel(state),
    message: baseMessage,
    degradations,
    errorCode,
    errorMessage,
    pendingCount,
    hasPending: pendingCount > 0,
    stage,
    progress,
  };

  if (state === 'failed') {
    view.kind = 'failed';
    view.title = '分析失败';
    view.message = baseMessage || '分析器没有产出可用结果';
    view.progress = 100;
    return view;
  }
  if (state === 'cancelled') {
    view.kind = 'cancelled';
    view.title = '已取消';
    view.message = baseMessage || '本次分析已取消，没有可用结果';
    return view;
  }
  if (state === 'succeeded' || state === 'partial') {
    // 有降级就必须按 partial 显示：不能让用户以为"完全成功"
    view.kind = state === 'partial' || degradations.length > 0 ? 'partial' : 'succeeded';
    view.title = view.kind === 'partial' ? '分析完成，但有降级' : '分析完成';
    view.message = baseMessage || (view.kind === 'partial'
      ? '结果可用；下列说明表示这一遍有哪些能力没跑到'
      : '全部分析步骤完成');
    view.progress = 100;
    return view;
  }
  view.kind = 'running';
  view.title = analysisStateLabel(state);
  view.message = baseMessage;
  return view;
}

export interface ConfirmPayloadBuild {
  ok: boolean;
  message: string;
  payload: ConfirmRequestPayload;
}

function shotLabel(shot: AnalysisShot): string {
  const index = Number(shot?.index);
  if (Number.isFinite(index) && index > 0) return `第 ${Math.trunc(index)} 镜`;
  return shot?.shot_id || '该镜头';
}

/**
 * 组装确认请求体。
 *
 * 前端先校验：区间必须是数字、起点不为负、`end > start`、不越过参考片时长
 * （后端 `write_confirmation` 也会拦，但让用户等一个 422 不如当场说清楚）。
 */
export function buildConfirmPayload(
  shots: AnalysisShot[],
  selectedIds: string[],
  ranges: Record<string, AnalysisShotRange>,
  duration = 0,
): ConfirmPayloadBuild {
  const empty: ConfirmRequestPayload = { confirmed_shot_ids: [], adopted_shots: [] };
  const byId = new Map<string, AnalysisShot>();
  for (const shot of shots || []) byId.set(shot.shot_id, shot);

  const ids: string[] = [];
  const adopted: ConfirmAdoptedShot[] = [];
  for (const rawId of selectedIds || []) {
    const id = String(rawId || '').trim();
    if (!id || ids.includes(id)) continue;
    const shot = byId.get(id);
    if (!shot) {
      return { ok: false, message: `镜头 ${id} 不在本次分析结果里，请刷新后重试`, payload: empty };
    }
    const range = ranges?.[id];
    const start = Number(range ? range.start : shot.start);
    const end = Number(range ? range.end : shot.end);
    if (!Number.isFinite(start) || !Number.isFinite(end)) {
      return { ok: false, message: `${shotLabel(shot)}的区间不是数字`, payload: empty };
    }
    if (start < 0) {
      return { ok: false, message: `${shotLabel(shot)}的开始时间不能为负`, payload: empty };
    }
    if (end <= start) {
      return { ok: false, message: `${shotLabel(shot)}的结束时间必须大于开始时间`, payload: empty };
    }
    if (duration > 0 && end > duration + 0.5) {
      return { ok: false, message: `${shotLabel(shot)}的结束时间超出参考片时长（${formatSeconds(duration)}s）`, payload: empty };
    }
    ids.push(id);
    adopted.push({
      shot_id: id,
      reference_start_seconds: round3(start),
      reference_end_seconds: round3(end),
    });
  }

  if (!ids.length) return { ok: false, message: '还没勾选任何镜头', payload: empty };
  return { ok: true, message: '', payload: { confirmed_shot_ids: ids, adopted_shots: adopted } };
}

/**
 * 把采用计划里的 `shot_mapping` 合并进现有分镜表。
 *
 * 规则：**只换参考区间，素材永远由用户决定**。
 * - 同名镜头之前已经选过素材（`source_asset_id` 非空）：原样保留素材与源区间；
 * - 新镜头：`source_asset_id` 留空，源区间先按参考长度给一个可用的占位 0–len，
 *   用户不选素材就提交不了（`validateShots` 会拦），这是刻意的。
 */
export function mergeAdoptShots(
  existing: ShotMappingItem[],
  mapping: ShotMappingItem[],
): ShotMappingItem[] {
  const previous = new Map<string, ShotMappingItem>();
  for (const shot of existing || []) previous.set(shot.shot_id, shot);

  return (mapping || []).map((item, position) => {
    const start = round3(Number(item.reference_start_seconds) || 0);
    const end = round3(Number(item.reference_end_seconds) || 0);
    const length = Math.max(0.1, end - start);
    const shotId = String(item.shot_id || '').trim() || `shot_${String(position + 1).padStart(3, '0')}`;
    const prev = previous.get(shotId);
    const keepSource = Boolean(prev?.source_asset_id);
    return {
      shot_id: shotId,
      reference_start_seconds: start,
      reference_end_seconds: end,
      source_asset_id: keepSource ? prev!.source_asset_id : '',
      source_start_seconds: keepSource ? prev!.source_start_seconds : 0,
      source_end_seconds: keepSource ? prev!.source_end_seconds : round3(length),
    };
  });
}

/** 采用计划被拦住的镜头 → 一句人话提示。 */
export function summarizeBlocked(plan: AdoptPlan | null, limit = 3): string {
  const blocked = plan?.blocked || [];
  if (!blocked.length) return '';
  const head = blocked
    .slice(0, Math.max(1, limit))
    .map((item) => {
      const id = String(item?.shot_id || '').trim();
      const message = String(item?.message || item?.reason || '').trim() || '不可采用';
      return id ? `${id}：${message}` : message;
    })
    .filter(Boolean);
  const rest = blocked.length - head.length;
  return rest > 0 ? `${head.join('；')}；还有 ${rest} 个镜头未就绪` : head.join('；');
}

export interface PageResult<T> {
  items: T[];
  page: number;
  totalPages: number;
  total: number;
}

/** `GET /analyses/{id}/confirmation` 里 `adopted_shots` 的一条（后端 `write_confirmation` 的落库形状）。 */
interface SavedAdoptedShot {
  shot_id?: string;
  reference_start_seconds?: number;
  reference_end_seconds?: number;
}

/** 长列表分页：页面号越界自动夹到合法范围。 */
export function paginateItems<T>(
  items: T[],
  page: number,
  size: number = ANALYSIS_SHOT_PAGE_SIZE,
): PageResult<T> {
  const list = items || [];
  const total = list.length;
  const pageSize = Math.max(1, Math.floor(Number(size)) || 1);
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const safePage = Math.min(Math.max(1, Math.floor(Number(page)) || 1), totalPages);
  const from = (safePage - 1) * pageSize;
  return { items: list.slice(from, from + pageSize), page: safePage, totalPages, total };
}

// ---------------------------------------------------------------------------
// Store
// ---------------------------------------------------------------------------
export const useAnalysisStore = defineStore('referenceAnalysis', () => {
  const appStore = useAppStore();
  const replicateStore = useReplicateStore();

  // ---- 能力 ----
  const capability = shallowRef<AnalysisCapability | null>(null);
  const capabilityLoading = ref(false);
  const capabilityError = ref('');
  const capabilityCheckedAt = ref(0);

  // ---- 历史与当前 ----
  /** 只存 meta（小对象），不存结果 */
  const history = ref<AnalysisMeta[]>([]);
  const selectedHistory = ref('');
  const currentMeta = shallowRef<AnalysisMeta | null>(null);
  /** analysis.json 全量：shallowRef，绝不深代理 */
  const currentResult = shallowRef<AnalysisResult | null>(null);
  const resultLoading = ref(false);
  const isStarting = ref(false);
  const isPolling = ref(false);
  const pollError = ref('');

  // ---- 分析模式 ----
  const enableVlm = ref(false);
  const offlineOnly = ref(true);
  const visualFeeConfirmed = ref(false);
  watch([enableVlm, offlineOnly, () => replicateStore.referenceAssetId], () => {
    visualFeeConfirmed.value = false;
  }, { flush: 'sync' });

  // ---- 确认草稿 ----
  const selectedShotIds = ref<string[]>([]);
  const shotRanges = ref<Record<string, AnalysisShotRange>>({});
  const pendingOnly = ref(false);
  const confirming = ref(false);

  // ---- 采用 ----
  const adoptPlan = shallowRef<AdoptPlan | null>(null);
  const adoptLoading = ref(false);
  /** 采用前的分镜表快照（前端内存即可，用于"撤回上次采用"） */
  const lastAdoptSnapshot = shallowRef<ShotMappingItem[] | null>(null);
  const lastAdoptCount = ref(0);

  // ---- 轮询句柄（不进响应式） ----
  let pollTimer: ReturnType<typeof setTimeout> | null = null;
  let pollSeq = 0;

  const apiBaseUrl = computed(() => {
    try {
      return String(apiClient.getBootstrap().apiBaseUrl || '');
    } catch {
      return '';
    }
  });

  /**
   * 能起分析的门禁（2026-11-03 定稿语义）：
   * - `available=false` → 依赖不齐，整块不可用；
   * - `ffmpeg_write_ok=false` → 真实故障（写不了工作目录），整块不可用，不是可重试的软错误；
   * - `ready=false` → **仍可做离线分析**，只挡"启用视觉模型"这一个开关。
   */
  const capabilityUsable = computed(() => {
    const cap = capability.value;
    if (!cap) return false;
    return Boolean(cap.available) && cap.ffmpeg_write_ok !== false;
  });
  /** 整块功能被挡住的原文原因（空串 = 没被挡）。界面原文展示，不加工。 */
  const capabilityBlockReason = computed(() => {
    const cap = capability.value;
    if (!cap) return capabilityError.value || '还没检测到参考片分析器';
    if (cap.ffmpeg_write_ok === false) {
      return String(cap.reason || '').trim() || 'ffmpeg 无法写入工作目录';
    }
    if (!cap.available) return String(cap.reason || '').trim() || '参考片分析器不可用';
    return '';
  });
  /** 视觉模型按后端模式能力放行；本地人脸检测降级独立展示。 */
  const canUseVlm = computed(() => {
    const cap = capability.value;
    return capabilityUsable.value && Boolean(cap?.ready &&
      (cap.modes?.vlm?.available ?? cap.vlm_configured ?? cap.models_prepared));
  });
  const capabilityReason = computed(() => String(capability.value?.reason || '').trim());
  /** 实际发给后端的视觉模型开关（"只用离线分析"优先）。 */
  const effectiveVlm = computed(() => (offlineOnly.value ? false : enableVlm.value));

  const shots = computed<AnalysisShot[]>(() => currentResult.value?.shots || []);
  /**
   * 已经确认过的镜头 id。
   *
   * `needs_confirmation` 是分析器盖的章，用户确认之后后端**不会**抹掉它——确认记录
   * 单独写在 `confirmation.confirmed_shot_ids` 里。只看 needs_confirmation 的话，全部
   * 确认完「只看待确认」里还是一堆，用户会以为确认没生效。
   */
  const confirmedShotIds = computed(
    () => new Set(currentResult.value?.confirmation?.confirmed_shot_ids || []),
  );
  const pendingShots = computed(() => shots.value.filter(
    (shot) => !confirmedShotIds.value.has(shot.shot_id),
  ));
  const visibleShots = computed(() => (pendingOnly.value ? pendingShots.value : shots.value));
  const statusView = computed(() => buildAnalysisStatusView(currentMeta.value, currentResult.value));
  const duration = computed(() => Number(
    currentResult.value?.source?.duration
    ?? currentMeta.value?.reference_duration
    ?? 0,
  ) || 0);
  const hasActiveAnalysis = computed(() => isActiveAnalysisState(currentMeta.value?.state));
  const selectedCount = computed(() => selectedShotIds.value.length);
  const canStart = computed(() => Boolean(replicateStore.referenceAssetId)
    && capabilityUsable.value
    && !isStarting.value
    && !hasActiveAnalysis.value);
  const canUndoAdopt = computed(() => Boolean(lastAdoptSnapshot.value));

  /** 逐镜区间是否非法（界面标红用，和提交校验同一套规则）。 */
  const invalidRangeIds = computed<string[]>(() => {
    const bad: string[] = [];
    for (const shot of shots.value) {
      const range = shotRanges.value[shot.shot_id];
      if (!range) continue;
      const start = Number(range.start);
      const end = Number(range.end);
      if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || start < 0) {
        bad.push(shot.shot_id);
      }
    }
    return bad;
  });

  function stopPolling() {
    pollSeq += 1;
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    isPolling.value = false;
  }

  function clearCurrent() {
    selectSeq += 1;
    stopPolling();
    currentMeta.value = null;
    currentResult.value = null;
    resultLoading.value = false;
    adoptPlan.value = null;
    selectedShotIds.value = [];
    shotRanges.value = {};
    pollError.value = '';
    // 撤销快照属于"这一条参考片"的分镜表。换片后必须失效，否则点撤回会把上一条
    // 片子的分镜表整个盖到新片子上——用户以为是撤回自己刚做的操作，其实是别人的表。
    lastAdoptSnapshot.value = null;
    lastAdoptCount.value = 0;
  }

  async function loadCapability(force = false): Promise<AnalysisCapability | null> {
    const now = Date.now();
    if (!force && capability.value && now - capabilityCheckedAt.value < ANALYSIS_CAPABILITY_TTL_MS) {
      return capability.value;
    }
    if (capabilityLoading.value) return capability.value;
    capabilityLoading.value = true;
    capabilityError.value = '';
    try {
      // 探测要起子进程（最多两次），默认 30s 超时不够
      const res = await apiClient.requestLegacy<AnalysisCapability>('/analyses/capability', {
        timeoutMs: 75_000,
      });
      capability.value = res || null;
      capabilityCheckedAt.value = Date.now();
      if (!canUseVlm.value) enableVlm.value = false;
      return capability.value;
    } catch (err) {
      capability.value = null;
      capabilityCheckedAt.value = 0;
      capabilityError.value = errorMessage(err);
      return null;
    } finally {
      capabilityLoading.value = false;
    }
  }

  async function loadHistory(): Promise<void> {
    const assetId = String(replicateStore.referenceAssetId || '').trim();
    const request = ++historyRequest;
    if (!assetId) {
      history.value = [];
      return;
    }
    try {
      const res = await apiClient.requestLegacy<{ analyses?: AnalysisMeta[] }>(
        `/analyses?reference_asset_id=${encodeURIComponent(assetId)}&limit=50`,
        { timeoutMs: 30_000 },
      );
      const list = Array.isArray(res?.analyses) ? res.analyses : [];
      if (request !== historyRequest || assetId !== replicateStore.referenceAssetId) return;
      history.value = list;
    } catch {
      // 历史列表拿不到不影响主流程（分析能否开始只看能力探测）
      if (request === historyRequest && assetId === replicateStore.referenceAssetId) history.value = [];
    }
  }

  function applyRangesFromResult() {
    const list = shots.value;
    const allowed = new Set(list.map((shot) => shot.shot_id));
    const next: Record<string, AnalysisShotRange> = {};
    for (const shot of list) {
      const prev = shotRanges.value[shot.shot_id];
      next[shot.shot_id] = prev
        ? { start: Number(prev.start), end: Number(prev.end) }
        : { start: Number(shot.start) || 0, end: Number(shot.end) || 0 };
    }
    shotRanges.value = next;
    selectedShotIds.value = selectedShotIds.value.filter((id) => allowed.has(id));
  }

  /**
   * 把已保存的采用区间灌回 `shotRanges`。
   *
   * 重新打开一条已确认的分析时 `selectAnalysis` 会清空区间草稿，`/result` 里的
   * shot.start/end 又是**检测器原始值**，于是界面显示的和「采用」实际写进分镜表的
   * （后端用 `confirmation.adopted_shots` 的 override）对不上，再确认一次就把用户
   * 改过的区间覆盖掉了。这里按确认记录重建，界面与采用口径就一致了。
   */
  async function applySavedRanges(analysisId: string): Promise<void> {
    const request = selectSeq;
    try {
      const res = await apiClient.requestLegacy<{ confirmation?: { adopted_shots?: SavedAdoptedShot[] } }>(
        `/analyses/${encodeURIComponent(analysisId)}/confirmation`,
        { timeoutMs: 15_000 },
      );
      // 等待期间可能又切了分析：不许把别人的区间灌进来
      if (request !== selectSeq || String(currentMeta.value?.analysis_id || '') !== analysisId) return;
      const adopted = res?.confirmation?.adopted_shots;
      if (!Array.isArray(adopted) || !adopted.length) return;
      const next: Record<string, AnalysisShotRange> = { ...shotRanges.value };
      for (const item of adopted) {
        const shotId = String(item?.shot_id || '');
        const current = next[shotId];
        if (!shotId || !current) continue;
        next[shotId] = {
          start: Number(item.reference_start_seconds ?? current.start) || 0,
          end: Number(item.reference_end_seconds ?? current.end) || 0,
        };
      }
      shotRanges.value = next;
    } catch {
      // 确认记录读不到就沿用检测器区间，不影响看结果
    }
  }

  async function loadResult(analysisId: string): Promise<AnalysisResult | null> {
    if (!analysisId) return null;
    const request = selectSeq;
    resultLoading.value = true;
    try {
      const res = await apiClient.requestLegacy<AnalysisResult>(
        `/analyses/${encodeURIComponent(analysisId)}/result`,
        { timeoutMs: 60_000 },
      );
      // 用户可能在等待期间切到别的分析：不许把旧结果盖上去
      if (request !== selectSeq || String(currentMeta.value?.analysis_id || '') !== analysisId) return currentResult.value;
      currentResult.value = res && Array.isArray(res.shots) ? res : null;
      applyRangesFromResult();
      // 检测器区间先铺满，再用确认记录里的 override 覆盖：用户重新打开时看到的就是
      // 当初确认过的区间，和「采用」写进分镜表的完全一致。
      await applySavedRanges(analysisId);
      return currentResult.value;
    } catch {
      // 失败/取消没有结果文件（404）：这不是错误，界面按五态显示即可
      if (request === selectSeq && String(currentMeta.value?.analysis_id || '') === analysisId) {
        currentResult.value = null;
        shotRanges.value = {};
        selectedShotIds.value = [];
      }
      return null;
    } finally {
      if (request === selectSeq) resultLoading.value = false;
    }
  }

  function schedulePoll(analysisId: string, seq: number) {
    if (seq !== pollSeq) return;
    isPolling.value = true;
    pollTimer = setTimeout(() => {
      void pollTick(analysisId, seq);
    }, ANALYSIS_POLL_INTERVAL_MS);
  }

  async function pollTick(analysisId: string, seq: number): Promise<void> {
    pollTimer = null;
    if (seq !== pollSeq) return;
    let meta: AnalysisMeta | null = null;
    try {
      const res = await apiClient.requestLegacy<{ analysis?: AnalysisMeta }>(
        `/analyses/${encodeURIComponent(analysisId)}`,
        { timeoutMs: 30_000 },
      );
      meta = res?.analysis || null;
    } catch (err) {
      if (seq !== pollSeq) return;
      pollError.value = errorMessage(err);
      // 不自动重试：连续失败时每 2 秒弹一次同样的话只是噪音
      isPolling.value = false;
      return;
    }
    if (seq !== pollSeq) return;
    if (meta) currentMeta.value = meta;
    if (!meta) {
      isPolling.value = false;
      return;
    }
    if (!isTerminalAnalysisState(meta.state)) {
      schedulePoll(analysisId, seq);
      return;
    }
    isPolling.value = false;
    await loadResult(analysisId);
    await loadHistory();
  }

  function startPolling(analysisId: string) {
    stopPolling();
    pollError.value = '';
    // stopPolling 已经把 pollSeq 加了 1，这里取到的就是当前这一代的序号
    schedulePoll(analysisId, pollSeq);
  }

  /** 进入页面/切换参考视频时调用：拉一次历史，遇到还在跑的旧任务就接上轮询。 */
  async function syncForAsset(): Promise<void> {
    const assetId = String(replicateStore.referenceAssetId || '').trim();
    if (!assetId) {
      clearCurrent();
      await loadHistory();
      return;
    }
    if (currentMeta.value && String(currentMeta.value.reference_asset_id || '') !== assetId) {
      clearCurrent();
    }
    await loadHistory();
    if (!currentMeta.value) {
      const latest = history.value[0];
      if (latest) await selectAnalysis(latest.analysis_id);
      return;
    }
    // currentMeta 还在，但轮询可能已经随面板卸载停掉了：Quick → Hypit → Quick 会把
    // 整个面板 unmount 再 mount，而 store 是单例、状态留着。只补"没有 currentMeta"
    // 那种情况的话，回来时轮询不会重启，后端跑完了前端也不刷新，进度永远停在切走那刻。
    if (isActiveAnalysisState(currentMeta.value.state) && !isPolling.value) {
      startPolling(currentMeta.value.analysis_id);
    }
  }

  async function startAnalysis(): Promise<boolean> {
    const assetId = String(replicateStore.referenceAssetId || '').trim();
    if (!assetId) {
      appStore.addToast({ type: 'warning', title: '还没有参考视频', message: '先在上方选择参考视频，再开始深度拆解' });
      return false;
    }
    if (!capabilityUsable.value) {
      appStore.addToast({
        type: 'warning',
        title: '参考片分析器当前不可用',
        message: capabilityBlockReason.value || '本机没有可用的参考片分析器，可以先用下面的自动拆分镜头',
      });
      return false;
    }
    if (isStarting.value || hasActiveAnalysis.value) return false;
    if (effectiveVlm.value && !visualFeeConfirmed.value) {
      appStore.addToast({ type: 'warning', title: '请确认本次视觉分析费用',
        message: '核对模型设置与服务商报价后，再勾选费用确认' });
      return false;
    }

    isStarting.value = true;
    try {
      const res = await apiClient.requestLegacy<{ analysis?: AnalysisMeta }>('/analyses', {
        method: 'POST',
        body: JSON.stringify({
          reference_asset_id: assetId,
          mode: { vlm: effectiveVlm.value },
          offline_only: offlineOnly.value,
          visual_fee_confirmed: effectiveVlm.value && visualFeeConfirmed.value,
          client_request_id: `ana_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
        }),
        timeoutMs: 60_000,
      });
      const meta = res?.analysis;
      if (!meta?.analysis_id) throw new Error('服务端没有返回分析编号');
      currentResult.value = null;
      adoptPlan.value = null;
      selectedShotIds.value = [];
      shotRanges.value = {};
      currentMeta.value = meta;
      visualFeeConfirmed.value = false;
      startPolling(meta.analysis_id);
      void loadHistory();
      return true;
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '启动深度拆解失败',
        message: errorMessage(err),
      });
      return false;
    } finally {
      isStarting.value = false;
    }
  }

  /**
   * 选择代号：每点一次历史分析就自增。
   *
   * 历史列表允许连着点（前一次请求还没回来），元数据响应是乱序到的。回到代码里
   * 拿 seq 一比对就知道自己是不是最后一次点击，不是就整个丢弃——否则先点的 A
   * 后到会把已经选好的 B 盖回去，界面显示 A、点开却按 B 加载，两边对不上。
   */
  let selectSeq = 0;
  let historyRequest = 0;
  const selectionStorageKey = (referenceId: string, analysisId: string) =>
    `jiuri_analysis_selection:${referenceId}:${analysisId}`;

  function saveSelection(analysisId: string) {
    const referenceId = String(currentMeta.value?.reference_asset_id || '').trim();
    if (!referenceId || !analysisId || !currentResult.value) return;
    try {
      localStorage.setItem(selectionStorageKey(referenceId, analysisId), JSON.stringify({
        selectedShotIds: selectedShotIds.value,
        shotRanges: shotRanges.value,
      }));
    } catch {
      appStore.addToast({ type: 'warning', title: '分析选择保存失败', message: '当前选择保留在本页，请保持页面打开' });
    }
  }

  function restoreSelection(referenceId: string, analysisId: string) {
    try {
      const saved = JSON.parse(localStorage.getItem(selectionStorageKey(referenceId, analysisId)) || 'null');
      if (!saved || String(currentMeta.value?.analysis_id || '') !== analysisId) return;
      const allowed = new Set(shots.value.map(shot => shot.shot_id));
      applyRangesFromResult();
      selectedShotIds.value = Array.isArray(saved.selectedShotIds)
        ? saved.selectedShotIds.filter((id: unknown) => typeof id === 'string' && allowed.has(id)) : [];
      const ranges = saved.shotRanges && typeof saved.shotRanges === 'object' ? saved.shotRanges : {};
      const restored = { ...shotRanges.value };
      for (const [id, range] of Object.entries(ranges)) {
        if (allowed.has(id) && range && typeof range === 'object') {
          restored[id] = { start: Number((range as AnalysisShotRange).start), end: Number((range as AnalysisShotRange).end) };
        }
      }
      shotRanges.value = restored;
    } catch { return; }
  }

  /** 切到某一次历史分析（旧结果保留可切换查看）。 */
  async function selectAnalysis(analysisId: string): Promise<void> {
    const id = String(analysisId || '').trim();
    if (!id || confirming.value || adoptLoading.value) return;
    const existing = currentMeta.value?.analysis_id === id ? currentMeta.value : null;
    const seq = ++selectSeq;
    selectedHistory.value = id;
    resultLoading.value = false;
    saveSelection(String(currentMeta.value?.analysis_id || ''));
    stopPolling();
    currentResult.value = null;
    adoptPlan.value = null;
    selectedShotIds.value = [];
    shotRanges.value = {};
    pollError.value = '';
    const cached = history.value.find((item) => item.analysis_id === id);
    currentMeta.value = cached || existing;
    try {
      const res = await apiClient.requestLegacy<{ analysis?: AnalysisMeta }>(
        `/analyses/${encodeURIComponent(id)}`,
        { timeoutMs: 30_000 },
      );
      if (seq !== selectSeq) return; // 晚到的旧选择：整段丢弃
      if (res?.analysis) currentMeta.value = res.analysis;
    } catch (err) {
      if (seq !== selectSeq) return;
      pollError.value = errorMessage(err);
    }
    if (seq !== selectSeq) return;
    const state = currentMeta.value?.state;
    if (isActiveAnalysisState(state)) {
      startPolling(id);
      return;
    }
    if (isTerminalAnalysisState(state)) {
      await loadResult(id);
      if (seq === selectSeq) restoreSelection(String(currentMeta.value?.reference_asset_id || ''), id);
    }
  }

  /** 手动刷新当前任务的元数据（轮询出错后给用户一个按钮）。 */
  async function refreshCurrent(): Promise<void> {
    const id = String(currentMeta.value?.analysis_id || '').trim();
    if (!id) return;
    try {
      const res = await apiClient.requestLegacy<{ analysis?: AnalysisMeta }>(
        `/analyses/${encodeURIComponent(id)}`,
        { timeoutMs: 30_000 },
      );
      if (res?.analysis) currentMeta.value = res.analysis;
      pollError.value = '';
      const state = currentMeta.value?.state;
      if (isActiveAnalysisState(state) && !isPolling.value) {
        startPolling(id);
      } else if (isTerminalAnalysisState(state)) {
        await loadResult(id);
      }
    } catch (err) {
      pollError.value = errorMessage(err);
    }
  }

  async function cancelAnalysis(): Promise<boolean> {
    const id = String(currentMeta.value?.analysis_id || '').trim();
    if (!id) return false;
    try {
      const res = await apiClient.requestLegacy<{ analysis?: AnalysisMeta }>(
        `/analyses/${encodeURIComponent(id)}/cancel`,
        { method: 'POST', timeoutMs: 30_000 },
      );
      if (res?.analysis) currentMeta.value = res.analysis;
      // cancelling → cancelled 还要再走一轮
      if (!isPolling.value) startPolling(id);
      return true;
    } catch (err) {
      appStore.addToast({ type: 'error', title: '取消分析失败', message: errorMessage(err) });
      return false;
    }
  }

  // ---- 逐镜选择 / 区间 ----
  function toggleShotSelection(shotId: string, selected?: boolean) {
    const id = String(shotId || '').trim();
    if (!id) return;
    const has = selectedShotIds.value.includes(id);
    const want = typeof selected === 'boolean' ? selected : !has;
    if (want && !has) selectedShotIds.value = [...selectedShotIds.value, id];
    if (!want && has) selectedShotIds.value = selectedShotIds.value.filter((item) => item !== id);
  }

  function selectAllPending() {
    const ids = pendingShots.value.map((shot) => shot.shot_id);
    const merged = [...selectedShotIds.value];
    for (const id of ids) if (!merged.includes(id)) merged.push(id);
    selectedShotIds.value = merged;
  }

  function selectAllShots() {
    selectedShotIds.value = shots.value.map((shot) => shot.shot_id);
  }

  function clearSelection() {
    selectedShotIds.value = [];
  }

  function setShotRange(shotId: string, range: Partial<AnalysisShotRange>) {
    const id = String(shotId || '').trim();
    if (!id) return;
    const shot = shots.value.find((item) => item.shot_id === id);
    const prev = shotRanges.value[id] || {
      start: Number(shot?.start) || 0,
      end: Number(shot?.end) || 0,
    };
    const start = range.start === undefined ? prev.start : Number(range.start);
    const end = range.end === undefined ? prev.end : Number(range.end);
    shotRanges.value = {
      ...shotRanges.value,
      [id]: {
        start: Number.isFinite(start) ? start : prev.start,
        end: Number.isFinite(end) ? end : prev.end,
      },
    };
  }

  function resetShotRange(shotId: string) {
    const shot = shots.value.find((item) => item.shot_id === shotId);
    if (!shot) return;
    setShotRange(shotId, { start: shot.start, end: shot.end });
  }

  // ---- 确认 ----
  async function confirmShots(): Promise<boolean> {
    const id = String(currentMeta.value?.analysis_id || '').trim();
    if (!id) return false;
    if (confirming.value) return false;
    const built = buildConfirmPayload(shots.value, selectedShotIds.value, shotRanges.value, duration.value);
    if (!built.ok) {
      appStore.addToast({ type: 'warning', title: '确认没提交', message: built.message });
      return false;
    }
    confirming.value = true;
    try {
      await apiClient.requestLegacy(`/analyses/${encodeURIComponent(id)}/confirm`, {
        method: 'POST',
        body: JSON.stringify(built.payload),
        timeoutMs: 30_000,
      });
      adoptPlan.value = null;
      await loadResult(id);
      selectedShotIds.value = [];
      const remaining = pendingShots.value.length;
      appStore.addToast({
        type: 'success',
        title: '已确认这些镜头',
        message: remaining ? `本次确认 ${built.payload.confirmed_shot_ids.length} 镜，还需确认 ${remaining} 镜后采用`
          : `共确认 ${built.payload.confirmed_shot_ids.length} 个镜头，现在可以「采用到分镜表」`,
      });
      void loadHistory();
      return true;
    } catch (err) {
      appStore.addToast({ type: 'error', title: '确认失败', message: errorMessage(err) });
      return false;
    } finally {
      confirming.value = false;
    }
  }

  // ---- 采用 ----
  async function loadAdoptPlan(): Promise<AdoptPlan | null> {
    const id = String(currentMeta.value?.analysis_id || '').trim();
    if (!id) return null;
    adoptLoading.value = true;
    try {
      const plan = await apiClient.requestLegacy<AdoptPlan>(
        `/analyses/${encodeURIComponent(id)}/adopt-plan`,
        { timeoutMs: 30_000 },
      );
      adoptPlan.value = plan || null;
      return adoptPlan.value;
    } catch (err) {
      adoptPlan.value = null;
      appStore.addToast({ type: 'error', title: '读取采用计划失败', message: errorMessage(err) });
      return null;
    } finally {
      adoptLoading.value = false;
    }
  }

  /**
   * 采用到现有分镜表。
   *
   * 不满足 `ready` 就**一个字都不写**：把 `blocked` 里的原因原样告诉用户
   * （通常是"还有镜头没确认"或"区间非法"）。
   */
  async function adoptToReplicate(): Promise<boolean> {
    if (confirming.value || resultLoading.value || adoptLoading.value) return false;
    // 自动拆镜头还没回来时不能采用：拆分结果回来会把整张分镜表覆盖掉，
    // 用户刚采用的分析当场被冲掉，还以为是「采用没生效」。宁可先拦一句。
    if (replicateStore.isDetectingShots) {
      appStore.addToast({
        type: 'warning',
        title: '正在自动拆镜头',
        message: '等拆分完成后再点「采用到分镜表」，否则这次采用会被拆分结果覆盖',
      });
      return false;
    }
    const plan = await loadAdoptPlan();
    if (!plan) return false;
    const planAssetId = String(plan.reference_asset_id || '').trim();
    const currentAssetId = String(replicateStore.referenceAssetId || '').trim();
    if (planAssetId && currentAssetId && planAssetId !== currentAssetId) {
      appStore.addToast({
        type: 'warning',
        title: '参考视频对不上',
        message: '这份分析属于另一条参考视频，不能直接采用到当前分镜表',
      });
      return false;
    }
    if (!plan.ready) {
      appStore.addToast({
        type: 'warning',
        title: '还不能采用',
        message: summarizeBlocked(plan) || '采用计划里没有可用的镜头区间',
      });
      return false;
    }
    const mapping = Array.isArray(plan.shot_mapping) ? plan.shot_mapping : [];
    if (!mapping.length) {
      appStore.addToast({ type: 'warning', title: '还不能采用', message: '采用计划里没有可用的镜头区间' });
      return false;
    }

    lastAdoptSnapshot.value = replicateStore.shots.map((shot) => ({ ...shot }));
    const merged = mergeAdoptShots(replicateStore.shots, mapping);
    replicateStore.shots = merged;
    lastAdoptCount.value = merged.length;

    const keptSources = merged.filter((shot) => shot.source_asset_id).length;
    appStore.addToast({
      type: 'success',
      title: '已采用到分镜表',
      message: keptSources > 0
        ? `${merged.length} 个镜头区间已写入；素材仍需你逐镜选择（其中 ${keptSources} 个沿用了你之前选的素材）`
        : `${merged.length} 个镜头区间已写入；素材仍需你逐镜选择`,
    });
    return true;
  }

  /** 撤回上次采用（前端内存快照，够用且不用新接口）。 */
  function undoAdopt(): boolean {
    const snapshot = lastAdoptSnapshot.value;
    if (!snapshot) return false;
    replicateStore.shots = snapshot.map((shot) => ({ ...shot }));
    lastAdoptSnapshot.value = null;
    lastAdoptCount.value = 0;
    appStore.addToast({ type: 'info', title: '已撤回上次采用', message: '分镜表已恢复成采用前的样子' });
    return true;
  }

  /** 分析失败时退回现有能力：用参考视频画面切换自动拆镜头。 */
  async function fallbackToAutoSplit(): Promise<boolean> {
    return replicateStore.autoSplitShots();
  }

  return {
    // 能力
    capability,
    capabilityLoading,
    capabilityError,
    capabilityUsable,
    capabilityBlockReason,
    canUseVlm,
    capabilityReason,
    loadCapability,
    // 历史与当前
    history,
    selectedHistory,
    currentMeta,
    currentResult,
    resultLoading,
    isStarting,
    isPolling,
    pollError,
    statusView,
    syncForAsset,
    loadHistory,
    selectAnalysis,
    refreshCurrent,
    cancelAnalysis,
    startAnalysis,
    stopPolling,
    // 模式
    enableVlm,
    offlineOnly,
    effectiveVlm,
    visualFeeConfirmed,
    // 结果
    shots,
    pendingShots,
    confirmedShotIds,
    visibleShots,
    duration,
    hasActiveAnalysis,
    canStart,
    // 确认草稿
    selectedShotIds,
    selectedCount,
    shotRanges,
    pendingOnly,
    confirming,
    invalidRangeIds,
    toggleShotSelection,
    selectAllPending,
    selectAllShots,
    clearSelection,
    setShotRange,
    resetShotRange,
    confirmShots,
    // 采用
    adoptPlan,
    adoptLoading,
    lastAdoptCount,
    canUndoAdopt,
    loadAdoptPlan,
    adoptToReplicate,
    undoAdopt,
    fallbackToAutoSplit,
    // 展示工具（模板里用，避免每个组件各写一份）
    apiBaseUrl,
  };
});
