export type ChannelModelKind = '' | 'text' | 'image' | 'video' | 'audio' | 'agent';

export interface ChannelRateLimit {
  rps: number | null;
  max_concurrency: number | null;
  max_running: number | null;
}

export interface ChannelItem {
  key: string;
  name: string;
  base_url: string;
  api_key_set: boolean;
  api_key_masked: string;
  secret_key_set: boolean;
  secret_key_masked: string;
  headers: Record<string, string>;
  rate_limit: ChannelRateLimit;
  enabled: boolean;
  sort: number;
  model_count: number;
}

export interface PluginAuthSpec {
  type: 'none' | 'bearer' | 'header' | 'query' | 'custom';
  name?: string;
}

export interface PluginSettingSpec {
  type: 'string' | 'number' | 'boolean' | 'enum';
  label: string;
  description?: string;
  options?: Array<string | number>;
  default?: string | number | boolean;
  required?: boolean;
}

export interface PluginVersionItem {
  version: string;
  sha256: string;
  builtin: boolean;
  kind: string;
  mode: 'sync' | 'async' | '';
  auth: PluginAuthSpec;
  channel_settings: Record<string, PluginSettingSpec>;
  method: string;
  path: string;
  description: string;
}

export interface PluginItem {
  key: string;
  name: string;
  description: string;
  vendor: string;
  kind: string;
  mode: 'sync' | 'async' | '';
  method: string;
  path: string;
  auth: PluginAuthSpec;
  channel_settings: Record<string, PluginSettingSpec>;
  latest_version: string;
  builtin: boolean;
  enabled: boolean;
  model_count?: number;
  versions: PluginVersionItem[];
}

export interface ModelProtocolBinding {
  plugin: string;
  version: string;
  settings: Record<string, unknown>;
}

export interface ModelRefLimit {
  on: boolean;
  max: number;
  max_mb: number;
}

export interface ModelParamDef {
  type: 'enum' | 'number' | 'boolean' | 'string';
  label: string;
  open: boolean;
  options?: Array<string | number>;
  default?: string | number | boolean;
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  spec?: boolean;
  fanout?: boolean;
}

export interface ModelCapabilities {
  ops?: string[];
  refs?: {
    image?: ModelRefLimit;
    audio?: ModelRefLimit;
    video?: ModelRefLimit;
  };
  prompt?: { max_length?: number };
  params?: Record<string, ModelParamDef>;
  context?: { window?: number; output?: number };
  system?: string;
  vision?: boolean;
  video?: boolean;
}

export interface ModelPricingTier {
  on: boolean;
  when: Record<string, string | boolean>;
  unit: number;
}

export interface ModelPricing {
  billing: 'per_call' | 'per_second' | 'token';
  currency?: 'CNY' | 'PTS';
  unit?: number;
  per_second?: number;
  token_in?: number;
  token_out?: number;
  tiers?: ModelPricingTier[];
}

export interface ChannelModelItem {
  key: string;
  channel_key: string;
  upstream_model: string;
  label: string;
  vendor: string;
  hint: string;
  tags: string[];
  kind: ChannelModelKind;
  protocol: ModelProtocolBinding | null;
  capabilities: ModelCapabilities;
  pricing: ModelPricing;
  enabled: boolean;
  sort: number;
  status: 'online' | 'disabled' | 'pending_config' | 'unavailable';
  enable_issues: string[];
}

export interface ChannelAssignment {
  channel_key: string;
  model_key: string;
  voice?: string;
}

export interface ChannelHubState {
  channels: ChannelItem[];
  models: ChannelModelItem[];
  plugins: PluginItem[];
  assignments: Record<string, ChannelAssignment>;
  uses: Array<{ id: string; label: string }>;
  runtime: { ready: boolean; node_version?: string; runtime?: string; error?: string };
  saved_channel?: string;
  saved_model?: string;
}

export interface PulledModelCandidate {
  id: string;
  exists: boolean;
  vendor: string;
}

export interface PullModelsResult {
  ok: boolean;
  models: PulledModelCandidate[];
  total: number;
  error: string | null;
}

export interface ModelProbeResult {
  ok: boolean;
  dry_run?: boolean;
  status?: number;
  note?: string;
  error?: string | null;
  parsed?: unknown;
  logs?: string[];
  trace: Array<Record<string, unknown>>;
  latency_ms?: number;
}

export interface PluginInspectResult {
  ok: boolean;
  meta?: Record<string, unknown> | null;
  kind?: string;
  mode?: string;
  hooks?: string[];
  issues?: Array<{ path: string; message: string }>;
  warnings?: Array<{ path: string; message: string }>;
  error?: string;
}
