<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { apiClient } from '@/services/api-client';
import { desktopBridge } from '@/services/desktop-bridge';
import type { AgentConfirmation, AgentManifestAsset } from '@/services/agent-session-api';
import type { ExecutionResult } from '@/stores/agent-session-store';
import type {
  SpeechAudioAsset,
  SpeechGeneration,
  SpeechRenderCue,
  SpeechRenderRecord,
  SpeechRenderState,
  SpeechRenderSummary,
  SpeechSegment,
} from '@/types/speech';

const props = withDefaults(defineProps<{
  sessionId: string;
  speechId: string;
  draftRevision: number;
  segments: SpeechSegment[];
  dirty: boolean;
  parentBusy?: boolean;
  videos?: AgentManifestAsset[];
  audioAssets?: SpeechAudioAsset[];
  generations?: SpeechGeneration[];
  pendingConfirmations?: AgentConfirmation[];
  renders?: SpeechRenderRecord[];
  results?: ExecutionResult[];
}>(), {
  parentBusy: false,
  videos: () => [],
  audioAssets: () => [],
  generations: () => [],
  pendingConfirmations: () => [],
  renders: () => [],
  results: () => [],
});
const emit = defineEmits<{
  'confirmation-created': [clientRequestId: string];
}>();

const store = useAgentSessionStore();
const videoAssetId = ref('');
const audioSelections = ref<Record<string, string>>({});
const burnSubtitles = ref(false);
const busy = ref('');
const error = ref('');
const status = ref('');
const previewSummary = ref<SpeechRenderSummary | null>(null);
const preparedRequest = ref<{ key: string; id: string } | null>(null);
const preparedScope = ref('');
const resultVideoUrl = ref('');
const resultVideoLoading = ref(false);
const resultError = ref('');
const speechRenderRetryClientIds = new Map<string, string>();
let srtBlobSource = '';
let activity = 0;
let activeSession = '';

const requestId = (prefix: string) =>
  `${prefix}_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;

function object(value: unknown): Record<string, any> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, any> : {};
}

function ensureResponse(response: any): Record<string, any> {
  if (response?.ok === false) {
    throw new Error(response?.error?.message || response?.result?.message || '口播成片操作未完成，请重试。');
  }
  return object(response?.result);
}

const currentSegments = computed(() =>
  [...props.segments].sort((left, right) => left.order - right.order));
const videos = computed(() =>
  props.videos.filter(item => /\.(mp4|mov|mkv|webm|m4v|avi|flv|ts|mts|m2ts|wmv|3gp)$/i.test(item.name || item.path || '')));

function eligibleAudio(segment: SpeechSegment): SpeechAudioAsset[] {
  return props.audioAssets
    .filter(asset => {
      if (asset.session_id !== props.sessionId || asset.speech_id !== props.speechId
        || asset.segment_id !== segment.segment_id || asset.order !== segment.order
        || asset.speech_revision !== props.draftRevision
        || asset.adopted_speech_revision !== props.draftRevision) return false;
      const generation = props.generations.find(item =>
        item.session_id === props.sessionId && item.speech_id === props.speechId
        && item.generation_id === asset.generation_id);
      const generationSegment = generation?.segments.find(item =>
        item.segment_id === segment.segment_id
        && item.order === segment.order
        && item.text_digest === asset.source_segment_text_digest);
      return Boolean(generationSegment);
    })
    .sort((left, right) => String(right.created_at).localeCompare(String(left.created_at)));
}

const audioOptions = computed<Record<string, SpeechAudioAsset[]>>(() => {
  const values: Record<string, SpeechAudioAsset[]> = {};
  for (const segment of currentSegments.value) values[segment.segment_id] = eligibleAudio(segment);
  return values;
});
const missingSegments = computed(() =>
  currentSegments.value.filter(segment => !audioOptions.value[segment.segment_id]?.length));
const selectedAudioIds = computed(() =>
  currentSegments.value.map(segment => audioSelections.value[segment.segment_id] || ''));
const canPrepare = computed(() =>
  Boolean(props.sessionId && props.speechId && props.draftRevision && !props.dirty
    && !props.parentBusy && !busy.value && videoAssetId.value && currentSegments.value.length
    && !missingSegments.value.length
    && selectedAudioIds.value.every(Boolean)
    && new Set(selectedAudioIds.value).size === currentSegments.value.length));
const selectedVideo = computed(() =>
  videos.value.find(item => item.asset_id === videoAssetId.value) ?? null);
const activeRender = computed(() => props.renders[0] ?? null);
const summary = computed(() => previewSummary.value ?? activeRender.value?.summary ?? null);
const pendingConfirmation = computed(() =>
  props.pendingConfirmations.find(item => item.action === 'speech_render' && item.state === 'pending') ?? null);
const renderResult = computed(() =>
  [...props.results]
    .filter(item => item.kind === 'speech_render')
    .sort((left, right) => right.seq - left.seq)[0] ?? null);
const resultVideo = computed(() =>
  renderResult.value?.files.find(item => !/\.srt$/i.test(item.name)) ?? null);
const resultSrt = computed(() =>
  renderResult.value?.files.find(item => /\.srt$/i.test(item.name)) ?? null);
const canRetryInterrupted = computed(() =>
  Boolean(renderResult.value?.state === 'failed'
    && renderResult.value.error?.code === 'E_INTERRUPTED'
    && renderResult.value.task_id && !props.parentBusy));

watch([currentSegments, () => props.draftRevision, () => props.audioAssets, () => props.generations], () => {
  const next: Record<string, string> = {};
  for (const segment of currentSegments.value) {
    const options = audioOptions.value[segment.segment_id] ?? [];
    const current = audioSelections.value[segment.segment_id];
    next[segment.segment_id] = options.some(item => item.asset_id === current)
      ? current : options[0]?.asset_id || '';
  }
  if (JSON.stringify(next) !== JSON.stringify(audioSelections.value)) audioSelections.value = next;
}, { immediate: true, deep: true });

watch(videos, values => {
  if (!values.some(item => item.asset_id === videoAssetId.value)) {
    videoAssetId.value = values[0]?.asset_id || '';
  }
}, { immediate: true, deep: true });

watch(() => [props.sessionId, props.speechId, props.draftRevision], ([sessionId]) => {
  if (activeSession && activeSession !== sessionId) resetState();
  activeSession = String(sessionId || '');
  const scope = `${props.sessionId}:${props.speechId}:${props.draftRevision}`;
  if (previewSummary.value && preparedScope.value && preparedScope.value !== scope) previewSummary.value = null;
}, { flush: 'sync' });

watch(() => renderResult.value?.task_id, () => {
  resultVideoUrl.value = '';
  resultError.value = '';
  releaseSrtBlob();
});

function resetState() {
  activity += 1;
  videoAssetId.value = '';
  audioSelections.value = {};
  burnSubtitles.value = false;
  busy.value = '';
  error.value = '';
  status.value = '';
  previewSummary.value = null;
  preparedRequest.value = null;
  preparedScope.value = '';
  speechRenderRetryClientIds.clear();
  resultVideoUrl.value = '';
  resultVideoLoading.value = false;
  resultError.value = '';
  releaseSrtBlob();
}

function prepareKey(): string {
  return JSON.stringify({
    revision: props.draftRevision,
    video: videoAssetId.value,
    audio: currentSegments.value.map(segment => audioSelections.value[segment.segment_id] || ''),
    burn: burnSubtitles.value,
  });
}

function prepareRequestId(key: string): string {
  if (preparedRequest.value?.key === key) return preparedRequest.value.id;
  const id = requestId('speech-render');
  preparedRequest.value = { key, id };
  return id;
}

function normalizeSummary(value: unknown): SpeechRenderSummary {
  const raw = object(value);
  const cues: SpeechRenderCue[] = Array.isArray(raw.cues) ? raw.cues.map((item: unknown, index: number) => {
    const cue = object(item);
    return {
      segment_id: String(cue.segment_id || ''),
      order: Number(cue.order ?? index),
      text: String(cue.text || ''),
      asset_id: String(cue.asset_id || ''),
      start: Number(cue.start || 0),
      end: Number(cue.end || 0),
      duration_seconds: Number(cue.duration_seconds || 0),
      sample_count: Number(cue.sample_count || 0),
    };
  }) : [];
  if (!cues.length || !Number.isFinite(Number(raw.total_audio_duration))
    || !Number.isFinite(Number(raw.video_duration))) {
    throw new Error('口播成片预览缺少真实音轨时序，请重新准备。');
  }
  return {
    cues,
    total_audio_duration: Number(raw.total_audio_duration),
    video_duration: Number(raw.video_duration),
    video_asset_id: String(raw.video_asset_id || videoAssetId.value),
    video_name: String(raw.video_name || selectedVideo.value?.name || ''),
    voice_mode: 'replace',
    voice_description: String(raw.voice_description || '原视频音轨替换为分段配音；配音结束后保留静音画面'),
    subtitle_description: String(raw.subtitle_description || ''),
    burn_subtitles: Boolean(raw.burn_subtitles),
    segment_count: Number(raw.segment_count || cues.length),
    estimated_cost: { amount: 0, currency: 'CNY', source: 'local' },
  };
}

async function prepare() {
  if (!canPrepare.value) return;
  const sid = props.sessionId;
  const revision = props.draftRevision;
  const token = activity;
  const key = prepareKey();
  const clientRequestId = prepareRequestId(key);
  busy.value = 'prepare';
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('prepare_speech_render', {
      base_revision: revision,
      video_asset_id: videoAssetId.value,
      audio_asset_ids: selectedAudioIds.value,
      burn_subtitles: burnSubtitles.value,
      client_request_id: clientRequestId,
    }));
    if (token !== activity || sid !== store.sessionId || revision !== props.draftRevision) return;
    const confirmation = object(result.confirmation);
    const preparedSummary = normalizeSummary(result.summary ?? confirmation.args?.summary);
    if (!result.requires_confirmation || confirmation.action !== 'speech_render'
      || confirmation.args?.type !== 'speech_render' || !confirmation.confirmation_id || !confirmation.digest) {
      throw new Error('口播成片制作确认单不完整，请重试。');
    }
    previewSummary.value = preparedSummary;
    preparedScope.value = `${sid}:${props.speechId}:${revision}`;
    status.value = '已按本机真实解码时长生成预览，请到对话确认本地制作。';
    emit('confirmation-created', clientRequestId);
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

async function observeRender(record: SpeechRenderRecord) {
  if (!record.client_request_id || busy.value) return;
  const sid = props.sessionId;
  const token = activity;
  busy.value = `observe:${record.client_request_id}`;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('observe_speech_render', {
      client_request_id: record.client_request_id,
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const updated = object(result.speech_render);
    if (!updated.client_request_id) throw new Error('口播成片进度结果不完整，请稍后重试。');
    status.value = `口播成片状态：${renderStateLabel(String(updated.state || ''))}`;
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

function retryClientId(sourceTaskId: string): string {
  const existing = speechRenderRetryClientIds.get(sourceTaskId);
  if (existing) return existing;
  const id = requestId('speech-retry-ui');
  speechRenderRetryClientIds.set(sourceTaskId, id);
  return id;
}

async function retryInterrupted() {
  const failed = renderResult.value;
  if (!failed || failed.state !== 'failed' || failed.error?.code !== 'E_INTERRUPTED'
    || !failed.task_id || busy.value || props.parentBusy) return;
  const sid = props.sessionId;
  const token = activity;
  const sourceTaskId = failed.task_id;
  const requestedClientId = retryClientId(sourceTaskId);
  busy.value = `retry:${sourceTaskId}`;
  error.value = '';
  status.value = '';
  try {
    const result = ensureResponse(await store.callTool('retry_speech_render', {
      source_task_id: sourceTaskId,
      client_request_id: requestedClientId,
    }));
    if (token !== activity || sid !== store.sessionId) return;
    const confirmation = object(result.confirmation);
    const args = object(confirmation.args);
    if (!result.requires_confirmation || confirmation.action !== 'speech_render'
      || args.type !== 'speech_render' || String(args.source_task_id || '') !== sourceTaskId) {
      throw new Error('口播成片重试确认单不完整，请重试。');
    }
    previewSummary.value = normalizeSummary(result.summary ?? args.summary);
    preparedScope.value = `${sid}:${props.speechId}:${props.draftRevision}`;
    status.value = '已按原失败任务的配置准备重试，请到对话确认本地制作。';
    emit('confirmation-created', String(args.client_request_id || requestedClientId));
  } catch (cause) {
    if (token === activity) error.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

function renderStateLabel(value: SpeechRenderState | string): string {
  const labels: Record<string, string> = {
    pending: '等待确认',
    submitting: '正在提交本机任务',
    unknown: '提交结果待核对',
    approved: '已确认制作',
    rejected: '已取消制作',
    stale: '输入已变化',
    expired: '确认已过期',
  };
  return labels[value] || value || '状态待查询';
}

function renderRecordLabel(record: SpeechRenderRecord): string {
  const taskState = String(record.task?.state || '');
  const labels: Record<string, string> = {
    queued: '排队中',
    running: '本机制作中',
    succeeded: '制作完成',
    failed: '制作失败',
    cancelled: '制作已取消',
  };
  return labels[taskState] || renderStateLabel(record.state);
}

function seconds(value: number): string {
  return `${Number.isFinite(value) ? value.toFixed(2) : '0.00'} 秒`;
}

function timestamp(value: number): string {
  const safe = Number.isFinite(value) && value >= 0 ? value : 0;
  const minutes = Math.floor(safe / 60);
  const rest = safe % 60;
  return `${String(minutes).padStart(2, '0')}:${rest.toFixed(2).padStart(5, '0')}`;
}

async function playResult() {
  if (!renderResult.value || !resultVideo.value || resultVideoLoading.value) return;
  const sid = props.sessionId;
  const token = activity;
  resultVideoLoading.value = true;
  resultError.value = '';
  try {
    const url = await apiClient.getOutputMediaUrl(renderResult.value.task_id, resultVideo.value.index);
    if (token !== activity || sid !== store.sessionId) return;
    if (!url) throw new Error('尚未取得口播成片播放地址。');
    resultVideoUrl.value = url;
  } catch (cause) {
    if (token === activity) resultError.value = (cause as Error).message;
  } finally {
    if (token === activity) resultVideoLoading.value = false;
  }
}

function releaseSrtBlob() {
  if (srtBlobSource) apiClient.revokeBlobUrl(srtBlobSource);
  srtBlobSource = '';
}

async function downloadSrt() {
  if (!renderResult.value || !resultSrt.value || busy.value) return;
  const sid = props.sessionId;
  const token = activity;
  busy.value = 'srt-download';
  resultError.value = '';
  try {
    releaseSrtBlob();
    const mediaUrl = await apiClient.getOutputMediaUrl(renderResult.value.task_id, resultSrt.value.index);
    if (!mediaUrl) throw new Error('尚未取得字幕下载地址。');
    const blobUrl = await apiClient.getAuthenticatedBlobUrl(mediaUrl, { strict: true });
    if (token !== activity || sid !== store.sessionId) {
      apiClient.revokeBlobUrl(mediaUrl);
      return;
    }
    srtBlobSource = mediaUrl;
    const anchor = document.createElement('a');
    anchor.href = blobUrl;
    anchor.download = resultSrt.value.name || 'speech-render.srt';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    status.value = 'SRT 字幕开始下载。';
  } catch (cause) {
    if (token === activity) resultError.value = (cause as Error).message;
  } finally {
    if (token === activity) busy.value = '';
  }
}

async function openSrt() {
  if (!resultSrt.value) return;
  resultError.value = '';
  try {
    await desktopBridge.openPath(resultSrt.value.path);
  } catch (cause) {
    resultError.value = `打开字幕文件失败：${(cause as Error).message}`;
  }
}

onBeforeUnmount(releaseSrtBlob);
</script>

<template>
  <section class="speech-render" data-testid="speech-render-panel">
    <header class="speech-render-head">
      <div><h3>口播配音成片</h3><p>选择本会话视频和当前每段已采纳配音，先用真实解码核对时长与字幕时序。</p></div>
      <span v-if="activeRender">{{ renderStateLabel(activeRender.state) }}</span>
    </header>
    <p v-if="dirty" class="speech-render-notice" data-testid="speech-render-dirty">先保存当前文稿，再准备口播成片。</p>
    <p v-if="error" class="speech-render-error" role="alert" data-testid="speech-render-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="speech-render-status">{{ status }}</p>

    <section class="speech-render-card">
      <div class="speech-render-grid">
        <label>本会话视频
          <select v-model="videoAssetId" data-testid="speech-render-video" :disabled="Boolean(busy || parentBusy)">
            <option value="">请选择视频</option>
            <option v-for="video in videos" :key="video.asset_id" :value="video.asset_id">
              {{ video.name }}{{ video.duration ? ` · ${seconds(video.duration)}` : '' }}
            </option>
          </select>
        </label>
        <label class="speech-render-check">
          <input v-model="burnSubtitles" type="checkbox" data-testid="speech-render-burn-subtitles"
            :disabled="Boolean(busy || parentBusy)" />
          在成片中烧录粗分段字幕
        </label>
      </div>
      <p v-if="!videos.length" class="speech-render-notice">当前会话没有可用视频，请先在素材区导入视频。</p>
      <div class="speech-render-audio" data-testid="speech-render-audio-summary">
        <article v-for="segment in currentSegments" :key="segment.segment_id" class="speech-render-audio-row"
          data-testid="speech-render-audio">
          <div><strong>第 {{ segment.order + 1 }} 段</strong><small>{{ segment.text }}</small></div>
          <label>已采纳配音
            <select v-model="audioSelections[segment.segment_id]" :data-testid="`speech-render-audio-${segment.segment_id}`"
              :disabled="Boolean(busy || parentBusy)">
              <option v-if="!audioOptions[segment.segment_id]?.length" value="">缺少匹配音轨</option>
              <option v-for="asset in audioOptions[segment.segment_id]" :key="asset.asset_id" :value="asset.asset_id">
                {{ asset.asset_id }} · {{ seconds(asset.duration_seconds) }}
              </option>
            </select>
          </label>
        </article>
      </div>
      <p v-if="missingSegments.length" class="speech-render-error" data-testid="speech-render-missing-audio">
        缺少匹配音轨：{{ missingSegments.map(segment => `第 ${segment.order + 1} 段`).join('、') }}。请先为每段生成并采纳当前文稿配音。
      </p>
      <button type="button" class="speech-render-button primary" data-testid="speech-render-prepare"
        :disabled="!canPrepare" @click="prepare">
        {{ busy === 'prepare' ? '正在核对真实时长…' : '显示时长与字幕时序' }}
      </button>
    </section>

    <section v-if="summary" class="speech-render-card" data-testid="speech-render-summary">
      <div class="speech-render-metrics">
        <span>配音总时长 <strong>{{ seconds(summary.total_audio_duration) }}</strong></span>
        <span>视频时长 <strong>{{ seconds(summary.video_duration) }}</strong></span>
        <span>{{ summary.segment_count }} 段 · 本地费用 0 元</span>
      </div>
      <p>{{ summary.video_name }} · {{ summary.voice_description }}</p>
      <p>{{ summary.subtitle_description }}</p>
      <div class="speech-render-cues" data-testid="speech-render-cues">
        <article v-for="cue in summary.cues" :key="`${cue.segment_id}-${cue.order}`" data-testid="speech-render-cue">
          <span>{{ timestamp(cue.start) }} → {{ timestamp(cue.end) }}</span>
          <small>{{ cue.text }}</small>
        </article>
      </div>
    </section>

    <section v-if="pendingConfirmation" class="speech-render-card" data-testid="speech-render-confirmation">
      <strong>制作确认单已创建</strong>
      <p>请到对话核对视频、分段配音与字幕选项；确认后由本机 FFmpeg 制作。</p>
    </section>

    <section v-if="renders.length" class="speech-render-card">
      <article v-for="record in renders" :key="record.client_request_id" class="speech-render-job"
        :data-testid="`speech-render-job-${record.client_request_id}`"
        :data-source-task-id="record.source_task_id || undefined">
        <div><strong>{{ renderRecordLabel(record) }}</strong><span>{{ record.task_id || '等待任务编号' }}</span></div>
        <button type="button" class="speech-render-button" :data-testid="`speech-render-observe-${record.client_request_id}`"
          :disabled="busy === `observe:${record.client_request_id}`" @click="observeRender(record)">
          {{ busy === `observe:${record.client_request_id}` ? '查询中…' : '查询制作进度' }}
        </button>
        <small v-if="record.source_task_id">重试自 {{ record.source_task_id }}</small>
        <p v-if="record.error || record.task?.error" class="speech-render-error">
          {{ record.error || record.task?.error?.message }}{{ record.task?.error?.code ? ` · ${record.task.error.code}` : '' }}
        </p>
      </article>
    </section>

    <section v-if="renderResult" class="speech-render-card" data-testid="speech-render-result"
      :data-task-id="renderResult.task_id">
      <div class="speech-render-result-head">
        <div><strong>制作结果</strong><small>{{ renderResult.state === 'succeeded' ? '已完成' : renderResult.error?.message || renderResult.text || '任务未完成' }}</small></div>
        <button v-if="renderResult.state === 'succeeded' && resultVideo" type="button" class="speech-render-button primary"
          data-testid="speech-render-result-video" :disabled="resultVideoLoading" @click="playResult">
          {{ resultVideoLoading ? '读取中…' : '播放结果' }}
        </button>
        <button v-if="canRetryInterrupted" type="button" class="speech-render-button"
          data-testid="speech-render-retry" :disabled="busy === `retry:${renderResult.task_id}`" @click="retryInterrupted">
          {{ busy === `retry:${renderResult.task_id}` ? '正在准备重试…' : '按原配置重试' }}
        </button>
      </div>
      <video v-if="resultVideoUrl" class="speech-render-player" :src="resultVideoUrl" controls preload="metadata"
        data-testid="speech-render-player"></video>
      <div v-if="renderResult.state === 'succeeded' && resultSrt" class="speech-render-actions">
        <button type="button" class="speech-render-button" data-testid="speech-render-srt-download"
          :disabled="busy === 'srt-download'" @click="downloadSrt">{{ busy === 'srt-download' ? '准备下载…' : '下载 SRT 字幕' }}</button>
        <button type="button" class="speech-render-button" data-testid="speech-render-srt-open" @click="openSrt">打开 SRT 字幕</button>
      </div>
      <p v-if="resultError" class="speech-render-error" data-testid="speech-render-result-error">{{ resultError }}</p>
    </section>
  </section>
</template>

<style scoped>
.speech-render { display:flex; flex-direction:column; gap:10px; min-width:0; padding:12px; border:1px solid var(--border); border-radius:8px; }
.speech-render-head,.speech-render-metrics,.speech-render-grid,.speech-render-actions,.speech-render-result-head,.speech-render-job>div { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
.speech-render-head,.speech-render-result-head,.speech-render-job { justify-content:space-between; }
.speech-render-head h3 { margin:0; font-size:14px; color:var(--text-title); }
.speech-render-head p,.speech-render-head>span,.speech-render-card p,.speech-render-audio-row small,.speech-render-result-head small,.speech-render-job span { margin:0; font-size:12px; line-height:1.6; color:var(--text-muted); }
.speech-render-card,.speech-render-audio-row,.speech-render-job { padding:10px; border:1px solid var(--border); border-radius:6px; }
.speech-render-grid>label,.speech-render-audio-row label { display:flex; flex-direction:column; gap:5px; min-width:0; font-size:12px; }
.speech-render select { box-sizing:border-box; width:100%; min-width:0; max-width:360px; padding:7px 8px; border:1px solid var(--border); border-radius:6px; color:var(--text-body); background:var(--surface-card); font:inherit; }
.speech-render-check { flex-direction:row !important; align-items:center; }.speech-render-check input { width:auto; }
.speech-render-audio,.speech-render-cues { display:flex; flex-direction:column; gap:8px; min-width:0; }
.speech-render-audio-row { display:grid; grid-template-columns:minmax(0,1fr) minmax(220px,.8fr); gap:10px; }
.speech-render-audio-row>div { display:flex; flex-direction:column; gap:3px; min-width:0; }.speech-render-audio-row small { overflow-wrap:anywhere; }
.speech-render-metrics span { padding:4px 8px; border-radius:999px; background:var(--surface-muted,var(--surface-card)); font-size:11px; }
.speech-render-cues article { display:grid; grid-template-columns:120px minmax(0,1fr); gap:8px; align-items:start; font-size:12px; }
.speech-render-button { padding:7px 10px; border:1px solid var(--border); border-radius:6px; background:var(--surface-card); color:var(--text-body); font:inherit; font-size:12px; cursor:pointer; }
.speech-render-button.primary { border-color:var(--brand); color:var(--primary-text); }.speech-render-button:disabled { opacity:.5; cursor:default; }
.speech-render-error { margin:0; font-size:12px; color:var(--danger,#b45050); overflow-wrap:anywhere; }.speech-render-notice { margin:0; font-size:12px; color:var(--text-muted); }
.speech-render-player { width:100%; max-height:360px; border-radius:6px; background:var(--surface-alt); }
@media(max-width:680px){.speech-render-audio-row,.speech-render-cues article{grid-template-columns:minmax(0,1fr)}.speech-render-button{width:100%}.speech-render select{max-width:none}}
</style>
