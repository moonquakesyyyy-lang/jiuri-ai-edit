import { apiClient } from './api-client';

export type AgentRunChangeKind = 'plan' | 'story_draft' | 'speech_draft';

export interface AgentRunChangeEvidence {
  event_seq: number;
  event_type: string;
  run_id: string;
  tool_call_id: string;
  tool: string;
}

export interface AgentRunChange {
  change_id: string;
  kind: AgentRunChangeKind;
  label: string;
  before_revision: number;
  after_revision: number;
  current_revision: number;
  reversible: boolean;
  undo_blocked_code: string;
  undo_blocked_reason: string;
  summary: {
    mode?: string;
    shot_count?: number;
    before_shot_count?: number;
    options_changed?: string[];
    title?: string;
    episode_count?: number;
    segment_count?: number;
    changed_fields?: string[];
  };
  evidence: AgentRunChangeEvidence;
}

export interface AgentRunChangesResponse {
  ok: boolean;
  session_id: string;
  run_id: string;
  target_revisions: {
    plan: number;
    story_draft: number;
    speech_draft: number;
  };
  changes: AgentRunChange[];
  undoable_count: number;
}

export interface AgentRunChangeUndoRequest {
  expected_revision: number;
  client_request_id: string;
  confirm_undo: true;
}

export interface AgentRunChangeUndoResult {
  ok: boolean;
  session_id: string;
  run_id: string;
  change_id: string;
  kind: AgentRunChangeKind;
  before_revision: number;
  after_revision: number;
  restored_revision: number;
  client_request_id: string;
  duplicate: boolean;
}

function sessionPath(sessionId: string, runId: string): string {
  return `/agent/sessions/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}/changes`;
}

export const agentRunChangesApi = {
  async list(sessionId: string, runId: string): Promise<AgentRunChangesResponse> {
    return apiClient.requestLegacy<AgentRunChangesResponse>(sessionPath(sessionId, runId));
  },

  async undo(
    sessionId: string,
    runId: string,
    changeId: string,
    body: AgentRunChangeUndoRequest
  ): Promise<AgentRunChangeUndoResult> {
    return apiClient.requestLegacy<AgentRunChangeUndoResult>(
      `${sessionPath(sessionId, runId)}/${encodeURIComponent(changeId)}/undo`,
      { method: 'POST', body: JSON.stringify(body), timeoutMs: 30000 }
    );
  },
};
