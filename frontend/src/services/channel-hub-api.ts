import type {
  ChannelAssignment,
  ChannelHubState,
  ChannelModelItem,
  ModelProbeResult,
  PluginInspectResult,
  PullModelsResult,
} from '@/types/channel-hub';

function apiOrigin(): string {
  const boot = window.__JIURI_BOOTSTRAP__;
  if (boot?.apiBaseUrl) return boot.apiBaseUrl.replace(/\/+$/, '');
  return window.location.origin;
}

function authHeaders(): Record<string, string> {
  const token = window.__JIURI_BOOTSTRAP__?.sessionToken || '';
  return {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}

async function req<T>(path: string, init: RequestInit = {}, timeoutMs = 30000): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${apiOrigin()}/api/v1/channel-hub${path}`, {
      ...init,
      headers: { ...authHeaders(), ...(init.headers as Record<string, string> | undefined) },
      signal: controller.signal,
    });
    const text = await res.text();
    let data: any = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = null; }
    if (!res.ok) {
      const msg = data?.detail?.message || data?.error?.message || data?.detail || `请求失败 HTTP ${res.status}`;
      const err = new Error(String(msg)) as Error & { issues?: Array<{ path: string; message: string }> };
      if (Array.isArray(data?.detail?.issues)) err.issues = data.detail.issues;
      throw err;
    }
    return data as T;
  } finally {
    clearTimeout(timer);
  }
}

export const channelHubApi = {
  getState: () => req<ChannelHubState>('/state'),

  createChannel: (payload: {
    key?: string;
    name: string;
    base_url: string;
    api_key?: string;
    secret_key?: string;
    headers?: Record<string, string>;
    rate_limit?: { rps: number | null; max_concurrency: number | null; max_running: number | null };
    enabled?: boolean;
  }) => req<ChannelHubState>('/channels', { method: 'POST', body: JSON.stringify(payload) }),

  updateChannel: (key: string, payload: {
    name?: string;
    base_url?: string;
    api_key?: string;
    clear_api_key?: boolean;
    secret_key?: string;
    clear_secret_key?: boolean;
    headers?: Record<string, string>;
    rate_limit?: { rps: number | null; max_concurrency: number | null; max_running: number | null };
    enabled?: boolean;
  }) => req<ChannelHubState>(`/channels/${encodeURIComponent(key)}`, { method: 'PUT', body: JSON.stringify(payload) }),

  deleteChannel: (key: string, force = false) =>
    req<ChannelHubState>(`/channels/${encodeURIComponent(key)}${force ? '?force=true' : ''}`, { method: 'DELETE' }),

  pullModels: (channelKey: string) =>
    req<PullModelsResult>(`/channels/${encodeURIComponent(channelKey)}/pull-models`, { method: 'POST' }, 35000),

  importModels: (channelKey: string, ids: string[]) =>
    req<ChannelHubState & { created: Array<{ key: string; upstream_model: string }>; skipped: string[] }>(
      `/channels/${encodeURIComponent(channelKey)}/models/import`,
      { method: 'POST', body: JSON.stringify({ ids }) },
    ),

  createModel: (payload: Partial<ChannelModelItem>) =>
    req<ChannelHubState>('/models', { method: 'POST', body: JSON.stringify(payload) }),

  updateModel: (modelKey: string, payload: Partial<ChannelModelItem>) =>
    req<ChannelHubState>(`/models/${encodeURIComponent(modelKey)}`, { method: 'PUT', body: JSON.stringify(payload) }),

  deleteModel: (modelKey: string) =>
    req<ChannelHubState>(`/models/${encodeURIComponent(modelKey)}`, { method: 'DELETE' }),

  testModelDraft: (payload: Partial<ChannelModelItem> & { dry_run?: boolean; prompt?: string }) =>
    req<ModelProbeResult>('/models/test-draft', { method: 'POST', body: JSON.stringify(payload) }, 45000),

  updateAssignments: (assignments: Record<string, ChannelAssignment>) =>
    req<ChannelHubState>('/assignments', { method: 'PUT', body: JSON.stringify({ assignments }) }),

  inspectPlugin: (code: string) =>
    req<PluginInspectResult>('/plugins/inspect', { method: 'POST', body: JSON.stringify({ code }) }),

  uploadPlugin: (code: string) =>
    req<ChannelHubState & { key: string; version: string }>('/plugins', { method: 'POST', body: JSON.stringify({ code }) }),

  togglePlugin: (pluginKey: string, enabled: boolean) =>
    req<ChannelHubState>(`/plugins/${encodeURIComponent(pluginKey)}/toggle`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),

  deletePlugin: (pluginKey: string) =>
    req<ChannelHubState>(`/plugins/${encodeURIComponent(pluginKey)}`, { method: 'DELETE' }),
};
