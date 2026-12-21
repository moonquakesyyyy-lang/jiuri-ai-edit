<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue';
import { apiClient, ApiError } from '@/services/api-client';
import { legacyApi } from '@/services/legacy-api';
import { desktopBridge } from '@/services/desktop-bridge';
import { deriveCreationModelCapabilities } from '@/utils/creation-model-capabilities';
import { useVisiblePoll } from '@/composables/useVisiblePoll';
import type { ModelHub } from '@/types/api';
import type {
  CreationGenerationCapability, CreationGenerationChat, CreationGenerationSubmit,
  CreationGenerationUse, LegacyJob,
} from '@/types/legacy';

const props = withDefaults(defineProps<{
  hub: ModelHub | null;
  use: CreationGenerationUse;
  prompt: string;
  outputDirectory?: string;
  active?: boolean;
}>(), { active: true });
const emit = defineEmits<{
  settings: [];
  submitted: [prompt: string];
  busy: [busy: boolean];
}>();

const modelKey = ref('');
const capability = ref<CreationGenerationCapability | null>(null);
const loading = ref(false);
const busy = ref(false);
const error = ref('');
const storageError = ref('');
const size = ref('1024x1024');
const count = ref(1);
const duration = ref(6);
const resolution = ref('');
const aspect = ref('16:9');
const reference = ref('');
const output = ref('');
const maxTokens = ref(2048);
const feeConfirmed = ref(false);
const reply = ref('');
const job = ref<LegacyJob | null>(null);
const recovery = ref<{
  use: CreationGenerationUse;
  client_request_id: string;
  job_id: string;
  state: 'known' | 'unknown' | 'missing';
} | null>(null);
const prepared = ref<{ payload: CreationGenerationSubmit | CreationGenerationChat; fingerprint: string } | null>(null);
const refreshing = ref(false);
const capabilityReady = ref(false);
const activated = ref(true);
const visible = ref(document.visibilityState !== 'hidden');
let capabilityEpoch = 0;
let lifecycleEpoch = 0;
let inputEpoch = 0;
let alive = true;
let previewEpoch = 0;
const preview = ref('');
let previewSource = '';

const state = computed(() => deriveCreationModelCapabilities(props.hub, props.use));
const optionKey = (providerId: string, modelId: string) => JSON.stringify([providerId, modelId]);
const initialModel = computed(() => {
  const assigned = state.value.assignment;
  if (assigned && state.value.configured) return optionKey(assigned.providerId, assigned.modelId);
  const first = state.value.options.find(option => option.configured);
  return first ? optionKey(first.providerId, first.modelId) : '';
});
modelKey.value = initialModel.value;
const selected = computed(() => state.value.options.find(option =>
  optionKey(option.providerId, option.modelId) === modelKey.value));
const isVideo = computed(() => props.use.startsWith('video_'));
const needsReference = computed(() => props.use === 'video_i2v' || props.use === 'video_r2v');
const operationBusy = computed(() => busy.value || loading.value);
const available = computed(() => activated.value && visible.value && props.active !== false);
const taskActive = computed(() => Boolean(recovery.value && (recovery.value.state === 'unknown'
  || recovery.value.state === 'known' && (!job.value
    || ['queued', 'running', 'cancelling'].includes(job.value.state || job.value.status)))));
const reportedBusy = computed(() => busy.value || taskActive.value);
const statusText = computed(() => {
  if (!recovery.value) return '';
  if (recovery.value.state === 'unknown') return '提交状态待核对，请查询原请求';
  if (recovery.value.state === 'missing') return '原任务历史已清理，请到输出目录核查产物';
  const current = job.value?.state || job.value?.status || 'queued';
  return ({ queued: '排队中', running: '生成中', cancelling: '取消中', done: '已完成',
    succeeded: '已完成', failed: '生成失败', error: '生成失败', interrupted: '任务中断',
    cancelled: '已取消' } as Record<string, string>)[current] || current;
});
const storageKey = `jiuri_creation_generation_recovery_v1:${apiClient.getBootstrap().apiBaseUrl}`;
let modelHubFingerprint = '';

function hubFingerprint() {
  return JSON.stringify(props.hub);
}

function fingerprint() {
  return JSON.stringify({ use: props.use, modelKey: modelKey.value, prompt: props.prompt,
    size: size.value, count: count.value, duration: duration.value, resolution: resolution.value,
    aspect: aspect.value, reference: reference.value, output: output.value, maxTokens: maxTokens.value,
    hub: hubFingerprint(), outputDirectory: props.outputDirectory });
}

function invalidate() {
  prepared.value = null;
  feeConfirmed.value = false;
}

function saveRecovery() {
  try {
    if (recovery.value) localStorage.setItem(storageKey, JSON.stringify(recovery.value));
    else localStorage.removeItem(storageKey);
    storageError.value = '';
    return true;
  } catch {
    storageError.value = '恢复记录无法保存，请恢复本地存储后再提交';
    return false;
  }
}

function restoreRecovery() {
  try {
    const raw = localStorage.getItem(storageKey);
    if (!raw) return;
    const value = JSON.parse(raw);
    if (value.version !== undefined && value.version !== 1
      || !['chat', 'image', 'video_t2v', 'video_i2v', 'video_r2v'].includes(value.use)
      || typeof value.client_request_id !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(value.client_request_id)
      || typeof value.job_id !== 'string' || value.job_id && !/^[A-Za-z0-9_-]{1,100}$/.test(value.job_id)
      || !['known', 'unknown', 'missing'].includes(value.state)) throw new Error();
    recovery.value = { use: value.use, client_request_id: value.client_request_id,
      job_id: value.job_id, state: value.state };
    feeConfirmed.value = false;
  } catch { storageError.value = '原恢复记录暂时无法读取，请在任务记录中核查生成任务'; }
}

async function loadCapability() {
  const epoch = ++capabilityEpoch;
  const lifecycle = lifecycleEpoch;
  invalidate();
  capabilityReady.value = false;
  error.value = '';
  const option = selected.value;
  if (!alive || !available.value || !option?.configured) { loading.value = false; return false; }
  const hub = hubFingerprint();
  const selection = { use: props.use, provider_id: option.providerId, model_id: option.modelId,
    ...(isVideo.value && resolution.value ? { resolution: resolution.value } : {}) };
  loading.value = true;
  try {
    const result = await legacyApi.creationGenerationCapability(selection);
    if (!alive || !available.value || lifecycle !== lifecycleEpoch || epoch !== capabilityEpoch
      || hub !== hubFingerprint()) return false;
    if (result.ready !== true || result.use !== selection.use || result.provider_id !== selection.provider_id
      || result.model_id !== selection.model_id || !result.provider_signature || !result.capability_token) {
      throw new Error(result.reason || '模型能力响应无效，请重新读取');
    }
    capability.value = { ...result, resolution: selection.resolution ?? '' };
    modelHubFingerprint = hub;
    capabilityReady.value = true;
    return true;
  } catch (cause) {
    if (alive && available.value && epoch === capabilityEpoch) error.value = (cause as Error).message || '模型能力读取失败';
    return false;
  } finally { if (alive && epoch === capabilityEpoch) loading.value = false; }
}

watch([() => props.use, hubFingerprint], () => {
  const current = state.value.options.find(option => optionKey(option.providerId, option.modelId) === modelKey.value);
  if (!current?.configured) modelKey.value = initialModel.value;
}, { flush: 'sync' });
watch(fingerprint, () => { ++inputEpoch; invalidate(); }, { flush: 'sync' });
watch([modelKey, () => props.use, hubFingerprint, resolution], () => void loadCapability(),
  { immediate: true, flush: 'sync' });
watch(reportedBusy, value => emit('busy', value), { flush: 'post' });

async function chooseReference() {
  const epoch = inputEpoch;
  const lifecycle = lifecycleEpoch;
  try {
    const files = await desktopBridge.pickFiles({ extensions: ['png', 'jpg', 'jpeg'] });
    if (!alive || !available.value || lifecycle !== lifecycleEpoch || epoch !== inputEpoch) return;
    if (files.length) {
      if (!/\.(png|jpe?g)$/i.test(files[0]!)) throw new Error('请选择 PNG 或 JPEG 参考图片');
      reference.value = files[0]!;
    }
  } catch (cause) { error.value = (cause as Error).message || '参考图片选择失败'; }
}

function validate() {
  const current = capability.value;
  if (!selected.value?.configured || !current?.ready || !capabilityReady.value || loading.value
    || current.use !== props.use || current.provider_id !== selected.value.providerId
    || current.model_id !== selected.value.modelId
    || isVideo.value && (current.resolution ?? '') !== resolution.value) throw new Error('请先选择并读取可用模型');
  if (!Number.isFinite(current.expires_at) || current.expires_at * 1000 <= Date.now()) {
    throw new Error('模型确认已过期，请重新准备');
  }
  if (modelHubFingerprint && modelHubFingerprint !== hubFingerprint()) throw new Error('模型配置已变化，请重新读取能力');
  if (!props.prompt.trim() || props.prompt.trim().length > 16000) throw new Error('提示词须为 1 至 16000 字');
  if (props.use === 'image') {
    if (!current.sizes?.includes(size.value)) throw new Error('请选择当前模型支持的图片尺寸');
    if (!Number.isInteger(count.value) || count.value < 1 || count.value > (current.count_max ?? 1)) throw new Error('图片数量超出当前模型支持范围');
  }
  if (isVideo.value) {
    if (!Number.isInteger(duration.value) || duration.value < (current.duration_min ?? 1)
      || duration.value > (current.duration_max ?? 30)
      || current.duration_values?.length && !current.duration_values.includes(duration.value)) {
      throw new Error(current.duration_note || '视频时长不在当前模型支持范围内');
    }
    if (current.resolution_values?.length && resolution.value
      && !current.resolution_values.includes(resolution.value)) throw new Error('分辨率不在当前模型支持范围内');
    if (current.aspect_values?.length && aspect.value && !current.aspect_values.includes(aspect.value)) {
      throw new Error('画幅不在当前模型支持范围内');
    }
    if (needsReference.value && !/\.(png|jpe?g)$/i.test(reference.value.trim())) throw new Error('请提供 PNG 或 JPEG 参考图片的完整路径');
  }
  if (props.use === 'chat' && (!Number.isInteger(maxTokens.value) || maxTokens.value < 1 || maxTokens.value > 16384)) {
    throw new Error('最大输出须为 1 至 16384 的整数');
  }
}

async function prepare() {
  if (!alive || !available.value || operationBusy.value || recovery.value) return;
  const before = fingerprint();
  const epoch = inputEpoch;
  const lifecycle = lifecycleEpoch;
  const frozen = { use: props.use, prompt: props.prompt.trim(), size: size.value, count: count.value,
    duration: duration.value, resolution: resolution.value, aspect: aspect.value,
    reference: reference.value.trim(), output: output.value.trim(), maxTokens: maxTokens.value,
    outputDirectory: props.outputDirectory?.trim() };
  const currentDraft = () => alive && available.value && lifecycle === lifecycleEpoch
    && epoch === inputEpoch && before === fingerprint();
  busy.value = true;
  error.value = '';
  invalidate();
  try {
    const loaded = await loadCapability();
    if (!currentDraft()) throw new Error('参数已更新，请核对后重新准备');
    if (!loaded) return;
    validate();
    const current = capability.value!;
    const common = { use: frozen.use, provider_id: current.provider_id, model_id: current.model_id,
      provider_signature: current.provider_signature, capability_token: current.capability_token,
      confirmed: true as const, prompt: frozen.prompt };
    let payload: CreationGenerationSubmit | CreationGenerationChat;
    if (frozen.use === 'chat') payload = { ...common, client_request_id: `creation_${crypto.randomUUID()}`,
      max_tokens: frozen.maxTokens };
    else {
      let target = frozen.output;
      if (!target) {
        const directory = frozen.outputDirectory || (await apiClient.getSettings()).output_dir?.trim();
        if (!currentDraft()) throw new Error('参数已更新，请核对后重新准备');
        if (!directory) throw new Error('请填写输出文件路径或在设置中选择输出目录');
        target = `${directory.replace(/[\\/]+$/, '')}/jiuri-${frozen.use}-${crypto.randomUUID()}.${frozen.use === 'image' ? 'png' : 'mp4'}`;
      }
      payload = { ...common, output: target, client_request_id: `creation_${crypto.randomUUID()}`,
        ...(frozen.use === 'image' ? { size: frozen.size, count: frozen.count }
          : { duration: frozen.duration, aspect: frozen.aspect, resolution: frozen.resolution,
            ...(frozen.use !== 'video_t2v' ? { reference: frozen.reference } : {}) }) };
    }
    if (!currentDraft()) throw new Error('参数已更新，请核对后重新准备');
    validate();
    prepared.value = { payload, fingerprint: before };
  } catch (cause) {
    if (alive && available.value && lifecycle === lifecycleEpoch) error.value = (cause as Error).message || '生成准备失败';
  } finally { if (alive) busy.value = false; }
}

async function confirm() {
  const draft = prepared.value;
  if (!alive || !available.value || !draft || !feeConfirmed.value || operationBusy.value || recovery.value) return;
  if (draft.fingerprint !== fingerprint()) { invalidate(); error.value = '参数已变化，请重新准备'; return; }
  try { validate(); }
  catch (cause) { invalidate(); error.value = (cause as Error).message; return; }
  const lifecycle = lifecycleEpoch;
  const requestId = draft.payload.client_request_id;
  const currentRequest = () => alive && available.value && lifecycle === lifecycleEpoch
    && recovery.value?.client_request_id === requestId;
  busy.value = true;
  error.value = '';
  const submittedPrompt = draft.payload.prompt;
  recovery.value = { use: draft.payload.use, client_request_id: requestId, job_id: '', state: 'unknown' };
  job.value = null;
  if (!saveRecovery()) {
    recovery.value = null;
    busy.value = false;
    return;
  }
  invalidate();
  try {
    if (draft.payload.use !== 'chat') {
      const payload = draft.payload as CreationGenerationSubmit;
      const result = await legacyApi.submitCreationGeneration(payload);
      if (!currentRequest()) return;
      const identity = result as typeof result & { client_request_id?: string };
      if (!/^[A-Za-z0-9_-]{1,100}$/.test(result.job_id) || typeof result.duplicate !== 'boolean'
        || identity.client_request_id !== undefined && identity.client_request_id !== requestId) {
        throw new Error('提交结果待核对，请查询原请求');
      }
      recovery.value = { use: payload.use, client_request_id: requestId, job_id: result.job_id, state: 'known' };
      saveRecovery();
      emit('submitted', submittedPrompt);
      await refreshJob();
    } else {
      const payload = draft.payload as CreationGenerationChat;
      const result = await legacyApi.creationGenerationChat(payload);
      if (!currentRequest()) return;
      const identity = result as typeof result & { client_request_id?: string };
      if (result.ok !== true || typeof result.reply !== 'string' || result.provider_id !== payload.provider_id
        || result.model_id !== payload.model_id
        || identity.client_request_id !== undefined && identity.client_request_id !== requestId) {
        throw new Error('对话回执不匹配，请查询原请求');
      }
      reply.value = result.reply;
      recovery.value = null;
      saveRecovery();
      emit('submitted', submittedPrompt);
    }
  } catch (cause) {
    const rejected = cause instanceof ApiError && cause.status >= 400 && cause.status < 500
      && /^E_CREATION_(VALIDATION|SIGNATURE|EXPIRED|MODEL_CHANGED|CAPABILITY_CHANGED|MODEL_NOT_CONFIGURED|PROVIDER|MODEL_USE|ENDPOINT|CREDENTIALS|CAPABILITY|PROTOCOL|PATH|CONFIRMATION|PROMPT|USE|FIELDS|SIZE|COUNT|DURATION|RESOLUTION|ASPECT|REFERENCE)$/.test(cause.code || '');
    if (alive && recovery.value?.client_request_id === requestId && rejected) {
      recovery.value = null;
      capabilityReady.value = false;
      saveRecovery();
    }
    if (alive && available.value && lifecycle === lifecycleEpoch) error.value = (cause as Error).message || '提交状态待核对';
  } finally { if (alive) busy.value = false; }
}

async function refreshJob() {
  const current = recovery.value;
  if (!alive || !available.value || !current || refreshing.value) return;
  const lifecycle = lifecycleEpoch;
  const epoch = ++recoveryEpoch;
  const currentRequest = () => alive && available.value && lifecycle === lifecycleEpoch && epoch === recoveryEpoch
    && recovery.value?.client_request_id === current.client_request_id && recovery.value.use === current.use;
  refreshing.value = true;
  try {
    const result = await legacyApi.getCreationGenerationRequest(current.use, current.client_request_id);
    if (!currentRequest()) return;
    if (result.client_request_id !== current.client_request_id
      || !['known', 'unknown', 'missing'].includes(result.state)) throw new Error('原请求响应不匹配');
    if (result.state === 'known') {
      if (current.use === 'chat' || !result.job_id || current.job_id && current.job_id !== result.job_id) {
        throw new Error('原任务编号不匹配');
      }
      const detail = result.job as (LegacyJob & { client_request_id?: string; job_id?: string; module?: string }) | undefined;
      const module = current.use === 'image' ? 'image_gen' : 'video_gen';
      if (!detail || detail.id !== result.job_id || detail.module_id !== module
        || detail.client_request_id !== current.client_request_id
        || detail.job_id !== undefined && detail.job_id !== result.job_id
        || detail.module !== undefined && detail.module !== module) throw new Error('任务响应身份不匹配');
      job.value = detail;
    } else if (result.state === 'unknown') {
      error.value = '原请求状态未知，保留原请求编号并继续核对';
    } else {
      error.value = '原任务历史已清理，请到输出目录核查产物';
    }
    if (result.job_id && (!/^[A-Za-z0-9_-]{1,100}$/.test(result.job_id)
      || current.job_id && current.job_id !== result.job_id)) throw new Error('原任务编号不匹配');
    recovery.value = { ...current, state: result.state, job_id: result.job_id || current.job_id };
    saveRecovery();
    if (result.state === 'known') error.value = '';
  } catch (cause) { if (currentRequest()) error.value = (cause as Error).message || '原请求查询失败'; }
  finally { if (alive && epoch === recoveryEpoch) refreshing.value = false; }
}

function clearPreview() {
  ++previewEpoch;
  if (previewSource) apiClient.revokeBlobUrl(previewSource);
  previewSource = '';
  preview.value = '';
}

async function previewImage(index: number) {
  const current = recovery.value;
  if (!alive || !available.value || current?.use !== 'image' || !current.job_id || !job.value?.outputs[index]) return;
  clearPreview();
  const epoch = previewEpoch;
  const bootstrap = apiClient.getBootstrap();
  const base = bootstrap.apiBaseUrl || window.location.origin;
  const source = new URL(`/api/v1/image/jobs/${encodeURIComponent(current.job_id)}/media/${index}`, base).href;
  try {
    const url = await apiClient.getAuthenticatedBlobUrl(source, { strict: true });
    if (!alive || !available.value || epoch !== previewEpoch
      || current.client_request_id !== recovery.value?.client_request_id) { apiClient.revokeBlobUrl(source); return; }
    if (!url.startsWith('blob:')) { apiClient.revokeBlobUrl(source); throw new Error('图片预览读取失败'); }
    previewSource = source;
    preview.value = url;
  } catch (cause) {
    if (alive && available.value && epoch === previewEpoch) error.value = (cause as Error).message || '图片预览读取失败';
  }
}

async function reveal(path: string) {
  try { await desktopBridge.revealInFolder(path); }
  catch (cause) { error.value = (cause as Error).message || '打开输出目录失败'; }
}

function finishTracking() {
  if (taskActive.value) return;
  try { localStorage.removeItem(storageKey); } catch {
    storageError.value = '恢复记录清理失败，请在任务记录中核查原请求';
    return;
  }
  recovery.value = null;
  job.value = null;
  feeConfirmed.value = false;
  saveRecovery();
  clearPreview();
}

restoreRecovery();
let recoveryEpoch = 0;
useVisiblePoll(() => available.value && taskActive.value && recovery.value?.state === 'known'
  ? refreshJob() : undefined, 1500, { immediate: true });
watch(available, value => {
  ++lifecycleEpoch;
  ++capabilityEpoch;
  ++recoveryEpoch;
  loading.value = false;
  refreshing.value = false;
  capabilityReady.value = false;
  invalidate();
  clearPreview();
  if (value) {
    if (recovery.value) void refreshJob();
    else void loadCapability();
  }
}, { flush: 'sync' });
function onVisibility() { visible.value = document.visibilityState !== 'hidden'; }
onMounted(() => {
  document.addEventListener('visibilitychange', onVisibility);
  emit('busy', reportedBusy.value);
  if (recovery.value?.state === 'unknown') void refreshJob();
});
onActivated(() => { activated.value = true; });
onDeactivated(() => { activated.value = false; });
onBeforeUnmount(() => {
  alive = false;
  ++capabilityEpoch;
  ++lifecycleEpoch;
  ++recoveryEpoch;
  document.removeEventListener('visibilitychange', onVisibility);
  clearPreview();
  emit('busy', false);
});
defineExpose({ prepare });
</script>

<template>
  <section class="generation-panel" data-testid="creation-generation-panel" :data-use="use">
    <div class="generation-fields">
      <label class="model-field">本次模型
        <select v-model="modelKey" data-testid="generation-model" :disabled="busy || taskActive">
          <option value="">选择已配置模型</option>
          <option v-for="option in state.options" :key="optionKey(option.providerId, option.modelId)"
            :value="optionKey(option.providerId, option.modelId)" :disabled="!option.configured">
            {{ option.providerName }} · {{ option.modelId || option.protocol }}{{ option.configured ? '' : ` · ${option.reason}` }}
          </option>
        </select>
      </label>
      <template v-if="use === 'image'">
        <label>尺寸 / 比例<select v-model="size" data-testid="generation-size" :disabled="busy || taskActive">
          <option v-for="value in capability?.sizes ?? []" :key="value" :value="value">{{ value }}</option>
        </select></label>
        <label>张数<input v-model.number="count" data-testid="generation-count" type="number" min="1"
          :max="capability?.count_max ?? 1" :disabled="busy || taskActive" /></label>
      </template>
      <template v-if="isVideo">
        <label>时长 / 秒<input v-model.number="duration" data-testid="generation-duration" type="number" step="1"
          :min="capability?.duration_min ?? 1" :max="capability?.duration_max ?? 30" :disabled="busy || taskActive" /></label>
        <label>分辨率<select v-model="resolution" data-testid="generation-resolution" :disabled="busy || taskActive">
          <option value="">{{ capability?.default_resolution ? `默认 ${capability.default_resolution}` : '自动' }}</option>
          <option v-for="value in capability?.resolution_values ?? []" :key="value" :value="value">{{ value }}</option>
        </select></label>
        <label>画幅<select v-model="aspect" data-testid="generation-aspect" :disabled="busy || taskActive">
          <option value="">自动</option><option v-for="value in capability?.aspect_values ?? ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9']"
            :key="value" :value="value">{{ value }}</option>
        </select></label>
      </template>
      <label v-if="use === 'chat'">最大输出 / tokens<input v-model.number="maxTokens" data-testid="generation-max-tokens"
        type="number" min="1" max="16384" :disabled="busy || taskActive" /></label>
      <template v-if="needsReference">
        <label class="path-field">{{ use === 'video_i2v' ? '首帧图片' : '参考图片' }}
          <input v-model="reference" data-testid="generation-reference" placeholder="PNG / JPEG 的完整路径" :disabled="busy || taskActive" />
        </label>
        <button type="button" class="btn btn-secondary" data-testid="generation-pick-reference" :disabled="busy || taskActive" @click="chooseReference">选择图片</button>
      </template>
      <label v-if="use !== 'chat'" class="path-field">输出文件
        <input v-model="output" data-testid="generation-output" placeholder="留空使用设置中的输出目录" :disabled="busy || taskActive" />
      </label>
    </div>
    <p v-if="loading" role="status" data-testid="generation-loading">正在读取所选模型能力…</p>
    <p v-else-if="!selected?.configured" class="generation-note" data-testid="generation-unconfigured">
      {{ selected?.reason || state.reason }}。
      <button type="button" class="text-button" data-testid="generation-settings" @click="emit('settings')">配置模型</button>
    </p>
    <p v-else-if="capability" class="generation-note" data-testid="generation-capability">
      {{ selected.providerName }} · {{ capability.model_id }} · {{ capability.protocol }}
      <span v-if="use === 'image'"> · 每张单独生成，共 {{ count }} 次供应商请求</span>
      <span v-if="capability.duration_note"> · {{ capability.duration_note }}</span>
    </p>
    <button v-if="error && selected?.configured && !recovery" type="button" class="text-button"
      data-testid="generation-reload" :disabled="operationBusy" @click="loadCapability">重新读取能力</button>
    <p v-if="error" class="generation-error" role="alert" data-testid="generation-error">
      {{ error }}
      <button v-if="recovery" type="button" class="text-button" data-testid="generation-dismiss-error" @click="error = ''">收起</button>
    </p>
    <p v-if="storageError" class="generation-error" role="status">{{ storageError }}</p>
    <section v-if="prepared" class="generation-confirmation" data-testid="generation-confirmation" aria-label="生成确认">
      <strong>核对本次生成</strong>
      <p>{{ selected?.providerName }} · {{ prepared.payload.model_id }}</p>
      <p v-if="'size' in prepared.payload">{{ prepared.payload.size }} · {{ prepared.payload.count }} 张</p>
      <p v-else-if="'duration' in prepared.payload">{{ prepared.payload.duration }} 秒 · {{ prepared.payload.resolution || '默认分辨率' }} · {{ prepared.payload.aspect || '自动画幅' }}</p>
      <p v-if="'output' in prepared.payload" class="output-path">{{ prepared.payload.output }}</p>
      <p>费用金额未知；按服务商实际计费。请核对服务商价格后确认。</p>
      <label class="fee-check"><input v-model="feeConfirmed" data-testid="generation-fee-confirmed" type="checkbox" />已核对本次模型、参数与费用</label>
      <div class="confirmation-actions"><button type="button" class="btn btn-primary" data-testid="generation-confirm"
        :disabled="!feeConfirmed || operationBusy" @click="confirm">{{ busy ? '提交中…' : '确认并提交' }}</button>
        <button type="button" class="btn btn-secondary" data-testid="generation-cancel" :disabled="busy" @click="invalidate">返回编辑</button></div>
    </section>
    <section v-if="recovery" class="generation-result" data-testid="generation-task">
      <strong>{{ statusText }}</strong>
      <p>请求 {{ recovery.client_request_id }}<span v-if="recovery.job_id"> · 任务 {{ recovery.job_id }}</span></p>
      <p v-if="job?.error" class="generation-error">{{ job.error }}</p>
      <button type="button" class="btn btn-secondary" data-testid="generation-recover" :disabled="refreshing || busy" @click="refreshJob">
        {{ refreshing ? '查询中…' : '查询原请求' }}
      </button>
      <button v-if="!taskActive" type="button" class="btn btn-secondary" data-testid="generation-new" @click="finishTracking">开始下一次生成</button>
      <ul v-if="job?.outputs?.length" class="output-list"><li v-for="(path, index) in job.outputs" :key="path">
        <span>{{ path }}</span><button v-if="recovery.use === 'image'" type="button" class="text-button" :data-testid="`generation-preview-${index}`" @click="previewImage(index)">预览</button>
        <button type="button" class="text-button" @click="reveal(path)">打开目录</button>
      </li></ul>
      <img v-if="preview" :src="preview" class="generated-preview" alt="生成图片预览" data-testid="generation-image-preview" />
    </section>
    <section v-if="reply" class="generation-result" data-testid="generation-reply"><strong>文字生成结果</strong><p>{{ reply }}</p></section>
  </section>
</template>

<style scoped>
.generation-panel { padding: 0 18px 10px; min-width: 0; }
.generation-fields { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; min-width: 0; }
.generation-fields label { display: grid; gap: 4px; flex: 1 1 100px; min-width: 0; color: var(--text-sub); font-size: 11px; }
.generation-fields .model-field { flex-basis: 100%; }
.generation-fields .path-field { flex-basis: 65%; }
.generation-fields input, .generation-fields select { width: 100%; min-width: 0; padding: 6px 8px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); color: var(--text-body); font: inherit; }
.generation-note, .generation-panel > p { margin-top: 8px; color: var(--text-sub); font-size: 11px; line-height: 1.7; overflow-wrap: anywhere; }
.generation-error { color: var(--danger-text) !important; overflow-wrap: anywhere; }
.text-button { border: 0; background: transparent; color: var(--brand); font: inherit; font-size: 11px; cursor: pointer; }
.generation-confirmation, .generation-result { display: grid; gap: 8px; margin-top: 12px; padding: 12px; border: 1px solid var(--border-light); border-radius: var(--radius-sm); background: var(--surface-alt); color: var(--text-body); font-size: 12px; overflow-wrap: anywhere; }
.generation-result > p { white-space: pre-wrap; }
.fee-check, .confirmation-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.output-list { display: grid; gap: 8px; padding: 0; list-style: none; }
.output-list li { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.output-list li > span { flex: 1 1 100%; overflow-wrap: anywhere; }
.generated-preview { display: block; max-width: 100%; max-height: 380px; object-fit: contain; }
@media (max-width: 520px) { .generation-panel { padding: 0 10px 8px; }.generation-fields .path-field { flex-basis: 100%; }.generation-fields label { flex-basis: 90px; } }
</style>
