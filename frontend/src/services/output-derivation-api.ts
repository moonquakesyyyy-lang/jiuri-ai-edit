import { ApiError, apiClient } from './api-client';

export interface OutputDerivationSelection {
  parent_task_id: string;
  output_index: number;
}

export interface OutputDerivationSummary extends OutputDerivationSelection {
  shots: number;
  duration: number;
  width: number;
  height: number;
  fps: number;
  output_sha256: string;
  [key: string]: unknown;
}

export interface OutputDerivationPreparation {
  source_version: string;
  summary: OutputDerivationSummary;
}

export interface OutputDerivationRequest extends OutputDerivationSelection {
  source_version: string;
  base_plan_revision: number;
  replace_existing_plan: boolean;
  client_request_id: string;
}

export interface OutputDerivationResult {
  ready: true;
  plan: { session_id: string; revision: number; plan_id?: string; [key: string]: unknown };
  summary: OutputDerivationSummary;
  validation: { ok: true; [key: string]: unknown };
}

function invalid(): never {
  throw new ApiError('派生接口返回的数据不完整或与当前选择不一致，请重试核对。', 502, 'E_OUTPUT_DERIVATION_RESPONSE');
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) invalid();
  return value as Record<string, unknown>;
}

function sourceVersion(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()
    || value.length > 128 * 1024 || new TextEncoder().encode(value).byteLength > 128 * 1024) invalid();
  return value;
}

function summary(value: unknown, selection: OutputDerivationSelection): OutputDerivationSummary {
  const result = record(value);
  if (result.parent_task_id !== selection.parent_task_id || result.output_index !== selection.output_index
    || typeof result.output_sha256 !== 'string' || !/^[a-f\d]{64}$/i.test(result.output_sha256)) invalid();
  for (const key of ['shots', 'duration', 'width', 'height', 'fps']) {
    if (typeof result[key] !== 'number' || !Number.isFinite(result[key]) || result[key] <= 0) invalid();
  }
  for (const key of ['shots', 'width', 'height']) {
    if (!Number.isSafeInteger(result[key])) invalid();
  }
  return result as OutputDerivationSummary;
}

export const outputDerivationApi = {
  async prepare(sessionId: string, body: OutputDerivationSelection): Promise<OutputDerivationPreparation> {
    const raw = record(await apiClient.requestLegacy<unknown>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/output-derivation/prepare`,
      { method: 'POST', body: JSON.stringify(body), timeoutMs: 120_000 }
    ));
    const version = sourceVersion(raw.source_version);
    return { source_version: version, summary: summary(raw.summary, body) };
  },

  async plan(sessionId: string, body: OutputDerivationRequest): Promise<OutputDerivationResult> {
    sourceVersion(body.source_version);
    const raw = record(await apiClient.requestLegacy<unknown>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/output-derivation/plan`,
      { method: 'POST', body: JSON.stringify(body) }
    ));
    const plan = record(raw.plan);
    const validation = record(raw.validation);
    if (raw.ready !== true || validation.ok !== true || plan.session_id !== sessionId
      || typeof plan.revision !== 'number' || !Number.isSafeInteger(plan.revision)
      || plan.revision !== body.base_plan_revision + 1) invalid();
    return {
      ready: true,
      plan: plan as OutputDerivationResult['plan'],
      summary: summary(raw.summary, body),
      validation: validation as OutputDerivationResult['validation'],
    };
  },
};
