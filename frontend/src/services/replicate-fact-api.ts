export interface ProductFactCard {
  schema_version: number;
  product_name: string;
  brand: string;
  price_spec: string;
  audience: string;
  selling_points: string[];
  evidences: string[];
  custom_forbidden: string[];
  source_brands: string[];
  source_claims: string[];
}

export interface ScriptAuditIssue {
  kind: 'brand_leak' | 'prohibited_word' | 'unsupported_claim';
  severity: 'high' | 'medium';
  matched: string;
  start: number;
  end: number;
  suggestion: string;
}

export interface ScriptAuditResult {
  passed: boolean;
  score: number;
  summary: {
    total: number;
    high: number;
    medium: number;
    brand_leak: number;
    prohibited_word: number;
    unsupported_claim: number;
  };
  issues: ScriptAuditIssue[];
}

export interface VideoFormatterMeta {
  id: string;
  name: string;
  hint: string;
}

export interface FormattedVideoPrompt {
  formatter_id: string;
  prompt: string;
  negative_prompt: string;
  recommended_params: {
    ratio: string;
    duration: number;
    resolution: string;
  };
}

function apiOrigin(): string {
  const boot = window.__JIURI_BOOTSTRAP__;
  if (boot?.apiBaseUrl) return boot.apiBaseUrl.replace(/\/+$/, '');
  return window.location.origin;
}

function headers(): Record<string, string> {
  const token = window.__JIURI_BOOTSTRAP__?.sessionToken || '';
  return {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}

async function req<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${apiOrigin()}/api/v1/replicate/fact-kit${path}`, {
    ...init,
    headers: { ...headers(), ...(init.headers as Record<string, string> | undefined) },
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    throw new Error(data?.detail?.message || data?.error?.message || `请求失败 HTTP ${res.status}`);
  }
  return data as T;
}

export const replicateFactApi = {
  listFormatters: () => req<{ formatters: VideoFormatterMeta[] }>('/formatters'),

  extractCard: (payload: { raw_text: string; source_transcript?: string; known_source_brands?: string[] }) =>
    req<{ fact_card: ProductFactCard }>('/extract-card', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  auditScript: (scriptText: string, factCard: ProductFactCard) =>
    req<ScriptAuditResult>('/audit-script', {
      method: 'POST',
      body: JSON.stringify({ script_text: scriptText, fact_card: factCard }),
    }),

  formatVideoPrompt: (payload: {
    formatter_id: string;
    fact_card: ProductFactCard;
    shot: { shot_size?: string; camera_move?: string; visual: string; dialogue?: string; duration_sec?: number; ratio?: string };
  }) =>
    req<FormattedVideoPrompt>('/format-video-prompt', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};
