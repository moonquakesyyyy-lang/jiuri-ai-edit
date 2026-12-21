<!--
  模型配置中心（浅色两栏）。

  左栏：服务商列表 + 「用途分配」入口；右栏：选中服务商的表单 / 用途分配表。
  规矩（老大定的）：
    · 协议由用户在下拉里显式选，任何地址都能配任何协议，程序不按地址改协议；
    · 模型目录可拉取（OpenAI 兼容）或从常见清单加、或手输，目录外的 ID 也能直接填；
    · 一次「保存」把整份配置交给后端，后端投影到原引擎档案后才回成功。
-->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { Boxes, Plus, RotateCw, Trash2, Eye, EyeOff, Route, X, Check, Info, Radio } from 'lucide-vue-next';
import { apiClient } from '@/services/api-client';
import { legacyApi } from '@/services/legacy-api';
import type { HubModel, HubProtocol, HubProvider, ModelHub, ModelUse } from '@/types/api';
import { MODEL_CATEGORIES, categoryFor, protocolsForCategory, interfaceLabel, modelListLabel, taskEndpointBase } from '@/utils/model-protocols';

const USE_LABEL: Record<ModelUse, string> = {
  chat: '对话',
  vision: '看图',
  tts: '配音',
  video_t2v: '文生视频',
  video_i2v: '图生视频',
  video_r2v: '参考生视频',
  image: '生成图片',
};

const hub = ref<ModelHub | null>(null);
const providers = ref<HubProvider[]>([]);
const assignments = ref<ModelHub['assignments']>({});
const selected = ref<string>('__uses__');
const loading = ref(false);
const saving = ref(false);
const dirty = ref(false);
const loadError = ref('');
const message = ref<{ ok: boolean; text: string } | null>(null);
const showKey = ref(false);
const fetching = ref(false);
const fetchNote = ref('');
const probing = ref(false);
const probeNote = ref('');
const probeAccepted = ref(false);
const probeState = ref<'idle' | 'pending' | 'success' | 'error'>('idle');
const fetchPresets = ref<HubModel[]>([]);
const newModelId = ref('');
const modelSearch = ref('');
const category = ref('chat');
const providerCategories = new WeakMap<HubProvider, string>();
const manualProviders = ref<Set<string>>(new Set());
const connectionNotes = ref<Record<string, string>>({});
const resolving = ref(false);
const advanced = ref(false);
const automatic = computed(() => !!current.value && !manualProviders.value.has(current.value.id));
const connectionSnapshots = new WeakMap<HubProvider, string>();

async function resolveProvider(provider: HubProvider, selectedCategory: string, modelId = ''): Promise<boolean> {
  if (manualProviders.value.has(provider.id)) return true;
  const address = provider.base_url;
  const snapshot = `${address}|${selectedCategory}`;
  if (connectionSnapshots.get(provider) === snapshot) return true;
  if (!address.trim()) {
    connectionNotes.value[provider.id] = '请先填写 API 地址。';
    return false;
  }
  resolving.value = true;
  try {
    const result = await apiClient.resolveModelConnection({ base_url: address,
      category: selectedCategory, model_id: modelId });
    if (!providers.value.includes(provider) || provider.base_url !== address
      || manualProviders.value.has(provider.id)
      || (current.value === provider && category.value !== selectedCategory)) return false;
    connectionNotes.value[provider.id] = result.reason;
    if (result.status !== 'resolved' || !result.protocol) return false;
    for (const model of provider.models) model.protocol ||= provider.protocol;
    provider.base_url = result.base_url;
    provider.protocol = result.protocol;
    provider.list_protocol = result.list_protocol || result.protocol;
    provider.list_models = result.list_models === true;
    connectionSnapshots.set(provider, `${provider.base_url}|${selectedCategory}`);
    if (current.value === provider) onProtocolChange();
    else touch();
    return true;
  } catch (error) {
    connectionNotes.value[provider.id] = (error as Error).message || '识别失败，请重试。';
    return false;
  } finally {
    resolving.value = false;
  }
}

function resolveCurrent() {
  if (current.value && !resolving.value) void resolveProvider(current.value, category.value, newModelId.value.trim());
}

function setAutomatic(enabled: boolean) {
  if (!current.value) return;
  if (enabled) {
    manualProviders.value.delete(current.value.id);
    connectionSnapshots.delete(current.value);
    resolveCurrent();
  } else manualProviders.value.add(current.value.id);
}

const protocols = computed<HubProtocol[]>(() => hub.value?.protocols || []);
const uses = computed(() => hub.value?.uses || []);
const current = computed(() => providers.value.find((p) => p.id === selected.value) || null);
const currentProtocol = computed(() => protocols.value.find((p) => p.id === current.value?.protocol) || null);
const modelProtocolOptions = computed<HubProtocol[]>(() => protocols.value.filter((p) => (p.uses || []).length));
const listProtocolOptions = computed<HubProtocol[]>(() => protocols.value.filter((p) => p.list_models || p.list_optional));
const listProtocol = computed(() => current.value?.list_protocol || current.value?.protocol || 'openai');
const correctedTaskBase = computed(() => taskEndpointBase(current.value?.base_url || ''));
const canFetchModels = computed(() => Boolean(current.value?.base_url.trim()) && correctedTaskBase.value === null
  && current.value?.list_models !== false);
const categoryProtocols = computed(() => protocolsForCategory(protocols.value, category.value));
const totalModels = computed(() => providers.value.reduce((total, provider) => total + provider.models.length, 0));
const filteredModels = computed(() => {
  const query = modelSearch.value.trim().toLowerCase();
  return (current.value?.models || []).filter((model) => !query || model.id.toLowerCase().includes(query));
});
const currentUses = computed(() => uses.value.filter((use) => assignments.value[use.id]?.provider === current.value?.id));
const credentialStatus = computed(() => {
  const provider = current.value;
  if (currentProtocol.value?.needs_key === false) return '免密钥';
  if (provider?.api_key?.trim()) return '新密钥待保存';
  if (provider?.clear_api_key) return '密钥待清除';
  return provider?.api_key_set ? '密钥已保存' : '待填写密钥';
});
const connectionStatus = computed(() => {
  if (probeState.value === 'pending') return '正在测试';
  if (probeState.value === 'success') return '对话接口已连通';
  if (probeState.value === 'error') return '对话测试失败';
  return '尚未测试';
});

function correctTaskEndpoint() {
  const provider = current.value;
  const base = correctedTaskBase.value;
  if (!provider || base === null || !protocols.value.some((item) => item.id === 'crun')) return;
  for (const model of provider.models) model.protocol ||= provider.protocol;
  provider.base_url = base;
  category.value = 'video';
  provider.protocol = 'crun';
  manualProviders.value.add(provider.id);
  provider.list_protocol = 'crun';
  onProtocolChange();
}

watch(() => current.value?.id, () => {
  const provider = current.value;
  category.value = provider ? providerCategories.get(provider) || categoryFor(
    provider.models.find((model) => modelProtocol(provider, model) === provider.protocol)?.kinds || [],
    currentProtocol.value || undefined) : 'chat';
});

function selectCategory(value: string) {
  category.value = value;
  const provider = current.value;
  if (provider) providerCategories.set(provider, value);
  if (provider && !manualProviders.value.has(provider.id)) {
    connectionSnapshots.delete(provider);
    resolveCurrent();
    return;
  }
  if (!provider || categoryProtocols.value.some((item) => item.id === provider.protocol)) return;
  const next = categoryProtocols.value[0];
  if (!next) return;
  for (const model of provider.models) model.protocol ||= provider.protocol;
  provider.protocol = next.id;
  onProtocolChange();
}

function modelCategory(model: HubModel): string {
  return categoryFor(model.kinds, protocols.value.find((item) => item.id === modelProtocol(current.value!, model)));
}

function selectModelCategory(model: HubModel, value: string) {
  if (modelCategory(model) === value) return;
  const options = protocolsForCategory(protocols.value, value);
  const next = options.find((item) => item.id === modelProtocol(current.value!, model)) || options[0];
  if (!next) return;
  model.protocol = next.id;
  const uses = MODEL_CATEGORIES.find((item) => item.id === value)?.uses || [];
  model.kinds = next.uses.filter((use) => uses.includes(use));
  reconcileAssignments(current.value!);
  touch();
}

function changeDefaultProtocol(value: string) {
  const provider = current.value;
  if (automatic.value && !advanced.value) return;
  if (!provider || !categoryProtocols.value.some((item) => item.id === value)) return;
  if (provider.protocol === value) return;
  manualProviders.value.add(provider.id);
  for (const model of provider.models) model.protocol ||= provider.protocol;
  provider.protocol = value;
  onProtocolChange();
}

watch(() => [current.value?.id, current.value?.base_url, current.value?.protocol,
  current.value?.api_key, assignments.value.chat?.provider, assignments.value.chat?.model], () => {
  probeNote.value = '';
  probeAccepted.value = false;
  probeState.value = 'idle';
});

watch(() => current.value?.id, () => { modelSearch.value = ''; });

function protocolOf(p: HubProvider | null | undefined): HubProtocol | undefined {
  return protocols.value.find((x) => x.id === p?.protocol);
}

function protocolLabel(id: string): string {
  return protocols.value.find((p) => p.id === id)?.label || id;
}

function modelProtocol(p: HubProvider, m: HubModel): string {
  return m.protocol || p.protocol;
}

function protocolsForModel(m: HubModel): HubProtocol[] {
  return protocolsForCategory(modelProtocolOptions.value, modelCategory(m));
}

function setModelProtocol(m: HubModel, protocol: string) {
  if (!protocolsForModel(m).some((item) => item.id === protocol)) return;
  m.protocol = protocol;
  const allowed = new Set(protocolOf({ ...current.value!, protocol } as HubProvider)?.uses || []);
  m.kinds = m.kinds.filter((kind) => allowed.has(kind));
  reconcileAssignments(current.value!);
  touch();
}

function setListProtocol(protocol: string) {
  const p = current.value;
  if (!p) return;
  if (protocol === '__none__') {
    p.list_models = false;
  } else {
    p.list_protocol = protocol;
    p.list_models = true;
  }
  fetchNote.value = '';
  fetchPresets.value = hub.value?.presets?.[p.protocol] || [];
  touch();
}

function openListModels() {
  const p = current.value;
  if (!p) return;
  p.list_models = true;
  touch();
}

async function load() {
  if (loading.value) return;
  loading.value = true;
  loadError.value = '';
  try {
    const previousCategory = category.value;
    const previousSelection = selected.value;
    const data = await apiClient.getModelHub();
    hub.value = data;
    providers.value = JSON.parse(JSON.stringify(data.providers || [])).map((p: HubProvider) => ({
      ...p,
      original_id: p.id,
      original_base_url: p.base_url,
      original_protocol: p.protocol,
      list_protocol: p.list_protocol || p.protocol,
      list_models: p.list_models ?? protocols.value.find((item) => item.id === (p.list_protocol || p.protocol))?.list_models ?? false,
      api_key: '',
      api_key2: '',
    }));
    assignments.value = JSON.parse(JSON.stringify(data.assignments || {}));
    manualProviders.value = new Set(providers.value.map((provider) => provider.id));
    const retained = providers.value.find((provider) => provider.id === previousSelection);
    if (retained) providerCategories.set(retained, previousCategory);
    if (selected.value !== '__uses__' && !providers.value.some((p) => p.id === selected.value)) {
      selected.value = '__uses__';
    }
    dirty.value = false;
    return true;
  } catch (err) {
    loadError.value = (err as Error).message || '读取模型配置失败';
    return false;
  } finally {
    loading.value = false;
  }
}

async function reload() {
  if (dirty.value && !confirm('重新读取会放弃未保存的修改，是否继续？')) return;
  await load();
}

function touch() {
  dirty.value = true;
  message.value = null;
}

function addProvider() {
  const used = new Set(providers.value.map((p) => p.id));
  let id = 'provider';
  let i = 2;
  while (used.has(id)) id = `provider-${i++}`;
  providers.value.push({
    id,
    name: '',
    base_url: '',
    protocol: 'openai',
    list_protocol: 'openai',
    list_models: true,
    api_key: '',
    api_key2: '',
    models: [],
  });
  selected.value = id;
  fetchNote.value = '';
  fetchPresets.value = [];
  touch();
}

function select(id: string) {
  selected.value = id;
  showKey.value = false;
  fetchNote.value = '';
  fetchPresets.value = hub.value?.presets?.[current.value?.protocol || ''] || [];
  newModelId.value = '';
  advanced.value = false;
}

function renameId(value: string) {
  const p = current.value;
  if (!p) return;
  const old = p.id;
  const next = value.trim().toLowerCase();
  if (!/^[a-z][a-z0-9-]{0,39}$/.test(next) || providers.value.some((item) => item !== p && item.id === next)) {
    message.value = { ok: false, text: '服务商 ID 必须唯一，以小写字母开头，最多40位字母、数字或连字符。' };
    return;
  }
  p.id = next;
  if (manualProviders.value.delete(old)) manualProviders.value.add(next);
  for (const a of Object.values(assignments.value)) {
    if (a && a.provider === old) a.provider = p.id;
  }
  selected.value = p.id;
  touch();
}

function removeProvider() {
  const p = current.value;
  if (!p) return;
  if (!confirm(`删除服务商「${p.name || p.id}」？用到它的用途会被清空。`)) return;
  providers.value = providers.value.filter((x) => x !== p);
  for (const [k, a] of Object.entries(assignments.value)) {
    if (a && a.provider === p.id) assignments.value[k as ModelUse] = { provider: '', model: '' };
  }
  selected.value = '__uses__';
  touch();
}

function onProtocolChange() {
  const p = current.value;
  if (!p) return;
  // 换协议后，这家已不能承担的用途要解绑，免得保存时被后端拦
  for (const [k, a] of Object.entries(assignments.value)) {
    const model = p.models.find((item) => item.id === a?.model);
    const allowed = new Set(protocolOf({
      ...p, protocol: model ? modelProtocol(p, model) : p.protocol,
    } as HubProvider)?.uses || []);
    if (a && a.provider === p.id && !allowed.has(k as ModelUse)) {
      assignments.value[k as ModelUse] = { provider: '', model: '' };
    }
  }
  for (const m of p.models) {
    if (!m.protocol) m.protocol = p.protocol;
    const modelAllowed = new Set(protocolOf({ ...p, protocol: m.protocol } as HubProvider)?.uses || []);
    m.kinds = m.kinds.filter((k) => modelAllowed.has(k));
  }
  fetchPresets.value = hub.value?.presets?.[p.protocol] || [];
  fetchNote.value = '';
  probeNote.value = '';
  touch();
}

async function probeProvider() {
  const p = current.value;
  const assignedToChat = assignment('chat').provider === p?.id;
  const selectedModel = assignedToChat ? assignment('chat').model : '';
  if (!p || probing.value || p.protocol !== 'openai' || !canFetchModels.value) return;
  const sameStoredEndpoint = p.base_url === p.original_base_url;
  const credentialStoredForEndpoint = p.api_key_set && sameStoredEndpoint;
  const useStoredCredential = assignedToChat && p.api_key_set && !p.clear_api_key &&
    sameStoredEndpoint && !p.api_key?.trim();
  const requiresKeyEntry = (credentialStoredForEndpoint && !useStoredCredential && !p.api_key?.trim()) ||
    (!credentialStoredForEndpoint && !p.api_key?.trim());
  const snapshot = { provider: p, base: p.base_url, protocol: p.protocol, key: p.api_key,
    useStoredCredential, requiresKeyEntry, credentialStoredForEndpoint,
    model: selectedModel || p.models.find((item) => item.kinds.includes('chat'))?.id || '' };
  if (snapshot.requiresKeyEntry && !probeAccepted.value) {
    probeNote.value = '请先填写此服务商的 API 密钥；未发送测试请求。';
    return;
  }
  if (!snapshot.model) {
    probeNote.value = '先在「用途分配」中选择此服务商的对话模型，或加入模型 ID。';
    return;
  }
  if (!probeAccepted.value) {
    probeNote.value = snapshot.useStoredCredential
      ? `连通测试会使用已保存的「${snapshot.provider.name || snapshot.provider.id}」档案，发送 1 次对话 API 请求；按服务商当前价格结算。`
      : snapshot.requiresKeyEntry
        ? '请填写与当前 API 地址对应的密钥；确认后发送 1 次请求并按服务商当前价格结算。'
        : '连通测试会向服务商发送 1 次对话 API 请求，按服务商当前价格结算。';
    return;
  }
  if (snapshot.requiresKeyEntry) {
    if (!snapshot.key?.trim()) {
      probeNote.value = 'API 密钥为空，未发送测试请求。';
      probeAccepted.value = false;
      return;
    }
  }
  probing.value = true;
  probeState.value = 'pending';
  probeNote.value = '正在探测对话接口…';
  try {
    const result = await legacyApi.modelTest({
      profile: '',
      base_url: snapshot.base,
      api_path: '/chat/completions',
      model: snapshot.model,
      api_key: snapshot.key?.trim() || '',
      prompt: 'Reply only OK',
      timeout_seconds: 30,
      resolve_path: true,
      probe_capabilities: false,
    });
    if (!providers.value.includes(snapshot.provider) || snapshot.provider.base_url !== snapshot.base ||
        snapshot.provider.protocol !== snapshot.protocol || selected.value !== snapshot.provider.id) return;
    probeState.value = result.ok ? 'success' : 'error';
    probeNote.value = result.ok
      ? `API 连通：${result.model || snapshot.model}，${result.latency_ms ?? 0} ms。此项验证调用已发送。`
      : `API 探测失败（${result.code || result.http_status || 'E_API'}）：${result.message || '请检查端点、密钥和模型 ID。'}`;
  } catch (err) {
    if (providers.value.includes(snapshot.provider) && snapshot.provider.base_url === snapshot.base &&
        selected.value === snapshot.provider.id) {
      probeState.value = 'error';
      probeNote.value = `API 探测失败：${(err as Error).message}`;
    }
  } finally {
    probing.value = false;
    probeAccepted.value = false;
  }
}

function confirmProbe() {
  probeAccepted.value = true;
  void probeProvider();
}

function addModel(model: HubModel | string, p: HubProvider | null = current.value) {
  if (!p) return;
  const item = typeof model === 'string' ? { id: model.trim(), kinds: [] as ModelUse[] } : model;
  if (!item.id || p.models.some((m) => m.id === item.id)) return;
  const protocol = item.protocol || p.protocol;
  const allowed = new Set(protocolOf({ ...p, protocol } as HubProvider)?.uses || []);
  p.models.push({ id: item.id, protocol, kinds: (item.kinds || []).filter((k) => allowed.has(k)) });
  touch();
}

async function addTypedModel() {
  const provider = current.value;
  const modelId = newModelId.value.trim();
  const selectedCategory = category.value;
  if (!provider || !modelId || resolving.value) return;
  if (!await resolveProvider(provider, selectedCategory, modelId)) return;
  if (current.value !== provider || newModelId.value.trim() !== modelId || category.value !== selectedCategory) return;
  const uses = MODEL_CATEGORIES.find((item) => item.id === category.value)?.uses || [];
  const allowed = currentProtocol.value?.uses || [];
  addModel({ id: newModelId.value.trim(), kinds: uses.filter((use) => allowed.includes(use)) });
  newModelId.value = '';
}

function removeModel(id: string) {
  const p = current.value;
  if (!p) return;
  p.models = p.models.filter((m) => m.id !== id);
  for (const entry of Object.values(assignments.value)) {
    if (entry?.provider === p.id && entry.model === id) entry.model = '';
  }
  touch();
}

// 目录里只存 id/kinds，停用信息以预设清单为准；这样官方改日期时旧档案也能立刻看清。
function presetDeprecation(id: string) {
  const list = fetchPresets.value.length
    ? fetchPresets.value
    : (current.value ? hub.value?.presets?.[current.value.protocol] || [] : []);
  return list.find((m) => m.id === id)?.deprecated;
}

function toggleKind(m: HubModel, k: ModelUse) {
  m.kinds = m.kinds.includes(k) ? m.kinds.filter((x) => x !== k) : [...m.kinds, k];
  reconcileAssignments(current.value!);
  touch();
}

async function fetchModels() {
  const p = current.value;
  if (!p || fetching.value || resolving.value) return;
  if (!await resolveProvider(p, category.value)) return;
  if (!canFetchModels.value) {
    fetchNote.value = '此接口未提供模型列表，可填写模型 ID 或选择常见模型。';
    return;
  }
  const { base_url } = p;
  const protocol = listProtocol.value;
  const generationProtocol = p.protocol;
  const key = p.api_key;
  const clearKey = p.clear_api_key;
  const listModels = true;
  // 结果归发起请求的对象；删除、重新读取或修改连接后，旧结果不再适用。
  const isValid = () => providers.value.includes(p) && p.base_url === base_url
    && p.protocol === generationProtocol
    && p.api_key === key && p.clear_api_key === clearKey
    && (p.list_protocol || p.protocol) === protocol && (p.list_models !== false) === listModels;
  fetching.value = true;
  fetchNote.value = '';
  try {
  const res = await apiClient.fetchHubModels({
      provider_id: p.original_id || p.id,
      base_url,
      protocol,
      list_models: listModels,
      ...(p.api_key?.trim() ? { api_key: p.api_key.trim() } : {}),
      ...(p.clear_api_key && !p.api_key?.trim() ? { clear_api_key: true } : {}),
    });
    if (!isValid()) return;
    let added = 0;
    for (const m of res.models || []) {
      if (!p.models.some((x) => x.id === m.id)) {
        addModel({ ...m, protocol: generationProtocol }, p);
        added++;
      }
    }
    if (current.value === p) {
      fetchPresets.value = hub.value?.presets?.[generationProtocol] || [];
      fetchNote.value = res.error
        ? res.error
        : `拉回 ${res.models.length} 个模型，新加入目录 ${added} 个。用途是按名字猜的，可点标签改。`;
    }
  } catch (err) {
    if (isValid() && current.value === p) {
      fetchNote.value = `拉取失败：${(err as Error).message}。可以直接手输模型 ID。`;
    }
  } finally {
    fetching.value = false;
  }
}

/** 某个用途可选的服务商：协议支持这个用途的。 */
function providersFor(use: ModelUse): HubProvider[] {
  return providers.value.filter((provider) =>
    (protocolOf(provider)?.uses.includes(use) && protocolOf(provider)?.needs_model === false)
    || provider.models.some((model) => supportsUse(provider, model, use))
    || protocolOf(provider)?.uses.includes(use));
}

function supportsUse(provider: HubProvider, model: HubModel, use: ModelUse) {
  return protocols.value.find((item) => item.id === modelProtocol(provider, model))?.uses.includes(use)
    && (!model.kinds.length || model.kinds.includes(use));
}

function reconcileAssignments(provider: HubProvider) {
  for (const [use, entry] of Object.entries(assignments.value)) {
    if (entry?.provider !== provider.id) continue;
    const model = provider.models.find((item) => item.id === entry.model);
    if (model && !supportsUse(provider, model, use as ModelUse)) {
      assignments.value[use as ModelUse] = { provider: '', model: '' };
    }
  }
}

/** 用途行的模型候选：该服务商目录里标了这个用途的排前面，其余也能选。 */
function modelsFor(use: ModelUse): { id: string; match: boolean }[] {
  const p = providers.value.find((x) => x.id === assignments.value[use]?.provider);
  if (!p) return [];
  return [...p.models]
    .filter((m) => supportsUse(p, m, use))
    .map((m) => ({ id: m.id, match: m.kinds.includes(use) }))
    .sort((a, b) => Number(b.match) - Number(a.match));
}

function assignment(use: ModelUse) {
  if (!assignments.value[use]) assignments.value[use] = { provider: '', model: '' };
  return assignments.value[use]!;
}

// 用途行只看「服务商协议 + 模型 id」是否落在预设清单里；
// 用户自建的档案不写停用信息，所以同一个模型手动改了 id 也不会误报。
function assignedDeprecation(use: ModelUse) {
  const a = assignments.value[use];
  if (!a?.model) return null;
  const p = providers.value.find((x) => x.id === a.provider);
  if (!p) return null;
  const m = p.models.find((item) => item.id === a.model);
  const list = hub.value?.presets?.[modelProtocol(p, m || { id: '', kinds: [] })] || [];
  return list.find((m) => m.id === a.model)?.deprecated || null;
}

function onAssignProvider(use: ModelUse) {
  const a = assignment(use);
  const first = modelsFor(use).find((m) => m.match) || modelsFor(use)[0];
  a.model = first?.id || '';
  touch();
}

const unassigned = computed(() => uses.value.filter((u) => !assignments.value[u.id]?.provider).length);

async function save() {
  if (saving.value || loading.value || resolving.value || !hub.value) return;
  for (const provider of providers.value) {
    const selectedCategory = current.value === provider ? category.value : providerCategories.get(provider) || 'chat';
    if (!await resolveProvider(provider, selectedCategory)) {
      message.value = { ok: false, text: connectionNotes.value[provider.id] || '请先完成连接配置。' };
      return;
    }
  }
  if (providers.value.some((provider) => taskEndpointBase(provider.base_url) !== null)) {
    message.value = { ok: false, text: 'API 地址中包含 CreateTask 或 TaskInfo 操作路径，请先在对应服务商中修正为接口根地址。' };
    return;
  }
  saving.value = true;
  message.value = null;
  try {
    const res = await apiClient.saveModelHub({
      providers: providers.value.map((p) => ({
        id: p.id,
        original_id: p.original_id,
        name: p.name,
        base_url: p.base_url,
        protocol: p.protocol,
        list_models: p.list_models,
        list_protocol: p.list_protocol,
        models: p.models,
        ...(p.api_key?.trim() ? { api_key: p.api_key.trim() } : {}),
        ...(p.api_key2?.trim() ? { api_key2: p.api_key2.trim() } : {}),
        ...(p.clear_api_key && !p.api_key?.trim() ? { clear_api_key: true } : {}),
        ...(p.clear_api_key2 ? { clear_api_key2: true } : {}),
      })),
      assignments: assignments.value,
    });
    const loaded = await load();
    if (!loaded) {
      message.value = { ok: true, text: '配置已保存，但重新读取失败。当前输入已保留，请稍后重新读取核对。' };
      return;
    }
    message.value = res.attached === false
      ? { ok: true, text: '已保存到本机。剪辑引擎还没就绪，配音和出片要等引擎就绪后再点一次保存才会生效。' }
      : { ok: true, text: '已保存，并已写入剪辑引擎。' };
  } catch (err) {
    message.value = { ok: false, text: (err as Error).message || '保存失败' };
  } finally {
    saving.value = false;
  }
}

function clearKey() {
  const p = current.value;
  if (!p) return;
  // 保留清除意图到保存成功；提交时非空新值优先，删空新输入也不会恢复旧密钥。
  p.clear_api_key = true;
  p.api_key = '';
  p.api_key_set = false;
  p.api_key_masked = '';
  touch();
}

onMounted(load);
defineExpose({ load, dirty });
</script>

<template>
  <section class="mh" data-testid="model-hub">
    <header class="mh-top">
      <div class="mh-title">
        <Boxes :size="18" />
        <span>模型配置</span>
      </div>
      <div class="mh-top-actions">
        <span class="mh-save-state" :class="{ 'mh-dirty': dirty }" role="status" data-testid="hub-save-state">
          {{ saving ? '正在写入配置…' : dirty ? '有未保存的修改' : hub ? '配置已读取' : '等待读取配置' }}
        </span>
        <button class="mh-btn ghost" :disabled="loading || saving" @click="reload">
          <RotateCw :size="14" :class="{ spin: loading }" />
          <span>重新读取</span>
        </button>
        <button class="mh-btn primary" data-testid="hub-save" :disabled="loading || saving || resolving || !hub" @click="save">
          {{ saving ? '正在保存…' : '保存' }}
        </button>
      </div>
    </header>

    <div v-if="loadError" class="mh-banner error" role="alert">{{ loadError }}</div>
    <div v-if="message" class="mh-banner" :class="message.ok ? 'ok' : 'error'" :role="message.ok ? 'status' : 'alert'" data-testid="hub-message">
      {{ message.text }}
    </div>
    <div v-if="hub?.migrated && !dirty && !message" class="mh-banner info">
      已把旧的四项模型设置整理成下面的服务商，核对无误后点「保存」即可（不保存也照旧可用）。
    </div>

    <div v-if="loading" class="mh-banner info" role="status" data-testid="hub-loading">正在读取模型设置…</div>
    <fieldset v-else-if="hub" class="mh-body" :disabled="saving" :aria-busy="saving">
      <!-- 左栏 -->
      <nav class="mh-nav" aria-label="模型配置导航">
        <div class="mh-nav-overview">
          <span class="mh-label">模型工作区</span>
          <span class="mh-hint">{{ providers.length }} 个服务商 · {{ totalModels }} 个模型</span>
        </div>
        <button
          class="mh-nav-item"
          :class="{ active: selected === '__uses__' }"
          :aria-current="selected === '__uses__' ? 'page' : undefined"
          data-testid="hub-nav-uses"
          @click="select('__uses__')"
        >
          <Route :size="15" />
          <span class="mh-nav-text">用途分配</span>
          <span v-if="unassigned" class="mh-count">{{ unassigned }} 项未选</span>
        </button>
        <div class="mh-nav-label">服务商</div>
        <button
          v-for="p in providers"
          :key="p.id"
          class="mh-nav-item"
          :class="{ active: selected === p.id }"
          :aria-current="selected === p.id ? 'page' : undefined"
          data-testid="hub-nav-provider"
          :title="`${p.name || p.id} · ${protocolLabel(p.protocol)}`"
          @click="select(p.id)"
        >
          <span class="mh-dot" :class="{ on: (!p.clear_api_key && p.api_key_set) || p.api_key?.trim() || protocolOf(p)?.needs_key === false }"
            :title="protocolOf(p)?.needs_key === false ? '免密钥' : (!p.clear_api_key && p.api_key_set) || p.api_key?.trim() ? '已配置密钥' : '待填写密钥'" />
          <span class="mh-nav-text">
            <span class="mh-nav-name">{{ p.name || p.id }}</span>
            <span class="mh-nav-sub">{{ p.models.length }} 个模型 · {{ protocolLabel(p.protocol) }}</span>
          </span>
        </button>
        <button class="mh-add" data-testid="hub-add-provider" @click="addProvider">
          <Plus :size="14" />
          <span>添加服务商</span>
        </button>
      </nav>

      <!-- 右栏：用途分配 -->
      <div v-if="selected === '__uses__'" class="mh-pane" data-testid="hub-uses">
        <h3 class="mh-h">用途分配</h3>
        <p class="mh-sub">每个用途选一个服务商和模型。只列出协议支持这个用途的服务商。</p>
        <div class="mh-summary" data-testid="hub-use-summary">
          <span><strong>{{ uses.length - unassigned }} / {{ uses.length }}</strong> 项用途已选择服务商</span>
          <span class="mh-hint">分配模型后，保存整份配置即可应用到创作流程。</span>
        </div>
        <div v-if="!providers.length" class="mh-empty">
          还没有服务商。先在左边「添加服务商」，填好地址、协议和密钥。
        </div>
        <div v-else class="mh-uses">
          <div v-for="u in uses" :key="u.id" class="mh-use-row" :data-testid="`hub-use-${u.id}`">
            <div class="mh-use-label">
              {{ u.label }}
              <span class="mh-use-status">{{ assignment(u.id).provider ? '已选服务商' : '待分配' }}</span>
            </div>
            <select
              v-model="assignment(u.id).provider"
              class="mh-input"
              data-testid="hub-use-provider"
              :aria-label="`${u.label}服务商`"
              @change="onAssignProvider(u.id)"
            >
              <option value="">不使用</option>
              <option v-for="p in providersFor(u.id)" :key="p.id" :value="p.id">{{ p.name || p.id }}</option>
            </select>
            <span class="mh-use-model">
              <input
                v-model="assignment(u.id).model"
                class="mh-input"
                :list="`hub-models-${u.id}`"
                :disabled="!assignment(u.id).provider"
                :placeholder="protocolOf(providers.find((x) => x.id === assignment(u.id).provider))?.needs_model === false ? '按音色合成，不用填' : '模型 ID'"
                data-testid="hub-use-model"
                :aria-label="`${u.label}模型 ID`"
                @input="touch"
              />
              <datalist :id="`hub-models-${u.id}`">
                <option v-for="m in modelsFor(u.id)" :key="m.id" :value="m.id" />
              </datalist>
              <span
                v-if="assignedDeprecation(u.id)"
                class="mh-deprecated mh-use-deprecated"
                :data-until="assignedDeprecation(u.id)!.until"
                :title="assignedDeprecation(u.id)!.note"
              >
                停用 {{ assignedDeprecation(u.id)!.until }}
              </span>
            </span>
            <input
              v-if="u.id === 'tts'"
              v-model="assignment('tts').voice"
              class="mh-input voice"
              placeholder="音色（可空）"
              data-testid="hub-use-voice"
              @input="touch"
            />
            <span v-else class="mh-use-spacer" />
          </div>
        </div>
      </div>

      <!-- 右栏：服务商表单 -->
      <div v-else-if="current" class="mh-pane" data-testid="hub-provider-form">
        <div class="mh-pane-head">
          <div class="mh-heading">
            <span class="mh-eyebrow">当前服务商</span>
            <h3 class="mh-h">{{ current.name || current.id }}</h3>
          </div>
          <button class="mh-link danger" data-testid="hub-remove-provider" @click="removeProvider">
            <Trash2 :size="13" />
            <span>删除</span>
          </button>
        </div>

        <div class="mh-summary" data-testid="hub-provider-summary">
          <div class="mh-summary-metrics">
            <div class="mh-metric">
              <span class="mh-hint">密钥状态</span>
              <strong>{{ credentialStatus }}</strong>
            </div>
            <div class="mh-metric">
              <span class="mh-hint">模型数量</span>
              <strong>{{ current.models.length }} 个</strong>
            </div>
            <div class="mh-metric">
              <span class="mh-hint">接口配置</span>
              <strong>{{ automatic ? '自动匹配' : '已配置 / 手动' }}</strong>
            </div>
          </div>
          <div class="mh-hint">{{ currentUses.length ? `已分配用途：${currentUses.map((use) => use.label).join('、')}` : '添加模型后，可前往用途分配选择使用。' }}</div>
          <div class="mh-connection-status" :class="probeState" role="status" data-testid="hub-connection-status">
            <Radio :size="13" />
            <span>{{ connectionStatus }}</span>
          </div>
        </div>

        <div class="mh-section-title">服务信息<span>配置地址、凭据与模型接口</span></div>

        <label v-show="advanced" class="mh-field">
          <span class="mh-label">Provider ID</span>
          <input
            :value="current.id"
            class="mh-input mono"
            data-testid="hub-field-id"
            @change="renameId(($event.target as HTMLInputElement).value)"
          />
          <span class="mh-hint">小写字母开头，只能有小写字母、数字、连字符，用来区分不同服务商。</span>
        </label>

        <label class="mh-field">
          <span class="mh-label">显示名称</span>
          <input v-model="current.name" class="mh-input" placeholder="显示名称" data-testid="hub-field-name" @input="touch" />
        </label>

        <label class="mh-field">
          <span class="mh-label">模型用途</span>
          <select :value="category" class="mh-input" data-testid="hub-field-category"
            @change="selectCategory(($event.target as HTMLSelectElement).value)">
            <option v-for="item in MODEL_CATEGORIES" :key="item.id" :value="item.id">{{ item.label }}</option>
          </select>
          <span class="mh-hint">选择要添加的模型类型。同一个中转站可以同时添加视频、TTS、生图和对话模型。</span>
          <span v-if="category === 'vision'" class="mh-hint">此项用于理解已有画面。制作新视频请选择“视频生成”。</span>
        </label>

        <div class="mh-field">
          <span class="mh-label">连接方式</span>
          <select :value="automatic ? 'auto' : 'manual'" class="mh-input" data-testid="hub-connection-mode"
            @change="setAutomatic(($event.target as HTMLSelectElement).value === 'auto')">
            <option value="auto">自动匹配接口</option>
            <option value="manual">使用已配置接口 / 手动设置</option>
          </select>
          <span class="mh-hint">填写地址和密钥，添加模型或保存时自动匹配路径。识别过程不提交生成任务。</span>
          <span v-if="current && connectionNotes[current.id]" class="mh-note" role="status" data-testid="hub-connection-note">{{ connectionNotes[current.id] }}</span>
          <button type="button" class="mh-link" :disabled="resolving" @click="resolveCurrent">{{ resolving ? '正在识别…' : '识别连接' }}</button>
          <button type="button" class="mh-link" data-testid="hub-advanced" :aria-expanded="advanced" @click="advanced = !advanced">{{ advanced ? '收起高级设置' : '高级设置' }}</button>
        </div>

        <div :style="advanced ? undefined : { display: 'none' }" data-testid="hub-advanced-fields">
        <label class="mh-field">
          <span class="mh-label">调用接口格式</span>
          <select :value="current.protocol" class="mh-input" data-testid="hub-field-protocol"
            @change="changeDefaultProtocol(($event.target as HTMLSelectElement).value)">
            <option v-for="item in categoryProtocols" :key="item.id" :value="item.id">{{ interfaceLabel(item, category) }}</option>
          </select>
          <span class="mh-hint">按中转站文档中的请求格式选择，API 地址和名称自由填写。此选项用于新增模型，已有模型可在目录中分别设置。</span>
          <span class="mh-hint">视频接口的提交、查询格式并不统一；文档中的接口不在列表时，需要增加对应适配。</span>
        </label>

        <div class="mh-field">
          <span class="mh-label">模型列表接口</span>
          <select :value="current.list_models === false ? '__none__' : listProtocol" class="mh-input" data-testid="hub-field-list-protocol"
            @change="setListProtocol(($event.target as HTMLSelectElement).value)">
            <option value="__none__">不获取列表 · 手填模型 ID / 使用预设</option>
            <option v-for="p in listProtocolOptions" :key="p.id" :value="p.id">
              {{ modelListLabel(p) }}
            </option>
          </select>
          <span class="mh-hint">模型列表与出片协议独立选择；中转站只要实现所选列表接口，就能直接拉取。</span>
          <span v-if="!protocols.find((item) => item.id === listProtocol)?.list_models" class="mh-hint">该格式默认没有模型列表。可手输模型 ID 或使用常见模型；中转站另有列表接口时再尝试获取。</span>
          <button v-if="current.list_models === false" type="button" class="mh-link"
            data-testid="hub-enable-list" @click="openListModels">
            <RotateCw :size="12" />
            <span>尝试获取模型列表</span>
          </button>
        </div>
        </div>

        <label v-if="currentProtocol?.needs_base !== false" class="mh-field">
          <span class="mh-label">API 根地址</span>
          <input
            v-model="current.base_url"
            class="mh-input mono"
            :placeholder="currentProtocol?.base_example || 'https://api.example.com/v1'"
            data-testid="hub-field-base"
            @input="touch"
            @blur="resolveCurrent"
          />
          <span class="mh-hint">填写接口根地址，操作路径由程序拼接。例如任务式接口填写 https://api.example.com。</span>
          <span v-if="correctedTaskBase !== null" class="mh-note" role="alert" data-testid="hub-endpoint-warning">
            检测到任务操作地址。请改为根地址，并选择“视频生成 / CreateTask”。
            <button type="button" class="mh-link" data-testid="hub-fix-task-endpoint" @click="correctTaskEndpoint">修正地址并选择视频生成</button>
          </span>
        </label>

        <div v-if="current.protocol === 'openai' && ['chat', 'vision'].includes(category)" class="mh-field">
          <span class="mh-label">对话接口连通性</span>
          <button type="button" class="mh-link" data-testid="hub-probe" :disabled="probing || !canFetchModels" @click="probeNote && !probeAccepted ? confirmProbe() : probeProvider()">
            <Radio :size="13" :class="{ spin: probing }" />
            <span>{{ probing ? '正在探测…' : probeNote.startsWith('连通测试会') ? '确认发送 1 次请求' : '测试 API' }}</span>
          </button>
          <span v-if="probeNote" class="mh-note mh-feedback" :class="probeState" :role="probeState === 'error' ? 'alert' : 'status'" data-testid="hub-probe-note">{{ probeNote }}</span>
          <span v-else class="mh-hint">使用当前地址、对话模型和密钥发起文字响应测试；看图、配音、生图与视频能力需在对应工作流验证。</span>
        </div>

        <label v-if="currentProtocol?.needs_key !== false" class="mh-field">
          <span class="mh-label-row">
            <span class="mh-label">{{ currentProtocol?.key_label || 'API 密钥' }}</span>
            <button v-if="current.api_key_set" type="button" class="mh-link danger" @click.prevent="clearKey">清除已存</button>
          </span>
          <span class="mh-key">
            <input
              v-model="current.api_key"
              :type="showKey ? 'text' : 'password'"
              class="mh-input mono"
              autocomplete="new-password"
              :placeholder="current.api_key_set ? `已保存 ${current.api_key_masked || ''}` : '输入 API 密钥'"
              data-testid="hub-field-key"
              @input="touch"
            />
            <button type="button" class="mh-eye" :aria-label="showKey ? '隐藏新输入的密钥' : '显示新输入的密钥'" :aria-pressed="showKey" @click.prevent="showKey = !showKey">
              <EyeOff v-if="showKey" :size="15" />
              <Eye v-else :size="15" />
            </button>
          </span>
          <span v-if="current.api_key_set" class="mh-hint">已保存的密钥不显示；留空就不改，填新值会覆盖。</span>
        </label>

        <label v-if="currentProtocol?.key2_label" class="mh-field">
          <span class="mh-label">{{ currentProtocol.key2_label }}</span>
          <input
            v-model="current.api_key2"
            type="password"
            class="mh-input mono"
            autocomplete="new-password"
            :placeholder="current.api_key2_set ? `已保存 ${current.api_key2_masked || ''}（留空不改）` : ''"
            @input="touch"
          />
        </label>

        <div class="mh-field mh-model-section">
          <span class="mh-label-row">
            <span class="mh-label">模型目录 <span class="mh-hint">{{ current.models.length }} 个</span></span>
            <button
              type="button"
              class="mh-link"
              data-testid="hub-fetch"
              :disabled="fetching || resolving || (automatic ? !current.base_url.trim() : !canFetchModels)"
              @click="fetchModels"
            >
              <RotateCw :size="12" :class="{ spin: fetching }" />
              <span>{{ fetching ? '正在获取…' : '获取可用模型' }}</span>
            </button>
          </span>

          <input v-model="modelSearch" type="search" class="mh-input" placeholder="搜索当前服务商的模型 ID"
            aria-label="搜索模型 ID" data-testid="hub-model-search" />

          <div class="mh-catalog" data-testid="hub-catalog">
            <div v-if="!current.models.length" class="mh-catalog-empty">
              目录是空的。目录只用来在「用途分配」里方便挑选；目录外的模型 ID 也可以直接填。
            </div>
            <div v-else-if="!filteredModels.length" class="mh-catalog-empty" role="status">
              没有匹配的模型。可更换关键词，或在下方手填模型 ID。
            </div>
            <div v-for="m in filteredModels" :key="m.id" class="mh-model" data-testid="hub-model">
              <span class="mh-model-id mono" :title="m.id">{{ m.id }}</span>
              <select class="mh-input mh-model-protocol" :value="modelCategory(m)" data-testid="hub-model-category"
                aria-label="模型协议类型" @change="selectModelCategory(m, ($event.target as HTMLSelectElement).value)">
                <option v-for="item in MODEL_CATEGORIES" :key="item.id" :value="item.id">{{ item.label }}</option>
              </select>
              <select
                v-show="advanced"
                class="mh-input mh-model-protocol"
                :value="modelProtocol(current, m)"
                data-testid="hub-model-protocol"
                :aria-label="`${m.id}调用接口格式`"
                :title="`这个模型按哪种协议发请求`"
                @change="setModelProtocol(m, ($event.target as HTMLSelectElement).value)"
              >
                <option v-for="p in protocolsForModel(m)" :key="p.id" :value="p.id">{{ interfaceLabel(p, modelCategory(m)) }}</option>
              </select>
              <span
                v-if="presetDeprecation(m.id)"
                class="mh-deprecated"
                :data-until="presetDeprecation(m.id)?.until"
                :title="presetDeprecation(m.id)?.note"
              >
                停用 {{ presetDeprecation(m.id)?.until }}
              </span>
              <span class="mh-model-kinds">
                <button
                  v-for="k in protocolOf({ ...current, protocol: modelProtocol(current, m) } as HubProvider)?.uses || []"
                  :key="k"
                  type="button"
                  class="mh-kind"
                  :class="{ on: m.kinds.includes(k) }"
                  :aria-pressed="m.kinds.includes(k)"
                  @click="toggleKind(m, k)"
                >
                  <Check v-if="m.kinds.includes(k)" :size="11" />
                  {{ USE_LABEL[k] }}
                </button>
              </span>
              <button type="button" class="mh-x" title="从目录移除" :aria-label="`移除模型 ${m.id}`" @click="removeModel(m.id)">
                <X :size="13" />
              </button>
            </div>
          </div>

          <div v-if="fetchNote" class="mh-note mh-feedback" role="status" data-testid="hub-fetch-note">
            <Info :size="13" />
            <span>{{ fetchNote }}</span>
          </div>

          <div v-if="(!automatic || connectionSnapshots.has(current)) && (fetchPresets.length ? fetchPresets : hub?.presets?.[current.protocol] || []).length" class="mh-presets">
            <span class="mh-hint">常见模型：</span>
            <button
              v-for="m in (fetchPresets.length ? fetchPresets : hub?.presets?.[current.protocol] || [])"
              :key="m.id"
              type="button"
              class="mh-chip"
              :disabled="current.models.some((x) => x.id === m.id)"
              :title="m.deprecated ? `${m.id} 将于 ${m.deprecated.until} 停用${m.deprecated.note ? '：' + m.deprecated.note : ''}` : undefined"
              data-testid="hub-preset"
              @click="addModel({ id: m.id, kinds: [...m.kinds], protocol: current.protocol })"
            >
              + {{ m.id }}
              <span v-if="m.deprecated" class="mh-deprecated" :data-until="m.deprecated.until">
                停用 {{ m.deprecated.until }}
              </span>
            </button>
          </div>

          <div class="mh-add-model">
            <input
              v-model="newModelId"
              class="mh-input mono"
              placeholder="手输模型 ID，回车加入目录"
              data-testid="hub-new-model"
              aria-label="手填模型 ID"
              @keydown.enter.prevent="addTypedModel"
            />
            <button type="button" class="mh-btn ghost" :disabled="!newModelId.trim() || resolving" @click="addTypedModel">
              <Plus :size="14" />
              <span>添加模型</span>
            </button>
          </div>
          <span class="mh-hint">模型 ID 按服务商文档填写；目录外的模型也可直接用于用途分配。</span>
        </div>
      </div>
      <div class="mh-footer">
        <span>{{ dirty ? '修改待保存，保存后写入剪辑引擎。' : '服务商配置和用途分配统一保存。' }}</span>
        <button v-if="current" type="button" class="mh-link" @click="select('__uses__')">前往用途分配 →</button>
      </div>
    </fieldset>
  </section>
</template>

<style scoped>
.mh {
  --mh-bg: #ffffff;
  --mh-soft: #f6f7f9;
  --mh-line: #e6e8ec;
  --mh-text: #1f2328;
  --mh-muted: #6b7280;
  --mh-faint: #9aa1ab;
  --mh-accent: #2f6fed;
  color-scheme: light;
  color: var(--mh-text);
  background: var(--mh-bg);
  border: 1px solid var(--mh-line);
  border-radius: 14px;
  overflow: hidden;
  font-size: 13px;
}

.mh-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 20px;
  border-bottom: 1px solid var(--mh-line);
}

.mh-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
}

.mh-top-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.mh-save-state {
  font-size: 12px;
  color: var(--mh-muted);
}

.mh-dirty {
  font-size: 12px;
  color: #b45309;
}

.mh-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 14px;
  border-radius: 9px;
  font-size: 13px;
  cursor: pointer;
  border: 1px solid var(--mh-line);
  background: var(--mh-bg);
  color: var(--mh-text);
}

.mh-btn.primary {
  background: #eff4ff;
  border-color: #b2ccff;
  color: #1d4ed8;
  font-weight: 600;
}

.mh-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.mh-banner {
  margin: 12px 20px 0;
  padding: 9px 12px;
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.6;
}

.mh-banner.ok { background: #ecfdf3; color: #067647; }
.mh-banner.error { background: #fef3f2; color: #b42318; }
.mh-banner.info { background: #f0f5ff; color: #1d4ed8; }

.mh-body {
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  min-height: 520px;
}

.mh-nav {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 14px 10px;
  border-right: 1px solid var(--mh-line);
  background: var(--mh-soft);
  grid-column: 1;
  grid-row: 1 / 3;
  min-width: 0;
}

.mh-nav-overview {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px 18px;
}

.mh-nav-label {
  margin: 14px 10px 4px;
  font-size: 11px;
  color: var(--mh-faint);
}

.mh-nav-item {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 8px 10px;
  border: none;
  border-radius: 9px;
  background: transparent;
  color: var(--mh-text);
  text-align: left;
  cursor: pointer;
}

.mh-nav-item:hover { background: #eceef2; }
.mh-nav-item.active { background: #eaf0ff; color: #1d4ed8; font-weight: 600; }

.mh-nav-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}

.mh-nav-name,
.mh-nav-sub {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mh-nav-sub {
  font-size: 11px;
  font-weight: 400;
  color: var(--mh-faint);
}

.mh-count {
  font-size: 11px;
  font-weight: 400;
  color: #b45309;
}

.mh-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #d0d5dd;
}

.mh-dot.on { background: #84a5ef; }

.mh-add {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px dashed #cfd4dc;
  border-radius: 9px;
  background: transparent;
  color: var(--mh-muted);
  cursor: pointer;
}

.mh-add:hover { color: var(--mh-text); border-color: #98a2b3; }

.mh-pane {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-width: 0;
  padding: 22px 28px 28px;
  grid-column: 2;
  grid-row: 1;
}

.mh-pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.mh-heading {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.mh-eyebrow { color: var(--mh-muted); font-size: 11px; }

.mh-summary {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px;
  border: 1px solid var(--mh-line);
  border-radius: 12px;
  background: #fafbfe;
  overflow-wrap: anywhere;
}

.mh-summary-metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.mh-metric { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.mh-metric strong { font-size: 12px; font-weight: 500; overflow-wrap: anywhere; }

.mh-connection-status {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--mh-muted);
  font-size: 12px;
}

.mh-connection-status.success,
.mh-feedback.success { color: #067647; }
.mh-connection-status.error,
.mh-feedback.error { color: #b42318; }
.mh-connection-status.pending { color: #1d4ed8; }

.mh-section-title {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: baseline;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--mh-line);
  font-weight: 600;
}

.mh-section-title span { color: var(--mh-muted); font-weight: 400; font-size: 12px; }

.mh-footer {
  grid-column: 2;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 10px;
  padding: 16px 28px;
  border-top: 1px solid var(--mh-line);
  color: var(--mh-muted);
  font-size: 12px;
}

.mh-h {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.mh-sub {
  margin: -10px 0 0;
  color: var(--mh-muted);
  font-size: 12px;
}

.mh-field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.mh-label {
  font-weight: 500;
}

.mh-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.mh-hint {
  font-size: 12px;
  line-height: 1.55;
  color: var(--mh-muted);
}

.mh-input {
  width: 100%;
  box-sizing: border-box;
  padding: 9px 12px;
  border: 1px solid var(--mh-line);
  border-radius: 10px;
  background: var(--mh-soft);
  color: var(--mh-text);
  font-size: 13px;
}

.mh-input:focus {
  outline: none;
  border-color: #84a5ef;
  box-shadow: 0 0 0 3px #eff4ff;
  background: #fff;
}

.mh-input:disabled { opacity: 0.55; }
.mh-input { min-width: 0; }
.mh button:focus-visible { outline: 2px solid var(--mh-accent); outline-offset: 3px; }

[data-testid="hub-advanced-fields"] {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 16px;
  background: var(--mh-soft);
  border: 1px solid var(--mh-line);
  border-radius: 12px;
}

.mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }

.mh-key {
  position: relative;
  display: flex;
}

.mh-key .mh-input { padding-right: 38px; }

.mh-eye {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  display: flex;
  padding: 4px;
  border: none;
  background: none;
  color: var(--mh-faint);
  cursor: pointer;
}

.mh-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--mh-muted);
}

.mh-tag {
  padding: 1px 8px;
  border-radius: 999px;
  background: #eef2f6;
  color: #475467;
}

.mh-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0;
  border: none;
  background: none;
  color: var(--mh-accent);
  font-size: 12px;
  cursor: pointer;
}

.mh-link:disabled { color: var(--mh-faint); cursor: not-allowed; }
.mh-link.danger { color: #d92d20; }

.mh-catalog {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--mh-line);
  border-radius: 12px;
  min-height: 64px;
  max-height: 480px;
  overflow: auto;
}

.mh-model-section {
  padding-top: 18px;
  border-top: 1px solid var(--mh-line);
  gap: 12px;
}

.mh-model-protocol {
  width: 132px;
  flex: 0 0 132px;
  padding: 4px 6px;
  font-size: 11px;
}

.mh-catalog-empty {
  padding: 20px 16px;
  text-align: center;
  color: var(--mh-faint);
  font-size: 12px;
}

.mh-model {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-top: 1px solid #f0f1f4;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.mh-model:first-child { border-top: none; }

.mh-model-id {
  flex: 1 1 180px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
}

.mh-model-kinds {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  flex: 1 1 100%;
}

.mh-kind {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px 8px;
  border: 1px solid var(--mh-line);
  border-radius: 999px;
  background: #fff;
  color: #667085;
  font-size: 11px;
  cursor: pointer;
}

.mh-kind.on {
  border-color: #b2ccff;
  background: #eff4ff;
  color: #1d4ed8;
}

.mh-x {
  display: flex;
  padding: 3px;
  border: none;
  background: none;
  color: var(--mh-faint);
  cursor: pointer;
}

.mh-x:hover { color: #d92d20; }

.mh-note {
  display: flex;
  gap: 6px;
  align-items: flex-start;
  font-size: 12px;
  line-height: 1.55;
  color: var(--mh-muted);
  overflow-wrap: anywhere;
}

.mh-note > svg { flex-shrink: 0; }
.mh-feedback { padding: 10px 12px; border-radius: 8px; background: var(--mh-soft); }
.mh-feedback.success { background: #ecfdf3; }
.mh-feedback.error { background: #fef3f2; }

.mh-presets {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.mh-chip {
  padding: 3px 10px;
  border: 1px solid var(--mh-line);
  border-radius: 999px;
  background: #fff;
  color: #344054;
  font-size: 12px;
  font-family: ui-monospace, Consolas, monospace;
  cursor: pointer;
}

.mh-chip:disabled { opacity: 0.4; cursor: default; }

.mh-deprecated {
  margin-left: 6px;
  padding: 0 6px;
  border-radius: 999px;
  background: #fef0c7;
  color: #b54708;
  font-size: 11px;
  white-space: nowrap;
}

.mh-add-model {
  display: flex;
  gap: 8px;
}

.mh-add-model .mh-btn { white-space: nowrap; }

.mh-empty {
  padding: 28px;
  border: 1px dashed #d0d5dd;
  border-radius: 12px;
  text-align: center;
  color: var(--mh-muted);
}

.mh-uses {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.mh-use-row {
  display: grid;
  grid-template-columns: 110px minmax(100px, 190px) minmax(100px, 1fr) minmax(80px, 140px);
  gap: 8px;
  align-items: center;
  padding: 14px;
  border: 1px solid var(--mh-line);
  border-radius: 12px;
}

.mh-use-spacer {
  display: block;
}

.mh-use-model {
  display: block;
  min-width: 0;
}

.mh-use-deprecated {
  display: inline-block;
  margin: 2px 0 0 0;
}

.mh-use-label {
  font-weight: 500;
}

.mh-use-status { display: block; margin-top: 4px; color: var(--mh-muted); font-size: 11px; font-weight: 400; }

.spin { animation: mh-spin 1s linear infinite; }

@keyframes mh-spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

@media (max-width: 1200px) {
  .mh-body { grid-template-columns: 180px minmax(0, 1fr); }
  .mh-pane { padding: 20px; }
  .mh-use-row { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .mh-use-label { grid-column: 1 / -1; }
  .mh-use-spacer { display: none; }
  .mh-use-row .voice { grid-column: 1 / -1; }
}

@media (max-width: 800px) {
  .mh-body { grid-template-columns: minmax(0, 1fr); }
  .mh-nav { grid-column: 1; grid-row: auto; border-right: 0; border-bottom: 1px solid var(--mh-line); }
  .mh-pane { grid-column: 1; grid-row: auto; }
  .mh-footer { grid-column: 1; padding: 16px 20px; }
  .mh-top { flex-wrap: wrap; gap: 12px; }
  .mh-top-actions { flex-wrap: wrap; }
}

@media (max-width: 480px) {
  .mh-top, .mh-pane { padding: 16px; }
  .mh-top-actions { width: 100%; }
  .mh-save-state { width: 100%; }
  .mh-use-row { grid-template-columns: minmax(0, 1fr); }
  .mh-add-model { flex-wrap: wrap; }
  .mh-model-protocol { width: 100%; flex-basis: 100%; }
  .mh-summary-metrics { grid-template-columns: minmax(0, 1fr); }
}

@media (prefers-reduced-motion: reduce) {
  .spin { animation: none; }
}
</style>
