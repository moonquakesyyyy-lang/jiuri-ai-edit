/**
 * 原引擎能力的 v2 统一客户端。
 *
 * 所有请求都走 `apiClient.requestLegacy`（同一套鉴权/错误归一/超时），
 * 视图层不再直接 fetch，也不拼接旧服务地址。
 */
import { apiClient } from './api-client';
import type {
  AgentPlanListResponse,
  AgentTaskListResponse,
  AiSettingsResponse,
  AiTestResult,
  FsDefaultsResponse,
  FsListResponse,
  FsValidateResponse,
  ImageCapability,
  ImageJob,
  ImageRequestLookup,
  CreationGenerationCapability,
  CreationGenerationChat,
  CreationGenerationChatResponse,
  CreationGenerationJob,
  CreationGenerationRecovery,
  CreationGenerationSelection,
  CreationGenerationSubmit,
  JobLogResponse,
  LegacyJob,
  LegacyJobListResponse,
  ModuleBrief,
  ModuleListResponse,
  RunModuleResponse,
  SkillEntry,
  StockSearchResponse,
  StoreHistoryResponse,
  StoreIndexResponse,
  StoreItemResponse,
  StoreNamesResponse,
  StorePutResponse,
} from '../types/legacy';
import type {
  AudioPreset,
  AudioProcessRequest,
  AudioProcessResponse,
  ModelPreset,
  ModelProbeRequest,
  ModelProfile,
  ModelSaveRequest,
  ModelsListResponse,
  ModelTestResponse,
} from '../types/api';

function jsonBody(payload: unknown): RequestInit {
  return {
    method: 'POST',
    body: JSON.stringify(payload ?? {}),
  };
}

function putBody(payload: unknown): RequestInit {
  return {
    method: 'PUT',
    body: JSON.stringify(payload ?? {}),
  };
}

export const legacyApi = {
  // ---------------- 模块 ----------------
  async listModules(): Promise<ModuleListResponse> {
    return apiClient.requestLegacy<ModuleListResponse>('/modules');
  },

  async getModule(moduleId: string): Promise<ModuleBrief> {
    return apiClient.requestLegacy<ModuleBrief>(`/modules/${encodeURIComponent(moduleId)}`);
  },

  async runModule(moduleId: string, params: Record<string, unknown>): Promise<RunModuleResponse> {
    return apiClient.requestLegacy<RunModuleResponse>(
      `/modules/${encodeURIComponent(moduleId)}/run`,
      jsonBody({ params })
    );
  },

  // ---------------- 任务 ----------------
  async listJobs(limit = 200): Promise<LegacyJobListResponse> {
    return apiClient.requestLegacy<LegacyJobListResponse>(`/legacy/jobs?limit=${limit}`);
  },

  async getJob(jobId: string): Promise<LegacyJob> {
    return apiClient.requestLegacy<LegacyJob>(`/legacy/jobs/${encodeURIComponent(jobId)}`);
  },

  async getJobLog(jobId: string, after = 0): Promise<JobLogResponse> {
    return apiClient.requestLegacy<JobLogResponse>(
      `/legacy/jobs/${encodeURIComponent(jobId)}/log?after=${after}`
    );
  },

  async cancelJob(jobId: string): Promise<{ ok: boolean; job_id: string }> {
    return apiClient.requestLegacy<{ ok: boolean; job_id: string }>(
      `/legacy/jobs/${encodeURIComponent(jobId)}/cancel`,
      jsonBody({})
    );
  },

  async deleteJob(jobId: string): Promise<{ ok: boolean; job_id: string }> {
    return apiClient.requestLegacy<{ ok: boolean; job_id: string }>(
      `/legacy/jobs/${encodeURIComponent(jobId)}`,
      { method: 'DELETE' }
    );
  },

  /** 任务进度 SSE 的完整地址（鉴权走 Authorization 头，由 stream 服务注入）。 */
  jobStreamUrl(interval = 1.5): string {
    const bootstrap = apiClient.getBootstrap();
    const base = (bootstrap.apiBaseUrl || '').replace(/\/+$/, '');
    return `${base}/api/v1/legacy/jobs/stream?interval=${interval}`;
  },

  // ---------------- 存储 ----------------
  async listStores(): Promise<StoreIndexResponse> {
    return apiClient.requestLegacy<StoreIndexResponse>('/stores');
  },

  async storeNames(name: string): Promise<StoreNamesResponse> {
    return apiClient.requestLegacy<StoreNamesResponse>(`/stores/${encodeURIComponent(name)}`);
  },

  async storeGet(name: string, item: string): Promise<StoreItemResponse> {
    return apiClient.requestLegacy<StoreItemResponse>(
      `/stores/${encodeURIComponent(name)}/${encodeURIComponent(item)}`
    );
  },

  async storePut(
    name: string,
    item: string,
    value: unknown,
    expectedRevision?: number
  ): Promise<StorePutResponse> {
    const payload: Record<string, unknown> = { value };
    if (typeof expectedRevision === 'number') payload.expected_revision = expectedRevision;
    return apiClient.requestLegacy<StorePutResponse>(
      `/stores/${encodeURIComponent(name)}/${encodeURIComponent(item)}`,
      putBody(payload)
    );
  },

  async storeHistory(name: string, item: string): Promise<StoreHistoryResponse> {
    return apiClient.requestLegacy<StoreHistoryResponse>(
      `/stores/${encodeURIComponent(name)}/${encodeURIComponent(item)}/history`
    );
  },

  async storeRestore(name: string, item: string, version: number): Promise<StorePutResponse> {
    return apiClient.requestLegacy<StorePutResponse>(
      `/stores/${encodeURIComponent(name)}/${encodeURIComponent(item)}/restore`,
      jsonBody({ version })
    );
  },

  async storeDelete(name: string, item: string): Promise<{ ok: boolean }> {
    return apiClient.requestLegacy<{ ok: boolean }>(
      `/stores/${encodeURIComponent(name)}/${encodeURIComponent(item)}`,
      { method: 'DELETE' }
    );
  },

  // ---------------- AI ----------------
  async getAiSettings(): Promise<AiSettingsResponse> {
    return apiClient.requestLegacy<AiSettingsResponse>('/settings/ai');
  },

  async saveAiSettings(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/settings/ai', putBody(payload));
  },

  async getKeys(): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/settings/keys');
  },

  async saveKeys(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/settings/keys', putBody(payload));
  },

  async getProfiles(): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/settings/profiles');
  },

  async saveProfiles(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/settings/profiles', putBody(payload));
  },

  async testProfile(payload: Record<string, unknown>): Promise<AiTestResult> {
    return apiClient.requestLegacy<AiTestResult>('/settings/profiles/test', {
      ...jsonBody(payload),
      timeoutMs: 90000,
    });
  },

  async aiProviders(): Promise<{ providers: unknown }> {
    return apiClient.requestLegacy<{ providers: unknown }>('/ai/providers');
  },

  async aiTest(payload: Record<string, unknown>): Promise<AiTestResult> {
    return apiClient.requestLegacy<AiTestResult>('/ai/test', {
      ...jsonBody(payload),
      timeoutMs: 90000,
    });
  },

  async aiChat(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/ai/chat', {
      ...jsonBody(payload),
      timeoutMs: 180000,
    });
  },

  async aiModels(profile = ''): Promise<{ models: string[]; profile: string }> {
    return apiClient.requestLegacy<{ models: string[]; profile: string }>(
      `/ai/models?profile=${encodeURIComponent(profile)}`
    );
  },

  /** 用表单里尚未保存的地址/密钥直连服务商拉模型列表。 */
  async aiModelsProbe(payload: {
    base_url: string;
    api_key: string;
  }): Promise<{ models: string[]; error: string | null }> {
    return apiClient.requestLegacy<{ models: string[]; error: string | null }>(
      '/ai/models/probe',
      { ...jsonBody(payload), timeoutMs: 30000 }
    );
  },

  // ---------------- Agent ----------------
  async listPlans(limit = 100): Promise<AgentPlanListResponse> {
    return apiClient.requestLegacy<AgentPlanListResponse>(`/agent/plans?limit=${limit}`);
  },

  async getPlan(planId: string): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/plans/${encodeURIComponent(planId)}`
    );
  },

  async savePlan(planId: string, payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/plans/${encodeURIComponent(planId)}`,
      putBody(payload)
    );
  },

  async patchPlan(planId: string, payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/plans/${encodeURIComponent(planId)}/patch`,
      jsonBody(payload)
    );
  },

  async reviewPlan(planId: string, payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/plans/${encodeURIComponent(planId)}/review`,
      { ...jsonBody(payload), timeoutMs: 180000 }
    );
  },

  async replanScene(
    planId: string,
    payload: Record<string, unknown>
  ): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/plans/${encodeURIComponent(planId)}/replan-scene`,
      { ...jsonBody(payload), timeoutMs: 180000 }
    );
  },

  async agentRuntimeStatus(): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/agent/runtime/status');
  },

  async listAgentTasks(limit = 100): Promise<AgentTaskListResponse> {
    return apiClient.requestLegacy<AgentTaskListResponse>(`/agent/tasks?limit=${limit}`);
  },

  async getAgentTask(taskId: string): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/tasks/${encodeURIComponent(taskId)}`
    );
  },

  async createAgentTask(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/agent/tasks', jsonBody(payload));
  },

  async agentTaskAction(
    taskId: string,
    action: 'start' | 'pause' | 'resume' | 'cancel' | 'retry-failed' | 'resolve-unknown',
    payload: Record<string, unknown> = {}
  ): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/tasks/${encodeURIComponent(taskId)}/${action}`,
      { ...jsonBody(payload), timeoutMs: 120000 }
    );
  },

  // ---------------- 工具 ----------------
  async stockStatus(): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/stock/status');
  },

  async stockSearch(payload: Record<string, unknown>): Promise<StockSearchResponse> {
    return apiClient.requestLegacy<StockSearchResponse>('/stock/search', {
      ...jsonBody(payload),
      timeoutMs: 120000,
    });
  },

  async stockDownload(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/stock/download', {
      ...jsonBody(payload),
      timeoutMs: 600000,
    });
  },

  async creationGenerationCapability(payload: CreationGenerationSelection): Promise<CreationGenerationCapability> {
    return apiClient.requestLegacy<CreationGenerationCapability>('/creation/generation/capability', {
      ...jsonBody(payload), timeoutMs: 30000,
    });
  },

  async submitCreationGeneration(payload: CreationGenerationSubmit): Promise<CreationGenerationJob> {
    return apiClient.requestLegacy<CreationGenerationJob>('/creation/generation/submit', {
      ...jsonBody(payload), timeoutMs: 600000,
    });
  },

  async creationGenerationChat(payload: CreationGenerationChat): Promise<CreationGenerationChatResponse> {
    return apiClient.requestLegacy<CreationGenerationChatResponse>('/creation/generation/chat', {
      ...jsonBody(payload), timeoutMs: 180000,
    });
  },

  async getCreationGenerationRequest(use: CreationGenerationSelection['use'], requestId: string): Promise<CreationGenerationRecovery> {
    return apiClient.requestLegacy<CreationGenerationRecovery>(
      `/creation/generation/requests/${encodeURIComponent(requestId)}?use=${encodeURIComponent(use)}`,
    );
  },

  async imageCapability(): Promise<ImageCapability> {
    return apiClient.requestLegacy<ImageCapability>('/image/capability');
  },

  async submitImageJob(payload: {
    prompt: string;
    size: string;
    out: string;
    count: 1;
    client_request_id: string;
    provider_signature: string;
  }): Promise<{ job_id: string; duplicate?: boolean }> {
    return apiClient.requestLegacy<{ job_id: string; duplicate?: boolean }>(
      '/image/jobs', jsonBody(payload),
    );
  },

  async getImageJob(jobId: string): Promise<ImageJob> {
    return apiClient.requestLegacy<ImageJob>(`/image/jobs/${encodeURIComponent(jobId)}`);
  },

  async getImageRequest(clientRequestId: string): Promise<ImageRequestLookup> {
    return apiClient.requestLegacy<ImageRequestLookup>(
      `/image/requests/${encodeURIComponent(clientRequestId)}`,
    );
  },

  async whisperTranscribe(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/whisper/transcribe', {
      ...jsonBody(payload),
      timeoutMs: 1800000,
    });
  },

  async videoCapability(kind = 't2v', resolution = ''): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/video/capability?kind=${encodeURIComponent(kind)}` +
      (resolution ? `&resolution=${encodeURIComponent(resolution)}` : '')
    );
  },

  async videoGen(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/video/gen', {
      ...jsonBody(payload),
      timeoutMs: 600000,
    });
  },

  async qualityCheck(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/quality/check', {
      ...jsonBody(payload),
      timeoutMs: 300000,
    });
  },

  async listSkills(): Promise<{ skills: SkillEntry[] }> {
    return apiClient.requestLegacy<{ skills: SkillEntry[] }>('/skills');
  },

  async skillDetail(name: string): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/skills/detail?name=${encodeURIComponent(name)}`
    );
  },

  async toggleSkill(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/skills/toggle', jsonBody(payload));
  },

  // ---------------- 文件系统 ----------------
  async fsList(path = '', kind = 'dir'): Promise<FsListResponse> {
    return apiClient.requestLegacy<FsListResponse>(
      `/fs/list?path=${encodeURIComponent(path)}&kind=${encodeURIComponent(kind)}`
    );
  },

  async fsValidate(path: string, kind = 'dir'): Promise<FsValidateResponse> {
    return apiClient.requestLegacy<FsValidateResponse>(
      `/fs/validate?path=${encodeURIComponent(path)}&kind=${encodeURIComponent(kind)}`
    );
  },

  async fsDefaults(): Promise<FsDefaultsResponse> {
    return apiClient.requestLegacy<FsDefaultsResponse>('/fs/defaults');
  },

  async fsPick(kind: 'dir' | 'file' = 'dir', title = ''): Promise<{ path?: string; ok?: boolean }> {
    return apiClient.requestLegacy<{ path?: string; ok?: boolean }>('/fs/pick', {
      ...jsonBody({ kind, title }),
      timeoutMs: 300000,
    });
  },

  // ---------------- Hypit（每个请求都必须带业务上下文，绝不发裸请求） ----------------
  /**
   * 上游门禁状态按 task_id 求值：不带 task_id 只能拿到「未绑定任务」的兜底态。
   * 因此 task_id 是必填参数——拿不到任务就不该发这个请求。
   */
  async hypitExecutionStatus(taskId: string): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/hypit/execution/status?task_id=${encodeURIComponent(taskId)}`
    );
  },

  /** 预检：task_id + draft_ref（draft_ref 只能来自 drafts/validate 的发布回执）。 */
  async hypitPreflight(body: { task_id: string; draft_ref: string }): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/hypit/execution/preflight', {
      ...jsonBody(body),
      timeoutMs: 300000,
    });
  },

  /** 审批：task_id + preflight_ref（预检回执里签发的 ref，不由前端拼）。 */
  async hypitApprove(body: { task_id: string; preflight_ref: string }): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/hypit/execution/approve', {
      ...jsonBody(body),
      timeoutMs: 120000,
    });
  },

  /** 提交：task_id + approval_ref。 */
  async hypitSubmit(body: { task_id: string; approval_ref: string }): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/hypit/execution/submit', {
      ...jsonBody(body),
      timeoutMs: 600000,
    });
  },

  /** 观察：task_id + operation_ref（提交回执签发）。 */
  async hypitObserve(body: { task_id: string; operation_ref: string }): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/hypit/execution/observe', {
      ...jsonBody(body),
      timeoutMs: 300000,
    });
  },

  async hypitCancel(body: { task_id: string; operation_ref: string }): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/hypit/execution/cancel', jsonBody(body));
  },

  async hypitSyncLocal(body: { task_id: string; operation_ref: string }): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/hypit/execution/sync-local', {
      ...jsonBody(body),
      timeoutMs: 600000,
    });
  },

  /** 工程文件清单：必须带 task_id，否则上游返回的是「没有任务上下文」的空清单。 */
  async hypitProjectFiles(taskId: string): Promise<{ task_id: string; files: unknown[] }> {
    return apiClient.requestLegacy<{ task_id: string; files: unknown[] }>(
      `/hypit/project/files?task_id=${encodeURIComponent(taskId)}`
    );
  },

  /** 样例模板清单：同样按 task_id 求值（模板的可用性绑定工程根）。 */
  async hypitTemplates(taskId: string): Promise<{ task_id: string; templates: unknown[] }> {
    return apiClient.requestLegacy<{ task_id: string; templates: unknown[] }>(
      `/hypit/project/templates?task_id=${encodeURIComponent(taskId)}`
    );
  },

  /** 按 template_id 载入合法 contract bundle（业务 id，不是文件名）。 */
  async hypitProjectTemplate(taskId: string, templateId: string): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>(
      `/hypit/project/template?task_id=${encodeURIComponent(taskId)}&template_id=${encodeURIComponent(templateId)}`
    );
  },

  /**
   * 产物清单按 (task_id, operation_ref) 归属求值；operation_ref 由服务端签发，
   * 前端不能自己拼一个假 ref 去查。
   */
  async hypitArtifacts(
    taskId: string,
    operationRef: string,
    limit = 100
  ): Promise<{ artifacts: unknown[]; total: number }> {
    return apiClient.requestLegacy<{ artifacts: unknown[]; total: number }>(
      `/hypit/execution/artifacts?task_id=${encodeURIComponent(taskId)}&operation_ref=${encodeURIComponent(operationRef)}&limit=${limit}`
    );
  },

  /**
   * 已复核产物字节：接口是 Bearer 鉴权的二进制流，<video src> 直接取会 401，
   * 必须先带令牌取 Blob 再交给 object URL。
   */
  async hypitArtifactBlob(taskId: string, operationRef: string, artifactId: string): Promise<Blob> {
    const bootstrap = apiClient.getBootstrap();
    const base = (bootstrap.apiBaseUrl || '').replace(/\/+$/, '');
    const query = [
      `task_id=${encodeURIComponent(taskId)}`,
      `operation_ref=${encodeURIComponent(operationRef)}`,
      `artifact_id=${encodeURIComponent(artifactId)}`,
    ].join('&');
    const response = await fetch(`${base}/api/v1/hypit/execution/artifact?${query}`, {
      headers: bootstrap.sessionToken
        ? { Authorization: `Bearer ${bootstrap.sessionToken}` }
        : {},
    });
    if (!response.ok) {
      throw new Error(`产物下载失败：HTTP ${response.status}`);
    }
    return response.blob();
  },

  // ---------------- 模型档案 ----------------
  async modelsList(): Promise<ModelsListResponse> {
    return apiClient.requestLegacy<ModelsListResponse>('/models/list');
  },

  async modelSave(payload: ModelSaveRequest): Promise<ModelsListResponse> {
    return apiClient.requestLegacy<ModelsListResponse>('/models/save', {
      ...jsonBody(payload),
      timeoutMs: 60000,
    });
  },

  /**
   * 只切换激活档案（改角色映射，不改档案内容，不会 409）。
   * 默认切出方案用到的全部文字角色；`roles_all` 连生图也一起切。
   */
  async modelActivate(payload: { name: string; roles?: string[]; roles_all?: boolean }): Promise<ModelsListResponse> {
    return apiClient.requestLegacy<ModelsListResponse>('/models/activate', {
      ...jsonBody(payload),
      timeoutMs: 60000,
    });
  },

  /**
   * 连通测试。契约 §8：这是**探测响应本体**，不是 `{ok, message}` 包装；
   * 失败也走 200，靠 `code` 区分，因此绝不能用 HTTP 状态判断结论。
   */
  async modelTest(payload: ModelProbeRequest): Promise<ModelTestResponse> {
    return apiClient.requestLegacy<ModelTestResponse>('/models/test', {
      ...jsonBody(payload),
      timeoutMs: 150000,
    });
  },

  /**
   * 原引擎版本信息原文。`/legacy/status` 直接转发 `legacy_supervisor.info()`，
   * 因此 `sourceVersion` / `compatLayerVersion` 只在原始体里，
   * 归一化后的 `LegacyServiceInfo` 只保留 `version`。
   */
  async legacyStatusRaw(): Promise<Record<string, unknown>> {
    return apiClient.requestLegacy<Record<string, unknown>>('/legacy/status');
  },

  // ---------------- 混剪音频处理 ----------------
  async audioProfiles(): Promise<{ presets: AudioPreset[] }> {
    return apiClient.requestLegacy<{ presets: AudioPreset[] }>('/remix/audio/profiles');
  },

  async processAudio(payload: AudioProcessRequest): Promise<AudioProcessResponse> {
    return apiClient.requestLegacy<AudioProcessResponse>('/remix/audio/process', {
      ...jsonBody(payload),
      // 批量处理是重活：一个文件两遍 loudnorm，别用默认 30s 掐断。
      timeoutMs: 1800000,
    });
  },
};

export type LegacyApi = typeof legacyApi;

// ============================================================================
// 模型状态与探测诊断（纯函数，视图与测试共用；不发起任何请求）
// ============================================================================

/** 四态：未测试 / 已配置（未验证）/ 已测试 / 测试失败。 */
export type ModelUiState = 'untested' | 'configured' | 'tested' | 'failed';

export interface ModelStateView {
  state: ModelUiState;
  /** 徽标文案 */
  label: string;
  /** 徽标配色：idle 灰 / warn 黄 / ok 绿 / bad 红 */
  tone: 'idle' | 'warn' | 'ok' | 'bad';
  /** 徽标旁的一行说明（缺密钥、需重新测试等） */
  hint: string;
  needsKey: boolean;
  /** 需要密钥但确实没有：needs_key=false 的本地模型永远为 false */
  missingKey: boolean;
  code: string;
  testedAt: string;
}

/** 前端一次性探测状态（会话内有效；保存即作废）。 */
export interface LocalProbeState {
  /** 记录时的档案指纹；与当前档案不一致即视为过期 */
  signature?: string;
  tested?: boolean | null;
  code?: string;
  tested_at?: string;
  /** 本地主动作废：保存 / 改地址 / 改模型 / 改密钥之后 */
  invalidated?: boolean;
}

const STATE_LABEL: Record<ModelUiState, string> = {
  untested: '未测试',
  configured: '已配置（未验证）',
  tested: '已测试',
  failed: '测试失败',
};

const STATE_TONE: Record<ModelUiState, ModelStateView['tone']> = {
  untested: 'idle',
  configured: 'warn',
  tested: 'ok',
  failed: 'bad',
};

/** 「档案指纹」：地址 / 模型 / 是否换过密钥任何一项变化都要重测。 */
export function profileSignature(profile: Partial<ModelProfile> | null | undefined): string {
  if (!profile) return '';
  return [
    String(profile.base_url ?? '').trim().replace(/\/+$/, ''),
    String(profile.api_path ?? '').trim(),
    String(profile.model ?? '').trim(),
    profile.has_key ? '1' : '0',
  ].join('|');
}

/** 把探测证据里的 code 取出来，兼容 test_evidence 与平铺两种形状。 */
export function profileTestCode(profile: Partial<ModelProfile> | null | undefined): string {
  if (!profile) return '';
  return String(profile.test_evidence?.code || profile.test_code || '').trim();
}

/**
 * 四态推导。真相优先级：本地一次性状态 > 后端 `tested`/`test_evidence` > 有没有密钥。
 * 关键点：**有密钥 ≠ 能用**，只有测过且通过才算「已测试」。
 */
export function deriveModelState(
  profile: Partial<ModelProfile> | null | undefined,
  local?: LocalProbeState | null
): ModelStateView {
  const p = profile ?? {};
  const needsKey = p.needs_key !== false;
  const hasKey = p.has_key === true;
  const missingKey = needsKey && !hasKey;
  const signature = profileSignature(p);
  const fresh = local && (!local.signature || local.signature === signature) ? local : null;

  const backendCode = profileTestCode(p);
  const code = String(fresh?.code || backendCode || '').trim();
  const testedAt = String(
    fresh?.tested_at || p.tested_at || p.test_evidence?.tested_at || ''
  );
  const testedFlag =
    fresh && fresh.tested !== undefined && fresh.tested !== null ? fresh.tested : p.tested;

  const view = (state: ModelUiState, hint: string): ModelStateView => ({
    state,
    label: STATE_LABEL[state],
    tone: STATE_TONE[state],
    hint,
    needsKey,
    missingKey,
    code,
    testedAt,
  });

  if (fresh?.invalidated) {
    return view('untested', missingKey ? '未配置 API 密钥' : '配置已变更，需要重新测试');
  }
  // 失败优先：一次失败的证据比历史成功更有意义。
  if (code && code !== 'ok') {
    return view('failed', describeProbeCode(code).title);
  }
  if (testedFlag === true || code === 'ok') {
    return view('tested', testedAt ? `最近测试 ${formatStamp(testedAt)}` : '最近一次测试通过');
  }
  if (testedFlag === false) {
    return view('failed', '最近一次测试未通过');
  }
  if (missingKey) {
    return view('untested', '未配置 API 密钥');
  }
  // 有密钥 / 或本地模型不需要密钥，但从未测过：只能说「已配置」，不能说能用。
  return view('configured', '已填好配置，但还没测试过连通性');
}

function formatStamp(raw: string): string {
  const text = String(raw || '').trim();
  if (!text) return '';
  const parsed = new Date(text);
  if (Number.isNaN(parsed.getTime())) return text;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(
    parsed.getHours()
  )}:${pad(parsed.getMinutes())}`;
}

/** 契约 §6 错误码 → 中文标题 + 可操作建议。后端 message 更具体时优先展示 message。 */
export const PROBE_CODE_TEXT: Record<string, { title: string; hint: string }> = {
  ok: { title: '连通正常', hint: '模型已返回应答。' },
  E_BAD_URL: {
    title: 'API 端点格式不对',
    hint: 'Base URL 要填到接口根（如 https://api.deepseek.com/v1），不能带账号密码或空白字符。',
  },
  E_NO_KEY: {
    title: '缺少 API 密钥',
    hint: '这个档案没有可用密钥，填一个再测；本地 Ollama 之类的模型可以不需要。',
  },
  E_AUTH: {
    title: '密钥无效或未授权',
    hint: '检查密钥是否过期、被撤销，或该 Key 没有这个模型的调用权限。',
  },
  E_FORBIDDEN: {
    title: '请求被拒绝（权限/开通）',
    hint: '常见原因：模型未开通、未实名、账户被限制，或该地区不可用。',
  },
  E_NOT_FOUND: {
    title: '接口路径不存在',
    hint: '多数 OpenAI 兼容服务需要 /v1 前缀，例如 https://host/v1；也可能该模型未开放 chat completions。',
  },
  E_RATE_LIMIT: {
    title: '触发限流或余额不足',
    hint: '稍等再试；持续 429 通常是余额不足或并发超限。',
  },
  E_SERVER: {
    title: '上游服务故障',
    hint: '服务商侧 5xx，稍后重试；与本机配置无关。',
  },
  E_TIMEOUT: {
    title: '请求超时',
    hint: '服务没有在超时时间内响应，检查网络/代理，或把超时调大。',
  },
  E_DNS: {
    title: '域名解析失败',
    hint: '检查地址拼写、DNS 与代理设置；公司网络可能拦截该域名。',
  },
  E_TLS: {
    title: '证书或 TLS 握手失败',
    hint: '自签名证书、企业中间人代理或系统时间偏差都会导致握手失败。',
  },
  E_NON_JSON: {
    title: '服务返回网页而非 API JSON',
    hint: '该地址返回的是站点页面，不是 OpenAI 兼容接口根，请填到 /v1 这一层。',
  },
  E_EMPTY: {
    title: '服务返回空响应',
    hint: '地址通了但没有任何内容，通常是路径指到了空页面或代理截断。',
  },
  E_SHAPE: {
    title: '返回 JSON 但结构不符',
    hint: '缺少 choices[0].message.content，可能不是 OpenAI 兼容协议，或该服务需要不同的 api_path。',
  },
  E_SDK: {
    title: '请求异常',
    hint: '引擎侧抛出异常，见下方异常摘要。',
  },
  E_ENGINE: {
    title: '原引擎未就绪',
    hint: '探测是在原引擎进程里发起的，等它启动完成再测。',
  },
};

export function describeProbeCode(code: string): { title: string; hint: string } {
  const key = String(code || '').trim();
  return PROBE_CODE_TEXT[key] ?? {
    title: key ? `测试失败（${key}）` : '测试失败',
    hint: '后端没有给出更细的原因，见下方实际请求地址与状态码。',
  };
}

/** 探测轨迹里每一条的判定 → 中文 */
export function verdictText(verdict?: string): string {
  const key = String(verdict || '').trim().toLowerCase();
  if (!key) return '—';
  const map: Record<string, string> = {
    ok: '成功',
    not_found: '404 不存在',
    html: '返回网页',
    non_json: '非 JSON',
    empty: '空响应',
    auth: '未授权',
    forbidden: '被拒绝',
    rate_limit: '限流',
    server: '上游 5xx',
    timeout: '超时',
  };
  return map[key] ?? key;
}

/**
 * 去掉 URL 里的账号密码与疑似密钥查询参数（契约 §3 字段纪律）。
 * 后端已脱敏一次，这里再兜一层：前端日志/报错不出现密钥。
 */
export function redactUrl(raw: string): string {
  const text = String(raw || '').trim();
  if (!text) return '';
  const drop = ['key', 'api_key', 'apikey', 'api-key', 'token', 'access_token', 'sig',
    'signature', 'secret', 'password'];
  try {
    const url = new URL(text);
    url.username = '';
    url.password = '';
    const params = new URLSearchParams(url.search);
    for (const name of Array.from(params.keys())) {
      if (drop.includes(name.toLowerCase())) params.delete(name);
    }
    const query = params.toString();
    url.search = query ? `?${query}` : '';
    url.hash = '';
    const out = url.toString();
    return out.endsWith('/') && text.endsWith('/') ? out : out.replace(/\/+$/, '');
  } catch {
    return text.replace(
      /([?&](?:key|api_key|apikey|api-key|token|access_token|sig|signature|secret|password)=)[^&#]*/gi,
      '$1***'
    );
  }
}

/** 比较两个端点是否「实质相同」（忽略大小写、尾斜杠、默认端口）。 */
export function sameEndpoint(a: string, b: string): boolean {
  const norm = (value: string) => {
    const text = String(value || '').trim().replace(/\/+$/, '');
    if (!text) return '';
    try {
      const url = new URL(text);
      const path = url.pathname.replace(/\/+$/, '');
      const port = url.port || (url.protocol === 'https:' ? '443' : '80');
      return `${url.protocol}//${url.hostname.toLowerCase()}:${port}${path}`;
    } catch {
      return text.toLowerCase();
    }
  };
  return norm(a) === norm(b);
}

export interface ProbeAttemptView {
  url: string;
  httpStatus: number | null;
  contentType: string;
  verdict: string;
}

/** 探测响应 → 可渲染的诊断视图（契约 §3 + §6）。 */
export interface ProbeView {
  tone: 'ok' | 'bad' | 'warn';
  code: string;
  title: string;
  hint: string;
  /** 后端原话（已经人话，直接展示） */
  message: string;
  httpStatus: number | null;
  contentType: string;
  requestUrl: string;
  requestId: string;
  resolvedBaseUrl: string;
  model: string;
  latencyMs: number;
  reply: string;
  attempts: ProbeAttemptView[];
}

export function describeProbeResult(raw: ModelTestResponse | null | undefined): ProbeView {
  const body = raw ?? ({ ok: false } as ModelTestResponse);
  const ok = body.ok === true;
  const code = String(body.code || (ok ? 'ok' : 'E_SDK')).trim() || 'E_SDK';
  const info = describeProbeCode(code);

  const attempts: ProbeAttemptView[] = (body.attempts ?? []).map((item) => ({
    url: redactUrl(item?.url || ''),
    httpStatus: item?.http_status ?? null,
    contentType: String(item?.content_type || ''),
    verdict: String(item?.verdict || ''),
  }));
  const last = attempts.length > 0 ? attempts[attempts.length - 1] : null;

  const requestUrl = redactUrl(body.request_url || '') || (last?.url ?? '');
  const contentType = String(body.content_type || last?.contentType || '');
  const httpStatus = body.http_status ?? last?.httpStatus ?? null;
  const resolvedBaseUrl = redactUrl(body.resolved_base_url || '');

  const notes: string[] = [];
  if (code === 'E_NON_JSON') {
    notes.push(contentType ? `实测 Content-Type：${contentType}。` : '实测响应不是 application/json。');
  }
  if (code === 'E_NOT_FOUND' && requestUrl) {
    notes.push(`最后尝试的地址：${requestUrl}。`);
  }
  if ((code === 'E_NOT_FOUND' || code === 'E_NON_JSON') && resolvedBaseUrl) {
    notes.push(`探测已找到可用地址：${resolvedBaseUrl}。`);
  }

  const hint = [info.hint, ...notes].filter(Boolean).join(' ');

  return {
    tone: ok ? 'ok' : 'bad',
    code,
    title: info.title,
    hint,
    message: String(body.message || ''),
    httpStatus,
    contentType,
    requestUrl,
    requestId: String(body.request_id || ''),
    resolvedBaseUrl,
    model: String(body.model || ''),
    latencyMs: Number(body.latency_ms || 0),
    reply: String(body.reply || ''),
    attempts,
  };
}

/** 模型候选来源：服务商返回 / 已保存档案 / 本地预设。 */
export type ModelSuggestionSource = 'provider' | 'profile' | 'preset';

export interface ModelSuggestion {
  id: string;
  source: ModelSuggestionSource;
  sourceLabel: string;
  note?: string;
}

const SOURCE_LABEL: Record<ModelSuggestionSource, string> = {
  provider: '服务商返回',
  profile: '已保存档案',
  preset: '本地预设',
};

/** 合并三处模型 ID 候选，按 provider > profile > preset 去重保序。 */
export function mergeModelSuggestions(input: {
  provider?: string[];
  profiles?: Array<Partial<ModelProfile>>;
  presets?: Array<Partial<ModelPreset>>;
}): ModelSuggestion[] {
  const seen = new Map<string, ModelSuggestion>();
  const push = (id: string, source: ModelSuggestionSource, note?: string) => {
    const key = String(id || '').trim();
    if (!key || seen.has(key)) return;
    seen.set(key, { id: key, source, sourceLabel: SOURCE_LABEL[source], note });
  };
  for (const id of input.provider ?? []) push(id, 'provider');
  for (const profile of input.profiles ?? []) {
    push(String(profile?.model || ''), 'profile', String(profile?.name || ''));
  }
  for (const preset of input.presets ?? []) {
    push(String(preset?.model || ''), 'preset', String(preset?.label || preset?.id || ''));
  }
  return Array.from(seen.values());
}

