<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { RefreshCw, Search, X } from 'lucide-vue-next';
import type { ChannelItem, PulledModelCandidate } from '@/types/channel-hub';
import { channelHubApi } from '@/services/channel-hub-api';

const props = defineProps<{
  open: boolean;
  channel: ChannelItem | null;
}>();

const emit = defineEmits<{
  close: [];
  imported: [payload: { createdCount: number; skippedCount: number }];
  manualAdd: [];
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const loading = ref(false);
const importing = ref(false);
const error = ref('');
const query = ref('');
const items = ref<PulledModelCandidate[]>([]);
const selected = ref<Set<string>>(new Set());

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  if (!q) return items.value;
  return items.value.filter((item) => item.id.toLowerCase().includes(q));
});

const newSelectedCount = computed(() => items.value.filter((i) => !i.exists && selected.value.has(i.id)).length);
const existsSelectedCount = computed(() => items.value.filter((i) => i.exists && selected.value.has(i.id)).length);

async function loadList() {
  if (!props.channel) return;
  loading.value = true;
  error.value = '';
  items.value = [];
  selected.value = new Set();
  try {
    const res = await channelHubApi.pullModels(props.channel.key);
    if (!res.ok) {
      error.value = res.error || '拉取模型列表失败';
      return;
    }
    items.value = res.models;
    selected.value = new Set(res.models.map((m) => m.id));
  } catch (err) {
    error.value = err instanceof Error ? err.message : '拉取模型列表失败';
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.open,
  async (val) => {
    const el = dialogRef.value;
    if (val) {
      query.value = '';
      await nextTick();
      if (el && !el.open) {
        if (typeof el.showModal === 'function') el.showModal();
        else el.setAttribute('open', '');
      }
      void loadList();
    } else if (el && el.open) {
      if (typeof el.close === 'function') el.close();
      else el.removeAttribute('open');
    }
  },
  { immediate: true },
);

function toggle(id: string) {
  const next = new Set(selected.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  selected.value = next;
}

function selectAll() {
  selected.value = new Set(filtered.value.map((i) => i.id));
}

function clearAll() {
  selected.value = new Set();
}

async function confirmImport() {
  if (!props.channel || importing.value || newSelectedCount.value === 0) return;
  importing.value = true;
  error.value = '';
  try {
    const ids = items.value.filter((i) => !i.exists && selected.value.has(i.id)).map((i) => i.id);
    const res = await channelHubApi.importModels(props.channel.key, ids);
    emit('imported', { createdCount: res.created.length, skippedCount: res.skipped.length });
    emit('close');
  } catch (err) {
    error.value = err instanceof Error ? err.message : '导入失败';
  } finally {
    importing.value = false;
  }
}

function handleDialogClose() {
  if (dialogRef.value) dialogRef.value.returnValue = '';
  if (props.open) emit('close');
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="ch-native-dialog ch-pull-dialog"
    aria-labelledby="ch-pull-title"
    data-testid="pull-models-dialog"
    @close="handleDialogClose"
  >
    <header class="dlg-head">
      <div>
        <h1 id="ch-pull-title" class="dlg-title">选择要导入的模型</h1>
        <span class="dlg-sub">{{ channel?.name }} · 共 {{ items.length }} 个上游模型</span>
      </div>
      <button type="button" class="icon-close" aria-label="关闭" @click="emit('close')">
        <X :size="16" />
      </button>
    </header>

    <div class="dlg-body custom-scroll">
      <div class="toolbar">
        <div class="search-wrap">
          <Search :size="14" class="search-ico" />
          <input v-model="query" class="search-input" placeholder="按模型标识过滤…" />
        </div>
        <button type="button" class="pill-btn" @click="selectAll">全选</button>
        <button type="button" class="pill-btn" @click="clearAll">取消全选</button>
        <button type="button" class="pill-btn" :disabled="loading" @click="loadList">
          <RefreshCw :size="13" :class="{ spin: loading }" />
          <span>重试</span>
        </button>
      </div>

      <div v-if="loading" class="state-box">正在向上游请求 /v1/models 列表…</div>
      <div v-else-if="error" class="error-box">
        <p>{{ error }}</p>
        <button type="button" class="pill-btn" @click="emit('close'); emit('manualAdd')">改用手动新增模型</button>
      </div>
      <div v-else-if="!filtered.length" class="state-box">没有匹配的模型</div>
      <div v-else class="chip-grid">
        <button
          v-for="item in filtered"
          :key="item.id"
          type="button"
          class="model-chip"
          :class="{ checked: selected.has(item.id), exists: item.exists }"
          @click="toggle(item.id)"
        >
          <span class="chip-id">{{ item.id }}</span>
          <span v-if="item.exists" class="exists-tag">已存在</span>
        </button>
      </div>
    </div>

    <footer class="dlg-foot">
      <span class="foot-summary">
        将导入 <strong>{{ newSelectedCount }}</strong> 个新模型{{ existsSelectedCount ? `（另有 ${existsSelectedCount} 个已存在将跳过）` : '' }}
      </span>
      <div class="foot-btns">
        <button type="button" class="btn-ghost" @click="emit('close')">取消</button>
        <button
          type="button"
          class="btn-primary"
          :disabled="importing || newSelectedCount === 0"
          data-testid="pull-confirm-import"
          @click="confirmImport"
        >
          {{ importing ? '导入中…' : '确认导入' }}
        </button>
      </div>
    </footer>
  </dialog>
</template>

<style scoped>
.ch-pull-dialog {
  width: min(92vw, 680px);
  height: min(80svh, 580px);
}
.dlg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 22px 12px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}
.dlg-title {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
}
.dlg-sub {
  font-size: 12px;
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
.dlg-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 22px;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
}
.search-wrap {
  position: relative;
  flex: 1;
  display: flex;
  align-items: center;
}
.search-ico {
  position: absolute;
  left: 10px;
  color: #94a3b8;
}
.search-input {
  width: 100%;
  height: 34px;
  padding: 0 10px 0 30px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #f8fafc;
  font-size: 12.5px;
}
.pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 32px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #334155;
  font-size: 12px;
  cursor: pointer;
}
.chip-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.model-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 11px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.model-chip.checked {
  border-color: #0f172a;
  background: #f1f5f9;
}
.chip-id {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: #0f172a;
}
.exists-tag {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #64748b;
}
.state-box,
.error-box {
  padding: 28px 16px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
}
.error-box {
  color: #b91c1c;
  background: #fef2f2;
  border-radius: 12px;
}
.dlg-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 22px;
  border-top: 1px solid rgba(15, 23, 42, 0.08);
  background: rgba(250, 250, 252, 0.8);
}
.foot-summary {
  font-size: 12.5px;
  color: #475569;
}
.foot-btns {
  display: flex;
  gap: 8px;
}
.btn-ghost,
.btn-primary {
  height: 36px;
  padding: 0 16px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
}
.btn-ghost {
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #334155;
}
.btn-primary {
  border: none;
  background: #0f172a;
  color: #ffffff;
}
.btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.spin {
  animation: spin 1s linear infinite;
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
</style>
