import { ApiError, apiClient } from './api-client';
import type {
  CanvasRunCancelResponse,
  CanvasRunExecuteRequest,
  CanvasRunExecuteResponse,
  CanvasRunPrepareRequest,
  CanvasRunPrepareResponse,
  CanvasRunRecoverResponse,
  CanvasRunsProjectionResponse,
} from '@/types/creation-canvas-run';

function runsBase(sessionId: string, canvasId: string): string {
  return `/projects/${encodeURIComponent(sessionId)}/canvases/${encodeURIComponent(canvasId)}/runs`;
}

export const creationCanvasRunApi = {
  async getProjection(sessionId: string, canvasId: string): Promise<CanvasRunsProjectionResponse | null> {
    if (apiClient.isMockEnabled()) return null;
    try {
      return await apiClient.requestLegacy<CanvasRunsProjectionResponse>(
        `${runsBase(sessionId, canvasId)}?project_id=${encodeURIComponent(sessionId)}`,
      );
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 501)) {
        return null;
      }
      throw error;
    }
  },

  prepare(
    sessionId: string,
    canvasId: string,
    payload: CanvasRunPrepareRequest,
  ): Promise<CanvasRunPrepareResponse> {
    return apiClient.requestLegacy<CanvasRunPrepareResponse>(
      `${runsBase(sessionId, canvasId)}/prepare`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  execute(
    sessionId: string,
    canvasId: string,
    payload: CanvasRunExecuteRequest,
  ): Promise<CanvasRunExecuteResponse> {
    return apiClient.requestLegacy<CanvasRunExecuteResponse>(
      `${runsBase(sessionId, canvasId)}/execute`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  cancel(
    sessionId: string,
    canvasId: string,
    runId: string,
  ): Promise<CanvasRunCancelResponse> {
    return apiClient.requestLegacy<CanvasRunCancelResponse>(
      `${runsBase(sessionId, canvasId)}/${encodeURIComponent(runId)}/cancel`,
      {
        method: 'POST',
      },
    );
  },

  recover(
    sessionId: string,
    canvasId: string,
    runId: string,
  ): Promise<CanvasRunRecoverResponse> {
    return apiClient.requestLegacy<CanvasRunRecoverResponse>(
      `${runsBase(sessionId, canvasId)}/${encodeURIComponent(runId)}/recover?project_id=${encodeURIComponent(sessionId)}`,
    );
  },
};
