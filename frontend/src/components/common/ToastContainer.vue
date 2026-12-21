<script setup lang="ts">
import { useAppStore } from '@/stores/app-state';
import { CheckCircle2, AlertTriangle, AlertCircle, Info, X } from 'lucide-vue-next';

const appStore = useAppStore();

function getIcon(type: string) {
  switch (type) {
    case 'success': return CheckCircle2;
    case 'warning': return AlertTriangle;
    case 'error': return AlertCircle;
    default: return Info;
  }
}
</script>

<template>
  <div class="toast-container">
    <TransitionGroup name="toast">
      <div
        v-for="toast in appStore.toasts"
        :key="toast.id"
        class="toast-card"
        :class="`toast-${toast.type}`"
      >
        <component :is="getIcon(toast.type)" class="toast-icon" :size="18" />
        <div class="toast-content">
          <div class="toast-title">{{ toast.title }}</div>
          <div v-if="toast.message" class="toast-desc">{{ toast.message }}</div>
        </div>
        <button class="toast-close" @click="appStore.removeToast(toast.id)">
          <X :size="14" />
        </button>
      </div>
    </TransitionGroup>
  </div>
</template>

<style scoped>
.toast-container {
  position: fixed;
  bottom: 24px;
  right: 24px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  z-index: 9999;
  pointer-events: none;
  max-width: 380px;
}

.toast-card {
  pointer-events: auto;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border-radius: var(--radius-card);
  background: var(--glass-surface-strong);
  -webkit-backdrop-filter: var(--glass-blur);
  backdrop-filter: var(--glass-blur);
  box-shadow: var(--glass-shadow);
  border: 1px solid var(--glass-border);
  transition: transform 0.2s var(--ease-ui), opacity 0.2s var(--ease-ui);
}

.toast-success {
  border-color: var(--success-border);
  color: var(--text-hero);
}
.toast-success .toast-icon { color: var(--success); }

.toast-warning {
  border-color: var(--warning-border);
  color: var(--text-hero);
}
.toast-warning .toast-icon { color: var(--warning); }

.toast-error {
  border-color: var(--danger-border);
  color: var(--text-hero);
}
.toast-error .toast-icon { color: var(--danger); }

.toast-info {
  border-color: var(--glass-border);
  color: var(--text-hero);
}
.toast-info .toast-icon { color: var(--info); }

.toast-content {
  flex: 1;
}

.toast-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 2px;
}

.toast-desc {
  font-size: 12px;
  color: var(--text-sub);
  line-height: 1.4;
  word-break: break-all;
}

.toast-close {
  background: transparent;
  border: none;
  color: var(--text-muted);
  cursor: pointer;
  padding: 2px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px;
}

.toast-close:hover {
  background: var(--hover-bg);
  color: var(--text-hero);
}

/* 动效 */
.toast-enter-active,
.toast-leave-active {
  transition: transform 0.2s var(--ease-ui), opacity 0.2s var(--ease-ui);
}

.toast-enter-from {
  opacity: 0;
  transform: translateX(30px) scale(0.95);
}

.toast-leave-to {
  opacity: 0;
  transform: translateY(15px) scale(0.95);
}
</style>
