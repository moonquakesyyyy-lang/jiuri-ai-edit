<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import {
  Blocks,
  Copy,
  Download,
  Edit3,
  KeyRound,
  Layers,
  Plus,
  RefreshCw,
  Route,
  Search,
  Server,
  Trash2,
  Upload,
} from 'lucide-vue-next';
import { channelHubApi } from '@/services/channel-hub-api';
import { useAppStore } from '@/stores/app-state';
import type {
  ChannelAssignment,
  ChannelHubState,
  ChannelItem,
  ChannelModelItem,
  PluginItem,
} from '@/types/channel-hub';
import ChannelDialog from './channel-hub/ChannelDialog.vue';
import ModelDialog from './channel-hub/ModelDialog.vue';
import PluginUploadDialog from './channel-hub/PluginUploadDialog.vue';
import PullModelsDialog from './channel-hub/PullModelsDialog.vue';
import { formatAuthBadge, formatPricingPreview, MODEL_KIND_OPTIONS } from './channel-hub/model-templates';
import { resolveVendorMeta } from './channel-hub/vendor-icons';

const appStore = useAppStore();

const state = ref<ChannelHubState | null>(null);
const loading = ref(false);
const loadError = ref('');
const activeSection = ref<'channels' | 'plugins' | 'assignments'>('channels');

const selectedChannelKey = ref('');
const channelSearch = ref('');
const channelStatusFilter = ref<'all' | 'enabled' | 'disabled'>('all');

const modelSearch = ref('');
const modelKindFilter = ref('all');
const modelStatusFilter = ref('all');
const pluginSearch = ref('');
const pluginKindFilter = ref('all');

// 弹窗状态
const channelDialogOpen = ref(false);
const editingChannel = ref<ChannelItem | null>(null);
const channelSaving = ref(false);
const channelDialogError = ref('');

const modelDialogOpen = ref(false);
const editingModel = ref<ChannelModelItem | null>(null);
const modelSaving = ref(false);
const modelDialogError = ref('');

const pullDialogOpen = ref(false);
const pluginUploadOpen = ref(false);

const assignmentsDraft = ref<Record<string, ChannelAssignment>>({});
const assignmentsSaving = ref(false);

const channels = computed(() => state.value?.channels ?? []);
const models = computed(() => state.value?.models ?? []);
const plugins = computed(() => state.value?.plugins ?? []);
const uses = computed(() => state.value?.uses ?? []);

const filteredChannels = computed(() => {
  const q = channelSearch.value.trim().toLowerCase();
  return channels.value.filter((c) => {
    if (channelStatusFilter.value === 'enabled' && !c.enabled) return false;
    if (channelStatusFilter.value === 'disabled' && c.enabled) return false;
    if (!q) return true;
    return c.name.toLowerCase().includes(q) || c.base_url.toLowerCase().includes(q) || c.key.toLowerCase().includes(q);
  });
});

const activeChannel = computed<ChannelItem | null>(() => {
  if (!channels.value.length) return null;
  return channels.value.find((c) => c.key === selectedChannelKey.value) ?? channels.value[0];
});

const activeChannelModels = computed(() => {
  const ch = activeChannel.value;
  if (!ch) return [];
  const q = modelSearch.value.trim().toLowerCase();
  return models.value.filter((m) => {
    if (m.channel_key !== ch.key) return false;
    if (modelKindFilter.value !== 'all' && m.kind !== modelKindFilter.value) return false;
    if (modelStatusFilter.value !== 'all' && m.status !== modelStatusFilter.value) return false;
    if (!q) return true;
    return m.label.toLowerCase().includes(q) || m.upstream_model.toLowerCase().includes(q);
  });
});

const filteredPlugins = computed(() => {
  const q = pluginSearch.value.trim().toLowerCase();
  return plugins.value.filter((p) => {
    if (pluginKindFilter.value !== 'all' && p.kind !== pluginKindFilter.value) return false;
    if (!q) return true;
    return (
      p.name.toLowerCase().includes(q)
      || p.key.toLowerCase().includes(q)
      || p.vendor.toLowerCase().includes(q)
      || p.path.toLowerCase().includes(q)
    );
  });
});

const pluginNameByKey = computed(() => new Map(plugins.value.map((p) => [p.key, p.name])));
const channelByKey = computed(() => new Map(channels.value.map((c) => [c.key, c])));

function kindLabel(kind: string): string {
  const hit = MODEL_KIND_OPTIONS.find((k) => k.id === kind);
  return hit ? hit.label : '待配置';
}

function syncAssignmentsFromState(next: ChannelHubState) {
  assignmentsDraft.value = JSON.parse(JSON.stringify(next.assignments || {}));
}

function applyState(next: ChannelHubState) {
  state.value = next;
  syncAssignmentsFromState(next);
  if (next.saved_channel) {
    selectedChannelKey.value = next.saved_channel;
  } else if (!selectedChannelKey.value || !next.channels.some((c) => c.key === selectedChannelKey.value)) {
    selectedChannelKey.value = next.channels[0]?.key || '';
  }
}

async function loadState() {
  loading.value = true;
  loadError.value = '';
  try {
    applyState(await channelHubApi.getState());
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : '读取模型与渠道配置失败';
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  void loadState();
});

function openCreateChannel() {
  editingChannel.value = null;
  channelDialogError.value = '';
  channelDialogOpen.value = true;
}

function openEditChannel(ch: ChannelItem) {
  editingChannel.value = ch;
  channelDialogError.value = '';
  channelDialogOpen.value = true;
}

async function handleSaveChannel(payload: any) {
  channelSaving.value = true;
  channelDialogError.value = '';
  try {
    const next = editingChannel.value
      ? await channelHubApi.updateChannel(editingChannel.value.key, payload)
      : await channelHubApi.createChannel(payload);
    applyState(next);
    channelDialogOpen.value = false;
    appStore.addToast({ type: 'success', title: editingChannel.value ? '渠道已更新' : '渠道已创建' });
  } catch (err) {
    channelDialogError.value = err instanceof Error ? err.message : '保存渠道失败';
  } finally {
    channelSaving.value = false;
  }
}

async function handleDeleteChannel(ch: ChannelItem) {
  try {
    const next = await channelHubApi.deleteChannel(ch.key, ch.model_count > 0);
    applyState(next);
    appStore.addToast({ type: 'success', title: `已删除渠道「${ch.name}」` });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '删除渠道失败', message: err instanceof Error ? err.message : '' });
  }
}

function openCreateModel() {
  if (!activeChannel.value) return;
  editingModel.value = null;
  modelDialogError.value = '';
  modelDialogOpen.value = true;
}

function openEditModel(m: ChannelModelItem) {
  editingModel.value = m;
  modelDialogError.value = '';
  modelDialogOpen.value = true;
}

async function handleSaveModel(payload: Partial<ChannelModelItem>) {
  modelSaving.value = true;
  modelDialogError.value = '';
  try {
    const next = editingModel.value
      ? await channelHubApi.updateModel(editingModel.value.key, payload)
      : await channelHubApi.createModel(payload);
    applyState(next);
    modelDialogOpen.value = false;
    appStore.addToast({ type: 'success', title: editingModel.value ? '模型已保存' : '模型已添加' });
  } catch (err) {
    modelDialogError.value = err instanceof Error ? err.message : '保存模型失败';
  } finally {
    modelSaving.value = false;
  }
}

async function handleToggleModelOnline(m: ChannelModelItem) {
  try {
    const next = await channelHubApi.updateModel(m.key, { enabled: !m.enabled });
    applyState(next);
  } catch (err) {
    appStore.addToast({ type: 'error', title: '无法切换上线状态', message: err instanceof Error ? err.message : '' });
  }
}

async function handleDuplicateModel(m: ChannelModelItem) {
  try {
    const copyPayload: Partial<ChannelModelItem> = {
      channel_key: m.channel_key,
      upstream_model: m.upstream_model,
      label: `${m.label} 副本`,
      vendor: m.vendor,
      hint: m.hint,
      tags: [...m.tags],
      kind: m.kind,
      protocol: m.protocol ? JSON.parse(JSON.stringify(m.protocol)) : null,
      capabilities: JSON.parse(JSON.stringify(m.capabilities)),
      pricing: JSON.parse(JSON.stringify(m.pricing)),
      enabled: false,
    };
    applyState(await channelHubApi.createModel(copyPayload));
    appStore.addToast({ type: 'success', title: '已复制模型副本' });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '复制失败', message: err instanceof Error ? err.message : '' });
  }
}

async function handleDeleteModel(m: ChannelModelItem) {
  try {
    applyState(await channelHubApi.deleteModel(m.key));
    appStore.addToast({ type: 'success', title: `已删除模型「${m.label}」` });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '删除失败', message: err instanceof Error ? err.message : '' });
  }
}

async function handleTogglePlugin(p: PluginItem) {
  try {
    applyState(await channelHubApi.togglePlugin(p.key, !p.enabled));
  } catch (err) {
    appStore.addToast({ type: 'error', title: '更新插件状态失败', message: err instanceof Error ? err.message : '' });
  }
}

async function handleDeletePlugin(p: PluginItem) {
  try {
    applyState(await channelHubApi.deletePlugin(p.key));
    appStore.addToast({ type: 'success', title: `已删除自定义插件「${p.name}」` });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '无法删除插件', message: err instanceof Error ? err.message : '' });
  }
}

function modelsForUse(useId: string): ChannelModelItem[] {
  return models.value.filter((m) => {
    if (!m.enabled) return false;
    if (useId === 'chat' || useId === 'vision') return m.kind === 'agent' || m.kind === 'text';
    if (useId === 'image') return m.kind === 'image';
    if (useId === 'tts') return m.kind === 'audio';
    if (useId.startsWith('video_')) return m.kind === 'video';
    return true;
  });
}

function onAssignmentModelChange(useId: string, modelKey: string) {
  const m = models.value.find((item) => item.key === modelKey);
  assignmentsDraft.value[useId] = {
    ...(assignmentsDraft.value[useId] || {}),
    channel_key: m?.channel_key || '',
    model_key: modelKey,
  };
}

async function saveAssignments() {
  assignmentsSaving.value = true;
  try {
    applyState(await channelHubApi.updateAssignments(assignmentsDraft.value));
    appStore.addToast({ type: 'success', title: '默认用途映射已保存并同步' });
  } catch (err) {
    appStore.addToast({ type: 'error', title: '保存失败', message: err instanceof Error ? err.message : '' });
  } finally {
    assignmentsSaving.value = false;
  }
}
</script>

<template>
  <section class="ch-hub glass-panel" data-testid="channel-hub-panel">
    <!-- 顶部切换栏 -->
    <header class="hub-top">
      <div class="seg-tabs" role="tablist">
        <button
          type="button"
          class="seg-btn"
          :class="{ active: activeSection === 'channels' }"
          data-testid="hub-tab-channels"
          @click="activeSection = 'channels'"
        >
          <Server :size="14" />
          <span>渠道与模型</span>
          <span class="seg-count">{{ channels.length }}</span>
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ active: activeSection === 'plugins' }"
          data-testid="hub-tab-plugins"
          @click="activeSection = 'plugins'"
        >
          <Blocks :size="14" />
          <span>协议插件</span>
          <span class="seg-count">{{ plugins.length }}</span>
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ active: activeSection === 'assignments' }"
          data-testid="hub-tab-assignments"
          @click="activeSection = 'assignments'"
        >
          <Route :size="14" />
          <span>默认用途</span>
        </button>
      </div>

      <div class="hub-top-right">
        <span
          v-if="state?.runtime"
          class="sandbox-pill"
          :class="{ ready: state.runtime.ready }"
          :title="state.runtime.ready ? `JS 插件沙箱就绪 (${state.runtime.node_version || 'Node'})` : state.runtime.error"
        >
          ● {{ state.runtime.ready ? `JS 沙箱就绪 (${state.runtime.node_version || 'Node'})` : 'JS 沙箱不可用' }}
        </span>
        <button type="button" class="icon-btn" title="刷新" :disabled="loading" @click="loadState">
          <RefreshCw :size="14" :class="{ spin: loading }" />
        </button>
      </div>
    </header>

    <div v-if="loadError" class="load-error">
      <span>{{ loadError }}</span>
      <button type="button" class="pill-btn" @click="loadState">重试</button>
    </div>

    <!-- 视图 1：左渠道 · 右模型主从台 -->
    <div v-else-if="activeSection === 'channels'" class="master-detail">
      <!-- 左侧渠道栏 -->
      <aside class="channel-rail">
        <div class="rail-head">
          <span class="rail-title">渠道 <em>{{ channels.length }}</em></span>
          <button type="button" class="btn-add-sm" data-testid="hub-add-channel" @click="openCreateChannel">
            <Plus :size="14" />
            <span>新增渠道</span>
          </button>
        </div>

        <div class="rail-filters">
          <div class="search-wrap">
            <Search :size="13" class="search-ico" />
            <input v-model="channelSearch" class="search-input" placeholder="搜索渠道" />
          </div>
          <select v-model="channelStatusFilter" class="compact-select" aria-label="渠道状态筛选">
            <option value="all">全部状态</option>
            <option value="enabled">已启用</option>
            <option value="disabled">已停用</option>
          </select>
        </div>

        <div class="rail-list custom-scroll">
          <button
            v-for="ch in filteredChannels"
            :key="ch.key"
            type="button"
            class="channel-card"
            :class="{ active: activeChannel?.key === ch.key }"
            :data-testid="`channel-item-${ch.key}`"
            @click="selectedChannelKey = ch.key"
          >
            <div class="ch-card-top">
              <strong class="ch-name">{{ ch.name }}</strong>
              <span class="ch-dot" :class="{ on: ch.enabled }" />
            </div>
            <div class="ch-card-meta">
              <span>{{ ch.model_count }} 个模型</span>
              <span>{{ ch.enabled ? '已启用' : '已停用' }}</span>
            </div>
          </button>
          <div v-if="!filteredChannels.length" class="empty-rail">
            <Server :size="24" class="empty-ico" />
            <p>还没有渠道</p>
            <button type="button" class="pill-btn" @click="openCreateChannel">新增渠道</button>
          </div>
        </div>
      </aside>

      <!-- 右侧：渠道头 + 模型管理表 -->
      <div class="detail-pane">
        <template v-if="activeChannel">
          <div class="ch-banner">
            <div class="ch-banner-info">
              <div class="ch-banner-title">
                <h2>{{ activeChannel.name }}</h2>
                <span class="status-tag" :class="{ on: activeChannel.enabled }">
                  ● {{ activeChannel.enabled ? '已启用' : '已停用' }}
                </span>
              </div>
              <div class="ch-banner-sub">
                <span class="mono">{{ activeChannel.base_url }}</span>
                <span class="meta-chip">
                  <KeyRound :size="12" />
                  {{ activeChannel.api_key_set ? `Key 已配置 (${activeChannel.api_key_masked})` : '未配置 Key' }}
                </span>
                <span v-if="activeChannel.secret_key_set" class="meta-chip">Secret Key 已配置</span>
                <span v-if="Object.keys(activeChannel.headers || {}).length" class="meta-chip">
                  {{ Object.keys(activeChannel.headers).length }} 条请求头
                </span>
                <span v-if="activeChannel.rate_limit?.rps" class="meta-chip">
                  {{ activeChannel.rate_limit.rps }} rps
                </span>
              </div>
            </div>

            <div class="ch-banner-actions">
              <button type="button" class="pill-btn" data-testid="hub-edit-channel" @click="openEditChannel(activeChannel)">
                <Edit3 :size="13" />
                <span>编辑渠道</span>
              </button>
              <button
                type="button"
                class="pill-btn danger"
                data-testid="hub-delete-channel"
                @click="handleDeleteChannel(activeChannel)"
              >
                <Trash2 :size="13" />
              </button>
            </div>
          </div>

          <div class="models-head">
            <div class="models-title-row">
              <h3>模型管理 <em>{{ activeChannelModels.length }}</em></h3>
              <div class="models-cta">
                <button type="button" class="pill-btn" data-testid="hub-pull-models" @click="pullDialogOpen = true">
                  <Download :size="13" />
                  <span>拉取模型</span>
                </button>
                <button type="button" class="btn-primary-sm" data-testid="hub-add-model" @click="openCreateModel">
                  <Plus :size="14" />
                  <span>新增模型</span>
                </button>
              </div>
            </div>

            <div class="models-filters">
              <div class="search-wrap flex-1">
                <Search :size="13" class="search-ico" />
                <input v-model="modelSearch" class="search-input" placeholder="搜索模型名称或上游标识" />
              </div>
              <select v-model="modelKindFilter" class="compact-select" aria-label="能力筛选">
                <option value="all">全部能力</option>
                <option v-for="k in MODEL_KIND_OPTIONS" :key="k.id" :value="k.id">{{ k.label }}</option>
              </select>
              <select v-model="modelStatusFilter" class="compact-select" aria-label="模型状态筛选">
                <option value="all">全部状态</option>
                <option value="online">已上线</option>
                <option value="pending_config">待配置</option>
                <option value="disabled">已停用</option>
              </select>
            </div>
          </div>

          <div class="table-wrap custom-scroll">
            <table v-if="activeChannelModels.length" class="model-table">
              <thead>
                <tr>
                  <th>模型</th>
                  <th>能力</th>
                  <th>调用协议</th>
                  <th>成本参考</th>
                  <th>状态</th>
                  <th class="col-act">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="m in activeChannelModels" :key="m.key" :data-testid="`model-row-${m.key}`">
                  <td>
                    <div class="m-cell">
                      <span
                        class="vendor-dot"
                        :style="{ background: resolveVendorMeta(m.vendor, m.label).bg, color: '#fff' }"
                      >
                        {{ resolveVendorMeta(m.vendor, m.label).glyph }}
                      </span>
                      <div class="m-names">
                        <strong>{{ m.label }}</strong>
                        <span class="mono">{{ m.upstream_model }}</span>
                      </div>
                    </div>
                  </td>
                  <td>
                    <span class="kind-badge" :class="m.kind || 'pending'">{{ kindLabel(m.kind) }}</span>
                  </td>
                  <td>
                    <template v-if="m.kind === 'agent'">
                      <span class="proto-txt">内置 LLM 网关</span>
                    </template>
                    <template v-else-if="m.protocol?.plugin">
                      <div class="proto-cell">
                        <span class="proto-txt">{{ pluginNameByKey.get(m.protocol.plugin) || m.protocol.plugin }}</span>
                        <span class="ver-mini">v{{ m.protocol.version }}</span>
                      </div>
                    </template>
                    <span v-else class="pending-txt">待配置</span>
                  </td>
                  <td class="price-cell">{{ formatPricingPreview(m.pricing, m.capabilities) }}</td>
                  <td>
                    <button
                      type="button"
                      class="state-toggle"
                      :class="m.status"
                      :title="m.enable_issues.join('；') || '点击切换上线/停用'"
                      @click="handleToggleModelOnline(m)"
                    >
                      {{ m.status === 'online' ? '● 已上线' : m.status === 'pending_config' ? '待配置' : '已停用' }}
                    </button>
                  </td>
                  <td class="col-act">
                    <button type="button" class="act-btn" title="编辑模型" :data-testid="`edit-model-${m.key}`" @click="openEditModel(m)">
                      <Edit3 :size="13" />
                    </button>
                    <button type="button" class="act-btn" title="复制模型" @click="handleDuplicateModel(m)">
                      <Copy :size="13" />
                    </button>
                    <button type="button" class="act-btn danger" title="删除模型" @click="handleDeleteModel(m)">
                      <Trash2 :size="13" />
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>

            <div v-else class="empty-models">
              <Layers :size="28" class="empty-ico" />
              <p>当前渠道下还没有模型</p>
              <div class="empty-btns">
                <button type="button" class="btn-primary-sm" @click="pullDialogOpen = true">拉取模型</button>
                <button type="button" class="pill-btn" @click="openCreateModel">手动新增模型</button>
              </div>
            </div>
          </div>
        </template>

        <div v-else class="empty-models">
          <Server :size="32" class="empty-ico" />
          <p>先新增一个渠道，再拉取或添加模型</p>
          <button type="button" class="btn-primary-sm" @click="openCreateChannel">新增渠道</button>
        </div>
      </div>
    </div>

    <!-- 视图 2：协议插件库 -->
    <div v-else-if="activeSection === 'plugins'" class="plugins-pane">
      <div class="plugins-bar">
        <div class="search-wrap flex-1">
          <Search :size="14" class="search-ico" />
          <input v-model="pluginSearch" class="search-input" placeholder="搜索内置或自定义协议插件（名称 / 厂商 / 路径）" />
        </div>
        <select v-model="pluginKindFilter" class="compact-select" aria-label="插件能力筛选">
          <option value="all">全部能力</option>
          <option value="text">文本</option>
          <option value="image">图片</option>
          <option value="video">视频</option>
          <option value="audio">音频</option>
        </select>
        <button type="button" class="btn-primary-sm" data-testid="hub-upload-plugin" @click="pluginUploadOpen = true">
          <Upload :size="14" />
          <span>导入 JS 插件</span>
        </button>
      </div>

      <div class="plugin-grid custom-scroll">
        <article v-for="p in filteredPlugins" :key="p.key" class="plugin-card" :class="{ disabled: !p.enabled }">
          <div class="pc-head">
            <span class="vendor-dot" :style="{ background: resolveVendorMeta(p.vendor, p.name).bg, color: '#fff' }">
              {{ resolveVendorMeta(p.vendor, p.name).glyph }}
            </span>
            <div class="pc-title-wrap">
              <strong>{{ p.name }}</strong>
              <span class="mono">{{ p.key }} · v{{ p.latest_version }}</span>
            </div>
            <span class="origin-tag" :class="{ builtin: p.builtin }">{{ p.builtin ? '内置' : '自定义' }}</span>
          </div>
          <p class="pc-desc">{{ p.description || '—' }}</p>
          <div class="pc-tags">
            <span class="kind-badge" :class="p.kind">{{ kindLabel(p.kind) }}</span>
            <span class="meta-chip">{{ p.mode === 'async' ? '异步' : '同步' }}</span>
            <span class="meta-chip">{{ formatAuthBadge(p.auth) }}</span>
            <span v-if="p.path" class="meta-chip mono">{{ p.method }} {{ p.path }}</span>
          </div>
          <div class="pc-foot">
            <span class="usage-txt">{{ p.model_count || 0 }} 个模型在用</span>
            <div class="pc-btns">
              <button type="button" class="pill-btn sm" @click="handleTogglePlugin(p)">
                {{ p.enabled ? '停用' : '启用' }}
              </button>
              <button v-if="!p.builtin" type="button" class="act-btn danger" title="删除自定义插件" @click="handleDeletePlugin(p)">
                <Trash2 :size="13" />
              </button>
            </div>
          </div>
        </article>
      </div>
    </div>

    <!-- 视图 3：默认用途映射（向后兼容旧工作流） -->
    <div v-else class="assign-pane">
      <div class="assign-list">
        <div v-for="u in uses" :key="u.id" class="assign-row">
          <span class="assign-label">{{ u.label }}</span>
          <select
            class="field-select"
            :value="assignmentsDraft[u.id]?.model_key || ''"
            @change="onAssignmentModelChange(u.id, ($event.target as HTMLSelectElement).value)"
          >
            <option value="">暂不指定</option>
            <option v-for="m in modelsForUse(u.id)" :key="m.key" :value="m.key">
              {{ m.label }}（{{ channelByKey.get(m.channel_key)?.name || m.channel_key }}）
            </option>
          </select>
          <input
            v-if="u.id === 'tts'"
            v-model="(assignmentsDraft[u.id] ||= { channel_key: '', model_key: '', voice: '' }).voice"
            class="voice-input"
            placeholder="默认音色（如 Cherry）"
          />
        </div>
      </div>
      <div class="assign-foot">
        <button type="button" class="btn-primary-sm" :disabled="assignmentsSaving" @click="saveAssignments">
          {{ assignmentsSaving ? '保存中…' : '保存默认映射' }}
        </button>
      </div>
    </div>

    <!-- 原生 <dialog> 弹窗组 -->
    <ChannelDialog
      :open="channelDialogOpen"
      :channel="editingChannel"
      :saving="channelSaving"
      :error="channelDialogError"
      @close="channelDialogOpen = false"
      @submit="handleSaveChannel"
    />

    <ModelDialog
      :open="modelDialogOpen"
      :channel="activeChannel"
      :model="editingModel"
      :plugins="plugins"
      :saving="modelSaving"
      :error="modelDialogError"
      @close="modelDialogOpen = false"
      @submit="handleSaveModel"
    />

    <PullModelsDialog
      :open="pullDialogOpen"
      :channel="activeChannel"
      @close="pullDialogOpen = false"
      @imported="(info) => { void loadState(); appStore.addToast({ type: 'success', title: `已导入 ${info.createdCount} 个模型` }); }"
      @manual-add="openCreateModel"
    />

    <PluginUploadDialog
      :open="pluginUploadOpen"
      @close="pluginUploadOpen = false"
      @uploaded="(info) => { void loadState(); appStore.addToast({ type: 'success', title: `插件 ${info.key} v${info.version} 已导入` }); }"
    />
  </section>
</template>

<style scoped>
.ch-hub {
  display: flex;
  flex-direction: column;
  border-radius: 18px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: #ffffff;
  overflow: hidden;
}
.hub-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
  background: rgba(250, 250, 252, 0.85);
}
.seg-tabs {
  display: inline-flex;
  padding: 3px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.05);
  gap: 2px;
}
.seg-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 14px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: #64748b;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
}
.seg-btn.active {
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.08);
}
.seg-count {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.07);
  color: #475569;
  font-variant-numeric: tabular-nums;
}
.hub-top-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
.sandbox-pill {
  font-size: 11.5px;
  padding: 4px 10px;
  border-radius: 999px;
  background: #fef2f2;
  color: #b91c1c;
}
.sandbox-pill.ready {
  background: #f0fdf4;
  color: #15803d;
}
.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #ffffff;
  color: #475569;
  cursor: pointer;
}
.master-detail {
  display: grid;
  grid-template-columns: 264px minmax(0, 1fr);
  min-height: 520px;
}
.channel-rail {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px;
  border-right: 1px solid rgba(15, 23, 42, 0.08);
  background: #fafafa;
}
.rail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.rail-title {
  font-size: 13px;
  font-weight: 650;
  color: #0f172a;
}
.rail-title em {
  font-style: normal;
  color: #64748b;
  font-weight: 500;
  margin-left: 4px;
}
.btn-add-sm,
.btn-primary-sm {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 12px;
  border-radius: 999px;
  border: none;
  background: #0f172a;
  color: #ffffff;
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
}
.btn-add-sm:hover,
.btn-primary-sm:hover {
  background: #1e293b;
}
.rail-filters {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.search-wrap {
  position: relative;
  display: flex;
  align-items: center;
}
.search-ico {
  position: absolute;
  left: 10px;
  color: #94a3b8;
  pointer-events: none;
}
.search-input {
  width: 100%;
  height: 32px;
  padding: 0 10px 0 28px;
  border-radius: 9px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #ffffff;
  font-size: 12.5px;
  color: #0f172a;
  outline: none;
}
.compact-select {
  height: 32px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #ffffff;
  font-size: 12.5px;
  color: #334155;
}
.rail-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow-y: auto;
  flex: 1;
}
.channel-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.07);
  background: #ffffff;
  text-align: left;
  cursor: pointer;
}
.channel-card:hover {
  border-color: rgba(15, 23, 42, 0.16);
}
.channel-card.active {
  border-color: #0f172a;
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.08);
}
.ch-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ch-name {
  font-size: 13px;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ch-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #cbd5e1;
  flex-shrink: 0;
}
.ch-dot.on {
  background: #16a34a;
}
.ch-card-meta {
  display: flex;
  justify-content: space-between;
  font-size: 11.5px;
  color: #64748b;
}
.detail-pane {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.ch-banner {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}
.ch-banner-title {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ch-banner-title h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: #0f172a;
}
.status-tag {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #64748b;
}
.status-tag.on {
  background: #dcfce7;
  color: #15803d;
}
.ch-banner-sub {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  font-size: 12px;
  color: #64748b;
}
.meta-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
  font-size: 11.5px;
}
.ch-banner-actions {
  display: flex;
  gap: 6px;
}
.pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #334155;
  font-size: 12px;
  cursor: pointer;
}
.pill-btn:hover {
  background: #f8fafc;
}
.pill-btn.danger:hover {
  border-color: #fecaca;
  background: #fef2f2;
  color: #dc2626;
}
.pill-btn.sm {
  height: 26px;
  padding: 0 10px;
  font-size: 11.5px;
}
.models-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 20px 10px;
}
.models-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.models-title-row h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: #0f172a;
}
.models-title-row em {
  font-style: normal;
  color: #64748b;
  font-weight: 500;
  margin-left: 4px;
}
.models-cta,
.models-filters {
  display: flex;
  align-items: center;
  gap: 8px;
}
.flex-1 {
  flex: 1;
}
.table-wrap {
  flex: 1;
  overflow: auto;
  padding: 0 20px 16px;
}
.model-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.model-table th {
  text-align: left;
  padding: 8px 10px;
  font-size: 11.5px;
  font-weight: 600;
  color: #64748b;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}
.model-table td {
  padding: 10px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.06);
  vertical-align: middle;
}
.model-table tr:hover td {
  background: #f8fafc;
}
.m-cell {
  display: flex;
  align-items: center;
  gap: 10px;
}
.vendor-dot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  font-size: 11.5px;
  font-weight: 700;
  flex-shrink: 0;
}
.m-names {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.m-names strong {
  color: #0f172a;
  font-size: 13px;
}
.m-names .mono {
  font-size: 11px;
  color: #64748b;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.kind-badge {
  display: inline-flex;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: #f1f5f9;
  color: #334155;
}
.kind-badge.video { background: #eff6ff; color: #1d4ed8; }
.kind-badge.image { background: #faf5ff; color: #7e22ce; }
.kind-badge.audio { background: #fff7ed; color: #c2410c; }
.kind-badge.agent { background: #ecfdf5; color: #047857; }
.kind-badge.pending { background: #fef3c7; color: #b45309; }
.proto-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}
.proto-txt {
  color: #1e293b;
}
.ver-mini {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 6px;
  background: #f1f5f9;
  color: #64748b;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.pending-txt {
  color: #b45309;
  font-size: 12px;
}
.price-cell {
  color: #475569;
  font-variant-numeric: tabular-nums;
}
.state-toggle {
  border: none;
  border-radius: 999px;
  padding: 3px 9px;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.state-toggle.online { background: #dcfce7; color: #15803d; }
.state-toggle.disabled { background: #f1f5f9; color: #64748b; }
.state-toggle.pending_config,
.state-toggle.unavailable { background: #fef3c7; color: #b45309; }
.col-act {
  white-space: nowrap;
  text-align: right;
}
.act-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #64748b;
  cursor: pointer;
}
.act-btn:hover {
  background: #e2e8f0;
  color: #0f172a;
}
.act-btn.danger:hover {
  background: #fee2e2;
  color: #dc2626;
}
.empty-rail,
.empty-models {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 40px 16px;
  color: #64748b;
  font-size: 13px;
}
.empty-ico {
  color: #94a3b8;
}
.empty-btns {
  display: flex;
  gap: 8px;
}
.plugins-pane {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 20px;
}
.plugins-bar {
  display: flex;
  align-items: center;
  gap: 8px;
}
.plugin-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
  max-height: 520px;
  overflow-y: auto;
}
.plugin-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px;
  border-radius: 14px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: #ffffff;
}
.plugin-card.disabled {
  opacity: 0.6;
}
.pc-head {
  display: flex;
  align-items: center;
  gap: 10px;
}
.pc-title-wrap {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.pc-title-wrap strong {
  font-size: 13px;
  color: #0f172a;
}
.pc-title-wrap .mono {
  font-size: 11px;
  color: #64748b;
}
.origin-tag {
  font-size: 10.5px;
  padding: 2px 7px;
  border-radius: 999px;
  background: #fff7ed;
  color: #c2410c;
}
.origin-tag.builtin {
  background: #f1f5f9;
  color: #475569;
}
.pc-desc {
  margin: 0;
  font-size: 12px;
  color: #475569;
  line-height: 1.5;
  min-height: 36px;
}
.pc-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.pc-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 8px;
  border-top: 1px solid rgba(15, 23, 42, 0.06);
}
.usage-txt {
  font-size: 11.5px;
  color: #64748b;
}
.pc-btns {
  display: flex;
  align-items: center;
  gap: 4px;
}
.assign-pane {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 20px;
}
.assign-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.assign-row {
  display: grid;
  grid-template-columns: 150px minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
}
.assign-label {
  font-size: 13px;
  font-weight: 550;
  color: #1e293b;
}
.field-select,
.voice-input {
  height: 36px;
  padding: 0 11px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #f8fafc;
  font-size: 13px;
  color: #0f172a;
}
.assign-foot {
  display: flex;
  justify-content: flex-end;
}
.load-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px;
  color: #b91c1c;
  font-size: 13px;
}
.spin {
  animation: spin 1s linear infinite;
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
@media (max-width: 860px) {
  .master-detail {
    grid-template-columns: 1fr;
  }
  .channel-rail {
    border-right: none;
    border-bottom: 1px solid rgba(15, 23, 42, 0.08);
  }
}
</style>
