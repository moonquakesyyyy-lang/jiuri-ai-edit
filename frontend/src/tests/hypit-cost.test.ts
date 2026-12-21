/**
 * P4 费用展示单测。
 *
 * 守三条：
 * 1. 金额只认后端 `total`，前端不写死、不推算（以后真接入付费 Provider 要能显示真价）
 * 2. 只有「后端说收费 且 金额大于 0」才进入两段式确认，零费用不算风险
 * 3. 拿不到价格时**整块不渲染**，不报错、不阻塞出片——费用预估不能变成新的单点故障
 */
import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';

import HypitCostNotice from '@/components/replicate/hypit/HypitCostNotice.vue';
import {
  HYPIT_ZERO_COST_NOTE,
  formatHypitMoney,
  hypitCostHasBreakdown,
  hypitCostNote,
  hypitCostText,
  hypitNeedsPayment,
} from '@/components/replicate/hypit/hypit-cost';
import type { HypitCostEstimateResponse } from '@/types/api';

function estimate(over: Partial<HypitCostEstimateResponse> = {}): HypitCostEstimateResponse {
  return {
    currency: 'CNY',
    total: 0,
    billable: false,
    breakdown: [
      { item: '画面渲染（本地 rasterize）', cost: 0, kind: 'local' },
      { item: '音轨合成与封装（本地 mux）', cost: 0, kind: 'local' },
    ],
    paid_providers: [],
    note: HYPIT_ZERO_COST_NOTE,
    ...over,
  };
}

describe('费用格式化', () => {
  it('人民币用 ¥ 并固定两位小数', () => {
    expect(formatHypitMoney(0, 'CNY')).toBe('¥0.00');
    expect(formatHypitMoney(12.5, 'CNY')).toBe('¥12.50');
    expect(formatHypitMoney(12.567, 'CNY')).toBe('¥12.57');
  });

  it('美元用 $', () => {
    expect(formatHypitMoney(3, 'USD')).toBe('$3.00');
  });

  it('不认识的币种不猜符号，原样带币种', () => {
    expect(formatHypitMoney(9.9, 'EUR')).toBe('EUR 9.90');
  });

  it('非法金额按 0 处理，不显示 NaN', () => {
    expect(formatHypitMoney(null, 'CNY')).toBe('¥0.00');
    expect(formatHypitMoney(undefined, 'CNY')).toBe('¥0.00');
    expect(formatHypitMoney(Number.NaN, 'CNY')).toBe('¥0.00');
  });
});

describe('是否必须先付费', () => {
  it('零费用不进两段式', () => {
    expect(hypitNeedsPayment(estimate())).toBe(false);
  });

  it('billable 且大于 0 才拦一次', () => {
    expect(hypitNeedsPayment(estimate({ billable: true, total: 12.5 }))).toBe(true);
  });

  it('billable=true 但 total=0 按零费用处理（后端口径异常不折腾用户）', () => {
    expect(hypitNeedsPayment(estimate({ billable: true, total: 0 }))).toBe(false);
  });

  it('没有预估就不是付费单', () => {
    expect(hypitNeedsPayment(null)).toBe(false);
  });
});

describe('文案', () => {
  it('金额文本来自后端 total', () => {
    expect(hypitCostText(estimate())).toBe('¥0.00');
    expect(hypitCostText(estimate({ total: 8, billable: true }))).toBe('¥8.00');
    expect(hypitCostText(null)).toBe('');
  });

  it('优先用后端 note，后端没说才兜底', () => {
    expect(hypitCostNote(estimate({ note: '自定义说明' }))).toBe('自定义说明');
    expect(hypitCostNote(estimate({ note: '' }))).toBe(HYPIT_ZERO_COST_NOTE);
    expect(hypitCostNote(estimate({ note: '', billable: true, total: 5 })))
      .toBe('预计费用，实际以账单为准');
  });

  it('明细为空时不展开', () => {
    expect(hypitCostHasBreakdown(estimate())).toBe(true);
    expect(hypitCostHasBreakdown(estimate({ breakdown: [] }))).toBe(false);
    expect(hypitCostHasBreakdown(null)).toBe(false);
  });
});

describe('HypitCostNotice', () => {
  it('零费用：显示 ¥0.00 与「零费用」，不出现付费字样', () => {
    const wrapper = mount(HypitCostNotice, {
      props: { estimate: estimate(), state: 'ready' },
    });
    expect(wrapper.get('[data-testid="hypit-cost-amount"]').text()).toBe('¥0.00');
    const flag = wrapper.get('[data-testid="hypit-cost-flag"]').text();
    expect(flag).toContain('零费用');
    expect(wrapper.text()).not.toContain('需要付费');
    expect(wrapper.get('[data-testid="hypit-cost-note"]').text()).toContain('不产生云服务费用');
  });

  it('收费：显示金额与「需要付费」标记', () => {
    const wrapper = mount(HypitCostNotice, {
      props: {
        estimate: estimate({ billable: true, total: 12.5, paid_providers: ['seedream'] }),
        state: 'ready',
      },
    });
    expect(wrapper.get('[data-testid="hypit-cost-amount"]').text()).toBe('¥12.50');
    expect(wrapper.get('[data-testid="hypit-cost-flag"]').text()).toContain('需要付费');
  });

  it('接口不可用：整块不渲染，也不报错', () => {
    const wrapper = mount(HypitCostNotice, {
      props: { estimate: null, state: 'unavailable' },
    });
    expect(wrapper.find('[data-testid="hypit-cost-notice"]').exists()).toBe(false);
    expect(wrapper.text().trim()).toBe('');
  });

  it('加载中：只在非紧凑模式显示一行提示', () => {
    const full = mount(HypitCostNotice, {
      props: { estimate: null, state: 'loading' },
    });
    expect(full.find('[data-testid="hypit-cost-loading"]').exists()).toBe(true);

    const compact = mount(HypitCostNotice, {
      props: { estimate: null, state: 'loading', compact: true },
    });
    expect(compact.find('[data-testid="hypit-cost-loading"]').exists()).toBe(false);
  });

  it('紧凑模式不展开明细', () => {
    const wrapper = mount(HypitCostNotice, {
      props: { estimate: estimate(), state: 'ready', compact: true },
    });
    expect(wrapper.find('details').exists()).toBe(false);
    expect(wrapper.get('[data-testid="hypit-cost-amount"]').text()).toBe('¥0.00');
  });
});
