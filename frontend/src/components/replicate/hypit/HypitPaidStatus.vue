<script setup lang="ts">
/**
 * 设置页「付费生成模型」只读状态（P4）。
 *
 * 设计要求（任务书 P4 + 现状诚实版）：
 * - 现在没有任何付费 Provider 的真实凭据，所以这里是**只读**展示，开关固定 `disabled`；
 *   放一个能点却没反应的假开关比不放开，点出来的期望没人兑现。
 * - `items` 为空不渲染空表格，只显示 `reason`。
 * - 接口 404 / 超时：显示「状态未知」+ 中性说明，不报红、不影响其它设置项。
 */
import { computed, onMounted, ref } from 'vue';
import { Wallet, Lock, Loader2, CheckCircle2 } from 'lucide-vue-next';
import { apiClient } from '@/services/api-client';
import type { HypitProvidersResponse } from '@/types/api';

const props = defineProps<{
  /** 单测可以直接塞结论，跳过请求 */
  providers?: HypitProvidersResponse | null;
}>();

const providers = ref<HypitProvidersResponse | null>(props.providers ?? null);
const state = ref<'idle' | 'loading' | 'ready' | 'unavailable'>(props.providers ? 'ready' : 'idle');

const enabled = computed(() => providers.value?.enabled === true);
const items = computed(() => providers.value?.items ?? []);
const reason = computed(() => {
  const own = (providers.value?.reason || '').trim();
  if (own) return own;
  return enabled.value
    ? '已配置云端生成模型凭据，出片前会先给出预估费用。'
    : '未配置云端生成模型凭据；当前出片走纯本地渲染，零费用。';
});

const loadErrorReason = '读不到付费能力状态（接口未就绪）；出片仍然走纯本地渲染，零费用。';

async function load(): Promise<void> {
  if (props.providers) {
    providers.value = props.providers;
    state.value = 'ready';
    return;
  }
  state.value = 'loading';
  try {
    providers.value = await apiClient.getHypitProviders();
    state.value = 'ready';
  } catch (err) {
    // 老后端还没有这个接口：不报错，只把状态标成「未知」
    console.warn('[Hypit] 付费能力状态读取失败（不影响出片）:', err);
    providers.value = null;
    state.value = 'unavailable';
  }
}

onMounted(() => {
  if (!props.providers) void load();
});
</script>

<template>
  <div class="paid-status" data-testid="hypit-paid-status">
    <div class="status-row">
      <div class="status-label">
        <Wallet :size="15" class="label-icon" />
        <span>付费生成模型</span>
      </div>

      <div class="status-value">
        <span
          v-if="state === 'loading'"
          class="badge unknown"
          data-testid="hypit-paid-state"
        >
          <Loader2 :size="12" class="spin-anim" />
          读取中…
        </span>
        <span
          v-else-if="state === 'unavailable'"
          class="badge unknown"
          data-testid="hypit-paid-state"
        >状态未知</span>
        <span
          v-else
          class="badge"
          :class="enabled ? 'on' : 'off'"
          data-testid="hypit-paid-state"
        >
          <CheckCircle2 v-if="enabled" :size="12" />
          {{ enabled ? '已启用' : '未启用' }}
        </span>

        <!-- 只读开关：固定禁用，避免点出一个没有后端的假能力 -->
        <button
          type="button"
          role="switch"
          class="switch"
          :aria-checked="enabled ? 'true' : 'false'"
          :disabled="true"
          :title="enabled ? '已启用（在后端配置凭据后才生效）' : '未启用：还没有配置云端生成模型凭据'"
          data-testid="hypit-paid-switch"
        >
          <span class="knob"></span>
        </button>
      </div>
    </div>

    <p class="reason" data-testid="hypit-paid-reason">
      {{ state === 'unavailable' ? loadErrorReason : reason }}
    </p>

    <!-- items 为空时不渲染空列表 -->
    <ul v-if="items.length > 0" class="provider-list" data-testid="hypit-paid-providers">
      <li v-for="p in items" :key="p.id" class="provider-row">
        <span class="provider-name">{{ p.name }}</span>
        <span class="provider-state" :class="{ on: p.enabled && p.configured }">
          {{ p.enabled && p.configured ? '已启用' : p.configured ? '已配置未启用' : '未配置' }}
        </span>
        <span v-if="p.cost_hint" class="provider-hint">{{ p.cost_hint }}</span>
      </li>
    </ul>

    <p v-else class="empty-hint" data-testid="hypit-paid-empty">
      <Lock :size="12" />
      <span>没有可选的付费生成模型，出片不需要任何云服务凭据。</span>
    </p>
  </div>
</template>

<style scoped>
.paid-status {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.status-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.status-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-title);
}

.label-icon {
  color: var(--text-muted);
}

.status-value {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.badge.off {
  color: var(--text-sub);
  background: var(--surface-muted);
  border: 1px solid var(--border-subtle);
}

.badge.on {
  color: var(--success);
  background: color-mix(in srgb, var(--success) 12%, transparent);
}

.badge.unknown {
  color: var(--text-muted);
  background: var(--surface-muted);
  border: 1px dashed var(--border);
}

.switch {
  position: relative;
  width: 34px;
  height: 18px;
  flex-shrink: 0;
  padding: 0;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface-muted);
  cursor: not-allowed;
  opacity: 0.6;
}

.switch[aria-checked='true'] {
  background: var(--success);
  border-color: var(--success);
}

.knob {
  position: absolute;
  top: 1px;
  left: 1px;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--surface-card);
  box-shadow: var(--shadow-sm);
}

.switch[aria-checked='true'] .knob {
  left: auto;
  right: 1px;
}

.reason {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--text-sub);
}

.provider-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.provider-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--surface-muted);
  font-size: 11.5px;
}

.provider-name {
  font-weight: 600;
  color: var(--text-title);
}

.provider-state {
  color: var(--text-muted);
}

.provider-state.on {
  color: var(--success);
}

.provider-hint {
  color: var(--text-muted);
}

.empty-hint {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin: 0;
  font-size: 11px;
  color: var(--text-muted);
}
</style>
