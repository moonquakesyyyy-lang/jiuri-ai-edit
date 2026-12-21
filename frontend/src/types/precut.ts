import type { SubtitleCue } from './subtitle';

export interface PrecutCandidate {
  candidate_id: string;
  detected_start?: number;
  detected_end?: number;
  start: number;
  end: number;
  duration: number;
  reason: 'silence' | 'filler' | 'repetition' | 'false_start';
  source?: 'silence' | 'semantic';
  category?: 'silence' | 'filler' | 'repetition' | 'false_start';
  explanation?: string;
  source_cue_ids?: string[];
  source_quotes?: string[];
  kept_cue_ids?: string[];
  kept_quotes?: string[];
  subtitle_binding?: { document_id: string; revision: number; digest: string };
  stale?: boolean;
  analysis_id?: string;
  source_sha256?: string;
  decision: 'pending' | 'accept' | 'reject';
}

export interface PrecutDocument {
  document_id: string;
  session_id: string;
  asset_id: string;
  revision: number;
  source_fingerprint: { path: string; size_bytes: number; mtime_ns: number };
  source_duration: number;
  detector: { name: string; noise_db?: number; min_silence?: number; padding_seconds?: number };
  candidates: PrecutCandidate[];
  created_at: string;
  updated_at: string;
}

export interface SemanticReviewRecord {
  session_id: string;
  review_id: string;
  asset_id: string;
  state: 'pending_confirmation' | 'running' | 'succeeded' | 'failed' | 'interrupted' | 'rejected';
  base_revision: number;
  subtitle_revision: number;
  provider: { provider: string; profile: string; model: string };
  estimate: { text_chars: number; cue_count: number; request_count: 1; price_known: false; cost: null; currency: string };
  confirmation_id: string;
  error?: { code: string; message: string };
  candidate_count?: number;
  precut_revision?: number;
}

export interface PrecutReviewCue extends SubtitleCue {
  original_cue_id: string;
  needs_review: boolean;
}
