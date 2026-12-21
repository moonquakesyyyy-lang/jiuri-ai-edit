<script setup lang="ts">
/**
 * 第 6 步：出片。（出片报告 + Hypit 署名）
 *
 * 进度：直接读 taskStore 里 trackTask 建立的快照，stage 用契约 §2.2 的中文映射。
 * 失败：`E_HYPIT_*` → 中文「结论 + 为什么 + 怎么办」，工程细节折叠。
 * 署名：许可证第 1(c) 条要求保留，报告卡片底部固定展示，不提供隐藏入口。
 */
import { computed } from 'vue';
import {
  Loader2,
  CheckCircle2,
  AlertTriangle,
  FolderOpen,
  RotateCw,
  Zap,
  FileVideo,
  Sparkles,
} from 'lucide-vue-next';
import { useTaskStore } from '@/stores/task-store';
import HypitAttribution from './HypitAttribution.vue';
import type { HypitWizardApi } from './useHypitWizard';

const props = defineProps<{ wizard: HypitWizardApi }>();
const emit = defineEmits<{ (e: 'switch-quick'): void }>();
const taskStore = useTaskStore();

const running = computed(() => !!props.wizard.taskId.value
  && !props.wizard.isFinished.value
  && !props.wizard.isFailed.value
  && !props.wizard.isCancelled.value);
const files = computed(() => props.wizard.outputFiles.value);

function openDir() {
  // 用本任务产物所在的目录。任务中心的 activeTask 可能是另一条片子——不传路径
  // 就会打开错的文件夹，用户以为出片失败或找错地方。
  const first = files.value[0] || '';
  void taskStore.openOutputDir(first ? first.replace(/[\\/][^\\/]+$/, '') : undefined);
}

function reveal(path: string) {
  void taskStore.revealOutputFile(path);
}

const error = computed(() => props.wizard.errorCopy.value);
</script>

<template>
  <section class="hypit-step" data-testid="hypit-step-result">
    <!-- 出片中 -->
    <div v-if="running" class="progress-card" data-testid="hypit-progress">
      <div class="progress-head">
        <Loader2 :size="16" class="spin-anim progress-icon" />
        <span class="progress-stage" data-testid="hypit-progress-stage">{{ wizard.stageText.value }}</span>
        <span class="progress-pct">{{ wizard.progress.value }}%</span>
      </div>
      <div class="progress-track">
        <div class="progress-fill" :style="{ width: `${wizard.progress.value}%` }"></div>
      </div>
      <p class="progress-note">
        任务号 {{ wizard.taskId.value }}。可以先去忙别的，出片完成会在任务中心提示；关掉这个页面不会中断。
      </p>
    </div>

    <!-- 出片失败 -->
    <div v-else-if="error" class="error-card" data-testid="hypit-error-card">
      <div class="error-head">
        <AlertTriangle :size="16" class="error-icon" />
        <span class="error-title" data-testid="hypit-error-title">{{ error.title }}</span>
      </div>
      <p class="error-detail">{{ error.detail }}</p>
      <p class="error-action"><b>怎么办：</b>{{ error.action }}</p>
      <details v-if="wizard.errorDetail.value" class="error-raw">
        <summary>技术细节（给客服看）</summary>
        <pre>{{ wizard.errorDetail.value }}</pre>
      </details>
      <div class="error-buttons">
        <button class="btn btn-primary" type="button" data-testid="hypit-retry" @click="wizard.retry()">
          <RotateCw :size="13" />
          <span>重新出片</span>
        </button>
        <button
          v-if="error.suggestQuickMode"
          class="btn btn-secondary"
          type="button"
          data-testid="hypit-error-quick"
          @click="emit('switch-quick')"
        >
          <Zap :size="13" />
          <span>改用快速模式（不用 Hypit）</span>
        </button>
      </div>
    </div>

    <!-- 已取消：也是终态，不能继续显示「出片中」 -->
    <div v-else-if="wizard.isCancelled.value" class="error-card" data-testid="hypit-cancelled-card">
      <div class="error-head">
        <AlertTriangle :size="16" class="error-icon" />
        <span class="error-title" data-testid="hypit-cancelled-title">这次出片已取消</span>
      </div>
      <p class="error-detail">任务在中途被取消了，没有产出成片，已经渲染的部分不会保留。</p>
      <p class="error-action"><b>怎么办：</b>点下面的按钮重新出片，这次等它自己跑完。</p>
      <div class="error-buttons">
        <button
          class="btn btn-primary"
          type="button"
          data-testid="hypit-cancelled-retry"
          @click="wizard.retry()"
        >
          <RotateCw :size="13" />
          <span>重新出片</span>
        </button>
      </div>
    </div>

    <!-- 出片成功：出片报告 -->
    <div v-else-if="wizard.isFinished.value" class="report-card" data-testid="hypit-report">
      <div class="report-head">
        <CheckCircle2 :size="18" class="report-icon" />
        <span class="report-title">出片完成</span>
        <span class="report-time">{{ new Date(wizard.createdAt.value || Date.now()).toLocaleString() }}</span>
      </div>

      <div class="report-rows">
        <div class="report-row">
          <span class="row-label">模板</span>
          <span class="row-value">{{ wizard.template.value?.name || '—' }}</span>
        </div>
        <div class="report-row">
          <span class="row-label">素材</span>
          <span class="row-value">{{ wizard.assetIds.value.length }} 个</span>
        </div>
        <div class="report-row">
          <span class="row-label">任务号</span>
          <span class="row-value mono">{{ wizard.taskId.value }}</span>
        </div>
      </div>

      <div v-if="files.length" class="output-list">
        <div v-for="file in files" :key="file" class="output-row" data-testid="hypit-output-file">
          <FileVideo :size="14" class="output-icon" />
          <span class="output-path mono">{{ file }}</span>
          <button class="link-btn" type="button" @click="reveal(file)">
            <FolderOpen :size="12" />
            <span>打开位置</span>
          </button>
        </div>
      </div>
      <p v-else class="output-empty">成片已经生成，点下面的「打开输出目录」就能看到。</p>

      <div class="report-actions">
        <button class="btn btn-primary" type="button" data-testid="hypit-open-output" @click="openDir">
          <FolderOpen :size="13" />
          <span>打开输出目录</span>
        </button>
        <button class="btn btn-secondary" type="button" data-testid="hypit-again" @click="wizard.reset()">
          <Sparkles :size="13" />
          <span>再做一条</span>
        </button>
      </div>

      <!-- 署名：许可证 1(c)，不许删改 -->
      <HypitAttribution compact />
    </div>

    <!-- 兜底：还没有任务号（理论上进不来） -->
    <div v-else class="empty-card">
      <Sparkles :size="28" class="empty-icon" />
      <p>还没有出片任务。回到第 5 步点「开始出片」。</p>
    </div>
  </section>
</template>

<style scoped>
.hypit-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.progress-card,
.error-card,
.report-card,
.empty-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-card);
}

.progress-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.progress-icon {
  color: var(--primary);
}

.progress-stage {
  flex: 1;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-hero);
}

.progress-pct {
  font-family: monospace;
  font-size: 13px;
  color: var(--primary);
}

.progress-track {
  height: 6px;
  border-radius: var(--radius-pill);
  background: var(--surface-muted);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: var(--radius-pill);
  background: var(--brand);
  transition: width 0.3s ease;
}

.progress-note {
  margin: 0;
  font-size: 11.5px;
  color: var(--text-muted);
}

.error-card {
  border-color: var(--danger-border);
  background: var(--danger-light);
}

.error-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.error-icon {
  color: var(--danger);
  flex-shrink: 0;
}

.error-title {
  font-size: 13.5px;
  font-weight: 700;
  color: var(--danger-text);
}

.error-detail {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-body);
}

.error-action {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-title);
}

.error-raw {
  font-size: 11.5px;
  color: var(--text-muted);
}

.error-raw pre {
  margin: 4px 0 0;
  padding: 6px 8px;
  font-size: 11px;
  white-space: pre-wrap;
  word-break: break-all;
  background: var(--surface-muted);
  border-radius: var(--radius-sm);
}

.error-buttons,
.report-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.report-card {
  border-color: var(--success-border);
}

.report-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.report-icon {
  color: var(--success);
}

.report-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--text-hero);
}

.report-time {
  margin-left: auto;
  font-size: 11px;
  color: var(--text-muted);
}

.report-rows {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}

.report-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-size: 12px;
}

.row-label {
  color: var(--text-muted);
}

.row-value {
  color: var(--text-hero);
  font-weight: 600;
}

.mono {
  font-family: monospace;
  font-weight: 400;
}

.output-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.output-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--surface-alt);
  font-size: 11.5px;
}

.output-icon {
  color: var(--primary);
  flex-shrink: 0;
}

.output-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-body);
}

.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 6px;
  font-size: 11px;
  border: none;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
  flex-shrink: 0;
}

.output-empty {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
}

.empty-card {
  align-items: center;
  text-align: center;
  color: var(--text-muted);
  font-size: 12px;
}

.empty-icon {
  opacity: 0.5;
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 12px;
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  cursor: pointer;
}

.btn-primary {
  background: var(--brand);
  border-color: var(--brand);
  color: #ffffff;
}

.btn-secondary {
  background: var(--surface-muted);
  color: var(--text-title);
}

.spin-anim {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
