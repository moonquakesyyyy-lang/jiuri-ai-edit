<script setup lang="ts">
/**
 * 出片前的费用告知（P4）。
 *
 * 三态：
 * - `loading`：一行灰字「正在估算费用…」（不闪大块骨架，免得用户以为卡住）
 * - `ready`：`本次出片：¥0.00（全程本地渲染，不产生云服务费用）`
 * - `unavailable`（接口 404 / 超时 / 报错）：**整块不渲染**，不报红、不阻塞出片
 *
 * 样式口径：零费用不是风险，用中性/安全色，不用警告色；只有真的要收钱才用提示色。
 */
import { computed } from 'vue';
import { Wallet, Loader2, ShieldCheck, Receipt } from 'lucide-vue-next';
import type { HypitCostEstimateResponse } from '@/types/api';
import { hypitCostHasBreakdown, hypitCostNote, hypitCostText, hypitNeedsPayment } from './hypit-cost';

const props = withDefaults(
  defineProps<{
    estimate: HypitCostEstimateResponse | null;
    state: 'idle' | 'loading' | 'ready' | 'unavailable';
    /** 紧凑模式：出片按钮旁只放金额，不放明细 */
    compact?: boolean;
  }>(),
  { compact: false },
);

const amountText = computed(() => hypitCostText(props.estimate));
const needsPayment = computed(() => hypitNeedsPayment(props.estimate));
const note = computed(() => hypitCostNote(props.estimate));
const hasBreakdown = computed(() => hypitCostHasBreakdown(props.estimate) && !props.compact);
</script>

<template>
  <!-- 拿不到价格就什么都不显示：费用预估不是出片的前置条件 -->
  <div v-if="state === 'ready' && estimate" class="cost-notice" data-testid="hypit-cost-notice">
    <div class="cost-main" :class="{ paid: needsPayment }">
      <Wallet :size="14" class="cost-icon" />
      <span class="cost-label">本次出片：</span>
      <strong class="cost-amount" data-testid="hypit-cost-amount">{{ amountText }}</strong>
      <span v-if="needsPayment" class="cost-flag warn" data-testid="hypit-cost-flag">需要付费</span>
      <span v-else class="cost-flag safe" data-testid="hypit-cost-flag">
        <ShieldCheck :size="12" />
        零费用
      </span>
    </div>
    <p class="cost-note" data-testid="hypit-cost-note">{{ note }}</p>

    <details v-if="hasBreakdown" class="cost-breakdown">
      <summary class="breakdown-summary">
        <Receipt :size="12" />
        <span>费用明细</span>
      </summary>
      <ul class="breakdown-list">
        <li v-for="(row, i) in estimate.breakdown" :key="`${row.item}-${i}`" class="breakdown-row">
          <span class="breakdown-item">{{ row.item }}</span>
          <span class="breakdown-cost" :class="{ zero: !Number(row.cost) }">
            {{ Number(row.cost) ? '' : '不计费' }}
          </span>
        </li>
      </ul>
      <p v-if="estimate.paid_providers.length === 0" class="breakdown-hint">
        本单没有调用任何付费生成模型。
      </p>
    </details>
  </div>

  <div v-else-if="state === 'loading' && !compact" class="cost-loading" data-testid="hypit-cost-loading">
    <Loader2 :size="12" class="spin-anim" />
    <span>正在估算费用…</span>
  </div>
</template>

<style scoped>
.cost-notice {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--surface-muted);
  border: 1px solid var(--border-subtle);
}

.cost-main {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-body);
}

.cost-main.paid {
  color: var(--text-title);
}

.cost-icon {
  color: var(--text-muted);
  flex-shrink: 0;
}

.cost-label {
  color: var(--text-sub);
}

.cost-amount {
  font-size: 15px;
  font-weight: 700;
  color: var(--text-hero);
  font-variant-numeric: tabular-nums;
}

.cost-main.paid .cost-amount {
  color: var(--warning-text);
}

.cost-flag {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.cost-flag.safe {
  color: var(--success);
  background: color-mix(in srgb, var(--success) 12%, transparent);
}

.cost-flag.warn {
  color: var(--warning-text);
  background: color-mix(in srgb, var(--warning) 16%, transparent);
}

.cost-note {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-muted);
}

.cost-breakdown {
  margin-top: 2px;
}

.breakdown-summary {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--text-sub);
  cursor: pointer;
  user-select: none;
}

.breakdown-list {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.breakdown-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 11.5px;
  color: var(--text-sub);
}

.breakdown-cost {
  font-variant-numeric: tabular-nums;
  color: var(--text-body);
}

.breakdown-cost.zero {
  color: var(--success);
}

.breakdown-hint {
  margin: 6px 0 0;
  font-size: 11px;
  color: var(--text-muted);
}

.cost-loading {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: var(--text-muted);
}
</style>
