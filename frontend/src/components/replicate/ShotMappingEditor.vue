<script setup lang="ts">
import { useReplicateStore } from '@/stores/replicate-store';
import { useAssetStore } from '@/stores/asset-store';
import { useVideoGenerationStore } from '@/stores/video-generation-store';
import { useAssetImport } from '@/composables/useAssetImport';
import {
  Plus,
  Trash2,
  AlertCircle,
  Folder,
  Layers,
  Sparkles,
  Loader2,
  Scissors,
  Undo2,
  Video,
  Upload,
} from 'lucide-vue-next';
import { computed, ref } from 'vue';

const replicateStore = useReplicateStore();
const props = defineProps<{ embedded?: boolean }>();
const assetStore = useAssetStore();
const videoGeneration = useVideoGenerationStore();
const { importVideos } = useAssetImport();
const sourceAssets = computed(() => assetStore.assets.filter(asset =>
  asset.id !== replicateStore.referenceAssetId && asset.asset_id !== replicateStore.referenceAssetId));

// 「所有分镜都用」：一次给全部分镜选同一个素材，按顺序各取一段，选完复位
const bulkAssetId = ref('');
function applyBulk() {
  if (!bulkAssetId.value) return;
  replicateStore.applySourceToAll(bulkAssetId.value);
  bulkAssetId.value = '';
}

function recommendUnmapped() {
  const assigned = replicateStore.recommendSourcesForUnmappedShots();
  if (assigned) {
    // The recommendation remains editable in the mapping table before submission.
    replicateStore.shotDetectNote = `已按素材时长、画幅和分辨率推荐 ${assigned} 个未映射镜头`;
  }
}

function getErrorsForShot(shotId: string) {
  return replicateStore.shotValidationErrors.filter((e) => e.shot_id === shotId);
}
</script>

<template>
  <div class="editor-container glass-card">
    <div class="editor-header">
      <div class="header-left">
        <Layers :size="16" class="header-icon" />
        <h3 class="header-title">分镜切片与素材映射表</h3>
        <span class="shot-count">{{ replicateStore.shots.length }} 个分镜</span>
      </div>

      <div class="header-actions">
        <button class="btn btn-secondary btn-sm" type="button" data-testid="replicate-import-sources"
          :disabled="assetStore.isImporting" @click="importVideos">
          <Upload :size="14" />
          <span>{{ assetStore.isImporting ? '正在导入素材…' : '导入源素材' }}</span>
        </button>
        <button
          class="btn btn-secondary btn-sm"
          data-testid="auto-split-shots"
          :disabled="!replicateStore.referenceAssetId || replicateStore.isDetectingShots"
          :title="replicateStore.referenceAssetId ? '按参考视频的画面切换重新拆分，会替换下面的分镜表' : '先在上方选择参考视频'"
          @click="replicateStore.autoSplitShots()"
        >
          <Loader2 v-if="replicateStore.isDetectingShots" :size="14" class="spin-icon" />
          <Scissors v-else :size="14" />
          <span>{{ replicateStore.isDetectingShots ? '正在拆分镜头…' : '自动拆分镜头' }}</span>
        </button>
        <button
          v-if="replicateStore.canUndoSplit"
          class="btn btn-ghost btn-sm"
          data-testid="undo-auto-split"
          :disabled="replicateStore.isDetectingShots"
          title="恢复拆分前的分镜和素材映射"
          @click="replicateStore.undoAutoSplit()"
        >
          <Undo2 :size="14" />
          <span>撤销拆分</span>
        </button>
        <button class="btn btn-secondary btn-sm" :disabled="replicateStore.isDetectingShots" @click="replicateStore.addShot()">
          <Plus :size="14" />
          <span>添加分镜切片</span>
        </button>
        <button
          class="btn btn-ghost btn-sm"
          data-testid="recommend-unmapped-sources"
          :disabled="!sourceAssets.length || replicateStore.isDetectingShots"
          title="按时长、画幅和分辨率为未映射镜头排序推荐"
          @click="recommendUnmapped"
        >
          <Sparkles :size="14" />
          <span>推荐素材</span>
        </button>
      </div>
    </div>

    <p v-if="!sourceAssets.length" class="detect-note" data-testid="replicate-source-empty" role="status">
      先点「导入源素材」添加自己的视频，或在各分镜点「生成本镜素材」。
    </p>

    <div class="bulk-row">
      <span v-if="replicateStore.shotDetectNote" class="detect-note" data-testid="shot-detect-note">
        {{ replicateStore.shotDetectNote }}
      </span>
        <span v-else class="detect-note muted">选好参考视频后会自动检测切点；素材推荐按时长和画幅排序</span>
      <label class="bulk-label">
        <span>所有分镜都用</span>
        <select
          v-model="bulkAssetId"
          class="input-field select-xs"
          data-testid="bulk-source-asset"
          :disabled="!sourceAssets.length || replicateStore.isDetectingShots"
          @change="applyBulk"
        >
          <option value="">-- 选择素材 --</option>
          <option
            v-for="asset in sourceAssets"
            :key="asset.id || asset.asset_id"
            :value="asset.id || asset.asset_id"
          >
            {{ asset.name }} ({{ (asset.duration || asset.duration_seconds || 0).toFixed(1) }}s)
          </option>
        </select>
      </label>
    </div>

    <!-- 分镜条目列表：拆分进行中整体禁用，避免改动被拆分结果覆盖 -->
    <fieldset class="shots-fieldset" :disabled="replicateStore.isDetectingShots" data-testid="shots-fieldset">
    <div class="shots-list">
      <div
        v-for="(shot, index) in replicateStore.shots"
        :key="shot.shot_id"
        class="shot-row"
        :class="{ 'has-row-error': getErrorsForShot(shot.shot_id).length > 0 }"
      >
        <div class="shot-index">
          <span class="num">#{{ index + 1 }}</span>
          <span class="id-tag">{{ shot.shot_id }}</span>
          <span v-if="replicateStore.shotSources[shot.shot_id] === 'duration_split'" class="source-tag estimated">时长拆分</span>
          <span v-else-if="replicateStore.shotSources[shot.shot_id] === 'fixed_interval'" class="source-tag estimated">间隔估算</span>
          <span v-else-if="replicateStore.shotSources[shot.shot_id] === 'detected'" class="source-tag">检测切点</span>
          <span v-else-if="replicateStore.shotSources[shot.shot_id] === 'start'" class="source-tag">起始画面</span>
        </div>

        <!-- 参考片段起止时间 -->
        <div class="shot-section ref-section">
          <label class="section-label">参考视频区间 (秒)</label>
          <div class="range-inputs">
            <input
              v-model.number="shot.reference_start_seconds"
              type="number"
              step="0.1"
              min="0"
              class="input-field input-xs"
              placeholder="开始"
            />
            <span class="divider">~</span>
            <input
              v-model.number="shot.reference_end_seconds"
              type="number"
              step="0.1"
              min="0"
              class="input-field input-xs"
              placeholder="结束"
            />
            <span class="dur-chip">
              {{ (shot.reference_end_seconds - shot.reference_start_seconds).toFixed(1) }}s
            </span>
          </div>
        </div>

        <!-- 映射源素材 -->
        <div class="shot-section source-section">
          <label class="section-label">映射替换源素材</label>
          <select
            v-model="shot.source_asset_id"
            class="input-field select-xs"
            :class="{ 'is-invalid': !shot.source_asset_id }"
          >
            <option value="" disabled>-- 选择素材 --</option>
            <option
              v-for="asset in replicateStore.candidateAssetsForShot(shot)"
              :key="asset.id || asset.asset_id"
              :value="asset.id || asset.asset_id"
            >
              {{ asset.name }} ({{ (asset.duration || asset.duration_seconds || 0).toFixed(1) }}s)
            </option>
          </select>
          <button class="btn btn-ghost btn-sm" type="button"
            :disabled="videoGeneration.busy" :data-testid="`generate-shot-${shot.shot_id}`"
            @click="videoGeneration.prepareShot(shot, props.embedded ? 'agent-chat' : undefined)">
            <Video :size="13" />
            <span>生成本镜素材</span>
          </button>
        </div>

        <!-- 源素材取用区间 -->
        <div class="shot-section src-range-section">
          <label class="section-label">源片段裁切区间 (秒)</label>
          <div class="range-inputs">
            <input
              v-model.number="shot.source_start_seconds"
              type="number"
              step="0.1"
              min="0"
              class="input-field input-xs"
              placeholder="开始"
            />
            <span class="divider">~</span>
            <input
              v-model.number="shot.source_end_seconds"
              type="number"
              step="0.1"
              min="0"
              class="input-field input-xs"
              placeholder="结束"
            />
            <span class="dur-chip">
              {{ (shot.source_end_seconds - shot.source_start_seconds).toFixed(1) }}s
            </span>
          </div>
        </div>

        <!-- 移除分镜按钮 -->
        <button
          class="btn-icon remove-btn"
          title="删除该分镜"
          :disabled="replicateStore.shots.length <= 1"
          @click="replicateStore.removeShot(shot.shot_id)"
        >
          <Trash2 :size="14" />
        </button>

        <!-- 错误提示 -->
        <div v-if="getErrorsForShot(shot.shot_id).length > 0" class="row-errors">
          <div
            v-for="(err, eIdx) in getErrorsForShot(shot.shot_id)"
            :key="eIdx"
            class="error-item"
          >
            <AlertCircle :size="12" />
            <span>{{ err.message }}</span>
          </div>
        </div>
      </div>
    </div>
    </fieldset>

    <!-- 底部配置与提交 -->
    <div class="editor-footer">
      <div class="dir-group">
        <label class="dir-label">输出保存目录：</label>
        <input
          v-model="replicateStore.outputDir"
          type="text"
          class="input-field input-sm dir-input"
        />
        <button class="btn btn-secondary btn-sm" @click="replicateStore.pickOutputDir()">
          <Folder :size="14" />
          <span>浏览</span>
        </button>
      </div>

      <button
        class="btn btn-primary submit-btn"
        :disabled="replicateStore.isSubmitting || replicateStore.isDetectingShots || !replicateStore.isCapabilityAvailable"
        @click="replicateStore.submitTask(props.embedded ? 'agent-chat' : undefined)"
      >
        <Loader2 v-if="replicateStore.isSubmitting" class="spin-icon" :size="16" />
        <Sparkles v-else :size="16" />
        <span>{{ replicateStore.isSubmitting ? '正在构建工程...' : '提交逐镜复刻渲染' }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.editor-container {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  overflow: hidden;
}

.editor-header {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border-subtle);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.header-icon {
  color: var(--primary);
}

.header-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-hero);
}

.shots-fieldset {
  border: 0;
  margin: 0;
  padding: 0;
  min-width: 0;
}

.shots-fieldset:disabled {
  opacity: 0.6;
}

.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.bulk-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.detect-note {
  font-size: 12px;
  color: var(--text-sub);
}

.detect-note.muted {
  color: var(--text-muted);
}

.bulk-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-sub);
}

.shot-count {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: var(--surface-alt);
  color: var(--text-muted);
}

.btn-sm {
  height: 30px;
  padding: 0 10px;
  font-size: 12px;
}

.shots-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 400px;
  overflow-y: auto;
  padding-right: 4px;
}

.shot-row {
  display: grid;
  grid-template-columns: 70px 1.2fr 1.5fr 1.2fr 36px;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  position: relative;
  transition: all 0.15s ease;
}

.shot-row:hover {
  border-color: var(--border-light);
}

.shot-row.has-row-error {
  border-color: var(--danger-border);
  background: var(--danger-light);
}

.shot-index {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.num {
  font-size: 13px;
  font-weight: 700;
  color: var(--primary);
}

.id-tag {
  font-size: 10px;
  color: var(--text-muted);
}

.shot-section {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 3px;
}

.section-label {
  font-size: 11px;
  color: var(--text-muted);
}

.range-inputs {
  display: flex;
  align-items: center;
  gap: 4px;
}

.input-xs {
  height: 28px;
  padding: 0 6px;
  font-size: 12px;
  width: 60px;
}

.select-xs {
  height: 28px;
  font-size: 12px;
  padding: 0 8px;
}

.select-xs.is-invalid {
  border-color: var(--danger);
}

.divider {
  color: var(--text-muted);
  font-size: 12px;
}

.dur-chip {
  font-size: 10px;
  padding: 2px 4px;
  border-radius: 4px;
  background: var(--surface-card);
  color: var(--text-sub);
  border: 1px solid var(--border-subtle);
}

.btn-icon {
  width: 28px;
  height: 28px;
  border-radius: 6px;
  border: none;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}

.btn-icon:hover:not(:disabled) {
  background: var(--danger-light);
  color: var(--danger);
}

.btn-icon:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}

.row-errors {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 4px;
  border-top: 1px dashed var(--danger-border);
}

.error-item {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: var(--danger-text);
}

.editor-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 10px;
  border-top: 1px solid var(--border-subtle);
}

.dir-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  max-width: 500px;
}

.dir-label {
  font-size: 12px;
  color: var(--text-sub);
  white-space: nowrap;
}

.dir-input {
  flex: 1;
  height: 32px;
}

.submit-btn {
  height: 36px;
  padding: 0 18px;
  font-size: 13px;
}

.spin-icon {
  animation: spin 1s linear infinite;
}

@media (max-width: 1000px) {
  .shot-row { grid-template-columns: 55px minmax(0, 1fr) 36px; }
  .shot-index { grid-row: 1 / 4; }
  .ref-section, .source-section, .src-range-section { grid-column: 2; }
  .remove-btn { grid-column: 3; grid-row: 1; }
  .editor-footer { flex-wrap: wrap; gap: 10px; }
  .dir-group { min-width: 0; flex-wrap: wrap; }
  .range-inputs { flex-wrap: wrap; }
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
