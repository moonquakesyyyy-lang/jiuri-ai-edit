<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { Plus, Trash2, X } from 'lucide-vue-next';
import type { ChannelItem } from '@/types/channel-hub';

interface HeaderRow {
  id: number;
  name: string;
  value: string;
}

const props = defineProps<{
  open: boolean;
  channel: ChannelItem | null;
  saving?: boolean;
  error?: string;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: {
    key?: string;
    name: string;
    base_url: string;
    api_key?: string;
    clear_api_key?: boolean;
    secret_key?: string;
    clear_secret_key?: boolean;
    headers: Record<string, string>;
    rate_limit: { rps: number | null; max_concurrency: number | null; max_running: number | null };
    enabled: boolean;
  }];
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const name = ref('');
const baseUrl = ref('');
const apiKey = ref('');
const clearApiKey = ref(false);
const secretKey = ref('');
const clearSecretKey = ref(false);
const headerRows = ref<HeaderRow[]>([]);
const rps = ref<string>('');
const maxConcurrency = ref<string>('');
const maxRunning = ref<string>('');
const enabled = ref(true);
const formError = ref('');
let rowSeq = 1;

const isEdit = computed(() => Boolean(props.channel));
const headerCount = computed(() => headerRows.value.filter((r) => r.name.trim()).length);

function hydrateForm() {
  formError.value = '';
  const ch = props.channel;
  name.value = ch?.name ?? '';
  baseUrl.value = ch?.base_url ?? '';
  apiKey.value = '';
  clearApiKey.value = false;
  secretKey.value = '';
  clearSecretKey.value = false;
  rps.value = ch?.rate_limit?.rps != null ? String(ch.rate_limit.rps) : '';
  maxConcurrency.value = ch?.rate_limit?.max_concurrency != null ? String(ch.rate_limit.max_concurrency) : '';
  maxRunning.value = ch?.rate_limit?.max_running != null ? String(ch.rate_limit.max_running) : '';
  enabled.value = ch ? ch.enabled : true;
  headerRows.value = Object.entries(ch?.headers || {}).map(([k, v]) => ({
    id: rowSeq++,
    name: k,
    value: v,
  }));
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

function addHeader(presetName = '', presetValue = '') {
  if (headerRows.value.length >= 32) return;
  if (presetName) {
    const existing = headerRows.value.find((r) => r.name.toLowerCase() === presetName.toLowerCase());
    if (existing) {
      if (!existing.value) existing.value = presetValue;
      return;
    }
  }
  headerRows.value.push({ id: rowSeq++, name: presetName, value: presetValue });
}

function removeHeader(id: number) {
  headerRows.value = headerRows.value.filter((r) => r.id !== id);
}

function toNullableInt(raw: string | number | null | undefined): number | null {
  const s = String(raw ?? '').trim();
  if (!s) return null;
  const n = Number(s);
  return Number.isInteger(n) && n > 0 ? n : null;
}

function handleSubmit() {
  formError.value = '';
  const cleanName = name.value.trim();
  const cleanBase = baseUrl.value.trim();
  if (!cleanName) {
    formError.value = '请填写渠道名称';
    return;
  }
  if (!/^https?:\/\/\S+$/i.test(cleanBase)) {
    formError.value = 'Base URL 必须以 http:// 或 https:// 开头';
    return;
  }
  const headers: Record<string, string> = {};
  for (const row of headerRows.value) {
    const k = row.name.trim();
    if (!k) continue;
    headers[k] = row.value.trim();
  }
  emit('submit', {
    ...(props.channel ? { key: props.channel.key } : {}),
    name: cleanName,
    base_url: cleanBase,
    ...(apiKey.value.trim() ? { api_key: apiKey.value.trim() } : {}),
    ...(clearApiKey.value && !apiKey.value.trim() ? { clear_api_key: true } : {}),
    ...(secretKey.value.trim() ? { secret_key: secretKey.value.trim() } : {}),
    ...(clearSecretKey.value && !secretKey.value.trim() ? { clear_secret_key: true } : {}),
    headers,
    rate_limit: {
      rps: toNullableInt(rps.value),
      max_concurrency: toNullableInt(maxConcurrency.value),
      max_running: toNullableInt(maxRunning.value),
    },
    enabled: enabled.value,
  });
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="ch-native-dialog ch-channel-dialog"
    aria-labelledby="ch-channel-dialog-title"
    data-testid="channel-dialog"
    @close="handleDialogClose"
  >
    <header class="dlg-head">
      <h1 id="ch-channel-dialog-title" class="dlg-title">{{ isEdit ? '编辑渠道' : '新增渠道' }}</h1>
      <button type="button" class="icon-close" aria-label="关闭" @click="emit('close')">
        <X :size="16" />
      </button>
    </header>

    <form class="dlg-form" novalidate @submit.prevent="handleSubmit">
      <div class="dlg-body custom-scroll">
        <div class="field">
          <label for="ch-name">渠道名称 <span class="req">*</span></label>
          <input
            id="ch-name"
            v-model="name"
            class="field-input"
            type="text"
            required
            maxlength="128"
            autofocus
            placeholder="例如：OpenAI 官方渠道 / 主力中转站"
            data-testid="channel-name-input"
          />
        </div>

        <div class="field">
          <label for="ch-base-url">Base URL <span class="req">*</span></label>
          <input
            id="ch-base-url"
            v-model="baseUrl"
            class="field-input mono"
            type="url"
            required
            spellcheck="false"
            placeholder="https://api.example.com"
            data-testid="channel-base-input"
          />
          <span class="field-sub">不带查询参数</span>
        </div>

        <div class="field">
          <div class="label-row">
            <label for="ch-api-key">API Key</label>
            <span v-if="channel?.api_key_set && !clearApiKey" class="key-tag">已配置 {{ channel.api_key_masked }}</span>
            <button
              v-if="channel?.api_key_set"
              type="button"
              class="link-btn"
              @click="clearApiKey = !clearApiKey"
            >
              {{ clearApiKey ? '取消清除' : '清除已存' }}
            </button>
          </div>
          <input
            id="ch-api-key"
            v-model="apiKey"
            class="field-input mono"
            type="password"
            autocomplete="new-password"
            spellcheck="false"
            :placeholder="channel?.api_key_set ? '留空保持原密钥不变，填写即覆盖' : 'API Key'"
            data-testid="channel-apikey-input"
          />
        </div>

        <div class="field">
          <div class="label-row">
            <label for="ch-secret-key">Secret Key <span class="opt">（可选）</span></label>
            <span v-if="channel?.secret_key_set && !clearSecretKey" class="key-tag">已配置 {{ channel.secret_key_masked }}</span>
            <button
              v-if="channel?.secret_key_set"
              type="button"
              class="link-btn"
              @click="clearSecretKey = !clearSecretKey"
            >
              {{ clearSecretKey ? '取消清除' : '清除已存' }}
            </button>
          </div>
          <input
            id="ch-secret-key"
            v-model="secretKey"
            class="field-input mono"
            type="password"
            autocomplete="new-password"
            spellcheck="false"
            :placeholder="channel?.secret_key_set ? '留空保持不变' : 'Secret Key'"
            data-testid="channel-secretkey-input"
          />
          <span class="field-sub">仅 AK/SK 或 JWT 签名协议需要</span>
        </div>

        <section class="sub-card">
          <div class="sub-card-head">
            <span class="sub-card-title">自定义请求头</span>
            <span class="counter">{{ headerCount }}/32</span>
          </div>
          <div class="header-actions">
            <button
              type="button"
              class="pill-btn"
              data-testid="channel-add-ua"
              @click="addHeader('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) JiuriAIEdit/2')"
            >
              添加 User-Agent
            </button>
            <button
              type="button"
              class="pill-btn"
              data-testid="channel-add-header"
              @click="addHeader()"
            >
              <Plus :size="13" />
              <span>添加请求头</span>
            </button>
          </div>
          <div v-if="headerRows.length" class="header-list">
            <div v-for="row in headerRows" :key="row.id" class="header-row">
              <input v-model="row.name" class="field-input mono sm" placeholder="Header 名称" />
              <input v-model="row.value" class="field-input mono sm" placeholder="Header 值" />
              <button type="button" class="icon-del" aria-label="移除请求头" @click="removeHeader(row.id)">
                <Trash2 :size="14" />
              </button>
            </div>
          </div>
        </section>

        <div class="field">
          <span class="group-label">限流 <span class="opt">（留空不限）</span></span>
          <div class="limit-grid">
            <div class="limit-item">
              <label for="ch-rps">每秒请求数 rps</label>
              <input id="ch-rps" v-model="rps" class="field-input" type="number" min="1" max="100000" placeholder="不限" data-testid="channel-rps-input" />
            </div>
            <div class="limit-item">
              <label for="ch-conc">最大同时请求数</label>
              <input id="ch-conc" v-model="maxConcurrency" class="field-input" type="number" min="1" max="100000" placeholder="不限" />
            </div>
            <div class="limit-item">
              <label for="ch-run">最大同时生成数</label>
              <input id="ch-run" v-model="maxRunning" class="field-input" type="number" min="1" max="100000" placeholder="不限" />
            </div>
          </div>
        </div>

        <label class="toggle-row">
          <input v-model="enabled" type="checkbox" class="toggle-input" data-testid="channel-enabled-toggle" />
          <span class="toggle-track" aria-hidden="true" />
          <span class="toggle-label">启用</span>
        </label>

        <p v-if="formError || error" class="error-banner" role="alert">{{ formError || error }}</p>
      </div>

      <footer class="dlg-foot">
        <button type="button" class="btn-ghost" @click="emit('close')">取消</button>
        <button type="submit" class="btn-primary" :disabled="saving" data-testid="channel-submit">
          {{ saving ? '保存中…' : '保存' }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.ch-channel-dialog {
  width: min(92vw, 520px);
}
.dlg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 18px 22px 14px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}
.dlg-title {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: #0f172a;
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
.dlg-form {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
}
.dlg-body {
  display: flex;
  flex-direction: column;
  gap: 15px;
  padding: 18px 22px;
  overflow-y: auto;
  min-height: 0;
  flex: 1;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.field label,
.group-label {
  font-size: 13px;
  font-weight: 550;
  color: #1e293b;
}
.req {
  color: #e11d48;
}
.opt,
.field-sub {
  font-size: 12px;
  font-weight: 400;
  color: #64748b;
}
.label-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.key-tag {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.link-btn {
  margin-left: auto;
  border: none;
  background: transparent;
  color: #c65e23;
  font-size: 12px;
  cursor: pointer;
  padding: 0;
}
.field-input {
  width: 100%;
  height: 38px;
  padding: 0 12px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  border-radius: 10px;
  background: rgba(248, 250, 252, 0.86);
  color: #0f172a;
  font-size: 13px;
  outline: none;
  transition: border-color 0.14s ease, background-color 0.14s ease, box-shadow 0.14s ease;
}
.field-input:focus {
  border-color: var(--brand, #c65e23);
  background: #ffffff;
  box-shadow: 0 0 0 3px rgba(198, 94, 35, 0.12);
}
.field-input.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}
.field-input.sm {
  height: 34px;
  font-size: 12px;
}
.sub-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: rgba(248, 250, 252, 0.72);
}
.sub-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.sub-card-title {
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
}
.counter {
  font-size: 12px;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}
.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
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
  background: #f1f5f9;
  border-color: rgba(15, 23, 42, 0.2);
}
.header-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.header-row {
  display: grid;
  grid-template-columns: 1fr 1.35fr 30px;
  gap: 6px;
  align-items: center;
}
.icon-del {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #94a3b8;
  cursor: pointer;
}
.icon-del:hover {
  background: #fee2e2;
  color: #dc2626;
}
.limit-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 10px;
}
.limit-item {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.limit-item label {
  font-size: 11.5px;
  font-weight: 500;
  color: #64748b;
}
.toggle-row {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  user-select: none;
  width: fit-content;
}
.toggle-input {
  position: absolute;
  opacity: 0;
  width: 1px;
  height: 1px;
}
.toggle-track {
  position: relative;
  width: 38px;
  height: 22px;
  border-radius: 999px;
  background: #cbd5e1;
  transition: background-color 0.16s ease;
}
.toggle-track::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.25);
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
.error-banner {
  margin: 0;
  padding: 9px 12px;
  border-radius: 10px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  font-size: 12.5px;
}
.dlg-foot {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 14px 22px;
  border-top: 1px solid rgba(15, 23, 42, 0.08);
  background: rgba(250, 250, 252, 0.72);
}
.btn-ghost,
.btn-primary {
  height: 36px;
  padding: 0 18px;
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
.btn-ghost:hover {
  background: #f1f5f9;
}
.btn-primary {
  border: none;
  background: #0f172a;
  color: #ffffff;
}
.btn-primary:hover:not(:disabled) {
  background: #1e293b;
}
.btn-primary:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
