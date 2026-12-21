import { defineStore } from 'pinia';
import { ref, computed, watch } from 'vue';
import type { ShotMappingItem, CreateTaskPayload, TaskOptions } from '../types/task';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { useAppStore } from './app-state';
import { useAssetStore } from './asset-store';
import { useTaskStore } from './task-store';
import { createDefaultOutputDirLoader } from './default-output-dir';
import { readReplicateDraft, REPLICATE_DRAFT_KEY } from './replicate-draft';

export interface ShotValidationError {
  shot_id: string;
  field: 'source_asset' | 'reference_range' | 'source_range';
  message: string;
}

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

export const useReplicateStore = defineStore('replicate', () => {
  const savedDraft = readReplicateDraft();
  const subMode = ref<'hypit' | 'quick'>(savedDraft?.subMode || 'hypit');
  // 1. 参考视频素材 ID
  const referenceAssetId = ref<string | null>(savedDraft?.referenceAssetId || null);

  // 2. 播放状态管理（独立于任务渲染进度）
  const referenceCurrentTime = ref<number>(0);
  const sourceCurrentTime = ref<number>(0);
  const activeShotId = ref<string | null>(null);

  // 3. 分镜列表与素材映射
  const shots = ref<ShotMappingItem[]>(savedDraft?.shots || [
    {
      shot_id: 'shot_001',
      reference_start_seconds: 0,
      reference_end_seconds: 3,
      source_asset_id: '',
      source_start_seconds: 0,
      source_end_seconds: 3,
    },
    {
      shot_id: 'shot_002',
      reference_start_seconds: 3,
      reference_end_seconds: 7.5,
      source_asset_id: '',
      source_start_seconds: 0,
      source_end_seconds: 4.5,
    },
  ]);

  // 4. 输出参数与路径
  const options = ref<TaskOptions>(savedDraft?.options || {
    golden_three_seconds: false,
    shuffle_shots: false,
    micro_zoom: false,
    width: 1080,
    height: 1920,
    fps: 30,
    target_duration_seconds: 15,
    output_count: 1,
  });

  // 输出目录：初始为空，首次使用时由 loadDefaultOutputDir() 从设置页「输出目录」填入
  const outputDir = ref(savedDraft?.outputDir || '');
  const loadDefaultOutputDir = createDefaultOutputDirLoader(outputDir);
  const isSubmitting = ref(false);
  const shotValidationErrors = ref<ShotValidationError[]>([]);
  const shotSources = ref<Record<string, string>>(savedDraft?.shotSources || {});
  const splitBackup = ref<{ shots: ShotMappingItem[]; errors: ShotValidationError[]; note: string | null } | null>(null);
  const canUndoSplit = computed(() => splitBackup.value !== null);

  const appStore = useAppStore();
  const assetStore = useAssetStore();
  const restoringAssets = ref(false);
  const restoreError = ref('');
  let storageWarningShown = false;

  watch([referenceAssetId, shots, options, outputDir, subMode, shotSources], () => {
    try {
      if (referenceAssetId.value) {
        localStorage.setItem(REPLICATE_DRAFT_KEY, JSON.stringify({
          version: 1, referenceAssetId: referenceAssetId.value, shots: shots.value,
          options: options.value, outputDir: outputDir.value, subMode: subMode.value,
          shotSources: shotSources.value,
        }));
      } else {
        localStorage.removeItem(REPLICATE_DRAFT_KEY);
      }
    } catch {
      if (!storageWarningShown) {
        storageWarningShown = true;
        appStore.addToast({ type: 'warning', title: '复刻草稿保存失败',
          message: '浏览器存储不可用，请保持页面打开直到完成出片' });
      }
    }
  }, { deep: true, flush: 'sync' });

  async function restoreDraftAssets() {
    if (restoringAssets.value) return;
    const ids = [...new Set([referenceAssetId.value, ...shots.value.map(shot => shot.source_asset_id)])]
      .filter((id): id is string => Boolean(id) && !assetStore.getAssetById(id!));
    if (!ids.length) { restoreError.value = ''; return; }
    restoringAssets.value = true;
    restoreError.value = '';
    let failed = 0;
    try {
      for (let index = 0; index < ids.length; index += 4) {
        const results = await Promise.allSettled(ids.slice(index, index + 4).map(id => apiClient.getAsset(id)));
        for (const result of results) {
          if (result.status === 'rejected') { failed += 1; continue; }
          const asset = result.value;
          if (!assetStore.getAssetById(asset.id || asset.asset_id)) assetStore.assets.push(asset);
        }
      }
      if (failed) restoreError.value = `${failed} 个草稿素材读取失败；请重试或在分镜表重新选素材`;
    } finally {
      restoringAssets.value = false;
    }
  }

  const referenceAsset = computed(() => {
    if (!referenceAssetId.value) return null;
    return assetStore.getAssetById(referenceAssetId.value) || null;
  });

  function candidateScore(shot: ShotMappingItem, assetId: string): number {
    const asset = assetStore.getAssetById(assetId);
    if (!asset) return Number.NEGATIVE_INFINITY;
    const shotDuration = shot.reference_end_seconds - shot.reference_start_seconds;
    const duration = Number(asset.duration_seconds || asset.duration || 0);
    const durationScore = duration >= shotDuration
      ? 1
      : Math.max(0, duration / Math.max(shotDuration, 0.1));
    const ref = referenceAsset.value;
    const targetAspect = ref?.width && ref?.height ? ref.width / ref.height : 0;
    const aspect = asset.width && asset.height ? asset.width / asset.height : 0;
    const aspectScore = targetAspect && aspect
      ? Math.max(0, 1 - Math.abs(Math.log(aspect / targetAspect)))
      : 0.5;
    const resolutionScore = Math.min(1, (asset.width * asset.height) /
      Math.max(1, (ref?.width || asset.width) * (ref?.height || asset.height)));
    return durationScore * 0.5 + aspectScore * 0.35 + resolutionScore * 0.15;
  }

  function candidateAssetsForShot(shot: ShotMappingItem) {
    return [...assetStore.assets]
      .filter((asset) => asset.id !== referenceAssetId.value && asset.asset_id !== referenceAssetId.value)
      .sort((a, b) => candidateScore(shot, b.id || b.asset_id) - candidateScore(shot, a.id || a.asset_id));
  }

  function recommendSourcesForUnmappedShots(): number {
    if (isDetectingShots.value) return 0;
    let assigned = 0;
    const uses = new Map<string, number>();
    for (const shot of shots.value) {
      if (shot.source_asset_id) continue;
      const candidate = candidateAssetsForShot(shot).find((asset) => {
        const id = asset.id || asset.asset_id;
        const duration = Number(asset.duration_seconds || asset.duration || 0);
        const length = shot.reference_end_seconds - shot.reference_start_seconds;
        return duration + 0.05 >= length && (uses.get(id) || 0) === 0;
      });
      if (!candidate) continue;
      const assetId = candidate.id || candidate.asset_id;
      const duration = Number(candidate.duration_seconds || candidate.duration || 0);
      const length = shot.reference_end_seconds - shot.reference_start_seconds;
      if (duration + 0.05 < length) continue;
      shot.source_asset_id = assetId;
      shot.source_start_seconds = 0;
      shot.source_end_seconds = round2(length);
      uses.set(assetId, (uses.get(assetId) || 0) + 1);
      assigned += 1;
    }
    shotValidationErrors.value = [];
    return assigned;
  }

  const isCapabilityAvailable = computed(() => {
    if (!appStore.health) return true;
    return appStore.health.capabilities?.replicate?.available ?? true;
  });

  const capabilityUnavailableReason = computed(() => {
    if (!appStore.health) return null;
    return appStore.health.capabilities?.replicate?.reason || null;
  });

  // 自动拆分镜头状态
  const isDetectingShots = ref(false);
  /** 最近一次拆分结果的说明，给界面显示；null 表示还没拆过 */
  const shotDetectNote = ref<string | null>(null);
  /** 拆分进行中又换了参考视频或又点了重拆：结束后再拆一次 */
  const detectAgain = ref(false);

  // 切换参考视频：换片后自动拆分镜头（用户已经给分镜选过素材时不覆盖）
  function setReferenceAsset(assetId: string) {
    referenceAssetId.value = assetId;
    const asset = assetStore.getAssetById(assetId);
    if (asset) {
      options.value.width = asset.width;
      options.value.height = asset.height;
      options.value.fps = asset.fps;
      options.value.target_duration_seconds = Math.round(asset.duration_seconds);
    }
    if (assetId && !shots.value.some((s) => s.source_asset_id)) {
      void autoSplitShots();
    }
  }

  function assetDuration(assetId: string): number {
    const a = assetStore.getAssetById(assetId) as any;
    return Number(a?.duration_seconds || a?.duration || 0);
  }

  /** 源片段比参考镜头短时，成片会整体变短、节奏对不上：返回提示文案，否则 null。 */
  function shortSourceMessage(shot: ShotMappingItem): string | null {
    const refLen = shot.reference_end_seconds - shot.reference_start_seconds;
    const srcLen = shot.source_end_seconds - shot.source_start_seconds;
    if (refLen <= 0 || srcLen <= 0 || srcLen >= refLen - 0.05) return null;
    return `源片段只有 ${srcLen.toFixed(1)}s，比参考镜头短 ${(refLen - srcLen).toFixed(1)}s，成片会变短。请换一个更长的素材`;
  }

  /**
   * 给每个分镜按顺序取同一素材的一段，长度和参考镜头相同；素材剩余不够时从头再取。
   * 素材比某个镜头还短时整条用上，并直接标出这个镜头，不悄悄缩短成片。
   */
  function applySourceToAll(assetId: string) {
    if (!assetId || isDetectingShots.value) return;
    const srcDur = assetDuration(assetId);
    const errs: ShotValidationError[] = [];
    let cursor = 0;
    for (const shot of shots.value) {
      const len = Math.max(0.1, shot.reference_end_seconds - shot.reference_start_seconds);
      shot.source_asset_id = assetId;
      if (srcDur > 0 && len > srcDur) {
        shot.source_start_seconds = 0;
        shot.source_end_seconds = round2(srcDur);
        // 和 validateShots 用同一个阈值：差不到 0.05s 的不算短
        const msg = shortSourceMessage(shot);
        if (msg) errs.push({ shot_id: shot.shot_id, field: 'source_range', message: msg });
        continue;
      }
      if (srcDur > 0 && cursor + len > srcDur + 0.005) cursor = 0;
      shot.source_start_seconds = round2(cursor);
      shot.source_end_seconds = round2(cursor + len);
      cursor += len;
    }
    shotValidationErrors.value = errs;
    if (errs.length) {
      appStore.addToast({
        type: 'warning',
        title: `有 ${errs.length} 个镜头比这条素材还长`,
        message: '这些镜头已标红。换一个更长的素材，或单独给它们选别的素材',
      });
    }
  }

  /** 按参考视频切点自动拆镜；重拆前保留可撤销快照。 */
  async function autoSplitShots(): Promise<boolean> {
    const refId = referenceAssetId.value;
    if (!refId) return false;
    if (isDetectingShots.value) {
      // 正在拆别的参考视频：记下来，当前这次结束后接着拆
      detectAgain.value = true;
      return false;
    }
    isDetectingShots.value = true;
    let applied = false;
    try {
      const res = await apiClient.detectShots(refId);
      if (referenceAssetId.value !== refId) return false; // 等待期间换了参考视频，finally 里重拆
      // 拆完再看：之前所有分镜都用同一个素材时沿用它
      const used = Array.from(new Set(shots.value.map((s) => s.source_asset_id).filter(Boolean)));
      if (!res.shots.length) {
        shotDetectNote.value = '没能拆出镜头，请手动添加分镜';
        return false;
      }
      splitBackup.value = {
        shots: JSON.parse(JSON.stringify(shots.value)),
        errors: JSON.parse(JSON.stringify(shotValidationErrors.value)),
        note: shotDetectNote.value,
      };
      shots.value = res.shots.map((r, i) => ({
        shot_id: `shot_${String(i + 1).padStart(3, '0')}`,
        reference_start_seconds: r.start,
        reference_end_seconds: r.end,
        source_asset_id: '',
        source_start_seconds: 0,
        source_end_seconds: round2(r.end - r.start),
      }));
      shotSources.value = Object.fromEntries(res.shots.map((shot, i) => [
        `shot_${String(i + 1).padStart(3, '0')}`,
        shot.source || (res.method === 'scene' ? 'detected' : 'fixed_interval'),
      ]));
      shotValidationErrors.value = [];
      shotDetectNote.value = res.method === 'scene'
        ? `识别到 ${res.cut_count} 个切点；${res.shots.filter((s) => s.source === 'duration_split').length} 段按时长拆分。共 ${res.shots.length} 个镜头，覆盖 ${res.duration.toFixed(1)}s`
        : `${res.note || '已按固定间隔切分'}，共 ${res.shots.length} 个镜头`;
      applied = true;
      isDetectingShots.value = false;
      if (used.length === 1) applySourceToAll(used[0]);
      return true;
    } catch (err) {
      shotDetectNote.value = null;
      appStore.addToast({
        type: 'warning',
        title: '自动拆分镜头失败',
        message: `${(err as Error).message || '请稍后重试'}。可以手动添加分镜，或点「自动拆分镜头」再试一次`,
      });
      return false;
    } finally {
      isDetectingShots.value = false;
      const again = detectAgain.value || referenceAssetId.value !== refId;
      detectAgain.value = false;
      if (again && referenceAssetId.value && !(applied && referenceAssetId.value === refId)) {
        void autoSplitShots();
      }
    }
  }

  function undoAutoSplit(): boolean {
    if (!splitBackup.value || isDetectingShots.value) return false;
    shots.value = JSON.parse(JSON.stringify(splitBackup.value.shots));
    shotValidationErrors.value = JSON.parse(JSON.stringify(splitBackup.value.errors));
    shotDetectNote.value = splitBackup.value.note;
    shotSources.value = {};
    splitBackup.value = null;
    return true;
  }

  // 分镜管理
  function addShot() {
    if (isDetectingShots.value) return;
    const lastShot = shots.value[shots.value.length - 1];
    const newStart = lastShot ? lastShot.reference_end_seconds : 0;
    const newEnd = newStart + 3;
    const nextNum = shots.value.reduce((max, shot) => {
      const match = /^shot_(\d+)$/.exec(shot.shot_id);
      return Math.max(max, match ? Number(match[1]) : 0);
    }, 0) + 1;
    const shotId = `shot_${String(nextNum).padStart(3, '0')}`;

    shots.value.push({
      shot_id: shotId,
      reference_start_seconds: newStart,
      reference_end_seconds: newEnd,
      source_asset_id: '',
      source_start_seconds: 0,
      source_end_seconds: 3,
    });
  }

  function removeShot(shotId: string) {
    if (isDetectingShots.value) return;
    shots.value = shots.value.filter((s) => s.shot_id !== shotId);
  }

  function updateShot(shotId: string, updates: Partial<ShotMappingItem>) {
    const shot = shots.value.find((s) => s.shot_id === shotId);
    if (shot) {
      Object.assign(shot, updates);
    }
  }

  // 浏览并选择输出目录
  async function pickOutputDir() {
    try {
      const dir = await desktopBridge.pickDirectory();
      if (dir) {
        outputDir.value = dir;
      }
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '选择目录失败',
        message: (err as Error).message,
      });
    }
  }

  // 严格分镜有效性校验
  function validateShots(): boolean {
    const errors: ShotValidationError[] = [];

    if (!referenceAssetId.value) {
      appStore.addToast({
        type: 'error',
        title: '缺少参考视频',
        message: '逐镜复刻必须先选择一个对标参考视频',
      });
      return false;
    }

    if (shots.value.length === 0) {
      appStore.addToast({
        type: 'error',
        title: '分镜列表为空',
        message: '请至少添加一个分镜切片并完成映射',
      });
      return false;
    }

    for (const shot of shots.value) {
      // 1. 是否映射了源素材
      if (!shot.source_asset_id) {
        errors.push({
          shot_id: shot.shot_id,
          field: 'source_asset',
          message: '未选择映射源素材',
        });
      }

      // 2. 参考区间校验
      if (shot.reference_start_seconds < 0 || shot.reference_end_seconds <= shot.reference_start_seconds) {
        errors.push({
          shot_id: shot.shot_id,
          field: 'reference_range',
          message: '参考片段起止时间非法 (结束须大于开始)',
        });
      }

      // 3. 源素材区间校验
      if (shot.source_start_seconds < 0 || shot.source_end_seconds <= shot.source_start_seconds) {
        errors.push({
          shot_id: shot.shot_id,
          field: 'source_range',
          message: '源素材起止时间非法 (结束须大于开始)',
        });
      }

      // 3b. 源片段比参考镜头短：后端按源片段时长出片，成片会悄悄变短
      const shortMsg = shortSourceMessage(shot);
      if (shortMsg) {
        errors.push({ shot_id: shot.shot_id, field: 'source_range', message: shortMsg });
      }

      // 4. 超出源素材实际时长校验
      if (shot.source_asset_id) {
        const srcAsset = assetStore.getAssetById(shot.source_asset_id);
        if (srcAsset && shot.source_end_seconds > srcAsset.duration_seconds + 0.5) {
          errors.push({
            shot_id: shot.shot_id,
            field: 'source_range',
            message: `超出素材时长 (${srcAsset.duration_seconds.toFixed(1)}s)`,
          });
        }
      }
    }

    shotValidationErrors.value = errors;
    return errors.length === 0;
  }

  // 提交复刻任务
  async function submitTask(returnView?: 'agent-chat'): Promise<string | null> {
    if (isDetectingShots.value) {
      // 拆分还没回来时提交，会按马上要被替换的旧分镜出片
      appStore.addToast({ type: 'info', title: '正在拆分镜头', message: '拆完再提交' });
      return null;
    }
    if (!validateShots()) {
      appStore.addToast({
        type: 'error',
        title: '分镜映射校验未通过',
        message: '存在未分配源素材或起止时间不合法的分镜条目',
      });
      return null;
    }

    if (!isCapabilityAvailable.value) {
      appStore.addToast({
        type: 'error',
        title: '逐镜复刻引擎当前不可用',
        message: capabilityUnavailableReason.value || '底层环境缺失支持',
      });
      return null;
    }

    if (isSubmitting.value) return null;
    isSubmitting.value = true;
    const taskStore = useTaskStore();

    try {
      const clientRequestId = `req_rep_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;

      // 收集所有使用到的源素材 ID
      const usedAssetIds = Array.from(new Set(shots.value.map((s) => s.source_asset_id).filter(Boolean)));

      const payload: CreateTaskPayload = {
        schema_version: 1,
        client_request_id: clientRequestId,
        type: 'replicate',
        inputs: {
          asset_ids: usedAssetIds,
          reference_asset_id: referenceAssetId.value,
          shot_mapping: [...shots.value],
        },
        options: { ...options.value },
        output_dir: outputDir.value,
      };

      const res = await apiClient.createTask(payload);

      appStore.addToast({
        type: 'success',
        title: '逐镜复刻任务提交成功',
        message: `任务已创建并开始智能对齐 (ID: ${res.task_id})`,
      });

      await taskStore.trackTask(res.task_id);
      appStore.currentView = returnView || 'tasks';

      return res.task_id;
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '提交复刻任务失败',
        message: (err as Error).message || '接口调用异常',
      });
      return null;
    } finally {
      isSubmitting.value = false;
    }
  }

  return {
    subMode,
    referenceAssetId,
    referenceCurrentTime,
    sourceCurrentTime,
    activeShotId,
    shots,
    options,
    outputDir,
    isSubmitting,
    shotValidationErrors,
    referenceAsset,
    isCapabilityAvailable,
    capabilityUnavailableReason,
    setReferenceAsset,
    isDetectingShots,
    shotDetectNote,
    shotSources,
    canUndoSplit,
    candidateAssetsForShot,
    recommendSourcesForUnmappedShots,
    autoSplitShots,
    undoAutoSplit,
    applySourceToAll,
    addShot,
    removeShot,
    updateShot,
    pickOutputDir,
    loadDefaultOutputDir,
    validateShots,
    submitTask,
    restoringAssets,
    restoreError,
    restoreDraftAssets,
  };
});
