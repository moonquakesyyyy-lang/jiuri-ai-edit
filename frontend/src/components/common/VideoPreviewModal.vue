<script setup lang="ts">
/*
 * Shared Element Modal Reveal (adapted from Shared Element Transition for Vue 3)
 * Copyright (c) 2026 PROJECT Y/O. Effect Atlas License 1.0 (effectatlas.com/license)
 * Keep this notice when you copy or adapt the code; no visible credit is needed in your project.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { VideoAsset } from '@/types/api';
import { desktopBridge } from '@/services/desktop-bridge';
import { X, Film, ExternalLink, FolderOpen, Loader2, AlertCircle } from 'lucide-vue-next';

const props = defineProps<{
  asset: VideoAsset | null;
  videoUrl?: string;
  isOpen: boolean;
  /** 成片的本机路径：用于标题、系统播放器打开、打开所在文件夹 */
  filePath?: string;
  loading?: boolean;
  error?: string;
  initialTime?: number;
}>();

const emit = defineEmits<{
  (e: 'close'): void;
}>();

const videoRef = ref<HTMLVideoElement | null>(null);
const modalRef = ref<HTMLElement | null>(null);
const playError = ref('');

let lastOriginRect: DOMRect | null = null;
let lastOriginAt = 0;

function rememberOrigin(e: PointerEvent) {
  const el = e.target as HTMLElement | null;
  if (!el) return;
  const anchor = el.closest<HTMLElement>('.asset-card, .thumb-container, button, [role="button"]') || el;
  const rect = anchor.getBoundingClientRect?.();
  if (rect && rect.width > 0 && rect.height > 0) {
    lastOriginRect = rect;
    lastOriginAt = Date.now();
  }
}

function animateSharedReveal() {
  const modal = modalRef.value;
  if (!modal || typeof modal.animate !== 'function') return;
  if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;

  const target = modal.getBoundingClientRect();
  if (!target.width || !target.height) return;

  const hasFreshOrigin = lastOriginRect && Date.now() - lastOriginAt < 800;
  if (hasFreshOrigin && lastOriginRect) {
    const dx = lastOriginRect.left + lastOriginRect.width / 2 - (target.left + target.width / 2);
    const dy = lastOriginRect.top + lastOriginRect.height / 2 - (target.top + target.height / 2);
    const sx = Math.max(0.24, Math.min(0.92, lastOriginRect.width / target.width));
    const sy = Math.max(0.24, Math.min(0.92, lastOriginRect.height / target.height));
    modal.animate(
      [
        { transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`, opacity: 0.45 },
        { transform: 'translate(0, 0) scale(1, 1)', opacity: 1 },
      ],
      { duration: 340, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' },
    );
    return;
  }

  modal.animate(
    [
      { transform: 'translateY(8px) scale(0.96)', opacity: 0 },
      { transform: 'translateY(0) scale(1)', opacity: 1 },
    ],
    { duration: 220, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' },
  );
}

/** 只认 http(s)/blob 地址：file:// 和裸路径在 http 页面里一定黑屏，不交给 <video>。 */
const src = computed(() => {
  const url = props.videoUrl || props.asset?.media_url || '';
  return /^(https?:|blob:)/i.test(url) ? url : '';
});
const localPath = computed(() => props.filePath || props.asset?.path || '');
const title = computed(
  () => props.asset?.name || localPath.value.split(/[\\/]/).pop() || '视频播放预览'
);
const message = computed(() => {
  if (props.loading) return '';
  if (props.error) return props.error;
  if (playError.value) return playError.value;
  if (!src.value) return '这条视频没有可用的播放地址，可以用系统播放器打开';
  return '';
});

function onVideoError() {
  const code = videoRef.value?.error?.code;
  playError.value = code === 4
    ? '播放器读不了这个文件（格式不支持或文件已被移动），可以用系统播放器打开'
    : '视频加载失败，可以用系统播放器打开';
}

function handleClose() {
  videoRef.value?.pause();
  emit('close');
}

function seekInitialTime() {
  const time = props.initialTime;
  const video = videoRef.value;
  if (!video || typeof time !== 'number' || !Number.isFinite(time) || time < 0) return;
  video.currentTime = Number.isFinite(video.duration) ? Math.min(time, Math.max(0, video.duration - 0.01)) : time;
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') handleClose();
}

watch(
  () => props.isOpen,
  (open) => {
    playError.value = '';
    if (open) {
      window.addEventListener('keydown', onKey);
      void nextTick(() => animateSharedReveal());
    } else {
      window.removeEventListener('keydown', onKey);
    }
  },
  { immediate: true }
);
watch(src, () => { playError.value = ''; });
onMounted(() => window.addEventListener('pointerdown', rememberOrigin, { capture: true, passive: true }));
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey);
  window.removeEventListener('pointerdown', rememberOrigin, { capture: true });
});

function openNative() {
  if (localPath.value) void desktopBridge.openPath(localPath.value);
}
function openFolder() {
  const dir = localPath.value.replace(/[\\/][^\\/]*$/, '');
  if (dir) void desktopBridge.openPath(dir);
}
</script>

<template>
  <div v-if="isOpen" class="modal-backdrop" @click="handleClose">
    <div ref="modalRef" class="preview-modal glass-panel" role="dialog" aria-modal="true" :aria-label="title" @click.stop>
      <div class="modal-header">
        <div class="modal-title" :title="localPath || title">
          <Film :size="16" class="title-icon" />
          <span class="title-text">{{ title }}</span>
        </div>
        <button class="close-btn" type="button" title="关闭（Esc）" aria-label="关闭预览" @click="handleClose">
          <X :size="16" />
          <span>关闭</span>
        </button>
      </div>

      <div class="player-wrapper">
        <div v-if="loading" class="player-msg">
          <Loader2 :size="20" class="spin" />
          <span>正在准备播放…</span>
        </div>
        <div v-else-if="message" class="player-msg is-error" role="alert">
          <AlertCircle :size="20" />
          <span>{{ message }}</span>
        </div>
        <video
          v-if="src && !loading"
          v-show="!message"
          ref="videoRef"
          controls
          autoplay
          class="video-player"
          :src="src"
          @error="onVideoError"
          @loadedmetadata="seekInitialTime"
        >
          您的系统环境不支持播放此视频编码
        </video>
      </div>

      <div v-if="!asset && localPath" class="modal-footer">
        <span class="path-text" :title="localPath">{{ localPath }}</span>
        <div class="footer-actions">
          <button class="btn btn-secondary btn-xs" type="button" @click="openNative">
            <ExternalLink :size="12" />
            <span>用系统播放器打开</span>
          </button>
          <button class="btn btn-secondary btn-xs" type="button" @click="openFolder">
            <FolderOpen :size="12" />
            <span>打开所在文件夹</span>
          </button>
        </div>
      </div>

      <div v-if="asset" class="modal-footer">
        <div class="meta-tags">
          <span class="meta-tag">分辨率: {{ asset.width }}×{{ asset.height }}</span>
          <span class="meta-tag">帧率: {{ asset.fps }} FPS</span>
          <span class="meta-tag">时长: {{ (asset.duration || asset.duration_seconds || 0).toFixed(1) }}s</span>
        </div>
        <div class="footer-actions">
          <button
            class="btn btn-secondary btn-xs"
            title="调用系统原生播放器播放此视频"
            @click="desktopBridge.openPath(asset.path)"
          >
            <ExternalLink :size="12" />
            <span>原生打开</span>
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(24, 24, 27, 0.42);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 10000;
  padding: 30px;
  animation: ea-backdrop-in 180ms cubic-bezier(0.2, 0, 0, 1);
}

@keyframes ea-backdrop-in {
  from { opacity: 0; }
  to { opacity: 1; }
}

@media (prefers-reduced-motion: reduce) {
  .modal-backdrop { animation: none; }
}

.preview-modal {
  width: 100%;
  max-width: 840px;
  max-height: 90vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--surface-card);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-floating);
}

.modal-header {
  height: 48px;
  padding: 0 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--border);
}

.modal-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-hero);
}

.title-icon {
  color: var(--primary);
}

.close-btn {
  background: transparent;
  border: none;
  color: var(--text-muted);
  cursor: pointer;
  padding: 4px 8px;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  font-size: 12px;
}

.modal-title {
  min-width: 0;
}

.title-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.player-msg {
  min-height: 240px;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 24px;
  color: var(--text-body);
  font-size: 13px;
  text-align: center;
}

.player-msg.is-error {
  color: var(--danger-text);
}

.footer-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.spin {
  animation: preview-spin 1s linear infinite;
}

@keyframes preview-spin {
  to {
    transform: rotate(360deg);
  }
}

.close-btn:hover {
  background: var(--hover-bg);
  color: var(--text-hero);
}

.player-wrapper {
  background: var(--surface-alt);
  display: flex;
  align-items: center;
  justify-content: center;
  max-height: 60vh;
}

.video-player {
  width: 100%;
  max-height: 60vh;
  outline: none;
}

.modal-footer {
  padding: 12px 16px;
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: var(--text-sub);
  border-top: 1px solid var(--border);
  background: var(--surface-alt);
}

.meta-tag {
  background: var(--surface-card);
  padding: 2px 8px;
  border-radius: 4px;
  border: 1px solid var(--border-subtle);
}

.path-text {
  flex: 1;
  text-align: right;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--text-muted);
  font-size: 11px;
}
</style>
