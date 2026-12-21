<script setup lang="ts">
import { computed, ref } from 'vue';
import { useAgentStore } from '@/stores/agent-store';
import { useAppStore } from '@/stores/app-state';
import { AlertCircle, ChevronRight, FolderOpen, Loader2, RefreshCw } from 'lucide-vue-next';
import UiSelect from '@/components/common/UiSelect.vue';

const agentStore = useAgentStore();

/** 扫描状态必须让用户看见：不做「转圈到底」的假象，也不隐藏失败文件。 */
const SCAN_LABELS: Record<string, string> = {
  idle: '未扫描',
  picking: '正在选择目录',
  scanning: '正在扫描…',
  ready: '扫描完成',
  empty: '目录内没有视频',
  partial: '部分可用',
  error: '扫描失败',
};
const scanStateLabel = computed(
  () => SCAN_LABELS[agentStore.materialScanState] || agentStore.materialScanState,
);
const scanSummary = computed(() => {
  const scan = agentStore.materialScan;
  if (!scan) return '';
  const parts = [`扫到 ${scan.scanned} 个视频`, `可用 ${scan.valid} 个`];
  if (scan.failed) parts.push(`失败 ${scan.failed} 个`);
  if (scan.total_duration) parts.push(`总时长 ${Math.round(scan.total_duration)} 秒`);
  if (scan.truncated) parts.push('已达数量上限，其余未扫描');
  parts.push('仅读取时长/分辨率等元数据，未做画面内容分析');
  return parts.join(' · ');
});
const appStore = useAppStore();

const CUSTOM = '__custom__';

const ratios = [
  { label: '9:16 竖屏', value: '9:16' },
  { label: '16:9 横屏', value: '16:9' },
  { label: '1:1 方形', value: '1:1' },
  { label: '4:5', value: '4:5' },
  { label: '3:4 小红书', value: '3:4' },
  { label: '21:9 宽银幕', value: '21:9' },
  { label: '2.35:1', value: '2.35:1' },
  { label: '自定义…', value: CUSTOM },
];

const voices = [
  { label: '小云 · 女声', value: 'xiaoyun' },
  { label: '晓晓 · 解说', value: 'zh-CN-XiaoxiaoNeural' },
  { label: '云扬 · 男声', value: 'zh-CN-YunyangNeural' },
  { label: '云希 · 播报', value: 'zh-CN-YunxiNeural' },
  { label: '自定义…', value: CUSTOM },
];

const sources = [
  { label: '本地', value: 'local' },
  { label: '素材市场', value: 'stock' },
  { label: '自动补材', value: 'auto' },
];

/** 自定义比例/音色：选「自定义…」后用手输值，留空则回落到默认。 */
const customRatio = ref('');
const customVoice = ref('');

const ratioModel = computed({
  get: () =>
    ratios.some((r) => r.value === agentStore.videoRatio) ? agentStore.videoRatio : CUSTOM,
  set: (value: string) => {
    if (value === CUSTOM) {
      agentStore.videoRatio = customRatio.value;
      return;
    }
    customRatio.value = '';
    agentStore.videoRatio = value;
  },
});

const voiceModel = computed({
  get: () =>
    voices.some((v) => v.value === agentStore.selectedVoice) ? agentStore.selectedVoice : CUSTOM,
  set: (value: string) => {
    if (value === CUSTOM) {
      agentStore.selectedVoice = customVoice.value;
      return;
    }
    customVoice.value = '';
    agentStore.selectedVoice = value;
  },
});

/** 「重新检查」顺带刷新页头引擎状态：两处结论必须同源，不能一边「Agent 可用」一边「AI 未就绪」。 */
async function recheck() {
  await Promise.all([agentStore.initialize(), appStore.checkHealth()]);
}

function goToSettings() {
  appStore.currentView = 'settings';
}
</script>

<template>
  <div class="agent-input-card glass-card">
    <!-- 唯一的配置提示：缺模型时只出现这一条，入口和重检都在这里 -->
    <!-- 还没读到过状态（冷启动头十几秒）时不能断言「不能生成」，否则会把等待说成配置故障 -->
    <div
      v-if="!agentStore.isAiConfigured"
      class="notice"
      :class="agentStore.agentStatus && !agentStore.engineWarmingUp ? 'tone-warning' : 'tone-info'"
    >
      <Loader2 v-if="!agentStore.agentStatus || agentStore.engineWarmingUp" :size="15" class="spin-icon" />
      <AlertCircle v-else :size="15" />
      <div class="notice-body">
        <div class="notice-title">
          {{ !agentStore.agentStatus
            ? '正在确认 Agent 状态…'
            : agentStore.engineWarmingUp ? '原引擎启动中，稍后可生成方案' : 'Agent 暂时不能生成方案' }}
        </div>
        <div class="notice-desc">
          {{ !agentStore.agentStatus
            ? '原引擎冷启动约需 20~30 秒，就绪后这里会自动刷新。'
            : agentStore.engineWarmingUp
              ? (agentStore.aiMissingReason || '原引擎启动中，就绪后这里会自动刷新。')
              : (agentStore.aiMissingReason || '配置 DeepSeek、通义千问、OpenAI 或本地 Ollama 后即可生成方案。') }}
        </div>
      </div>
      <div v-if="agentStore.agentStatus && !agentStore.engineWarmingUp" class="notice-actions">
        <button class="btn btn-link" :disabled="agentStore.isBusy" @click="recheck()">
          <RefreshCw :size="12" />
          <span>重新检查</span>
        </button>
        <button class="btn btn-link is-accent" @click="goToSettings">
          <span>配置模型</span>
          <ChevronRight :size="13" />
        </button>
      </div>
    </div>

    <div class="field">
      <label class="field-label" for="agent-idea">视频需求</label>
      <textarea
        id="agent-idea"
        v-model="agentStore.ideaPrompt"
        rows="3"
        class="input-field textarea-field"
        placeholder="例：夏季防晒衣，30 秒带货短视频。开头 3 秒展示暴晒痛点，中段展示面料透气，结尾引导下单。"
      ></textarea>
    </div>

    <div class="field">
      <div class="field-head">
        <label class="field-label" for="agent-material-dir">素材目录</label>
        <span class="scan-state" :class="`scan-${agentStore.materialScanState}`">{{ scanStateLabel }}</span>
      </div>
      <div class="dir-row">
        <!-- 路径输入框：重新扫描放在框内右侧，属于这个路径本身的操作 -->
        <div class="dir-input">
          <input
            id="agent-material-dir"
            v-model="agentStore.materialDirectory"
            class="input-field"
            :disabled="agentStore.isBusy"
            placeholder="选择或粘贴素材所在文件夹，回车扫描"
            spellcheck="false"
            @keyup.enter="agentStore.scanMaterials()"
          />
          <button
            class="dir-rescan"
            title="重新扫描"
            aria-label="重新扫描"
            :disabled="agentStore.isBusy || agentStore.scanRunning || !agentStore.materialDirectory.trim()"
            @click="agentStore.scanMaterials()"
          >
            <RefreshCw :size="13" :class="{ 'spin-icon': agentStore.scanRunning }" />
          </button>
        </div>
        <button
          class="btn"
          :disabled="agentStore.isBusy || !appStore.isDesktopBridgeReady"
          @click="agentStore.pickAndScanMaterials()"
        >
          <FolderOpen :size="14" />
          <span>浏览…</span>
        </button>
        <span class="row-divider" aria-hidden="true"></span>
        <label class="source-label">
          <span>来源</span>
          <UiSelect
            v-model="agentStore.materialSource"
            aria-label="素材来源"
            :disabled="agentStore.isBusy"
            :options="sources"
          />
        </label>
      </div>
      <p class="dir-hint" :class="{ 'is-pending': !scanSummary && agentStore.materialDirSource === 'none' }">
        <template v-if="scanSummary">{{ scanSummary }}</template>
        <template v-else-if="agentStore.materialDirSource === 'none'">生成方案前需要指定素材文件夹，Agent 只会从这里挑选镜头。</template>
        <template v-else-if="agentStore.materialDirSource === 'library'">已自动使用素材库所在文件夹，如需换素材请点「浏览…」。</template>
        <template v-else>按回车或点框内刷新图标即可扫描该文件夹。</template>
      </p>
      <p v-if="agentStore.materialScanError" class="dir-hint is-error">{{ agentStore.materialScanError }}</p>
      <details v-if="(agentStore.materialScan?.errors?.length || 0) > 0" class="scan-errors">
        <summary>{{ agentStore.materialScan?.errors?.length }} 个文件无法读取</summary>
        <ul>
          <li v-for="(item, index) in agentStore.materialScan?.errors || []" :key="index">{{ item.path }}：{{ item.message }}</li>
        </ul>
      </details>
    </div>

    <!-- 参数行：画幅、配音、时长 + 主操作 -->
    <div class="options-row">
      <div class="option-item">
        <label class="field-label" for="agent-ratio">画面比例</label>
        <UiSelect id="agent-ratio" v-model="ratioModel" :options="ratios" />
        <input
          v-if="ratioModel === CUSTOM"
          v-model="customRatio"
          class="input-field custom-field"
          placeholder="如 4:5 或 2.35:1"
          @input="agentStore.videoRatio = customRatio"
        />
      </div>

      <div class="option-item">
        <label class="field-label" for="agent-voice">配音</label>
        <UiSelect id="agent-voice" v-model="voiceModel" :options="voices" />
        <input
          v-if="voiceModel === CUSTOM"
          v-model="customVoice"
          class="input-field custom-field"
          placeholder="如 zh-CN-YunjianNeural"
          @input="agentStore.selectedVoice = customVoice"
        />
      </div>

      <div class="option-item narrow">
        <label class="field-label" for="agent-duration">时长（秒）</label>
        <input
          id="agent-duration"
          v-model.number="agentStore.targetDuration"
          type="number"
          min="1"
          max="900"
          class="input-field duration-field"
        />
      </div>

      <div class="plan-action">
        <span v-if="!agentStore.isAiConfigured" class="plan-blocked">
          {{ !agentStore.agentStatus || agentStore.engineWarmingUp ? '等待引擎启动' : '需先配置模型' }}
        </span>
        <button
          class="btn btn-primary plan-btn"
          :disabled="agentStore.isBusy || !agentStore.isAiConfigured"
          @click="agentStore.generatePlan()"
        >
          <Loader2 v-if="agentStore.status === 'planning'" class="spin-icon" :size="14" />
          <span>{{ agentStore.status === 'planning' ? '正在生成方案…' : '生成剪辑方案' }}</span>
        </button>
      </div>
    </div>
  </div>
</template>
<style scoped>
.agent-input-card {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.field-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text-title);
}

.textarea-field {
  height: auto;
  min-height: 72px;
  padding: 8px 10px;
  resize: vertical;
  line-height: 1.6;
  user-select: text;
}

.dir-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.dir-input {
  position: relative;
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
}

.dir-input > .input-field {
  padding-right: 34px;
}

.dir-rescan {
  position: absolute;
  right: 3px;
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  padding: 0;
  color: var(--text-sub);
  background: transparent;
  border: none;
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.dir-rescan:hover:not(:disabled) {
  color: var(--text-hero);
  background: var(--hover-bg);
}

.dir-rescan:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.dir-rescan:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 0;
}

.row-divider {
  width: 1px;
  height: 18px;
  margin: 0 4px;
  background: var(--border);
}

/* 原生 select 未设样式时只有约 19px 高，低于 24px 最小命中区 */
.source-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-sub);
  white-space: nowrap;
}

.source-label :deep(.ui-select-trigger) {
  width: 112px;
  min-height: 28px;
}

.scan-state {
  font-size: 11.5px;
  color: var(--text-muted);
}

.scan-state.scan-ready { color: var(--success-text); }
.scan-state.scan-partial,
.scan-state.scan-empty { color: var(--warning-text); }
.scan-state.scan-error { color: var(--danger-text); }

.dir-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-muted);
}

.dir-hint.is-pending {
  color: var(--text-sub);
}

.dir-hint.is-error {
  color: var(--danger-text);
}

.scan-errors {
  font-size: 12px;
  color: var(--text-sub);
}

.scan-errors summary {
  cursor: pointer;
}

.scan-errors ul {
  margin: 4px 0 0 16px;
  user-select: text;
}

.options-row {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 14px;
  border-top: 1px solid var(--border-subtle);
}

.option-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 150px;
}

.option-item.narrow {
  width: 96px;
}

.custom-field {
  font-size: 12px;
}

.plan-action {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 10px;
}

.plan-blocked {
  font-size: 12px;
  color: var(--text-muted);
}

.plan-btn {
  height: 34px;
  padding: 0 18px;
}

.spin-icon {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>