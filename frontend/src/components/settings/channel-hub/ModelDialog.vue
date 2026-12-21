<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import {
  Bot,
  Eye,
  Film,
  FlaskConical,
  Image as ImageIcon,
  Info,
  Music,
  Search,
  SlidersHorizontal,
  Tag,
  Type,
  X,
} from 'lucide-vue-next';
import type {
  ChannelItem,
  ChannelModelItem,
  ChannelModelKind,
  ModelCapabilities,
  ModelPricing,
  ModelProbeResult,
  PluginItem,
} from '@/types/channel-hub';
import { channelHubApi } from '@/services/channel-hub-api';
import {
  createDefaultCapabilities,
  createDefaultPricing,
  formatAuthBadge,
  formatPricingPreview,
  IMAGE_OP_LABELS,
  MODEL_KIND_OPTIONS,
  VIDEO_OP_LABELS,
} from './model-templates';
import { resolveVendorMeta, VENDOR_CATALOG } from './vendor-icons';

const props = defineProps<{
  open: boolean;
  channel: ChannelItem | null;
  model: ChannelModelItem | null;
  plugins: PluginItem[];
  saving?: boolean;
  error?: string;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: Partial<ChannelModelItem>];
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const activeTab = ref<'basic' | 'capabilities' | 'pricing'>('basic');

const label = ref('');
const upstreamModel = ref('');
const vendor = ref('');
const hint = ref('');
const tagsText = ref('');
const kind = ref<ChannelModelKind>('video');
const protocolPlugin = ref('');
const protocolVersion = ref('');
const protocolSettings = ref<Record<string, unknown>>({});
const capabilities = ref<ModelCapabilities>(createDefaultCapabilities('video'));
const pricing = ref<ModelPricing>(createDefaultPricing('video'));
const enabled = ref(true);

const protocolSearch = ref('');
const formError = ref('');
const testing = ref(false);
const testResult = ref<ModelProbeResult | null>(null);

const isEdit = computed(() => Boolean(props.model));
const vendorMeta = computed(() => resolveVendorMeta(vendor.value, label.value || upstreamModel.value));

const filteredPlugins = computed(() => {
  if (!kind.value || kind.value === 'agent') return [];
  const q = protocolSearch.value.trim().toLowerCase();
  return props.plugins.filter((p) => {
    if (p.kind !== kind.value) return false;
    if (!q) return true;
    return (
      p.name.toLowerCase().includes(q)
      || p.key.toLowerCase().includes(q)
      || p.vendor.toLowerCase().includes(q)
      || p.path.toLowerCase().includes(q)
    );
  });
});

const selectedPlugin = computed<PluginItem | null>(
  () => props.plugins.find((p) => p.key === protocolPlugin.value) ?? null,
);

const selectedVersionObj = computed(() => {
  const p = selectedPlugin.value;
  if (!p) return null;
  return p.versions.find((v) => v.version === protocolVersion.value) ?? p.versions[0] ?? null;
});

const settingEntries = computed(() => Object.entries(selectedVersionObj.value?.channel_settings || {}));

const previewKindLabel = computed(() => {
  const hit = MODEL_KIND_OPTIONS.find((item) => item.id === kind.value);
  return hit ? `${hit.label}模型` : '待配置模型';
});

const previewTags = computed(() =>
  tagsText.value
    .split(/[,，\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
    .slice(0, 5),
);

const previewPriceText = computed(() => formatPricingPreview(pricing.value, capabilities.value));

const previewParamChips = computed(() => {
  const chips: string[] = [];
  const params = capabilities.value.params || {};
  if (params.ratio?.open && params.ratio.default) chips.push(String(params.ratio.default));
  if (params.resolution?.open && params.resolution.default) chips.push(String(params.resolution.default));
  if (params.duration?.open && params.duration.default) chips.push(`${params.duration.default}s`);
  if (params.audio?.open && params.audio.default) chips.push('含音轨');
  if (params.count?.open && params.count.default) chips.push(`×${params.count.default}`);
  return chips;
});

const statusBadge = computed(() => {
  if (!kind.value || (kind.value !== 'agent' && !protocolPlugin.value)) {
    return { cls: 'pending', text: '待配置' };
  }
  return enabled.value ? { cls: 'online', text: '已上线' } : { cls: 'offline', text: '已停用' };
});

function hydrateForm() {
  activeTab.value = 'basic';
  protocolSearch.value = '';
  formError.value = '';
  testResult.value = null;

  const m = props.model;
  label.value = m?.label ?? '';
  upstreamModel.value = m?.upstream_model ?? '';
  vendor.value = m?.vendor ?? '';
  hint.value = m?.hint ?? '';
  tagsText.value = (m?.tags || []).join(' ');
  kind.value = (m?.kind || 'video') as ChannelModelKind;
  protocolPlugin.value = m?.protocol?.plugin ?? '';
  protocolVersion.value = m?.protocol?.version ?? '';
  protocolSettings.value = JSON.parse(JSON.stringify(m?.protocol?.settings || {}));
  capabilities.value = m?.capabilities && Object.keys(m.capabilities).length
    ? JSON.parse(JSON.stringify(m.capabilities))
    : createDefaultCapabilities(kind.value);
  pricing.value = m?.pricing && Object.keys(m.pricing).length
    ? JSON.parse(JSON.stringify(m.pricing))
    : createDefaultPricing(kind.value);
  enabled.value = m ? m.enabled : true;

  if (!protocolPlugin.value && kind.value && kind.value !== 'agent') {
    const first = props.plugins.find((p) => p.kind === kind.value && p.enabled);
    if (first) selectPlugin(first);
  }
}

watch(
  () => props.open,
  async (val) => {
    const el = dialogRef.value;
    if (val) {
      hydrateForm();
      await nextTick();
      if (el && !el.open) {
        if (typeof el.showModal === 'function') el.showModal();
        else el.setAttribute('open', '');
      }
    } else if (el && el.open) {
      if (typeof el.close === 'function') el.close();
      else el.removeAttribute('open');
    }
  },
  { immediate: true },
);

function handleDialogClose() {
  if (dialogRef.value) dialogRef.value.returnValue = '';
  if (props.open) emit('close');
}

function selectKind(nextKind: Exclude<ChannelModelKind, ''>) {
  if (kind.value === nextKind) return;
  kind.value = nextKind;
  capabilities.value = createDefaultCapabilities(nextKind);
  pricing.value = createDefaultPricing(nextKind);
  if (nextKind === 'agent') {
    protocolPlugin.value = '';
    protocolVersion.value = '';
    protocolSettings.value = {};
    return;
  }
  const cur = selectedPlugin.value;
  if (!cur || cur.kind !== nextKind) {
    const first = props.plugins.find((p) => p.kind === nextKind && p.enabled);
    if (first) selectPlugin(first);
    else {
      protocolPlugin.value = '';
      protocolVersion.value = '';
      protocolSettings.value = {};
    }
  }
}

function selectPlugin(plugin: PluginItem) {
  if (!plugin.enabled) return;
  protocolPlugin.value = plugin.key;
  protocolVersion.value = plugin.latest_version;
  const defaults: Record<string, unknown> = {};
  for (const [k, def] of Object.entries(plugin.channel_settings || {})) {
    if (def.default !== undefined) defaults[k] = def.default;
  }
  protocolSettings.value = defaults;
  if (!vendor.value && plugin.vendor) vendor.value = plugin.vendor;
}

function toggleOp(op: string) {
  const list = [...(capabilities.value.ops || [])];
  const idx = list.indexOf(op);
  if (idx >= 0) {
    if (list.length <= 1) return;
    list.splice(idx, 1);
  } else {
    list.push(op);
  }
  capabilities.value = { ...capabilities.value, ops: list };
}

function ensureRefs() {
  if (!capabilities.value.refs) {
    capabilities.value.refs = {
      image: { on: false, max: 0, max_mb: 10 },
      audio: { on: false, max: 0, max_mb: 15 },
      video: { on: false, max: 0, max_mb: 100 },
    };
  }
  return capabilities.value.refs;
}

function buildPayload(): Partial<ChannelModelItem> {
  return {
    ...(props.model ? { key: props.model.key } : {}),
    channel_key: props.channel?.key || props.model?.channel_key || '',
    label: label.value.trim() || upstreamModel.value.trim(),
    upstream_model: upstreamModel.value.trim(),
    vendor: vendor.value.trim(),
    hint: hint.value.trim(),
    tags: previewTags.value,
    kind: kind.value,
    protocol:
      kind.value && kind.value !== 'agent' && protocolPlugin.value
        ? {
            plugin: protocolPlugin.value,
            version: protocolVersion.value || selectedPlugin.value?.latest_version || '',
            settings: { ...protocolSettings.value },
          }
        : null,
    capabilities: JSON.parse(JSON.stringify(capabilities.value)),
    pricing: JSON.parse(JSON.stringify(pricing.value)),
    enabled: enabled.value,
  };
}

function handleSubmit() {
  formError.value = '';
  if (!upstreamModel.value.trim()) {
    activeTab.value = 'basic';
    formError.value = '请填写上游模型标识';
    return;
  }
  if (!label.value.trim()) {
    label.value = upstreamModel.value.trim();
  }
  if (enabled.value && kind.value && kind.value !== 'agent' && !protocolPlugin.value) {
    activeTab.value = 'basic';
    formError.value = '上线前请先选择一个调用协议插件';
    return;
  }
  emit('submit', buildPayload());
}

async function runModelTest(dryRun: boolean) {
  if (testing.value) return;
  formError.value = '';
  if (!upstreamModel.value.trim()) {
    formError.value = '请先填写上游模型标识再测试';
    return;
  }
  testing.value = true;
  testResult.value = null;
  try {
    testResult.value = await channelHubApi.testModelDraft({
      ...buildPayload(),
      dry_run: dryRun,
    });
  } catch (err) {
    testResult.value = {
      ok: false,
      error: err instanceof Error ? err.message : '测试失败',
      trace: [],
    };
  } finally {
    testing.value = false;
  }
}

const kindIconMap = {
  text: Type,
  image: ImageIcon,
  video: Film,
  audio: Music,
  agent: Bot,
} as const;
</script>

<template>
  <dialog
    ref="dialogRef"
    class="ch-native-dialog ch-model-dialog"
    aria-labelledby="ch-model-dialog-title"
    data-testid="model-dialog"
    @close="handleDialogClose"
  >
    <!-- 顶部栏 -->
    <header class="md-head">
      <div class="md-head-left">
        <span class="vendor-avatar lg" :style="{ background: vendorMeta.bg, color: vendorMeta.fg }">
          {{ vendorMeta.glyph }}
        </span>
        <div class="md-head-meta">
          <div class="md-title-row">
            <h1 id="ch-model-dialog-title" class="md-title">{{ isEdit ? '编辑模型' : '新增模型' }}</h1>
            <span class="state-pill" :class="statusBadge.cls">● {{ statusBadge.text }}</span>
          </div>
          <span class="md-subtitle">
            {{ channel?.name || '当前渠道' }} · {{ upstreamModel || '未填写上游标识' }}
          </span>
        </div>
      </div>
      <button type="button" class="icon-close" aria-label="关闭" @click="emit('close')">
        <X :size="16" />
      </button>
    </header>

    <!-- 三页签导航 -->
    <nav class="md-tabs" aria-label="模型配置页签">
      <button
        type="button"
        class="tab-btn"
        :class="{ active: activeTab === 'basic' }"
        data-testid="model-tab-basic"
        @click="activeTab = 'basic'"
      >
        <Info :size="14" />
        <span>基本信息</span>
      </button>
      <button
        type="button"
        class="tab-btn"
        :class="{ active: activeTab === 'capabilities' }"
        data-testid="model-tab-capabilities"
        @click="activeTab = 'capabilities'"
      >
        <SlidersHorizontal :size="14" />
        <span>能力与参数</span>
      </button>
      <button
        type="button"
        class="tab-btn"
        :class="{ active: activeTab === 'pricing' }"
        data-testid="model-tab-pricing"
        @click="activeTab = 'pricing'"
      >
        <Tag :size="14" />
        <span>成本参考</span>
      </button>
    </nav>

    <!-- 左右双栏主体 -->
    <div class="md-workspace">
      <div class="md-left custom-scroll">
        <!-- 页签 1：基本信息 -->
        <template v-if="activeTab === 'basic'">
          <section class="sec-block">
            <h2 class="sec-title">模型身份</h2>
            <div class="two-col">
              <div class="field">
                <label for="md-label">展示名称 <span class="req">*</span></label>
                <input
                  id="md-label"
                  v-model="label"
                  class="field-input"
                  type="text"
                  required
                  autofocus
                  placeholder="例如：seed-audio-1.0"
                  data-testid="model-label-input"
                />
              </div>
              <div class="field">
                <label for="md-upstream">上游模型标识 <span class="req">*</span></label>
                <input
                  id="md-upstream"
                  v-model="upstreamModel"
                  class="field-input mono"
                  type="text"
                  required
                  spellcheck="false"
                  placeholder="实际传给接口的 model ID"
                  data-testid="model-upstream-input"
                />
              </div>
            </div>

            <div class="two-col">
              <div class="field">
                <label for="md-vendor">模型 Logo</label>
                <select id="md-vendor" v-model="vendor" class="field-input" data-testid="model-vendor-select">
                  <option value="">自动识别（按首字兜底）</option>
                  <option v-for="v in VENDOR_CATALOG" :key="v.slug" :value="v.slug">
                    {{ v.label }}
                  </option>
                </select>
              </div>
              <div class="field">
                <label for="md-tags">展示标签（空格分隔，最多 5 个）</label>
                <input id="md-tags" v-model="tagsText" class="field-input" placeholder="例如：推荐 原生有声" />
              </div>
            </div>
          </section>

          <section class="sec-block">
            <h2 class="sec-title">能力与协议</h2>

            <div class="field">
              <span class="sub-label">模型能力 <span class="req">*</span></span>
              <div class="kind-row" role="radiogroup" aria-label="模型能力">
                <button
                  v-for="opt in MODEL_KIND_OPTIONS"
                  :key="opt.id"
                  type="button"
                  class="kind-pill"
                  :class="{ active: kind === opt.id }"
                  :data-testid="`model-kind-${opt.id}`"
                  @click="selectKind(opt.id)"
                >
                  <component :is="kindIconMap[opt.id]" :size="16" />
                  <span>{{ opt.label }}</span>
                </button>
              </div>
            </div>

            <div v-if="kind === 'agent'" class="agent-box">
              Agent 模型由内置 LLM 网关直接以 Bearer 令牌调用该渠道的 OpenAI 兼容对话接口，无需单独绑定协议插件。
            </div>

            <div v-else class="field">
              <span class="sub-label">调用协议 <span class="req">*</span></span>
              <div class="search-wrap">
                <Search :size="14" class="search-ico" />
                <input
                  v-model="protocolSearch"
                  class="search-input"
                  placeholder="搜索协议名称、厂商或请求路径"
                  data-testid="protocol-search-input"
                />
              </div>

              <div class="proto-split">
                <!-- 左：协议列表 -->
                <div class="proto-list custom-scroll">
                  <button
                    v-for="p in filteredPlugins"
                    :key="p.key"
                    type="button"
                    class="proto-item"
                    :class="{ selected: protocolPlugin === p.key, disabled: !p.enabled }"
                    :disabled="!p.enabled"
                    :data-testid="`protocol-option-${p.key}`"
                    @click="selectPlugin(p)"
                  >
                    <div class="proto-item-top">
                      <span class="proto-name">{{ p.name }}</span>
                      <span class="proto-vendor">{{ p.vendor || p.key }}</span>
                      <span class="mode-tag">{{ p.mode === 'async' ? '异步' : '同步' }}</span>
                    </div>
                    <div class="proto-path">{{ p.method }} {{ p.path || '—' }}</div>
                    <span v-if="!p.enabled" class="disabled-note">插件已停用，不可选</span>
                  </button>
                  <div v-if="!filteredPlugins.length" class="proto-empty">当前能力下没有匹配的协议插件</div>
                </div>

                <!-- 右：协议详情与版本锁定 -->
                <div class="proto-detail">
                  <template v-if="selectedPlugin && selectedVersionObj">
                    <div class="pd-head">
                      <strong>{{ selectedPlugin.name }}</strong>
                      <span class="pd-key">{{ selectedPlugin.key }}</span>
                    </div>
                    <p class="pd-desc">{{ selectedVersionObj.description || selectedPlugin.description }}</p>
                    <div class="pd-badges">
                      <span class="pd-badge auth">{{ formatAuthBadge(selectedVersionObj.auth) }}</span>
                      <span class="pd-badge">{{ selectedVersionObj.mode === 'async' ? '异步轮询' : '同步直返' }}</span>
                      <span v-if="selectedVersionObj.path" class="pd-badge mono">
                        {{ selectedVersionObj.method }} {{ selectedVersionObj.path }}
                      </span>
                    </div>

                    <div class="field pd-ver">
                      <label for="md-plugin-ver">版本</label>
                      <select id="md-plugin-ver" v-model="protocolVersion" class="field-input sm" data-testid="protocol-version-select">
                        <option v-for="(v, idx) in selectedPlugin.versions" :key="v.version" :value="v.version">
                          v{{ v.version }}{{ idx === 0 ? '（最新）' : '' }}
                        </option>
                      </select>
                      <span class="field-sub">保存后固定版本</span>
                    </div>

                    <div v-if="settingEntries.length" class="pd-settings">
                      <div v-for="[sk, sdef] in settingEntries" :key="sk" class="field">
                        <label :for="`pset-${sk}`">{{ sdef.label }}</label>
                        <select
                          v-if="sdef.type === 'enum'"
                          :id="`pset-${sk}`"
                          v-model="protocolSettings[sk]"
                          class="field-input sm"
                        >
                          <option v-for="opt in sdef.options || []" :key="String(opt)" :value="opt">
                            {{ opt }}
                          </option>
                        </select>
                        <label v-else-if="sdef.type === 'boolean'" class="inline-check">
                          <input v-model="protocolSettings[sk]" type="checkbox" />
                          <span>{{ sdef.description || sdef.label }}</span>
                        </label>
                        <input
                          v-else
                          :id="`pset-${sk}`"
                          v-model="protocolSettings[sk]"
                          class="field-input sm"
                          :type="sdef.type === 'number' ? 'number' : 'text'"
                        />
                      </div>
                    </div>
                  </template>
                  <div v-else class="proto-empty">请在左侧选择一个调用协议</div>
                </div>
              </div>
            </div>
          </section>
        </template>

        <!-- 页签 2：能力与参数 -->
        <template v-else-if="activeTab === 'capabilities'">
          <section v-if="kind === 'video' || kind === 'image'" class="sec-block">
            <h2 class="sec-title">支持的生成方式</h2>
            <div class="chip-row">
              <button
                v-for="(lbl, opKey) in (kind === 'video' ? VIDEO_OP_LABELS : IMAGE_OP_LABELS)"
                :key="opKey"
                type="button"
                class="opt-chip"
                :class="{ active: (capabilities.ops || []).includes(opKey) }"
                @click="toggleOp(opKey)"
              >
                {{ lbl }}
              </button>
            </div>
          </section>

          <section v-if="kind === 'video' || kind === 'image' || kind === 'audio'" class="sec-block">
            <h2 class="sec-title">参考素材上限</h2>
            <div class="refs-grid">
              <div v-for="rk in (['image', 'audio', 'video'] as const)" :key="rk" class="ref-card">
                <label class="inline-check">
                  <input v-model="ensureRefs()[rk]!.on" type="checkbox" />
                  <strong>{{ rk === 'image' ? '参考图片' : rk === 'audio' ? '参考音频' : '参考视频' }}</strong>
                </label>
                <div v-if="ensureRefs()[rk]?.on" class="ref-nums">
                  <label>最多 <input v-model.number="ensureRefs()[rk]!.max" type="number" min="1" max="20" class="mini-num" /> 个</label>
                  <label>单文件 ≤ <input v-model.number="ensureRefs()[rk]!.max_mb" type="number" min="1" max="500" class="mini-num" /> MB</label>
                </div>
              </div>
            </div>
          </section>

          <section v-if="kind === 'text' || kind === 'agent'" class="sec-block">
            <h2 class="sec-title">上下文与多模态</h2>
            <div class="two-col">
              <div class="field">
                <label>上下文窗口（Tokens）</label>
                <input
                  :value="capabilities.context?.window ?? 128000"
                  type="number"
                  class="field-input"
                  @input="capabilities.context = { ...(capabilities.context || {}), window: Number(($event.target as HTMLInputElement).value) || 128000 }"
                />
              </div>
              <div class="field">
                <label>最大输出（Tokens）</label>
                <input
                  :value="capabilities.context?.output ?? 8192"
                  type="number"
                  class="field-input"
                  @input="capabilities.context = { ...(capabilities.context || {}), output: Number(($event.target as HTMLInputElement).value) || 8192 }"
                />
              </div>
            </div>
            <div class="chip-row">
              <label class="inline-check">
                <input v-model="capabilities.vision" type="checkbox" />
                <span>支持看图（Vision）</span>
              </label>
              <label class="inline-check">
                <input v-model="capabilities.video" type="checkbox" />
                <span>支持直接理解视频画面</span>
              </label>
            </div>
          </section>

          <section v-if="capabilities.params && Object.keys(capabilities.params).length" class="sec-block">
            <h2 class="sec-title">创作端开放参数</h2>
            <div class="param-list">
              <div v-for="(pdef, pkey) in capabilities.params" :key="pkey" class="param-row">
                <div class="param-head">
                  <label class="inline-check">
                    <input v-model="pdef.open" type="checkbox" />
                    <strong>{{ pdef.label }}</strong>
                    <span class="pd-key">{{ pkey }}</span>
                  </label>
                </div>
                <div v-if="pdef.type === 'number'" class="param-controls three">
                  <label>最小 <input v-model.number="pdef.min" type="number" class="mini-num" /></label>
                  <label>最大 <input v-model.number="pdef.max" type="number" class="mini-num" /></label>
                  <label>默认 <input v-model.number="pdef.default" type="number" class="mini-num" /></label>
                </div>
                <div v-else-if="pdef.type === 'enum'" class="param-controls">
                  <label class="param-inline">
                    默认值
                    <select v-model="pdef.default" class="field-input sm w-auto">
                      <option v-for="opt in pdef.options || []" :key="String(opt)" :value="opt">{{ opt }}</option>
                    </select>
                  </label>
                  <span class="opts-preview">可选：{{ (pdef.options || []).join(' / ') }}</span>
                </div>
                <div v-else-if="pdef.type === 'boolean'" class="param-controls">
                  <label class="inline-check">
                    <input v-model="pdef.default" type="checkbox" />
                    <span>默认开启</span>
                  </label>
                </div>
              </div>
            </div>
          </section>
        </template>

        <!-- 页签 3：成本参考（可选） -->
        <template v-else>
          <section class="sec-block">
            <h2 class="sec-title">单价与本地成本核算（可选）</h2>
            <div class="two-col">
              <div class="field">
                <label for="pr-billing">计费方式</label>
                <select id="pr-billing" v-model="pricing.billing" class="field-input">
                  <option value="per_call">按次计费</option>
                  <option value="per_second">按视频时长（秒）</option>
                  <option value="token">按百万 Token</option>
                </select>
              </div>
              <div class="field">
                <label for="pr-currency">计价单位</label>
                <select id="pr-currency" v-model="pricing.currency" class="field-input">
                  <option value="CNY">人民币（¥）</option>
                  <option value="PTS">平台积分</option>
                </select>
              </div>
            </div>

            <div v-if="pricing.billing === 'per_call'" class="field">
              <label>单次预估花费</label>
              <input v-model.number="pricing.unit" type="number" step="0.01" min="0" class="field-input" placeholder="0 表示不估算" />
            </div>
            <div v-else-if="pricing.billing === 'per_second'" class="field">
              <label>每秒预估花费</label>
              <input v-model.number="pricing.per_second" type="number" step="0.01" min="0" class="field-input" placeholder="例如 0.35" />
            </div>
            <div v-else class="two-col">
              <div class="field">
                <label>输入单价（每百万 Token）</label>
                <input v-model.number="pricing.token_in" type="number" step="0.01" min="0" class="field-input" />
              </div>
              <div class="field">
                <label>输出单价（每百万 Token）</label>
                <input v-model.number="pricing.token_out" type="number" step="0.01" min="0" class="field-input" />
              </div>
            </div>
          </section>
        </template>

        <!-- 测试模型追踪输出 -->
        <section v-if="testResult" class="probe-card" :class="{ ok: testResult.ok, fail: !testResult.ok }" data-testid="model-probe-result">
          <div class="probe-head">
            <strong>{{ testResult.ok ? '✓ 测试通过' : '✕ 测试失败' }}</strong>
            <span v-if="testResult.latency_ms != null" class="probe-ms">{{ testResult.latency_ms }}ms</span>
          </div>
          <p class="probe-msg">{{ testResult.ok ? (testResult.note || '请求构造与响应校验通过') : testResult.error }}</p>
          <pre v-if="testResult.trace?.length" class="probe-trace">{{ JSON.stringify(testResult.trace, null, 2) }}</pre>
        </section>

        <p v-if="formError || error" class="error-banner" role="alert">{{ formError || error }}</p>
      </div>

      <!-- 右栏：实时创作端预览 -->
      <aside class="md-preview">
        <div class="preview-title">
          <Eye :size="14" />
          <span>创作端预览 · 模型选择器</span>
        </div>

        <div class="preview-card">
          <div class="preview-group-label">{{ previewKindLabel }}</div>
          <div class="preview-option">
            <span class="vendor-avatar" :style="{ background: vendorMeta.bg, color: vendorMeta.fg }">
              {{ vendorMeta.glyph }}
            </span>
            <div class="preview-info">
              <strong class="preview-name">{{ label || upstreamModel || '未命名模型' }}</strong>
              <div v-if="previewTags.length" class="preview-tags">
                <span v-for="t in previewTags" :key="t" class="mini-tag">{{ t }}</span>
              </div>
            </div>
            <span class="preview-price">{{ previewPriceText }}</span>
          </div>
          <div v-if="previewParamChips.length" class="preview-params">
            <span v-for="c in previewParamChips" :key="c" class="param-chip">{{ c }}</span>
          </div>
        </div>

        <div class="preview-protocol-summary">
          <div class="sum-row">
            <span>所属渠道</span>
            <strong>{{ channel?.name || '—' }}</strong>
          </div>
          <div class="sum-row">
            <span>绑定协议</span>
            <strong>{{ kind === 'agent' ? '内置 LLM 网关' : (selectedPlugin?.name || '待选择') }}</strong>
          </div>
          <div v-if="selectedVersionObj" class="sum-row">
            <span>锁定版本</span>
            <strong class="mono">v{{ selectedVersionObj.version }}</strong>
          </div>
        </div>
      </aside>
    </div>

    <!-- 底栏 -->
    <footer class="md-foot">
      <label class="toggle-row">
        <input v-model="enabled" type="checkbox" class="toggle-input" data-testid="model-enabled-toggle" />
        <span class="toggle-track" aria-hidden="true" />
        <span class="toggle-label">{{ enabled ? '已上线' : '已停用' }}</span>
      </label>

      <div class="foot-actions">
        <button
          type="button"
          class="btn-test"
          :disabled="testing"
          data-testid="model-test-dry"
          @click="runModelTest(true)"
        >
          <FlaskConical :size="14" />
          <span>{{ testing ? '测试中…' : '沙箱预检' }}</span>
        </button>
        <button
          type="button"
          class="btn-test real"
          :disabled="testing"
          data-testid="model-test-live"
          @click="runModelTest(false)"
        >
          <span>实发探测</span>
        </button>
        <button type="button" class="btn-ghost" @click="emit('close')">取消</button>
        <button type="button" class="btn-primary" :disabled="saving" data-testid="model-submit" @click="handleSubmit">
          {{ saving ? '保存中…' : '保存' }}
        </button>
      </div>
    </footer>
  </dialog>
</template>

<style scoped>
.ch-model-dialog {
  width: min(94vw, 1060px);
  height: min(88svh, 760px);
}
.md-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 22px 12px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}
.md-head-left {
  display: flex;
  align-items: center;
  gap: 12px;
}
.vendor-avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  font-size: 13px;
  font-weight: 700;
  flex-shrink: 0;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.12);
}
.vendor-avatar.lg {
  width: 38px;
  height: 38px;
  border-radius: 12px;
  font-size: 15px;
}
.md-head-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.md-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.md-title {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: #0f172a;
}
.md-subtitle {
  font-size: 12px;
  color: #64748b;
}
.state-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
}
.state-pill.online {
  background: #dcfce7;
  color: #15803d;
}
.state-pill.pending {
  background: #fef3c7;
  color: #b45309;
}
.state-pill.offline {
  background: #f1f5f9;
  color: #64748b;
}
.icon-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: #64748b;
  cursor: pointer;
}
.icon-close:hover {
  background: rgba(15, 23, 42, 0.06);
  color: #0f172a;
}
.md-tabs {
  display: flex;
  gap: 6px;
  padding: 0 22px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
  background: rgba(250, 250, 252, 0.6);
}
.tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 42px;
  padding: 0 12px;
  border: none;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: #64748b;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
}
.tab-btn.active {
  color: #0f172a;
  border-bottom-color: #0f172a;
}
.md-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 310px;
  min-height: 0;
  flex: 1;
}
.md-left {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 18px 22px;
  overflow-y: auto;
  border-right: 1px solid rgba(15, 23, 42, 0.08);
}
.sec-block {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.sec-title {
  margin: 0;
  font-size: 13px;
  font-weight: 650;
  color: #0f172a;
}
.two-col {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.field label,
.sub-label {
  font-size: 12.5px;
  font-weight: 550;
  color: #334155;
}
.req {
  color: #e11d48;
}
.field-sub {
  font-size: 11.5px;
  color: #64748b;
}
.field-input {
  width: 100%;
  height: 36px;
  padding: 0 11px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  border-radius: 10px;
  background: #f8fafc;
  color: #0f172a;
  font-size: 13px;
  outline: none;
}
.field-input:focus {
  border-color: var(--brand, #c65e23);
  background: #ffffff;
  box-shadow: 0 0 0 3px rgba(198, 94, 35, 0.12);
}
.field-input.mono,
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
}
.field-input.sm {
  height: 32px;
  font-size: 12px;
}
.field-input.w-auto {
  width: auto;
  min-width: 110px;
}
.kind-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.kind-pill {
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 68px;
  height: 54px;
  padding: 0 12px;
  border-radius: 14px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #f8fafc;
  color: #475569;
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
}
.kind-pill.active {
  border-color: #0f172a;
  background: #0f172a;
  color: #ffffff;
}
.agent-box {
  padding: 12px 14px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  color: #475569;
  font-size: 12.5px;
  line-height: 1.6;
}
.search-wrap {
  position: relative;
  display: flex;
  align-items: center;
}
.search-ico {
  position: absolute;
  left: 11px;
  color: #94a3b8;
  pointer-events: none;
}
.search-input {
  width: 100%;
  height: 34px;
  padding: 0 12px 0 32px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #f8fafc;
  font-size: 12.5px;
  outline: none;
}
.proto-split {
  display: grid;
  grid-template-columns: 1.08fr 1fr;
  gap: 10px;
  min-height: 230px;
}
.proto-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 280px;
  overflow-y: auto;
  padding-right: 4px;
}
.proto-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  text-align: left;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.09);
  background: #ffffff;
  cursor: pointer;
}
.proto-item:hover:not(:disabled) {
  border-color: rgba(15, 23, 42, 0.22);
  background: #f8fafc;
}
.proto-item.selected {
  border-color: #0f172a;
  background: #f1f5f9;
  box-shadow: 0 0 0 1px #0f172a inset;
}
.proto-item.disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.proto-item-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.proto-name {
  font-size: 12.5px;
  font-weight: 600;
  color: #0f172a;
  flex: 1;
}
.proto-vendor {
  font-size: 11px;
  color: #64748b;
}
.mode-tag {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #334155;
}
.proto-path {
  font-size: 11.5px;
  color: #64748b;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.disabled-note {
  font-size: 11px;
  color: #dc2626;
}
.proto-detail {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.09);
  background: #f8fafc;
}
.pd-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: #0f172a;
}
.pd-key {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 6px;
  background: #e2e8f0;
  color: #475569;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.pd-desc {
  margin: 0;
  font-size: 12px;
  color: #475569;
  line-height: 1.5;
}
.pd-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.pd-badge {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 6px;
  background: #e2e8f0;
  color: #334155;
}
.pd-badge.auth {
  background: #dbeafe;
  color: #1d4ed8;
}
.pd-settings {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid rgba(15, 23, 42, 0.08);
}
.proto-empty {
  padding: 24px 12px;
  text-align: center;
  color: #94a3b8;
  font-size: 12.5px;
}
.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.opt-chip {
  height: 32px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #334155;
  font-size: 12.5px;
  cursor: pointer;
}
.opt-chip.active {
  background: #0f172a;
  border-color: #0f172a;
  color: #ffffff;
}
.refs-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 10px;
}
.ref-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.09);
  background: #f8fafc;
  font-size: 12px;
}
.ref-nums {
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: #475569;
}
.mini-num {
  width: 60px;
  height: 26px;
  padding: 0 6px;
  border-radius: 6px;
  border: 1px solid rgba(15, 23, 42, 0.14);
  background: #ffffff;
  font-size: 12px;
}
.inline-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: #1e293b;
  cursor: pointer;
}
.param-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.param-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: #f8fafc;
}
.param-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
  color: #475569;
}
.param-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.opts-preview {
  font-size: 11.5px;
  color: #64748b;
}
.md-preview {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px;
  background: rgba(248, 250, 252, 0.72);
}
.preview-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: #64748b;
}
.preview-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border-radius: 16px;
  border: 1px solid rgba(15, 23, 42, 0.09);
  background: #ffffff;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
}
.preview-group-label {
  font-size: 11px;
  color: #64748b;
}
.preview-option {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border-radius: 10px;
  background: #f8fafc;
}
.preview-info {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.preview-name {
  font-size: 13px;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.preview-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.mini-tag {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #fff7ed;
  color: #c2410c;
}
.preview-price {
  font-size: 11.5px;
  font-weight: 600;
  color: #475569;
  white-space: nowrap;
}
.preview-params {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.param-chip {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #334155;
}
.preview-protocol-summary {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.07);
  background: #ffffff;
}
.sum-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: #64748b;
}
.sum-row strong {
  color: #0f172a;
  font-weight: 600;
}
.probe-card {
  padding: 12px;
  border-radius: 12px;
  border: 1px solid;
  font-size: 12.5px;
}
.probe-card.ok {
  background: #f0fdf4;
  border-color: #bbf7d0;
  color: #166534;
}
.probe-card.fail {
  background: #fef2f2;
  border-color: #fecaca;
  color: #991b1b;
}
.probe-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.probe-ms {
  font-size: 11.5px;
  opacity: 0.75;
}
.probe-msg {
  margin: 6px 0 0;
}
.probe-trace {
  margin: 8px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.05);
  color: #1e293b;
  font-size: 11px;
  max-height: 150px;
  overflow: auto;
}
.error-banner {
  margin: 0;
  padding: 9px 12px;
  border-radius: 10px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  font-size: 12.5px;
}
.md-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 22px;
  border-top: 1px solid rgba(15, 23, 42, 0.08);
  background: rgba(250, 250, 252, 0.8);
}
.foot-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.toggle-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
}
.toggle-input {
  position: absolute;
  opacity: 0;
  width: 1px;
  height: 1px;
}
.toggle-track {
  position: relative;
  width: 36px;
  height: 20px;
  border-radius: 999px;
  background: #cbd5e1;
  transition: background-color 0.16s ease;
}
.toggle-track::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #ffffff;
  transition: transform 0.16s ease;
}
.toggle-input:checked + .toggle-track {
  background: #0f172a;
}
.toggle-input:checked + .toggle-track::after {
  transform: translateX(16px);
}
.toggle-label {
  font-size: 13px;
  font-weight: 550;
  color: #0f172a;
}
.btn-test,
.btn-ghost,
.btn-primary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 15px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
}
.btn-test {
  border: 1px solid rgba(15, 23, 42, 0.14);
  background: #ffffff;
  color: #0f172a;
}
.btn-test:hover:not(:disabled) {
  background: #f1f5f9;
}
.btn-test.real {
  border-color: rgba(198, 94, 35, 0.35);
  color: #c65e23;
}
.btn-ghost {
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #475569;
}
.btn-primary {
  border: none;
  background: #0f172a;
  color: #ffffff;
}
.btn-primary:disabled,
.btn-test:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
@media (max-width: 900px) {
  .md-workspace {
    grid-template-columns: 1fr;
  }
  .md-preview {
    display: none;
  }
}
</style>
