<script setup lang="ts">
import { ref } from 'vue';
import type { VideoAsset } from '@/types/api';
import AssetGrid from '@/components/assets/AssetGrid.vue';
import VideoPreviewModal from '@/components/common/VideoPreviewModal.vue';

const activePreviewAsset = ref<VideoAsset | null>(null);
const isPreviewOpen = ref(false);

function handleOpenPreview(asset: VideoAsset) {
  activePreviewAsset.value = asset;
  isPreviewOpen.value = true;
}

function handleClosePreview() {
  isPreviewOpen.value = false;
  activePreviewAsset.value = null;
}
</script>

<template>
  <div class="view-container">
    <AssetGrid @preview="handleOpenPreview" />

    <VideoPreviewModal
      :is-open="isPreviewOpen"
      :asset="activePreviewAsset"
      @close="handleClosePreview"
    />
  </div>
</template>

<style scoped>
.view-container {
  height: 100%;
  display: flex;
  flex-direction: column;
}
</style>
