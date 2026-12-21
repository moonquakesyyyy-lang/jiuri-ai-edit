<script setup lang="ts">
/**
 * Agent 工作台：规划审阅 + 执行任务 + 运行时状态。
 *
 * 规划与任务都来自原引擎的 Agent 子系统，v2 只做编排与呈现，
 * 不复制其状态机，避免两套真相。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useVisiblePoll } from '@/composables/useVisiblePoll';
import {
  AlertCircle,
  FileText,
  ListChecks,
  Check,
  ChevronDown,
  Loader2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Settings2,
  ShieldCheck,
  Square,
  X,
  XCircle,
} from 'lucide-vue-next';
import {
  legacyApi,
  deriveModelState,
  describeProbeResult,
  mergeModelSuggestions,
  profileSignature,
  sameEndpoint,
  verdictText,
  type LocalProbeState,
  type ModelStateView,
  type ModelSuggestion,
  type ProbeView,
} from '@/services/legacy-api';
// 需求对话框：`AgentPlanView` 里那套「输入创意 → 生成规划」原本挂在侧边栏可达不到的视图上，
// Agent 工作台只剩「规划审阅 / 执行任务」两个只读页签，用户没法发起一次创作。
// 这里把同一个组件挂进来（它自己读 agentStore，无 props），三板块才闭环。
import AgentPromptInput from '@/components/agent/AgentPromptInput.vue';
// P2-5：工作台和对话是两套状态，这里只读显示对话页当前进度，不合并、不互写。
import AgentChatSummary from '@/components/agent/AgentChatSummary.vue';
import { useAppStore } from '@/stores/app-state';
import { useAgentStore } from '@/stores/agent-store';
import type {
  ModelPreset,
  ModelProbeRequest,
  ModelProfile,
  ModelsListResponse,
  ModelTestResponse,
} from '@/types/api';

const appStore = useAppStore();
const agentStore = useAgentStore();

type Tab = 'plans' | 'tasks';

const tab = ref<Tab>('plans');
const loading = ref(false);
const error = ref<string | null>(null);
const acting = ref(false);

const plans = ref<Array<Record<string, unknown>>>([]);
const selectedPlanId = ref('');
const planDraft = ref('');
const planDirty = ref(false);

const tasks = ref<Array<Record<string, unknown>>>([]);
const selectedTaskId = ref('');

const runtime = ref<Record<string, unknown>>({});

// ---------------- 大模型选择与自定义配置 ----------------
// 模型档案的真相在原引擎的 /api/settings/ai（整表覆盖），这里只做「选择一个」和
// 「新增/修改一条」，写回由后端 /api/v1/models/save 统一算清楚。
const CUSTOM_OPTION = '__custom__';

const models = ref<ModelProfile[]>([]);
const presets = ref<ModelPreset[]>([]);
const selectedModel = ref('');
/** 用户上一次「真实」选中项：`__custom__` 只是入口，不是选择，取消后要回到它。 */
const lastRealModel = ref('');
/** 切换请求在飞行中：期间忽略重复的 change，避免连写档案。 */
const switchingModel = ref(false);
const modelsLoading = ref(false);
const modelsError = ref<string | null>(null);
const modelsAttached = ref(true);
/** 角色 → 档案名（原引擎 `/api/settings/ai` 的 roles） */
const roles = ref<Record<string, string>>({});
const roleLabels = ref<Record<string, string>>({});
/** 本次切换实际影响了哪些角色 */
const roleImpact = ref('');

/**
 * 本地一次性探测状态：key = 档案名。
 * 只对「用已存密钥测得、且表单值与档案一致」的探测生效；
 * 保存 / 改地址 / 改模型 / 改密钥都会把它打回未测试。
 */
const localProbes = reactive<Record<string, LocalProbeState>>({});

const dialogOpen = ref(false);
const dialogSaving = ref(false);
const dialogTesting = ref(false);
const dialogMessage = ref('');
const dialogError = ref<string | null>(null);
const isNewModel = ref(true);
/** 打开对话框时的角色快照，用于保存后算出「实际影响了谁」 */
let dialogRoleBaseline: Record<string, string> = {};
/** 打开弹窗时的表单快照，用来判断用户是否已经填了东西（防误点遮罩丢内容）。 */
let dialogBaseline = '';

/** 最近一次探测的结构化诊断 */
const probe = ref<ProbeView | null>(null);
/** 探测用的是未保存的地址/模型/临时密钥：结论不写进档案状态 */
const probeUsesDraft = ref(false);
/** 探测命中的规范地址与表单不同 → 让用户显式确认，绝不自动保存 */
const pendingResolvedBaseUrl = ref('');

/** 档案列表搜索（T4） */
const modelQuery = ref('');
/** 服务商返回的模型 ID 候选（/ai/models；部分服务未实现） */
const providerModels = ref<string[]>([]);
const providerModelsLoading = ref(false);
const providerModelsError = ref<string | null>(null);

const form = reactive({
  name: '',
  provider: 'deepseek',
  base_url: '',
  model: '',
  api_path: '/chat/completions',
  api_key: '',
});

const activeProfile = computed(
  () => models.value.find((p) => p.name === selectedModel.value) ?? null
);

/** 四态徽标：未测试 / 已配置（未验证）/ 已测试 / 测试失败 */
const activeState = computed<ModelStateView | null>(() => {
  const profile = activeProfile.value;
  if (!profile) return null;
  return deriveModelState(profile, localProbes[profile.name]);
});

/** 搜索不减掉当前选中项，否则 select 会显示空白。 */
const filteredModels = computed(() => {
  const query = modelQuery.value.trim().toLowerCase();
  if (!query) return models.value;
  const matched = models.value.filter((profile) =>
    `${profile.name} ${profile.model} ${profile.provider}`.toLowerCase().includes(query)
  );
  const active = activeProfile.value;
  if (active && !matched.some((p) => p.name === active.name)) return [active, ...matched];
  return matched;
});

const modelSuggestions = computed<ModelSuggestion[]>(() =>
  mergeModelSuggestions({
    provider: providerModels.value,
    profiles: models.value,
    presets: presets.value,
  })
);

/** 候选按来源分组，给下拉的 optgroup 用。 */
const suggestionGroups = computed(() => {
  const groups: Array<{ source: string; label: string; items: ModelSuggestion[] }> = [];
  for (const item of modelSuggestions.value) {
    let group = groups.find((g) => g.source === item.source);
    if (!group) {
      group = { source: item.source, label: item.sourceLabel, items: [] };
      groups.push(group);
    }
    group.items.push(item);
  }
  return groups;
});

/** 当前模型被哪些角色引用（切换模型时的「受影响角色」） */
const roleKeys = ['copy', 'titles', 'storyboard', 'chat', 'analyze', 'hunjian', 'image'];
const activeRoles = computed(() => {
  const profile = activeProfile.value;
  if (!profile) return [] as string[];
  return roleKeys.filter((key) => roles.value[key] === profile.name);
});

function roleLabel(key: string): string {
  return roleLabels.value[key] || key;
}

function stateTag(profile: ModelProfile): string {
  return ` · ${deriveModelState(profile, localProbes[profile.name]).label}`;
}

/** 对比切换前后的角色映射，如实说出「谁跟着换了、谁没动」。 */
function describeRoleImpact(before: Record<string, string>): string {
  const changed = roleKeys.filter((key) => (before[key] || '') !== (roles.value[key] || ''));
  const untouched = roleKeys.filter(
    (key) => roles.value[key] && (before[key] || '') === roles.value[key]
  );
  const parts: string[] = [];
  if (changed.length) {
    parts.push(`受影响角色：${changed.map(roleLabel).join('、')}`);
  }
  if (untouched.length) {
    parts.push(`保持不动：${untouched.map((k) => `${roleLabel(k)}→${roles.value[k]}`).join('、')}`);
  }
  return parts.join('；');
}

/** 保存后的 toast 按档案真实状态说，不写死「待测试」。 */
function savedStateLabel(name: string): string {
  const profile = models.value.find((p) => p.name === name);
  if (!profile) return '';
  return deriveModelState(profile, localProbes[name]).label;
}

/** 角色路由可直接操作：每个用途一个下拉框，只改这一个角色。 */
const routingOpen = ref(false);
const roleSwitching = ref('');
async function setRoleProfile(role: string, name: string) {
  if (!name || roles.value[role] === name || roleSwitching.value) return;
  roleSwitching.value = role;
  try {
    const res = await legacyApi.modelActivate({ name, roles: [role] });
    applySnapshot(res);
    void agentStore.refreshAgentStatus();
    appStore.addToast({ type: 'success', title: '已更新模型用途', message: `${roleLabel(role)} → ${name}` });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '更新模型用途失败', message: (err as Error).message });
    await syncActiveFromServer(lastRealModel.value);
  } finally {
    roleSwitching.value = '';
  }
}

/** 出方案门禁缺的角色（后端 agent/status.missing_roles），用于错误提示后面的「去配置」按钮。 */
const missingRoles = computed(() => agentStore.agentStatus?.missing_roles ?? []);
/** 错误后面的按钮：直接打开要配置的模型档案；指向的档案不存在就打开新建。 */
function openProfileForFix() {
  const target = missingRoles.value.find((m) => m.profile)?.profile || activeProfile.value?.name || '';
  const profile = models.value.find((p) => p.name === target);
  if (missingRoles.value.length) routingOpen.value = true;
  openDialog(profile);
}

function applySnapshot(res: ModelsListResponse) {
  models.value = res.profiles ?? [];
  presets.value = res.presets ?? [];
  roles.value = res.roles ?? {};
  roleLabels.value = res.role_labels ?? {};
  modelsAttached.value = res.attached !== false;
}

/** 把某档案的一次性状态打回「未测试」。 */
function markProbeUntested(name: string, profile?: ModelProfile | null) {
  if (!name) return;
  const target = profile ?? models.value.find((p) => p.name === name) ?? null;
  localProbes[name] = { signature: profileSignature(target), invalidated: true };
}

/** 以服务端 active 为准对齐选中项，不退回 models[0]。 */
async function syncActiveFromServer(fallback = '') {
  try {
    const res = await legacyApi.modelsList();
    applySnapshot(res);
    if (res.attached === false) {
      modelsError.value = res.reason || '原引擎启动中，模型列表暂不可读';
    }
    const exists = (name: string) => !!name && models.value.some((p) => p.name === name);
    const pick =
      (exists(res.active) && res.active) ||
      (exists(fallback) && fallback) ||
      (exists(lastRealModel.value) && lastRealModel.value) ||
      (models.value[0]?.name ?? '');
    selectedModel.value = pick;
    lastRealModel.value = pick;
  } catch (err) {
    modelsError.value = (err as Error).message;
  }
}

async function loadModels() {
  modelsLoading.value = true;
  modelsError.value = null;
  try {
    const res = await legacyApi.modelsList();
    applySnapshot(res);
    if (res.attached === false) {
      modelsError.value = res.reason || '原引擎启动中，模型列表暂不可读';
    }
    const wanted = res.active || lastRealModel.value || models.value[0]?.name || '';
    const pick = models.value.some((p) => p.name === wanted)
      ? wanted
      : (models.value[0]?.name ?? '');
    selectedModel.value = pick;
    lastRealModel.value = pick;
  } catch (err) {
    modelsError.value = (err as Error).message;
  } finally {
    modelsLoading.value = false;
    scheduleModelsRetry();
  }
}

/**
 * 原引擎冷启动时 /models 会返回 attached=false。以前只在挂载时读一次，
 * 读不到就永远停在「尚未就绪」；这里按 2s→4s→8s…（上限 15s，最多 12 次）自动重读。
 */
let modelsRetryTimer: ReturnType<typeof setTimeout> | null = null;
let modelsRetryCount = 0;
const MODELS_RETRY_MAX = 12;

function scheduleModelsRetry() {
  if (modelsRetryTimer) {
    clearTimeout(modelsRetryTimer);
    modelsRetryTimer = null;
  }
  if (modelsAttached.value) {
    modelsRetryCount = 0;
    return;
  }
  if (modelsRetryCount >= MODELS_RETRY_MAX) return;
  const delay = Math.min(2000 * 2 ** modelsRetryCount, 15000);
  modelsRetryCount += 1;
  modelsRetryTimer = setTimeout(() => {
    modelsRetryTimer = null;
    void loadModels();
  }, delay);
}

/**
 * 页头查到原引擎从「未连接」变成「已连接」时，模型区如果还停在「启动中」
 * （自动重试用完或间隔太长），立刻重读一次并清零重试计数
 * （第 3 轮验收 P2-9：页头就绪 200s 后模型区仍在等）。
 * 只在这一次跳变时触发：页头每 5s 换一个新对象，按对象触发会让重试上限永远不生效。
 */
watch(
  () => appStore.legacyStatus?.available === true,
  (available, before) => {
    if (!available || before || modelsAttached.value || modelsLoading.value) return;
    modelsRetryCount = 0;
    void loadModels();
  },
);

/** 诊断信息（运行时原始字段）默认收起，只给排障用 */
const diagOpen = ref(false);
const runtimeSummary = computed(() => {
  const r = runtime.value;
  if (!Object.keys(r).length) return { tone: 'muted', text: '状态读取中' };
  if (r.error) return { tone: 'bad', text: 'Agent 异常' };
  if (r.enabled === false) return { tone: 'warn', text: 'Agent 未开启' };
  // 原引擎刚就绪时 Agent 组件还在后台加载（约 1~2 秒），别先报「可用」
  if (r.loading === true) return { tone: 'muted', text: 'Agent 组件加载中' };
  if (r.sdk_available === false) return { tone: 'warn', text: 'Agent 组件缺失' };
  // 冷启动等待不能被说成故障：灰调「启动中」，就绪后这里会自动复查。
  if (agentStore.engineWarmingUp) return { tone: 'muted', text: '原引擎启动中' };
  // 只保留一个结论：出方案的门禁（agent/status）没过，就不能说「可用」
  if (agentStore.agentStatus && !agentStore.isAiConfigured) return { tone: 'warn', text: '暂时不能生成方案' };
  return { tone: 'ok', text: 'Agent 可用' };
});

async function onSelectModel() {
  const previous = lastRealModel.value || models.value[0]?.name || '';
  const picked = selectedModel.value;

  if (picked === CUSTOM_OPTION) {
    // 伪选项不能停留在 select 上：先恢复上一次真实选择，再开对话框。
    // 保存成功时 saveModel() 会把选中项改成新档案；点「取消」天然保持原选项。
    selectedModel.value = previous;
    openDialog();
    return;
  }

  const name = picked;
  if (!name) return;
  // 切换进行中：忽略重复的 change（select 重渲染会在测试/浏览器里重复派发）。
  if (switchingModel.value) {
    selectedModel.value = lastRealModel.value || name;
    return;
  }
  // 值与已确认的选中项相同 → 不重复写档案。
  if (name === lastRealModel.value) {
    selectedModel.value = name;
    return;
  }
  switchingModel.value = true;
  const before = { ...roles.value };
  try {
    // 切换只改激活档案，不走 save（save 对已存在的档案一律 409）
    const res = await legacyApi.modelActivate({ name });
    applySnapshot(res);
    void agentStore.refreshAgentStatus();
    const settled = models.value.some((p) => p.name === res.active) && res.active ? res.active : name;
    selectedModel.value = settled;
    lastRealModel.value = settled;
    roleImpact.value = describeRoleImpact(before);
    appStore.addToast({
      type: 'success',
      title: '已切换模型',
      message: roleImpact.value ? `${settled} · ${roleImpact.value}` : settled,
    });
  } catch (err) {
    // 失败：先回到用户原来的选择，再对齐服务端真实激活项（不是首个档案）。
    selectedModel.value = previous;
    appStore.addToast({ type: 'error', title: '切换模型失败', message: (err as Error).message });
    await syncActiveFromServer(previous);
  } finally {
    switchingModel.value = false;
  }
}

function openDialog(profile?: ModelProfile) {
  dialogMessage.value = '';
  dialogError.value = null;
  probe.value = null;
  pendingResolvedBaseUrl.value = '';
  probeUsesDraft.value = false;
  providerModelsError.value = null;
  dialogRoleBaseline = { ...roles.value };
  if (profile) {
    isNewModel.value = false;
    form.name = profile.name;
    form.provider = profile.provider || 'custom';
    form.base_url = profile.base_url || '';
    form.model = profile.model || '';
    form.api_path = profile.api_path || '/chat/completions';
    form.api_key = '';
  } else {
    isNewModel.value = true;
    const preset = presets.value.find((p) => p.id === 'deepseek') ?? presets.value[0];
    form.name = '';
    form.provider = preset?.id ?? 'deepseek';
    form.base_url = preset?.base_url ?? '';
    // 模型标识不预填：不同中转站开通的模型不一样，预填一个必然 403。
    // 让用户点「拉取列表」从服务商真实返回里选，或自己手输。
    form.model = '';
    form.api_path = preset?.api_path ?? '/chat/completions';
    form.api_key = '';
  }
  dialogOpen.value = true;
  dialogBaseline = formSnapshot();
}

/** 表单当前值序列化，用于判断是否有未保存改动。 */
function formSnapshot(): string {
  return JSON.stringify([
    form.name,
    form.provider,
    form.base_url,
    form.model,
    form.api_path,
    form.api_key,
  ]);
}

/**
 * 点遮罩的行为：空表单直接关；已经填了内容就不关，只提示。
 * 之前是点一下就关，填到一半误点外面全丢，容错太差。
 */
function onMaskClick() {
  if (dialogSaving.value) return;
  if (formSnapshot() !== dialogBaseline) {
    dialogMessage.value = '';
    dialogError.value = '表单里有未保存的内容，点右上角 × 或「取消」才会丢弃。';
    return;
  }
  closeDialog();
}

function closeDialog() {
  if (dialogSaving.value) return;
  dialogOpen.value = false;
  // 取消不产生任何副作用：选中项未被改动（__custom__ 已在 onSelectModel 里恢复）。
  selectedModel.value = lastRealModel.value || selectedModel.value;
}

function applyPreset(id: string) {
  const preset = presets.value.find((p) => p.id === id);
  form.provider = id;
  if (!preset || id === 'custom') {
    // 自定义供应商：模型标识留空，让用户点「拉取列表」选或手输，
    // 否则会残留上一个预设的模型名（比如 deepseek-chat），测试必然 403。
    form.model = '';
    return;
  }
  form.base_url = preset.base_url;
  form.model = preset.model;
  form.api_path = preset.api_path;
  if (!form.name) form.name = preset.label;
  if (!isNewModel.value) markProbeUntested(form.name.trim());
}


async function saveModel() {
  if (!form.name.trim()) {
    dialogError.value = '请填写模型名称';
    return;
  }
  if (!form.base_url.trim()) {
    dialogError.value = '请填写 API 端点';
    return;
  }
  // 无需密钥的本地服务（如 Ollama）不该被密钥校验拦住。
  const keylessLocal = form.provider === 'ollama';
  if (isNewModel.value && !form.api_key.trim() && !keylessLocal) {
    dialogError.value = '新建模型需要填写 API 密钥；本地 Ollama 这类无需密钥的服务可留空';
    return;
  }
  dialogSaving.value = true;
  dialogError.value = null;
  try {
    const name = form.name.trim();
    const res = await legacyApi.modelSave({
      name,
      provider: form.provider,
      base_url: form.base_url.trim(),
      model: form.model.trim(),
      api_path: form.api_path.trim() || '/chat/completions',
      api_key: form.api_key.trim() || undefined,
      activate: true,
      // 编辑已有档案必须显式覆盖：后端对「同名 + 无 overwrite」返回 409，
      // 那是为了拦住「新建 A 把原来的 A 静默换掉」。编辑场景用户就是要改这条。
      overwrite: !isNewModel.value,
    });
    applySnapshot(res);
    const settled =
      res.active && models.value.some((p) => p.name === res.active) ? res.active : name;
    selectedModel.value = settled;
    lastRealModel.value = settled;
    // 任何保存都把该档案打回「未测试」：地址/模型/密钥可能刚被改过。
    markProbeUntested(settled, models.value.find((p) => p.name === settled) ?? null);
    roleImpact.value = describeRoleImpact(dialogRoleBaseline);
    probe.value = null;
    pendingResolvedBaseUrl.value = '';
    dialogOpen.value = false;
    void agentStore.refreshAgentStatus();
    appStore.addToast({
      type: 'success',
      title: '模型已保存',
      message: [settled, savedStateLabel(settled), roleImpact.value].filter(Boolean).join(' · '),
    });
  } catch (err) {
    dialogError.value = (err as Error).message;
  } finally {
    dialogSaving.value = false;
  }
}

/**
 * 本次测试是不是「草稿测试」：用了表单里未保存的地址/模型，或临时密钥。
 * 草稿结论只用于这一次判断，不能写进已存档案的状态。
 */
function isDraftProbe(profileName: string): boolean {
  if (!profileName) return true;
  const stored = models.value.find((p) => p.name === profileName);
  if (!stored) return true;
  if (form.api_key.trim()) return true;
  return (
    !sameEndpoint(stored.base_url, form.base_url) ||
    String(stored.model || '').trim() !== form.model.trim()
  );
}

function recordProbe(profileName: string, res: ModelTestResponse, view: ProbeView) {
  if (isDraftProbe(profileName)) return;
  const stored = models.value.find((p) => p.name === profileName);
  if (!stored) return;
  localProbes[profileName] = {
    signature: profileSignature(stored),
    tested: res.ok === true,
    code: view.code,
    tested_at: res.tested_at || new Date().toISOString(),
  };
}

async function testModel() {
  if (!form.base_url.trim()) {
    dialogError.value = '先填 API 端点再测试';
    return;
  }
  dialogTesting.value = true;
  dialogError.value = null;
  dialogMessage.value = '';
  probe.value = null;
  pendingResolvedBaseUrl.value = '';

  const profileName = isNewModel.value ? '' : form.name.trim();
  probeUsesDraft.value = isDraftProbe(profileName);

  const payload: ModelProbeRequest = {
    base_url: form.base_url.trim(),
    api_path: form.api_path.trim() || '/chat/completions',
    provider: form.provider,
    model: form.model.trim() || undefined,
    api_key: form.api_key.trim() || undefined,
    resolve_path: true,
  };
  if (profileName) payload.profile = profileName;

  try {
    const res = await legacyApi.modelTest(payload);
    const view = describeProbeResult(res);
    probe.value = view;
    if (res.ok) {
      recordProbe(profileName, res, view);
      const resolved = view.resolvedBaseUrl || String(res.resolved_base_url || '');
      if (resolved && !sameEndpoint(resolved, form.base_url)) {
        // 只提示，不落库（契约 §5）
        pendingResolvedBaseUrl.value = resolved;
      }
      dialogMessage.value = `连通正常 · ${view.model || form.model || '模型'} · ${
        view.latencyMs || 0
      }ms`;
    } else {
      recordProbe(profileName, res, view);
      dialogMessage.value = '';
    }
  } catch (err) {
    dialogError.value = (err as Error).message;
  } finally {
    dialogTesting.value = false;
  }
}

/** 采用探测命中的规范地址：只写表单，绝不自动保存。 */
function adoptResolvedBaseUrl() {
  const target = pendingResolvedBaseUrl.value;
  if (!target) return;
  form.base_url = target;
  pendingResolvedBaseUrl.value = '';
  probe.value = null;
  dialogMessage.value = `已把 API 端点改为 ${target}，保存后需要重新测试`;
  if (!isNewModel.value && form.name.trim()) markProbeUntested(form.name.trim());
}

/** T4：向服务商拉模型列表；未实现 /models 时给人话兜底。 */
async function fetchProviderModels() {
  if (providerModelsLoading.value) return;
  providerModelsLoading.value = true;
  providerModelsError.value = null;
  try {
    let ids: string[] = [];
    let probeError: string | null = null;
    // 先用表单里当前的地址/密钥直连服务商——新建模型时还没有档案，走已保存档案拿不到列表。
    if (form.base_url.trim()) {
      const res = await legacyApi.aiModelsProbe({
        base_url: form.base_url.trim(),
        api_key: form.api_key.trim(),
      });
      ids = Array.isArray(res?.models) ? res.models : [];
      probeError = res?.error ?? null;
    }
    // 直连没结果时退回已保存档案的列表（编辑时表单不回显密钥，只能靠原引擎用存好的密钥去拉）。
    // 只在「编辑已有档案且地址没改」时退回：新建时 profile='' 会落到默认档案，
    // 拉回的是另一家服务商的列表（第 3 轮验收 M3：拉回一堆 gpt-*），还把真实错误盖掉了。
    const saved = isNewModel.value ? null : models.value.find((p) => p.name === form.name.trim());
    if (ids.length === 0 && saved && sameEndpoint(saved.base_url, form.base_url)) {
      const res = await legacyApi.aiModels(saved.name);
      ids = Array.isArray(res?.models) ? res.models : [];
    }
    providerModels.value = ids;
    if (ids.length === 0) {
      providerModelsError.value = probeError
        ? `服务商没返回模型列表（${probeError.slice(0, 120)}），可手输模型 ID`
        : '服务商没有返回模型列表，可手输模型 ID';
    }
  } catch (err) {
    providerModelsError.value = `拉取失败，可手输模型 ID：${(err as Error).message}`;
  } finally {
    providerModelsLoading.value = false;
  }
}

function pickSuggestion(id: string) {
  form.model = id;
}

// 关键字段一变，旧结论立即作废：不能拿 A 地址的测试结果去说 B 地址通。
watch(
  () => [form.base_url, form.api_path, form.model, form.api_key, form.provider],
  () => {
    probe.value = null;
    pendingResolvedBaseUrl.value = '';
  }
);


function str(value: unknown, fallback = ''): string {
  if (value === null || value === undefined) return fallback;
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return fallback;
}

function planIdOf(plan: Record<string, unknown>): string {
  return str(plan.id) || str(plan.plan_id);
}

function taskIdOf(task: Record<string, unknown>): string {
  return str(task.id) || str(task.task_id);
}

const selectedPlan = computed(
  () => plans.value.find((plan) => planIdOf(plan) === selectedPlanId.value) ?? null
);

const selectedTask = computed(
  () => tasks.value.find((task) => taskIdOf(task) === selectedTaskId.value) ?? null
);

const runtimeEntries = computed(() =>
  Object.entries(runtime.value).filter(([, value]) => typeof value !== 'object')
);

async function loadRuntime() {
  try {
    runtime.value = await legacyApi.agentRuntimeStatus();
  } catch (err) {
    console.warn('[Agent] 运行时状态读取失败:', (err as Error).message);
  }
}

async function loadPlans() {
  const res = await legacyApi.listPlans();
  plans.value = (res.plans ?? []) as Array<Record<string, unknown>>;
  if (plans.value.length > 0 && !selectedPlanId.value) {
    selectedPlanId.value = planIdOf(plans.value[0]);
  }
}

async function loadTasks() {
  const res = await legacyApi.listAgentTasks();
  tasks.value = (res.tasks ?? []) as Array<Record<string, unknown>>;
  if (tasks.value.length > 0 && !selectedTaskId.value) {
    selectedTaskId.value = taskIdOf(tasks.value[0]);
  }
}

async function loadAll() {
  loading.value = true;
  error.value = null;
  try {
    await Promise.all([loadPlans(), loadTasks(), loadRuntime()]);
  } catch (err) {
    error.value = (err as Error).message;
  } finally {
    loading.value = false;
  }
}

async function openPlan(planId: string) {
  if (planDirty.value && !window.confirm('当前规划有未保存修改，切换将丢弃，继续？')) return;
  selectedPlanId.value = planId;
  planDirty.value = false;
  try {
    const detail = await legacyApi.getPlan(planId);
    planDraft.value = JSON.stringify(detail, null, 2);
  } catch (err) {
    planDraft.value = '';
    appStore.addToast({ type: 'error', title: '规划读取失败', message: (err as Error).message });
  }
}

function parseDraft(): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(planDraft.value) as unknown;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
    appStore.addToast({ type: 'warning', title: '规划必须是 JSON 对象' });
    return null;
  } catch (err) {
    appStore.addToast({ type: 'error', title: 'JSON 解析失败', message: (err as Error).message });
    return null;
  }
}

async function savePlan() {
  const payload = parseDraft();
  if (!payload || !selectedPlanId.value) return;
  acting.value = true;
  try {
    await legacyApi.savePlan(selectedPlanId.value, payload);
    planDirty.value = false;
    appStore.addToast({ type: 'success', title: '规划已保存' });
    await loadPlans();
  } catch (err) {
    appStore.addToast({ type: 'error', title: '保存失败', message: (err as Error).message });
  } finally {
    acting.value = false;
  }
}

async function reviewPlan() {
  if (!selectedPlanId.value) return;
  acting.value = true;
  try {
    const res = await legacyApi.reviewPlan(selectedPlanId.value, {});
    appStore.addToast({ type: 'info', title: '审阅完成', message: str(res.message, '已返回审阅结果') });
    const detail = await legacyApi.getPlan(selectedPlanId.value);
    planDraft.value = JSON.stringify(detail, null, 2);
    planDirty.value = false;
  } catch (err) {
    appStore.addToast({ type: 'error', title: '审阅失败', message: (err as Error).message });
  } finally {
    acting.value = false;
  }
}

async function replanScene() {
  if (!selectedPlanId.value) return;
  acting.value = true;
  try {
    await legacyApi.replanScene(selectedPlanId.value, {});
    const detail = await legacyApi.getPlan(selectedPlanId.value);
    planDraft.value = JSON.stringify(detail, null, 2);
    planDirty.value = false;
    appStore.addToast({ type: 'success', title: '已重新规划当前场景' });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '重规划失败', message: (err as Error).message });
  } finally {
    acting.value = false;
  }
}

async function createTask() {
  acting.value = true;
  try {
    const payload: Record<string, unknown> = {};
    if (selectedPlanId.value) payload.plan_id = selectedPlanId.value;
    const res = await legacyApi.createAgentTask(payload);
    appStore.addToast({ type: 'success', title: '任务已创建', message: taskIdOf(res) || '已入队' });
    await loadTasks();
    tab.value = 'tasks';
  } catch (err) {
    appStore.addToast({ type: 'error', title: '创建失败', message: (err as Error).message });
  } finally {
    acting.value = false;
  }
}

async function taskAction(
  taskId: string,
  action: 'start' | 'pause' | 'resume' | 'cancel' | 'retry-failed' | 'resolve-unknown'
) {
  acting.value = true;
  try {
    await legacyApi.agentTaskAction(taskId, action);
    appStore.addToast({ type: 'info', title: '操作已下发', message: `${action} · ${taskId}` });
    await loadTasks();
  } catch (err) {
    appStore.addToast({ type: 'error', title: '操作失败', message: (err as Error).message });
  } finally {
    acting.value = false;
  }
}

function onDraftInput() {
  planDirty.value = true;
}

onMounted(async () => {
  void loadModels();
  void agentStore.initialize();
  await loadAll();
  if (plans.value.length > 0) {
    await openPlan(planIdOf(plans.value[0]));
  }
});

// 每 5 秒刷新任务与运行时；切到别的页面（KeepAlive 缓存）或窗口最小化时暂停，回来立刻补一次。
useVisiblePoll(() => Promise.all([loadTasks(), loadRuntime()]), 5000);

onBeforeUnmount(() => {
  if (modelsRetryTimer) {
    clearTimeout(modelsRetryTimer);
    modelsRetryTimer = null;
  }
});
</script>

<template>
  <div class="agent-view">
    <!-- 顶部：当前大模型选择 + 自定义入口 -->
    <section class="model-bar">
      <div class="model-bar-left">
        <label class="model-label" for="agent-model-select">模型</label>
        <span class="model-select-wrap">
          <select
            id="agent-model-select"
            v-model="selectedModel"
            class="model-select"
            :disabled="modelsLoading"
            @change="onSelectModel"
          >
            <option v-if="models.length === 0" value="">暂无可用模型</option>
            <option v-else-if="filteredModels.length === 0" value="">无匹配档案</option>
            <!-- 当前项的状态已经在右侧徽标里，选中框里不再重复 -->
            <option
              v-for="profile in filteredModels"
              :key="profile.name"
              :value="profile.name"
            >
              {{ profile.name }}{{ profile.model ? ` · ${profile.model}` : ''
              }}{{ profile.name === selectedModel ? ''
                : (profile.needs_key !== false && !profile.has_key ? '（缺密钥）' : '') + stateTag(profile) }}
            </option>
            <option :value="CUSTOM_OPTION">+ 自定义大模型…</option>
          </select>
          <ChevronDown :size="14" class="model-select-caret" />
        </span>
        <!-- 四态徽标：有密钥 ≠ 能用 -->
        <span
          v-if="activeState"
          class="model-state"
          :class="`tone-${activeState.tone}`"
          :title="activeState.hint"
        >
          <Check v-if="activeState.tone === 'ok'" :size="12" />
          <XCircle v-else-if="activeState.tone === 'bad'" :size="12" />
          <AlertCircle v-else :size="12" />
          {{ activeState.label }}
        </span>
        <span v-if="activeState?.missingKey" class="model-warn">未配置 API 密钥</span>
        <span
          v-if="activeRoles.length"
          class="model-roles"
          :title="`这些角色当前绑定该模型：${activeRoles.map(roleLabel).join('、')}`"
        >
          用于 {{ activeRoles.map(roleLabel).join('、') }}
        </span>
      </div>
      <div class="model-bar-right">
        <input
          v-model="modelQuery"
          class="model-search"
          type="search"
          placeholder="筛选模型…"
          spellcheck="false"
          aria-label="搜索模型档案"
        />
        <span class="bar-divider" aria-hidden="true"></span>
        <button
          v-if="modelsError"
          type="button"
          class="ghost-btn"
          :disabled="modelsLoading"
          @click="loadModels"
        >
          <RefreshCw :size="13" :class="{ spin: modelsLoading }" />
          <span>重试</span>
        </button>
        <button
          v-if="activeProfile"
          type="button"
          class="ghost-btn"
          @click="openDialog(activeProfile)"
        >
          <Settings2 :size="13" />
          <span>编辑</span>
        </button>
        <button type="button" class="ghost-btn" @click="openDialog()">
          <Plus :size="13" />
          <span>新增模型</span>
        </button>
      </div>
    </section>

    <div v-if="roleImpact" class="role-impact">
      <ShieldCheck :size="13" />
      <span>{{ roleImpact }}</span>
      <button type="button" class="link-btn" @click="routingOpen = true">逐项调整</button>
      <button type="button" class="icon-btn" title="关闭" @click="roleImpact = ''">
        <X :size="12" />
      </button>
    </div>

    <div class="role-routing">
      <button type="button" class="link-btn" :aria-expanded="routingOpen" @click="routingOpen = !routingOpen">
        <ChevronDown :size="12" :class="{ flipped: routingOpen }" />
        各用途使用的模型{{ missingRoles.length ? `（${missingRoles.length} 项不可用）` : '' }}
      </button>
      <div v-if="routingOpen" class="role-grid">
        <label v-for="key in roleKeys" :key="key" class="role-item"
               :class="{ 'is-missing': missingRoles.some((m) => m.role === key) }">
          <span>{{ roleLabel(key) }}</span>
          <select
            class="model-select"
            :value="roles[key] || ''"
            :disabled="!!roleSwitching || !models.length"
            @change="setRoleProfile(key, ($event.target as HTMLSelectElement).value)"
          >
            <option value="" disabled>未指定</option>
            <option v-for="profile in models" :key="profile.name" :value="profile.name">
              {{ profile.name }}{{ profile.needs_key !== false && !profile.has_key ? '（缺密钥）' : '' }}
            </option>
          </select>
        </label>
      </div>
    </div>

    <!-- 原引擎冷启动：灰色「启动中」提示，自动重试，就绪后消失；真正失败才用红色 -->
    <div v-if="modelsError" class="notice model-error" :class="modelsAttached ? 'tone-danger' : 'tone-info'">
      <Loader2 v-if="!modelsAttached" :size="14" class="spin" />
      <AlertCircle v-else :size="14" />
      <span class="notice-body">
        {{ modelsAttached ? modelsError : '原引擎正在启动，模型列表就绪后会自动加载' }}
      </span>
    </div>

    <header class="head">
      <div class="head-left">
        <h2 class="head-title">Agent 工作台</h2>
        <span class="head-sub">
          <template v-if="plans.length || tasks.length">
            {{ plans.length }} 份规划 · {{ tasks.length }} 个任务
          </template>
          <template v-else>描述你想要的视频，生成剪辑方案后在这里审阅和执行</template>
        </span>
      </div>
      <div class="head-right">
        <button
          type="button"
          class="runtime-status"
          :class="'tone-' + runtimeSummary.tone"
          :aria-expanded="diagOpen"
          title="查看 Agent 诊断信息"
          @click="diagOpen = !diagOpen"
        >
          <span class="status-dot"></span>
          <span>{{ runtimeSummary.text }}</span>
          <ChevronDown :size="12" :class="{ flipped: diagOpen }" />
        </button>
        <button type="button" class="ghost-btn" :disabled="loading" @click="loadAll">
          <RefreshCw :size="13" :class="{ spin: loading }" />
          <span>刷新</span>
        </button>
      </div>
    </header>

    <div v-if="diagOpen" class="diag-panel">
      <div v-for="[key, value] in runtimeEntries" :key="key" class="diag-row">
        <span class="diag-key">{{ key }}</span>
        <span class="diag-val">{{ value === '' ? '—' : value }}</span>
      </div>
      <p v-if="!runtimeEntries.length" class="diag-empty">暂无诊断数据</p>
    </div>

    <div v-if="error" class="error-bar">
      <AlertCircle :size="15" />
      <span>{{ error }}</span>
      <button type="button" class="ghost-btn" @click="loadAll">重试</button>
    </div>

    <!-- 需求对话框：三板块的入口，不再依赖不可达的 AgentPlanView -->
    <section class="prompt-host">
      <AgentPromptInput />
    </section>
    <!-- 生成/执行失败必须看得见：错误写在 agentStore.errorMessage，以前只有不可达的 AgentPlanViewer 显示它 -->
    <div v-if="agentStore.status === 'error' && agentStore.errorMessage" class="error-bar plan-error" role="alert">
      <AlertCircle :size="15" />
      <span>生成方案失败：{{ agentStore.errorMessage }}</span>
      <button v-if="/AI Key|模型|密钥|档案/.test(agentStore.errorMessage)" type="button" class="ghost-btn" @click="openProfileForFix">
        配置模型
      </button>
      <button type="button" class="ghost-btn" :disabled="agentStore.isBusy" @click="agentStore.generatePlan()">重试</button>
    </div>
    <div v-else-if="agentStore.isBusy" class="notice tone-info plan-progress">
      <Loader2 :size="14" class="spin" />
      <span class="notice-body">{{ agentStore.statusLog[agentStore.statusLog.length - 1] || '处理中…' }}</span>
    </div>
    <AgentChatSummary />
    <div class="tabs">
      <button type="button" class="tab" :class="{ active: tab === 'plans' }" @click="tab = 'plans'">
        规划审阅
      </button>
      <button type="button" class="tab" :class="{ active: tab === 'tasks' }" @click="tab = 'tasks'">
        执行任务
      </button>
    </div>


    <!-- 规划 -->
    <div v-if="tab === 'plans'" class="pane">
      <aside class="list-pane">
        <ul class="item-list">
          <li
            v-for="plan in plans"
            :key="planIdOf(plan)"
            class="list-item"
            :class="{ active: planIdOf(plan) === selectedPlanId }"
            @click="openPlan(planIdOf(plan))"
          >
            <span class="item-title">{{ str(plan.title, planIdOf(plan)) }}</span>
            <span class="item-sub">{{ str(plan.status, '—') }}</span>
          </li>
          <li v-if="plans.length === 0" class="empty-hint">
            {{ loading ? '加载中…' : '暂无方案' }}
          </li>
        </ul>
      </aside>

      <section class="editor-pane">
        <div v-if="!selectedPlan" class="empty-state">
          <span class="empty-icon"><FileText :size="18" /></span>
          <template v-if="plans.length === 0">
            <p class="empty-title">还没有剪辑方案</p>
            <p class="empty-desc">在上方填写视频需求和素材目录，点「生成剪辑方案」后会出现在这里。</p>
          </template>
          <template v-else>
            <p class="empty-title">选择一份方案</p>
            <p class="empty-desc">从左侧列表打开方案，审阅后可保存或创建执行任务。</p>
          </template>
        </div>
        <template v-else>
          <div class="editor-head">
            <div class="editor-title">
              <h3>{{ str(selectedPlan.title, selectedPlanId) }}</h3>
              <span v-if="planDirty" class="dirty-dot">未保存</span>
            </div>
            <div class="editor-actions">
              <button type="button" class="ghost-btn" :disabled="acting" @click="reviewPlan">
                <ShieldCheck :size="14" />
                <span>审阅</span>
              </button>
              <button type="button" class="ghost-btn" :disabled="acting" @click="replanScene">
                <RotateCcw :size="14" />
                <span>重规划场景</span>
              </button>
              <button type="button" class="ghost-btn" :disabled="acting" @click="createTask">
                <Plus :size="14" />
                <span>建执行任务</span>
              </button>
              <button type="button" class="primary-btn" :disabled="acting || !planDirty" @click="savePlan">
                <Loader2 v-if="acting" :size="14" class="spin" />
                <Save v-else :size="14" />
                <span>保存</span>
              </button>
            </div>
          </div>
          <textarea
            v-model="planDraft"
            class="json-editor"
            spellcheck="false"
            @input="onDraftInput"
          ></textarea>
        </template>
      </section>
    </div>

    <!-- 任务 -->
    <div v-else class="pane">
      <aside class="list-pane">
        <ul class="item-list">
          <li
            v-for="task in tasks"
            :key="taskIdOf(task)"
            class="list-item"
            :class="{ active: taskIdOf(task) === selectedTaskId }"
            @click="selectedTaskId = taskIdOf(task)"
          >
            <span class="item-title">{{ str(task.title, taskIdOf(task)) }}</span>
            <span class="item-sub">{{ str(task.state, '—') }}</span>
          </li>
          <li v-if="tasks.length === 0" class="empty-hint">
            {{ loading ? '加载中…' : '暂无执行任务' }}
          </li>
        </ul>
      </aside>

      <section class="editor-pane">
        <div v-if="!selectedTask" class="empty-state">
          <span class="empty-icon"><ListChecks :size="18" /></span>
          <template v-if="tasks.length === 0">
            <p class="empty-title">还没有执行任务</p>
            <p class="empty-desc">在「规划审阅」里打开一份方案，点「建执行任务」即可开始出片。</p>
          </template>
          <template v-else>
            <p class="empty-title">选择一个任务</p>
            <p class="empty-desc">从左侧列表查看任务进度，可暂停、继续或重试失败项。</p>
          </template>
        </div>
        <template v-else>
          <div class="editor-head">
            <div class="editor-title">
              <h3>{{ str(selectedTask.title, selectedTaskId) }}</h3>
              <span class="item-sub">{{ str(selectedTask.state, '—') }}</span>
            </div>
            <div class="editor-actions">
              <button
                type="button"
                class="ghost-btn"
                :disabled="acting"
                @click="taskAction(selectedTaskId, 'start')"
              >
                <Play :size="14" /><span>开始</span>
              </button>
              <button
                type="button"
                class="ghost-btn"
                :disabled="acting"
                @click="taskAction(selectedTaskId, 'pause')"
              >
                <Pause :size="14" /><span>暂停</span>
              </button>
              <button
                type="button"
                class="ghost-btn"
                :disabled="acting"
                @click="taskAction(selectedTaskId, 'resume')"
              >
                <Play :size="14" /><span>继续</span>
              </button>
              <button
                type="button"
                class="ghost-btn"
                :disabled="acting"
                @click="taskAction(selectedTaskId, 'retry-failed')"
              >
                <RotateCcw :size="14" /><span>重试失败</span>
              </button>
              <button
                type="button"
                class="ghost-btn danger"
                :disabled="acting"
                @click="taskAction(selectedTaskId, 'cancel')"
              >
                <Square :size="14" /><span>取消</span>
              </button>
            </div>
          </div>
          <pre class="json-view">{{ JSON.stringify(selectedTask, null, 2) }}</pre>
          <button
            type="button"
            class="ghost-btn"
            :disabled="acting"
            @click="taskAction(selectedTaskId, 'resolve-unknown')"
          >
            <XCircle :size="14" /><span>标记未知状态已处理</span>
          </button>
        </template>
      </section>
    </div>

    <!-- 自定义大模型配置 -->
    <div v-if="dialogOpen" class="dialog-mask" @click.self="onMaskClick">
      <div class="dialog">
        <header class="dialog-head">
          <h3>{{ isNewModel ? '自定义大模型' : '编辑模型' }}</h3>
          <button type="button" class="icon-btn" :disabled="dialogSaving" @click="closeDialog">
            <X :size="15" />
          </button>
        </header>

        <div class="dialog-body">
          <label class="field">
            <span class="field-label">供应商</span>
            <select
              class="field-input"
              :value="form.provider"
              @change="applyPreset(($event.target as HTMLSelectElement).value)"
            >
              <option v-for="preset in presets" :key="preset.id" :value="preset.id">
                {{ preset.label }}
              </option>
            </select>
          </label>

          <label class="field">
            <span class="field-label">模型名称</span>
            <input v-model="form.name" class="field-input" placeholder="例：DeepSeek 主模型" />
          </label>

          <label class="field">
            <span class="field-label">API 端点</span>
            <input
              v-model="form.base_url"
              class="field-input"
              placeholder="https://api.deepseek.com/v1"
              spellcheck="false"
            />
          </label>

          <label class="field">
            <span class="field-label">
              模型标识
              <span class="field-hint">可直接手输（部分服务不实现 /models）</span>
            </span>
            <div class="field-row">
              <input
                v-model="form.model"
                class="field-input"
                placeholder="留空则从下方下拉选择，也可直接手输"
                spellcheck="false"
              />
              <button
                type="button"
                class="ghost-btn"
                :disabled="providerModelsLoading"
                @click="fetchProviderModels"
              >
                <Loader2 v-if="providerModelsLoading" :size="12" class="spin" />
                <RefreshCw v-else :size="12" />
                <span>拉取列表</span>
              </button>
            </div>
            <select
              v-if="modelSuggestions.length"
              class="field-input model-picker"
              :value="form.model"
              @change="pickSuggestion(($event.target as HTMLSelectElement).value)"
            >
              <option value="">— 从 {{ modelSuggestions.length }} 条候选中选择 —</option>
              <optgroup v-for="group in suggestionGroups" :key="group.source" :label="group.label">
                <option v-for="item in group.items" :key="item.id" :value="item.id">
                  {{ item.id }}
                </option>
              </optgroup>
            </select>
            <span v-if="providerModelsError" class="field-hint">{{ providerModelsError }}</span>
            <span v-else-if="modelSuggestions.length" class="field-hint">
              候选 {{ modelSuggestions.length }} 条，按来源分组
            </span>
          </label>

          <label class="field">
            <span class="field-label">
              API 密钥
              <span v-if="!isNewModel && activeProfile?.key_masked" class="field-hint">
                已存 {{ activeProfile.key_masked }}，留空则沿用
              </span>
            </span>
            <input
              v-model="form.api_key"
              class="field-input"
              type="password"
              placeholder="sk-..."
              spellcheck="false"
              autocomplete="off"
            />
          </label>

          <!-- 探测命中的规范地址：显式确认，不自动保存（契约 §5） -->
          <div v-if="pendingResolvedBaseUrl" class="probe-confirm">
            <div class="probe-confirm-text">
              已按 <code>{{ pendingResolvedBaseUrl }}</code> 连通，是否保存该地址？
              <span class="field-hint">（不会自动保存，采用后仍需点「保存并启用」）</span>
            </div>
            <div class="probe-confirm-actions">
              <button type="button" class="ghost-btn" @click="adoptResolvedBaseUrl">
                <Check :size="12" /><span>采用该地址</span>
              </button>
              <button type="button" class="ghost-btn" @click="pendingResolvedBaseUrl = ''">
                保留当前
              </button>
            </div>
          </div>

          <!-- 失败诊断：code → 中文 + 地址/状态/request-id/逐条候选 -->
          <div v-if="probe" class="probe-panel" :class="`tone-${probe.tone}`">
            <div class="probe-head">
              <Check v-if="probe.tone === 'ok'" :size="14" />
              <XCircle v-else :size="14" />
              <span class="probe-title">{{ probe.title }}</span>
              <span class="probe-code">{{ probe.code }}</span>
            </div>
            <p v-if="probe.message" class="probe-message">{{ probe.message }}</p>
            <p v-if="probe.hint" class="probe-hint-text">{{ probe.hint }}</p>
            <dl class="probe-meta">
              <div v-if="probe.requestUrl">
                <dt>请求地址</dt>
                <dd>{{ probe.requestUrl }}</dd>
              </div>
              <div v-if="probe.httpStatus !== null">
                <dt>HTTP</dt>
                <dd>{{ probe.httpStatus }}</dd>
              </div>
              <div v-if="probe.contentType">
                <dt>Content-Type</dt>
                <dd>{{ probe.contentType }}</dd>
              </div>
              <div v-if="probe.requestId">
                <dt>request-id</dt>
                <dd>{{ probe.requestId }}</dd>
              </div>
              <div v-if="probe.model">
                <dt>模型</dt>
                <dd>{{ probe.model }}</dd>
              </div>
              <div v-if="probe.latencyMs">
                <dt>耗时</dt>
                <dd>{{ probe.latencyMs }}ms</dd>
              </div>
            </dl>
            <ul v-if="probe.attempts.length" class="probe-attempts">
              <li v-for="(item, index) in probe.attempts" :key="`attempt-${index}`">
                <span class="attempt-idx">#{{ index + 1 }}</span>
                <span class="attempt-url" :title="item.url">{{ item.url }}</span>
                <span class="attempt-status">{{ item.httpStatus ?? '—' }}</span>
                <span class="attempt-ct">{{ item.contentType || '—' }}</span>
                <span class="attempt-verdict">{{ verdictText(item.verdict) }}</span>
              </li>
            </ul>
            <p v-if="probe.reply" class="probe-reply">回复：{{ probe.reply }}</p>
            <p v-if="probeUsesDraft" class="probe-draft-note">
              本次测试使用了未保存的地址/模型或临时密钥，结论不会写进此档案的状态。
            </p>
          </div>

          <div v-if="dialogError" class="dialog-error">
            <AlertCircle :size="14" />
            <span>{{ dialogError }}</span>
          </div>
          <div v-if="dialogMessage" class="dialog-ok">
            <Check :size="14" />
            <span>{{ dialogMessage }}</span>
          </div>
        </div>

        <footer class="dialog-foot">
          <button type="button" class="ghost-btn" :disabled="dialogTesting" @click="testModel">
            <Loader2 v-if="dialogTesting" :size="13" class="spin" />
            <ShieldCheck v-else :size="13" />
            <span>测试连通</span>
          </button>
          <span class="dialog-spacer"></span>
          <button type="button" class="ghost-btn" :disabled="dialogSaving" @click="closeDialog">
            取消
          </button>
          <button type="button" class="primary-btn" :disabled="dialogSaving" @click="saveModel">
            <Loader2 v-if="dialogSaving" :size="13" class="spin" />
            <Save v-else :size="13" />
            <span>保存并启用</span>
          </button>
        </footer>
      </div>
    </div>
  </div>
</template>

<style scoped>
.agent-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: 12px;
}

.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
  margin-top: 4px;
}

.head-left {
  display: flex;
  align-items: baseline;
  gap: 12px;
  min-width: 0;
}

.head-title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--text-hero);
  white-space: nowrap;
}

.head-sub {
  font-size: 12.5px;
  color: var(--text-sub);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.head-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

/* Agent 运行时：一个状态按钮，原始字段折叠进诊断面板 */
.runtime-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 10px;
  font-family: inherit;
  font-size: 12.5px;
  color: var(--text-body);
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  cursor: pointer;
}

.runtime-status:hover {
  background: var(--hover-bg);
}

.runtime-status .status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-muted);
}

.runtime-status.tone-ok .status-dot { background: var(--success); }
.runtime-status.tone-warn .status-dot { background: var(--warning); }
.runtime-status.tone-bad .status-dot { background: var(--danger); }

.flipped {
  transform: rotate(180deg);
}

.diag-panel {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 4px 16px;
  padding: 10px 12px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  font-family: Consolas, 'Cascadia Mono', monospace;
  font-size: 11.5px;
  user-select: text;
  flex-shrink: 0;
}

.diag-row {
  display: flex;
  gap: 8px;
  min-width: 0;
}

.diag-key {
  color: var(--text-muted);
  flex-shrink: 0;
}

.diag-val {
  color: var(--text-title);
  overflow-wrap: anywhere;
}

.diag-empty {
  color: var(--text-muted);
}

.ghost-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  font-size: 12.5px;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border-light);
  border-radius: var(--radius-md);
  cursor: pointer;
  transition: background-color 0.12s ease;
  font-family: inherit;
  white-space: nowrap;
}

.ghost-btn:hover:not(:disabled) {
  background: var(--hover-bg);
}

.ghost-btn.danger:hover:not(:disabled) {
  border-color: var(--danger-border);
  color: var(--danger-text);
}

.ghost-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.primary-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 12px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--primary-fg);
  background: var(--primary);
  border: 1px solid var(--primary);
  border-radius: var(--radius-md);
  cursor: pointer;
  font-family: inherit;
  white-space: nowrap;
}

.primary-btn:hover:not(:disabled) {
  background: var(--primary-hover);
}

.primary-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.error-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  font-size: 12.5px;
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-sm);
  flex-shrink: 0;
}

.tabs {
  display: flex;
  gap: 0;
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}

/* 需求对话框宿主：占满一行，和下方「规划/任务」两栏保持同样的内边距 */
.prompt-host {
  flex-shrink: 0;
}

.tab {
  height: 32px;
  padding: 0 2px;
  margin-right: 18px;
  font-size: 13px;
  color: var(--text-sub);
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
  /* 下划线压在分隔线上，而不是悬在它上方 */
  margin-bottom: -1px;
  cursor: pointer;
  font-family: inherit;
}

.tab:hover {
  color: var(--text-title);
}

.tab.active {
  color: var(--text-hero);
  border-bottom-color: var(--brand);
  font-weight: 600;
}
.pane {
  display: grid;
  grid-template-columns: minmax(220px, 280px) 1fr;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

.list-pane,
.editor-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  gap: 10px;
  padding: 12px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-sm);
}

.item-list {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.list-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--surface-alt);
  cursor: pointer;
  transition: all 0.15s;
}

.list-item:hover {
  border-color: var(--primary-border);
}

.list-item.active {
  border-color: var(--primary);
  background: var(--primary-light);
}

.item-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-title);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.item-sub {
  font-size: 10.5px;
  color: var(--text-muted);
  white-space: nowrap;
}

.empty-hint {
  padding: 20px 8px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
}

.empty-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 24px;
  text-align: center;
}

.empty-icon {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  margin-bottom: 8px;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
}

.empty-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-title);
}

.empty-desc {
  margin: 0;
  max-width: 280px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-sub);
}

.editor-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.editor-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.editor-title h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: var(--text-hero);
}

.dirty-dot {
  padding: 2px 7px;
  font-size: 10.5px;
  color: var(--warning-text);
  background: var(--warning-light);
  border: 1px solid var(--warning-border);
  border-radius: var(--radius-pill);
}

.editor-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.json-editor {
  flex: 1;
  min-height: 0;
  padding: 10px;
  font-family: ui-monospace, Consolas, 'Courier New', monospace;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  resize: none;
  outline: none;
}

.json-editor:focus {
  border-color: var(--border-focus);
}

.json-view {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 10px;
  overflow: auto;
  font-family: ui-monospace, Consolas, 'Courier New', monospace;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  white-space: pre-wrap;
  word-break: break-all;
}

.spin {
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 1080px) {
  .pane {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(140px, 28%) 1fr;
  }
}

/* ---------------- 顶部模型栏 ---------------- */
.model-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 46px;
  padding: 7px 8px 7px 14px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  flex-shrink: 0;
}

.model-bar-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
  overflow: hidden;
}

.model-bar-left .model-select-wrap {
  flex: 0 1 auto;
}

.model-bar-left .model-select {
  min-width: 160px;
  width: 100%;
}

.model-chip-icon {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  color: var(--primary-text);
  background: var(--primary-light);
  border-radius: var(--radius-sm);
  flex-shrink: 0;
}

.model-label {
  font-size: 12px;
  color: var(--text-sub);
  white-space: nowrap;
}

.model-select-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  min-width: 0;
}

/* 原生 select 去掉系统箭头，统一用 lucide 的 ChevronDown，和 UiSelect 一致 */
.model-select {
  appearance: none;
  -webkit-appearance: none;
  height: 30px;
  min-width: 220px;
  max-width: 360px;
  padding: 0 28px 0 10px;
  font-size: 12.5px;
  font-weight: 500;
  font-family: inherit;
  color: var(--text-title);
  background: var(--surface-card);
  border: 1px solid var(--border-light);
  border-radius: var(--radius-md);
  outline: none;
  cursor: pointer;
  text-overflow: ellipsis;
}

.model-select:hover:not(:disabled) {
  border-color: var(--text-muted);
}

.model-select:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 1px;
}

.model-select-caret {
  position: absolute;
  right: 9px;
  color: var(--text-sub);
  pointer-events: none;
}

.bar-divider {
  width: 1px;
  height: 18px;
  margin: 0 2px;
  background: var(--border);
}

.model-meta {
  font-size: 11px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 240px;
}

.model-warn {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 7px;
  font-size: 11.5px;
  line-height: 1;
  color: var(--warning-text);
  background: var(--warning-light);
  border-radius: var(--radius-sm);
  white-space: nowrap;
}

.model-search {
  height: 28px;
  width: 132px;
  padding: 0 8px;
  font-size: 12px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  outline: none;
  transition: border-color 0.12s ease;
}

.model-search:hover {
  border-color: var(--border-light);
}

.model-search::placeholder {
  color: var(--text-muted);
}

.model-search:focus {
  background: var(--surface-card);
  border-color: var(--border-light);
}

/* 四态徽标：同一高度的文字 + 圆点，不再用彩色胶囊 */
.model-state {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 7px;
  font-size: 11.5px;
  line-height: 1;
  border-radius: var(--radius-sm);
  white-space: nowrap;
  color: var(--text-sub);
  background: var(--surface-alt);
}

.model-state.tone-ok { color: var(--success-text); }
.model-state.tone-warn { color: var(--warning-text); }
.model-state.tone-bad { color: var(--danger-text); }

.model-roles {
  font-size: 11.5px;
  color: var(--text-muted);
  white-space: nowrap;
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.role-routing {
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex-shrink: 0;
}

.role-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 6px 12px;
}

.role-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-sub);
}

.role-item.is-missing span {
  color: var(--danger);
  font-weight: 600;
}

.role-item .model-select {
  flex: 1;
  min-width: 0;
}

.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  background: none;
  padding: 0;
  font: inherit;
  font-size: 12px;
  color: var(--brand);
  cursor: pointer;
}

.plan-error,
.plan-progress {
  flex-shrink: 0;
}

.role-impact {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  font-size: 11.5px;
  color: var(--primary-text);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-sm);
  flex-shrink: 0;
}

.model-bar-right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

/* 模型栏里的次要动作统一 28px、无边框，和筛选框等高 */
.model-bar-right .ghost-btn {
  height: 28px;
  padding: 0 8px;
  font-size: 12px;
  background: transparent;
  border-color: transparent;
}

.model-bar-right .ghost-btn:hover:not(:disabled) {
  background: var(--hover-bg);
  color: var(--text-hero);
}

.model-error {
  flex-shrink: 0;
}
/* ---------------- 配置对话框 ---------------- */
.dialog-mask {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(0, 0, 0, 0.4);
}

.dialog {
  width: min(520px, 100%);
  max-height: calc(100vh - 80px);
  display: flex;
  flex-direction: column;
  background: var(--surface-elevated);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-floating);
  overflow: hidden;
}

.dialog-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border-subtle);
}

.dialog-head h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--text-hero);
}

.icon-btn {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  color: var(--text-sub);
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.icon-btn:hover {
  color: var(--text-hero);
  background: var(--hover-bg);
}

.dialog-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  overflow-y: auto;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-sub);
}

.field-hint {
  font-weight: 400;
  color: var(--text-muted);
}

.field-input {
  height: 32px;
  padding: 0 10px;
  font-size: 12.5px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  outline: none;
}

.field-input:focus {
  border-color: var(--border-focus);
}

.dialog-error,
.dialog-ok {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 7px 10px;
  font-size: 12px;
  border-radius: var(--radius-sm);
}

.dialog-error {
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
}

.dialog-ok {
  color: var(--success-text);
  background: var(--success-light);
  border: 1px solid var(--success-border);
}

/* ---------------- 探测诊断面板 ---------------- */
.field-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.field-row .field-input {
  flex: 1;
  min-width: 0;
}

/* 候选模型下拉：30 条也能滚，按来源分组 */
.model-picker {
  margin-top: 6px;
  max-height: 190px;
  font-family: inherit;
}

.model-picker optgroup {
  font-size: 11px;
  color: var(--text-muted);
}

.model-picker option {
  font-size: 12px;
  color: var(--text-body);
}

.suggest-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  max-height: 96px;
  overflow-y: auto;
}

.suggest-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 7px;
  font-size: 10.5px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  cursor: pointer;
}

.suggest-chip:hover,
.suggest-chip.picked {
  border-color: var(--primary-border);
  color: var(--primary-text);
}

.suggest-id {
  font-weight: 600;
}

.suggest-source {
  font-size: 9.5px;
  color: var(--text-muted);
}

.suggest-source.src-provider { color: var(--primary-text); }
.suggest-source.src-profile { color: var(--text-sub); }
.suggest-source.src-preset { color: var(--text-muted); }

.probe-confirm {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  font-size: 11.5px;
  color: var(--primary-text);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-sm);
}

.probe-confirm code {
  padding: 0 3px;
  font-size: 11px;
  word-break: break-all;
}

.probe-confirm-actions {
  display: flex;
  gap: 6px;
}

.probe-panel {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 10px;
  font-size: 11.5px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface-alt);
}

.probe-panel.tone-ok {
  color: var(--success-text);
  background: var(--success-light);
  border-color: var(--success-border);
}

.probe-panel.tone-bad {
  color: var(--danger-text);
  background: var(--danger-light);
  border-color: var(--danger-border);
}

.probe-head {
  display: flex;
  align-items: center;
  gap: 6px;
}

.probe-title {
  font-weight: 700;
}

.probe-code {
  margin-left: auto;
  padding: 1px 5px;
  font-size: 9.5px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: var(--text-muted);
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
  border-radius: 4px;
}

.probe-message,
.probe-hint-text,
.probe-reply,
.probe-draft-note {
  margin: 0;
  line-height: 1.55;
  color: var(--text-body);
  word-break: break-word;
}

.probe-hint-text {
  color: var(--text-sub);
}

.probe-draft-note {
  font-size: 10.5px;
  color: var(--text-muted);
}

.probe-meta {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 10px;
  margin: 0;
  font-size: 10.5px;
}

.probe-meta > div {
  display: contents;
}

.probe-meta dt {
  color: var(--text-muted);
  white-space: nowrap;
}

.probe-meta dd {
  margin: 0;
  color: var(--text-sub);
  word-break: break-all;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.probe-attempts {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.probe-attempts li {
  display: grid;
  grid-template-columns: 26px minmax(0, 1fr) 46px 88px 68px;
  gap: 6px;
  align-items: center;
  padding: 2px 5px;
  font-size: 10px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: var(--text-sub);
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
  border-radius: 4px;
}

.attempt-idx {
  color: var(--text-muted);
}

.attempt-url {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attempt-status {
  text-align: right;
}

.attempt-ct,
.attempt-verdict {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dialog-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 16px;
  border-top: 1px solid var(--border-subtle);
}

.dialog-spacer {
  flex: 1;
}
</style>
