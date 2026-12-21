import { apiClient } from './api-client';

export interface ProjectKnowledgeEntry {
  id: string;
  claim: string;
  source_id: string;
  quote: string;
}

export interface ProjectKnowledgeContent {
  entries: ProjectKnowledgeEntry[];
  notes: string;
}

export interface ProjectKnowledgeDocument {
  session_id: string;
  knowledge_id: string;
  revision: number;
  content: ProjectKnowledgeContent;
}

export interface ProjectKnowledgeSource {
  source_id: string;
  url: string;
  final_url: string;
  title: string;
  content_sha256: string;
  retrieved_at: string;
  revision: number;
  source_changed?: boolean;
}

export interface ProjectKnowledgeSourceFull extends ProjectKnowledgeSource {
  text: string;
}

export interface ProjectKnowledgeSnapshot {
  document: ProjectKnowledgeDocument | null;
  sources: ProjectKnowledgeSource[];
}

export interface SaveProjectKnowledgeRequest {
  content: ProjectKnowledgeContent;
  base_revision: number;
  client_request_id: string;
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function revision(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

function normalizeEntry(value: unknown): ProjectKnowledgeEntry | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const id = text(source.id);
  const sourceId = text(source.source_id);
  if (!id || !sourceId) return null;
  return { id, claim: text(source.claim), source_id: sourceId, quote: text(source.quote) };
}

export function normalizeKnowledgeContent(value: unknown): ProjectKnowledgeContent {
  const source = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  return {
    entries: Array.isArray(source.entries)
      ? source.entries.map(normalizeEntry).filter((item): item is ProjectKnowledgeEntry => item !== null)
      : [],
    notes: text(source.notes),
  };
}

export function normalizeKnowledgeDocument(value: unknown): ProjectKnowledgeDocument | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  return {
    session_id: text(source.session_id),
    knowledge_id: text(source.knowledge_id),
    revision: revision(source.revision),
    content: normalizeKnowledgeContent(source.content),
  };
}

export function normalizeKnowledgeSource(value: unknown): ProjectKnowledgeSource | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const sourceId = text(source.source_id);
  if (!sourceId) return null;
  return {
    source_id: sourceId,
    url: text(source.url),
    final_url: text(source.final_url),
    title: text(source.title),
    content_sha256: text(source.content_sha256),
    retrieved_at: text(source.retrieved_at),
    revision: revision(source.revision),
    ...(source.source_changed === true ? { source_changed: true } : {}),
  };
}

export function normalizeKnowledgeSourceFull(value: unknown): ProjectKnowledgeSourceFull | null {
  const source = normalizeKnowledgeSource(value);
  if (!source) return null;
  return { ...source, text: text((value as Record<string, unknown>).text) };
}

export function normalizeKnowledgeSnapshot(value: unknown): ProjectKnowledgeSnapshot | null {
  if (!value || typeof value !== 'object') return null;
  const source = value as Record<string, unknown>;
  const document = normalizeKnowledgeDocument(source.document);
  if (!document) return null;
  return {
    document,
    sources: Array.isArray(source.sources)
      ? source.sources.map(normalizeKnowledgeSource)
        .filter((item): item is ProjectKnowledgeSource => item !== null)
      : [],
  };
}

async function getSnapshot(sessionId: string): Promise<ProjectKnowledgeSnapshot> {
  const raw = await apiClient.requestLegacy<Record<string, unknown>>(
    `/agent/sessions/${encodeURIComponent(sessionId)}/knowledge`
  );
  const snapshot = normalizeKnowledgeSnapshot(raw);
  if (!snapshot) throw new Error('服务端返回的项目知识无效');
  return snapshot;
}

export const projectKnowledgeApi = {
  getKnowledge(sessionId: string): Promise<ProjectKnowledgeSnapshot> {
    return getSnapshot(sessionId);
  },

  async getSource(sessionId: string, sourceId: string): Promise<ProjectKnowledgeSourceFull> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/knowledge/sources/${encodeURIComponent(sourceId)}`
    );
    const source = normalizeKnowledgeSourceFull(raw?.source ?? raw);
    if (!source) throw new Error('服务端返回的来源正文无效');
    return source;
  },

  async readSource(sessionId: string, body: { url: string }): Promise<ProjectKnowledgeSourceFull> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/knowledge/read`,
      { method: 'POST', body: JSON.stringify(body) }
    );
    const source = normalizeKnowledgeSourceFull(raw?.source ?? raw);
    if (!source) throw new Error('服务端返回的来源正文无效');
    return source;
  },

  async saveKnowledge(
    sessionId: string,
    body: SaveProjectKnowledgeRequest
  ): Promise<ProjectKnowledgeDocument> {
    const raw = await apiClient.requestLegacy<Record<string, unknown>>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/knowledge`,
      { method: 'PUT', body: JSON.stringify(body) }
    );
    const document = normalizeKnowledgeDocument(raw?.document ?? raw);
    if (!document) throw new Error('服务端返回的项目知识无效');
    return document;
  },
};
