<script setup lang="ts">
/**
 * Hypit 不可用时的顶部黄条（任务书 P5 第 3 条）。
 *
 * 只说三件事：现在不能用、为什么不能用、你可以怎么办。
 * 「改用快速模式」是显式按钮 —— **不允许**在这里偷偷把用户切到快速模式。
 */
import { computed } from 'vue';
import { AlertTriangle, RefreshCw, Zap } from 'lucide-vue-next';
import type { HypitAvailability } from '@/types/api';
import { describeHypitError } from '../hypit-errors';

const props = defineProps<{
  availability: HypitAvailability | null;
  checking?: boolean;
}>();

const emit = defineEmits<{
  (e: 'switch-quick'): void;
  (e: 'recheck'): void;
}>();

const copy = computed(() => describeHypitError(props.availability?.code || null));

const headline = computed(() => {
  if (copy.value) return copy.value.title;
  return '爆款复刻（Hypit）现在用不了';
});

const why = computed(() => {
  const fromCopy = copy.value?.detail || '';
  const reason = props.availability?.reason || '';
  // 有明确原因就用原因，否则用文案里的解释，避免「一句话都没有」
  return reason || fromCopy || '本机环境还没准备好，具体原因暂时查不到。';
});

const whatToDo = computed(() => {
  if (copy.value) return copy.value.action;
  return '可以先点右侧「改用快速模式（不用 Hypit）」出片，出完再回来检查环境。';
});
</script>

<template>
  <div class="hypit-fallback-bar" role="alert" data-testid="hypit-fallback-banner">
    <AlertTriangle :size="18" class="bar-icon" />
    <div class="bar-body">
      <div class="bar-title" data-testid="hypit-fallback-title">{{ headline }}</div>
      <div class="bar-text">
        <span class="bar-why">{{ why }}</span>
        <span class="bar-action">怎么办：{{ whatToDo }}</span>
      </div>
    </div>
    <div class="bar-buttons">
      <button
        class="btn btn-secondary btn-sm"
        data-testid="hypit-fallback-recheck"
        :disabled="checking"
        @click="emit('recheck')"
      >
        <RefreshCw :size="13" :class="{ 'spin-anim': checking }" />
        <span>{{ checking ? '检查中...' : '重新检测' }}</span>
      </button>
      <button class="btn btn-primary btn-sm" data-testid="hypit-fallback-quick" @click="emit('switch-quick')">
        <Zap :size="13" />
        <span>改用快速模式</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.hypit-fallback-bar {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  background: var(--warning-light);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
}

.bar-icon {
  flex-shrink: 0;
  margin-top: 1px;
  color: var(--warning);
}

.bar-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.bar-title {
  font-size: 13px;
  font-weight: 600;
}

.bar-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-body);
}

.bar-buttons {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 10px;
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  cursor: pointer;
}

.btn-sm {
  height: 28px;
}

.btn-primary {
  background: var(--brand);
  border-color: var(--brand);
  color: #ffffff;
}

.btn-primary:hover {
  background: var(--primary-hover);
}

.btn-secondary {
  background: var(--surface-card);
  color: var(--text-title);
}

.btn:disabled {
  opacity: 0.6;
  cursor: default;
}

.spin-anim {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
