<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, onDeactivated, onActivated, ref, watch } from 'vue';
import { storeToRefs } from 'pinia';
import type { Component } from 'vue';
import {
  AlertCircle,
  ChevronDown,
  Download,
  Image as ImageIcon,
  Loader2,
  Mic,
  Puzzle,
  RefreshCw,
  Search,
  Video,
  Wrench,
} from 'lucide-vue-next';
import { legacyApi } from '@/services/legacy-api';
import { apiClient, ApiError } from '@/services/api-client';
import type { ImageCapability, ImageJob } from '@/types/legacy';
import { useAppStore } from '@/stores/app-state';
import { useVideoGenerationStore, type VideoKind } from '@/stores/video-generation-store';
import { useVisiblePoll } from '@/composables/useVisiblePoll';
import { suggestedVideoDuration, videoDurationError, videoResolutionError } from '@/utils/video-duration';

const appStore = useAppStore();
const props = defineProps<{
  videoOnly?: boolean;
  imageOnly?: boolean;
  initialPrompt?: string;
  initialImageSize?: string;
}>();
const previewOutput = ref('');
const outputPlayer = ref<HTMLVideoElement | null>(null);

function releaseOutputPreview() {
  const element = outputPlayer.value;
  if (element) {
    element.pause();
    element.removeAttribute('src');
    element.load();
  }
  previewOutput.value = '';
}

async function previewGeneratedOutput(path: string) {
  releaseOutputPreview();
  const selectedJob = video.jobId;
  await video.importOutput(path);
  if (video.jobId === selectedJob && video.outputs.includes(path)) previewOutput.value = path;
}

onBeforeUnmount(releaseOutputPreview);
onDeactivated(releaseOutputPreview);

// ---------------------------------------------------------------- 基础类型

type TabKey = 'stock' | 'image' | 'whisper' | 'video' | 'skills';

interface TabDef {
  key: TabKey;
  label: string;
  icon: Component;
}

interface StockRow {
  id: string;
  index: number;
  title: string;
  subtitle: string;
  meta: string[];
  raw: unknown;
}

interface SkillRow {
  name: string;
  desc: string;
  enabled: boolean;
  raw: Record<string, unknown>;
}

const TABS: TabDef[] = [
  { key: 'stock', label: '素材库', icon: Search },
  { key: 'image', label: '图像生成', icon: ImageIcon },
  { key: 'whisper', label: '语音转写', icon: Mic },
  { key: 'video', label: '视频生成', icon: Video },
  { key: 'skills', label: '技能', icon: Puzzle },
];

const IMAGE_SIZES = ['1024x1024', '1280x720', '720x1280'] as const;

const WHISPER_LANGUAGES = [
  { value: 'zh', label: '中文 (zh)' },
  { value: 'en', label: '英文 (en)' },
  { value: 'auto', label: '自动识别 (auto)' },
];

const VIDEO_KINDS: Array<{ value: VideoKind; label: string; hint: string }> = [
  { value: 't2v', label: '文生视频 (t2v)', hint: '仅需提示词，由文本直接生成视频' },
  { value: 'i2v', label: '图生视频 (i2v)', hint: '以参考图片作为首帧生成视频，需要图片路径' },
  { value: 'r2v', label: '参考生视频 (r2v)', hint: '以参考图片约束主体与风格，需要图片路径' },
];

// ---------------------------------------------------------------- 安全取值

function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return null;
}

function pickText(source: Record<string, unknown> | null, keys: string[]): string {
  if (!source) return '';
  for (const key of keys) {
    const value = source[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
    if (typeof value === 'number' && Number.isFinite(value)) return String(value);
    if (typeof value === 'boolean') return value ? '是' : '否';
  }
  return '';
}

function prettyJson(value: unknown): string {
  try {
    const text = JSON.stringify(value, null, 2);
    return typeof text === 'string' ? text : String(value);
  } catch {
    return String(value);
  }
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string') return value.trim() || '—';
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return prettyJson(value);
}

function errorText(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message.trim()) return err.message;
  if (typeof err === 'string' && err.trim()) return err;
  return fallback;
}

// ---------------------------------------------------------------- 标签切换

const activeTab = ref<TabKey>(props.imageOnly ? 'image' : props.videoOnly ? 'video' : 'stock');

// ---------------------------------------------------------------- 素材库

const STOCK_META_FIELDS: Array<{ label: string; keys: string[] }> = [
  { label: '时长', keys: ['duration', 'duration_text', 'length'] },
  { label: '大小', keys: ['size', 'file_size', 'filesize'] },
  { label: '分辨率', keys: ['resolution', 'quality', 'definition'] },
  { label: '来源', keys: ['source', 'site', 'platform', 'provider'] },
  { label: '作者', keys: ['author', 'uploader', 'user'] },
];

const stockStatus = ref<Record<string, unknown> | null>(null);
const stockStatusLoading = ref(false);
const stockStatusError = ref('');

const stockKeyword = ref('');
const stockCount = ref(12);
const stockSearching = ref(false);
const stockError = ref('');
const stockRows = ref<StockRow[]>([]);
const stockRaw = ref<Record<string, unknown> | null>(null);
const stockSearched = ref(false);
const selectedIndexes = ref<number[]>([]);

const stockDownloading = ref(false);
const stockDownloadError = ref('');
const stockDownloadResult = ref<Record<string, unknown> | null>(null);

const stockStatusEntries = computed(() => {
  const source = stockStatus.value;
  if (!source) return [];
  return Object.keys(source).map((key) => ({ key, value: displayValue(source[key]) }));
});

const allSelected = computed(
  () => stockRows.value.length > 0 && selectedIndexes.value.length === stockRows.value.length
);

function toStockRow(item: unknown, index: number): StockRow {
  const record = asRecord(item);
  const title =
    pickText(record, ['title', 'name', 'desc', 'description', 'caption', 'keyword']) ||
    `素材 ${index + 1}`;
  const subtitle = pickText(record, ['url', 'download_url', 'path', 'link', 'src']);
  const meta: string[] = [];
  for (const field of STOCK_META_FIELDS) {
    const value = pickText(record, field.keys);
    if (value) meta.push(`${field.label} ${value}`);
  }
  return { id: `stock-${index}`, index, title, subtitle, meta, raw: item };
}

function isSelected(index: number): boolean {
  return selectedIndexes.value.includes(index);
}

function toggleSelect(index: number) {
  if (isSelected(index)) {
    selectedIndexes.value = selectedIndexes.value.filter((item) => item !== index);
    return;
  }
  selectedIndexes.value = [...selectedIndexes.value, index];
}

function toggleSelectAll() {
  selectedIndexes.value = allSelected.value ? [] : stockRows.value.map((row) => row.index);
}

async function loadStockStatus() {
  stockStatusLoading.value = true;
  stockStatusError.value = '';
  try {
    stockStatus.value = await legacyApi.stockStatus();
  } catch (err) {
    stockStatus.value = null;
    stockStatusError.value = errorText(err, '素材库状态读取失败');
  } finally {
    stockStatusLoading.value = false;
  }
}

async function runStockSearch() {
  const keyword = stockKeyword.value.trim();
  if (!keyword) {
    appStore.addToast({ type: 'warning', title: '缺少关键词', message: '请先输入要检索的素材关键词' });
    return;
  }
  stockSearching.value = true;
  stockError.value = '';
  try {
    const payload: Record<string, unknown> = { keyword };
    const count = Number(stockCount.value);
    if (Number.isFinite(count) && count > 0) payload.count = Math.floor(count);

    const result = await legacyApi.stockSearch(payload);
    const items = Array.isArray(result.items) ? result.items : [];
    stockRows.value = items.map((item, index) => toStockRow(item, index));
    stockRaw.value = asRecord(result.raw);
    selectedIndexes.value = [];
    stockSearched.value = true;

    if (stockRows.value.length) {
      appStore.addToast({
        type: 'success',
        title: '搜索完成',
        message: `关键词「${keyword}」共找到 ${stockRows.value.length} 条素材`,
      });
    } else {
      appStore.addToast({
        type: 'info',
        title: '没有匹配素材',
        message: `关键词「${keyword}」未返回结果`,
      });
    }
  } catch (err) {
    stockRows.value = [];
    stockRaw.value = null;
    selectedIndexes.value = [];
    stockSearched.value = true;
    stockError.value = errorText(err, '素材搜索失败');
    appStore.addToast({ type: 'error', title: '搜索失败', message: stockError.value });
  } finally {
    stockSearching.value = false;
  }
}

async function runStockDownload() {
  const selected = stockRows.value.filter((row) => selectedIndexes.value.includes(row.index));
  if (!selected.length) {
    appStore.addToast({ type: 'warning', title: '未选择素材', message: '请先勾选需要下载的素材' });
    return;
  }
  stockDownloading.value = true;
  stockDownloadError.value = '';
  try {
    const result = await legacyApi.stockDownload({ items: selected.map((row) => row.raw) });
    stockDownloadResult.value = result;
    appStore.addToast({
      type: 'success',
      title: '下载任务已提交',
      message: `已提交 ${selected.length} 条素材的下载请求`,
    });
  } catch (err) {
    stockDownloadError.value = errorText(err, '素材下载失败');
    appStore.addToast({ type: 'error', title: '下载失败', message: stockDownloadError.value });
  } finally {
    stockDownloading.value = false;
  }
}

// ---------------------------------------------------------------- 图像生成

const imagePrompt = ref('');
const imageSize = ref<string>('1024x1024');
const imageOutput = ref('');
const imageCapability = ref<ImageCapability | null>(null);
const imageCapabilityLoading = ref(false);
const imageFeeConfirmed = ref(false);
const imageGenerating = ref(false);
const imageRefreshing = ref(false);
const imageError = ref('');
const imageJob = ref<ImageJob | null>(null);
type ImageSubmission = Parameters<typeof legacyApi.submitImageJob>[0];
const imagePending = ref<{ payload: ImageSubmission; jobId: string } | null>(null);
const imageLookupState = ref<'known' | 'unknown' | 'missing'>('unknown');
const imageStorageKey = `jiuri_image_request_v1:${apiClient.getBootstrap().apiBaseUrl}`;
const imagePreviews = ref<Record<number, string>>({});
const imagePreviewLoading = ref<number | null>(null);
const imagePreviewError = ref('');
const imagePreviewSources = new Set<string>();
let imagePreviewEpoch = 0;
let imagePreviewActive = true;
const imageTerminalStates = ['done', 'failed', 'error', 'cancelled', 'interrupted'];
const imageState = computed(() => imageJob.value?.state || imageLookupState.value);
const imageBusy = computed(() => imageGenerating.value || Boolean(imagePending.value &&
  (!imageJob.value || !imageTerminalStates.includes(imageJob.value.state))));
const imageSizes = computed(() => imageCapability.value?.sizes?.length
  ? imageCapability.value.sizes : [...IMAGE_SIZES]);
const canGenerateImage = computed(() => !imageBusy.value && !imageCapabilityLoading.value &&
  imageCapability.value?.ready === true && imageCapability.value.idempotent_submission === true &&
  /^[0-9a-f]{64}$/.test(imageCapability.value.provider_signature) && imageFeeConfirmed.value &&
  Boolean(imagePrompt.value.trim()) && Boolean(imageOutput.value.trim()) && imageSizes.value.includes(imageSize.value));
const imageStatusText = computed(() => ({
  queued: '图片任务排队中', running: '正在生成图像', done: '图像生成完成',
  failed: '图像生成失败', error: '图像生成失败', cancelled: '图片任务已取消', interrupted: '图片任务已中断',
  unknown: '提交结果待确认，请查询原请求', missing: '原图片任务历史已清理，请核查原产物',
  known: '原请求已登记，正在读取任务',
}[imageState.value] || `图片任务状态：${imageState.value}`));
const imageOutputs = computed(() => imageJob.value?.state === 'done' ? imageJob.value.outputs || [] : []);

function prepareImageDraft(prompt = '', size = '') {
  if (imagePrompt.value.trim()) return;
  imagePrompt.value = prompt;
  if (size) imageSize.value = size;
}
defineExpose({ prepareImageDraft });
watch([imagePrompt, imageSize, imageOutput], () => { imageFeeConfirmed.value = false; }, { flush: 'sync' });

function persistImageRequest() {
  const pending = imagePending.value;
  if (!pending) {
    sessionStorage.removeItem(imageStorageKey);
    return;
  }
  sessionStorage.setItem(imageStorageKey, JSON.stringify({
    client_request_id: pending.payload.client_request_id,
    provider_signature: pending.payload.provider_signature,
    jobId: pending.jobId,
  }));
}

try {
  const saved = JSON.parse(sessionStorage.getItem(imageStorageKey) || 'null');
  if (saved && typeof saved.jobId === 'string' &&
      typeof saved.client_request_id === 'string' && saved.client_request_id &&
      typeof saved.provider_signature === 'string' && saved.provider_signature) {
    imagePending.value = {
      payload: { client_request_id: saved.client_request_id, provider_signature: saved.provider_signature,
        prompt: '', size: '', out: '', count: 1 },
      jobId: saved.jobId,
    };
  }
} catch {
  imageError.value = '原请求恢复记录读取失败';
}
watch(() => [props.initialPrompt, props.initialImageSize], () => {
  prepareImageDraft(props.initialPrompt, props.initialImageSize);
}, { immediate: true });

function releaseImagePreviews() {
  imagePreviewEpoch++;
  imagePreviews.value = {};
  imagePreviewLoading.value = null;
  for (const source of imagePreviewSources) apiClient.revokeBlobUrl(source);
  imagePreviewSources.clear();
}
onBeforeUnmount(() => { imagePreviewActive = false; releaseImagePreviews(); });
onDeactivated(() => { imagePreviewActive = false; releaseImagePreviews(); });
onActivated(() => { imagePreviewActive = true; });

async function loadImageCapability() {
  if (imageCapabilityLoading.value) return;
  imageCapabilityLoading.value = true;
  imageFeeConfirmed.value = false;
  try {
    imageCapability.value = await legacyApi.imageCapability();
    if (!imageSizes.value.includes(imageSize.value)) imageSize.value = imageSizes.value[0];
  } catch (err) {
    imageCapability.value = null;
    imageError.value = errorText(err, '图像能力信息读取失败');
  } finally {
    imageCapabilityLoading.value = false;
  }
}

async function loadImageDefaults() {
  try {
    const settings = await apiClient.getSettings();
    if (!imageOutput.value.trim() && settings.output_dir) {
      const directory = settings.output_dir.replace(/[\\/]+$/, '');
      imageOutput.value = `${directory}/image_${crypto.randomUUID()}.png`;
    }
  } catch {
    imageError.value = '默认输出目录读取失败，请填写完整图片路径';
  }
}

async function refreshImageJob() {
  const pending = imagePending.value;
  if (!pending || imageGenerating.value || imageRefreshing.value) return;
  imageRefreshing.value = true;
  try {
    let job: ImageJob | undefined;
    if (pending.jobId) {
      job = await legacyApi.getImageJob(pending.jobId);
    } else {
      const lookup = await legacyApi.getImageRequest(pending.payload.client_request_id);
      if (lookup.client_request_id !== pending.payload.client_request_id) throw new Error('原请求回执不匹配');
      imageLookupState.value = lookup.state;
      if (lookup.state === 'known' && lookup.job_id) {
        pending.jobId = lookup.job_id;
        persistImageRequest();
        job = lookup.job || await legacyApi.getImageJob(lookup.job_id);
      }
    }
    if (imagePending.value !== pending) return;
    if (job) {
      if (job.job_id !== pending.jobId) throw new Error('图片任务回执不匹配');
      imageJob.value = job;
      imageLookupState.value = 'known';
    }
    imageError.value = job?.error || '';
  } catch (err) {
    imageError.value = errorText(err, '图片任务查询失败');
  } finally {
    imageRefreshing.value = false;
  }
}

async function previewImageOutput(index: number) {
  if (imagePreviewLoading.value !== null || imagePreviews.value[index]) return;
  imagePreviewError.value = '';
  const jobId = imagePending.value?.jobId;
  const source = imageJob.value?.media_urls?.[index];
  const epoch = imagePreviewEpoch;
  try {
    if (!jobId || !source) throw new Error('图片预览地址尚不可用，请查询任务');
    const base = new URL(apiClient.getBootstrap().apiBaseUrl);
    const target = new URL(source, base);
    const expected = `/api/v1/image/jobs/${encodeURIComponent(jobId)}/media/${index}`;
    if (target.origin !== base.origin || target.pathname !== expected || target.search || target.hash ||
        target.username || target.password) throw new Error('图片预览地址与当前任务不匹配');
    imagePreviewLoading.value = index;
    const blobUrl = await apiClient.getAuthenticatedBlobUrl(source, { strict: true });
    if (!imagePreviewActive || epoch !== imagePreviewEpoch) {
      apiClient.revokeBlobUrl(source);
      return;
    }
    if (!blobUrl.startsWith('blob:')) throw new Error('图片预览读取失败');
    imagePreviewSources.add(source);
    imagePreviews.value[index] = blobUrl;
  } catch (err) {
    imagePreviewError.value = errorText(err, '图片预览读取失败');
  } finally {
    if (epoch === imagePreviewEpoch) imagePreviewLoading.value = null;
  }
}

async function runImageGen() {
  if (!canGenerateImage.value) return;
  imageGenerating.value = true;
  imageError.value = '';
  imagePreviewError.value = '';
  releaseImagePreviews();
  imageJob.value = null;
  imageLookupState.value = 'unknown';
  try {
    const payload: ImageSubmission = { prompt: imagePrompt.value.trim(), size: imageSize.value,
      out: imageOutput.value.trim(), count: 1, client_request_id: crypto.randomUUID(),
      provider_signature: imageCapability.value!.provider_signature };
    imagePending.value = { payload, jobId: '' };
    try {
      persistImageRequest();
    } catch {
      imagePending.value = null;
      throw new Error('原请求保存失败，请恢复浏览器存储后再生成');
    }
    const result = await legacyApi.submitImageJob(payload);
    if (!result.job_id) throw new Error('图片提交回执缺少任务编号，请查询原请求');
    imagePending.value.jobId = result.job_id;
    persistImageRequest();
  } catch (err) {
    if (err instanceof ApiError && [400, 401, 403, 409, 422].includes(err.status)) {
      try {
        imagePending.value = null;
        sessionStorage.removeItem(imageStorageKey);
      } catch {
        imageError.value = '原请求恢复记录更新失败';
      }
      if (err.status === 409) await loadImageCapability();
    }
    imageError.value = errorText(err, '提交结果待确认，请查询原请求');
  } finally {
    imageFeeConfirmed.value = false;
    imageGenerating.value = false;
  }
}

watch(activeTab, tab => {
  if (tab === 'image') {
    void loadImageCapability();
    void loadImageDefaults();
  }
});
useVisiblePoll(async () => {
  if (activeTab.value === 'image' && imagePending.value && imageLookupState.value !== 'missing' &&
      (!imageJob.value || !imageTerminalStates.includes(imageJob.value.state))) await refreshImageJob();
}, 1500, { immediate: true });

// ---------------------------------------------------------------- 语音转写

const whisperPath = ref('');
const whisperLanguage = ref('zh');
const whisperRunning = ref(false);
const whisperError = ref('');
const whisperResult = ref<Record<string, unknown> | null>(null);

async function runWhisper() {
  const path = whisperPath.value.trim();
  if (!path) {
    appStore.addToast({ type: 'warning', title: '缺少文件路径', message: '请填写需要转写的音视频文件路径' });
    return;
  }
  whisperRunning.value = true;
  whisperError.value = '';
  try {
    const payload: Record<string, unknown> = { path };
    if (whisperLanguage.value !== 'auto') payload.language = whisperLanguage.value;

    whisperResult.value = await legacyApi.whisperTranscribe(payload);
    appStore.addToast({ type: 'success', title: '转写完成', message: '识别结果已返回' });
  } catch (err) {
    whisperResult.value = null;
    whisperError.value = errorText(err, '语音转写失败');
    appStore.addToast({ type: 'error', title: '转写失败', message: whisperError.value });
  } finally {
    whisperRunning.value = false;
  }
}

// ---------------------------------------------------------------- 视频生成

const video = useVideoGenerationStore();
watch(() => video.jobId, releaseOutputPreview, { flush: 'pre' });
const { kind: videoKind, prompt: videoPrompt, image: videoImage,
  busy: videoGenerating, error: videoError, canSubmit: canGenerateVideo } = storeToRefs(video);
const videoCapability = computed(() => video.capability);
const durationError = computed(() => videoDurationError(videoCapability.value, video.duration));
const suggestedDuration = computed(() => suggestedVideoDuration(videoCapability.value, video.duration));
const resolutionError = computed(() => videoResolutionError(videoCapability.value, video.resolution));
const resolutionValues = computed(() => Array.isArray(videoCapability.value?.resolution_values)
  ? videoCapability.value.resolution_values.filter((value): value is string => typeof value === 'string') : []);
const defaultResolution = computed(() => typeof videoCapability.value?.default_resolution === 'string'
  ? videoCapability.value.default_resolution : '');
const hasUnlistedResolution = computed(() => video.resolution && !resolutionValues.value.includes(video.resolution));
const capabilityLoading = ref(false);
const capabilityError = ref('');

const videoKindHint = computed(
  () => VIDEO_KINDS.find((item) => item.value === videoKind.value)?.hint ?? ''
);
const videoNeedsImage = computed(() => videoKind.value !== 't2v');
let capabilityRequest = 0;
async function loadCapability() {
  const requestId = ++capabilityRequest;
  const kind = videoKind.value;
  capabilityLoading.value = true;
  capabilityError.value = '';
  try {
    const result = await legacyApi.videoCapability(kind, video.resolution.trim());
    if (requestId === capabilityRequest) video.updateCapability(result);
  } catch (err) {
    if (requestId === capabilityRequest) {
      video.capability = null;
      capabilityError.value = errorText(err, '视频能力信息读取失败');
    }
  } finally {
    if (requestId === capabilityRequest) capabilityLoading.value = false;
  }
}

watch([videoKind, () => video.resolution], () => {
  video.capability = null;
  video.feeConfirmed = false;
  void loadCapability();
});

async function runVideoGen() {
  if (capabilityLoading.value || videoCapability.value?.ready === false) return;
  await video.submit();
}

watch(() => [video.target, video.jobId, video.pendingRequest], () => {
  if (!props.imageOnly && (video.target || video.jobId || video.pendingRequest)) activeTab.value = 'video';
}, { immediate: true });
useVisiblePoll(() => props.imageOnly ? undefined : video.refresh(), 1500, { immediate: true });

// ---------------------------------------------------------------- 技能

const skills = ref<SkillRow[]>([]);
const skillsLoading = ref(false);
const skillsError = ref('');
const togglingName = ref('');
const expandedName = ref('');
const detailLoadingName = ref('');
const detailError = ref<{ name: string; message: string } | null>(null);
const skillDetails = ref<Record<string, Record<string, unknown>>>({});

let detailRequestId = 0;

const enabledSkillCount = computed(() => skills.value.filter((row) => row.enabled).length);

function toSkillRow(entry: unknown, index: number): SkillRow {
  const record = asRecord(entry) ?? {};
  const name = pickText(record, ['name', 'id', 'key']) || `skill_${index + 1}`;
  const desc = pickText(record, ['desc', 'description', 'summary', 'title']);
  return { name, desc, enabled: record.enabled === true, raw: record };
}

async function loadSkills() {
  skillsLoading.value = true;
  skillsError.value = '';
  try {
    const result = await legacyApi.listSkills();
    const list = Array.isArray(result.skills) ? result.skills : [];
    skills.value = list.map((entry, index) => toSkillRow(entry, index));
    if (expandedName.value && !skills.value.some((row) => row.name === expandedName.value)) {
      expandedName.value = '';
    }
  } catch (err) {
    skills.value = [];
    skillsError.value = errorText(err, '技能列表读取失败');
  } finally {
    skillsLoading.value = false;
  }
}

async function toggleSkillEnabled(row: SkillRow) {
  if (togglingName.value) return;
  const next = !row.enabled;
  togglingName.value = row.name;
  try {
    await legacyApi.toggleSkill({ name: row.name, enabled: next });
    const target = skills.value.find((item) => item.name === row.name);
    if (target) target.enabled = next;
    appStore.addToast({
      type: 'success',
      title: next ? '技能已启用' : '技能已停用',
      message: row.name,
    });
  } catch (err) {
    appStore.addToast({
      type: 'error',
      title: '技能切换失败',
      message: errorText(err, '技能状态更新失败'),
    });
  } finally {
    togglingName.value = '';
  }
}

async function fetchSkillDetail(name: string) {
  const requestId = ++detailRequestId;
  detailLoadingName.value = name;
  detailError.value = null;
  try {
    const detail = await legacyApi.skillDetail(name);
    if (requestId !== detailRequestId) return;
    skillDetails.value[name] = detail;
  } catch (err) {
    if (requestId !== detailRequestId) return;
    detailError.value = { name, message: errorText(err, '技能详情读取失败') };
  } finally {
    if (requestId === detailRequestId) detailLoadingName.value = '';
  }
}

async function toggleSkillDetail(row: SkillRow) {
  if (expandedName.value === row.name) {
    expandedName.value = '';
    return;
  }
  expandedName.value = row.name;
  detailError.value = null;
  if (!skillDetails.value[row.name]) await fetchSkillDetail(row.name);
}

// ---------------------------------------------------------------- 顶部刷新

const tabBusy = computed<boolean>(() => {
  const map: Record<TabKey, boolean> = {
    stock: stockStatusLoading.value || stockSearching.value || stockDownloading.value,
    image: imageGenerating.value || imageRefreshing.value || imageCapabilityLoading.value,
    whisper: whisperRunning.value,
    video: capabilityLoading.value || videoGenerating.value,
    skills: skillsLoading.value,
  };
  return map[activeTab.value];
});

async function reloadActiveTab() {
  if (activeTab.value === 'image') {
    await loadImageCapability();
    await refreshImageJob();
    return;
  }
  if (activeTab.value === 'stock') {
    await loadStockStatus();
    return;
  }
  if (activeTab.value === 'video') {
    await loadCapability();
    return;
  }
  if (activeTab.value === 'skills') {
    await loadSkills();
    return;
  }
  appStore.addToast({
    type: 'info',
    title: '无需刷新',
    message: '当前标签页没有需要重新加载的远程数据',
  });
}

onMounted(() => {
  if (!props.videoOnly && !props.imageOnly) {
    void loadStockStatus();
    void loadSkills();
  }
  if (!props.imageOnly) void loadCapability();
  if (activeTab.value === 'image') {
    void loadImageCapability();
    void loadImageDefaults();
  }
});
</script>

<template>
  <div class="tools-view">
    <header v-if="!props.videoOnly && !props.imageOnly" class="tools-header">
      <div class="header-main">
        <span class="header-icon"><Wrench :size="18" /></span>
        <div class="header-text">
          <h2 class="header-title">音视频工具</h2>
          <p class="header-desc">素材检索与下载、图像与视频生成、语音转写、技能开关</p>
        </div>
      </div>
      <button class="btn btn-secondary btn-mini" :disabled="tabBusy" @click="reloadActiveTab">
        <RefreshCw :size="14" :class="{ spinning: tabBusy }" />
        <span>刷新当前标签</span>
      </button>
    </header>

    <nav v-if="!props.videoOnly && !props.imageOnly" class="tabs" role="tablist">
      <button
        v-for="tab in TABS"
        :key="tab.key"
        class="tab-btn"
        :class="{ active: activeTab === tab.key }"
        role="tab"
        :aria-selected="activeTab === tab.key"
        @click="activeTab = tab.key"
      >
        <component :is="tab.icon" :size="15" />
        <span>{{ tab.label }}</span>
      </button>
    </nav>

    <div class="tab-body">
      <!-- ------------------------------------------------------ 素材库 -->
      <section v-if="activeTab === 'stock'" class="tab-panel" role="tabpanel">
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">素材库状态</h3>
            <button
              class="btn btn-secondary btn-mini"
              :disabled="stockStatusLoading"
              @click="loadStockStatus"
            >
              <RefreshCw :size="13" :class="{ spinning: stockStatusLoading }" />
              <span>刷新</span>
            </button>
          </div>

          <div v-if="stockStatusError" class="error-bar">
            <AlertCircle :size="15" />
            <span class="error-text">{{ stockStatusError }}</span>
            <button
              class="btn btn-secondary btn-mini"
              :disabled="stockStatusLoading"
              @click="loadStockStatus"
            >
              <RefreshCw :size="13" />
              <span>重试</span>
            </button>
          </div>

          <div v-else-if="stockStatusLoading" class="loading-line">
            <Loader2 :size="14" class="spinning" />
            <span>正在读取素材库状态…</span>
          </div>

          <div v-else-if="!stockStatusEntries.length" class="empty-state">
            <span>暂无状态信息</span>
            <span class="empty-hint">服务返回为空，可点击刷新重试</span>
          </div>

          <div v-else class="kv-grid">
            <div v-for="entry in stockStatusEntries" :key="entry.key" class="kv-item">
              <span class="kv-key">{{ entry.key }}</span>
              <span class="kv-value">{{ entry.value }}</span>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <h3 class="card-title">素材搜索</h3>
            <span class="card-hint">按关键词检索素材，勾选后可批量下载</span>
          </div>

          <div class="form-row">
            <label class="field">
              <span class="field-label">关键词</span>
              <input
                v-model="stockKeyword"
                class="field-input"
                type="text"
                placeholder="例如：城市夜景"
                :disabled="stockSearching"
                @keyup.enter="runStockSearch"
              />
            </label>
            <label class="field field-narrow">
              <span class="field-label">数量</span>
              <input
                v-model.number="stockCount"
                class="field-input"
                type="number"
                min="1"
                max="50"
                :disabled="stockSearching"
              />
            </label>
            <button
              class="btn btn-primary"
              :disabled="stockSearching || !stockKeyword.trim()"
              @click="runStockSearch"
            >
              <Loader2 v-if="stockSearching" :size="14" class="spinning" />
              <Search v-else :size="14" />
              <span>{{ stockSearching ? '搜索中…' : '搜索' }}</span>
            </button>
          </div>

          <div v-if="stockError" class="error-bar">
            <AlertCircle :size="15" />
            <span class="error-text">{{ stockError }}</span>
            <button class="btn btn-secondary btn-mini" :disabled="stockSearching" @click="runStockSearch">
              <RefreshCw :size="13" />
              <span>重试</span>
            </button>
          </div>

          <div v-else-if="stockSearching" class="loading-line">
            <Loader2 :size="14" class="spinning" />
            <span>正在搜索素材…</span>
          </div>

          <div v-else-if="!stockRows.length" class="empty-state">
            <Search :size="22" class="empty-icon" />
            <span>{{ stockSearched ? '没有找到匹配的素材' : '尚未搜索' }}</span>
            <span class="empty-hint">
              {{ stockSearched ? '换个关键词或调整数量后重试' : '输入关键词后点击搜索' }}
            </span>
          </div>

          <template v-else>
            <div class="list-toolbar">
              <label class="check-label">
                <input class="check" type="checkbox" :checked="allSelected" @change="toggleSelectAll" />
                <span>全选</span>
              </label>
              <span class="toolbar-count">已选 {{ selectedIndexes.length }} / {{ stockRows.length }}</span>
              <button
                class="btn btn-primary btn-mini"
                :disabled="stockDownloading || !selectedIndexes.length"
                @click="runStockDownload"
              >
                <Loader2 v-if="stockDownloading" :size="13" class="spinning" />
                <Download v-else :size="13" />
                <span>{{ stockDownloading ? '下载中…' : '下载选中' }}</span>
              </button>
            </div>

            <div v-if="stockDownloadError" class="error-bar">
              <AlertCircle :size="15" />
              <span class="error-text">{{ stockDownloadError }}</span>
              <button
                class="btn btn-secondary btn-mini"
                :disabled="stockDownloading"
                @click="runStockDownload"
              >
                <RefreshCw :size="13" />
                <span>重试</span>
              </button>
            </div>

            <div class="stock-list">
              <div
                v-for="row in stockRows"
                :key="row.id"
                class="stock-item"
                :class="{ selected: isSelected(row.index) }"
              >
                <input
                  class="check"
                  type="checkbox"
                  :checked="isSelected(row.index)"
                  @change="toggleSelect(row.index)"
                />
                <div class="stock-main">
                  <div class="stock-title">{{ row.title }}</div>
                  <div v-if="row.subtitle" class="stock-subtitle" :title="row.subtitle">
                    {{ row.subtitle }}
                  </div>
                  <div v-if="row.meta.length" class="stock-meta">
                    <span v-for="(item, metaIndex) in row.meta" :key="metaIndex" class="meta-chip">
                      {{ item }}
                    </span>
                  </div>
                  <details class="json-block">
                    <summary>
                      <ChevronDown :size="13" class="chev" />
                      <span>原始字段</span>
                    </summary>
                    <pre class="json-pre">{{ prettyJson(row.raw) }}</pre>
                  </details>
                </div>
              </div>
            </div>

            <details v-if="stockRaw" class="json-block">
              <summary>
                <ChevronDown :size="13" class="chev" />
                <span>搜索原始响应</span>
              </summary>
              <pre class="json-pre">{{ prettyJson(stockRaw) }}</pre>
            </details>
          </template>

          <details v-if="stockDownloadResult" class="json-block">
            <summary>
              <ChevronDown :size="13" class="chev" />
              <span>下载结果</span>
            </summary>
            <pre class="json-pre">{{ prettyJson(stockDownloadResult) }}</pre>
          </details>
        </div>
      </section>

      <!-- ------------------------------------------------------ 图像生成 -->
      <section v-else-if="activeTab === 'image'" class="tab-panel" role="tabpanel">
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">图像生成</h3>
            <span class="card-hint">每次生成 1 张，提交后可查询原任务</span>
            <button class="btn btn-secondary btn-mini" data-testid="image-capability-refresh"
              :disabled="imageCapabilityLoading || imageGenerating" @click="loadImageCapability">核对模型</button>
          </div>
          <div v-if="imageCapabilityLoading" class="loading-line">正在读取图像能力…</div>
          <div v-else-if="imageCapability" class="card-hint" data-testid="image-capability">
            <span>模型：{{ imageCapability.profile }} / {{ imageCapability.model }}</span>
            <span v-if="!imageCapability.ready">{{ imageCapability.reason || '请先配置图像模型' }}</span>
            <span v-else-if="!imageCapability.idempotent_submission">当前服务需要支持原请求登记后才能提交</span>
          </div>

          <label class="field">
            <span class="field-label">提示词</span>
            <textarea
              v-model="imagePrompt"
              data-testid="image-prompt"
              class="field-textarea"
              rows="4"
              placeholder="描述画面主体、风格、光线与构图…"
              :disabled="imageBusy"
            ></textarea>
          </label>

          <div class="form-row">
            <label class="field field-narrow">
              <span class="field-label">尺寸</span>
              <select v-model="imageSize" data-testid="image-size" class="field-select" :disabled="imageBusy">
                <option v-for="size in imageSizes" :key="size" :value="size">{{ size }}</option>
              </select>
            </label>
            <label class="field field-narrow">
              <span class="field-label">数量</span>
              <input
                :value="1"
                data-testid="image-count"
                class="field-input"
                type="number"
                min="1"
                max="1"
                disabled
              />
            </label>
          </div>
          <label class="field">
            <span class="field-label">图片保存路径（PNG / JPEG 绝对路径）</span>
            <input v-model="imageOutput" data-testid="image-output" class="field-input"
              placeholder="填写完整文件路径，例如 D:/图片/封面.png" :disabled="imageBusy" />
          </label>
          <label class="field">
            <span><input v-model="imageFeeConfirmed" data-testid="image-fee-confirm" type="checkbox"
              :disabled="imageBusy || imageCapabilityLoading || !imageCapability?.ready" />
              已核对当前模型与生成费用，确认生成 1 张图片</span>
          </label>
          <div class="form-row">
            <button
              data-testid="image-submit"
              class="btn btn-primary"
              :disabled="!canGenerateImage"
              @click="runImageGen"
            >
              <Loader2 v-if="imageGenerating" :size="14" class="spinning" />
              <ImageIcon v-else :size="14" />
              <span>{{ imageGenerating ? '正在提交…' : '生成' }}</span>
            </button>
          </div>

          <div v-if="imageError" class="error-bar">
            <AlertCircle :size="15" />
            <span class="error-text">{{ imageError }}</span>
          </div>

          <div v-if="imagePending" class="card" data-testid="image-task">
            <div class="card-head">
              <span role="status">{{ imageStatusText }}</span>
              <button class="btn btn-secondary btn-mini" data-testid="image-recover"
                :disabled="imageGenerating || imageRefreshing" @click="refreshImageJob">
                {{ imageRefreshing ? '查询中…' : '查询原请求' }}
              </button>
            </div>
            <div class="card-hint">原请求：{{ imagePending.payload.client_request_id }}</div>
            <div v-if="imagePending.jobId" class="card-hint">任务：{{ imagePending.jobId }}</div>
            <div v-if="imageJob?.message">{{ imageJob.message }}</div>
            <div v-if="typeof imageJob?.progress === 'number'">进度：{{ imageJob.progress }}%</div>
            <div v-for="(path, index) in imageOutputs" :key="path" class="card">
              <div class="card-head">
                <span>{{ path }}</span>
                <button class="btn btn-secondary btn-mini" :data-testid="`image-preview-${index}`"
                  :disabled="imagePreviewLoading !== null" @click="previewImageOutput(index)">预览图片</button>
                <a v-if="imagePreviews[index]" :href="imagePreviews[index]" target="_blank" rel="noopener noreferrer"
                  :data-testid="`image-open-${index}`" class="btn btn-secondary btn-mini">打开图片</a>
              </div>
              <img v-if="imagePreviews[index]" :src="imagePreviews[index]" :alt="`生成图片 ${index + 1}`"
                style="display: block; max-width: 100%; max-height: 480px; object-fit: contain" />
            </div>
          </div>
          <div v-else-if="!imageGenerating" class="empty-state">
            <ImageIcon :size="22" class="empty-icon" />
            <span>暂无生成结果</span>
            <span class="empty-hint">填写提示词后点击生成</span>
          </div>

          <div v-if="imagePreviewError" class="error-bar" role="alert">{{ imagePreviewError }}</div>
        </div>
      </section>

      <!-- ------------------------------------------------------ 语音转写 -->
      <section v-else-if="activeTab === 'whisper'" class="tab-panel" role="tabpanel">
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">语音转写</h3>
            <span class="card-hint">输入本地音视频文件路径，调用转写引擎输出文本</span>
          </div>

          <div class="form-row">
            <label class="field">
              <span class="field-label">文件路径</span>
              <input
                v-model="whisperPath"
                class="field-input"
                type="text"
                placeholder="例如：D:\media\interview.mp4"
                :disabled="whisperRunning"
                @keyup.enter="runWhisper"
              />
            </label>
            <label class="field field-narrow">
              <span class="field-label">语言</span>
              <select v-model="whisperLanguage" class="field-select" :disabled="whisperRunning">
                <option v-for="item in WHISPER_LANGUAGES" :key="item.value" :value="item.value">
                  {{ item.label }}
                </option>
              </select>
            </label>
            <button
              class="btn btn-primary"
              :disabled="whisperRunning || !whisperPath.trim()"
              @click="runWhisper"
            >
              <Loader2 v-if="whisperRunning" :size="14" class="spinning" />
              <Mic v-else :size="14" />
              <span>{{ whisperRunning ? '转写中…' : '开始转写' }}</span>
            </button>
          </div>

          <p class="field-hint">选择「自动识别」时不指定语言，由引擎自行判定。</p>

          <div v-if="whisperError" class="error-bar">
            <AlertCircle :size="15" />
            <span class="error-text">{{ whisperError }}</span>
            <button class="btn btn-secondary btn-mini" :disabled="whisperRunning" @click="runWhisper">
              <RefreshCw :size="13" />
              <span>重试</span>
            </button>
          </div>

          <div v-else-if="whisperRunning" class="loading-line">
            <Loader2 :size="14" class="spinning" />
            <span>正在转写音频，长文件耗时较久…</span>
          </div>

          <div v-else-if="!whisperResult" class="empty-state">
            <Mic :size="22" class="empty-icon" />
            <span>暂无转写结果</span>
            <span class="empty-hint">填写文件路径后点击开始转写</span>
          </div>

          <details v-else class="json-block" open>
            <summary>
              <ChevronDown :size="13" class="chev" />
              <span>转写结果</span>
            </summary>
            <pre class="json-pre">{{ prettyJson(whisperResult) }}</pre>
          </details>
        </div>
      </section>

      <!-- ------------------------------------------------------ 视频生成 -->
      <section v-else-if="activeTab === 'video'" class="tab-panel" role="tabpanel">
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">视频生成</h3>
            <span class="card-hint">切换模式会重新读取该模式的能力信息</span>
          </div>
          <p v-if="video.target" class="field-hint" data-testid="video-shot-target">
            为分镜 {{ video.target.shot.shot_id }} 生成素材，目标长度
            {{ (video.target.shot.reference_end_seconds - video.target.shot.reference_start_seconds).toFixed(1) }} 秒。
            填写画面主体、动作和运镜，完成后可直接填回该分镜。
          </p>
          <p v-if="video.target" class="field-hint" data-testid="video-draft-note">{{ video.draftNote }}</p>
          <button v-if="video.target" class="btn btn-secondary" type="button"
            :disabled="videoGenerating || video.extractingFrame" data-testid="video-reference-frame"
            @click="video.useReferenceFrame()">
            {{ video.extractingFrame ? '正在抽取参考帧…' : '使用参考片本镜首帧（图生视频）' }}
          </button>

          <div class="form-row">
            <label class="field field-narrow">
              <span class="field-label">模式</span>
              <select v-model="videoKind" class="field-select" :disabled="videoGenerating">
                <option v-for="kind in VIDEO_KINDS" :key="kind.value" :value="kind.value">
                  {{ kind.label }}
                </option>
              </select>
            </label>
            <p class="field-hint">{{ videoKindHint }}</p>
          </div>

          <div class="sub-card">
            <div class="sub-head">
              <span class="sub-title">能力信息</span>
              <button class="btn btn-secondary btn-mini" :disabled="capabilityLoading" @click="loadCapability">
                <RefreshCw :size="13" :class="{ spinning: capabilityLoading }" />
                <span>刷新</span>
              </button>
            </div>

            <div v-if="capabilityError" class="error-bar">
              <AlertCircle :size="15" />
              <span class="error-text">{{ capabilityError }}</span>
              <button
                class="btn btn-secondary btn-mini"
                :disabled="capabilityLoading"
                @click="loadCapability"
              >
                <RefreshCw :size="13" />
                <span>重试</span>
              </button>
            </div>

            <div v-else-if="capabilityLoading" class="loading-line">
              <Loader2 :size="14" class="spinning" />
              <span>正在读取能力信息…</span>
            </div>

            <div v-else-if="!videoCapability" class="empty-state empty-compact">
              <span>暂无能力信息</span>
            </div>

            <template v-else>
              <p class="field-hint" data-testid="video-model-summary">
                {{ videoCapability.ready === false ? '当前模型未就绪' : '当前模型可用' }} ·
                {{ videoCapability.profile || videoCapability.provider || '当前档案' }} ·
                {{ videoCapability.model || '模型未设置' }}
              </p>
              <p v-if="videoCapability.reason" class="field-hint">{{ videoCapability.reason }}</p>
              <details class="json-block">
              <summary>
                <ChevronDown :size="13" class="chev" />
                <span>能力详情</span>
              </summary>
              <pre class="json-pre">{{ prettyJson(videoCapability) }}</pre>
              </details>
            </template>
          </div>

          <label class="field">
            <span class="field-label">提示词</span>
            <textarea
              v-model="videoPrompt"
              class="field-textarea"
              rows="3"
              placeholder="描述镜头运动、主体动作与画面氛围…"
              :disabled="videoGenerating"
            ></textarea>
          </label>

          <figure v-if="video.referenceFrameUrl && videoKind !== 't2v'" class="reference-frame-preview">
            <img :src="video.referenceFrameUrl" alt="本镜用于生成的参考首帧" data-testid="video-frame-preview" />
            <figcaption class="field-hint">本镜参考首帧 · 确认画面后填写主体、动作和运镜</figcaption>
          </figure>

          <label class="field">
            <span class="field-label">
              {{ videoKind === 'r2v' ? '参考图片路径或 URL' : '首帧图片路径或 URL' }}
              <span v-if="videoNeedsImage" class="required-mark">必填</span>
              <span v-else class="optional-mark">可选</span>
            </span>
            <input
              v-model="videoImage"
              class="field-input"
              type="text"
              placeholder="例如：D:\media\frame.png"
              :disabled="videoGenerating"
            />
          </label>

          <div class="form-row">
            <label class="field field-narrow">
              <span class="field-label">生成时长（秒）</span>
              <input v-model.number="video.duration" class="field-input" type="number"
                min="1" max="30" step="1" :disabled="videoGenerating" data-testid="video-duration" />
            </label>
            <label class="field field-narrow">
              <span class="field-label">生成分辨率</span>
              <select v-if="resolutionValues.length" v-model="video.resolution" class="field-select"
                :disabled="videoGenerating" data-testid="video-resolution">
                <option value="">{{ defaultResolution ? `模型默认（${defaultResolution}）` : '模型默认' }}</option>
                <option v-if="hasUnlistedResolution" :value="video.resolution">{{ video.resolution }}（需调整）</option>
                <option v-for="value in resolutionValues" :key="value" :value="value">{{ value }}</option>
              </select>
              <input v-else v-model="video.resolution" class="field-input" type="text"
                placeholder="模型默认，或按服务商填写" :disabled="videoGenerating" data-testid="video-resolution" />
            </label>
            <label class="field field-narrow">
              <span class="field-label">生成画幅</span>
              <select v-model="video.aspect" class="field-select" :disabled="videoGenerating"
                data-testid="video-aspect" @change="video.feeConfirmed = false">
                <option value="">模型默认</option>
                <option value="9:16">9:16 竖屏</option>
                <option value="16:9">16:9 横屏</option>
                <option value="1:1">1:1 方形</option>
              </select>
            </label>
            <label class="field">
              <span class="field-label">输出文件路径（留空使用设置中的输出目录）</span>
              <input v-model="video.outputPath" class="field-input" type="text"
                placeholder="例如：D:\videos\generated.mp4" :disabled="videoGenerating"
                data-testid="video-output-path" />
            </label>
          </div>
          <p v-if="resolutionError" class="field-hint" role="alert" data-testid="video-resolution-error">
            {{ resolutionError }}
          </p>
          <div v-if="durationError" class="field-hint" role="alert" data-testid="video-duration-error">
            {{ durationError }}
            <button v-if="suggestedDuration" class="btn btn-secondary btn-mini" type="button"
              :disabled="videoGenerating" data-testid="video-use-supported-duration"
              @click="video.duration = suggestedDuration">改为 {{ suggestedDuration }} 秒</button>
          </div>
          <p v-else-if="videoCapability?.duration_note" class="field-hint">{{ videoCapability.duration_note }}</p>
          <p v-if="videoCapability?.ready === false" class="field-hint" role="alert">
            {{ videoCapability.reason || '当前模式的视频模型尚未配置，请到设置中配置' }}
          </p>
          <label class="field-hint">
            <input v-model="video.feeConfirmed" type="checkbox"
              :disabled="videoGenerating || capabilityLoading || !videoCapability || videoCapability.ready === false"
              data-testid="video-fee-confirm" />
            已确认当前模型的单次费用，提交本次生成。
          </label>
          <div class="form-row">
            <button class="btn btn-primary" data-testid="video-submit"
              :disabled="!canGenerateVideo || capabilityLoading || videoCapability?.ready === false || Boolean(durationError) || Boolean(resolutionError)" @click="runVideoGen">
              <Loader2 v-if="videoGenerating" :size="14" class="spinning" />
              <Video v-else :size="14" />
              <span>{{ videoGenerating ? (video.statusText || '提交中…') : '提交生成' }}</span>
            </button>
            <span v-if="videoNeedsImage && !videoImage.trim()" class="inline-hint">
              当前模式需要图片路径后才能生成
            </span>
          </div>

          <div v-if="videoError" class="error-bar" role="alert">
            <AlertCircle :size="15" />
            <span class="error-text">{{ videoError }}</span>
          </div>
          <button v-if="video.pendingRequest" class="btn btn-secondary"
            :disabled="video.submitting || !video.recoverySupported" data-testid="video-recover-submit" @click="video.recoverSubmission()">
            恢复本次提交
          </button>
          <button v-if="video.pendingRequest" class="btn btn-secondary"
            @click="appStore.currentView = 'jobs'">到出片监视器核查</button>
          <button v-if="video.pendingRequest" class="btn btn-secondary" :disabled="video.submitting"
            @click="video.acknowledgePending()">已核查监视器和输出目录，清除此待核查记录</button>

          <label v-if="video.historyForTarget.length" class="field-hint" data-testid="video-history-picker">
            镜头生成历史
            <select class="input-field" data-testid="video-history-select" :value="video.historySelection"
              :disabled="video.busy || video.refreshing"
              @change="releaseOutputPreview(); video.selectHistory(($event.target as HTMLSelectElement).value)">
              <option v-for="entry in video.historyForTarget" :key="entry.jobId" :value="entry.jobId">
                {{ entry.shotId }} · {{ entry.kind }} · {{ entry.state }} · {{ entry.jobId }}
              </option>
            </select>
          </label>
          <p v-if="video.currentOutputAdopted" class="field-hint" data-testid="video-current-adoption">当前分镜采用此结果</p>
          <div v-if="video.jobId" class="sub-card" data-testid="video-job-status" aria-live="polite">
            <div class="form-row">
              <Loader2 v-if="video.active" :size="14" class="spinning" />
              <span>{{ video.statusText }} · {{ video.progress }}% · {{ video.jobId }}</span>
              <button class="btn btn-secondary btn-mini" :disabled="video.refreshing" @click="video.refresh()">重查进度</button>
              <button v-if="video.state === 'queued'" class="btn btn-secondary btn-mini" @click="video.cancel()">取消排队</button>
              <span v-else-if="video.active" class="field-hint">模型已接单，等待生成结果</span>
              <button class="btn btn-secondary btn-mini" @click="appStore.currentView = 'jobs'">出片监视器</button>
              <button v-if="video.trackingMissing" class="btn btn-secondary btn-mini"
                @click="video.clearMissingJob()">清除已不存在的任务</button>
            </div>
            <p v-if="video.trackingError" class="field-hint" role="alert">{{ video.trackingError }}</p>
            <p v-if="video.job?.message" class="field-hint">{{ video.job.message }}</p>
          </div>


          <div v-if="!video.jobId && !videoGenerating" class="empty-state">
            <Video :size="22" class="empty-icon" />
            <span>暂无生成结果</span>
            <span class="empty-hint">填写提示词后点击生成</span>
          </div>

          <div v-for="path in video.outputs" :key="path" class="sub-card" data-testid="video-output">
            <p class="field-hint">{{ path }}</p>
            <video v-if="previewOutput === path && video.mediaUrl(path)" :key="`${video.jobId}:${path}`"
              :ref="element => { outputPlayer = element as HTMLVideoElement | null; }" :src="video.mediaUrl(path)" controls preload="none"
              style="width: 100%; max-height: 280px" />
            <div class="form-row">
              <button class="btn btn-secondary" :disabled="video.importing || video.submitting" @click="previewGeneratedOutput(path)">
                导入素材库并预览
              </button>
              <button v-if="video.target" class="btn btn-primary" :disabled="video.importing || video.submitting"
                data-testid="video-apply-shot" @click="video.importOutput(path, true)">用于原分镜</button>
            </div>
          </div>
        </div>
      </section>

      <!-- ------------------------------------------------------ 技能 -->
      <section v-else class="tab-panel" role="tabpanel">
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">技能</h3>
            <div class="head-actions">
              <span class="card-hint">
                共 {{ skills.length }} 项，已启用 {{ enabledSkillCount }} 项
              </span>
              <button class="btn btn-secondary btn-mini" :disabled="skillsLoading" @click="loadSkills">
                <RefreshCw :size="13" :class="{ spinning: skillsLoading }" />
                <span>刷新</span>
              </button>
            </div>
          </div>

          <div v-if="skillsError" class="error-bar">
            <AlertCircle :size="15" />
            <span class="error-text">{{ skillsError }}</span>
            <button class="btn btn-secondary btn-mini" :disabled="skillsLoading" @click="loadSkills">
              <RefreshCw :size="13" />
              <span>重试</span>
            </button>
          </div>

          <div v-else-if="skillsLoading" class="loading-line">
            <Loader2 :size="14" class="spinning" />
            <span>正在读取技能列表…</span>
          </div>

          <div v-else-if="!skills.length" class="empty-state">
            <Puzzle :size="22" class="empty-icon" />
            <span>暂无可用技能</span>
            <span class="empty-hint">引擎未注册技能，或技能目录为空</span>
          </div>

          <div v-else class="skill-list">
            <div v-for="row in skills" :key="row.name" class="skill-row">
              <div class="skill-head" @click="toggleSkillDetail(row)">
                <ChevronDown :size="14" class="chev" :class="{ open: expandedName === row.name }" />
                <div class="skill-info">
                  <div class="skill-name">{{ row.name }}</div>
                  <div class="skill-desc">{{ row.desc || '暂无描述' }}</div>
                </div>
                <Loader2
                  v-if="togglingName === row.name"
                  :size="13"
                  class="spinning toggle-spinner"
                />
                <span class="skill-state" :class="row.enabled ? 'on' : 'off'">
                  {{ row.enabled ? '已启用' : '已停用' }}
                </span>
                <button
                  class="switch"
                  :class="{ on: row.enabled, busy: togglingName === row.name }"
                  :disabled="togglingName === row.name"
                  role="switch"
                  :aria-checked="row.enabled"
                  :aria-label="`切换技能 ${row.name}`"
                  @click.stop="toggleSkillEnabled(row)"
                >
                  <span class="switch-knob"></span>
                </button>
              </div>

              <div v-if="expandedName === row.name" class="skill-detail">
                <div v-if="detailLoadingName === row.name" class="loading-line">
                  <Loader2 :size="13" class="spinning" />
                  <span>正在读取技能详情…</span>
                </div>

                <div v-else-if="detailError && detailError.name === row.name" class="error-bar">
                  <AlertCircle :size="14" />
                  <span class="error-text">{{ detailError?.message }}</span>
                  <button class="btn btn-secondary btn-mini" @click.stop="fetchSkillDetail(row.name)">
                    <RefreshCw :size="13" />
                    <span>重试</span>
                  </button>
                </div>

                <pre v-else-if="skillDetails[row.name]" class="json-pre">{{ prettyJson(skillDetails[row.name]) }}</pre>

                <div v-else class="empty-state empty-compact">
                  <span>暂无详情</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.tools-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: 12px;
  color: var(--text-body);
}

/* ---------------- 顶部 ---------------- */

.tools-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-sm);
}

.header-main {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.header-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  flex-shrink: 0;
  border-radius: var(--radius-sm);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  color: var(--primary);
}

.header-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--text-title);
}

.header-desc {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}

/* ---------------- 标签页 ---------------- */

.tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 4px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
}

.tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 14px;
  font-size: 13px;
  font-weight: 500;
  font-family: inherit;
  color: var(--text-sub);
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--radius-pill);
  cursor: pointer;
  transition: background 0.18s, color 0.18s, border-color 0.18s;
}

.tab-btn:hover {
  background: var(--hover-bg);
  color: var(--text-title);
}

.tab-btn.active {
  background: var(--surface-card);
  border-color: var(--primary-border);
  color: var(--primary);
  box-shadow: var(--shadow-sm);
}

.tab-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.tab-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

/* ---------------- 卡片 ---------------- */

.card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-sm);
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.card-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-title);
}

.card-hint {
  font-size: 12px;
  color: var(--text-muted);
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.sub-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
}

.sub-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.sub-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-sub);
}

/* ---------------- 表单 ---------------- */

.reference-frame-preview { margin: 0; }
.reference-frame-preview img {
  display: block;
  width: 100%;
  max-height: 220px;
  object-fit: contain;
  border-radius: var(--radius-sm);
  background: var(--surface-alt);
}

.form-row {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex: 1;
  min-width: 180px;
}

.field-narrow {
  flex: 0 0 128px;
  min-width: 104px;
}

.field-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-sub);
}

.field-input,
.field-select,
.field-textarea {
  width: 100%;
  padding: 8px 10px;
  font-size: 13px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  color: var(--text-body);
  font-family: inherit;
  outline: none;
  box-sizing: border-box;
  transition: border-color 0.18s, box-shadow 0.18s;
}

.field-input:focus,
.field-select:focus,
.field-textarea:focus {
  border-color: var(--border-focus);
  box-shadow: 0 0 0 3px var(--border-glow);
}

.field-input:disabled,
.field-select:disabled,
.field-textarea:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.field-select {
  cursor: pointer;
}

.field-textarea {
  resize: vertical;
  min-height: 84px;
  line-height: 1.6;
}

.field-hint {
  margin: 0;
  flex: 1;
  min-width: 160px;
  padding-bottom: 9px;
  font-size: 12px;
  color: var(--text-muted);
}

.inline-hint {
  font-size: 12px;
  color: var(--warning-text);
  padding-bottom: 9px;
}

.required-mark {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: var(--warning-light);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
}

.optional-mark {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  color: var(--text-muted);
}

/* ---------------- 按钮 ---------------- */

.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 8px 14px;
  font-size: 13px;
  font-weight: 500;
  font-family: inherit;
  white-space: nowrap;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: background 0.18s, color 0.18s, border-color 0.18s;
}

.btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.btn-primary {
  background: var(--primary);
  color: #fff;
}

.btn-primary:not(:disabled):hover {
  background: var(--primary-hover);
}

.btn-secondary {
  background: transparent;
  border-color: var(--border);
  color: var(--text-body);
}

.btn-secondary:not(:disabled):hover {
  border-color: var(--primary-border);
  color: var(--primary);
}

.btn-mini {
  padding: 4px 9px;
  font-size: 12px;
}

/* ---------------- 状态 ---------------- */

.error-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-sm);
  color: var(--danger-text);
  font-size: 12.5px;
}

.error-text {
  flex: 1;
  min-width: 0;
  word-break: break-word;
}

.loading-line {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  font-size: 12.5px;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 28px 16px;
  text-align: center;
  font-size: 13px;
  color: var(--text-muted);
  background: var(--surface-alt);
  border: 1px dashed var(--border);
  border-radius: var(--radius-md);
}

.empty-compact {
  padding: 12px;
  font-size: 12.5px;
}

.empty-icon {
  color: var(--text-muted);
}

.empty-hint {
  font-size: 12px;
  color: var(--text-muted);
}

.spinning {
  animation: tools-spin 0.9s linear infinite;
}

@keyframes tools-spin {
  to {
    transform: rotate(360deg);
  }
}

/* ---------------- 键值 / 列表 ---------------- */

.kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 8px;
}

.kv-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.kv-key {
  font-family: 'Consolas', 'Menlo', monospace;
  font-size: 11.5px;
  color: var(--text-muted);
  word-break: break-all;
}

.kv-value {
  font-size: 12.5px;
  color: var(--text-body);
  white-space: pre-wrap;
  word-break: break-word;
}

.list-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.check-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-sub);
  cursor: pointer;
}

.check {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  margin-top: 2px;
  accent-color: var(--primary);
  cursor: pointer;
}

.toolbar-count {
  flex: 1;
  font-size: 12px;
  color: var(--text-muted);
}

.stock-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.stock-item {
  display: flex;
  gap: 10px;
  padding: 10px 12px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  transition: border-color 0.18s, background 0.18s;
}

.stock-item.selected {
  background: var(--primary-light);
  border-color: var(--primary-border);
}

.stock-main {
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex: 1;
  min-width: 0;
}

.stock-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-title);
  word-break: break-word;
}

.stock-subtitle {
  font-size: 12px;
  color: var(--text-sub);
  word-break: break-all;
}

.stock-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.meta-chip {
  padding: 2px 8px;
  font-size: 11.5px;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-pill);
}

/* ---------------- 技能 ---------------- */

.skill-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.skill-row {
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
}

.skill-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  cursor: pointer;
  transition: background 0.18s;
}

.skill-head:hover {
  background: var(--hover-bg);
}

.skill-info {
  display: flex;
  flex-direction: column;
  gap: 3px;
  flex: 1;
  min-width: 0;
}

.skill-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-title);
  word-break: break-all;
}

.skill-desc {
  font-size: 12px;
  color: var(--text-sub);
  word-break: break-word;
}

.skill-state {
  padding: 2px 8px;
  font-size: 11.5px;
  white-space: nowrap;
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
}

.skill-state.on {
  background: var(--success-light);
  border-color: var(--success-border);
  color: var(--success-text);
}

.skill-state.off {
  background: var(--surface-alt);
  color: var(--text-muted);
}

.skill-detail {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0 12px 12px;
}

.toggle-spinner {
  color: var(--primary);
}

.switch {
  position: relative;
  width: 36px;
  height: 20px;
  flex-shrink: 0;
  padding: 0;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  cursor: pointer;
  transition: background 0.18s, border-color 0.18s, opacity 0.18s;
}

.switch.on {
  background: var(--primary);
  border-color: var(--primary);
}

.switch:disabled {
  cursor: not-allowed;
}

.switch.busy {
  opacity: 0.6;
}

.switch-knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--surface-card);
  box-shadow: var(--shadow-sm);
  transition: transform 0.18s;
}

.switch.on .switch-knob {
  transform: translateX(16px);
}

/* ---------------- JSON 折叠块 ---------------- */

.json-block {
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.json-block > summary {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  font-size: 12.5px;
  color: var(--text-sub);
  cursor: pointer;
  list-style: none;
  user-select: none;
}

.json-block > summary::-webkit-details-marker {
  display: none;
}

.json-block[open] > summary {
  border-bottom: 1px solid var(--border-subtle);
  color: var(--text-title);
}

.json-block[open] .chev {
  transform: rotate(180deg);
}

.chev {
  flex-shrink: 0;
  color: var(--text-muted);
  transition: transform 0.18s;
}

.chev.open {
  transform: rotate(180deg);
}

.json-pre {
  margin: 0;
  padding: 10px 12px;
  max-height: 320px;
  overflow: auto;
  font-family: 'Consolas', 'Menlo', monospace;
  font-size: 12px;
  line-height: 1.55;
  color: var(--text-body);
  white-space: pre-wrap;
  word-break: break-word;
}

.json-block .json-pre {
  background: transparent;
  border: none;
}
</style>
