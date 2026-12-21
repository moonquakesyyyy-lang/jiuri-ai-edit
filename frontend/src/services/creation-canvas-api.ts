import { ApiError, apiClient } from './api-client';
import { parseCreationCanvasFlow } from '@/types/creation-canvas';
import type { CreationCanvasDocument, CreationCanvasExecutionResponse, CreationCanvasRequest } from '@/types/creation-canvas';

function path(sessionId: string, canvasId: string) {
  return `/projects/${encodeURIComponent(sessionId)}/canvases/${encodeURIComponent(canvasId)}`;
}

function executionPath(sessionId: string, canvasId: string, requestId: string) {
  return `${path(sessionId, canvasId)}/executions/${encodeURIComponent(requestId)}`;
}

export const creationCanvasApi = {
  async flow(sessionId: string) {
    if (apiClient.isMockEnabled()) return null;
    const result = await apiClient.requestLegacy<{ flow?: unknown }>(
      `/agent/sessions/${encodeURIComponent(sessionId)}/creation`,
    );
    return parseCreationCanvasFlow(result?.flow, sessionId);
  },
  async get(sessionId: string, canvasId: string): Promise<CreationCanvasDocument | null> {
    if (apiClient.isMockEnabled()) return null;
    try {
      return await apiClient.requestLegacy<CreationCanvasDocument>(
        `${path(sessionId, canvasId)}?project_id=${encodeURIComponent(sessionId)}`);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404 && error.code === 'E_CANVAS_NOT_FOUND') return null;
      throw error;
    }
  },
  save(document: CreationCanvasDocument, expectedRevision: number): Promise<CreationCanvasDocument> {
    if (apiClient.isMockEnabled()) {
      return Promise.resolve({ ...structuredClone(document), revision: expectedRevision + 1 });
    }
    return apiClient.requestLegacy<CreationCanvasDocument>(path(document.session_id, document.canvas_id), {
      method: 'PUT',
      body: JSON.stringify({ project_id: document.project_id, owner_scope: document.owner_scope,
        expected_revision: expectedRevision, document }),
    });
  },
  execute(sessionId: string, canvasId: string, request: CreationCanvasRequest,
    sourceVersion: string): Promise<CreationCanvasExecutionResponse> {
    const { canvas_revision, ...binding } = request;
    return apiClient.requestLegacy<CreationCanvasExecutionResponse>(
      `${path(sessionId, canvasId)}/execute`, {
        method: 'POST',
        body: JSON.stringify({ ...binding, project_id: sessionId, expected_revision: canvas_revision,
          source_version: sourceVersion }),
      });
  },
  getExecution(sessionId: string, canvasId: string, requestId: string) {
    return apiClient.requestLegacy<CreationCanvasExecutionResponse>(
      `${executionPath(sessionId, canvasId, requestId)}?project_id=${encodeURIComponent(sessionId)}`,
    );
  },
  recoverExecution(sessionId: string, canvasId: string, requestId: string) {
    return apiClient.requestLegacy<CreationCanvasExecutionResponse>(
      `${executionPath(sessionId, canvasId, requestId)}/recover`, {
        method: 'POST', body: JSON.stringify({ project_id: sessionId }),
      });
  },
};
