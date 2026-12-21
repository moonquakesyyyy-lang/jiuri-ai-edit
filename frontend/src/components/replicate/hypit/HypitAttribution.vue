<script setup lang="ts">
/**
 * Hypit 署名与版权（任务书 1.1 第 1(c) 条 / 红线）。
 *
 * 许可证原文要求：不得删除或修改 Hypit 名称、LOGO 与版权信息。
 * 这个组件只读展示 `HYPIT_ATTRIBUTION`，**任何改动都是违规**，不要加「隐藏」开关。
 */
import { HYPIT_ATTRIBUTION } from './constants';

withDefaults(
  defineProps<{
    /** 紧凑版：出片报告底部一行 */
    compact?: boolean;
  }>(),
  { compact: false },
);
</script>

<template>
  <div class="hypit-attribution" :class="{ compact }" data-testid="hypit-attribution">
    <div class="attr-brand">
      <span class="attr-logo" aria-hidden="true">H</span>
      <span class="attr-name">{{ HYPIT_ATTRIBUTION.name }}</span>
      <span class="attr-version">v{{ HYPIT_ATTRIBUTION.cliVersion }}</span>
      <span class="attr-copy">{{ HYPIT_ATTRIBUTION.copyright }}</span>
    </div>
    <p v-if="!compact" class="attr-notice">{{ HYPIT_ATTRIBUTION.notice }}</p>
    <p v-if="!compact" class="attr-hint">{{ HYPIT_ATTRIBUTION.licenseHint }}</p>
    <p v-if="compact" class="attr-line">{{ HYPIT_ATTRIBUTION.line }}</p>
  </div>
</template>

<style scoped>
.hypit-attribution {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--surface-muted);
  border: 1px solid var(--border-subtle);
}

.hypit-attribution.compact {
  padding: 6px 10px;
  gap: 2px;
}

.attr-brand {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--text-body);
}

.attr-logo {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  border-radius: 4px;
  background: var(--brand);
  color: #ffffff;
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
}

.attr-name {
  font-weight: 700;
  color: var(--text-hero);
}

.attr-version {
  font-family: monospace;
  font-size: 11px;
  color: var(--text-muted);
}

.attr-copy {
  color: var(--text-sub);
}

.attr-notice,
.attr-hint,
.attr-line {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-muted);
}

.attr-line {
  font-size: 11px;
}
</style>
