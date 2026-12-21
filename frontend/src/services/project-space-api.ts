import { apiClient } from './api-client';
import type { ProjectSpaceRecord } from './agent-session-api';

export interface ProjectSpaceDetailRecord extends ProjectSpaceRecord {
  source_version?: string;
  available_source_version?: string;
}

export interface ProjectCopyInput {
  baseRevision: number;
  sourceVersion: string;
  clientRequestId: string;
  title?: string;
}

export const projectSpaceApi = {
  list(query = '', archived = false, limit = 200) {
    const params = new URLSearchParams({ query, archived: String(archived), limit: String(limit) });
    return apiClient.requestLegacy<{ projects: ProjectSpaceRecord[]; count: number }>(`/projects?${params}`);
  },
  detail(sessionId: string) {
    return apiClient.requestLegacy<ProjectSpaceDetailRecord>(`/projects/${encodeURIComponent(sessionId)}`);
  },
  async copy(sessionId: string, input: ProjectCopyInput) {
    const inputDigest = JSON.stringify([sessionId, input]);
    const existing = copyInputs.get(input.clientRequestId);
    if (existing && existing.digest !== inputDigest) {
      throw new Error('同一复制请求不能修改源版本或标题。');
    }
    copyInputs.set(input.clientRequestId, { digest: inputDigest, completed: false });
    let request = copyPendingRequests.get(input.clientRequestId);
    if (!request) {
      request = apiClient.requestLegacy<ProjectSpaceDetailRecord>(
        `/projects/${encodeURIComponent(sessionId)}/copy`, {
          method: 'POST',
          timeoutMs: 15_000,
          body: JSON.stringify({
            base_revision: input.baseRevision,
            source_version: input.sourceVersion,
            client_request_id: input.clientRequestId,
            ...(input.title ? { title: input.title } : {}),
          }),
        }).then((result) => {
          copyInputs.set(input.clientRequestId, { digest: inputDigest, completed: true, result });
          return result;
        }).finally(() => copyPendingRequests.delete(input.clientRequestId));
      copyPendingRequests.set(input.clientRequestId, request);
    }
    return request;
  },
  clearCopyState(clientRequestId?: string) {
    if (clientRequestId) {
      copyInputs.delete(clientRequestId);
      copyPendingRequests.delete(clientRequestId);
      return;
    }
    copyInputs.clear(); copyPendingRequests.clear();
  },
  async assetMediaUrl(sessionId: string, assetId: string) {
    const item = await apiClient.requestLegacy<{ media_url: string }>(
      `/projects/${encodeURIComponent(sessionId)}/assets/${encodeURIComponent(assetId)}`);
    return item.media_url;
  },
  task(sessionId: string, taskId: string) {
    return apiClient.requestLegacy<{ task_id: string; state: string; result?: { output_files?: string[]; output_media_urls?: string[] } }>(
      `/projects/${encodeURIComponent(sessionId)}/tasks/${encodeURIComponent(taskId)}`);
  },
  rename(sessionId: string, title: string, revision: number) {
    return apiClient.requestLegacy<ProjectSpaceRecord>(`/projects/${encodeURIComponent(sessionId)}/title`, {
      method: 'PUT', body: JSON.stringify({ title, revision }),
    });
  },
  archive(sessionId: string, archived: boolean, revision: number) {
    return apiClient.requestLegacy<ProjectSpaceRecord>(`/projects/${encodeURIComponent(sessionId)}/archive`, {
      method: 'PUT', body: JSON.stringify({ archived, revision }),
    });
  },
  move(sessionId: string, workspace: string, revision: number, clientRequestId: string) {
    return apiClient.requestLegacy<ProjectSpaceDetailRecord>(`/projects/${encodeURIComponent(sessionId)}/move`, {
      method: 'PUT', body: JSON.stringify({ workspace, revision, client_request_id: clientRequestId }),
    });
  },
  remove(sessionId: string, revision: number, clientRequestId: string) {
    const params = new URLSearchParams({ revision: String(revision), client_request_id: clientRequestId });
    return apiClient.requestLegacy<{ session_id: string; deleted: boolean }>(
      `/projects/${encodeURIComponent(sessionId)}?${params}`, { method: 'DELETE' });
  },
};

const copyInputs = new Map<string, {
  digest: string;
  completed: boolean;
  result?: ProjectSpaceDetailRecord;
}>();
const copyPendingRequests = new Map<string, Promise<ProjectSpaceDetailRecord>>();
