export type DirectGenKind = 'image' | 'video' | 'audio' | 'text';

export type PluginJobStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'submit_unknown';

export interface UploadedRefMedia {
  media_id: string;
  media_type: 'image' | 'video' | 'audio' | 'file';
  mime: string;
  file_name: string;
  size_bytes: number;
  url: string;
}

export interface PluginJobOutput {
  kind: 'image' | 'video' | 'audio' | 'text' | 'file';
  media_id?: string;
  mime?: string;
  file_name?: string;
  size_bytes?: number;
  source_url?: string;
  url?: string;
  download_url?: string;
  text?: string;
  usage?: Record<string, number> | null;
}

export interface GenerationPluginJob {
  job_id: string;
  record_id: string;
  slot_index: number;
  channel_key: string;
  model_key: string;
  plugin_key: string;
  plugin_version: string;
  kind: DirectGenKind;
  status: PluginJobStatus;
  progress: number;
  provider_task_id: string;
  outputs: PluginJobOutput[];
  error_class: string;
  error_message: string;
  started_at: string;
  updated_at: string;
  finished_at: string;
}

export interface GenerationRecord {
  record_id: string;
  conversation_id: string;
  kind: DirectGenKind;
  channel_key: string;
  model_key: string;
  model_label: string;
  vendor: string;
  prompt: string;
  input: Record<string, any>;
  references: UploadedRefMedia[];
  count: number;
  estimated_cost: number;
  currency: string;
  created_at: string;
  jobs: GenerationPluginJob[];
}

export interface GenerationConversation {
  conversation_id: string;
  title: string;
  record_count: number;
  active_jobs: number;
  last_record_at: string;
  created_at: string;
  updated_at: string;
}

export interface CanvasTargetProject {
  session_id: string;
  title: string;
  updated_at: string;
  canvases: Array<{
    canvas_id: string;
    revision: number;
    updated_at: string;
  }>;
}

export interface SendToCanvasItem {
  media_id?: string;
  kind: string;
  title?: string;
  prompt?: string;
  model_label?: string;
  text?: string;
  url?: string;
}
