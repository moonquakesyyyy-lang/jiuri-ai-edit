<script setup lang="ts">
import { ref, watch, nextTick } from 'vue';
import type { TaskLogEntry } from '@/stores/task-store';
import { Terminal, Copy, Check, ArrowDown } from 'lucide-vue-next';

const props = defineProps<{
  logs: TaskLogEntry[];
}>();

const logContainerRef = ref<HTMLDivElement | null>(null);
const autoScroll = ref(true);
const isCopied = ref(false);

watch(
  () => props.logs.length,
  async () => {
    if (autoScroll.value) {
      await nextTick();
      if (logContainerRef.value) {
        logContainerRef.value.scrollTop = logContainerRef.value.scrollHeight;
      }
    }
  }
);

function toggleAutoScroll() {
  autoScroll.value = !autoScroll.value;
}

async function copyLogs() {
  const text = props.logs.map((l) => `[${l.time}] [${l.level.toUpperCase()}] ${l.message}`).join('\n');
  try {
    await navigator.clipboard.writeText(text);
    isCopied.value = true;
    setTimeout(() => { isCopied.value = false; }, 2000);
  } catch (err) {
    console.error('复制日志失败', err);
  }
}
</script>

<template>
  <div class="log-viewer-panel glass-card">
    <div class="log-header">
      <div class="header-title">
        <Terminal :size="15" class="term-icon" />
        <span>实时渲染与引擎日志 (安全纯文本)</span>
        <span class="log-count">{{ logs.length }} 条</span>
      </div>

      <div class="header-actions">
        <button
          class="btn-action"
          :class="{ active: autoScroll }"
          title="自动滚动到底部"
          @click="toggleAutoScroll"
        >
          <ArrowDown :size="13" />
          <span>{{ autoScroll ? '自动滚动: 开' : '自动滚动: 关' }}</span>
        </button>

        <button class="btn-action" title="复制全部日志" @click="copyLogs">
          <Check v-if="isCopied" :size="13" />
          <Copy v-else :size="13" />
          <span>{{ isCopied ? '已复制' : '复制日志' }}</span>
        </button>
      </div>
    </div>

    <!-- 纯文本渲染日志流 (防 XSS) -->
    <div ref="logContainerRef" class="log-content">
      <div v-if="logs.length === 0" class="empty-logs">
        暂无实时执行日志，任务启动后日志将在此处流式展示...
      </div>
      <div
        v-for="log in logs"
        :key="`${log.seq}_${log.time}`"
        class="log-line"
        :class="`log-level-${log.level}`"
      >
        <span class="log-time">{{ log.time }}</span>
        <span class="log-tag">[{{ log.level.toUpperCase() }}]</span>
        <span class="log-msg">{{ log.message }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.log-viewer-panel {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  height: 280px;
}

.log-header {
  padding: 8px 12px;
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
  font-size: 12px;
  font-weight: 600;
  color: var(--text-hero);
}

.term-icon {
  color: var(--primary);
}

.log-count {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface-card);
  color: var(--text-muted);
}

.header-actions {
  display: flex;
  gap: 6px;
}

.btn-action {
  display: flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 8px;
  border-radius: 4px;
  border: 1px solid var(--border-subtle);
  background: var(--surface-card);
  color: var(--text-sub);
  font-size: 11px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.btn-action:hover {
  background: var(--hover-bg);
  color: var(--text-hero);
}

.btn-action.active {
  background: var(--primary-light);
  color: var(--primary-text);
  border-color: var(--primary-border);
}

.log-content {
  flex: 1;
  padding: 10px 12px;
  background: var(--surface-alt);
  color: var(--text-body);
  font-family: 'Consolas', 'Courier New', monospace;
  font-size: 11.5px;
  line-height: 1.6;
  overflow-y: auto;
  user-select: text;
}

.empty-logs {
  color: #64748b;
  font-style: italic;
  padding: 10px 0;
}

.log-line {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  white-space: pre-wrap;
  word-break: break-all;
}

.log-time {
  color: #64748b;
  font-size: 10.5px;
  flex-shrink: 0;
}

.log-tag {
  font-weight: 700;
  font-size: 10.5px;
  flex-shrink: 0;
}

.log-msg {
  flex: 1;
}

.log-level-info .log-tag { color: var(--text-sub); }
.log-level-warn .log-tag { color: var(--warning-text); }
.log-level-error .log-tag { color: var(--danger-text); }
.log-level-error .log-msg { color: var(--danger-text); }
.log-level-success .log-tag { color: var(--success-text); }
.log-level-success .log-msg { color: var(--success-text); }
</style>
