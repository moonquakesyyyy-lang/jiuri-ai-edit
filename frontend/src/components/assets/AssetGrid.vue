<script setup lang="ts">
import { ref } from 'vue';
import { useAssetStore } from '@/stores/asset-store';
import type { VideoAsset } from '@/types/api';
import AssetCard from './AssetCard.vue';
import {
  UploadCloud,
  Plus,
  Trash2,
  CheckSquare,
  Square,
  AlertTriangle,
  FolderOpen,
} from 'lucide-vue-next';

const emit = defineEmits<{
  (e: 'preview', asset: VideoAsset): void;
}>();

const assetStore = useAssetStore();
const isDragOver = ref(false);

function handleDragOver(e: DragEvent) {
  e.preventDefault();
  isDragOver.value = true;
}

function handleDragLeave(e: DragEvent) {
  e.preventDefault();
  isDragOver.value = false;
}

async function handleDrop(e: DragEvent) {
  e.preventDefault();
  isDragOver.value = false;
  if (e.dataTransfer && e.dataTransfer.files.length > 0) {
    const files = Array.from(e.dataTransfer.files);
    await assetStore.handleDroppedFiles(files);
  }
}
</script>

<template>
  <div class="asset-grid-container">
    <!-- 顶部操作栏 -->
    <div class="action-header">
      <div class="left-stats">
        <h2 class="view-title">本地素材库</h2>
        <span class="count-badge">共 {{ assetStore.assets.length }} 个素材</span>
        <span v-if="assetStore.selectedIds.size > 0" class="selected-badge">
          已选 {{ assetStore.selectedIds.size }} 项
        </span>
      </div>

      <div class="right-buttons">
        <button
          v-if="assetStore.assets.length > 0"
          class="btn btn-ghost btn-sm"
          @click="assetStore.selectAll()"
        >
          <CheckSquare v-if="assetStore.selectedIds.size === assetStore.assets.length" :size="15" />
          <Square v-else :size="15" />
          <span>{{ assetStore.selectedIds.size === assetStore.assets.length ? '取消全选' : '全选' }}</span>
        </button>

        <button
          v-if="assetStore.selectedIds.size > 0"
          class="btn btn-danger btn-sm"
          @click="assetStore.removeSelected()"
        >
          <Trash2 :size="15" />
          <span>批量移除 ({{ assetStore.selectedIds.size }})</span>
        </button>

        <button
          class="btn btn-primary"
          :disabled="assetStore.isImporting"
          @click="assetStore.pickAndImport()"
        >
          <Plus :size="16" />
          <span>{{ assetStore.isImporting ? '正在解析导入...' : '导入视频素材' }}</span>
        </button>
      </div>
    </div>

    <!-- 逐项坏素材错误提示横幅 (若有) -->
    <div v-if="assetStore.lastImportErrors.length > 0" class="error-banner">
      <div class="error-banner-header">
        <AlertTriangle :size="16" class="warn-icon" />
        <span class="error-title">部分素材解析失败，其余素材已正常导入：</span>
      </div>
      <ul class="error-list">
        <li v-for="(err, idx) in assetStore.lastImportErrors" :key="idx">
          <strong>{{ err.path.split(/[\\/]/).pop() }}</strong>: {{ err.message }} (错误码: {{ err.code }})
        </li>
      </ul>
    </div>

    <!-- 拖拽放置区域与网格 -->
    <div
      class="dropzone-area"
      :class="{ 'is-dragging': isDragOver }"
      @dragover="handleDragOver"
      @dragleave="handleDragLeave"
      @drop="handleDrop"
    >
      <!-- 空状态 -->
      <div v-if="assetStore.assets.length === 0" class="empty-state">
        <div class="empty-icon-wrap">
          <UploadCloud :size="48" class="upload-icon" />
        </div>
        <h3 class="empty-title">素材库暂无视频</h3>
        <p class="empty-subtitle">支持将本地 MP4、MOV、MKV 视频直接拖拽到此处，或点击按钮选取</p>
        <button class="btn btn-primary" @click="assetStore.pickAndImport()">
          <FolderOpen :size="16" />
          <span>选择本地视频文件</span>
        </button>
      </div>

      <!-- 素材网格 -->
      <div v-else class="cards-grid">
        <AssetCard
          v-for="asset in assetStore.assets"
          :key="asset.id"
          :asset="asset"
          :selected="assetStore.selectedIds.has(asset.id)"
          @toggle-select="assetStore.toggleSelect"
          @remove="assetStore.removeAsset"
          @preview="(a) => emit('preview', a)"
        />
      </div>

      <!-- 拖拽浮层提示 -->
      <div v-if="isDragOver" class="drag-overlay">
        <UploadCloud :size="48" class="bounce-icon" />
        <span>释放鼠标以导入视频素材</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.asset-grid-container {
  display: flex;
  flex-direction: column;
  gap: 16px;
  height: 100%;
}

.action-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.left-stats {
  display: flex;
  align-items: center;
  gap: 10px;
}

.view-title {
  font-size: 18px;
  font-weight: 600;
  color: var(--text-hero);
}

.count-badge {
  font-size: 12px;
  color: var(--text-muted);
}

.selected-badge {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: var(--radius-pill);
  background: var(--primary-light);
  color: var(--primary-text);
  font-weight: 600;
}

.right-buttons {
  display: flex;
  align-items: center;
  gap: 10px;
}

.btn-sm {
  height: 32px;
  padding: 0 12px;
  font-size: 12px;
}

.error-banner {
  padding: 10px 14px;
  border-radius: var(--radius-md);
  background: var(--warning-light);
  border: 1px solid var(--warning-border);
  font-size: 12px;
  color: var(--warning-text);
}

.error-banner-header {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  margin-bottom: 4px;
}

.warn-icon {
  flex-shrink: 0;
}

.error-list {
  padding-left: 24px;
  line-height: 1.5;
}

.dropzone-area {
  position: relative;
  flex: 1;
  overflow-y: auto;
  border-radius: var(--radius-lg);
  border: 2px dashed transparent;
  transition: border-color var(--dur-fast) var(--ease-ui), background-color var(--dur-fast) var(--ease-ui);
  min-height: 300px;
}

.dropzone-area.is-dragging {
  border-color: var(--primary);
  background: var(--hover-bg);
}

.empty-state {
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
  text-align: center;
  padding: 40px;
}

.empty-icon-wrap {
  width: 80px;
  height: 80px;
  border-radius: 50%;
  background: var(--surface-alt);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--primary);
}

.empty-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-title);
}

.empty-subtitle {
  font-size: 13px;
  color: var(--text-muted);
  max-width: 380px;
}

.cards-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 16px;
  padding: 4px;
}

.drag-overlay {
  position: absolute;
  inset: 0;
  background: rgba(255, 255, 255, 0.88);
  border-radius: var(--radius-lg);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--primary);
  font-size: 15px;
  font-weight: 600;
  pointer-events: none;
  z-index: 10;
}

.bounce-icon {
  animation: bounce 0.6s infinite alternate;
}

@keyframes bounce {
  0% { transform: translateY(0); }
  100% { transform: translateY(-8px); }
}
</style>
