import type { ChannelModelKind, ModelCapabilities, ModelPricing } from '@/types/channel-hub';

export const MODEL_KIND_OPTIONS: Array<{
  id: Exclude<ChannelModelKind, ''>;
  label: string;
  shortDesc: string;
}> = [
  { id: 'text', label: '文本', shortDesc: '文案、脚本与翻译' },
  { id: 'image', label: '图片', shortDesc: '文生图与图生图' },
  { id: 'video', label: '视频', shortDesc: '文生 / 图生 / 参考生视频' },
  { id: 'audio', label: '音频', shortDesc: '配音、音色与音乐' },
  { id: 'agent', label: 'Agent', shortDesc: '对话规划与多模态理解' },
];

export const VIDEO_OP_LABELS: Record<string, string> = {
  t2v: '文生视频',
  i2v: '图生视频',
  omni: '全能参考',
};

export const IMAGE_OP_LABELS: Record<string, string> = {
  t2i: '文生图',
  i2i: '图生图',
};

export function createDefaultCapabilities(kind: ChannelModelKind): ModelCapabilities {
  if (kind === 'video') {
    return {
      ops: ['t2v', 'i2v', 'omni'],
      refs: {
        image: { on: true, max: 4, max_mb: 10 },
        audio: { on: true, max: 1, max_mb: 15 },
        video: { on: true, max: 1, max_mb: 100 },
      },
      prompt: { max_length: 2000 },
      params: {
        ratio: { type: 'enum', label: '比例', open: true, options: ['Auto', '16:9', '9:16', '4:3', '3:4', '1:1'], default: '16:9' },
        resolution: { type: 'enum', label: '清晰度', open: true, options: ['720P', '1080P', '4K'], default: '720P', spec: true },
        duration: { type: 'number', label: '视频时长', open: true, min: 4, max: 15, step: 1, default: 5, unit: '秒' },
        audio: { type: 'boolean', label: '生成音频', open: true, default: true, spec: true },
        count: { type: 'enum', label: '生成数量', open: true, options: [1, 2, 4], default: 1, fanout: true, unit: '个' },
      },
    };
  }
  if (kind === 'image') {
    return {
      ops: ['t2i', 'i2i'],
      refs: {
        image: { on: true, max: 4, max_mb: 10 },
        audio: { on: false, max: 0, max_mb: 0 },
        video: { on: false, max: 0, max_mb: 0 },
      },
      prompt: { max_length: 1500 },
      params: {
        ratio: { type: 'enum', label: '比例', open: true, options: ['Auto', '1:1', '16:9', '9:16', '4:3', '3:4'], default: '1:1' },
        resolution: { type: 'enum', label: '清晰度', open: true, options: ['1K', '2K', '4K'], default: '1K', spec: true },
        count: { type: 'enum', label: '生成数量', open: true, options: [1, 2, 4], default: 1, fanout: true, unit: '张' },
      },
    };
  }
  if (kind === 'audio') {
    return {
      refs: {
        image: { on: false, max: 0, max_mb: 0 },
        audio: { on: true, max: 1, max_mb: 15 },
        video: { on: false, max: 0, max_mb: 0 },
      },
      prompt: { max_length: 2000 },
      params: {},
    };
  }
  if (kind === 'text' || kind === 'agent') {
    return {
      prompt: { max_length: 32000 },
      context: { window: 128000, output: 8192 },
      system: '',
      vision: kind === 'agent',
      video: false,
      params: {},
    };
  }
  return { prompt: { max_length: 2000 }, params: {} };
}

export function createDefaultPricing(kind: ChannelModelKind): ModelPricing {
  if (kind === 'video') {
    return { billing: 'per_second', currency: 'CNY', unit: 0, per_second: 0, tiers: [] };
  }
  if (kind === 'text' || kind === 'agent') {
    return { billing: 'token', currency: 'CNY', token_in: 0, token_out: 0, tiers: [] };
  }
  return { billing: 'per_call', currency: 'CNY', unit: 0, tiers: [] };
}

export function formatPricingPreview(pricing: ModelPricing | undefined, caps: ModelCapabilities | undefined): string {
  if (!pricing) return '未设单价';
  const unitLabel = pricing.currency === 'PTS' ? '积分' : '元';
  if (pricing.billing === 'per_second') {
    const rate = Number(pricing.per_second || 0);
    if (!rate) return '未设单价';
    const dur = Number(caps?.params?.duration?.default || 5);
    const total = +(rate * dur).toFixed(2);
    return pricing.currency === 'PTS' ? `${total} 积分 / ${dur}s` : `¥${total} / ${dur}s`;
  }
  if (pricing.billing === 'token') {
    const pin = Number(pricing.token_in || 0);
    const pout = Number(pricing.token_out || 0);
    if (!pin && !pout) return '未设单价';
    return pricing.currency === 'PTS' ? `${pin}/${pout} 积分/M` : `¥${pin}/${pout} /M`;
  }
  const u = Number(pricing.unit || 0);
  if (!u) return '未设单价';
  return pricing.currency === 'PTS' ? `${u} ${unitLabel}` : `¥${u} / 次`;
}

export function formatAuthBadge(auth?: { type?: string; name?: string }): string {
  switch (auth?.type) {
    case 'bearer': return 'Bearer 令牌';
    case 'header': return `请求头 (${auth.name || 'X-Api-Key'})`;
    case 'query': return `查询参数 (${auth.name || 'apiKey'})`;
    case 'custom': return '自定义签名 (AK/SK)';
    case 'none': return '免鉴权';
    default: return 'Bearer';
  }
}
