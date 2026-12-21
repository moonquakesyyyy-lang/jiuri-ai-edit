import { ApiError, apiClient } from './api-client';

export interface SentenceCue {
  cue_id: string;
  start: number;
  end: number;
  text: string;
}

export interface SentenceSourceFingerprint {
  sha256?: string;
  path: string;
  size: number;
  mtime_ns: number;
}

export interface SentenceDocument {
  asset_id: string;
  revision: number;
  cues: SentenceCue[];
  source_fingerprint: SentenceSourceFingerprint;
}

export interface SentenceDocumentsResult {
  documents: SentenceDocument[];
  selection_version: string;
}

export interface SaveSentenceDocumentRequest {
  text: string;
  base_revision: number;
  client_request_id: string;
}

export interface ImportSubtitleRequest {
  asset_id: string;
  subtitle_revision: number;
  base_revision: number;
  client_request_id: string;
}

export interface SentenceSelection {
  asset_id: string;
  revision: number;
  cue_id: string;
}

export interface SentencePlanRequest {
  selection_version: string;
  base_plan_revision: number;
  replace_existing_plan: boolean;
  client_request_id: string;
  selections: SentenceSelection[];
}

export interface SentencePlanCheck {
  name: string;
  ok: boolean;
  message: string;
  [key: string]: unknown;
}

export interface SentencePlanValidation {
  ok: boolean;
  checks: SentencePlanCheck[];
  blockers: string[];
  [key: string]: unknown;
}

export interface SentencePlanResult {
  ready: true;
  plan: Record<string, unknown>;
  validation: SentencePlanValidation;
}

function invalid(message: string): never {
  throw new ApiError(message, 502, 'E_SENTENCE_RESPONSE');
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    invalid('服务端返回的句段数据无效');
  }
  return value as Record<string, unknown>;
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function revision(value: unknown, label: string): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) {
    invalid(`${label}版本无效`);
  }
  return value;
}

function integer(value: unknown, label: string): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 0) {
    invalid(`${label}无效`);
  }
  return value;
}

function normalizeFingerprint(value: unknown): SentenceSourceFingerprint {
  const source = record(value);
  const path = text(source.path).trim();
  if (!path) invalid('句段源文件指纹缺少路径');
  return {
    path,
    ...(typeof source.sha256 === 'string' ? { sha256: source.sha256 } : {}),
    size: integer(source.size, '句段源文件大小'),
    mtime_ns: integer(source.mtime_ns, '句段源文件时间'),
  };
}

function normalizePlanValidation(value: unknown): SentencePlanValidation {
  const source = record(value);
  if (typeof source.ok !== 'boolean' || !Array.isArray(source.checks)
    || !Array.isArray(source.blockers)) {
    invalid('句段计划校验结果无效');
  }
  return {
    ...source,
    ok: source.ok,
    checks: source.checks.map(check => {
      const item = record(check);
      return {
        ...item,
        name: text(item.name),
        ok: item.ok === true,
        message: text(item.message),
      };
    }),
    blockers: source.blockers.filter((item): item is string => typeof item === 'string'),
  };
}

export function normalizeSentenceDocument(value: unknown): SentenceDocument {
  const source = record(value);
  const assetId = text(source.asset_id).trim();
  if (!assetId) invalid('句段文档缺少素材来源');
  const cuesSource = source.cues;
  if (!Array.isArray(cuesSource)) invalid('句段文档缺少句子列表');
  const cueIds = new Set<string>();
  const cues = cuesSource.map((value, index) => {
    const cue = record(value);
    const cueId = text(cue.cue_id).trim();
    const start = cue.start;
    const end = cue.end;
    if (!cueId || cueIds.has(cueId)) invalid(`第 ${index + 1} 句编号缺失或重复`);
    if (typeof start !== 'number' || !Number.isFinite(start) || start < 0
      || typeof end !== 'number' || !Number.isFinite(end) || end <= start) {
      invalid(`第 ${index + 1} 句时间范围无效`);
    }
    cueIds.add(cueId);
    return { cue_id: cueId, start, end, text: text(cue.text) };
  });
  return {
    asset_id: assetId,
    revision: revision(source.revision, '句段文档'),
    cues,
    source_fingerprint: normalizeFingerprint(source.source_fingerprint),
  };
}

export const sentenceEditApi = {
  async importSubtitle(
    sessionId: string,
    body: Readonly<ImportSubtitleRequest>
  ): Promise<SentenceDocument> {
    const raw = await apiClient.requestLegacy<unknown>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/sentences/import-subtitle`,
      { method: 'POST', body: JSON.stringify(body) }
    );
    return normalizeSentenceDocument(raw);
  },

  async getSessionSentences(sessionId: string): Promise<SentenceDocumentsResult> {
    const raw = await apiClient.requestLegacy<unknown>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/sentences`
    );
    const source = record(raw);
    if (!Array.isArray(source.documents)) invalid('服务端返回的句段列表无效');
    const selectionVersion = text(source.selection_version).trim();
    if (!selectionVersion) invalid('服务端返回的句段选择版本无效');
    return {
      documents: source.documents.map(normalizeSentenceDocument),
      selection_version: selectionVersion,
    };
  },

  async saveAssetSentences(
    sessionId: string,
    assetId: string,
    body: SaveSentenceDocumentRequest
  ): Promise<SentenceDocument> {
    const raw = await apiClient.requestLegacy<unknown>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/sentences/${encodeURIComponent(assetId)}`,
      { method: 'PUT', body: JSON.stringify(body) }
    );
    return normalizeSentenceDocument(raw);
  },

  async planSentences(sessionId: string, body: SentencePlanRequest): Promise<SentencePlanResult> {
    const raw = await apiClient.requestLegacy<unknown>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/sentences/plan`,
      { method: 'POST', body: JSON.stringify(body) }
    );
    const source = record(raw);
    if (source.ready !== true || !source.plan || typeof source.plan !== 'object'
      || Array.isArray(source.plan)) {
      invalid('句段计划尚未就绪');
    }
    return {
      ready: true,
      plan: source.plan as Record<string, unknown>,
      validation: normalizePlanValidation(source.validation),
    };
  },
};
