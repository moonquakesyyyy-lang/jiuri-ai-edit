<script setup lang="ts">
/*
 * Stacked Frame Thumb (adapted from Stacked Frame Index for Vue 3)
 * Copyright (c) 2026 PROJECT Y/O. Effect Atlas License 1.0 (effectatlas.com/license)
 * Keep this notice when you copy or adapt the code; no visible credit is needed in your project.
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue';

const props = withDefaults(
  defineProps<{
    /** 可选真实抽帧图片列表；未提供或不足时自动呈现极简胶片帧序 */
    frames?: string[];
    /** 父行悬停或键盘聚焦时置为 true 启动 150ms 硬切翻帧，移开立刻归零停表 */
    active: boolean;
    /** 帧切换间隔（ms），保持硬切翻书感 */
    intervalMs?: number;
    /** 展示帧数上限 */
    count?: number;
  }>(),
  {
    frames: () => [],
    intervalMs: 150,
    count: 4,
  },
);

const activeIndex = ref(0);
let timer: ReturnType<typeof setInterval> | null = null;

const realFrames = computed(() => (props.frames ?? []).filter(Boolean).slice(0, 6));
const totalFrames = computed(() =>
  realFrames.value.length >= 2 ? realFrames.value.length : Math.max(2, Math.min(6, props.count)),
);

const isReducedMotion = () =>
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches;

function stop() {
  if (timer !== null) {
    clearInterval(timer);
    timer = null;
  }
  activeIndex.value = 0;
}

function start() {
  stop();
  if (isReducedMotion() || totalFrames.value <= 1) return;
  timer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    activeIndex.value = (activeIndex.value + 1) % totalFrames.value;
  }, Math.max(80, props.intervalMs));
}

watch(
  () => props.active,
  (lit) => {
    if (lit) start();
    else stop();
  },
  { immediate: true },
);

onBeforeUnmount(stop);
</script>

<template>
  <span class="ea-stacked-thumb" :class="{ 'is-lit': active }" aria-hidden="true">
    <template v-if="realFrames.length >= 2">
      <img
        v-for="(src, idx) in realFrames"
        :key="src + idx"
        :src="src"
        alt=""
        loading="lazy"
        decoding="async"
        class="sf-frame sf-img"
        :class="{ 'is-on': idx === activeIndex }"
      />
    </template>
    <template v-else-if="realFrames.length === 1">
      <img :src="realFrames[0]" alt="" loading="lazy" decoding="async" class="sf-frame sf-img is-on" />
    </template>
    <template v-else>
      <span
        v-for="idx in totalFrames"
        :key="idx"
        class="sf-frame sf-glyph"
        :class="{ 'is-on': idx - 1 === activeIndex }"
      >
        <span class="sf-bars" :data-step="(idx - 1) % 4">
          <i /><i /><i />
        </span>
        <em class="sf-num">0{{ idx }}</em>
      </span>
    </template>
  </span>
</template>

<style scoped>
.ea-stacked-thumb {
  position: relative;
  display: inline-block;
  width: 38px;
  height: 26px;
  border-radius: 6px;
  overflow: hidden;
  flex-shrink: 0;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  transition: border-color var(--dur-fast) var(--ease-ui), background-color var(--dur-fast) var(--ease-ui);
}

.ea-stacked-thumb.is-lit {
  border-color: var(--border-light);
  background: var(--surface);
}

/* 硬切翻书感（无淡入淡出拖影，严格遵循 Stacked Frame Index 手感） */
.sf-frame {
  position: absolute;
  inset: 0;
  opacity: 0;
}

.sf-frame.is-on {
  opacity: 1;
}

.sf-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.sf-glyph {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  color: var(--text-sub);
}

.ea-stacked-thumb.is-lit .sf-glyph {
  color: var(--brand);
}

.sf-bars {
  display: flex;
  align-items: flex-end;
  gap: 2px;
  height: 8px;
}

.sf-bars i {
  display: block;
  width: 3px;
  border-radius: 1px;
  background: currentColor;
  opacity: 0.72;
}

.sf-bars[data-step="0"] i:nth-child(1) { height: 5px; }
.sf-bars[data-step="0"] i:nth-child(2) { height: 8px; opacity: 1; }
.sf-bars[data-step="0"] i:nth-child(3) { height: 4px; }

.sf-bars[data-step="1"] i:nth-child(1) { height: 8px; opacity: 1; }
.sf-bars[data-step="1"] i:nth-child(2) { height: 4px; }
.sf-bars[data-step="1"] i:nth-child(3) { height: 7px; }

.sf-bars[data-step="2"] i:nth-child(1) { height: 4px; }
.sf-bars[data-step="2"] i:nth-child(2) { height: 6px; }
.sf-bars[data-step="2"] i:nth-child(3) { height: 8px; opacity: 1; }

.sf-bars[data-step="3"] i:nth-child(1) { height: 7px; }
.sf-bars[data-step="3"] i:nth-child(2) { height: 8px; opacity: 1; }
.sf-bars[data-step="3"] i:nth-child(3) { height: 5px; }

.sf-num {
  font-style: normal;
  font-size: 8.5px;
  font-weight: 600;
  line-height: 1;
  letter-spacing: 0.02em;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

.ea-stacked-thumb.is-lit .sf-num {
  color: var(--text-title);
}
</style>
