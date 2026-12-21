export interface StoryDraftContent {
  schema_version: 1;
  title: string;
  synopsis: string;
  audience: string;
  purpose: string;
  style: string;
  script: string;
  episodes: { episode_id: string; order: number; title: string; content: string; synopsis: string }[];
  characters: { character_id: string; name: string; appearance: string; role: string; reference_asset_ids: string[] }[];
  scenes: { scene_id: string; name: string; description: string; lighting: string; reference_asset_ids: string[] }[];
  shots: {
    shot_id: string;
    episode_id: string;
    order: number;
    character_ids: string[];
    scene_id: string;
    duration_seconds: number;
    visual_prompt: string;
    video_prompt: string;
    dialogue: string;
    voiceover: string;
    continuity: string;
    source_asset_ids: string[];
  }[];
}

export interface StoryDraftDocument {
  story_id: string;
  session_id: string;
  revision: number;
  content: StoryDraftContent;
  created_at: string;
  updated_at: string;
}

export type StoryShotGenerationStatus =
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

export type StoryShotGenerationKind = 'image' | 't2v' | 'i2v';
export type StoryShotGenerationStage = 'keyframe' | 'video';
export type StoryGenerationArtifactRole = 'keyframe' | 'shot_video';

export interface StoryGenerationEstimate {
  amount: number | null;
  currency: string | null;
  source: string;
  status: string;
}

export interface StoryImageGenerationOptions {
  size: '1024x1536' | '1536x1024' | '1024x1024' | string;
  count: 1;
}

export interface StoryVideoGenerationOptions {
  duration: number;
  aspect: string;
  resolution: string;
}

export type StoryShotGenerationOptions =
  | StoryImageGenerationOptions
  | StoryVideoGenerationOptions;

export interface StoryGenerationReferenceAsset {
  asset_id: string;
  asset_role: 'keyframe' | string;
  source_generation_id?: string;
  fingerprint?: string;
  width?: number;
  height?: number;
}

export interface StoryGenerationCapability {
  ready?: boolean;
  protocol?: string;
  sizes?: string[];
  idempotent_submission?: boolean;
}

export interface StoryGenerationOutput {
  index: number;
  name: string;
  media_kind: 'image' | 'video' | string;
  available: boolean;
  duration?: number;
  media_url?: string;
  asset_id?: string;
  mime_type?: string;
  width?: number;
  height?: number;
  imported?: boolean;
}

export interface StoryImageGenerationBinding {
  shot_id: string;
  asset_id: string;
  asset_role: 'keyframe';
  source_generation_id: string;
  story_revision: number;
  adopted_story_revision: number;
}

export interface StoryVideoGenerationBinding {
  shot_id: string;
  asset_id: string;
  source_start_seconds: number;
  source_end_seconds: number;
  story_revision: number;
}

export type StoryGenerationBinding =
  | StoryImageGenerationBinding
  | StoryVideoGenerationBinding;

export interface StoryMediaAsset {
  asset_id: string;
  session_id: string;
  story_id: string;
  shot_id: string;
  source_generation_id: string;
  output_index: number;
  media_kind: 'image';
  asset_role: 'keyframe';
  fingerprint: string;
  mime_type: string;
  width: number;
  height: number;
  size_bytes: number;
  media_url: string;
  created_at: string;
  story_revision: number;
  adopted_story_revision: number;
}

interface StoryShotGenerationBase {
  generation_id: string;
  session_id: string;
  story_id: string;
  story_revision: number;
  shot_id: string;
  shot_digest: string;
  draft_digest: string;
  provider: string;
  model: string;
  provider_signature: string;
  prompt?: string;
  reference_assets: StoryGenerationReferenceAsset[];
  capability?: StoryGenerationCapability;
  estimate: StoryGenerationEstimate | null;
  fee_confirmation?: {
    required: boolean;
    reason?: string;
    message?: string;
    enforcement?: string;
  };
  status: StoryShotGenerationStatus;
  request_state: string;
  job_id: string;
  client_request_id?: string;
  fee_confirmed?: boolean;
  outputs: StoryGenerationOutput[];
  output_asset_id?: string;
  binding?: StoryGenerationBinding;
  error?: string;
  created_at?: string;
  updated_at?: string;
}

export interface StoryImageGeneration extends StoryShotGenerationBase {
  kind: 'image';
  stage: 'keyframe';
  artifact_role: 'keyframe';
  options: StoryImageGenerationOptions;
  binding?: StoryImageGenerationBinding;
}

export interface StoryVideoGeneration extends StoryShotGenerationBase {
  kind: 't2v' | 'i2v';
  stage: 'video';
  artifact_role: 'shot_video';
  options: StoryVideoGenerationOptions;
  binding?: StoryVideoGenerationBinding;
}

export type StoryShotGeneration = StoryImageGeneration | StoryVideoGeneration;

export interface StoryGenerationRequirement {
  code: string;
  message: string;
  shot_id?: string;
}

export interface StoryShotGenerationConfirmation {
  confirmation_id: string;
  action: 'story_shot_generation';
  type: 'image_generation' | 'video_generation';
  payload: Record<string, unknown>;
  digest: string;
  state: string;
  expires_at?: string;
}
