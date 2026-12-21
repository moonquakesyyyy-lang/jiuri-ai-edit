export type CanvasRunBackendKind =
  | 'task'
  | 'analysis'
  | 'generation'
  | 'creation_flow'
  | 'precut';

export type CanvasRunRuntimeState =
  | 'idle'
  | 'pending_confirmation'
  | 'queued'
  | 'running'
  | 'cancelling'
  | 'succeeded'
  | 'failed'
  | 'interrupted'
  | 'cancelled'
  | 'unknown';

export type CanvasActionKind =
  | 'workflow.mix'
  | 'workflow.replicate'
  | 'workflow.precut'
  | 'gen.image'
  | 'gen.video_t2v'
  | 'gen.video_i2v'
  | 'gen.video_r2v';

export interface CanvasNodeRunProjection {
  node_id: string;
  canvas_revision: number;
  upstream_digest: string;
  is_stale: boolean;
  action_kind: CanvasActionKind | string | null;
  backend_kind: CanvasRunBackendKind | null;
  ref_id: string | null;
  client_request_id: string | null;
  runtime_state: CanvasRunRuntimeState;
  error: string | null;
  outputs: Array<Record<string, unknown>>;
  cost_summary: Record<string, unknown> | null;
  updated_at: string | null;
  run_id?: string | null;
  can_cancel?: boolean;
}

export interface CanvasRunsProjectionResponse {
  canvas_id: string;
  project_id: string;
  session_id: string;
  canvas_revision: number;
  nodes: CanvasNodeRunProjection[];
}

export interface CanvasRunPrepareRequest {
  project_id: string;
  canvas_revision: number;
  node_id: string;
  action_kind: CanvasActionKind;
  params: Record<string, unknown>;
  client_request_id: string;
}

export interface CanvasRunPrepareResponse {
  snapshot_id: string;
  canvas_revision: number;
  upstream_digest: string;
  backend_kind: CanvasRunBackendKind;
  ref_id: string | null;
  requires_confirmation: boolean;
  confirmation_id?: string;
  estimated_cost: Record<string, unknown> | string | null;
  warnings: string[];
  ready: boolean;
}

export interface CanvasRunExecuteRequest {
  project_id: string;
  snapshot_id: string;
  client_request_id: string;
  confirmed: boolean;
  confirmation_id?: string;
  digest?: string;
}

export interface CanvasRunExecuteResponse {
  run_id: string;
  snapshot_id: string;
  node_id: string;
  backend_kind: CanvasRunBackendKind;
  ref_id: string | null;
  runtime_state: CanvasRunRuntimeState;
  replayed?: boolean;
  client_request_id?: string;
  confirmation_id?: string;
  projection?: CanvasNodeRunProjection;
}

export interface CanvasRunCancelResponse {
  snapshot_id: string;
  ref_id: string;
  runtime_state: CanvasRunRuntimeState;
  accepted: boolean;
  run_id?: string;
  cancelled?: boolean;
  supported?: boolean;
  message?: string;
}

export interface CanvasRunRecoverResponse {
  run_id: string;
  snapshot_id?: string;
  node_id?: string;
  client_request_id?: string;
  ref_id?: string;
  backend_kind?: CanvasRunBackendKind;
  recovered: boolean;
  replayed?: boolean;
  runtime_state: CanvasRunRuntimeState;
  error?: string | null;
  outputs?: Array<Record<string, unknown>>;
  projection?: CanvasNodeRunProjection;
  message?: string;
}
