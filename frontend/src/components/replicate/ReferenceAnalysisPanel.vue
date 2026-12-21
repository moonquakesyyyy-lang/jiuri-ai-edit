<script setup lang="ts">
/**
 * 参考片深度拆解面板（挂在复刻页「快速模式」里）。
 *
 * 分工：
 * - 复刻页只负责把这块挂上去（`ReplicateView.vue` 一行改动），页面不重排；
 * - 数据与轮询全在 `analysis-store`；面板只做展示 + 用户动作；
 * - 逐镜细节在 `AnalysisShotCard.vue`，这里管列表、筛选、分页、确认、采用。
 *
 * 硬约束（照着看）：
 * 1. 五态分开显示：`succeeded` / `partial` / `failed` / `cancelled` 各自一套文案与配色，
 *    再加上"有待人工确认的镜头"这个独立标记。`partial` 必须把降级说明逐条列出来。
 * 2. 能力不可用：按钮禁用 + 原文显示 `reason`，**不弹错误框**。
 * 3. 分析失败：提示可以退回现有"自动拆分镜头"，那个按钮在下方分镜编辑器里，一直可用。
 * 4. 长内容：镜头列表内部滚动 + 超过 60 镜分页，不撑破主工作台布局。
 * 5. 不显示任何绝对路径：预览图只拼签名相对地址，拼不出来就占位。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  ListChecks,
  Loader2,
  RefreshCw,
  ScanEye,
  Scissors,
  Undo2,
  XCircle,
} from 'lucide-vue-next';
import AnalysisShotCard from './AnalysisShotCard.vue';
import { useAnalysisStore } from '@/stores/analysis-store';
import { useReplicateStore } from '@/stores/replicate-store';
import { useVideoGenerationStore } from '@/stores/video-generation-store';
import { paginateItems, analysisStateLabel, summarizeBlocked } from '@/stores/analysis-store';
import { stageLabel, formatSeconds, ANALYZER_SOURCE_LABELS, FFMPEG_SOURCE_LABELS } from '@/types/analysis';
import type { AnalysisMeta } from '@/types/analysis';

const analysis = useAnalysisStore();
const replicateStore = useReplicateStore();
const videoGeneration = useVideoGenerationStore();

const expanded = ref(Boolean(analysis.currentMeta));
const page = ref(1);

const referenceReady = computed(() => Boolean(replicateStore.referenceAssetId));

/** 入口按钮：没选视频 / 分析器不可用（含 ffmpeg 写不了工作目录）→ 禁用（这就是能力门禁）。 */
const entryDisabled = computed(() => !referenceReady.value || !analysis.capabilityUsable);
const entryTitle = computed(() => {
  if (!referenceReady.value) return '先在上方选择参考视频，再开始深度拆解';
  if (analysis.capabilityLoading) return '正在检测参考片分析器…';
  if (!analysis.capabilityUsable) return analysis.capabilityBlockReason || '本机没有可用的参考片分析器';
  return '把这条参考片逐镜拆开：制作方式、景别运镜、包装层、真实素材需求';
});

/**
 * 门禁说明：不可用时原文展示后端 `reason`，不加工。
 *
 * 三段判定（2026-11-03 定稿）：
 * - `available=false`：依赖不齐 → 整块不可用；
 * - `ffmpeg_write_ok=false`：真实故障（写不了工作目录），不是可重试的软错误 → 整块不可用；
 * - `ready=false`：还能做离线分析，只是没有视觉模型 → 信息提示，不禁用。
 */
const gateWarn = computed(() => Boolean(analysis.capabilityError)
  || (!analysis.capabilityLoading && Boolean(analysis.capability) && !analysis.capabilityUsable));
const gateNote = computed(() => {
  if (analysis.capabilityLoading) return '正在检测参考片分析器（第一次探测会检查依赖，可能需要十几秒）…';
  if (analysis.capabilityError) return `检测参考片分析器失败：${analysis.capabilityError}。可以点「重新检测」再试，或直接用下面的自动拆分镜头`;
  const cap = analysis.capability;
  if (!cap) return '还没检测到参考片分析器。';
  if (cap.ffmpeg_write_ok === false) {
    return `参考片分析器不可用：${cap.reason || 'ffmpeg 无法写入工作目录，这是环境故障，需要修复后才能分析'}`;
  }
  if (!cap.available) return cap.reason || '本机没有可用的参考片分析器，可以先用下面的自动拆分镜头';

  // 到这里能跑：ready=false 只是没有视觉模型，属于信息提示而非故障
  const head = cap.ready
    ? '参考片分析器已就绪（离线分析不需要联网）'
    : '离线分析可用（视觉模型暂时不可用）';
  const tail = [
    cap.version ? `版本 ${cap.version}` : '',
    ANALYZER_SOURCE_LABELS[String(cap.source || '')] || '',
    FFMPEG_SOURCE_LABELS[String(cap.ffmpeg || '')] || '',
  ].filter(Boolean).join(' · ');
  const reason = String(cap.reason || '').trim();
  return `${head}${tail ? `（${tail}）` : ''}${reason ? `：${reason}` : ''}`;
});

/** 视觉模型勾选框旁边的原因（disabled 时必须有解释，否则用户不知道为什么点不动）。 */
const vlmGateNote = computed(() => {
  const cap = analysis.capability;
  if (!cap || analysis.canUseVlm) return '';
  if (!cap.ready) return String(cap.reason || '').trim() || '视觉模型未配置，只能做离线分析';
  return String(cap.modes?.vlm?.note || '').trim() || '视觉模型未配置，请先到模型设置中配置';
});

const status = computed(() => analysis.statusView);
const paged = computed(() => paginateItems(analysis.visibleShots, page.value));
const storedVideoHistory = computed(() => videoGeneration.historyForTarget.filter(item => item.outputs.length > 0));
const selectedVideoHistory = computed({
  get: () => videoGeneration.historySelection,
  set: value => { void videoGeneration.selectHistory(value); },
});
const blockedPreview = computed(() => (analysis.adoptPlan?.blocked || []).slice(0, 8));
const blockedRest = computed(() => Math.max(0, (analysis.adoptPlan?.blocked || []).length - blockedPreview.value.length));
const blockedText = computed(() => summarizeBlocked(analysis.adoptPlan));

const progressPct = computed(() => {
  const value = Number(status.value?.progress ?? 0);
  if (!Number.isFinite(value)) return 0;
  return Math.min(100, Math.max(0, Math.round(value)));
});

const showFallbackHint = computed(() => {
  const kind = status.value?.kind;
  return kind === 'failed' || kind === 'cancelled';
});

const activeId = computed(() => String(analysis.currentMeta?.analysis_id || ''));
const selectedAnalysisHistory = computed({
  get: () => analysis.selectedHistory || activeId.value,
  set: value => { void analysis.selectAnalysis(value); },
});

function openPanel() {
  expanded.value = !expanded.value;
  if (expanded.value) {
    if (!analysis.capability) void analysis.loadCapability();
    if (!analysis.history.length) void analysis.loadHistory();
  }
}

function shortTime(iso: unknown): string {
  const text = String(iso || '').trim();
  if (!text) return '时间未知';
  const match = /T(\d{2}):(\d{2})/.exec(text);
  return match ? `${match[1]}:${match[2]}` : text.slice(0, 16);
}

function historyLabel(item: AnalysisMeta): string {
  // 列表接口的字段叫 summary，单条接口叫 summary_brief：两个都认
  const count = Number(item?.summary_brief?.shot_count ?? item?.summary?.shot_count ?? 0);
  return `${shortTime(item?.created_at)} · ${analysisStateLabel(item?.state)}${count ? ` · ${count} 镜` : ''}`;
}

async function onAdopt() {
  await analysis.adoptToReplicate();
}

function goPage(next: number) {
  page.value = Math.min(Math.max(1, next), paged.value.totalPages);
}

async function onFallback() {
  await analysis.fallbackToAutoSplit();
}

watch(
  () => analysis.visibleShots.length,
  () => {
    page.value = paged.value.page;
  },
);
watch(
  () => analysis.pendingOnly,
  () => {
    page.value = 1;
  },
);
watch(
  () => analysis.currentMeta?.analysis_id,
  (analysisId) => {
    page.value = 1;
    if (analysisId) expanded.value = true;
  },
);
// 换参考视频：停掉旧轮询，重新拉这条片子的历史
watch(
  () => replicateStore.referenceAssetId,
  () => {
    page.value = 1;
    analysis.stopPolling();
    void analysis.syncForAsset();
  },
);

onMounted(() => {
  void analysis.loadCapability();
  void analysis.syncForAsset();
});

// 组件卸载必须停轮询（切走选项卡/切页面时面板会被卸载）
onBeforeUnmount(() => {
  analysis.stopPolling();
});
</script>

<template>
  <div class="analysis-panel glass-card" data-testid="reference-analysis-panel">
    <div class="panel-head">
      <div class="head-left">
        <ScanEye :size="16" class="head-icon" />
        <h3 class="head-title">参考片深度拆解</h3>
        <span class="head-sub">逐镜看清制作方式、景别运镜、包装层与真实素材需求（只作参考，采用前需你确认）</span>
      </div>
      <div class="head-right">
        <label v-if="storedVideoHistory.length" class="history-pick">
          <span>生成结果历史</span>
          <select v-model="selectedVideoHistory" class="input-field select-xs" data-testid="reference-video-history">
            <option v-for="item in storedVideoHistory" :key="item.jobId" :value="item.jobId">
              {{ item.shotId }} · {{ item.kind }} · {{ item.jobId }} · {{ item.state }}
            </option>
          </select>
        </label>
        <button
          class="btn btn-secondary btn-sm"
          type="button"
          data-testid="analysis-refresh-capability"
          :disabled="analysis.capabilityLoading"
          title="重新检测参考片分析器"
          @click="analysis.loadCapability(true)"
        >
          <RefreshCw :size="12" :class="{ 'spin-icon': analysis.capabilityLoading }" />
          <span>重新检测</span>
        </button>
        <button
          class="btn btn-primary btn-sm"
          type="button"
          data-testid="analysis-entry"
          :disabled="entryDisabled"
          :title="entryTitle"
          @click="openPanel"
        >
          <Loader2 v-if="analysis.capabilityLoading" :size="14" class="spin-icon" />
          <ScanEye v-else :size="14" />
          <span>{{ expanded ? '收起深度拆解' : '深度拆解' }}</span>
        </button>
      </div>
    </div>

    <!-- 能力门禁：不可用就原文说原因，不弹窗 -->
    <div class="gate-note" :class="{ 'is-warn': gateWarn }" data-testid="analysis-gate">
      <AlertCircle v-if="gateWarn" :size="12" class="gate-icon" />
      <span class="gate-text">{{ gateNote }}</span>
    </div>

    <div v-if="expanded" class="panel-body">
      <!-- 分析模式 -->
      <div class="mode-row">
        <label class="switch-item" :title="analysis.canUseVlm ? '逐镜调用视觉模型看图，慢但制作方式更准' : (vlmGateNote || '需要先配置视觉模型')">
          <input
            v-model="analysis.enableVlm"
            type="checkbox"
            data-testid="analysis-vlm-toggle"
            :disabled="!analysis.canUseVlm || analysis.offlineOnly"
          />
          <span>启用视觉模型</span>
        </label>
        <label class="switch-item" title="不看模型，只用切镜/抽帧/节奏/包装层的确定性分析">
          <input v-model="analysis.offlineOnly" type="checkbox" data-testid="analysis-offline-only" />
          <span>只使用离线分析</span>
        </label>
        <span class="mode-hint">默认离线分析（不联网、不调模型）。</span>
        <span v-if="vlmGateNote" class="mode-warn" data-testid="analysis-vlm-gate">
          {{ vlmGateNote }}
        </span>
        <span v-else-if="analysis.enableVlm && !analysis.offlineOnly" class="mode-warn">本次会用视觉模型逐镜看图</span>
        <label v-if="analysis.effectiveVlm" class="switch-item mode-warn">
          <input v-model="analysis.visualFeeConfirmed" type="checkbox" data-testid="analysis-visual-fee-confirm" />
          <span>已核对模型设置与服务商报价，确认本次视觉分析费用</span>
        </label>
      </div>

      <!-- 起一次新分析 / 取消 -->
      <div class="action-row">
        <button
          class="btn btn-primary btn-sm"
          type="button"
          data-testid="analysis-start"
          :disabled="!analysis.canStart"
          :title="analysis.canStart ? '开始分析这条参考片' : (analysis.capabilityUsable ? '正在分析中，或还没选参考视频' : (analysis.capabilityBlockReason || '参考片分析器不可用'))"
          @click="analysis.startAnalysis()"
        >
          <Loader2 v-if="analysis.isStarting" :size="13" class="spin-icon" />
          <ScanEye v-else :size="13" />
          <span>{{ analysis.isStarting ? '正在提交…' : '开始深度拆解' }}</span>
        </button>
        <button
          v-if="analysis.hasActiveAnalysis"
          class="btn btn-secondary btn-sm"
          type="button"
          data-testid="analysis-cancel"
          @click="analysis.cancelAnalysis()"
        >
          <XCircle :size="13" />
          <span>取消分析</span>
        </button>

        <label v-if="analysis.history.length" class="history-pick">
          <span>切换这次参考片的分析记录</span>
          <select v-model="selectedAnalysisHistory" class="input-field select-xs" data-testid="analysis-history-select">
            <option v-for="item in analysis.history" :key="item.analysis_id" :value="item.analysis_id">
              {{ historyLabel(item) }}
            </option>
          </select>
        </label>
        <span v-else class="muted">这条参考片还没有分析记录</span>
      </div>

      <!-- 进度 -->
      <div v-if="status" class="progress-block" data-testid="analysis-progress">
        <div class="progress-head">
          <span class="state-chip" :class="`is-${status.kind}`">{{ status.title }}</span>
          <span v-if="status.stage" class="stage-chip">{{ stageLabel(status.stage) }}</span>
          <span class="pct">{{ progressPct }}%</span>
          <span v-if="analysis.pollError" class="poll-error">
            <AlertTriangle :size="11" />
            进度查询失败：{{ analysis.pollError }}
            <button class="link-btn" type="button" @click="analysis.refreshCurrent()">手动刷新</button>
          </span>
        </div>
        <div class="progress-bar">
          <div class="progress-fill" :class="`is-${status.kind}`" :style="{ width: `${progressPct}%` }"></div>
        </div>
        <p v-if="status.message" class="progress-msg">{{ status.message }}</p>
      </div>

      <!-- 五态 + 待确认标记（运行中只留进度条，终态才出这块，避免重复两遍"分析中"） -->
      <div
        v-if="status && (status.kind !== 'running' || status.hasPending)"
        class="status-block"
        :class="`is-${status.kind}`"
        :data-state="status.kind"
        data-testid="analysis-status"
      >
        <div class="status-title">
          <CheckCircle2 v-if="status.kind === 'succeeded'" :size="14" />
          <AlertTriangle v-else-if="status.kind === 'partial'" :size="14" />
          <XCircle v-else-if="status.kind === 'failed'" :size="14" />
          <XCircle v-else-if="status.kind === 'cancelled'" :size="14" />
          <Loader2 v-else :size="14" class="spin-icon" />
          <span>{{ status.title }}</span>
          <span v-if="status.hasPending" class="pending-badge" data-testid="analysis-pending-badge">
            有待人工确认的镜头（{{ status.pendingCount }}）
          </span>
        </div>

        <p v-if="status.kind === 'failed' && status.errorCode" class="status-error" data-testid="analysis-error">
          {{ status.errorCode }}：{{ status.errorMessage || status.message }}
        </p>
        <p v-else-if="status.kind === 'cancelled'" class="status-message">没有可用结果。可以重新分析，或退回自动拆分镜头。</p>

        <ul v-if="status.degradations.length" class="degradation-list" data-testid="analysis-degradations">
          <li v-for="(item, i) in status.degradations" :key="i">{{ item }}</li>
        </ul>

        <div v-if="showFallbackHint" class="fallback-box" data-testid="analysis-fallback">
          <span>深度拆解没有可用结果，可以退回现有能力：按参考片画面切换自动拆分镜头，流程不变。</span>
          <button class="btn btn-secondary btn-sm" type="button" :disabled="replicateStore.isDetectingShots" @click="onFallback">
            <Scissors :size="12" />
            <span>{{ replicateStore.isDetectingShots ? '正在拆分…' : '改用自动拆分镜头' }}</span>
          </button>
        </div>
      </div>

      <!-- 整片摘要（收起来，避免长报告撑破布局） -->
      <p v-if="analysis.currentResult?.analyzer?.visual_coverage" class="summary-meta" data-testid="analysis-visual-coverage">
        逐镜看图 {{ analysis.currentResult.analyzer.visual_coverage.observed_shots }} / {{ analysis.currentResult.analyzer.visual_coverage.total_shots }} 镜
        · 画面描述 {{ analysis.currentResult.analyzer.visual_coverage.described_shots }} 镜
      </p>
      <details v-if="analysis.currentResult?.summary?.verdict" class="summary-block">
        <summary>整片结论</summary>
        <p class="summary-verdict">{{ analysis.currentResult?.summary?.verdict }}</p>
        <p class="summary-meta">
          镜头数 {{ analysis.currentResult?.summary?.shot_count || analysis.shots.length }}
          <template v-if="analysis.currentResult?.summary?.pacing"> · {{ analysis.currentResult?.summary?.pacing }}</template>
          <template v-if="analysis.currentResult?.summary?.hook"> · 开场：{{ analysis.currentResult?.summary?.hook }}</template>
        </p>
      </details>

      <!-- 逐镜列表 + 确认工具条 -->
      <details v-if="analysis.currentResult?.packaging?.text_cues?.length" class="summary-block" data-testid="analysis-text-timeline">
        <summary>字幕与画面文字（{{ analysis.currentResult.packaging.text_cues.length }} 条）</summary>
        <div class="text-timeline">
          <p v-for="(cue, index) in analysis.currentResult.packaging.text_cues" :key="index" data-testid="analysis-text-cue">
            <span class="summary-meta">{{ formatSeconds(cue.start) }}–{{ formatSeconds(cue.end) }}s · {{ cue.kind_zh || cue.kind }}</span>
            <span>{{ cue.text }}</span>
          </p>
        </div>
      </details>

      <template v-if="analysis.shots.length">
        <div class="confirm-bar">
          <label class="switch-item">
            <input v-model="analysis.pendingOnly" type="checkbox" data-testid="analysis-pending-only" />
            <span>只看待确认镜头（{{ analysis.pendingShots.length }}）</span>
          </label>
          <span class="count-chip">已勾选 {{ analysis.selectedCount }} / 共 {{ analysis.shots.length }}</span>
          <button class="btn btn-secondary btn-xs" type="button" data-testid="analysis-select-pending" @click="analysis.selectAllPending()">
            <ListChecks :size="12" />
            <span>全选待确认</span>
          </button>
          <button class="btn btn-secondary btn-xs" type="button" @click="analysis.selectAllShots()">全选全部</button>
          <button class="btn btn-secondary btn-xs" type="button" @click="analysis.clearSelection()">清空勾选</button>
          <button
            class="btn btn-primary btn-xs confirm-btn"
            type="button"
            data-testid="analysis-confirm"
            :disabled="analysis.confirming || !analysis.selectedCount"
            @click="analysis.confirmShots()"
          >
            <Loader2 v-if="analysis.confirming" :size="12" class="spin-icon" />
            <CheckCircle2 v-else :size="12" />
            <span>{{ analysis.confirming ? '正在提交…' : `确认所选 ${analysis.selectedCount} 镜` }}</span>
          </button>
        </div>

        <p class="rule-note">
          只有确认过的镜头才会进入「采用计划」；未确认的镜头永远不会被带进出片流程。
          区间可以改（结束必须大于开始），改的是参考片上的取用范围。
        </p>

        <div class="shot-list" data-testid="analysis-shot-list">
          <AnalysisShotCard
            v-for="shot in paged.items"
            :key="shot.shot_id"
            :shot="shot"
            :api-base="analysis.apiBaseUrl"
            :selected="analysis.selectedShotIds.includes(shot.shot_id)"
            :range="analysis.shotRanges[shot.shot_id]"
            :confirmed="analysis.confirmedShotIds.has(shot.shot_id)"
            @update:selected="analysis.toggleShotSelection(shot.shot_id, $event)"
            @update:range="analysis.setShotRange(shot.shot_id, $event)"
          />
          <p v-if="!paged.items.length" class="muted empty-line">没有待确认的镜头了。</p>
        </div>

        <div v-if="paged.totalPages > 1" class="pager" data-testid="analysis-pager">
          <button class="btn btn-secondary btn-xs" type="button" :disabled="paged.page <= 1" @click="goPage(paged.page - 1)">
            <ChevronLeft :size="12" />
            <span>上一页</span>
          </button>
          <span class="pager-info">第 {{ paged.page }} / {{ paged.totalPages }} 页（共 {{ paged.total }} 镜）</span>
          <button class="btn btn-secondary btn-xs" type="button" :disabled="paged.page >= paged.totalPages" @click="goPage(paged.page + 1)">
            <span>下一页</span>
            <ChevronRight :size="12" />
          </button>
        </div>

        <!-- 采用 -->
        <div class="adopt-row">
          <button
            class="btn btn-primary btn-sm"
            type="button"
            data-testid="analysis-adopt"
            :disabled="analysis.adoptLoading || analysis.confirming || analysis.resultLoading"
            @click="onAdopt"
          >
            <Loader2 v-if="analysis.adoptLoading" :size="13" class="spin-icon" />
            <ListChecks v-else :size="13" />
            <span>{{ analysis.adoptLoading ? '正在读取采用计划…' : '采用到分镜表' }}</span>
          </button>
          <button
            v-if="analysis.canUndoAdopt"
            class="btn btn-secondary btn-sm"
            type="button"
            data-testid="analysis-undo-adopt"
            @click="analysis.undoAdopt()"
          >
            <Undo2 :size="13" />
            <span>撤回上次采用</span>
          </button>
          <span class="adopt-hint">只写参考区间，不替你选素材；素材仍需你逐镜指定</span>
        </div>

        <div v-if="analysis.adoptPlan && analysis.adoptPlan.ready === false" class="blocked-box" data-testid="analysis-blocked">
          <div class="blocked-title">
            <AlertTriangle :size="12" />
            <span>还不能采用（{{ blockedText || '采用计划未就绪' }}）</span>
          </div>
          <ul>
            <li v-for="(item, i) in blockedPreview" :key="i">{{ item.shot_id }}：{{ item.message }}</li>
          </ul>
          <p v-if="blockedRest > 0" class="muted">还有 {{ blockedRest }} 个镜头未列出，确认后再点一次「采用到分镜表」即可。</p>
        </div>
      </template>

      <p v-else-if="status && (status.kind === 'succeeded' || status.kind === 'partial')" class="muted empty-line">
        这次分析没有可展示的镜头。
      </p>
      <p v-else-if="!status" class="muted empty-line">
        选好参考视频后点「开始深度拆解」。分析只读取参考片，不会改动你的素材。
      </p>
    </div>
  </div>
</template>

<style scoped>
.analysis-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  overflow: hidden;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.head-icon {
  color: var(--primary);
  flex: 0 0 auto;
}

.head-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-hero);
  margin: 0;
  white-space: nowrap;
}

.head-sub {
  font-size: 11px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.head-right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.gate-note {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-muted);
  padding: 4px 8px;
  border-radius: var(--radius-sm);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
}

.gate-note.is-warn {
  color: #b45309;
  background: rgba(245, 158, 11, 0.1);
  border-color: rgba(245, 158, 11, 0.35);
}

.gate-icon {
  flex: 0 0 auto;
}

.gate-text {
  line-height: 1.5;
}

.panel-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border-top: 1px solid var(--border-subtle);
  padding-top: 8px;
}

.mode-row,
.action-row,
.confirm-bar,
.adopt-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.switch-item {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: var(--text-sub);
  cursor: pointer;
}

.switch-item input[type='checkbox'] {
  cursor: pointer;
}

.mode-hint {
  font-size: 11px;
  color: var(--text-muted);
}

.mode-warn {
  font-size: 11px;
  color: #b45309;
}

.history-pick {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--text-muted);
  margin-left: auto;
}

.select-xs {
  height: 26px;
  font-size: 11.5px;
  padding: 0 6px;
  max-width: 260px;
}

.muted {
  font-size: 11px;
  color: var(--text-muted);
}

.progress-block {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.progress-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: var(--text-sub);
}

.state-chip {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  color: var(--text-sub);
}

.state-chip.is-succeeded {
  color: #15803d;
  border-color: rgba(21, 128, 61, 0.35);
  background: rgba(21, 128, 61, 0.1);
}

.state-chip.is-partial {
  color: #b45309;
  border-color: rgba(245, 158, 11, 0.4);
  background: rgba(245, 158, 11, 0.12);
}

.state-chip.is-failed {
  color: var(--danger-text);
  border-color: var(--danger-border);
  background: var(--danger-light);
}

.state-chip.is-cancelled {
  color: var(--text-muted);
}

.stage-chip {
  font-size: 10.5px;
  color: var(--text-muted);
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
}

.pct {
  font-family: monospace;
  font-size: 11px;
  color: var(--text-hero);
}

.poll-error {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: #b45309;
  margin-left: auto;
}

.link-btn {
  border: none;
  background: transparent;
  color: var(--primary);
  font-family: inherit;
  font-size: 11px;
  cursor: pointer;
  padding: 0 2px;
}

.progress-bar {
  height: 4px;
  border-radius: 2px;
  background: var(--surface-muted);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: var(--primary);
  transition: width 0.3s ease;
}

.progress-fill.is-failed {
  background: var(--danger);
}

.progress-fill.is-partial {
  background: #f59e0b;
}

.progress-msg {
  margin: 0;
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.5;
  word-break: break-word;
}

.status-block {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 8px 10px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-alt);
}

.status-block.is-succeeded {
  border-color: rgba(21, 128, 61, 0.3);
  background: rgba(21, 128, 61, 0.07);
}

.status-block.is-partial {
  border-color: rgba(245, 158, 11, 0.4);
  background: rgba(245, 158, 11, 0.08);
}

.status-block.is-failed {
  border-color: var(--danger-border);
  background: var(--danger-light);
}

.status-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-hero);
  flex-wrap: wrap;
}

.pending-badge {
  font-size: 10.5px;
  font-weight: 500;
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  background: rgba(245, 158, 11, 0.16);
  color: #b45309;
}

.status-error {
  margin: 0;
  font-size: 11.5px;
  color: var(--danger-text);
  font-family: monospace;
  word-break: break-word;
}

.status-message {
  margin: 0;
  font-size: 11.5px;
  color: var(--text-sub);
}

.degradation-list {
  margin: 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 11.5px;
  color: var(--text-sub);
  line-height: 1.5;
  max-height: 132px;
  overflow-y: auto;
}

.fallback-box {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: var(--text-sub);
  padding-top: 4px;
  border-top: 1px dashed var(--border);
}

.summary-block {
  font-size: 11.5px;
  color: var(--text-sub);
}

.summary-block summary {
  cursor: pointer;
  color: var(--text-muted);
  user-select: none;
}

.summary-verdict {
  margin: 4px 0 2px;
  line-height: 1.6;
  max-height: 88px;
  overflow-y: auto;
}

.text-timeline { max-height: 240px; overflow-y: auto; }
.text-timeline p { display: flex; gap: 12px; align-items: baseline; padding: 4px 0; }
.text-timeline .summary-meta { flex-shrink: 0; font-variant-numeric: tabular-nums; }
.summary-meta {
  margin: 0;
  font-size: 11px;
  color: var(--text-muted);
}

.count-chip {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  background: var(--surface-muted);
  color: var(--text-sub);
}

.confirm-btn {
  margin-left: auto;
}

.rule-note {
  margin: 0;
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.5;
}

.shot-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 460px;
  overflow-y: auto;
  padding-right: 4px;
}

.empty-line {
  margin: 4px 0;
}

.pager {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: center;
  font-size: 11px;
  color: var(--text-muted);
}

.adopt-hint {
  font-size: 11px;
  color: var(--text-muted);
}

.blocked-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: rgba(245, 158, 11, 0.08);
  border: 1px solid rgba(245, 158, 11, 0.35);
  font-size: 11px;
  color: var(--text-sub);
}

.blocked-title {
  display: flex;
  align-items: center;
  gap: 4px;
  color: #b45309;
  font-weight: 600;
}

.blocked-box ul {
  margin: 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 96px;
  overflow-y: auto;
}

.btn-xs {
  height: 24px;
  padding: 0 8px;
  font-size: 11px;
}

.btn-sm {
  height: 28px;
  padding: 0 10px;
  font-size: 11.5px;
}

.spin-icon {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}
</style>
