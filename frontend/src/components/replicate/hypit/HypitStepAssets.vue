<script setup lang="ts">
/** 第 3 步：放素材。至少 1 个（契约 §2.1：asset_ids 至少 1 个）。 */
import { computed, ref } from 'vue';
import { Check, Package, Upload, FolderPlus, Info } from 'lucide-vue-next';
import { useAssetStore } from '@/stores/asset-store';
import { useAssetImport } from '@/composables/useAssetImport';
import type { HypitWizardApi } from './useHypitWizard';

const props = defineProps<{ wizard: HypitWizardApi }>();
const assetStore = useAssetStore();

const { importVideos, importFolder, isScanning } = useAssetImport({
  onImported: (ids) => {
    // 新导入的素材直接勾上，省一次点击
    for (const id of ids) {
      if (id && !props.wizard.isAssetPicked(id)) props.wizard.toggleAsset(id);
    }
  },
});
const importing = ref(false);

async function doImport() {
  if (importing.value) return;
  importing.value = true;
  try {
    await importVideos();
  } finally {
    importing.value = false;
  }
}

const list = computed(() => assetStore.assets || []);
const pickedCount = computed(() => props.wizard.assetIds.value.length);
</script>

<template>
  <section class="hypit-step" data-testid="hypit-step-assets">
    <div class="step-lead">
      <Package :size="16" class="lead-icon" />
      <p>挑出要放进这条片子的素材，点一下勾选。已经勾了 <b>{{ pickedCount }}</b> 个。</p>
    </div>

    <div class="toolbar">
      <button class="btn btn-secondary" type="button" data-testid="hypit-assets-import" :disabled="importing" @click="doImport">
        <Upload :size="13" />
        <span>{{ importing ? '导入中...' : '导入视频' }}</span>
      </button>
      <button class="btn btn-secondary" type="button" data-testid="hypit-assets-folder" :disabled="isScanning" @click="importFolder">
        <FolderPlus :size="13" />
        <span>{{ isScanning ? '扫描中...' : '选择文件夹' }}</span>
      </button>
      <span class="toolbar-hint">
        <Info :size="12" />
        <span>素材库是共用的，这里勾选不会影响别的项目</span>
      </span>
    </div>

    <div v-if="list.length === 0" class="empty-box" data-testid="hypit-assets-empty">
      <Package :size="30" class="empty-icon" />
      <div class="empty-title">素材库还是空的</div>
      <div class="empty-desc">点上面的「导入视频」或「选择文件夹」，把要用的素材加进来。</div>
    </div>

    <div v-else class="asset-grid">
      <button
        v-for="a in list"
        :key="a.id || a.asset_id"
        type="button"
        class="asset-card"
        :class="{ active: wizard.isAssetPicked(a.id || a.asset_id) }"
        :data-testid="`hypit-asset-${a.id || a.asset_id}`"
        @click="wizard.toggleAsset(a.id || a.asset_id)"
      >
        <span class="asset-thumb">
          <img v-if="a.thumbnail_url" :src="a.thumbnail_url" :alt="a.name" />
          <Package v-else :size="18" />
        </span>
        <span class="asset-info">
          <span class="asset-name">{{ a.name }}</span>
          <span class="asset-meta">{{ (a.duration_seconds || a.duration || 0).toFixed(1) }}s · {{ a.width }}×{{ a.height }}</span>
        </span>
        <Check v-if="wizard.isAssetPicked(a.id || a.asset_id)" :size="15" class="asset-check" />
      </button>
    </div>
  </section>
</template>

<style scoped>
.hypit-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.step-lead {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-body);
}

.step-lead p {
  margin: 0;
}

.lead-icon {
  flex-shrink: 0;
  margin-top: 3px;
  color: var(--primary);
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.toolbar-hint {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
  font-size: 11px;
  color: var(--text-muted);
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-muted);
  color: var(--text-title);
  cursor: pointer;
}

.btn:disabled {
  opacity: 0.6;
  cursor: default;
}

.empty-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 28px 16px;
  border: 1px dashed var(--border);
  border-radius: var(--radius-md);
  text-align: center;
  color: var(--text-muted);
}

.empty-icon {
  opacity: 0.45;
}

.empty-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-sub);
}

.empty-desc {
  font-size: 11.5px;
  max-width: 280px;
  line-height: 1.5;
}

.asset-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 8px;
  max-height: 320px;
  overflow-y: auto;
  padding-right: 2px;
}

.asset-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px;
  text-align: left;
  font-family: inherit;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-card);
  cursor: pointer;
}

.asset-card.active {
  border-color: var(--brand);
  box-shadow: 0 0 0 1px var(--brand) inset;
  background: var(--brand-soft);
}

.asset-thumb {
  width: 44px;
  height: 30px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
  background: var(--surface-muted);
  color: var(--text-muted);
  overflow: hidden;
}

.asset-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.asset-info {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  flex: 1;
}

.asset-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-hero);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.asset-meta {
  font-size: 10.5px;
  color: var(--text-muted);
  font-family: monospace;
}

.asset-check {
  color: var(--brand);
  flex-shrink: 0;
}
</style>
