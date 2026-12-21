import { apiClient } from './api-client';
import type { ShotMappingItem, TaskOptions } from '../types/task';

export type CreationWorkflowId = 'mix' | 'replicate';
export type CreationFlowState = 'ready' | 'running' | 'waiting_confirmation' | 'blocked' | 'complete';
export type CreationStepState = 'pending' | 'ready' | 'running' | 'waiting_confirmation' | 'blocked' | 'complete';
export type CreationActionKind =
  | 'save_brief' | 'inspect_materials' | 'analyze_reference' | 'observe' | 'propose_plan'
  | 'review_plan' | 'open_reference' | 'preview' | 'prepare_render' | 'confirm'
  | 'review_outputs' | 'recover' | 'none';
export type CreationAspectRatio = '' | '9:16' | '16:9' | '1:1' | '4:3' | '3:4';

export interface CreationBriefContent {
  schema_version: 1;
  workflow: CreationWorkflowId;
  title: string;
  objective: string;
  audience: string;
  product_facts: string;
  style: string;
  constraints: string;
  output_count: number | null;
  target_duration_seconds: number | null;
  aspect_ratio: CreationAspectRatio;
  reference_asset_id: string;
}

export interface CreationBrief {
  session_id: string;
  brief_id: string;
  revision: number;
  content: CreationBriefContent;
  created_at: string;
  updated_at: string;
}

export interface CreationFlowArtifact {
  name: string;
  path: string;
  exists: boolean;
}

export interface CreationFlowStep {
  id: string;
  label: string;
  state: CreationStepState;
  detail: string;
  task_id?: string;
  artifacts?: CreationFlowArtifact[];
}

export interface CreationNextAction {
  kind: CreationActionKind;
  label: string;
  enabled: boolean;
  reason?: string;
}

export interface CreationFlow {
  checkpoint_resume?: ContinueCreationRequest;
  session_id: string;
  source_version: string;
  workflow: CreationWorkflowId;
  state: CreationFlowState;
  steps: CreationFlowStep[];
  next_action: CreationNextAction;
  pending_confirmation_ids: string[];
  brief_revision: number;
  plan_revision: number;
  manifest_revision: number;
}

export interface CreationView {
  brief: CreationBrief | null;
  flow: CreationFlow | null;
}

export interface SaveCreationBriefRequest {
  content: CreationBriefContent;
  base_revision: number;
  client_request_id: string;
}

export interface ContinueCreationRequest {
  source_version: string;
  client_request_id: string;
}

export interface ContinueCreationResult {
  action: CreationActionKind;
  flow: CreationFlow;
  result?: Record<string, unknown>;
  stop_reason?: string;
  actions?: string[];
}

export interface CreateReferencePlanRequest {
  analysis_id: string;
  reference_asset_id: string;
  shots: ShotMappingItem[];
  options: TaskOptions;
  base_plan_revision: number;
  brief_revision: number;
  client_request_id: string;
  replace_existing_plan: boolean;
}

export interface CreateReferencePlanResult {
  ready: boolean;
  plan: Record<string, unknown> | null;
}

export class CreationContinueError extends Error {
  public flow: CreationFlow | null;
  public code: string;

  constructor(message: string, flow: CreationFlow | null = null, code = '') {
    super(message);
    this.name = 'CreationContinueError';
    this.flow = flow;
    this.code = code;
  }
}

export class CreationReferencePlanError extends Error {
  public code: string;

  constructor(message: string, code = '') {
    super(message);
    this.name = 'CreationReferencePlanError';
    this.code = code;
  }
}

const FLOW_STATES: CreationFlowState[] = ['ready', 'running', 'waiting_confirmation', 'blocked', 'complete'];
const STEP_STATES: CreationStepState[] = ['pending', 'ready', 'running', 'waiting_confirmation', 'blocked', 'complete'];
const ACTION_KINDS: CreationActionKind[] = [
  'save_brief', 'inspect_materials', 'analyze_reference', 'observe', 'propose_plan',
  'review_plan', 'open_reference', 'preview', 'prepare_render', 'confirm',
  'review_outputs', 'recover', 'none',
];
const ASPECT_RATIOS: CreationAspectRatio[] = ['', '9:16', '16:9', '1:1', '4:3', '3:4'];

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function count(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

function nullableInteger(value: unknown, min: number, max: number): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max ? value : null;
}

function nullableDuration(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0.1 && value <= 900 ? value : null;
}

export function emptyBriefContent(): CreationBriefContent {
  return {
    schema_version: 1,
    workflow: 'mix',
    title: '',
    objective: '',
    audience: '',
    product_facts: '',
    style: '',
    constraints: '',
    output_count: null,
    target_duration_seconds: null,
    aspect_ratio: '',
    reference_asset_id: '',
  };
}

export function normalizeBriefContent(value: unknown): CreationBriefContent {
  const source = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  return {
    schema_version: 1,
    workflow: source.workflow === 'replicate' ? 'replicate' : 'mix',
    title: text(source.title),
    objective: text(source.objective),
    audience: text(source.audience),
    product_facts: text(source.product_facts),
    style: text(source.style),
    constraints: text(source.constraints),
    output_count: nullableInteger(source.output_count, 1, 20),
    target_duration_seconds: nullableDuration(source.target_duration_seconds),
    aspect_ratio: ASPECT_RATIOS.includes(source.aspect_ratio as CreationAspectRatio)
      ? source.aspect_ratio as CreationAspectRatio : '',
    reference_asset_id: text(source.reference_asset_id),
  };
}

export function normalizeBrief(value: unknown): CreationBrief | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  return {
    session_id: text(source.session_id),
    brief_id: text(source.brief_id),
    revision: count(source.revision),
    content: normalizeBriefContent(source.content),
    created_at: text(source.created_at),
    updated_at: text(source.updated_at),
  };
}

function normalizeArtifact(value: unknown): CreationFlowArtifact | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  return { name: text(source.name), path: text(source.path), exists: source.exists === true };
}

function normalizeStep(value: unknown): CreationFlowStep | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const id = text(source.id);
  if (!id) return null;
  const artifacts = Array.isArray(source.artifacts)
    ? source.artifacts.map(normalizeArtifact).filter((item): item is CreationFlowArtifact => item !== null)
    : undefined;
  return {
    id,
    label: text(source.label) || id,
    state: STEP_STATES.includes(source.state as CreationStepState) ? source.state as CreationStepState : 'pending',
    detail: text(source.detail),
    ...(text(source.task_id) ? { task_id: text(source.task_id) } : {}),
    ...(artifacts?.length ? { artifacts } : {}),
  };
}

function errorMessage(value: unknown, depth = 0): string {
  if (!value || typeof value !== 'object' || depth > 3) return '';
  const source = value as Record<string, unknown>;
  const error = source.error;
  if (typeof error === 'string') return error;
  if (error && typeof error === 'object') {
    const message = (error as Record<string, unknown>).message;
    if (typeof message === 'string' && message) return message;
  }
  if (typeof source.message === 'string' && source.message) return source.message;
  if (typeof source.detail === 'string' && source.detail) return source.detail;
  if (source.result && typeof source.result === 'object') {
    const nested = errorMessage(source.result, depth + 1);
    if (nested) return nested;
  }
  return '';
}

function errorCode(value: unknown): string {
  if (!value || typeof value !== 'object') return '';
  const source = value as Record<string, unknown>;
  const error = source.error;
  if (error && typeof error === 'object') {
    const code = (error as Record<string, unknown>).code;
    if (typeof code === 'string') return code;
  }
  if (typeof source.code === 'string') return source.code;
  if (source.result && typeof source.result === 'object') return errorCode(source.result);
  return '';
}

export function normalizeFlow(value: unknown): CreationFlow | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const action = source.next_action && typeof source.next_action === 'object'
    ? source.next_action as Record<string, unknown> : {};
  const kind = ACTION_KINDS.includes(action.kind as CreationActionKind)
    ? action.kind as CreationActionKind : 'none';
  const resume = source.checkpoint_resume as Partial<ContinueCreationRequest> | undefined;
  return {
    ...(resume && /^[a-f0-9]{64}$/.test(text(resume.source_version)) && /^[A-Za-z0-9_-]{1,96}$/.test(text(resume.client_request_id))
      ? { checkpoint_resume: { source_version: resume.source_version!, client_request_id: resume.client_request_id! } } : {}),
    session_id: text(source.session_id),
    source_version: text(source.source_version),
    workflow: source.workflow === 'replicate' ? 'replicate' : 'mix',
    state: FLOW_STATES.includes(source.state as CreationFlowState) ? source.state as CreationFlowState : 'blocked',
    steps: Array.isArray(source.steps)
      ? source.steps.map(normalizeStep).filter((item): item is CreationFlowStep => item !== null) : [],
    next_action: {
      kind,
      label: text(action.label) || (kind === 'none' ? '暂无下一步' : '继续'),
      enabled: action.enabled === true,
      ...(text(action.reason) ? { reason: text(action.reason) } : {}),
    },
    pending_confirmation_ids: Array.isArray(source.pending_confirmation_ids)
      ? source.pending_confirmation_ids.filter((item): item is string => typeof item === 'string') : [],
    brief_revision: count(source.brief_revision),
    plan_revision: count(source.plan_revision),
    manifest_revision: count(source.manifest_revision),
  };
}

export const creationProjectApi = {
  async getCreation(sessionId: string): Promise<CreationView> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/creation`
    );
    return { brief: normalizeBrief(raw?.brief), flow: normalizeFlow(raw?.flow) };
  },

  async saveBrief(sessionId: string, body: SaveCreationBriefRequest): Promise<CreationBrief> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/creation/brief`,
      { method: 'PUT', body: JSON.stringify(body) }
    );
    const brief = normalizeBrief(raw?.brief ?? raw);
    if (!brief) throw new Error('服务端返回的项目档案无效');
    return brief;
  },

  async continueCreation(sessionId: string, body: ContinueCreationRequest, checkpoint = false): Promise<ContinueCreationResult> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/creation/${checkpoint ? 'advance' : 'continue'}`,
      { method: 'POST', body: JSON.stringify(body) }
    );
    const enveloped = typeof raw?.ok === 'boolean';
    const payload = enveloped && raw.result && typeof raw.result === 'object'
      ? raw.result as Record<string, unknown> : raw;
    if (enveloped && raw.ok === false) {
      const failureFlow = normalizeFlow(payload?.flow) ?? normalizeFlow(raw?.flow);
      throw new CreationContinueError(
        errorMessage(raw) || '创作流程未推进',
        failureFlow,
        errorCode(raw)
      );
    }
    const flow = normalizeFlow(payload?.flow) ?? normalizeFlow(raw?.flow);
    if (!flow) throw new Error('服务端返回的创作流程无效');
    const actionResult = payload?.result && typeof payload.result === 'object'
      ? payload.result as Record<string, unknown> : null;
    if (actionResult?.ok === false) {
      throw new CreationContinueError(
        errorMessage(actionResult) || '尚未找到上次续做的幂等结果证据',
        flow,
        errorCode(actionResult)
      );
    }
    return {
      action: ACTION_KINDS.includes((payload?.action ?? raw?.action) as CreationActionKind)
        ? (payload?.action ?? raw?.action) as CreationActionKind : 'none',
      flow,
      ...(typeof payload.stop_reason === 'string' ? { stop_reason: payload.stop_reason } : {}),
      ...(Array.isArray(payload.actions) ? { actions: payload.actions.filter((item): item is string => typeof item === 'string') } : {}),
      ...(actionResult ? { result: actionResult } : {}),
    };
  },

  async createReferencePlan(sessionId: string, body: CreateReferencePlanRequest): Promise<CreateReferencePlanResult> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/creation/reference-plan`,
      { method: 'POST', body: JSON.stringify(body) }
    );
    const enveloped = typeof raw?.ok === 'boolean';
    const payload = enveloped && raw.result && typeof raw.result === 'object'
      ? raw.result as Record<string, unknown> : raw;
    if (enveloped && raw.ok === false) {
      throw new CreationReferencePlanError(
        errorMessage(raw) || '镜头映射未进入项目方案',
        errorCode(raw)
      );
    }
    const ready = payload?.ready === true;
    if (!ready) {
      throw new CreationReferencePlanError(
        errorMessage(payload) || '镜头映射尚未满足项目方案条件',
        errorCode(payload)
      );
    }
    return {
      ready: true,
      plan: payload?.plan && typeof payload.plan === 'object'
        ? payload.plan as Record<string, unknown> : null,
    };
  },
};
