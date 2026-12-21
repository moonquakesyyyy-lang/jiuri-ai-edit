<script setup lang="ts">
import { computed } from 'vue';
import type { CreationFlowStep } from '@/services/creation-project-api';

const props = defineProps<{ steps: CreationFlowStep[]; nextAction: string }>();
const completeCount = computed(() => props.steps.filter(step => step.state === 'complete').length);
const currentStep = computed(() => props.steps.find(step => step.state === 'running'
  || step.state === 'waiting_confirmation' || step.state === 'blocked')
  ?? props.steps.find(step => step.state !== 'complete') ?? null);
</script>

<template>
  <section class="flow-progress" data-testid="creation-flow-progress" :aria-valuenow="completeCount"
    :aria-valuemax="steps.length" role="progressbar" :aria-label="`已完成 ${completeCount} / ${steps.length} 步`">
    <div class="progress-track"><span :style="{ width: `${steps.length ? completeCount / steps.length * 100 : 0}%` }" /></div>
    <div class="progress-detail">
      <span data-testid="flow-progress-count">{{ completeCount }} / {{ steps.length }} 步已完成</span>
      <span v-if="currentStep" data-testid="flow-progress-current">当前：{{ currentStep.label }} · {{ currentStep.detail || currentStep.state }}</span>
      <span data-testid="flow-progress-next">下一步：{{ nextAction }}</span>
    </div>
  </section>
</template>

<style scoped>
.flow-progress { display: grid; gap: 7px; padding: 10px 0; }
.progress-track { height: 5px; overflow: hidden; border-radius: 3px; background: var(--surface-alt); }
.progress-track span { display: block; height: 100%; background: var(--brand); transition: width .2s ease; }
.progress-detail { display: flex; flex-wrap: wrap; gap: 6px 14px; color: var(--text-muted); font-size: 11px; }
</style>
