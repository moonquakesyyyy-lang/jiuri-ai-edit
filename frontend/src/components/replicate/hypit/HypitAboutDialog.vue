<script setup lang="ts">
/**
 * 「关于 Hypit」：署名页（红线：名称/LOGO/版权不得删改）。
 * 同时把许可证事实摆出来，免得用户以为可以随便随包分发。
 */
import { BookOpen, ShieldAlert } from 'lucide-vue-next';
import HypitAttribution from './HypitAttribution.vue';
import { HYPIT_ATTRIBUTION } from './constants';

defineProps<{ open: boolean }>();
const emit = defineEmits<{ (e: 'close'): void }>();
</script>

<template>
  <div v-if="open" class="about-mask" data-testid="hypit-about-dialog" @click.self="emit('close')">
    <div class="about-panel" role="dialog" aria-modal="true" aria-label="关于 Hypit">
      <header class="about-head">
        <div class="about-title">
          <BookOpen :size="16" />
          <span>关于 Hypit</span>
        </div>
        <button class="about-close" type="button" data-testid="hypit-about-close" @click="emit('close')">
          关闭
        </button>
      </header>

      <HypitAttribution />

      <dl class="about-rows">
        <div class="about-row">
          <dt>运行环境</dt>
          <dd>{{ HYPIT_ATTRIBUTION.runtime }}</dd>
        </div>
        <div class="about-row">
          <dt>出片署名</dt>
          <dd>{{ HYPIT_ATTRIBUTION.line }}</dd>
        </div>
        <div class="about-row">
          <dt>版权方</dt>
          <dd>{{ HYPIT_ATTRIBUTION.vendor }} · {{ HYPIT_ATTRIBUTION.copyright }}</dd>
        </div>
      </dl>

      <p class="about-license">
        <ShieldAlert :size="13" />
        <span>{{ HYPIT_ATTRIBUTION.licenseHint }}</span>
      </p>
    </div>
  </div>
</template>

<style scoped>
.about-mask {
  position: fixed;
  inset: 0;
  z-index: 400;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(10, 12, 18, 0.45);
}

.about-panel {
  width: min(520px, 100%);
  max-height: 80vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 18px;
  background: var(--surface-elevated);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-lg);
}

.about-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.about-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 700;
  color: var(--text-hero);
}

.about-close {
  padding: 4px 10px;
  font-size: 12px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface-muted);
  color: var(--text-body);
  cursor: pointer;
}

.about-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
}

.about-row {
  display: grid;
  grid-template-columns: 72px 1fr;
  gap: 8px;
  font-size: 12px;
  line-height: 1.5;
}

.about-row dt {
  color: var(--text-muted);
}

.about-row dd {
  margin: 0;
  color: var(--text-body);
}

.about-license {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0;
  padding: 8px 10px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--warning-text);
  background: var(--warning-light);
  border: 1px solid var(--warning-border);
  border-radius: var(--radius-md);
}
</style>
