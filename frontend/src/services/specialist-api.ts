import { apiClient } from './api-client';

export type SpecialistRole = 'research' | 'script' | 'material_review' | 'output_review';

export interface SpecialistFinding {
  point: string;
  evidence: string;
  source_ids: string[];
  severity: 'info' | 'warning' | 'critical';
}

export interface SpecialistReport {
  summary: string;
  findings: SpecialistFinding[];
  next_actions: string[];
  confidence: 'low' | 'medium' | 'high';
  limitations: string;
}

export interface SpecialistRoleResult {
  role: SpecialistRole;
  label: string;
  ok: boolean;
  report?: SpecialistReport;
  error?: { code?: string; message?: string };
  elapsed_ms?: number;
}

export interface SpecialistRun {
  subtask_id: string;
  objective: string;
  roles: SpecialistRole[];
  reports: SpecialistRoleResult[];
  partial: boolean;
  all_failed: boolean;
  evidence_digest: string;
  evidence_stale: boolean;
  model_calls: number;
  failed_roles: SpecialistRole[];
  created_at: string;
  elapsed_ms: number;
  seq?: number;
}

export interface SpecialistRequest {
  roles: SpecialistRole[];
  objective: string;
  client_request_id: string;
  confirm_model_calls: boolean;
}

const ROLE_LABELS: Record<SpecialistRole, string> = {
  research: '资料研究',
  script: '脚本策划',
  material_review: '素材复核',
  output_review: '成片复核',
};

export const SPECIALIST_ROLES: { id: SpecialistRole; label: string; hint: string }[] = [
  { id: 'research', label: '资料研究', hint: '检查来源证据、缺口与冲突' },
  { id: 'script', label: '脚本策划', hint: '优化开头、节奏和镜头建议' },
  { id: 'material_review', label: '素材复核', hint: '检查时长、画质、音轨与覆盖' },
  { id: 'output_review', label: '成片复核', hint: '检查已有任务和验收风险' },
];

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function role(value: unknown): SpecialistRole | null {
  return value === 'research' || value === 'script' || value === 'material_review' || value === 'output_review'
    ? value : null;
}

function finding(value: unknown): SpecialistFinding | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const point = text(source.point);
  if (!point) return null;
  const sourceIds = Array.isArray(source.source_ids)
    ? source.source_ids.filter((item): item is string => typeof item === 'string') : [];
  const severity = source.severity === 'warning' || source.severity === 'critical' ? source.severity : 'info';
  return { point, evidence: text(source.evidence), source_ids: sourceIds, severity };
}

function report(value: unknown): SpecialistReport | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const source = value as Record<string, unknown>;
  const findings = Array.isArray(source.findings)
    ? source.findings.map(finding).filter((item): item is SpecialistFinding => item !== null) : [];
  const actions = Array.isArray(source.next_actions)
    ? source.next_actions.filter((item): item is string => typeof item === 'string') : [];
  const confidence = source.confidence === 'high' || source.confidence === 'medium' ? source.confidence : 'low';
  return {
    summary: text(source.summary), findings, next_actions: actions.slice(0, 5),
    confidence, limitations: text(source.limitations),
  };
}

function roleResult(value: unknown): SpecialistRoleResult | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const id = role(source.role);
  if (!id) return null;
  const error = source.error && typeof source.error === 'object'
    ? source.error as Record<string, unknown> : {};
  return {
    role: id, label: text(source.label) || ROLE_LABELS[id], ok: source.ok === true,
    report: report(source.report),
    error: Object.keys(error).length ? { code: text(error.code), message: text(error.message) } : undefined,
    elapsed_ms: Number.isFinite(source.elapsed_ms) ? Number(source.elapsed_ms) : 0,
  };
}

export function normalizeSpecialistRun(value: unknown): SpecialistRun | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const id = text(source.subtask_id);
  if (!id) return null;
  const roles = Array.isArray(source.roles) ? source.roles.map(role).filter((item): item is SpecialistRole => item !== null) : [];
  const reports = Array.isArray(source.reports)
    ? source.reports.map(roleResult).filter((item): item is SpecialistRoleResult => item !== null) : [];
  const failed = Array.isArray(source.failed_roles)
    ? source.failed_roles.map(role).filter((item): item is SpecialistRole => item !== null) : [];
  return {
    subtask_id: id, objective: text(source.objective), roles, reports,
    partial: source.partial === true, all_failed: source.all_failed === true,
    evidence_digest: text(source.evidence_digest), evidence_stale: source.evidence_stale === true,
    model_calls: Number.isFinite(source.model_calls) ? Number(source.model_calls) : 0,
    failed_roles: failed, created_at: text(source.created_at),
    elapsed_ms: Number.isFinite(source.elapsed_ms) ? Number(source.elapsed_ms) : 0,
    seq: Number.isFinite(source.seq) ? Number(source.seq) : undefined,
  };
}

function normalizeRuns(value: unknown): SpecialistRun[] {
  const source = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  return Array.isArray(source.runs)
    ? source.runs.map(normalizeSpecialistRun).filter((item): item is SpecialistRun => item !== null) : [];
}

export const specialistApi = {
  async list(sessionId: string): Promise<SpecialistRun[]> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/specialists`
    );
    return normalizeRuns(raw);
  },

  async run(sessionId: string, body: SpecialistRequest): Promise<SpecialistRun> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/specialists`,
      { method: 'POST', body: JSON.stringify(body), timeoutMs: 120000 },
    );
    const result = normalizeSpecialistRun(raw);
    if (!result) throw new Error('服务端返回的专家分析无效');
    return result;
  },
};
