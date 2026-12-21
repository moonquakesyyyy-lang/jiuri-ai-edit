import { apiClient, ApiError, humanizeApiError } from './api-client';
import type { StoryDraftDocument, StoryMediaAsset, StoryShotGeneration } from '../types/story-draft';
import type { SubtitleDraftDocument } from '../types/subtitle';
import type { PrecutDocument, SemanticReviewRecord } from '../types/precut';
import type {
  SpeechAudioAsset,
  SpeechDraftDocument,
  SpeechGeneration,
  SpeechRenderRecord,
} from '../types/speech';

export interface AgentSelection { session_id: string; revision: number }

// 创建和选择写入不可盲重试：即使响应丢失，服务端也可能已经提交。
async function writeOnce<T>(path: string, method: string, body: unknown): Promise<T> {
  const bootstrap = apiClient.getBootstrap();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(`${bootstrap.apiBaseUrl.replace(/\/+$/, '')}/api/v1${path}`, {
      method, signal: controller.signal,
      headers: { 'Content-Type': 'application/json', Accept: 'application/json',
        ...(bootstrap.sessionToken ? { Authorization: `Bearer ${bootstrap.sessionToken}` } : {}) },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const detail = payload?.detail;
      const message = (typeof detail === 'string' ? detail : detail?.message)
        || payload?.error?.message || `请求失败: HTTP ${response.status}`;
      throw humanizeApiError(new ApiError(message, response.status,
        detail?.code || payload?.error?.code || 'HTTP_ERROR',
        typeof detail?.detail === 'string' ? detail.detail : undefined));
    }
    return await response.json() as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    throw new ApiError(controller.signal.aborted ? '请求已停止或超时' : (err as Error).message || '网络连接失败', 0, 'NETWORK_ERROR');
  } finally { clearTimeout(timer); }
}

/** 与 backend/jiuri/agent_tool_registry.py 的声明保持一致（前端只用，不重定义语义）。 */
export interface AgentToolSpec {
  name: string;
  label: string;
  description: string;
  capability: 'read' | 'plan' | 'render';
  read_only: boolean;
  requires_confirmation: boolean;
  args: Record<string, { type: string; required?: boolean; desc?: string }>;
}

export interface AgentToolPolicy {
  stage: string;
  tools: string[];
  groups: string[];
  unavailable: { tool: string; reason: string }[];
}

export interface AgentPlanShot {
  index: number;
  asset_id: string;
  asset_name?: string;
  source_start_seconds: number;
  source_end_seconds: number;
  timeline_start_seconds: number;
  timeline_end_seconds: number;
  zoom?: boolean;
  fade_in?: number;
}

export interface AgentPlan {
  plan_id: string;
  session_id: string;
  revision: number;
  mode: 'strategy' | 'shots';
  options: Record<string, number | boolean>;
  shots: AgentPlanShot[];
  unsupported: string[];
  rationale?: string;
  generated_by?: string;
  asset_manifest_revision?: number;
  audio?: Record<string, unknown>;
  source?: {
    generated_by?: string;
    story_binding?: { story_id: string; story_revision: number; bindings: Record<string, unknown>[] };
    [key: string]: unknown;
  };
}

export interface AgentManifestAsset {
  asset_id: string;
  name: string;
  path: string;
  duration?: number;
}

export interface AgentManifest {
  revision: number;
  assets: AgentManifestAsset[];
  errors: { path: string; code: string; message: string }[];
}

export interface AgentConfirmation {
  confirmation_id: string;
  action: string;
  type?: string;
  payload?: Record<string, unknown>;
  args: Record<string, unknown>;
  digest: string;
  state: string;
  expires_at?: string;
}

export interface AgentSessionSnapshot {
  project_busy?: boolean;
  precut_draft?: PrecutDocument | null;
  semantic_reviews?: SemanticReviewRecord[];
  subtitle_transcription_pending?: { state: string; client_request_id: string; asset_id: string; message?: string } | null;
  subtitle_transcription_latest?: { job_id: string; asset_id: string; state: string } | null;
  subtitle_draft?: SubtitleDraftDocument | null;
  story_draft?: StoryDraftDocument | null;
  story_generations?: StoryShotGeneration[];
  story_media_assets?: StoryMediaAsset[];
  speech_draft?: SpeechDraftDocument | null;
  speech_generations?: SpeechGeneration[];
  speech_audio_assets?: SpeechAudioAsset[];
  speech_renders?: SpeechRenderRecord[];
  session: {
    session_id: string;
    workspace: string;
    state: string;
    material_root: string;
    output_dir: string;
    plan_revision: number;
    asset_manifest_revision: number;
    last_run_id: string;
    title?: string;
  };
  manifest: AgentManifest;
  plan: AgentPlan | null;
  pending_confirmations: AgentConfirmation[];
  active_run_id: string;
  tools: AgentToolSpec[];
  /** 当前阶段可用的创作能力与不可用原因；旧后端没有这个字段。 */
  tool_policy?: AgentToolPolicy;
  events_seq: number;
  /** 还在等结果的出片/预览任务；非空时事件流要保持连接（P1-7）。旧后端没有这个字段。 */
  watching_tasks?: string[];
}

export interface AgentEvent {
  session_id: string;
  run_id: string;
  seq: number;
  timestamp: string;
  type: string;
  payload: Record<string, any>;
}

export interface AgentSessionMessage {
  message_id: string;
  role: 'user' | 'assistant';
  text: string;
  run_id: string;
  ts: string;
}

export interface ProjectSpaceSummary {
  kind: string;
  asset_count: number;
  task_count: number;
  asset_names: string[];
  story_title: string;
  speech_title: string;
  task_types: string[];
  excerpt: string;
  plan_revision: number;
  workspace: string;
  state: string;
}
export interface ProjectSpaceRecord {
  source_version?: string;
  session_id: string;
  workspace: string;
  state: string;
  created_at: string;
  updated_at: string;
  plan_revision: number;
  title: string;
  custom_title?: string;
  archived: number;
  index_revision: number;
  busy?: boolean;
  pending_items?: Array<{ id: string; label: string; state: string }>;
  resources?: Array<{ asset_id: string; label: string; media_kind: string; name: string; shot_id: string;
    segment_id: string; source_generation_id: string }>;
  lineage?: ProjectLineage;
  summary: ProjectSpaceSummary;
  activity?: { busy: boolean; task_count: number };
  tasks?: Array<{ task_id: string; kind: string; system: string; state: string;
    files: Array<{ index: number; name: string; exists: boolean }>; error_code?: string }>;
  snapshot?: AgentSessionSnapshot;
}

export interface ProjectLineagePlan {
  revision: number | null;
  mode: string;
  generated_by: string;
  shot_count: number;
  asset_ids?: string[];
  derivation: null | { parent_task_id: string; output_index: number; name: string;
    shot_count: number | null; duration: number | null };
}

export interface ProjectLineageGeneration {
  generation_id: string;
  family: string;
  label: string;
  kind: string;
  model: string;
  provider: string;
  status: string;
  adopted: boolean;
  shot_id: string;
  story_revision: number | null;
  speech_revision: number | null;
  segment_count: number | null;
  segment_ids?: string[];
  created_at: string;
  outputs: Array<{ index: number; name: string; available: boolean; asset_id: string }>;
}

export interface ProjectLineageTask {
  task_id: string;
  kind: string;
  type: string;
  state: string;
  output_count: number | null;
  plan_revision?: number | null;
  plan?: ProjectLineagePlan | null;
  linked?: string;
}

export interface ProjectLineageOutput {
  task_id: string;
  kind: string;
  index: number;
  name: string;
  exists: boolean;
  state: string;
}

export interface ProjectLineage {
  has_data: boolean;
  assets: Array<{ asset_id: string; name: string }>;
  plan: ProjectLineagePlan | null;
  generations: ProjectLineageGeneration[];
  tasks: ProjectLineageTask[];
  outputs: ProjectLineageOutput[];
  edges?: Array<{ from: string; to: string; relation: string }>;
  warnings?: string[];
}

export const agentSessionApi = {
  async listSessions(limit = 200): Promise<{ sessions: Array<{ session_id: string; workspace: string; state: string;
      created_at: string; updated_at: string; plan_revision: number }>; count: number }> {
    return apiClient.requestLegacy(`/agent/sessions?limit=${Math.min(200, Math.max(1, limit))}`);
  },
  async getSelection(workspace: string): Promise<AgentSelection> {
    return apiClient.requestLegacy(`/agent/selection/${encodeURIComponent(workspace)}`);
  },
  async setSelection(workspace: string, sessionId: string, expectedRevision: number): Promise<AgentSelection> {
    return writeOnce(`/agent/selection/${encodeURIComponent(workspace)}`, 'PUT',
      { session_id: sessionId, expected_revision: expectedRevision });
  },
  async openProject(sessionId: string, expectedRevision: number, currentSessionId = ''): Promise<AgentSelection> {
    return writeOnce(`/projects/${encodeURIComponent(sessionId)}/open`, 'PUT', { expected_revision: expectedRevision,
      ...(currentSessionId ? { current_session_id: currentSessionId } : {}) });
  },
  async clearSelection(workspace: string, expectedRevision: number): Promise<AgentSelection> {
    return writeOnce(`/agent/selection/${encodeURIComponent(workspace)}/clear`, 'POST',
      { expected_revision: expectedRevision });
  },
  async createSession(body: {
    workspace?: string;
    material_root?: string;
    output_dir?: string;
    task_binding?: { system: 'v2' | 'legacy'; task_id: string } | null;
  }): Promise<AgentSessionSnapshot> {
    return writeOnce<AgentSessionSnapshot>('/agent/sessions', 'POST', body);
  },

  async getSession(sessionId: string): Promise<AgentSessionSnapshot> {
    return apiClient.requestLegacy<AgentSessionSnapshot>(
      `/agent/sessions/${encodeURIComponent(sessionId)}`
    );
  },

  async listMessages(sessionId: string): Promise<{ messages: AgentSessionMessage[] }> {
    return apiClient.requestLegacy<{ messages: AgentSessionMessage[] }>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/messages?limit=200`
    );
  },

  /** 发消息：服务端返回 run_id 后在后台跑这一轮；事件从 events 里读。 */
  async postMessage(
    sessionId: string,
    text: string,
    clientMessageId: string
  ): Promise<{ run_id: string; duplicate: boolean }> {
    return apiClient.requestLegacy<{ run_id: string; duplicate: boolean }>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/messages`,
      { method: 'POST', body: JSON.stringify({ text, client_message_id: clientMessageId }) }
    );
  },

  async listEvents(sessionId: string, afterSeq = 0): Promise<{ events: AgentEvent[]; latest_seq: number }> {
    return apiClient.requestLegacy<{ events: AgentEvent[]; latest_seq: number }>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/events?after_seq=${afterSeq}`
    );
  },

  /** 工具调用：与对话里完全同一批已声明工具（右侧面板改方案也走这里）。 */
  async callTool(
    sessionId: string,
    tool: string,
    args: Record<string, unknown>
  ): Promise<{ tool_call_id: string; ok: boolean; result: Record<string, any> }> {
    return apiClient.requestLegacy<{ tool_call_id: string; ok: boolean; result: Record<string, any> }>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/tools/${encodeURIComponent(tool)}`,
      { method: 'POST', body: JSON.stringify({ args }) }
    );
  },

  async decide(
    sessionId: string,
    confirmationId: string,
    decision: 'approve' | 'reject',
    digest: string,
    costConfirmed = false
  ): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/confirmations/${encodeURIComponent(confirmationId)}`,
      { method: 'POST', body: JSON.stringify({ decision, digest, ...(costConfirmed ? { cost_confirmed: true } : {}) }) }
    );
  },

  async cancel(sessionId: string, taskId = ''): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/cancel`,
      { method: 'POST', body: JSON.stringify({ task_id: taskId }) }
    );
  },

  /** SSE 事件流的原始 URL 与鉴权头（Bearer，不能用 EventSource）。 */
  eventStreamUrl(sessionId: string, afterSeq: number): string {
    const bootstrap = apiClient.getBootstrap();
    const base = (bootstrap.apiBaseUrl || '').replace(/\/+$/, '');
    return `${base}/api/v1/agent/sessions/${encodeURIComponent(sessionId)}/events/stream?after_seq=${afterSeq}`;
  },

  authHeaders(): Record<string, string> {
    const token = apiClient.getBootstrap().sessionToken;
    return token ? { Authorization: `Bearer ${token}` } : {};
  },
};
