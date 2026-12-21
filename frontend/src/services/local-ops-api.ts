import { ApiError, apiClient } from './api-client';
import { deriveCreationModelCapabilities } from '@/utils/creation-model-capabilities';
import type { ModelUse } from '@/types/api';
import type {
  LocalOpsAuditResponse,
  LocalOpsFailureTaxonomyResponse,
  LocalOpsOverview,
  LocalOpsTasksResponse,
} from '@/types/local-ops';

const MODEL_USES: ReadonlyArray<{ use: ModelUse; label: string }> = [
  { use: 'chat', label: '对话' },
  { use: 'vision', label: '看图' },
  { use: 'image', label: '文生图' },
  { use: 'video_t2v', label: '文生视频' },
  { use: 'video_i2v', label: '图生视频' },
  { use: 'video_r2v', label: '参考生视频' },
  { use: 'tts', label: '配音' },
];

async function fallbackOverview(): Promise<LocalOpsOverview> {
  const [health, tasksRes, modelHub] = await Promise.all([
    apiClient.getHealth().catch(() => null),
    apiClient.getTasks().catch(() => ({ tasks: [] })),
    apiClient.getModelHub().catch(() => null),
  ]);
  const taskList = Array.isArray((tasksRes as { tasks?: unknown[] })?.tasks)
    ? (tasksRes as { tasks: Array<Record<string, unknown>> }).tasks
    : [];
  const counts = {
    total: taskList.length,
    queued: 0,
    running: 0,
    cancelling: 0,
    succeeded: 0,
    failed: 0,
    cancelled: 0,
    interrupted: 0,
  };
  for (const item of taskList) {
    const state = String(item.state || '');
    const stage = String(item.stage || '');
    if (state === 'failed' && stage === 'interrupted') counts.interrupted += 1;
    else if (state in counts) counts[state as keyof typeof counts] += 1;
  }
  const uses = MODEL_USES.map(item => {
    const state = deriveCreationModelCapabilities(modelHub, item.use);
    return {
      use: item.use,
      label: item.label,
      configured: state.configured,
      provider_name: state.assignment?.providerName ?? null,
      model_id: state.assignment?.modelId ?? null,
      protocol: state.assignment?.protocol ?? null,
      gap_reason: state.configured ? null : state.reason,
    };
  });
  const configuredUses = uses.filter(u => u.configured).length;
  return {
    scope: 'single-user-local',
    generated_at: new Date().toISOString(),
    runtime: {
      app_version: String(health?.app_version || '未知'),
      api_version: String(health?.api_version || 'v1'),
      db_schema_version: null,
      db_ok: Boolean(health?.ok),
    },
    tasks: counts,
    pending: { confirmations: 0, unknown_submissions: 0 },
    models: {
      total_providers: modelHub?.providers?.length ?? 0,
      configured_uses: configuredUses,
      unconfigured_uses: uses.length - configuredUses,
      uses,
    },
    usage: {
      ledger_available: false,
      total_cost_cny: null,
      total_tokens: null,
      note: '当前使用已有本机只读接口汇总；无真实计费账本字段，费用与 Token 显示为未知。',
    },
  };
}

async function fallbackTasks(stateFilter = ''): Promise<LocalOpsTasksResponse> {
  const res = await apiClient.getTasks().catch(() => ({ tasks: [] }));
  const raw = Array.isArray((res as { tasks?: unknown[] })?.tasks)
    ? (res as { tasks: Array<Record<string, unknown>> }).tasks
    : [];
  const filtered = stateFilter
    ? raw.filter(item => {
        if (stateFilter === 'interrupted') {
          return item.state === 'failed' && item.stage === 'interrupted';
        }
        return item.state === stateFilter;
      })
    : raw;
  return {
    total: filtered.length,
    items: filtered.map(item => {
      const started = item.started_at ? Date.parse(String(item.started_at)) : NaN;
      const finished = item.finished_at ? Date.parse(String(item.finished_at)) : NaN;
      const durationMs = Number.isFinite(started) && Number.isFinite(finished) && finished >= started
        ? finished - started
        : null;
      const errObj = (item.error && typeof item.error === 'object' ? item.error : null) as Record<string, unknown> | null;
      return {
        task_id: String(item.task_id || ''),
        client_request_id: item.client_request_id ? String(item.client_request_id) : null,
        type: String(item.type || ''),
        state: String(item.state || ''),
        stage: String(item.stage || ''),
        progress: typeof item.progress === 'number' ? item.progress : null,
        message: String(item.message || ''),
        duration_ms: durationMs,
        created_at: String(item.created_at || ''),
        started_at: item.started_at ? String(item.started_at) : null,
        finished_at: item.finished_at ? String(item.finished_at) : null,
        error_code: errObj?.code ? String(errObj.code) : null,
        error_message: errObj?.message ? String(errObj.message) : null,
        can_cancel: ['queued', 'running'].includes(String(item.state || '')),
      };
    }),
  };
}

export const localOpsApi = {
  async getOverview(): Promise<LocalOpsOverview> {
    try {
      return await apiClient.requestLegacy<LocalOpsOverview>('/ops/local/overview');
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 501)) {
        return fallbackOverview();
      }
      throw error;
    }
  },

  async getTasks(state = '', limit = 50): Promise<LocalOpsTasksResponse> {
    const query = new URLSearchParams();
    if (state) query.set('state', state);
    query.set('limit', String(limit));
    try {
      return await apiClient.requestLegacy<LocalOpsTasksResponse>(`/ops/local/tasks?${query.toString()}`);
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 501)) {
        return fallbackTasks(state);
      }
      throw error;
    }
  },

  async getAudit(limit = 50): Promise<LocalOpsAuditResponse> {
    try {
      return await apiClient.requestLegacy<LocalOpsAuditResponse>(`/ops/local/audit?limit=${encodeURIComponent(String(limit))}`);
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 501)) {
        return {
          total: 0,
          events: [],
          usage_note: '本机审计聚合接口尚未挂载或暂无审计事件；缺少真实账本字段时不推算成本。',
        };
      }
      throw error;
    }
  },

  async cancelTask(taskId: string): Promise<void> {
    await apiClient.cancelTask(taskId);
  },

  async getFailureTaxonomy(limit = 50): Promise<LocalOpsFailureTaxonomyResponse> {
    try {
      return await apiClient.requestLegacy<LocalOpsFailureTaxonomyResponse>(
        `/ops/local/failure-taxonomy?limit=${encodeURIComponent(String(limit))}`,
      );
    } catch {
      return { categories: [], total_annotations: 0, annotations: [] };
    }
  },

  async addFailureAnnotation(payload: {
    category: string;
    target_type?: string;
    target_id?: string;
    summary: string;
    note?: string;
  }): Promise<LocalOpsFailureTaxonomyResponse> {
    return await apiClient.requestLegacy<LocalOpsFailureTaxonomyResponse>('/ops/local/failure-annotations', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async deleteFailureAnnotation(annotationId: string): Promise<LocalOpsFailureTaxonomyResponse> {
    return await apiClient.requestLegacy<LocalOpsFailureTaxonomyResponse>(
      `/ops/local/failure-annotations/${encodeURIComponent(annotationId)}`,
      { method: 'DELETE' },
    );
  },
};
