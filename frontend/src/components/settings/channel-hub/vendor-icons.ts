export interface VendorMeta {
  slug: string;
  label: string;
  bg: string;
  fg: string;
  accent: string;
  glyph: string;
}

/**
 * 主流 AI 模型厂商徽标元数据（全本地零外链，支持首字优雅兜底）。
 */
export const VENDOR_CATALOG: readonly VendorMeta[] = [
  { slug: 'doubao', label: '豆包 / 火山方舟', bg: 'linear-gradient(135deg, #2563eb 0%, #06b6d4 52%, #a855f7 100%)', fg: '#ffffff', accent: '#2563eb', glyph: '豆' },
  { slug: 'volcengine', label: '火山引擎', bg: 'linear-gradient(135deg, #1d4ed8 0%, #3b82f6 100%)', fg: '#ffffff', accent: '#1d4ed8', glyph: 'V' },
  { slug: 'openai', label: 'OpenAI', bg: 'linear-gradient(135deg, #111827 0%, #374151 100%)', fg: '#ffffff', accent: '#111827', glyph: 'OA' },
  { slug: 'sora', label: 'Sora', bg: 'linear-gradient(135deg, #0f172a 0%, #38bdf8 100%)', fg: '#ffffff', accent: '#0284c7', glyph: 'S' },
  { slug: 'anthropic', label: 'Anthropic / Claude', bg: 'linear-gradient(135deg, #d97757 0%, #b45309 100%)', fg: '#ffffff', accent: '#c2410c', glyph: 'C' },
  { slug: 'google', label: 'Google / Gemini / Veo', bg: 'linear-gradient(135deg, #2563eb 0%, #8b5cf6 55%, #ec4899 100%)', fg: '#ffffff', accent: '#4f46e5', glyph: 'G' },
  { slug: 'kling', label: '可灵 Kling', bg: 'linear-gradient(135deg, #059669 0%, #10b981 55%, #34d399 100%)', fg: '#ffffff', accent: '#059669', glyph: 'K' },
  { slug: 'jimeng', label: '即梦 Jimeng', bg: 'linear-gradient(135deg, #0ea5e9 0%, #6366f1 100%)', fg: '#ffffff', accent: '#4f46e5', glyph: '梦' },
  { slug: 'vidu', label: 'Vidu', bg: 'linear-gradient(135deg, #0284c7 0%, #2dd4bf 100%)', fg: '#ffffff', accent: '#0284c7', glyph: 'Vi' },
  { slug: 'hailuo', label: '海螺 / MiniMax', bg: 'linear-gradient(135deg, #f97316 0%, #ec4899 100%)', fg: '#ffffff', accent: '#ea580c', glyph: 'M' },
  { slug: 'minimax', label: 'MiniMax', bg: 'linear-gradient(135deg, #ea580c 0%, #f43f5e 100%)', fg: '#ffffff', accent: '#e11d48', glyph: 'M' },
  { slug: 'qwen', label: '通义 / 阿里百炼', bg: 'linear-gradient(135deg, #6366f1 0%, #8b5cf6 100%)', fg: '#ffffff', accent: '#6366f1', glyph: '通' },
  { slug: 'alibaba', label: '阿里云百炼', bg: 'linear-gradient(135deg, #ff6a00 0%, #f59e0b 100%)', fg: '#ffffff', accent: '#ea580c', glyph: '阿' },
  { slug: 'deepseek', label: 'DeepSeek', bg: 'linear-gradient(135deg, #2563eb 0%, #60a5fa 100%)', fg: '#ffffff', accent: '#2563eb', glyph: 'DS' },
  { slug: 'xai', label: 'xAI / Grok', bg: 'linear-gradient(135deg, #18181b 0%, #52525b 100%)', fg: '#ffffff', accent: '#18181b', glyph: 'X' },
  { slug: 'sunoapi', label: 'Suno 音乐', bg: 'linear-gradient(135deg, #f59e0b 0%, #ef4444 100%)', fg: '#ffffff', accent: '#d97706', glyph: '♪' },
  { slug: 'incho', label: '音潮 Incho', bg: 'linear-gradient(135deg, #7c3aed 0%, #ec4899 100%)', fg: '#ffffff', accent: '#7c3aed', glyph: '音' },
  { slug: 'crun', label: 'Crun 聚合站', bg: 'linear-gradient(135deg, #c65e23 0%, #f59e0b 100%)', fg: '#ffffff', accent: '#c65e23', glyph: 'Cr' },
  { slug: 'new-api', label: 'New API 网关', bg: 'linear-gradient(135deg, #0f766e 0%, #14b8a6 100%)', fg: '#ffffff', accent: '#0f766e', glyph: 'N' },
  { slug: 'zhipu', label: '智谱 GLM', bg: 'linear-gradient(135deg, #1d4ed8 0%, #06b6d4 100%)', fg: '#ffffff', accent: '#1d4ed8', glyph: '智' },
  { slug: 'kimi', label: '月之暗面 Kimi', bg: 'linear-gradient(135deg, #0f172a 0%, #334155 100%)', fg: '#ffffff', accent: '#0f172a', glyph: 'Ki' },
  { slug: 'agnes', label: 'Agnes', bg: 'linear-gradient(135deg, #9333ea 0%, #f43f5e 100%)', fg: '#ffffff', accent: '#9333ea', glyph: 'Ag' },
] as const;

const VENDOR_MAP = new Map<string, VendorMeta>(VENDOR_CATALOG.map((item) => [item.slug, item]));

export function resolveVendorMeta(slug?: string, fallbackName?: string): VendorMeta {
  const key = (slug || '').trim().toLowerCase();
  const hit = VENDOR_MAP.get(key);
  if (hit) return hit;
  const char = (fallbackName || slug || 'M').trim().slice(0, 1).toUpperCase() || 'M';
  return {
    slug: key || 'custom',
    label: slug || '通用模型',
    bg: 'linear-gradient(135deg, #64748b 0%, #94a3b8 100%)',
    fg: '#ffffff',
    accent: '#475569',
    glyph: char,
  };
}
