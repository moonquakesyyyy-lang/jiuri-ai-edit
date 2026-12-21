<script setup lang="ts">
/** 第 2 步：选模板。三套内置模板固定，不能自定义新增。 */
import { Check, Sparkles } from 'lucide-vue-next';
import type { HypitTemplateId } from '@/types/api';
import { HYPIT_TEMPLATES } from './constants';
import type { HypitWizardApi } from './useHypitWizard';

const props = defineProps<{ wizard: HypitWizardApi }>();

function pick(id: HypitTemplateId) {
  props.wizard.selectTemplate(id);
}
</script>

<template>
  <section class="hypit-step" data-testid="hypit-step-template">
    <div class="step-lead">
      <Sparkles :size="16" class="lead-icon" />
      <p>三套内置模板，选最接近你选题的一套。模板决定画面结构和节奏，内容是你在第 4 步填的。</p>
    </div>

    <div class="template-grid">
      <button
        v-for="tpl in HYPIT_TEMPLATES"
        :key="tpl.id"
        type="button"
        class="template-card"
        :class="{ active: wizard.templateId.value === tpl.id }"
        :data-testid="`hypit-template-${tpl.id}`"
        @click="pick(tpl.id)"
      >
        <div class="card-head">
          <span class="card-name">{{ tpl.name }}</span>
          <Check v-if="wizard.templateId.value === tpl.id" :size="14" class="card-check" />
        </div>
        <p class="card-desc">{{ tpl.desc }}</p>
        <div class="card-tags">
          <span v-for="f in tpl.fields" :key="f.key" class="tag">{{ f.label }}</span>
        </div>
      </button>
    </div>

  </section>
</template>

<style scoped>
.hypit-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.step-lead {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-body);
}

.step-lead p {
  margin: 0;
}

.lead-icon {
  flex-shrink: 0;
  margin-top: 3px;
  color: var(--primary);
}

.template-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px;
}

.template-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  text-align: left;
  font-family: inherit;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-card);
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.template-card:hover {
  border-color: var(--primary-border);
}

.template-card.active {
  border-color: var(--brand);
  box-shadow: 0 0 0 1px var(--brand) inset;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.card-name {
  font-size: 13.5px;
  font-weight: 700;
  color: var(--text-hero);
}

.card-check {
  color: var(--brand);
}

.card-desc {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--text-sub);
}

.card-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.tag {
  padding: 1px 6px;
  font-size: 10.5px;
  border-radius: var(--radius-pill);
  background: var(--surface-muted);
  color: var(--text-muted);
}
</style>
