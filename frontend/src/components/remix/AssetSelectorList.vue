<script setup lang="ts">
import { computed } from 'vue';
import { useRemixStore } from '@/stores/remix-store';
import { useAssetStore } from '@/stores/asset-store';
import { useAssetImport } from '@/composables/useAssetImport';
import type { VideoAsset } from '@/types/api';
import {
  Film,
  ArrowUp,
  ArrowDown,
  X,
  PlusCircle,
  Clock,
  Layers,
  Upload,
  FolderOpen,
  UploadCloud,
  Sparkles,
  ArrowDownWideNarrow,
} from 'lucide-vue-next';

const remixStore = useRemixStore();
const assetStore = useAssetStore();

// 新导入的素材直接进混剪序列：导入 → 提交，少一步「再去勾选」
const { isDragOver, isScanning, importVideos, importFolder, onDragOver, onDragLeave, onDrop } =
  useAssetImport({ onImported: (ids) => remixStore.addAssets(ids) });

const isBusy = computed(() => assetStore.isImporting || isScanning.value);

const orderedAssets = computed(() => {
  return remixStore.orderedAssetIds
    .map((id) => assetStore.getAssetById(id))
    .filter((a): a is VideoAsset => Boolean(a));
});

const totalSourceDuration = computed(() => {
  return orderedAssets.value.reduce((acc, cur) => acc + (cur.duration_seconds || 0), 0);
});
const qualitySorted = computed(() => {
  return [...orderedAssets.value].sort((a, b) => {
    const qa = assetStore.qualityByAsset[a.id];
    const qb = assetStore.qualityByAsset[b.id];
    const score = (q: typeof qa) => q
      ? (q.blur_score === null ? -1000 : -q.blur_score) - q.black_frame_ratio * 100 - q.warnings.length * 5
      : Number.NEGATIVE_INFINITY;
    return score(qb) - score(qa);
  });
});

async function assessSelectedQuality() {
  await assetStore.assessQuality(orderedAssets.value.map((asset) => asset.id));
}

function addAllFromLibrary() {
  const validIds = assetStore.assets
    .map((a) => a.id || a.asset_id)
    .filter((id): id is string => Boolean(id && typeof id === 'string' && id.trim().length > 0));
  remixStore.addAssets(validIds);
}
</script>

<template>
  <div
    class="selector-card glass-card"
    :class="{ 'is-dragging': isDragOver }"
    data-testid="asset-dropzone"
    @dragover="onDragOver"
    @dragleave="onDragLeave"
    @drop="onDrop"
  >
    <div v-if="isDragOver" class="drag-overlay">
      <UploadCloud :size="28" />
      <span>松开鼠标即可导入</span>
    </div>
    <div class="selector-header">
      <div class="header-info">
        <div class="title-row">
          <Layers :size="16" class="title-icon" />
          <h3 class="selector-title">混剪素材序列</h3>
          <span class="count-tag">{{ orderedAssets.length }} 个片段</span>
        </div>
        <div class="duration-stat">
          <Clock :size="13" />
          <span>可用原素材总长: {{ totalSourceDuration.toFixed(1) }}s</span>
        </div>
      </div>

      <div class="header-actions">
        <button
          class="btn btn-ghost btn-xs"
          data-testid="header-import-videos"
          :disabled="isBusy"
          @click="importVideos"
        >
          <Upload :size="13" />
          <span>导入视频</span>
        </button>
        <button
          class="btn btn-ghost btn-xs"
          data-testid="header-import-folder"
          :disabled="isBusy"
          @click="importFolder"
        >
          <FolderOpen :size="13" />
          <span>选择文件夹</span>
        </button>
        <button
          v-if="assetStore.assets.length > 0 && orderedAssets.length < assetStore.assets.length"
          class="btn btn-ghost btn-xs"
          @click="addAllFromLibrary"
        >
          <PlusCircle :size="13" />
          <span>导入库中所有素材</span>
        </button>
        <button
          v-if="orderedAssets.length > 0"
          class="btn btn-ghost btn-xs"
          @click="remixStore.clearAssets()"
        >
          <span>清空序列</span>
        </button>
        <button
          v-if="orderedAssets.length > 0"
          class="btn btn-ghost btn-xs"
          data-testid="assess-asset-quality"
          :disabled="assetStore.isAssessingQuality"
          @click="assessSelectedQuality"
        >
          <Loader2 v-if="assetStore.isAssessingQuality" :size="13" class="spin-icon" />
          <Sparkles v-else :size="13" />
          <span>{{ assetStore.isAssessingQuality
            ? `评估 ${assetStore.qualityAssessmentProgress?.completed || 0}/${assetStore.qualityAssessmentProgress?.total || orderedAssets.length}`
            : '评估画质' }}</span>
        </button>
        <button
          v-if="orderedAssets.length > 1"
          class="btn btn-ghost btn-xs"
          data-testid="sort-by-quality"
          title="将混剪序列按本地画质评估结果重新排序"
          @click="remixStore.orderedAssetIds = qualitySorted.map((asset) => asset.id)"
        >
          <ArrowDownWideNarrow :size="13" />
          <span>按画质排序</span>
        </button>
      </div>
    </div>

    <!-- 列表展示 -->
    <div v-if="orderedAssets.length === 0" class="empty-list">
      <Film :size="32" class="empty-icon" />
      <div class="empty-text">点「导入视频」或把视频拖到这里</div>
      <div class="empty-sub">
        支持 MP4、MOV、MKV 等格式；也可以「选择文件夹」一次导入整个文件夹里的视频
      </div>
      <div v-if="isBusy" class="empty-sub busy-tip">
        {{ isScanning ? '正在扫描文件夹…' : '正在解析导入…' }}
      </div>
      <div class="empty-actions">
        <button
          class="btn btn-primary btn-sm"
          data-testid="empty-import-videos"
          :disabled="isBusy"
          @click="importVideos"
        >
          <Upload :size="14" />
          <span>导入视频</span>
        </button>
        <button
          class="btn btn-ghost btn-sm"
          data-testid="empty-import-folder"
          :disabled="isBusy"
          @click="importFolder"
        >
          <FolderOpen :size="14" />
          <span>选择文件夹</span>
        </button>
        <button
          v-if="assetStore.assets.length > 0"
          class="btn btn-ghost btn-sm"
          @click="addAllFromLibrary"
        >
          <span>一键添加全部素材库文件</span>
        </button>
      </div>
    </div>

    <div v-else class="ordered-list">
      <div
        v-for="(asset, index) in orderedAssets"
        :key="asset.id"
        class="order-item"
      >
        <div class="index-num">{{ index + 1 }}</div>
        <div class="item-thumb">
          <img
            v-if="asset.thumbnail_url"
            :src="asset.thumbnail_url"
            class="thumb-img"
            @error="(e) => ((e.target as HTMLElement).style.display = 'none')"
          />
          <Film v-else :size="14" class="film-icon" />
        </div>
        <div class="item-info">
          <div class="item-name" :title="asset.name">{{ asset.name }}</div>
          <div class="item-meta">
            <span>{{ asset.duration_seconds.toFixed(1) }}s</span>
            <span>•</span>
            <span>{{ asset.width }}×{{ asset.height }}</span>
          </div>
          <div v-if="assetStore.qualityByAsset[asset.id]" class="quality-hints">
            <span v-if="assetStore.qualityByAsset[asset.id].blur_score !== null">
              模糊度 {{ assetStore.qualityByAsset[asset.id].blur_score!.toFixed(0) }}
            </span>
            <span v-if="assetStore.qualityByAsset[asset.id].black_frame_ratio >= 0.25">黑帧较多</span>
            <span v-if="assetStore.qualityByAsset[asset.id].warnings.includes('抽样画面可能偏暗')">画面偏暗</span>
            <span v-if="assetStore.qualityByAsset[asset.id].warnings.includes('没有音轨')">无音轨</span>
            <span v-if="assetStore.qualityByAsset[asset.id].warnings.includes('部分画质指标未能完成')">评估不完整</span>
            <span v-if="assetStore.qualityByAsset[asset.id].warnings.length === 0">未发现明显质量警告</span>
          </div>
        </div>

        <!-- 顺序调整按钮组 -->
        <div class="order-controls">
          <button
            class="ctrl-btn"
            :disabled="index === 0"
            title="上移"
            @click="remixStore.moveAsset(index, index - 1)"
          >
            <ArrowUp :size="13" />
          </button>
          <button
            class="ctrl-btn"
            :disabled="index === orderedAssets.length - 1"
            title="下移"
            @click="remixStore.moveAsset(index, index + 1)"
          >
            <ArrowDown :size="13" />
          </button>
          <button
            class="ctrl-btn remove-ctrl"
            title="移除"
            @click="remixStore.removeAsset(asset.id)"
          >
            <X :size="13" />
          </button>
        </div>
      </div>
    </div>

    <!-- 底部：素材库快速勾选面板 -->
    <div v-if="assetStore.assets.length > 0" class="quick-pick-section">
      <div class="quick-title">素材库快速添加：</div>
      <div class="quick-chips">
        <button
          v-for="asset in assetStore.assets"
          :key="asset.id"
          class="pick-chip"
          :class="{ added: remixStore.orderedAssetIds.includes(asset.id) }"
          @click="
            remixStore.orderedAssetIds.includes(asset.id)
              ? remixStore.removeAsset(asset.id)
              : remixStore.addAsset(asset.id)
          "
        >
          <span class="chip-name">{{ asset.name }}</span>
          <span class="chip-dur">{{ asset.duration_seconds.toFixed(0) }}s</span>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.selector-card {
  position: relative;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.selector-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border-subtle);
}

.header-info {
  display: flex;
  align-items: center;
  gap: 12px;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.title-icon {
  color: var(--primary);
}

.selector-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-hero);
}

.count-tag {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: var(--surface-alt);
  color: var(--text-muted);
}

.duration-stat {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: var(--text-sub);
}

.header-actions {
  display: flex;
  gap: 6px;
}

.btn-xs {
  height: 26px;
  padding: 0 8px;
  font-size: 11px;
}

.empty-list {
  padding: 30px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  text-align: center;
}

.empty-icon {
  color: var(--text-muted);
  opacity: 0.5;
}

.empty-text {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-title);
}

.empty-sub {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 4px;
}

.busy-tip {
  color: var(--primary-text);
}

.empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.selector-card.is-dragging {
  outline: 2px dashed var(--primary);
  outline-offset: -2px;
}

.drag-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  background: rgba(17, 24, 39, 0.08);
  border-radius: inherit;
  color: var(--primary);
  font-size: 14px;
  font-weight: 600;
  pointer-events: none;
  z-index: 5;
}

.ordered-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 260px;
  overflow-y: auto;
  padding-right: 4px;
}

.order-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border-radius: var(--radius-md);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  transition: all 0.15s ease;
}

.order-item:hover {
  border-color: var(--border-light);
  background: var(--hover-bg);
}

.index-num {
  font-size: 12px;
  font-weight: 700;
  color: var(--primary);
  width: 18px;
  text-align: center;
}

.item-thumb {
  width: 44px;
  height: 28px;
  border-radius: 4px;
  background: var(--surface-alt);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.thumb-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.film-icon {
  color: #64748b;
}

.item-info {
  flex: 1;
  min-width: 0;
}

.item-name {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-title);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.item-meta {
  font-size: 10px;
  color: var(--text-muted);
  display: flex;
  gap: 4px;
}

.quality-hints { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 4px; color: var(--text-muted); font-size: 10px; }

.order-controls {
  display: flex;
  gap: 4px;
}

.ctrl-btn {
  width: 24px;
  height: 24px;
  border-radius: 4px;
  border: 1px solid var(--border-subtle);
  background: var(--surface-card);
  color: var(--text-sub);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: all 0.15s ease;
}

.ctrl-btn:hover:not(:disabled) {
  background: var(--hover-bg);
  color: var(--text-hero);
  border-color: var(--border-light);
}

.ctrl-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.remove-ctrl:hover {
  background: var(--danger-light);
  color: var(--danger);
  border-color: var(--danger-border);
}

.quick-pick-section {
  padding-top: 10px;
  border-top: 1px solid var(--border-subtle);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.quick-title {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
}

.quick-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 90px;
  overflow-y: auto;
}

.pick-chip {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--surface-alt);
  font-size: 11px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.pick-chip:hover {
  border-color: var(--primary-border);
  background: var(--hover-bg);
}

.pick-chip.added {
  background: var(--primary-light);
  border-color: var(--primary-border);
  color: var(--primary-text);
  font-weight: 600;
}

.chip-name {
  max-width: 140px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.chip-dur {
  opacity: 0.7;
}
</style>
