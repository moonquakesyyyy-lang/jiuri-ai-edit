export interface LocalOpsModelUseSummary {
  use: string;
  label: string;
  configured: boolean;
  provider_name: string | null;
  model_id: string | null;
  protocol: string | null;
  gap_reason: string | null;
}

export interface LocalOpsOverview {
  scope: 'single-user-local';
  generated_at: string;
  runtime: {
    app_version: string;
    api_version: string;
    db_schema_version: number | null;
    db_ok: boolean;
  };
  tasks: {
    total: number;
    queued: number;
    running: number;
    cancelling: number;
    succeeded: number;
    failed: number;
    cancelled: number;
    interrupted: number;
  };
  pending: {
    confirmations: number;
    unknown_submissions: number;
  };
  models: {
    total_providers: number;
    configured_uses: number;
    unconfigured_uses: number;
    uses: LocalOpsModelUseSummary[];
  };
  usage: {
    ledger_available: boolean;
    total_cost_cny: number | null;
    total_tokens: number | null;
    note: string;
  };
  generation_ledger?: {
    record_count: number;
    total_estimated_cost: number;
    currency: string;
    by_model: Array<{
      model_key: string;
      model_label: string;
      channel_key: string;
      kind: string;
      calls: number;
      slots: number;
      estimated_cost: number;
      currency: string;
    }>;
    job_stats: {
      succeeded: number;
      failed: number;
      submit_unknown: number;
      active: number;
    };
  };
}

export interface FailureTaxonomyCategory {
  code: string;
  label: string;
  group: string;
  hint: string;
  count: number;
}

export interface FailureAnnotationItem {
  annotation_id: string;
  category: string;
  target_type: string;
  target_id: string;
  summary: string;
  note: string;
  created_at: string;
}

export interface LocalOpsFailureTaxonomyResponse {
  categories: FailureTaxonomyCategory[];
  total_annotations: number;
  annotations: FailureAnnotationItem[];
}

export interface LocalOpsTaskItem {
  task_id: string;
  client_request_id: string | null;
  type: string;
  state: string;
  stage: string;
  progress: number | null;
  message: string;
  duration_ms: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error_code: string | null;
  error_message: string | null;
  can_cancel: boolean;
}

export interface LocalOpsTasksResponse {
  total: number;
  items: LocalOpsTaskItem[];
}

export interface LocalOpsAuditEvent {
  id: string;
  source: string;
  event_type: string;
  session_id: string | null;
  ref_id: string | null;
  summary: string;
  usage_tokens: number | null;
  cost_cny: number | null;
  created_at: string;
}

export interface LocalOpsAuditResponse {
  total: number;
  events: LocalOpsAuditEvent[];
  usage_note: string;
}
