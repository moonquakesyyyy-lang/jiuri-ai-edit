import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import { channelHubApi } from '@/services/channel-hub-api';
import { generationStreamApi } from '@/services/generation-stream-api';
import type { ChannelHubState, ChannelModelItem, ModelParamDef } from '@/types/channel-hub';
import type { DirectGenKind, GenerationRecord, UploadedRefMedia } from '@/types/generation-stream';

const STORAGE_PREFS_KEY = 'jiuri_direct_gen_prefs_v1';

interface StoredPrefs {
  mode?: DirectGenKind;
  selectedModelByKind?: Partial<Record<DirectGenKind, string>>;
  paramsByModel?: Record<string, Record<string, any>>;
}

function readPrefs(): StoredPrefs {
  try {
    const raw = localStorage.getItem(STORAGE_PREFS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return typeof parsed === 'object' && parsed ? parsed : {};
  } catch {
    return {};
  }
}

function writePrefs(prefs: StoredPrefs): void {
  try {
    localStorage.setItem(STORAGE_PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // 忽略存储空间受限
  }
}

export function buildDefaultParams(model: ChannelModelItem | null): Record<string, any> {
  const out: Record<string, any> = {};
  const params = model?.capabilities?.params;
  if (!params || typeof params !== 'object') return out;
  for (const [key, spec] of Object.entries(params)) {
    if (!spec || spec.open === false) continue;
    if (spec.default !== undefined) {
      out[key] = spec.default;
    } else if (spec.type === 'enum' && Array.isArray(spec.options) && spec.options.length > 0) {
      out[key] = spec.options[0];
    } else if (spec.type === 'number') {
      out[key] = spec.min ?? 5;
    } else if (spec.type === 'boolean') {
      out[key] = false;
    }
  }
  return out;
}

export function estimateModelCost(
  model: ChannelModelItem | null,
  params: Record<string, any>,
  prompt: string,
  count: number,
): { cost: number; currency: string; configured: boolean } {
  if (!model || !model.pricing) return { cost: 0, currency: 'CNY', configured: false };
  const p = model.pricing;
  const currency = p.currency || 'CNY';
  const n = Math.max(1, Number(count || 1));

  let matched: number | null = null;
  if (Array.isArray(p.tiers)) {
    for (const tier of p.tiers) {
      if (!tier || tier.on === false) continue;
      const cond = tier.when;
      if (!cond || typeof cond !== 'object' || Object.keys(cond).length === 0) continue;
      let ok = true;
      for (const [ck, cv] of Object.entries(cond)) {
        const actual = params[ck];
        if (String(actual).toLowerCase() !== String(cv).toLowerCase()) {
          ok = false;
          break;
        }
      }
      if (ok && Number.isFinite(Number(tier.unit))) {
        matched = Number(tier.unit);
        break;
      }
    }
  }

  if (p.billing === 'per_second') {
    const rate = matched ?? Number(p.per_second ?? p.unit ?? 0);
    const dur = Math.max(1, Number(params.duration ?? 5));
    const cost = Math.max(0, rate * dur * n);
    return { cost: Math.round(cost * 10000) / 10000, currency, configured: rate > 0 };
  }
  if (p.billing === 'token') {
    const tin = Number(p.token_in ?? 0);
    const tout = Number(p.token_out ?? 0);
    const estIn = Math.max(0.1, (prompt || '').length / 500);
    const cost = Math.max(0, (tin * estIn + tout * 0.5) * n);
    return { cost: Math.round(cost * 10000) / 10000, currency, configured: tin > 0 || tout > 0 };
  }
  const unit = matched ?? Number(p.unit ?? 0);
  const cost = Math.max(0, unit * n);
  return { cost: Math.round(cost * 10000) / 10000, currency, configured: unit > 0 };
}

export const useGenerationComposerStore = defineStore('generationComposer', () => {
  const initial = readPrefs();

  const hubState = ref<ChannelHubState | null>(null);
  const loadingModels = ref(false);
  const modelsError = ref('');

  const mode = ref<DirectGenKind>(initial.mode || 'image');
  const prompt = ref('');
  const selectedModelByKind = ref<Partial<Record<DirectGenKind, string>>>(initial.selectedModelByKind || {});
  const paramsByModel = ref<Record<string, Record<string, any>>>(initial.paramsByModel || {});
  const references = ref<UploadedRefMedia[]>([]);
  const uploadingRefs = ref(false);
  const uploadError = ref('');

  /** 正在查看的对话 ID，'' 表示新建态 */
  const activeConversationId = ref('');

  function persist() {
    writePrefs({
      mode: mode.value,
      selectedModelByKind: selectedModelByKind.value,
      paramsByModel: paramsByModel.value,
    });
  }

  const onlineModels = computed<ChannelModelItem[]>(() =>
    (hubState.value?.models || []).filter(
      (m) => m.status === 'online' && m.enabled && ['image', 'video', 'audio', 'text'].includes(m.kind),
    ),
  );

  const modelsForMode = computed<ChannelModelItem[]>(() =>
    onlineModels.value.filter((m) => m.kind === mode.value),
  );

  const selectedModel = computed<ChannelModelItem | null>(() => {
    const list = modelsForMode.value;
    if (!list.length) return null;
    const saved = selectedModelByKind.value[mode.value];
    return list.find((m) => m.key === saved) || list[0];
  });

  const currentParams = computed<Record<string, any>>(() => {
    const m = selectedModel.value;
    if (!m) return {};
    const defaults = buildDefaultParams(m);
    const saved = paramsByModel.value[m.key] || {};
    return { ...defaults, ...saved };
  });

  const openParamEntries = computed<Array<[string, ModelParamDef]>>(() => {
    const params = selectedModel.value?.capabilities?.params;
    if (!params) return [];
    return Object.entries(params).filter(([, spec]) => spec && spec.open !== false);
  });

  const currentCount = computed<number>(() => {
    const raw = Number(currentParams.value.count ?? 1);
    return Number.isFinite(raw) ? Math.max(1, Math.min(4, Math.round(raw))) : 1;
  });

  const estimatedCost = computed(() =>
    estimateModelCost(selectedModel.value, currentParams.value, prompt.value, currentCount.value),
  );

  function isRefCompatible(refItem: UploadedRefMedia, model: ChannelModelItem | null = selectedModel.value): boolean {
    if (!model) return true;
    const refsCap = model.capabilities?.refs;
    if (!refsCap) return refItem.media_type === 'image' && (model.kind === 'image' || model.kind === 'video');
    if (refItem.media_type === 'image') return Boolean(refsCap.image?.on && (refsCap.image?.max ?? 0) > 0);
    if (refItem.media_type === 'video') return Boolean(refsCap.video?.on && (refsCap.video?.max ?? 0) > 0);
    if (refItem.media_type === 'audio') return Boolean(refsCap.audio?.on && (refsCap.audio?.max ?? 0) > 0);
    return false;
  }

  const maxRefCount = computed(() => {
    const caps = selectedModel.value?.capabilities?.refs;
    if (!caps) return mode.value === 'text' ? 0 : 4;
    let total = 0;
    if (caps.image?.on) total += caps.image.max || 0;
    if (caps.video?.on) total += caps.video.max || 0;
    if (caps.audio?.on) total += caps.audio.max || 0;
    return total;
  });

  async function refreshModels(force = false): Promise<void> {
    if (loadingModels.value) return;
    if (hubState.value && !force) return;
    loadingModels.value = true;
    modelsError.value = '';
    try {
      hubState.value = await channelHubApi.getState();
      // 若当前模式无可用模型但其他模式有，首次初始化时自动落到有模型的模式
      if (!force && modelsForMode.value.length === 0 && onlineModels.value.length > 0) {
        const firstKind = onlineModels.value[0].kind as DirectGenKind;
        mode.value = firstKind;
      }
    } catch (err) {
      modelsError.value = (err as Error).message || '读取模型列表失败';
    } finally {
      loadingModels.value = false;
    }
  }

  function setMode(next: DirectGenKind) {
    mode.value = next;
    persist();
  }

  function selectModel(modelKey: string) {
    selectedModelByKind.value = { ...selectedModelByKind.value, [mode.value]: modelKey };
    persist();
  }

  function setParam(key: string, value: any) {
    const m = selectedModel.value;
    if (!m) return;
    const prev = paramsByModel.value[m.key] || {};
    paramsByModel.value = {
      ...paramsByModel.value,
      [m.key]: { ...prev, [key]: value },
    };
    persist();
  }

  async function uploadFiles(files: FileList | File[]): Promise<void> {
    const list = Array.from(files || []);
    if (!list.length) return;
    uploadingRefs.value = true;
    uploadError.value = '';
    try {
      for (const f of list) {
        const uploaded = await generationStreamApi.uploadReference(f);
        if (!references.value.some((r) => r.media_id === uploaded.media_id)) {
          references.value = [...references.value, uploaded];
        }
      }
    } catch (err) {
      uploadError.value = (err as Error).message || '上传参考文件失败';
    } finally {
      uploadingRefs.value = false;
    }
  }

  function addReferenceMedia(item: UploadedRefMedia) {
    if (references.value.some((r) => r.media_id === item.media_id)) return;
    references.value = [...references.value, item];
    // 如果把图片用作参考而当前在纯文本模式，自动切到图片或视频模式便于继续生成
    if (item.media_type === 'image' && mode.value === 'text') {
      const hasVideo = onlineModels.value.some((m) => m.kind === 'video');
      mode.value = hasVideo ? 'video' : 'image';
      persist();
    }
  }

  function removeReference(mediaId: string) {
    references.value = references.value.filter((r) => r.media_id !== mediaId);
  }

  function clearPromptAndRefs() {
    prompt.value = '';
    references.value = [];
    uploadError.value = '';
  }

  function restoreFromRecord(record: GenerationRecord) {
    mode.value = record.kind;
    if (onlineModels.value.some((m) => m.key === record.model_key)) {
      selectedModelByKind.value = { ...selectedModelByKind.value, [record.kind]: record.model_key };
    }
    const uiParams = record.input?._ui_params;
    if (uiParams && typeof uiParams === 'object') {
      paramsByModel.value = {
        ...paramsByModel.value,
        [record.model_key]: { ...uiParams, count: record.count },
      };
    }
    prompt.value = record.prompt || '';
    references.value = Array.isArray(record.references) ? [...record.references] : [];
    persist();
  }

  function buildSubmitPayload() {
    const m = selectedModel.value;
    if (!m) throw new Error('请先在「设置 → 渠道与模型」上线至少一个可用模型');
    const images: string[] = [];
    const videos: string[] = [];
    const audios: string[] = [];
    for (const r of references.value) {
      if (!isRefCompatible(r, m)) continue;
      if (r.media_type === 'image') images.push(r.media_id);
      else if (r.media_type === 'video') videos.push(r.media_id);
      else if (r.media_type === 'audio') audios.push(r.media_id);
    }
    return {
      model_key: m.key,
      prompt: prompt.value.trim(),
      params: { ...currentParams.value },
      references: { images, videos, audios },
      count: currentCount.value,
    };
  }

  return {
    hubState,
    loadingModels,
    modelsError,
    mode,
    prompt,
    references,
    uploadingRefs,
    uploadError,
    activeConversationId,
    onlineModels,
    modelsForMode,
    selectedModel,
    currentParams,
    openParamEntries,
    currentCount,
    estimatedCost,
    maxRefCount,
    isRefCompatible,
    refreshModels,
    setMode,
    selectModel,
    setParam,
    uploadFiles,
    addReferenceMedia,
    removeReference,
    clearPromptAndRefs,
    restoreFromRecord,
    buildSubmitPayload,
  };
});
