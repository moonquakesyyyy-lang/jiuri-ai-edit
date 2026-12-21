<script setup lang="ts">
/**
 * 标题行右侧的「⋯」更多菜单（任务书 P5 第 4 条）。
 *
 * 每日出片用不到的东西都收进来：工程门禁（专家模式）、关于 Hypit。
 * `app-state` 里没有现成的菜单/下拉状态，所以这里自带一个最小实现：
 * 点击展开、点外面或按 Esc 关闭，不做键盘焦点陷阱（菜单只有两三项）。
 */
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { MoreHorizontal, ShieldCheck, Info } from 'lucide-vue-next';

const emit = defineEmits<{
  (e: 'open-expert'): void;
  (e: 'open-about'): void;
}>();

const open = ref(false);
const rootRef = ref<HTMLElement | null>(null);

function toggle() {
  open.value = !open.value;
}

function close() {
  open.value = false;
}

function pickExpert() {
  close();
  emit('open-expert');
}

function pickAbout() {
  close();
  emit('open-about');
}

function onDocumentPointerDown(event: PointerEvent | MouseEvent) {
  if (!open.value) return;
  const root = rootRef.value;
  if (root && event.target instanceof Node && !root.contains(event.target)) close();
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') close();
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown);
  document.addEventListener('keydown', onKeydown);
});

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown);
  document.removeEventListener('keydown', onKeydown);
});
</script>

<template>
  <div ref="rootRef" class="more-menu">
    <button
      class="more-trigger"
      type="button"
      data-testid="replicate-more-trigger"
      title="更多"
      aria-haspopup="menu"
      :aria-expanded="open"
      @click="toggle"
    >
      <MoreHorizontal :size="16" />
    </button>

    <div v-if="open" class="more-panel" role="menu">
      <button class="more-item" type="button" role="menuitem" data-testid="open-hypit-advanced" @click="pickExpert">
        <ShieldCheck :size="14" />
        <span class="more-label">专家模式</span>
        <span class="more-hint">工程门禁与手动审批，日常出片用不到</span>
      </button>
      <button class="more-item" type="button" role="menuitem" data-testid="open-hypit-about" @click="pickAbout">
        <Info :size="14" />
        <span class="more-label">关于 Hypit</span>
        <span class="more-hint">版本、署名与许可证说明</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.more-menu {
  position: relative;
  flex-shrink: 0;
}

.more-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-muted);
  color: var(--text-sub);
  cursor: pointer;
}

.more-trigger:hover {
  background: var(--hover-bg);
  color: var(--text-hero);
}

.more-panel {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 200;
  min-width: 232px;
  padding: 4px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  background: var(--surface-elevated);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-floating);
}

.more-item {
  display: grid;
  grid-template-columns: 16px 1fr;
  grid-template-areas:
    'icon label'
    'icon hint';
  align-items: center;
  column-gap: 8px;
  row-gap: 1px;
  padding: 6px 8px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-body);
  text-align: left;
  font-family: inherit;
  cursor: pointer;
}

.more-item:hover {
  background: var(--active-bg);
  color: var(--text-hero);
}

.more-item :deep(svg) {
  grid-area: icon;
}

.more-label {
  grid-area: label;
  font-size: 12.5px;
  font-weight: 600;
}

.more-hint {
  grid-area: hint;
  font-size: 11px;
  color: var(--text-muted);
}
</style>
