<script setup lang="ts">
import { computed } from 'vue';

let nextBrandLogoUid = 0;

const props = withDefaults(
  defineProps<{
    size?: number;
    palette?: 'dawn' | 'titanium' | 'luma' | 'aurora';
  }>(),
  {
    size: 24,
    palette: 'dawn',
  },
);

const uid = `jiuri-logo-${++nextBrandLogoUid}`;
const SQUIRCLE_64 =
  'M 21 2 H 43 C 51.6 2 55.9 2 58.95 5.05 C 62 8.1 62 12.4 62 21 V 43 C 62 51.6 62 55.9 58.95 58.95 C 55.9 62 51.6 62 43 62 H 21 C 12.4 62 8.1 62 5.05 58.95 C 2 55.9 2 51.6 2 43 V 21 C 2 12.4 2 8.1 5.05 5.05 C 8.1 2 12.4 2 21 2 Z';

const PALETTE_MAP = {
  // 配色 ①（默认）：晨曦日冕 · 暖阳同色系流体光谱
  dawn: {
    left: ['#E11D48', '#FB7185'],
    bottom: ['#EA580C', '#FBBF24'],
    top: ['#C2410C', '#FF7A1A'],
  },
  // 配色 ②：钛金墨橙 · 极简炭黑与鎏金橙撞色
  titanium: {
    left: ['#09090B', '#3F3F46'],
    bottom: ['#F97316', '#FDBA74'],
    top: ['#C2410C', '#FB923C'],
  },
  // 配色 ③：清澈三原光 · 现代 Google 清透多色系
  luma: {
    left: ['#2563EB', '#60A5FA'],
    bottom: ['#059669', '#34D399'],
    top: ['#E11D48', '#FB923C'],
  },
  // 配色 ④：朝霞星云 · 暮紫至日出渐变
  aurora: {
    left: ['#4F46E5', '#818CF8'],
    bottom: ['#EA580C', '#FBBF24'],
    top: ['#DB2777', '#FB7185'],
  },
} as const;

const colors = computed(() => PALETTE_MAP[props.palette] ?? PALETTE_MAP.dawn);
</script>

<template>
  <svg
    class="brand-logo"
    :width="size"
    :height="size"
    viewBox="0 0 64 64"
    fill="none"
    aria-hidden="true"
  >
    <defs>
      <linearGradient :id="`${uid}-left`" x1="21.6" y1="45.8" x2="21.6" y2="18.2" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="colors.left[0]" />
        <stop offset="100%" :stop-color="colors.left[1]" />
      </linearGradient>
      <linearGradient :id="`${uid}-bot`" x1="21.6" y1="45.8" x2="45.5" y2="32.0" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="colors.bottom[0]" />
        <stop offset="100%" :stop-color="colors.bottom[1]" />
      </linearGradient>
      <linearGradient :id="`${uid}-top`" x1="45.5" y1="32.0" x2="21.6" y2="18.2" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="colors.top[0]" />
        <stop offset="100%" :stop-color="colors.top[1]" />
      </linearGradient>
      <clipPath :id="`${uid}-over`">
        <rect x="14" y="11" width="16" height="15" />
      </clipPath>
    </defs>
    <path :d="SQUIRCLE_64" fill="#FFFFFF" />
    <path :d="SQUIRCLE_64" stroke="#E5E7EB" stroke-width="1.5" />
    <line x1="21.6" y1="45.35" x2="21.6" y2="18.2" :stroke="`url(#${uid}-left)`" stroke-width="9.8" stroke-linecap="round" />
    <line x1="21.6" y1="45.8" x2="45.1" y2="32.23" :stroke="`url(#${uid}-bot)`" stroke-width="9.8" stroke-linecap="round" />
    <line x1="45.5" y1="32.0" x2="22.0" y2="18.43" :stroke="`url(#${uid}-top)`" stroke-width="9.8" stroke-linecap="round" />
    <line :clip-path="`url(#${uid}-over)`" x1="21.6" y1="45.35" x2="21.6" y2="18.2" :stroke="`url(#${uid}-left)`" stroke-width="9.8" stroke-linecap="round" />
  </svg>
</template>

<style scoped>
.brand-logo {
  display: block;
  flex-shrink: 0;
}
</style>
