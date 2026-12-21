import { computed, ref, watch } from 'vue';
import { defineStore } from 'pinia';
import { legacyApi } from '../services/legacy-api';
import { apiClient, ApiError } from '../services/api-client';
import { useAssetStore } from './asset-store';
import { useReplicateStore } from './replicate-store';
import { useAppStore } from './app-state';
import type { LegacyJob } from '../types/legacy';
import type { ShotMappingItem } from '../types/task';
import { useAnalysisStore } from './analysis-store';
import { shotGenerationDraft } from '../utils/shot-generation-draft';
import { videoDurationError, videoResolutionError } from '../utils/video-duration';
import { readVideoTarget, VIDEO_TARGET_KEY, type VideoShotTarget } from './replicate-draft';

export type VideoKind = 't2v' | 'i2v' | 'r2v';
const STORAGE_KEY = 'jiuri_video_generation_job';
const PENDING_KEY = 'jiuri_video_generation_pending';
const FORM_KEY = 'jiuri_video_generation_form_v1';
const HISTORY_KEY = 'jiuri_video_generation_history_v1';
const HISTORY_LIMIT = 100;
const TERMINAL_STATES = ['done', 'adopted', 'error', 'failed', 'cancelled', 'interrupted'];

type VideoHistoryEntry = { referenceId: string; shotId: string; kind: VideoKind; jobId: string;
  state: string; prompt: string; image: string; duration: number; aspect: string; resolution: string;
  outputPath: string; outputs: string[]; target: VideoShotTarget | null; adoptedAssetId?: string; updatedAt: number };

function readHistory(): VideoHistoryEntry[] {
  try {
    const value = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]');
    return Array.isArray(value) ? value.filter(item => item && typeof item.jobId === 'string'
      && typeof item.referenceId === 'string' && typeof item.shotId === 'string'
      && ['t2v', 'i2v', 'r2v'].includes(item.kind) && typeof item.prompt === 'string'
      && typeof item.state === 'string' && Array.isArray(item.outputs))
      .slice(0, HISTORY_LIMIT).map(item => ({ ...item,
        image: typeof item.image === 'string' ? item.image : '',
        duration: Number.isFinite(item.duration) ? item.duration : 6,
        aspect: typeof item.aspect === 'string' ? item.aspect : '',
        resolution: typeof item.resolution === 'string' ? item.resolution : '',
        outputPath: typeof item.outputPath === 'string' ? item.outputPath : '',
        outputs: item.outputs.filter((output: unknown) => typeof output === 'string'),
        target: item.target?.referenceId === item.referenceId && item.target?.shot?.shot_id === item.shotId ? item.target : null,
      })) : [];
  } catch { return []; }
}

function historyJob(id: string, state: string, outputs: string[]): LegacyJob {
  return { id, module_id: 'video_gen', name: '视频生成历史', status: state as LegacyJob['status'],
    state: state as LegacyJob['state'], progress: state === 'done' ? 100 : 0,
    message: '', created_at: '', started_at: '', finished_at: '', outputs: [...outputs], result: null,
    error: '', interrupted: null, log_tail: [] };
}

function readPending(): { payload: Record<string, unknown>; recoverable: boolean; providerIdentity: string } | null {
  try {
    const value = JSON.parse(localStorage.getItem(PENDING_KEY) || 'null');
    const payload = value?.payload || value;
    return payload && typeof payload.client_request_id === 'string' && typeof payload.out === 'string'
      ? { payload, recoverable: value?.recoverable === true,
        providerIdentity: typeof value?.providerIdentity === 'string' ? value.providerIdentity : '' } : null;
  } catch {
    return null;
  }
}

function providerIdentity(value: Record<string, unknown>): string {
  return JSON.stringify(['profile', 'provider', 'protocol', 'endpoint', 'model', 'default_resolution', 'provider_signature']
    .map(key => value[key] ?? ''));
}

function readForm() {
  try {
    const value = JSON.parse(localStorage.getItem(FORM_KEY) || 'null');
    if (!value || value.version !== 1 || !['t2v', 'i2v', 'r2v'].includes(value.kind) ||
        ['prompt', 'image', 'aspect', 'outputPath', 'draftNote'].some(key => typeof value[key] !== 'string') ||
        typeof value.duration !== 'number' || !Number.isFinite(value.duration)) return null;
    return value as { kind: VideoKind; prompt: string; image: string; aspect: string;
      outputPath: string; draftNote: string; duration: number; resolution?: string };
  } catch {
    return null;
  }
}

export const useVideoGenerationStore = defineStore('videoGeneration', () => {
  const savedForm = readForm();
  const kind = ref<VideoKind>(savedForm?.kind || 't2v');
  const prompt = ref(savedForm?.prompt || '');
  const image = ref(savedForm?.image || '');
  const referenceFrame = ref<{ path: string; url: string } | null>(null);
  const referenceFrameUrl = computed(() => referenceFrame.value?.path === image.value
    ? referenceFrame.value.url : '');
  const outputPath = ref(savedForm?.outputPath || '');
  const duration = ref(savedForm?.duration ?? 6);
  const aspect = ref(savedForm?.aspect || '');
  const resolution = ref(typeof savedForm?.resolution === 'string' ? savedForm.resolution : '');
  const capability = ref<Record<string, unknown> | null>(null);
  let capabilitySignature = '';
  const feeConfirmed = ref(false);
  const submitting = ref(false);
  const refreshing = ref(false);
  const importing = ref(false);
  const extractingFrame = ref(false);
  const error = ref('');
  const trackingError = ref('');
  const trackingMissing = ref(false);
  const savedPending = readPending();
  const pendingRequest = ref<Record<string, unknown> | null>(savedPending?.payload || null);
  const pendingProviderIdentity = ref(savedPending?.providerIdentity || '');
  const recoverySupported = ref(savedPending?.recoverable || false);
  const draftNote = ref(savedForm?.draftNote || '');
  const jobId = ref(localStorage.getItem(STORAGE_KEY) || '');
  const job = ref<LegacyJob | null>(null);
  const history = ref<VideoHistoryEntry[]>(readHistory());
  let selectingHistory = false;
  const savedJobId = localStorage.getItem(STORAGE_KEY) || '';
  const savedJob = history.value.find(item => item.jobId === savedJobId);
  const historySelection = ref(savedJobId);
  if (savedJob && !savedForm) {
    kind.value = savedJob.kind;
    prompt.value = savedJob.prompt;
    image.value = savedJob.image;
    duration.value = savedJob.duration;
    aspect.value = savedJob.aspect;
    resolution.value = savedJob.resolution;
    outputPath.value = savedJob.outputPath;
  }
  const target = ref<VideoShotTarget | null>(readVideoTarget());
  const assets = useAssetStore();
  const replicate = useReplicateStore();
  const app = useAppStore();
  let formWarningShown = false;
  const active = computed(() => Boolean(jobId.value) &&
    (!job.value || !TERMINAL_STATES.includes(job.value.state || job.value.status)));
  const busy = computed(() => submitting.value || active.value || importing.value || Boolean(pendingRequest.value));
  const state = computed(() => job.value?.state || job.value?.status || (jobId.value ? 'queued' : ''));
  const outputs = computed(() => ['done', 'adopted'].includes(state.value) ? (job.value?.outputs || []) : []);
  const historyForTarget = computed(() => history.value.filter(item => item.referenceId === replicate.referenceAssetId
    && (!target.value || item.shotId === target.value.shot.shot_id) && item.kind === kind.value));
  const currentHistory = computed(() => history.value.find(item => item.jobId === jobId.value));
  const currentOutputAdopted = computed(() => {
    const entry = currentHistory.value;
    return Boolean(entry?.adoptedAssetId && entry.referenceId === replicate.referenceAssetId
      && replicate.shots.find(shot => shot.shot_id === entry.shotId)?.source_asset_id === entry.adoptedAssetId);
  });
  const progress = computed(() => {
    const n = job.value?.progress;
    return typeof n === 'number' && Number.isFinite(n)
      ? Math.min(100, Math.max(0, Math.round(n))) : 0;
  });
  const statusText = computed(() => ({
    queued: '排队中', running: '生成中', cancelling: '取消中', done: '生成完成', adopted: '已用于分镜',
    error: '生成失败', failed: '生成失败', cancelled: '已取消', interrupted: '已中断',
  }[state.value] || (state.value ? `任务状态：${state.value}` : '')));
  const canSubmit = computed(() => !busy.value && prompt.value.trim().length > 0 &&
    !extractingFrame.value && (kind.value === 't2v' || image.value.trim().length > 0) && feeConfirmed.value);

  function updateCapability(value: Record<string, unknown>) {
    const signature = providerIdentity(value);
    const changed = Boolean(capabilitySignature && capabilitySignature !== signature);
    capability.value = value;
    capabilitySignature = signature;
    if (changed) feeConfirmed.value = false;
    return changed;
  }

  watch([kind, prompt, image, duration, aspect, resolution, outputPath], () => {
    feeConfirmed.value = false;
  }, { flush: 'sync' });

  watch([kind, prompt, image, duration, aspect, resolution, outputPath, draftNote], () => {
    try {
      localStorage.setItem(FORM_KEY, JSON.stringify({ version: 1, kind: kind.value,
        prompt: prompt.value, image: image.value, duration: duration.value, aspect: aspect.value,
        resolution: resolution.value,
        outputPath: outputPath.value, draftNote: draftNote.value }));
    } catch {
      if (!formWarningShown) {
        formWarningShown = true;
        app.addToast({ type: 'warning', title: '生成草稿保存失败',
          message: '浏览器存储不可用，请保持页面打开直到提交完成' });
      }
    }
  }, { flush: 'sync' });

  watch(target, () => {
    try {
      if (target.value) localStorage.setItem(VIDEO_TARGET_KEY, JSON.stringify(target.value));
      else localStorage.removeItem(VIDEO_TARGET_KEY);
    } catch {
      app.addToast({ type: 'warning', title: '生成目标保存失败',
        message: '浏览器存储不可用，请保持页面打开直到回填分镜' });
    }
  }, { deep: true, flush: 'sync' });

  function prepareShot(shot: ShotMappingItem, returnView?: 'agent-chat') {
    if (busy.value) {
      app.addToast({ type: 'info', title: importing.value ? '正在导入生成视频' : '已有视频任务',
        message: '完成当前操作后可为其他分镜生成素材' });
      return;
    }
    const nextTarget = { referenceId: replicate.referenceAssetId, shot: { ...shot }, ...(returnView ? { returnView } : {}) };
    const previous = history.value.find(item => item.referenceId === nextTarget.referenceId
      && item.shotId === shot.shot_id && item.kind === 't2v');
    jobId.value = '';
    job.value = null;
    target.value = nextTarget;
    duration.value = Math.min(15, Math.max(2,
      Math.ceil(shot.reference_end_seconds - shot.reference_start_seconds)));
    const draft = shotGenerationDraft(shot, replicate.referenceAssetId, useAnalysisStore().currentResult);
    prompt.value = draft.prompt;
    draftNote.value = draft.note;
    kind.value = 't2v';
    const reference = replicate.referenceAsset;
    const ratio = reference?.width && reference?.height ? reference.width / reference.height : 0;
    aspect.value = [['16:9', 16 / 9], ['9:16', 9 / 16], ['1:1', 1]].find(
      ([, value]) => ratio && Math.abs(ratio / Number(value) - 1) < 0.02,
    )?.[0] as string || '';
    image.value = '';
    referenceFrame.value = null;
    feeConfirmed.value = false;
    historySelection.value = previous?.jobId || '';
    jobId.value = previous?.jobId || '';
    job.value = previous ? historyJob(previous.jobId, previous.state, previous.outputs) : null;
    error.value = '';
    trackingError.value = '';
    trackingMissing.value = false;
    if (previous) localStorage.setItem(STORAGE_KEY, previous.jobId);
    else localStorage.removeItem(STORAGE_KEY);
    app.currentView = returnView || 'tools';
  }

  async function useReferenceFrame() {
    const selected = target.value;
    if (!selected?.referenceId || busy.value || extractingFrame.value) return;
    extractingFrame.value = true;
    try {
      const frame = await apiClient.requestLegacy<{ path: string; preview_url?: string }>(
        `/assets/${encodeURIComponent(selected.referenceId)}/frame`, {
          method: 'POST', body: JSON.stringify({ seconds: selected.shot.reference_start_seconds }),
          timeoutMs: 90000,
        });
      if (target.value !== selected) return;
      image.value = frame.path;
      const base = apiClient.getBootstrap().apiBaseUrl.replace(/\/+$/, '');
      referenceFrame.value = frame.preview_url
        ? { path: frame.path, url: `${base}${frame.preview_url}` } : null;
      kind.value = 'i2v';
      feeConfirmed.value = false;
      error.value = '';
    } catch (err) {
      error.value = `参考片抽帧失败：${(err as Error).message}`;
    } finally {
      extractingFrame.value = false;
    }
  }

  async function refresh() {
    if (!jobId.value || refreshing.value || submitting.value || (job.value && !active.value)) return;
    refreshing.value = true;
    const id = jobId.value;
    try {
      const snapshot = await legacyApi.getJob(id);
      if (id !== jobId.value) return;
      job.value = snapshot;
      saveHistory(snapshot);
      trackingMissing.value = false;
      trackingError.value = '';
      const currentState = snapshot.state || snapshot.status;
      if (['error', 'failed', 'cancelled', 'interrupted'].includes(currentState)) {
        error.value = snapshot.error || snapshot.message || statusText.value;
      } else if (currentState === 'done' && !snapshot.outputs?.length) {
        error.value = '任务已结束，但没有返回视频文件，请到出片监视器查看日志';
      }
    } catch (err) {
      trackingMissing.value = err instanceof ApiError && err.status === 404;
      trackingError.value = `任务状态读取失败：${(err as Error).message}。可重查进度或到出片监视器查看`;
    } finally {
      refreshing.value = false;
    }
  }

  async function submit() {
    if (!canSubmit.value) return;
    const snapshot = () => ({ kind: kind.value, prompt: prompt.value.trim(), image: image.value.trim(),
      duration: duration.value, aspect: aspect.value, resolution: resolution.value.trim(), out: outputPath.value.trim() });
    const form = snapshot();
    const formUnchanged = () => feeConfirmed.value && JSON.stringify(snapshot()) === JSON.stringify(form);
    if (!Number.isInteger(form.duration) || form.duration < 1 || form.duration > 30) {
      error.value = '生成时长需为 1～30 秒的整数，具体支持范围以所选模型为准';
      return;
    }
    submitting.value = true;
    error.value = '';
    trackingError.value = '';
    let submitted = false;
    try {
      const capability = await legacyApi.videoCapability(form.kind, form.resolution);
      updateCapability(capability);
      if (!formUnchanged()) throw new Error('生成参数或模型已变化，请核对当前模型与费用后重新确认');
      if (capability.ready === false) throw new Error(String(capability.reason || '所选视频模型尚未配置'));
      const resolutionError = videoResolutionError(capability, form.resolution);
      if (resolutionError) throw new Error(resolutionError);
      const durationError = videoDurationError(capability, form.duration);
      if (durationError) throw new Error(durationError);
      recoverySupported.value = capability.idempotent_submission === true;
      let out = form.out;
      if (!out) {
        const settings = await apiClient.getSettings();
        const dir = settings.output_dir?.trim();
        if (!dir) throw new Error('请先选择输出文件路径，或在设置中填写输出目录');
        out = `${dir.replace(/[\\/]+$/, '')}/jiuri-video-${crypto.randomUUID()}.mp4`;
      }
      if (!formUnchanged()) throw new Error('生成参数或模型已变化，请核对当前模型与费用后重新确认');
      const payload: Record<string, unknown> = {
        kind: form.kind, prompt: form.prompt, out, duration: form.duration,
        client_request_id: `video_${crypto.randomUUID()}`,
      };
      if (form.aspect) payload.aspect = form.aspect;
      if (form.resolution) payload.resolution = form.resolution;
      if (form.kind === 'i2v') payload.image = form.image;
      if (form.kind === 'r2v') payload.ref_image = form.image;
      if (typeof capability.provider_signature === 'string' && capability.provider_signature) {
        payload.provider_signature = capability.provider_signature;
      }
      pendingRequest.value = payload;
      pendingProviderIdentity.value = providerIdentity(capability);
      savePending();
      jobId.value = '';
      job.value = null;
      localStorage.removeItem(STORAGE_KEY);
      feeConfirmed.value = false;
      submitted = await sendPending();
    } catch (err) {
      error.value = (err as Error).message || '提交生成任务失败';
    } finally {
      submitting.value = false;
    }
    if (submitted) await refresh();
  }

  function savePending() {
    localStorage.setItem(PENDING_KEY, JSON.stringify({ payload: pendingRequest.value,
      recoverable: recoverySupported.value, providerIdentity: pendingProviderIdentity.value }));
  }

  function saveHistory(snapshot = job.value) {
    if (selectingHistory || !snapshot || !jobId.value || snapshot.id !== jobId.value) return;
    const previous = history.value.find(item => item.jobId === jobId.value);
    const entry: VideoHistoryEntry = { referenceId: target.value?.referenceId || '',
      shotId: target.value?.shot.shot_id || '', kind: kind.value, jobId: jobId.value,
      prompt: prompt.value, image: image.value,
      duration: duration.value, aspect: aspect.value, resolution: resolution.value,
      outputPath: outputPath.value,
      target: target.value ? JSON.parse(JSON.stringify(target.value)) : null,
      ...previous,
      state: snapshot.state || snapshot.status || '',
      outputs: Array.isArray(snapshot.outputs) ? [...snapshot.outputs] : [],
      updatedAt: Date.now() };
    history.value = [entry, ...history.value.filter(item => item.jobId !== entry.jobId)].slice(0, HISTORY_LIMIT);
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(history.value)); } catch {
      app.addToast({ type: 'warning', title: '生成历史保存失败', message: '当前记录保留在本页，请保持页面打开并核对出片监视器' });
    }
  }

  watch([jobId, job], () => saveHistory(), { deep: true, flush: 'sync' });

  async function selectHistory(id: string) {
    if (id === jobId.value) return true;
    const entry = history.value.find(item => item.jobId === id && historyForTarget.value.some(candidate => candidate.jobId === id));
    if (!entry || busy.value || refreshing.value) return false;
    selectingHistory = true;
    historySelection.value = id;
    prompt.value = entry.prompt;
    kind.value = entry.kind;
    image.value = entry.image;
    duration.value = entry.duration;
    aspect.value = entry.aspect;
    resolution.value = entry.resolution;
    outputPath.value = entry.outputPath;
    const currentShot = replicate.shots.find(shot => shot.shot_id === entry.shotId);
    const original = entry.target?.shot;
    target.value = currentShot && original
      && currentShot.reference_start_seconds === original.reference_start_seconds
      && currentShot.reference_end_seconds === original.reference_end_seconds
      ? { ...entry.target!, shot: { ...currentShot } } : null;
    jobId.value = entry.jobId;
    job.value = historyJob(entry.jobId, entry.state, entry.outputs);
    selectingHistory = false;
    feeConfirmed.value = false;
    error.value = '';
    trackingError.value = '';
    trackingMissing.value = false;
    try { localStorage.setItem(STORAGE_KEY, id); } catch {
      app.addToast({ type: 'warning', title: '历史选择保存失败', message: '当前结果仍可查看，请保持页面打开' });
    }
    if (!TERMINAL_STATES.includes(entry.state)) await refresh();
    return true;
  }

  async function sendPending(): Promise<boolean> {
    if (!pendingRequest.value) return false;
    let id = '';
    try {
      const result = await legacyApi.videoGen(pendingRequest.value);
      id = typeof result.job_id === 'string' ? result.job_id.trim() : '';
      if (!id) throw new Error('生成接口没有返回任务编号，请到出片监视器核查');
    } catch (err) {
      if (err instanceof ApiError && err.status === 410) {
        recoverySupported.value = false;
        savePending();
        error.value = err.message;
        return false;
      }
      if (err instanceof ApiError && err.status >= 400 && err.status < 500 &&
          ![408, 409, 410, 429].includes(err.status)) {
        pendingRequest.value = null;
        localStorage.removeItem(PENDING_KEY);
        error.value = err.message;
      } else if (err instanceof ApiError && err.status === 409) {
        error.value = err.message;
      } else {
        error.value = `提交结果待核查：${(err as Error).message}。` + (recoverySupported.value
          ? '可恢复本次提交，使用同一请求编号查询或创建任务'
          : '当前引擎未提供提交恢复能力，请到出片监视器核查本次任务');
      }
      return false;
    }
    jobId.value = id;
    historySelection.value = id;
    saveHistory(historyJob(id, 'queued', []));
    pendingRequest.value = null;
    pendingProviderIdentity.value = '';
    outputPath.value = '';
    error.value = '';
    let storageFailed = false;
    let staleRecord = false;
    try {
      localStorage.setItem(STORAGE_KEY, id);
    } catch {
      storageFailed = true;
      try { localStorage.removeItem(STORAGE_KEY); } catch { staleRecord = true; }
    }
    try {
      localStorage.removeItem(PENDING_KEY);
    } catch {
      storageFailed = true;
      try { localStorage.setItem(PENDING_KEY, 'null'); } catch { staleRecord = true; }
    }
    if (storageFailed) {
      app.addToast({ type: 'warning', title: '任务恢复记录保存失败', duration: 0,
        message: `任务 ${id} 已接单，请保持页面打开并继续查询进度。` +
          (staleRecord ? '本地旧记录未清理，重开页面后请到出片监视器按此任务编号核查。'
            : '重开页面后请到出片监视器按此任务编号核查。') });
    }
    return true;
  }

  async function recoverSubmission() {
    if (!pendingRequest.value || submitting.value || !recoverySupported.value) return;
    submitting.value = true;
    let recovered = false;
    try {
      if (!pendingRequest.value.provider_signature) {
        if (!pendingProviderIdentity.value) {
          throw new Error('这次提交缺少原模型档案记录，请先到出片监视器核查原任务');
        }
        const current = await legacyApi.videoCapability(String(pendingRequest.value.kind || 't2v'),
          String(pendingRequest.value.resolution || ''));
        updateCapability(current);
        if (providerIdentity(current) !== pendingProviderIdentity.value) {
          throw new Error('视频模型档案已变化，请恢复原服务与模型后再恢复本次提交');
        }
      }
      recovered = await sendPending();
    } catch (err) {
      error.value = (err as Error).message;
    } finally {
      submitting.value = false;
    }
    if (recovered) await refresh();
  }

  function clearMissingJob() {
    if (!trackingMissing.value || refreshing.value) return;
    jobId.value = '';
    job.value = null;
    trackingError.value = '';
    trackingMissing.value = false;
    localStorage.removeItem(STORAGE_KEY);
  }

  function acknowledgePending() {
    if (!pendingRequest.value || submitting.value) return;
    pendingRequest.value = null;
    pendingProviderIdentity.value = '';
    recoverySupported.value = false;
    feeConfirmed.value = false;
    error.value = '';
    localStorage.removeItem(PENDING_KEY);
  }

  async function cancel() {
    if (!active.value) return;
    try {
      await legacyApi.cancelJob(jobId.value);
      await refresh();
    } catch (err) {
      trackingError.value = (err as Error).message || '取消请求失败';
    }
  }

  async function importOutput(path: string, applyToShot = false) {
    if (!outputs.value.includes(path) || importing.value || submitting.value) return;
    const selectedTarget = target.value;
    const selected = selectedTarget && { referenceId: selectedTarget.referenceId, shot: { ...selectedTarget.shot } };
    const selectedJobId = jobId.value;
    importing.value = true;
    try {
      let asset = assets.assets.find((item) => item.path === path);
      if (!asset) {
        await assets.importFromPaths([path]);
        asset = assets.assets.find((item) => item.path === path);
      }
      if (!asset) throw new Error('视频尚未成功导入素材库，请检查文件是否存在');
      if (applyToShot) {
        if (target.value !== selectedTarget || jobId.value !== selectedJobId || !outputs.value.includes(path)) {
          throw new Error('生成目标已变化，视频已导入素材库，请回到分镜表选择该视频');
        }
        const shot = selected && replicate.shots.find((item) => item.shot_id === selected.shot.shot_id);
        if (!selected || !shot || selected.referenceId !== replicate.referenceAssetId ||
            Object.keys(selected.shot).some((key) =>
              shot[key as keyof ShotMappingItem] !== selected.shot[key as keyof ShotMappingItem])) {
          throw new Error('原分镜已修改，视频已导入素材库，请回到分镜表选择该视频');
        }
        const length = shot.reference_end_seconds - shot.reference_start_seconds;
        if (Number(asset.duration_seconds || asset.duration || 0) + 0.05 < length) {
          throw new Error('生成视频短于目标分镜，视频已导入素材库，请调整分镜区间后使用');
        }
        replicate.updateShot(shot.shot_id, {
          source_asset_id: asset.id || asset.asset_id, source_start_seconds: 0,
          source_end_seconds: Math.round(length * 1000) / 1000,
        });
        const record = history.value.find(item => item.jobId === selectedJobId);
        if (record) {
          history.value = history.value.map(item => item.jobId === selectedJobId
            ? { ...item, adoptedAssetId: asset.id || asset.asset_id, updatedAt: Date.now() } : item);
          try { localStorage.setItem(HISTORY_KEY, JSON.stringify(history.value)); } catch {
            app.addToast({ type: 'warning', title: '采纳历史保存失败', message: '分镜已更新，请保持页面打开' });
          }
        }
        const returnView = selectedTarget?.returnView;
        target.value = null;
        replicate.subMode = 'quick';
        app.currentView = returnView || 'replicate';
      }
    } catch (err) {
      app.addToast({ type: 'error', title: '使用生成视频失败', message: (err as Error).message });
    } finally {
      importing.value = false;
    }
  }

  function mediaUrl(path: string) {
    return assets.assets.find((item) => item.path === path)?.media_url || '';
  }

  return { kind, prompt, image, referenceFrameUrl, outputPath, duration, aspect, resolution, capability, updateCapability,
    feeConfirmed, target, draftNote, recoverySupported,
    extractingFrame, useReferenceFrame,
    submitting, refreshing, importing, error, trackingError, trackingMissing, pendingRequest,
    jobId, job, active, busy,
    state, outputs, progress, statusText, canSubmit, prepareShot, submit, refresh, cancel,
    importOutput, mediaUrl, recoverSubmission, clearMissingJob, acknowledgePending,
    history, historyForTarget, historySelection, selectHistory, currentOutputAdopted };
});
