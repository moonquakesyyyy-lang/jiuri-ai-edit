export interface SpeechSegment {
  segment_id: string;
  order: number;
  text: string;
}

export interface SpeechDraftContent {
  schema_version: 1;
  title: string;
  script: string;
  character_source?: string;
  segments: SpeechSegment[];
}

export interface SpeechDraftDocument extends SpeechDraftContent {
  speech_id: string;
  session_id: string;
  revision: number;
  created_at: string;
  updated_at: string;
}

export type SpeechGenerationStatus =
  | 'draft'
  | 'submitting'
  | 'unknown'
  | 'queued'
  | 'running'
  | 'done'
  | 'succeeded'
  | 'error'
  | 'failed'
  | 'cancelled'
  | 'interrupted'
  | 'rejected'
  | 'adopted';

export interface SpeechGenerationEstimate {
  amount: number | null;
  currency: string | null;
  source: string;
  status: string;
}

export interface SpeechGenerationSegment {
  segment_id: string;
  order: number;
  text_digest: string;
  text?: string;
}

export interface SpeechAudioOutput {
  index: number;
  segment_id: string;
  order: number;
  name: string;
  media_kind: 'audio';
  mime_type: string;
  duration_seconds: number;
  available: boolean;
  media_url: string;
  asset_id: string;
  imported: boolean;
}

export interface SpeechGeneration {
  generation_id: string;
  session_id: string;
  speech_id: string;
  draft_revision: number;
  segment_ids: string[];
  segments: SpeechGenerationSegment[];
  stage: 'audio';
  kind: 'tts';
  artifact_role: 'voice_track';
  profile: string;
  provider: string;
  model: string;
  voice: string;
  provider_signature: string;
  estimate: SpeechGenerationEstimate | null;
  requirements?: { code: string; message: string }[];
  status: SpeechGenerationStatus;
  request_state: string;
  job_id: string;
  outputs: SpeechAudioOutput[];
  draft_digest: string;
  client_request_id: string;
  fee_confirmed?: boolean;
  output_asset_id?: string;
  binding?: SpeechAudioBinding;
  error?: string;
  created_at?: string;
  updated_at?: string;
}

export interface SpeechAudioBinding {
  speech_id: string;
  segment_id: string;
  order: number;
  asset_id: string;
  asset_role: 'voice_track';
  source_generation_id: string;
  speech_revision: number;
  adopted_speech_revision: number;
}

export interface SpeechAudioAsset {
  asset_id: string;
  generation_id: string;
  session_id: string;
  speech_id: string;
  segment_id: string;
  order: number;
  asset_role: 'voice_track';
  media_kind: 'audio';
  mime_type: string;
  fingerprint: string;
  size_bytes: number;
  duration_seconds: number;
  media_url: string;
  source_segment_text_digest: string;
  speech_revision: number;
  adopted_speech_revision: number;
  created_at: string;
}

export interface SpeechGenerationRequirement {
  code: string;
  message: string;
}

export interface SpeechGenerationConfirmation {
  confirmation_id: string;
  action: 'speech_tts_generation';
  type: 'tts_generation';
  payload: Record<string, unknown>;
  digest: string;
  state: string;
  expires_at?: string;
}

export interface SpeechRenderCue {
  segment_id: string;
  order: number;
  text: string;
  asset_id: string;
  start: number;
  end: number;
  duration_seconds: number;
  sample_count: number;
}

export interface SpeechRenderSummary {
  cues: SpeechRenderCue[];
  total_audio_duration: number;
  video_duration: number;
  video_asset_id: string;
  video_name: string;
  voice_mode: 'replace';
  voice_description: string;
  subtitle_description: string;
  burn_subtitles: boolean;
  segment_count: number;
  estimated_cost: {
    amount: 0;
    currency: 'CNY';
    source: 'local';
  };
  source_task_id?: string;
}

export type SpeechRenderState =
  | 'pending'
  | 'submitting'
  | 'unknown'
  | 'approved'
  | 'rejected'
  | 'stale'
  | 'expired';

export interface SpeechRenderRecord {
  client_request_id: string;
  confirmation_id: string;
  state: SpeechRenderState;
  task_id: string;
  base_revision: number;
  video_asset_id: string;
  audio_asset_ids: string[];
  burn_subtitles: boolean;
  summary: SpeechRenderSummary;
  expires_at?: string;
  error?: string;
  task?: {
    task_id?: string;
    state?: string;
    stage?: string;
    progress?: number;
    message?: string;
    result?: Record<string, unknown> | null;
    error?: { code?: string; message?: string; detail?: string } | null;
  };
  source_task_id?: string;
}
