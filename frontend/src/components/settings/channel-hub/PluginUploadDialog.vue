<script setup lang="ts">
import { nextTick, ref, watch } from 'vue';
import { CheckCircle2, FileCode2, Upload, X } from 'lucide-vue-next';
import type { PluginInspectResult } from '@/types/channel-hub';
import { channelHubApi } from '@/services/channel-hub-api';

const props = defineProps<{
  open: boolean;
}>();

const emit = defineEmits<{
  close: [];
  uploaded: [info: { key: string; version: string }];
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const code = ref('');
const inspecting = ref(false);
const uploading = ref(false);
const inspectResult = ref<PluginInspectResult | null>(null);
const error = ref('');

watch(
  () => props.open,
  async (val) => {
    const el = dialogRef.value;
    if (val) {
      code.value = '';
      inspectResult.value = null;
      error.value = '';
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

async function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  code.value = await file.text();
  input.value = '';
  await runInspect();
}

async function runInspect() {
  if (!code.value.trim()) return;
  inspecting.value = true;
  error.value = '';
  try {
    inspectResult.value = await channelHubApi.inspectPlugin(code.value);
  } catch (err) {
    error.value = err instanceof Error ? err.message : '沙箱预检失败';
  } finally {
    inspecting.value = false;
  }
}

async function submitUpload() {
  if (!code.value.trim() || uploading.value) return;
  uploading.value = true;
  error.value = '';
  try {
    const res = await channelHubApi.uploadPlugin(code.value);
    emit('uploaded', { key: res.key, version: res.version });
    emit('close');
  } catch (err) {
    error.value = err instanceof Error ? err.message : '插件上传失败';
  } finally {
    uploading.value = false;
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
    class="ch-native-dialog ch-plugin-dialog"
    aria-labelledby="ch-plugin-title"
    data-testid="plugin-upload-dialog"
    @close="handleDialogClose"
  >
    <header class="dlg-head">
      <div class="head-title">
        <FileCode2 :size="18" />
        <h1 id="ch-plugin-title" class="dlg-title">导入 JS 协议插件（apiVersion: 1）</h1>
      </div>
      <button type="button" class="icon-close" aria-label="关闭" @click="emit('close')">
        <X :size="16" />
      </button>
    </header>

    <div class="dlg-body custom-scroll">
      <div class="upload-bar">
        <label class="file-btn">
          <Upload :size="14" />
          <span>选择 .js 插件文件</span>
          <input type="file" accept=".js,.cjs,text/javascript" hidden @change="onFileChange" />
        </label>
        <button type="button" class="pill-btn" :disabled="inspecting || !code.trim()" @click="runInspect">
          {{ inspecting ? '静态清单检查中…' : '静态清单检查' }}
        </button>
      </div>

      <p class="inspect-note">静态清单检查（未执行插件代码）</p>

      <textarea
        v-model="code"
        class="code-area"
        spellcheck="false"
        placeholder="粘贴符合 apiVersion: 1 契约的 CommonJS 插件代码（module.exports = { meta, buildSubmitRequest, parseSubmitResponse, ... }）"
        data-testid="plugin-code-textarea"
      />

      <div v-if="inspectResult" class="inspect-box" :class="{ ok: inspectResult.ok, fail: !inspectResult.ok }">
        <template v-if="inspectResult.ok && inspectResult.meta">
          <div class="inspect-head">
            <CheckCircle2 :size="15" />
            <strong>静态清单检查通过：{{ inspectResult.meta.name }}（{{ inspectResult.meta.key }}）</strong>
          </div>
          <div class="inspect-meta">
            能力：{{ inspectResult.kind }} · 模式：{{ inspectResult.mode }} · 钩子：{{ (inspectResult.hooks || []).join(', ') }}
          </div>
        </template>
        <template v-else>
          <strong>静态清单检查未通过</strong>
          <ul class="issue-list">
            <li v-for="(iss, idx) in (inspectResult.issues || [{ path: 'plugin', message: inspectResult.error || '未知错误' }])" :key="idx">
              <code>{{ iss.path }}</code>：{{ iss.message }}
            </li>
          </ul>
        </template>
      </div>

      <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
    </div>

    <footer class="dlg-foot">
      <button type="button" class="btn-ghost" @click="emit('close')">取消</button>
      <button
        type="button"
        class="btn-primary"
        :disabled="uploading || !code.trim()"
        data-testid="plugin-upload-submit"
        @click="submitUpload"
      >
        {{ uploading ? '导入中…' : '导入并登记' }}
      </button>
    </footer>
  </dialog>
</template>

<style scoped>
.ch-plugin-dialog {
  width: min(92vw, 720px);
  height: min(82svh, 620px);
}
.dlg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 22px 12px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}
.head-title {
  display: flex;
  align-items: center;
  gap: 8px;
}
.dlg-title {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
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
.upload-bar {
  display: flex;
  align-items: center;
  gap: 10px;
}
.file-btn,
.pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 13px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.14);
  background: #ffffff;
  color: #0f172a;
  font-size: 12.5px;
  cursor: pointer;
}
.code-area {
  flex: 1;
  min-height: 240px;
  padding: 12px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #f8fafc;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.55;
  resize: vertical;
  outline: none;
}
.inspect-box {
  padding: 10px 12px;
  border-radius: 10px;
  font-size: 12.5px;
}
.inspect-note {
  margin: -6px 0 0;
  color: #64748b;
  font-size: 12px;
}
.inspect-box.ok {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
}
.inspect-box.fail {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
}
.inspect-head {
  display: flex;
  align-items: center;
  gap: 6px;
}
.inspect-meta {
  margin-top: 4px;
  font-size: 12px;
  opacity: 0.85;
}
.issue-list {
  margin: 6px 0 0;
  padding-left: 18px;
}
.error-banner {
  margin: 0;
  padding: 8px 12px;
  border-radius: 10px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12.5px;
}
.dlg-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 22px;
  border-top: 1px solid rgba(15, 23, 42, 0.08);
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
.btn-primary {
  border: none;
  background: #0f172a;
  color: #ffffff;
}
.btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
