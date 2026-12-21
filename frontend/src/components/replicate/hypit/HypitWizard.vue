<script setup lang="ts">
/**
 * Hypit 向导（推荐页默认入口，任务书 P5 第 1 条）。
 *
 * 六步：导入参考片 → 选模板 / 自动分析 → 放素材 → 填替换内容 → 预览 → 出片。
 * 状态机在 `useHypitWizard.ts`，每一步的界面在 `HypitStep*.vue`；
 * 这里只负责步骤条、上下步按钮和把「改用快速模式」透出去。
 */
import { computed, watch } from 'vue';
import { ChevronLeft, ChevronRight, Rocket, Check } from 'lucide-vue-next';
import type { HypitAvailability } from '@/types/api';
import { HYPIT_WIZARD_STEPS } from './constants';
import { useHypitWizard } from './useHypitWizard';
import HypitCostNotice from './HypitCostNotice.vue';
import HypitStepReference from './HypitStepReference.vue';
import HypitStepTemplate from './HypitStepTemplate.vue';
import HypitStepAssets from './HypitStepAssets.vue';
import HypitStepReplace from './HypitStepReplace.vue';
import HypitStepPreview from './HypitStepPreview.vue';
import HypitStepResult from './HypitStepResult.vue';

const props = defineProps<{ availability: HypitAvailability | null }>();
const emit = defineEmits<{ (e: 'switch-quick'): void }>();

const wizard = useHypitWizard({ availability: () => props.availability });

const primaryLabel = computed(() => {
  if (wizard.submitting.value) return '正在提交...';
  if (wizard.isResultStep.value) return '已提交';
  if (wizard.stepId.value === 'preview') return '开始出片';
  return '下一步';
});

const primaryDisabled = computed(() => wizard.submitting.value || wizard.isResultStep.value || !wizard.canAdvance.value);

// 走到「预览」这一步才拉费用预估：接口不可用就只是不显示那一行，绝不挡出片。
watch(
  () => wizard.stepId.value,
  (id) => {
    if (id === 'preview') void wizard.loadCostEstimate();
  },
  { immediate: true },
);

function onPrimary() {
  void wizard.advance();
}
</script>

<template>
  <div class="hypit-wizard" data-testid="hypit-wizard">
    <!-- 步骤条：点已完成的步骤可以回去改 -->
    <ol class="stepper" aria-label="爆款复刻向导步骤">
      <li
        v-for="(s, index) in HYPIT_WIZARD_STEPS"
        :key="s.id"
        class="stepper-item"
        :class="{
          active: wizard.stepIndex.value === index,
          done: wizard.stepIndex.value > index,
        }"
        :data-testid="`hypit-stepper-${s.id}`"
      >
        <button
          class="stepper-btn"
          type="button"
          :disabled="index > wizard.stepIndex.value"
          @click="wizard.goTo(index)"
        >
          <span class="stepper-index">
            <Check v-if="wizard.stepIndex.value > index" :size="11" />
            <template v-else>{{ index + 1 }}</template>
          </span>
          <span class="stepper-text">
            <span class="stepper-title">{{ s.title }}</span>
            <span class="stepper-hint">{{ s.hint }}</span>
          </span>
        </button>
      </li>
    </ol>

    <div class="step-panel">
      <HypitStepReference v-if="wizard.stepId.value === 'reference'" :wizard="wizard" />
      <HypitStepTemplate v-else-if="wizard.stepId.value === 'template'" :wizard="wizard" />
      <HypitStepAssets v-else-if="wizard.stepId.value === 'assets'" :wizard="wizard" />
      <HypitStepReplace v-else-if="wizard.stepId.value === 'replace'" :wizard="wizard" />
      <HypitStepPreview v-else-if="wizard.stepId.value === 'preview'" :wizard="wizard" />
      <HypitStepResult v-else-if="wizard.stepId.value === 'result'" :wizard="wizard" @switch-quick="emit('switch-quick')" />
      <!-- 出片前费用告知（P4）：拿不到价格时组件自身不渲染，这里不需要额外兜底 -->
      <HypitCostNotice
        v-if="wizard.stepId.value === 'preview'"
        :estimate="wizard.costEstimate.value"
        :state="wizard.costState.value"
      />
    </div>

    <footer class="wizard-footer">
      <span v-if="wizard.advanceHint.value && !wizard.isResultStep.value" class="footer-hint" data-testid="hypit-advance-hint">
        {{ wizard.advanceHint.value }}
      </span>
      <span class="footer-spacer"></span>
      <button
        class="btn btn-secondary"
        type="button"
        data-testid="hypit-prev"
        :disabled="wizard.isFirstStep.value || wizard.submitting.value"
        @click="wizard.back()"
      >
        <ChevronLeft :size="14" />
        <span>上一步</span>
      </button>
      <button
        class="btn btn-primary"
        type="button"
        data-testid="hypit-next"
        :disabled="primaryDisabled"
        @click="onPrimary"
      >
        <Rocket v-if="wizard.stepId.value === 'preview'" :size="14" />
        <ChevronRight v-else-if="!wizard.isResultStep.value" :size="14" />
        <span>{{ primaryLabel }}</span>
      </button>
    </footer>
  </div>
</template>

<style scoped>
.hypit-wizard {
  display: flex;
  flex-direction: column;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

.stepper {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin: 0;
  padding: 4px;
  list-style: none;
  border-radius: var(--radius-md);
  background: var(--surface-muted);
  border: 1px solid var(--border-subtle);
}

.stepper-item {
  flex: 1 1 0;
  min-width: 132px;
}

.stepper-btn {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  padding: 6px 8px;
  text-align: left;
  font-family: inherit;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  cursor: pointer;
}

.stepper-btn:disabled {
  cursor: default;
}

.stepper-item.active .stepper-btn {
  background: var(--surface-card);
  box-shadow: var(--shadow-sm);
}

.stepper-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  flex-shrink: 0;
  border-radius: 50%;
  font-size: 10.5px;
  font-weight: 700;
  background: var(--surface-card);
  color: var(--text-muted);
  border: 1px solid var(--border);
}

.stepper-item.active .stepper-index {
  background: var(--brand);
  color: #ffffff;
  border-color: var(--brand);
}

.stepper-item.done .stepper-index {
  background: var(--success);
  color: #ffffff;
  border-color: var(--success);
}

.stepper-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.stepper-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-sub);
  white-space: nowrap;
}

.stepper-item.active .stepper-title,
.stepper-item.done .stepper-title {
  color: var(--text-hero);
}

.stepper-hint {
  font-size: 10.5px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.step-panel {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 16px;
  border-radius: var(--radius-card);
  background: var(--surface-card);
  border: 1px solid var(--border);
}

.wizard-footer {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-top: 4px;
}

.footer-hint {
  font-size: 11.5px;
  color: var(--warning-text);
}

.footer-spacer {
  flex: 1;
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 14px;
  font-family: inherit;
  font-size: 12.5px;
  font-weight: 600;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  cursor: pointer;
}

.btn-primary {
  background: var(--brand);
  border-color: var(--brand);
  color: #ffffff;
}

.btn-secondary {
  background: var(--surface-muted);
  color: var(--text-title);
}

.btn:disabled {
  opacity: 0.55;
  cursor: default;
}
</style>
