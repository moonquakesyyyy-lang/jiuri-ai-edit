import { defineStore } from 'pinia';
import { ref, computed } from 'vue';
import type { TaskOptions, CreateTaskPayload } from '../types/task';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { useAppStore } from './app-state';
import { useTaskStore } from './task-store';
import { createDefaultOutputDirLoader } from './default-output-dir';

export interface FormValidationErrors {
  assets?: string;
  target_duration?: string;
  output_count?: string;
  output_dir?: string;
  dimensions?: string;
  fps?: string;
}

export const useRemixStore = defineStore('remix', () => {
  // 1. 混剪素材 ID 列表 (顺序具业务意义)
  const orderedAssetIds = ref<string[]>([]);

  // 2. 策略配置表单
  const options = ref<TaskOptions>({
    golden_three_seconds: true,
    shuffle_shots: true,
    micro_zoom: false,
    width: 1080,
    height: 1920,
    fps: 30,
    target_duration_seconds: 30,
    output_count: 1,
  });

  // 3. 输出目录：初始为空，首次使用时由 loadDefaultOutputDir() 从设置页「输出目录」填入
  const outputDir = ref('');
  const loadDefaultOutputDir = createDefaultOutputDirLoader(outputDir);

  // 4. 提交状态与校验错误
  const isSubmitting = ref(false);
  const validationErrors = ref<FormValidationErrors>({});

  const appStore = useAppStore();

  // 能力可用性判断
  const isCapabilityAvailable = computed(() => {
    if (!appStore.health) return true; // 未获取前不盲目禁用
    return appStore.health.capabilities?.mix?.available ?? true;
  });

  const capabilityUnavailableReason = computed(() => {
    if (!appStore.health) return null;
    return appStore.health.capabilities?.mix?.reason || null;
  });

  // 添加素材到混剪列表（严格防呆过滤空与非法 ID）
  function addAsset(id: string) {
    if (!id || typeof id !== 'string' || !id.trim() || id === 'null' || id === 'undefined') {
      console.warn('[RemixStore] 拒绝添加无效素材 ID:', id);
      return;
    }
    const cleanId = id.trim();
    if (!orderedAssetIds.value.includes(cleanId)) {
      orderedAssetIds.value.push(cleanId);
    }
  }

  function addAssets(ids: string[]) {
    for (const id of ids) {
      addAsset(id);
    }
  }

  function removeAsset(id: string) {
    orderedAssetIds.value = orderedAssetIds.value.filter((i) => i !== id);
  }

  function moveAsset(fromIndex: number, toIndex: number) {
    if (fromIndex < 0 || fromIndex >= orderedAssetIds.value.length) return;
    if (toIndex < 0 || toIndex >= orderedAssetIds.value.length) return;
    const item = orderedAssetIds.value.splice(fromIndex, 1)[0];
    orderedAssetIds.value.splice(toIndex, 0, item);
  }

  function clearAssets() {
    orderedAssetIds.value = [];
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

  // 表单校验（严格契约对齐：输出数量 1~20，时长 1~900s，分辨率 256~3840 且为偶数，FPS 1~60）
  function validateForm(): boolean {
    const errors: FormValidationErrors = {};

    const validAssetIds = orderedAssetIds.value.filter(
      (id): id is string => Boolean(id && typeof id === 'string' && id.trim().length > 0 && id !== 'null' && id !== 'undefined')
    );

    if (validAssetIds.length === 0) {
      errors.assets = '请至少选择 1 个有效素材作为混剪源片段';
    } else if (validAssetIds.length !== orderedAssetIds.value.length) {
      errors.assets = '混剪素材序列包含无效的素材 ID，请清理后重新添加';
    }

    const duration = options.value.target_duration_seconds;
    if (typeof duration !== 'number' || isNaN(duration) || duration < 1.0) {
      errors.target_duration = '目标时长需在 1～900 秒之间';
    } else if (duration > 900.0) {
      errors.target_duration = '目标时长不得超过 900 秒';
    }

    const count = options.value.output_count;
    if (typeof count !== 'number' || isNaN(count) || count < 1) {
      errors.output_count = '出片数量需在 1～20 条之间';
    } else if (count > 20) {
      errors.output_count = '单次出片上限为 20 条';
    } else if (!Number.isInteger(count)) {
      errors.output_count = '出片数量必须为整数';
    }

    if (!outputDir.value || outputDir.value.trim().length === 0) {
      errors.output_dir = '请指定有效的本地输出保存目录';
    }

    const w = options.value.width;
    const h = options.value.height;
    if (typeof w !== 'number' || typeof h !== 'number' || isNaN(w) || isNaN(h) || w < 256 || w > 3840 || h < 256 || h > 3840) {
      errors.dimensions = '分辨率宽高必须在 256～3840 像素之间';
    } else if (!Number.isInteger(w) || !Number.isInteger(h)) {
      errors.dimensions = '分辨率宽高必须为整数';
    } else if (w % 2 !== 0 || h % 2 !== 0) {
      errors.dimensions = `分辨率宽高必须为偶数（当前 ${w}×${h}，H.264 编码要求）`;
    }

    const fps = options.value.fps;
    if (typeof fps !== 'number' || isNaN(fps) || fps < 1 || fps > 60 || !Number.isInteger(fps)) {
      errors.fps = '输出帧率必须在 1～60 FPS 之间';
    }

    validationErrors.value = errors;
    return Object.keys(errors).length === 0;
  }

  // 提交混剪任务
  async function submitTask(): Promise<string | null> {
    if (!validateForm()) {
      appStore.addToast({
        type: 'error',
        title: '参数校验未通过',
        message: '请检查并修正表单中的红色错误标记项',
      });
      return null;
    }

    if (!isCapabilityAvailable.value) {
      appStore.addToast({
        type: 'error',
        title: '混剪引擎当前不可用',
        message: capabilityUnavailableReason.value || '底层环境缺失支持',
      });
      return null;
    }

    if (isSubmitting.value) {
      return null;
    }

    isSubmitting.value = true;
    const taskStore = useTaskStore();

    try {
      // 客户端生成唯一 UUID，保证幂等提交
      const clientRequestId = `req_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;

      // 严格提取非空合法的素材 ID 列表
      const cleanAssetIds = orderedAssetIds.value
        .map((id) => (typeof id === 'string' ? id.trim() : ''))
        .filter((id): id is string => Boolean(id && id !== 'null' && id !== 'undefined'));

      if (cleanAssetIds.length === 0) {
        throw new Error('未选择任何有效素材，无法提交混剪任务');
      }

      const payload: CreateTaskPayload = {
        schema_version: 1,
        client_request_id: clientRequestId,
        type: 'mix',
        inputs: {
          asset_ids: cleanAssetIds,
          reference_asset_id: null,
          shot_mapping: [],
        },
        options: { ...options.value },
        output_dir: outputDir.value,
      };

      payload.seed = `mix_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;

      const res = await apiClient.createTask(payload);

      appStore.addToast({
        type: 'success',
        title: '混剪任务提交成功',
        message: `任务已进入处理队列 (ID: ${res.task_id})`,
      });

      // 自动订阅新任务并跳转到任务监视器
      await taskStore.trackTask(res.task_id);
      appStore.currentView = 'tasks';

      return res.task_id;
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '创建任务失败',
        message: (err as Error).message || '接口调用失败',
      });
      return null;
    } finally {
      isSubmitting.value = false;
    }
  }

  return {
    orderedAssetIds,
    options,
    outputDir,
    isSubmitting,
    validationErrors,
    isCapabilityAvailable,
    capabilityUnavailableReason,
    addAsset,
    addAssets,
    removeAsset,
    moveAsset,
    clearAssets,
    pickOutputDir,
    loadDefaultOutputDir,
    validateForm,
    submitTask,
  };
});
