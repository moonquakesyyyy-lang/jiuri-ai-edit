<script setup lang="ts">
/** 第 1 步：导入参考片。可空 —— 不选也能出片，只是节奏完全靠模板。 */
import { computed, ref } from 'vue';
import { Film, Upload, ExternalLink, Info } from 'lucide-vue-next';
import { useAssetStore } from '@/stores/asset-store';
import { useAssetImport } from '@/composables/useAssetImport';
import { desktopBridge } from '@/services/desktop-bridge';
import { useAppStore } from '@/stores/app-state';
import { useReplicateStore } from '@/stores/replicate-store';
import type { HypitWizardApi } from './useHypitWizard';

const props = defineProps<{ wizard: HypitWizardApi }>();
const assetStore = useAssetStore();
const appStore = useAppStore();
const replicate = useReplicateStore();

const { importVideos } = useAssetImport({
  onImported: (ids) => {
    if (ids[0]) props.wizard.selectReference(ids[0]);
  },
});
const importing = ref(false);

async function importReference() {
  if (importing.value) return;
  importing.value = true;
  try {
    await importVideos();
  } finally {
    importing.value = false;
  }
}

const options = computed(() =>
  (assetStore.assets || []).map((a) => ({
    id: a.id || a.asset_id,
    label: `${a.name}（${(a.duration_seconds || a.duration || 0).toFixed(1)}s）`,
  })),
);

const picked = computed(() => props.wizard.referenceAsset.value);
const videoSrc = computed(() => {
  const a = picked.value;
  if (!a) return '';
  return a.media_url || '';
});

function openShotWorkflow() {
  const id = props.wizard.referenceAssetId.value;
  if (id) replicate.setReferenceAsset(id);
  replicate.subMode = 'quick';
  appStore.currentView = 'replicate';
}
</script>

<template>
  <section class="hypit-step" data-testid="hypit-step-reference">
    <div class="step-lead">
      <Film :size="16" class="lead-icon" />
      <p>挑一条你想参考节奏的视频。本地检测换镜时间，按你选择的素材顺序安排镜头，保留素材原声，再由 Hypit 渲染文案与画面。此模式不做画面内容的语义匹配。</p>
    </div>

    <div class="field-row">
      <label class="field-label" for="hypit-reference-select">参考视频</label>
      <select
        id="hypit-reference-select"
        class="input-field"
        data-testid="hypit-reference-select"
        :value="wizard.referenceAssetId.value || ''"
        @change="wizard.selectReference(($event.target as HTMLSelectElement).value || null)"
      >
        <option value="">不选参考片（按素材顺序与模板出片）</option>
        <option v-for="opt in options" :key="opt.id" :value="opt.id">{{ opt.label }}</option>
      </select>
      <button
        class="btn btn-secondary"
        type="button"
        data-testid="hypit-import-reference"
        :disabled="importing || assetStore.isImporting"
        @click="importReference"
      >
        <Upload :size="13" />
        <span>{{ importing ? '导入中...' : '导入参考视频' }}</span>
      </button>
    </div>

    <div v-if="picked" class="picked-card">
      <div class="picked-head">
        <span class="picked-name">{{ picked.name }}</span>
        <span class="picked-meta">
          {{ picked.width }}×{{ picked.height }} · {{ (picked.duration_seconds || picked.duration || 0).toFixed(1) }}s
        </span>
        <button
          class="link-btn"
          type="button"
          title="用系统播放器打开"
          @click="desktopBridge.openPath(picked.path)"
        >
          <ExternalLink :size="12" />
          <span>原生播放</span>
        </button>
      </div>
      <video v-if="videoSrc" class="picked-video" :src="videoSrc" controls preload="metadata"></video>
      <p v-else class="picked-hint">这个素材还没有可播放的预览通道，不影响出片。</p>
    </div>

    <p class="tip-line">
      <Info :size="12" />
      <span>没有参考片时按素材顺序安排。检测不到明显换镜时，会使用等间隔切分并在任务报告注明。请选择能够覆盖参考镜头时长的素材。</span>
    </p>
    <button v-if="picked" class="btn btn-secondary" type="button"
      data-testid="hypit-open-shot-workflow" @click="openShotWorkflow">
      拆解参考片并逐镜生成素材
    </button>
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

.field-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.field-label {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.input-field {
  flex: 1;
  min-width: 220px;
  height: 32px;
  padding: 0 10px;
  font-family: inherit;
  font-size: 12.5px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-card);
  color: var(--text-title);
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

.btn-secondary {
  background: var(--surface-muted);
  color: var(--text-title);
}

.btn:disabled {
  opacity: 0.6;
  cursor: default;
}

.picked-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
}

.picked-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}

.picked-name {
  font-weight: 600;
  color: var(--text-hero);
}

.picked-meta {
  color: var(--text-muted);
  font-family: monospace;
  font-size: 11px;
}

.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
  padding: 2px 6px;
  font-size: 11px;
  border: none;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
}

.picked-video {
  width: 100%;
  max-height: 260px;
  border-radius: var(--radius-sm);
  background: var(--surface-alt);
}

.picked-hint,
.tip-line {
  margin: 0;
  font-size: 11.5px;
  color: var(--text-muted);
}

.tip-line {
  display: flex;
  align-items: center;
  gap: 5px;
}
</style>
