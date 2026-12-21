/**
 * Hypit 向导状态机（P5）。
 *
 * 六步：导入参考片 → 选模板/自动分析 → 放素材 → 填替换内容 → 预览 → 出片。
 * 这里只管状态与提交，不碰样式；每一步的界面是 `HypitStep*.vue`，
 * 它们共享本函数返回的同一个对象（由 `HypitWizard.vue` 创建一次）。
 *
 * 提交契约：`POST /api/v1/tasks`，`type='hypit_replicate'`（契约 §2.1）。
 * 进度：`taskStore.trackTask(task_id)` + `/tasks/{id}/events`，stage 按契约 §2.2 映射中文。
 */
import { computed, ref, watch } from 'vue';
import { apiClient } from '@/services/api-client';
import { useAppStore } from '@/stores/app-state';
import { useAssetStore } from '@/stores/asset-store';
import { useReplicateStore } from '@/stores/replicate-store';
import { useTaskStore } from '@/stores/task-store';
import type {
  HypitAvailability,
  HypitCostEstimateResponse,
  HypitReplicateTaskPayload,
  HypitTemplateId,
  VideoAsset,
} from '@/types/api';
import { describeHypitError, type HypitErrorCopy } from '../hypit-errors';
import { hypitCostText } from './hypit-cost';
import {
  DEFAULT_HYPIT_TEMPLATE_ID,
  HYPIT_WIZARD_STEPS,
  getHypitTemplate,
  hypitStageLabel,
  type HypitReplaceField,
} from './constants';

/** 模板占位键名必须匹配后端正则，否则整单 422。 */
const REPLACE_KEY_RE = /^[A-Za-z0-9_]{1,32}$/;
const REPLACE_MAX_KEYS = 20;

export interface HypitCustomReplaceField {
  key: string;
  value: string;
}

export type HypitWizardApi = ReturnType<typeof useHypitWizard>;

export function useHypitWizard(options: { availability?: () => HypitAvailability | null } = {}) {
  const appStore = useAppStore();
  const assetStore = useAssetStore();
  const replicateStore = useReplicateStore();
  const taskStore = useTaskStore();

  // ---------------- 步骤 ----------------
  const stepIndex = ref(0);
  const step = computed(() => HYPIT_WIZARD_STEPS[stepIndex.value]);
  const stepId = computed(() => step.value.id);
  const isFirstStep = computed(() => stepIndex.value === 0);
  const isResultStep = computed(() => stepId.value === 'result');

  // ---------------- 表单 ----------------
  const referenceAssetId = ref<string | null>(null);
  const templateId = ref<HypitTemplateId>(DEFAULT_HYPIT_TEMPLATE_ID);
  const assetIds = ref<string[]>([]);
  /** 模板字段值，按 `field.key` 存 */
  const replaceValues = ref<Record<string, string>>({});
  /** 用户自己加的自定义替换项 */
  const customReplace = ref<HypitCustomReplaceField[]>([]);
  /** 预览步的「高级：自己的画面方案」，留空表示交给后端生成 */
  const draftText = ref('');
  const validatingDraft = ref(false);
  const draftCheck = ref<{ ok: boolean; message: string } | null>(null);

  // ---------------- 提交与进度 ----------------
  const submitting = ref(false);
  const submitError = ref<HypitErrorCopy | null>(null);
  const taskId = ref<string | null>(null);
  const createdAt = ref('');

  // ---------------- 费用告知（P4） ----------------
  /**
   * 费用预估只用来「告知」，不参与能不能出片的判定：
   * 接口不存在/超时 → `costState='unavailable'`，页面不显示费用行，流程照走。
   */
  const costEstimate = ref<HypitCostEstimateResponse | null>(null);
  const costState = ref<'idle' | 'loading' | 'ready' | 'unavailable'>('idle');
  /** 已经为哪个模板拉过价格，避免来回切步重复请求 */
  const costLoadedKey = ref('');

  const template = computed(() => getHypitTemplate(templateId.value));

  const referenceAsset = computed(() => assetStore.getAssetById(referenceAssetId.value || ''));

  const selectableAssets = computed(() => assetStore.assets || []);

  /** 已勾选的素材对象（按 assetIds 顺序） */
  const pickedAssets = computed(() =>
    assetIds.value
      .map((id) => assetStore.getAssetById(id))
      .filter((a): a is VideoAsset => !!a),
  );

  /** 提交用的 replace：模板字段 + 自定义项，去空、去非法键、截到 20 键 */
  const replacePayload = computed<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    const push = (key: string, value: string | undefined) => {
      const k = String(key || '').trim();
      const v = String(value ?? '').trim();
      if (!k || !v) return;
      if (!REPLACE_KEY_RE.test(k)) return;
      if (Object.keys(out).length >= REPLACE_MAX_KEYS) return;
      out[k] = v.slice(0, 200);
    };
    for (const field of template.value?.fields || []) {
      push(field.key, replaceValues.value[field.key]);
    }
    for (const item of customReplace.value) {
      push(item.key, item.value);
    }
    return out;
  });

  /** 自定义键里写法不合法的（要当场提示，否则整单 422 用户看不懂） */
  const invalidCustomKeys = computed(() =>
    customReplace.value
      .filter((item) => item.key.trim() && !REPLACE_KEY_RE.test(item.key.trim()))
      .map((item) => item.key.trim()),
  );

  /**
   * 必填但还空着的替换项。
   *
   * 后端模板把这些字段声明成 `required: true` 且**没有** `default`（例如口播的
   * TITLE/SUBTITLE、排行榜的 ROW1-3、街访的 QUESTION/ANSWER），留空一定在门禁
   * `bch_hypit_templates` 那步失败。这里提前拦住，别让用户填完一整轮才被告知。
   */
  const missingRequired = computed<HypitReplaceField[]>(() => {
    const fields = template.value?.fields || [];
    return fields.filter((f) => f.required && !String(replaceValues.value[f.key] || '').trim());
  });

  /**
   * 超出模板字符上限的替换项。
   *
   * 后端请求体允许 200 字，但模板自己限制得更窄（口播主标题 40、排行榜榜单标题 24…），
   * 超了会在门禁校验那步被拒。必须在这里拦住，别让用户等到渲染才收到一条看不懂的错误。
   */
  const overlongFields = computed<HypitReplaceField[]>(() => {
    const fields = template.value?.fields || [];
    return fields.filter((f) => {
      const limit = Number(f.maxLength || 0);
      return limit > 0 && String(replaceValues.value[f.key] || '').length > limit;
    });
  });

  /** 预览步：自己贴的画面方案 JSON 能不能解析 */
  const draftParseError = computed<string | null>(() => {
    const text = draftText.value.trim();
    if (!text) return null;
    try {
      const parsed = JSON.parse(text);
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return '画面方案要是一个 JSON 对象（以 { 开头、以 } 结尾），不能是数组或数字';
      }
      return null;
    } catch (err) {
      return `JSON 格式不对：${(err as Error).message}`;
    }
  });

  const draftBundle = computed<Record<string, unknown> | null>(() => {
    if (!draftText.value.trim() || draftParseError.value) return null;
    return JSON.parse(draftText.value) as Record<string, unknown>;
  });

  // ---------------- 费用告知（P4） ----------------
  /** 金额文本，唯一来源是后端 `total`（`¥0.00` / `¥12.50`） */
  const costAmountText = computed(() => hypitCostText(costEstimate.value));

  /**
   * 拉一次费用预估。**失败一律吞掉**：费用预估不能成为出片的前置条件。
   * @param force 忽略缓存（切换模板后金额可能变）
   */
  async function loadCostEstimate(force = false): Promise<void> {
    const key = String(templateId.value);
    if (!force && costState.value !== 'idle' && costLoadedKey.value === key) return;
    costLoadedKey.value = key;
    costState.value = 'loading';
    try {
      const res = await apiClient.getHypitCostEstimate(templateId.value);
      // 字段全容错：后端哪怕只回 total/billable，页面也不崩
      costEstimate.value = {
        currency: res?.currency || 'CNY',
        total: Number(res?.total) || 0,
        billable: res?.billable === true,
        breakdown: Array.isArray(res?.breakdown) ? res.breakdown : [],
        paid_providers: Array.isArray(res?.paid_providers) ? res.paid_providers : [],
        note: res?.note || '',
        template_id: res?.template_id || templateId.value,
      };
      costState.value = 'ready';
    } catch (err) {
      // 老后端 404 / 超时 / 任何异常：只是不显示费用行
      console.warn('[Hypit] 费用预估不可用（不影响出片）:', err);
      costEstimate.value = null;
      costState.value = 'unavailable';
    }
  }

  // ---------------- 按钮可用性与原因 ----------------
  const canAdvance = computed<boolean>(() => {
    switch (stepId.value) {
      case 'reference':
        return true; // 参考片可空（契约 reference_asset_id 允许 null）
      case 'template':
        return !!templateId.value;
      case 'assets':
        return assetIds.value.length >= 1;
      case 'replace':
        return invalidCustomKeys.value.length === 0
          && missingRequired.value.length === 0
          && overlongFields.value.length === 0;
      case 'preview':
        return !draftParseError.value && !submitting.value;
      default:
        return false;
    }
  });

  const advanceHint = computed<string | null>(() => {
    if (canAdvance.value) return null;
    switch (stepId.value) {
      case 'template':
        return '请先选一套模板';
      case 'assets':
        return '至少挑 1 个素材：爆款复刻必须有你自己的素材才出片';
      case 'replace':
        if (invalidCustomKeys.value.length) {
          return `自定义项的名字只能用字母、数字和下划线：${invalidCustomKeys.value.join('、')}`;
        }
        if (missingRequired.value.length) {
          return `还差必填项：${missingRequired.value.map((f) => f.label).join('、')}`;
        }
        return `这些项太长了：${overlongFields.value
          .map((f) => `${f.label}（最多 ${f.maxLength} 字）`).join('、')}`;
      case 'preview':
        return draftParseError.value || '正在提交，稍等';
      default:
        return null;
    }
  });

  // ---------------- 任务进度 ----------------
  const snapshot = computed(() => (taskId.value ? taskStore.taskMap[taskId.value] || null : null));
  const taskState = computed(() => snapshot.value?.state || (taskId.value ? 'queued' : null));
  const progress = computed(() => {
    const p = snapshot.value?.progress;
    return typeof p === 'number' && Number.isFinite(p) ? Math.max(0, Math.min(100, Math.round(p))) : 0;
  });
  const stageText = computed(() => hypitStageLabel(snapshot.value?.stage));
  const isFinished = computed(() => taskState.value === 'succeeded');
  const isFailed = computed(() => taskState.value === 'failed');
  // 取消也是终态：漏掉它，取消后结果页会一直转在「出片中」，用户以为还在跑。
  const isCancelled = computed(() => taskState.value === 'cancelled');
  const outputFiles = computed<string[]>(() => snapshot.value?.result?.output_files || []);

  /** 页面上要显示的失败文案：本地提交错误优先，其次任务终态错误码 */
  const errorCopy = computed<HypitErrorCopy | null>(() => {
    if (submitError.value) return submitError.value;
    const taskError = snapshot.value?.error;
    if (!taskError) return null;
    return (
      describeHypitError(taskError.code) ||
      describeHypitError(taskError.message) || {
        code: taskError.code || 'E_HYPIT_UNKNOWN',
        title: '出片失败了',
        detail: taskError.message || '引擎没有给出具体原因。',
        action: '点「重新出片」再试一次；连续失败就把下面这段细节发给客服。',
        suggestQuickMode: true,
      }
    );
  });

  /** 工程细节：折叠给愿意看的人，不甩到标题上 */
  const errorDetail = computed(() => {
    if (submitError.value) return '';
    const taskError = snapshot.value?.error;
    if (!taskError) return '';
    return [taskError.code, taskError.message, taskError.detail].filter(Boolean).join(' · ');
  });

  // ---------------- 交互 ----------------
  function selectReference(id: string | null) {
    referenceAssetId.value = id || null;
  }

  function selectTemplate(id: HypitTemplateId) {
    templateId.value = id;
  }

  function isAssetPicked(id: string): boolean {
    return assetIds.value.includes(id);
  }

  function toggleAsset(id: string) {
    if (!id) return;
    const idx = assetIds.value.indexOf(id);
    if (idx >= 0) assetIds.value.splice(idx, 1);
    else assetIds.value.push(id);
  }

  function setReplaceValue(key: string, value: string) {
    replaceValues.value = { ...replaceValues.value, [key]: value };
  }

  function addCustomField() {
    if (customReplace.value.length + (template.value?.fields.length || 0) >= REPLACE_MAX_KEYS) {
      appStore.addToast({
        type: 'warning',
        title: `最多 ${REPLACE_MAX_KEYS} 个替换项`,
        message: '再多就超出引擎限制了，精简一下再试',
      });
      return;
    }
    customReplace.value.push({ key: '', value: '' });
  }

  function removeCustomField(index: number) {
    customReplace.value.splice(index, 1);
  }

  function setCustomField(index: number, patch: Partial<HypitCustomReplaceField>) {
    const target = customReplace.value[index];
    if (!target) return;
    Object.assign(target, patch);
  }

  function goTo(index: number) {
    // 只能往回看：向前跳会绕过素材/模板校验
    if (index < 0 || index >= HYPIT_WIZARD_STEPS.length) return;
    if (index === stepIndex.value) return;
    if (index > stepIndex.value && !canAdvance.value) return;
    stepIndex.value = index;
  }

  function back(): void {
    if (stepIndex.value > 0) stepIndex.value -= 1;
  }

  /** 下一步；预览步的「下一步」就是出片。 */
  async function advance(): Promise<void> {
    if (submitting.value || isResultStep.value) return;
    if (!canAdvance.value) {
      if (advanceHint.value) {
        appStore.addToast({ type: 'warning', title: '还差一点', message: advanceHint.value });
      }
      return;
    }
    if (stepId.value === 'preview') {
      await submit();
      return;
    }
    stepIndex.value = Math.min(stepIndex.value + 1, HYPIT_WIZARD_STEPS.length - 1);
  }

  /** 构造 `/tasks` 载荷：字段顺序与契约 §2.1 一致，方便抓包核对。 */
  function buildPayload(): HypitReplicateTaskPayload {
    return {
      schema_version: 1,
      client_request_id: `hypit_${Date.now()}`,
      type: 'hypit_replicate',
      inputs: {
        asset_ids: [...assetIds.value],
        reference_asset_id: referenceAssetId.value || null,
        hypit: {
          template_id: templateId.value,
          replace: replacePayload.value,
          draft_bundle: draftBundle.value,
        },
      },
      options: { ...replicateStore.options },
      output_dir: replicateStore.outputDir || '',
    };
  }

  /** 提交出片。返回 task_id；失败返回 null 并把中文原因放进 errorCopy。 */
  async function submit(): Promise<string | null> {
    if (submitting.value) return taskId.value;

    const availability = options.availability?.() ?? null;
    if (availability && !availability.ok) {
      submitError.value = {
        code: availability.code || 'E_HYPIT_DISABLED',
        title: '爆款复刻现在用不了',
        detail: availability.reason || '本机的爆款复刻环境没准备好。',
        action: '按页面顶部提示修好环境，或点「改用快速模式（不用 Hypit）」先把片子出了。',
        suggestQuickMode: true,
      };
      appStore.addToast({ type: 'error', title: '暂时不能出片', message: availability.reason });
      return null;
    }
    if (assetIds.value.length === 0) {
      appStore.addToast({ type: 'warning', title: '还没有素材', message: '第 3 步至少放 1 个素材再出片' });
      return null;
    }
    if (invalidCustomKeys.value.length > 0) {
      appStore.addToast({
        type: 'error',
        title: '替换项名字不合法',
        message: '只能用字母、数字和下划线，例如 host_name',
      });
      return null;
    }

    submitting.value = true;
    submitError.value = null;
    try {
      // 契约 §3.1：走既有 createTask（同一端点 /tasks，`type='hypit_replicate'`）
      const res = await apiClient.createTask(buildPayload());
      taskId.value = res.task_id;
      createdAt.value = res.created_at || new Date().toISOString();
      stepIndex.value = HYPIT_WIZARD_STEPS.length - 1;
      // 进度走现有任务监视器（同 onEvent/onComplete 提示）
      void taskStore.trackTask(res.task_id);
      appStore.addToast({
        type: 'success',
        title: '已开始出片',
        message: '任务已下发到出片监视器，完成后会在任务中心提示',
      });
      return res.task_id;
    } catch (err) {
      const raw = err as { message?: string; code?: string; detail?: string };
      const codeRaw = [raw?.code, raw?.message, raw?.detail].filter(Boolean).join(' · ');
      submitError.value =
        describeHypitError(raw?.code) ||
        describeHypitError(codeRaw) || {
          code: 'E_HYPIT_SUBMIT',
          title: '任务没提交上去',
          detail: raw?.message || '网络或引擎接口异常，片子还没有开始做。',
          action: '点「重新出片」再试一次；连续失败就把细节发给客服。',
          suggestQuickMode: true,
        };
      appStore.addToast({ type: 'error', title: submitError.value.title, message: submitError.value.action });
      return null;
    } finally {
      submitting.value = false;
    }
  }

  /** 失败后原地重来（回到预览步，参数都还在）。 */
  function retry() {
    submitError.value = null;
    taskId.value = null;
    stepIndex.value = 4; // 预览步
  }

  /** 换一个活干：全部清空回到第一步（素材库不动）。 */
  function reset() {
    stepIndex.value = 0;
    referenceAssetId.value = null;
    templateId.value = DEFAULT_HYPIT_TEMPLATE_ID;
    assetIds.value = [];
    replaceValues.value = {};
    customReplace.value = [];
    draftText.value = '';
    draftCheck.value = null;
    submitError.value = null;
    taskId.value = null;
    createdAt.value = '';
  }

  /** 预览步可选的草稿校验：走既有 `/hypit/drafts/validate`，不提交任务。 */
  async function validateDraft(): Promise<boolean> {
    if (validatingDraft.value) return false;
    if (draftParseError.value) {
      draftCheck.value = { ok: false, message: draftParseError.value };
      return false;
    }
    if (!draftText.value.trim()) {
      draftCheck.value = { ok: false, message: '还没有填画面方案，留空就是让引擎自己生成' };
      return false;
    }
    validatingDraft.value = true;
    try {
      const res = await apiClient.validateHypitDraft({
        draft_id: `hypit_draft_${Date.now()}`,
        bundle: draftBundle.value || {},
      });
      const ok = Boolean(res.compile_verified || res.ok);
      draftCheck.value = {
        ok,
        message: ok
          ? '画面方案检查通过，可以出片'
          : res.error || '画面方案没通过检查，改一下或清空让引擎自己生成',
      };
      return ok;
    } catch (err) {
      draftCheck.value = { ok: false, message: (err as Error).message || '检查请求失败' };
      return false;
    } finally {
      validatingDraft.value = false;
    }
  }

  // 任务失败时把错误码翻成中文，页面上不用再判一次
  watch(
    () => (taskId.value ? taskStore.taskMap[taskId.value]?.state : null),
    (state) => {
      if (state === 'failed' && snapshot.value?.error) {
        // errorCopy 是 computed，这里只需要触发一次 toast，避免用户漏看
        appStore.addToast({
          type: 'error',
          title: '出片失败',
          message: errorCopy.value?.title || '引擎报错了，详情看页面说明',
        });
      }
    },
  );

  return {
    // 步骤
    stepIndex,
    step,
    stepId,
    steps: HYPIT_WIZARD_STEPS,
    isFirstStep,
    isResultStep,
    canAdvance,
    missingRequired,
    overlongFields,
    advanceHint,
    goTo,
    back,
    advance,
    // 表单
    referenceAssetId,
    referenceAsset,
    templateId,
    template,
    assetIds,
    pickedAssets,
    selectableAssets,
    replaceValues,
    replacePayload,
    customReplace,
    invalidCustomKeys,
    draftText,
    draftParseError,
    draftBundle,
    draftCheck,
    validatingDraft,
    // 动作
    selectReference,
    selectTemplate,
    isAssetPicked,
    toggleAsset,
    setReplaceValue,
    addCustomField,
    removeCustomField,
    setCustomField,
    validateDraft,
    // 费用告知（P4）
    costEstimate,
    costState,
    costAmountText,
    loadCostEstimate,
    // 提交与进度
    submitting,
    submitError,
    errorCopy,
    errorDetail,
    taskId,
    createdAt,
    snapshot,
    taskState,
    progress,
    stageText,
    isFinished,
    isFailed,
    isCancelled,
    outputFiles,
    submit,
    retry,
    reset,
    buildPayload,
  };
}
