export interface SubtitleCue {
  cue_id: string;
  start: number;
  end: number;
  text: string;
}

export interface SubtitleDraftDocument {
  document_id: string;
  session_id: string;
  asset_id: string;
  revision: number;
  cues: SubtitleCue[];
  created_at: string;
  updated_at: string;
}
