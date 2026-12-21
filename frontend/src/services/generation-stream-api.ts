import type {
  CanvasTargetProject,
  GenerationConversation,
  GenerationPluginJob,
  GenerationRecord,
  SendToCanvasItem,
  UploadedRefMedia,
} from '@/types/generation-stream';

function apiOrigin(): string {
  const boot = window.__JIURI_BOOTSTRAP__;
  if (boot?.apiBaseUrl) return boot.apiBaseUrl.replace(/\/+$/, '');
  return window.location.origin;
}

function authHeaders(json = true): Record<string, string> {
  const token = window.__JIURI_BOOTSTRAP__?.sessionToken || '';
  return {
    ...(json ? { 'Content-Type': 'application/json' } : {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}

export function resolveStreamMediaUrl(pathOrUrl: string | undefined): string {
  if (!pathOrUrl) return '';
  if (/^(https?:|data:|blob:)/i.test(pathOrUrl)) return pathOrUrl;
  return `${apiOrigin()}${pathOrUrl.startsWith('/') ? '' : '/'}${pathOrUrl}`;
}

async function req<T>(path: string, init: RequestInit = {}, timeoutMs = 30000): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const isForm = typeof FormData !== 'undefined' && init.body instanceof FormData;
  try {
    const res = await fetch(`${apiOrigin()}/api/v1/generation-stream${path}`, {
      ...init,
      headers: {
        ...authHeaders(!isForm),
        ...(init.headers as Record<string, string> | undefined),
      },
      signal: controller.signal,
    });
    const text = await res.text();
    let data: any = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = null; }
    if (!res.ok) {
      const msg = data?.detail?.message || data?.error?.message || data?.detail || `请求失败 HTTP ${res.status}`;
      throw new Error(String(msg));
    }
    return data as T;
  } finally {
    clearTimeout(timer);
  }
}

export const generationStreamApi = {
  listConversations: (limit = 60) =>
    req<{ conversations: GenerationConversation[] }>(`/conversations?limit=${limit}`),

  renameConversation: (conversationId: string, title: string) =>
    req<{ conversation_id: string; title: string; updated_at: string }>(
      `/conversations/${encodeURIComponent(conversationId)}`,
      { method: 'PATCH', body: JSON.stringify({ title }) },
    ),

  deleteConversation: (conversationId: string) =>
    req<{ deleted: string }>(
      `/conversations/${encodeURIComponent(conversationId)}`,
      { method: 'DELETE' },
    ),

  listRecords: (conversationId: string) =>
    req<{ conversation: GenerationConversation; records: GenerationRecord[] }>(
      `/conversations/${encodeURIComponent(conversationId)}/records`,
    ),

  createRecord: (
    conversationId: string,
    payload: {
      model_key: string;
      prompt: string;
      params: Record<string, any>;
      references: { images: string[]; videos: string[]; audios: string[] };
      count: number;
      title?: string;
    },
    idempotencyKey?: string,
  ) =>
    req<{ conversation: GenerationConversation; record: GenerationRecord; idempotent_replay: boolean }>(
      `/conversations/${encodeURIComponent(conversationId)}/records`,
      {
        method: 'POST',
        headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
        body: JSON.stringify(payload),
      },
      45000,
    ),

  deleteRecord: (recordId: string) =>
    req<{ deleted: string }>(`/records/${encodeURIComponent(recordId)}`, { method: 'DELETE' }),

  cancelJob: (jobId: string) =>
    req<{ cancelled: boolean; job: GenerationPluginJob }>(
      `/jobs/${encodeURIComponent(jobId)}/cancel`,
      { method: 'POST' },
    ),

  retryJob: (jobId: string) =>
    req<{ conversation: GenerationConversation; record: GenerationRecord }>(
      `/jobs/${encodeURIComponent(jobId)}/retry`,
      { method: 'POST' },
    ),

  uploadReference: (file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return req<UploadedRefMedia>('/references/upload', { method: 'POST', body: fd }, 60000);
  },

  listCanvasTargets: () =>
    req<{ targets: CanvasTargetProject[] }>('/canvas-targets'),

  sendToCanvas: (payload: {
    target_mode: 'new' | 'existing';
    title?: string;
    session_id?: string;
    canvas_id?: string;
    merge_into_single_node?: boolean;
    items: SendToCanvasItem[];
  }) =>
    req<{ session_id: string; canvas_id: string; revision: number; node_ids: string[] }>(
      '/send-to-canvas',
      { method: 'POST', body: JSON.stringify(payload) },
    ),

  inspectMedia: (mediaId: string) =>
    req<{
      media_id: string;
      media_type: string;
      mime: string;
      file_name: string;
      size_bytes: number;
      url: string;
      ffprobe_available?: boolean;
      duration?: number;
      width?: number;
      height?: number;
      fps?: number;
      video_codec?: string;
      audio_codec?: string;
      has_video?: boolean;
      has_audio?: boolean;
    }>(`/media/${encodeURIComponent(mediaId)}/inspect`),

  captureMediaFrame: (
    mediaId: string,
    payload: { position?: 'last' | 'first' | 'custom'; at_seconds?: number } = { position: 'last' },
  ) =>
    req<{
      media_id: string;
      media_type: 'image';
      mime: string;
      file_name: string;
      size_bytes: number;
      width: number;
      height: number;
      at_seconds: number;
      source_media_id: string;
      url: string;
      download_url: string;
    }>(`/media/${encodeURIComponent(mediaId)}/capture-frame`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }, 45000),
};
