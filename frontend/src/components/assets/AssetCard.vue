<script setup lang="ts">
import { ref, computed, watch, onBeforeUnmount } from 'vue';
import type { VideoAsset } from '@/types/api';
import { apiClient } from '@/services/api-client';
import { Play, Check, X, Film } from 'lucide-vue-next';

const props = defineProps<{
  asset: VideoAsset;
  selected: boolean;
}>();

const emit = defineEmits<{
  (e: 'toggle-select', id: string): void;
  (e: 'remove', id: string): void;
  (e: 'preview', asset: VideoAsset): void;
}>();

const displayThumbUrl = ref<string>(props.asset.thumbnail_url || '');
const hasImageError = ref(false);
const imageLoaded = ref(false);

watch(
  () => props.asset.thumbnail_url,
  (newUrl) => {
    displayThumbUrl.value = newUrl || '';
    hasImageError.value = false;
    imageLoaded.value = false;
  },
  { immediate: true }
);

async function handleImageError() {
  if (hasImageError.value) return;
  // 若直接加载失败，触发带 Bearer 请求头的认证 fetch 转换为 Blob URL 兜底
  if (props.asset.thumbnail_url && !displayThumbUrl.value.startsWith('blob:')) {
    try {
      const blobUrl = await apiClient.getAuthenticatedBlobUrl(props.asset.thumbnail_url);
      if (blobUrl && blobUrl !== displayThumbUrl.value) {
        displayThumbUrl.value = blobUrl;
        return;
      }
    } catch (err) {
      console.warn('[AssetCard] 认证拉取缩略图兜底失败:', err);
    }
  }
  hasImageError.value = true;
}

function handleImageLoad(e: Event) {
  const img = e.target as HTMLImageElement;
  if (img && img.naturalWidth > 0) {
    imageLoaded.value = true;
    hasImageError.value = false;
  }
}

onBeforeUnmount(() => {
  if (displayThumbUrl.value.startsWith('blob:')) {
    apiClient.revokeBlobUrl(props.asset.thumbnail_url || '');
  }
});

const durationFormatted = computed(() => {
  const total = Math.round(props.asset.duration_seconds || props.asset.duration || 0);
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
});

const sizeFormatted = computed(() => {
  const bytes = props.asset.size_bytes || 0;
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
});
</script>

<template>
  <div
    class="asset-card glass-card"
    :class="{ 'is-selected': selected }"
    @click="emit('toggle-select', asset.id || asset.asset_id)"
  >
    <!-- 缩略图容器 -->
    <div class="thumb-container">
      <div v-if="displayThumbUrl && !hasImageError" class="thumb-image-wrap">
        <img
          :src="displayThumbUrl"
          :alt="asset.name"
          class="thumb-img"
          loading="lazy"
          decoding="async"
          @load="handleImageLoad"
          @error="handleImageError"
        />
      </div>
      <div v-else class="thumb-placeholder">
        <Film :size="28" class="film-icon" />
      </div>

      <!-- 悬浮播放预览按钮 -->
      <button
        class="play-overlay-btn"
        title="预览播放"
        @click.stop="emit('preview', asset)"
      >
        <Play :size="16" fill="currentColor" />
      </button>

      <!-- 右上角移除按钮 (×) -->
      <button
        class="card-remove-btn"
        title="移除素材引用"
        @click.stop="emit('remove', asset.id || asset.asset_id)"
      >
        <X :size="12" />
      </button>

      <!-- 左上角勾选框 -->
      <div class="check-box" :class="{ checked: selected }">
        <Check v-if="selected" :size="11" stroke-width="3" />
      </div>

      <!-- 底部时长标签 -->
      <div class="duration-badge">{{ durationFormatted }}</div>
    </div>

    <!-- 详细元数据信息 -->
    <div class="info-section">
      <div class="asset-name" :title="asset.name">{{ asset.name }}</div>
      <div class="meta-row">
        <span>{{ asset.width }}×{{ asset.height }}</span>
        <span>•</span>
        <span>{{ asset.fps }}fps</span>
        <span>•</span>
        <span>{{ sizeFormatted }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.asset-card {
  position: relative;
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-card);
  overflow: hidden;
  cursor: pointer;
  background: var(--surface-card);
  border: 1px solid var(--border);
  transition: border-color var(--dur-fast) var(--ease-ui), box-shadow var(--dur-fast) var(--ease-ui);
}

.asset-card:nth-child(n + 13) {
  content-visibility: auto;
  contain-intrinsic-size: auto none auto 190px;
}

.asset-card:hover {
  box-shadow: var(--shadow-md);
  border-color: var(--border-light);
}

.asset-card.is-selected {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-glow);
}

.thumb-container {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: var(--surface-alt);
  overflow: hidden;
}

.thumb-image-wrap, .thumb-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.thumb-placeholder {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--surface-alt);
}

.film-icon {
  color: #4a5568;
}

.play-overlay-btn {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%) scale(0.85);
  width: 36px;
  height: 36px;
  border-radius: 50%;
  border: none;
  background: rgba(17, 24, 39, 0.85);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  opacity: 0;
  cursor: pointer;
  transition: opacity var(--dur-fast) var(--ease-ui), transform var(--dur-fast) var(--ease-ui);
}

.asset-card:hover .play-overlay-btn {
  opacity: 1;
  transform: translate(-50%, -50%) scale(1);
}

.card-remove-btn {
  position: absolute;
  top: 6px;
  right: 6px;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  border: none;
  background: rgba(0, 0, 0, 0.65);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  opacity: 0;
  cursor: pointer;
  transition: opacity var(--dur-fast) var(--ease-ui), background-color var(--dur-fast) var(--ease-ui), transform var(--dur-fast) var(--ease-ui);
  z-index: 2;
}

.asset-card:hover .card-remove-btn {
  opacity: 1;
}

.card-remove-btn:hover {
  background: var(--danger);
  transform: scale(1.1);
}

.check-box {
  position: absolute;
  top: 6px;
  left: 6px;
  width: 18px;
  height: 18px;
  border-radius: 4px;
  border: 1.5px solid rgba(255, 255, 255, 0.7);
  background: rgba(0, 0, 0, 0.35);
  display: flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui);
  z-index: 2;
}

.check-box.checked {
  background: var(--primary);
  border-color: var(--primary);
}

.duration-badge {
  position: absolute;
  bottom: 6px;
  right: 6px;
  background: rgba(0, 0, 0, 0.75);
  color: #ffffff;
  font-size: 10px;
  font-weight: 500;
  padding: 1px 5px;
  border-radius: 4px;
  letter-spacing: 0.5px;
}

.info-section {
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.asset-name {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-hero);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.meta-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-muted);
}
</style>
