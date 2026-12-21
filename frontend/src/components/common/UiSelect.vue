<script setup lang="ts">
/**
 * 统一下拉框：基于 reka-ui（无样式、带键盘与读屏支持），外观完全走设计令牌。
 * 原生 <select> 在 Windows/Chromium 下弹出层是系统样式，和整体视觉割裂。
 *
 * 用法：<UiSelect v-model="x" :options="[{ label, value }]" />
 * value 不能是空字符串（reka-ui 保留空串表示「未选」）。
 */
import {
  SelectContent,
  SelectIcon,
  SelectItem,
  SelectItemIndicator,
  SelectItemText,
  SelectPortal,
  SelectRoot,
  SelectScrollDownButton,
  SelectScrollUpButton,
  SelectTrigger,
  SelectValue,
  SelectViewport,
} from 'reka-ui';
import { Check, ChevronDown, ChevronUp } from 'lucide-vue-next';

export interface UiSelectOption {
  label: string;
  value: string;
}

defineProps<{
  options: UiSelectOption[];
  placeholder?: string;
  disabled?: boolean;
  id?: string;
  ariaLabel?: string;
}>();

const model = defineModel<string>();
</script>

<template>
  <SelectRoot v-model="model" :disabled="disabled">
    <SelectTrigger :id="id" class="ui-select-trigger" :aria-label="ariaLabel">
      <SelectValue :placeholder="placeholder || '请选择'" class="ui-select-value" />
      <SelectIcon class="ui-select-icon">
        <ChevronDown :size="14" />
      </SelectIcon>
    </SelectTrigger>
    <SelectPortal>
      <SelectContent
        class="ui-select-content"
        position="popper"
        side="bottom"
        align="start"
        :side-offset="4"
        :collision-padding="8"
        :avoid-collisions="true"
      >
        <SelectScrollUpButton class="ui-select-scroll">
          <ChevronUp :size="13" />
        </SelectScrollUpButton>
        <SelectViewport class="ui-select-viewport">
          <SelectItem
            v-for="opt in options"
            :key="opt.value"
            :value="opt.value"
            class="ui-select-item"
          >
            <SelectItemText>{{ opt.label }}</SelectItemText>
            <SelectItemIndicator class="ui-select-check">
              <Check :size="13" />
            </SelectItemIndicator>
          </SelectItem>
        </SelectViewport>
        <SelectScrollDownButton class="ui-select-scroll">
          <ChevronDown :size="13" />
        </SelectScrollDownButton>
      </SelectContent>
    </SelectPortal>
  </SelectRoot>
</template>

<style scoped>
.ui-select-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  height: 32px;
  padding: 0 8px 0 10px;
  font-family: inherit;
  font-size: 13px;
  color: var(--text-title);
  background: var(--surface-card);
  border: 1px solid var(--border-light);
  border-radius: var(--radius-md);
  cursor: pointer;
  outline: none;
  text-align: left;
}

.ui-select-trigger:hover:not([data-disabled]) {
  border-color: var(--text-muted);
}

.ui-select-trigger:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 1px;
}

.ui-select-trigger[data-disabled] {
  opacity: 0.5;
  cursor: not-allowed;
}

.ui-select-trigger[data-placeholder] {
  color: var(--text-muted);
}

.ui-select-value {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ui-select-icon {
  display: inline-flex;
  color: var(--text-sub);
  flex-shrink: 0;
}

.ui-select-trigger[data-state='open'] {
  border-color: var(--text-muted);
}

.ui-select-trigger[data-state='open'] .ui-select-icon {
  transform: rotate(180deg);
}

.ui-select-icon {
  transition: transform 0.12s ease;
}
</style>

<!--
  弹层经 SelectPortal 挂到 body，reka-ui 内部元素拿不到 scoped 的 data-v 属性，
  所以弹层样式必须是非 scoped 的；类名都带 ui-select- 前缀避免串味。
-->
<style>
/* 弹层：与触发框左对齐、等宽；空间不足时自动翻到上方，仍不够则内部滚动 */
.ui-select-content {
  z-index: 300;
  display: flex;
  flex-direction: column;
  width: var(--reka-select-trigger-width);
  min-width: 140px;
  max-height: min(280px, var(--reka-select-content-available-height));
  overflow: hidden;
  background: var(--surface-elevated);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  box-shadow:
    0 0 0 1px rgba(0, 0, 0, 0.02),
    0 4px 8px -2px rgba(0, 0, 0, 0.08),
    0 12px 28px -6px rgba(0, 0, 0, 0.16);
  transform-origin: var(--reka-select-content-transform-origin);
  animation: ui-select-in 0.1s ease-out;
}

@keyframes ui-select-in {
  from {
    opacity: 0;
    transform: translateY(-2px) scale(0.98);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.ui-select-viewport {
  padding: 4px;
}

.ui-select-scroll {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 20px;
  flex-shrink: 0;
  color: var(--text-sub);
  background: var(--surface-elevated);
  cursor: default;
}

.ui-select-item {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  height: 30px;
  padding: 0 8px 0 10px;
  font-size: 13px;
  line-height: 30px;
  color: var(--text-body);
  border-radius: var(--radius-sm);
  cursor: pointer;
  outline: none;
  user-select: none;
  white-space: nowrap;
}

.ui-select-item + .ui-select-item {
  margin-top: 1px;
}

.ui-select-item[data-highlighted] {
  background: var(--active-bg);
  color: var(--text-hero);
}

.ui-select-item[data-state='checked'] {
  color: var(--text-hero);
  font-weight: 500;
}

.ui-select-item[data-disabled] {
  opacity: 0.45;
  cursor: not-allowed;
}

.ui-select-check {
  display: inline-flex;
  color: var(--brand);
}
</style>
