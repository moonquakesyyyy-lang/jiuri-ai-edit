/**
 * P4：出片费用展示的纯函数（不碰接口、不碰组件，方便单测）。
 *
 * 原则：
 * - **金额只认后端** `total`，这里只做格式化，不写死 0、不做任何推算；
 * - 币种不认识的就不猜，原样带符号（例如后端以后给 USD 也不会显示成 ¥）。
 */
import type { HypitCostEstimateResponse } from '@/types/api';

/** 0 元档的统一说明（后端没给 `note` 时兜底，别让用户以为「免费」是界面写死的） */
export const HYPIT_ZERO_COST_NOTE = '本次出片全程本地渲染，不产生云服务费用';

const CURRENCY_SYMBOL: Record<string, string> = {
  CNY: '¥',
  RMB: '¥',
  USD: '$',
};

/** `12.5` → `¥12.50`；未知币种 → `CNY 12.50` 这种不误导的写法 */
export function formatHypitMoney(amount: number | null | undefined, currency = 'CNY'): string {
  const value = Number.isFinite(Number(amount)) ? Number(amount) : 0;
  const symbol = CURRENCY_SYMBOL[(currency || 'CNY').toUpperCase()];
  const fixed = value.toFixed(2);
  return symbol ? `${symbol}${fixed}` : `${currency || 'CNY'} ${fixed}`;
}

/**
 * 这一单是否必须「先报价再放行」：
 * 只有后端明确说 `billable=true` **且**金额大于 0 才拦一次。
 * （`billable=true` 但 total=0 属于后端口径异常，按零费用处理，不折腾用户。）
 */
export function hypitNeedsPayment(estimate: HypitCostEstimateResponse | null): boolean {
  if (!estimate) return false;
  if (estimate.billable !== true) return false;
  return Number(estimate.total) > 0;
}

/** 金额文本，例：`¥0.00` */
export function hypitCostText(estimate: HypitCostEstimateResponse | null): string {
  if (!estimate) return '';
  return formatHypitMoney(estimate.total, estimate.currency);
}

/** 一句话说明：零费用用后端 note，收费时用「预计费用，实际以账单为准」 */
export function hypitCostNote(estimate: HypitCostEstimateResponse | null): string {
  if (!estimate) return '';
  const note = (estimate.note || '').trim();
  if (note) return note;
  return hypitNeedsPayment(estimate) ? '预计费用，实际以账单为准' : HYPIT_ZERO_COST_NOTE;
}

/** 明细里是否有任何非零项（用于决定要不要展开「明细」） */
export function hypitCostHasBreakdown(estimate: HypitCostEstimateResponse | null): boolean {
  if (!estimate) return false;
  return Array.isArray(estimate.breakdown) && estimate.breakdown.length > 0;
}
