<script setup lang="ts">
import { ref, computed, watch, onBeforeUnmount, onDeactivated, onActivated } from 'vue';
import { useReplicateStore } from '@/stores/replicate-store';
import { useAssetStore } from '@/stores/asset-store';
import { useAppStore } from '@/stores/app-state';
import { useAssetImport } from '@/composables/useAssetImport';
import { desktopBridge } from '@/services/desktop-bridge';
import {
  Film,
  Play,
  Pause,
  Video,
  Layers,
  AlertTriangle,
  Upload,
} from 'lucide-vue-next';

const replicateStore = useReplicateStore();
const assetStore = useAssetStore();
const appStore = useAppStore();

// 「导入参考视频」：复用素材导入逻辑，导入成功后把新导入的第一个素材设为参考视频。
// 导入失败 / 部分失败 / 重复的中文提示由 assetStore 统一发出。
const { importVideos } = useAssetImport({
  onImported: (ids) => {
    if (ids[0]) replicateStore.setReferenceAsset(ids[0]);
  },
});
const isImportingReference = ref(false);

async function importReferenceVideo() {
  if (isImportingReference.value) return;
  isImportingReference.value = true;
  try {
    await importVideos();
  } catch (err) {
    appStore.addToast({
      type: 'error',
      title: '导入参考视频失败',
      message: (err as Error)?.message || '请稍后重试，或先在素材库导入后再从下拉框选择',
    });
  } finally {
    isImportingReference.value = false;
  }
}

const isPlaying = ref(false);
const videoRef = ref<HTMLVideoElement | null>(null);
const loadError = ref<string | null>(null);

// 优先采用后端签名且支持 Range 的流媒体通道
const activeVideoSrc = computed(() => {
  const asset = replicateStore.referenceAsset;
  if (!asset) return '';
  return asset.media_url || asset.path || '';
});

function togglePlay() {
  if (!videoRef.value) return;
  if (videoRef.value.paused) {
    videoRef.value.play().catch((err) => {
      console.warn('[Player] 视频播放失败:', err);
      loadError.value = '视频播放受限，可尝试使用系统播放器播放';
    });
    isPlaying.value = true;
  } else {
    videoRef.value.pause();
    isPlaying.value = false;
  }
}

function releaseVideo() {
  const video = videoRef.value;
  if (video) {
    video.pause();
    video.removeAttribute('src');
    video.load();
  }
  isPlaying.value = false;
  loadError.value = null;
}

watch(activeVideoSrc, releaseVideo, { flush: 'pre' });
onBeforeUnmount(releaseVideo);
onDeactivated(releaseVideo);
onActivated(() => {
  if (videoRef.value && activeVideoSrc.value) videoRef.value.src = activeVideoSrc.value;
});

function handleTimeUpdate() {
  if (videoRef.value) {
    replicateStore.referenceCurrentTime = videoRef.value.currentTime;
  }
}

function handleLoadedMetadata() {
  loadError.value = null;
  if (videoRef.value && replicateStore.referenceAsset) {
    // 自动对齐实际解析到的视频时长
    if (videoRef.value.duration && !isNaN(videoRef.value.duration)) {
      replicateStore.referenceAsset.duration_seconds = videoRef.value.duration;
      replicateStore.referenceAsset.duration = videoRef.value.duration;
    }
  }
}

function handleVideoError(e: Event) {
  const video = e.target as HTMLVideoElement;
  const err = video.error;
  let msg = '视频加载失败';
  if (err) {
    if (err.code === 4) {
      msg = '浏览器安全沙箱限制直接访问本地文件，请通过签名媒体接口播放';
    } else if (err.code === 3) {
      msg = '视频解码错误，当前格式不受内嵌播放器支持';
    }
  }
  console.warn('[Player] 视频加载异常:', msg, err);
  loadError.value = msg;
}

function handleSeek(e: Event) {
  const target = e.target as HTMLInputElement;
  const time = parseFloat(target.value);
  if (videoRef.value && !isNaN(time)) {
    videoRef.value.currentTime = time;
    replicateStore.referenceCurrentTime = time;
  }
}

function formatTime(secs: number): string {
  const m = Math.floor(secs / 60);
  const s = Math.floor(secs % 60);
  const ms = Math.floor((secs % 1) * 10);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${ms}`;
}
</script>

<template>
  <div class="player-panel glass-card" data-testid="reference-player">
    <div class="panel-header">
      <div class="header-title">
        <Video :size="16" class="title-icon" />
        <span>爆款对标参考视频</span>
      </div>

      <!-- 参考视频选择器与原生预览 -->
      <div class="asset-selector-wrap">
        <select
          :value="replicateStore.referenceAssetId || ''"
          class="input-field select-sm"
          @change="(e) => replicateStore.setReferenceAsset((e.target as HTMLSelectElement).value)"
        >
          <option value="" disabled>-- 请选择作为对标的参考视频 --</option>
          <option
            v-for="asset in assetStore.assets"
            :key="asset.id || asset.asset_id"
            :value="asset.id || asset.asset_id"
          >
            {{ asset.name }} ({{ (asset.duration || asset.duration_seconds || 0).toFixed(1) }}s)
          </option>
        </select>
        <button
          class="btn btn-secondary btn-sm"
          data-testid="import-reference-video"
          title="从本机选择视频导入，并直接作为参考视频"
          :disabled="isImportingReference || assetStore.isImporting"
          @click="importReferenceVideo"
        >
          <Upload :size="13" />
          <span>{{ isImportingReference ? '导入中...' : '导入参考视频' }}</span>
        </button>
        <button
          v-if="replicateStore.referenceAsset"
          class="btn btn-secondary btn-sm"
          title="使用系统播放器打开原视频"
          @click="desktopBridge.openPath(replicateStore.referenceAsset.path)"
        >
          <Film :size="13" />
          <span>原生播放</span>
        </button>
      </div>
    </div>

    <!-- 监视器屏幕 -->
    <div class="monitor-screen">
      <video
        v-if="replicateStore.referenceAsset && activeVideoSrc"
        ref="videoRef"
        class="monitor-video"
        :src="activeVideoSrc"
        :poster="replicateStore.referenceAsset.thumbnail_url"
        preload="none"
        @loadedmetadata="handleLoadedMetadata"
        @timeupdate="handleTimeUpdate"
        @play="isPlaying = true"
        @pause="isPlaying = false"
        @ended="isPlaying = false"
        @error="handleVideoError"
          data-testid="reference-video"
      ></video>

      <!-- 媒体加载错误提示覆盖层 -->
      <div v-if="loadError" class="video-error-overlay">
        <AlertTriangle :size="28" class="text-warning" />
        <div class="error-msg">{{ loadError }}</div>
        <button
          v-if="replicateStore.referenceAsset"
          class="btn btn-secondary btn-xs mt-2"
          @click="desktopBridge.openPath(replicateStore.referenceAsset.path)"
        >
          <span>唤起本地播放器播放</span>
        </button>
      </div>

      <div v-else-if="!replicateStore.referenceAsset" class="no-reference-tip">
        <Film :size="40" class="tip-icon" />
        <div class="tip-title">尚未选择参考视频</div>
        <div class="tip-desc">请从上方下拉框中指定一段爆款视频，或点「导入参考视频」从本机导入，作为逐镜切片对标依据</div>
      </div>

      <!-- 悬浮当前分镜提示 -->
      <div v-if="replicateStore.referenceAsset" class="active-shot-tag">
        <Layers :size="12" />
        <span>当前播放位置：{{ formatTime(replicateStore.referenceCurrentTime) }}</span>
      </div>
    </div>

    <!-- 播放控制台 -->
    <div v-if="replicateStore.referenceAsset" class="player-controls">
      <button class="play-btn" @click="togglePlay">
        <Pause v-if="isPlaying" :size="16" fill="currentColor" />
        <Play v-else :size="16" fill="currentColor" />
      </button>

      <span class="time-display">{{ formatTime(replicateStore.referenceCurrentTime) }}</span>

      <!-- 进度条 -->
      <input
        type="range"
        min="0"
        :max="replicateStore.referenceAsset.duration_seconds"
        step="0.05"
        :value="replicateStore.referenceCurrentTime"
        class="time-slider"
        @input="handleSeek"
      />

      <span class="time-display duration">
        {{ formatTime(replicateStore.referenceAsset.duration_seconds) }}
      </span>
    </div>
  </div>
</template>

<style scoped>
.player-panel {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border-radius: var(--radius-card);
}

.panel-header {
  padding: 10px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--border-subtle);
  background: var(--surface-alt);
}

.header-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-hero);
}

.title-icon {
  color: var(--primary);
}

.asset-selector-wrap {
  display: flex;
  align-items: center;
  gap: 6px;
}

.select-sm {
  height: 30px;
  font-size: 12px;
  min-width: 200px;
}

.monitor-screen {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: var(--surface-alt);
  display: flex;
  align-items: center;
  justify-content: center;
}

/*
 * 画面比例：不靠 width/height:100% + object-fit 去填满 16:9 框（竖屏参考视频在用户机器上被
 * 横向拉伸）。改为按视频自身宽高比显示、最大不超过框，竖屏就是竖屏，两侧留黑。
 */
.monitor-video {
  display: block;
  height: 100%;
  width: auto;
  max-width: 100%;
  /* 超宽视频被 max-width 卡住时，盒子比例会和视频不同；contain 保证仍然不变形 */
  object-fit: contain;
}

.video-error-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  background: rgba(10, 12, 18, 0.85);
  backdrop-filter: blur(4px);
  padding: 20px;
  text-align: center;
  gap: 8px;
}

.error-msg {
  font-size: 12px;
  color: var(--text-sub);
  max-width: 320px;
}

.text-warning {
  color: #f59e0b;
}

.no-reference-tip {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  text-align: center;
  padding: 20px;
}

.tip-icon {
  opacity: 0.5;
}

.tip-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-sub);
}

.tip-desc {
  font-size: 12px;
  max-width: 300px;
}

.active-shot-tag {
  position: absolute;
  top: 8px;
  left: 8px;
  padding: 3px 8px;
  border-radius: 4px;
  background: rgba(24, 24, 27, 0.42);
  color: #ffffff;
  font-size: 11px;
  display: flex;
  align-items: center;
  gap: 5px;
  backdrop-filter: blur(4px);
}

.player-controls {
  padding: 8px 12px;
  display: flex;
  align-items: center;
  gap: 10px;
  background: var(--surface-card);
  border-top: 1px solid var(--border-subtle);
}

.play-btn {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: none;
  background: var(--primary);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: all 0.15s ease;
}

.play-btn:hover {
  background: var(--primary-hover);
  transform: scale(1.05);
}

.time-display {
  font-family: monospace;
  font-size: 11px;
  color: var(--text-hero);
  min-width: 50px;
}

.time-display.duration {
  color: var(--text-muted);
}

.time-slider {
  flex: 1;
  accent-color: var(--primary);
  height: 4px;
  cursor: pointer;
}
</style>
