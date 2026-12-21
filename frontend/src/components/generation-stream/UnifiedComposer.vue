<script setup lang="ts">
import { computed, onMounted, ref, useId } from 'vue';
import {
  ArrowUp,
  ChevronDown,
  FileAudio,
  Film,
  Image as ImageIcon,
  Loader2,
  Paperclip,
  Settings2,
  SlidersHorizontal,
  Sparkles,
  Type,
  Video,
  X,
} from 'lucide-vue-next';
import { useGenerationComposerStore } from '@/stores/generation-composer-store';
import { resolveStreamMediaUrl } from '@/services/generation-stream-api';
import { resolveVendorMeta } from '@/components/settings/channel-hub/vendor-icons';
import type { DirectGenKind } from '@/types/generation-stream';

const props = withDefaults(
  defineProps<{
    placement?: 'page' | 'dock';
    submitting?: boolean;
  }>(),
  {
    placement: 'page',
    submitting: false,
  },
);

const emit = defineEmits<{
  (e: 'submit'): void;
  (e: 'open-settings'): void;
}>();

const store = useGenerationComposerStore();
const uid = useId();
const modelPopoverId = `uc-model-pop-${uid}`;
const paramsPopoverId = `uc-params-pop-${uid}`;

const modelPopoverEl = ref<HTMLElement | null>(null);
const paramsPopoverEl = ref<HTMLElement | null>(null);
const fileInputEl = ref<HTMLInputElement | null>(null);
const textareaEl = ref<HTMLTextAreaElement | null>(null);
const dragOver = ref(false);
const modelSearch = ref('');

const modes: Array<{ id: DirectGenKind; label: string; icon: any; placeholder: string }> = [
  { id: 'image', label: '图片', icon: ImageIcon, placeholder: '描述想生成的画面细节、构图、光影，或拖入参考图进行编辑…' },
  { id: 'video', label: '视频', icon: Video, placeholder: '描述主体动作、镜头运动、光影氛围，支持拖入首尾帧或参考素材…' },
  { id: 'audio', label: '音频', icon: FileAudio, placeholder: '输入配音文本或音乐风格描述…' },
  { id: 'text', label: '文本', icon: Type, placeholder: '输入要生成的脚本、分镜文案或提示词指令…' },
];

const activeModeMeta = computed(() => modes.find((m) => m.id === store.mode) || modes[0]);

const filteredModels = computed(() => {
  const q = modelSearch.value.trim().toLowerCase();
  const list = store.modelsForMode;
  if (!q) return list;
  return list.filter(
    (m) =>
      m.label.toLowerCase().includes(q) ||
      m.upstream_model.toLowerCase().includes(q) ||
      (m.vendor || '').toLowerCase().includes(q),
  );
});

const paramsSummary = computed(() => {
  const parts: string[] = [];
  const params = store.currentParams;
  if (params.ratio) parts.push(String(params.ratio));
  if (params.duration !== undefined && params.duration !== '') parts.push(`${params.duration}s`);
  if (params.resolution) parts.push(String(params.resolution));
  if (params.audio === true) parts.push('含声');
  if (store.currentCount > 1) parts.push(`×${store.currentCount}`);
  return parts.length ? parts.join(' · ') : '默认参数';
});

const costLabel = computed(() => {
  const est = store.estimatedCost;
  if (!est.configured) return '';
  const sym = est.currency === 'USD' ? '$' : est.currency === 'CNY' ? '¥' : `${est.currency} `;
  return `≈ ${sym}${est.cost.toFixed(est.cost >= 1 ? 2 : 3).replace(/0+$/, '').replace(/\.$/, '')}`;
});

const acceptMime = computed(() => {
  const caps = store.selectedModel?.capabilities?.refs;
  const exts: string[] = [];
  if (!caps || caps.image?.on) exts.push('image/*');
  if (caps?.video?.on) exts.push('video/*');
  if (caps?.audio?.on) exts.push('audio/*');
  return exts.join(',') || 'image/*';
});

const canSubmit = computed(() => {
  if (props.submitting || store.uploadingRefs || !store.selectedModel) return false;
  return Boolean(store.prompt.trim() || store.references.length > 0);
});

function closePopover(el: HTMLElement | null) {
  if (el && typeof (el as any).hidePopover === 'function') {
    try {
      (el as any).hidePopover();
    } catch {
      // 已关闭时忽略
    }
  }
}

function handlePickModel(modelKey: string) {
  store.selectModel(modelKey);
  closePopover(modelPopoverEl.value);
}

function triggerFilePicker() {
  fileInputEl.value?.click();
}

async function onFileSelected(ev: Event) {
  const input = ev.target as HTMLInputElement;
  if (input.files && input.files.length > 0) {
    await store.uploadFiles(input.files);
    input.value = '';
  }
}

async function onDrop(ev: DragEvent) {
  dragOver.value = false;
  const files = ev.dataTransfer?.files;
  if (files && files.length > 0) {
    await store.uploadFiles(files);
  }
}

async function onPaste(ev: ClipboardEvent) {
  const items = ev.clipboardData?.items;
  if (!items) return;
  const files: File[] = [];
  for (const item of Array.from(items)) {
    if (item.kind === 'file') {
      const f = item.getAsFile();
      if (f) files.push(f);
    }
  }
  if (files.length > 0) {
    ev.preventDefault();
    await store.uploadFiles(files);
  }
}

function onKeydown(ev: KeyboardEvent) {
  if (ev.isComposing || (ev as any).keyCode === 229) return;
  if (ev.key === 'Enter' && !ev.shiftKey) {
    ev.preventDefault();
    if (canSubmit.value) emit('submit');
  }
}

function focusInput() {
  textareaEl.value?.focus();
}

defineExpose({ focusInput });

onMounted(() => {
  void store.refreshModels();
});
</script>

<template>
  <section
    class="uc-card"
    :class="[`uc-${placement}`, { 'uc-drag-over': dragOver }]"
    data-testid="unified-composer"
    @dragover.prevent="dragOver = true"
    @dragleave.self="dragOver = false"
    @drop.prevent="onDrop"
  >
    <!-- 顶部参考素材横向滚动槽（无内容时折叠） -->
    <div
      v-if="store.references.length > 0 || store.uploadingRefs"
      class="uc-refs-row"
      role="region"
      aria-label="参考素材列表"
      data-testid="uc-references-row"
    >
      <div
        v-for="refItem in store.references"
        :key="refItem.media_id"
        class="uc-ref-chip"
        :class="{ incompatible: !store.isRefCompatible(refItem) }"
        :title="!store.isRefCompatible(refItem) ? '当前模型不支持此类参考，本次发送将跳过' : refItem.file_name"
      >
        <img
          v-if="refItem.media_type === 'image'"
          :src="resolveStreamMediaUrl(refItem.url)"
          :alt="refItem.file_name"
          class="uc-ref-thumb"
        />
        <span v-else class="uc-ref-icon-box">
          <Film v-if="refItem.media_type === 'video'" :size="16" aria-hidden="true" />
          <FileAudio v-else :size="16" aria-hidden="true" />
        </span>
        <span class="uc-ref-name">{{ refItem.file_name }}</span>
        <span v-if="!store.isRefCompatible(refItem)" class="uc-ref-warn">不兼容</span>
        <button
          type="button"
          class="uc-ref-remove"
          aria-label="移除参考素材"
          @click="store.removeReference(refItem.media_id)"
        >
          <X :size="12" aria-hidden="true" />
        </button>
      </div>
      <div v-if="store.uploadingRefs" class="uc-ref-uploading">
        <Loader2 :size="14" class="uc-spin" aria-hidden="true" />
        <span>上传中…</span>
      </div>
    </div>

    <!-- 主输入区 -->
    <div class="uc-input-wrap">
      <textarea
        ref="textareaEl"
        v-model="store.prompt"
        class="uc-textarea"
        data-testid="uc-prompt-input"
        :rows="placement === 'dock' ? 2 : 3"
        :placeholder="activeModeMeta.placeholder"
        :disabled="submitting"
        @keydown="onKeydown"
        @paste="onPaste"
      />
    </div>

    <p v-if="store.uploadError" class="uc-inline-error" role="alert">{{ store.uploadError }}</p>

    <!-- 底部清透胶囊控制栏 -->
    <div class="uc-toolbar">
      <div class="uc-toolbar-left">
        <!-- 模式切换分段胶囊 -->
        <div class="uc-mode-switch" role="group" aria-label="生成模式">
          <button
            v-for="m in modes"
            :key="m.id"
            type="button"
            class="uc-mode-btn"
            :class="{ active: store.mode === m.id }"
            :data-testid="`uc-mode-${m.id}`"
            @click="store.setMode(m.id)"
          >
            <component :is="m.icon" :size="13" aria-hidden="true" />
            <span>{{ m.label }}</span>
          </button>
        </div>

        <!-- 参考上传按钮 -->
        <input
          ref="fileInputEl"
          type="file"
          class="uc-hidden-file"
          :accept="acceptMime"
          multiple
          @change="onFileSelected"
        />
        <button
          v-if="store.maxRefCount > 0"
          type="button"
          class="uc-pill"
          data-testid="uc-upload-ref"
          title="添加参考图片或音视频（也支持拖入或粘贴）"
          :disabled="store.uploadingRefs"
          @click="triggerFilePicker"
        >
          <Paperclip :size="13" aria-hidden="true" />
          <span>参考</span>
          <span v-if="store.references.length" class="uc-pill-badge">{{ store.references.length }}</span>
        </button>

        <!-- 模型选择按钮 + 原生 Popover -->
        <button
          v-if="store.selectedModel"
          type="button"
          class="uc-pill uc-model-pill"
          :popovertarget="modelPopoverId"
          data-testid="uc-model-trigger"
        >
          <span
            class="uc-vendor-dot"
            :style="{ background: resolveVendorMeta(store.selectedModel.vendor, store.selectedModel.label).bg, color: resolveVendorMeta(store.selectedModel.vendor, store.selectedModel.label).fg }"
          >
            {{ resolveVendorMeta(store.selectedModel.vendor, store.selectedModel.label).glyph }}
          </span>
          <span class="uc-model-name">{{ store.selectedModel.label }}</span>
          <ChevronDown :size="13" aria-hidden="true" />
        </button>
        <button
          v-else
          type="button"
          class="uc-pill uc-pill-warn"
          data-testid="uc-go-settings"
          @click="emit('open-settings')"
        >
          <Settings2 :size="13" aria-hidden="true" />
          <span>去配置{{ activeModeMeta.label }}模型</span>
        </button>

        <div
          :id="modelPopoverId"
          ref="modelPopoverEl"
          popover="auto"
          class="uc-popover uc-model-popover"
          data-testid="uc-model-popover"
        >
          <div class="uc-pop-head">
            <input
              v-model="modelSearch"
              type="search"
              class="uc-pop-search"
              placeholder="筛选模型…"
            />
            <button
              type="button"
              class="uc-pop-link"
              @click="closePopover(modelPopoverEl); emit('open-settings')"
            >
              管理模型
            </button>
          </div>
          <div class="uc-pop-list">
            <button
              v-for="m in filteredModels"
              :key="m.key"
              type="button"
              class="uc-pop-model-item"
              :class="{ selected: store.selectedModel?.key === m.key }"
              :data-testid="`uc-model-option-${m.key}`"
              @click="handlePickModel(m.key)"
            >
              <span
                class="uc-vendor-badge"
                :style="{ background: resolveVendorMeta(m.vendor, m.label).bg, color: resolveVendorMeta(m.vendor, m.label).fg }"
              >
                {{ resolveVendorMeta(m.vendor, m.label).glyph }}
              </span>
              <span class="uc-pop-model-meta">
                <strong>{{ m.label }}</strong>
                <small>{{ m.upstream_model }}</small>
              </span>
              <span v-if="m.hint" class="uc-pop-model-hint">{{ m.hint }}</span>
            </button>
            <p v-if="!filteredModels.length" class="uc-pop-empty">暂无匹配的已上线模型</p>
          </div>
        </div>

        <!-- 动态参数胶囊 + 原生 Popover -->
        <button
          v-if="store.selectedModel && store.openParamEntries.length > 0"
          type="button"
          class="uc-pill"
          :popovertarget="paramsPopoverId"
          data-testid="uc-params-trigger"
        >
          <SlidersHorizontal :size="13" aria-hidden="true" />
          <span>{{ paramsSummary }}</span>
        </button>

        <div
          :id="paramsPopoverId"
          ref="paramsPopoverEl"
          popover="auto"
          class="uc-popover uc-params-popover"
          data-testid="uc-params-popover"
        >
          <div v-for="[pkey, spec] in store.openParamEntries" :key="pkey" class="uc-param-group">
            <div class="uc-param-label">
              <span>{{ spec.label || pkey }}</span>
              <strong v-if="spec.type === 'number'">
                {{ store.currentParams[pkey] }}{{ spec.unit || '' }}
              </strong>
            </div>

            <div v-if="spec.type === 'enum' && Array.isArray(spec.options)" class="uc-param-chips">
              <button
                v-for="opt in spec.options"
                :key="String(opt)"
                type="button"
                class="uc-param-chip"
                :class="{ active: String(store.currentParams[pkey]) === String(opt) }"
                :data-testid="`uc-param-${pkey}-${opt}`"
                @click="store.setParam(pkey, opt)"
              >
                {{ opt }}{{ spec.unit && pkey === 'count' ? spec.unit : '' }}
              </button>
            </div>

            <div v-else-if="spec.type === 'number'" class="uc-param-slider">
              <input
                type="range"
                :min="spec.min ?? 1"
                :max="spec.max ?? 15"
                :step="spec.step ?? 1"
                :value="store.currentParams[pkey]"
                @input="store.setParam(pkey, Number(($event.target as HTMLInputElement).value))"
              />
            </div>

            <label v-else-if="spec.type === 'boolean'" class="uc-param-switch">
              <input
                type="checkbox"
                :checked="Boolean(store.currentParams[pkey])"
                @change="store.setParam(pkey, ($event.target as HTMLInputElement).checked)"
              />
              <span>{{ store.currentParams[pkey] ? '开启' : '关闭' }}</span>
            </label>
          </div>
        </div>
      </div>

      <div class="uc-toolbar-right">
        <span v-if="costLabel" class="uc-cost-tag" data-testid="uc-cost-estimate">{{ costLabel }}</span>
        <button
          type="button"
          class="uc-send-btn"
          data-testid="uc-submit-btn"
          :disabled="!canSubmit"
          :title="canSubmit ? '回车立即生成' : '请输入内容并选择已上线模型'"
          @click="emit('submit')"
        >
          <Loader2 v-if="submitting" :size="15" class="uc-spin" aria-hidden="true" />
          <template v-else>
            <Sparkles v-if="placement === 'page'" :size="14" aria-hidden="true" />
            <ArrowUp v-else :size="15" aria-hidden="true" />
          </template>
          <span>{{ submitting ? '提交中' : '生成' }}</span>
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.uc-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: rgba(255, 255, 255, 0.94);
  backdrop-filter: blur(18px);
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 18px;
  padding: 12px 14px;
  box-shadow: 0 10px 30px rgba(15, 23, 42, 0.06), inset 0 1px 0 rgba(255, 255, 255, 0.9);
  transition: border-color 150ms ease-out, box-shadow 150ms ease-out;
}
.uc-card:focus-within {
  border-color: rgba(15, 23, 42, 0.24);
  box-shadow: 0 14px 36px rgba(15, 23, 42, 0.09), 0 0 0 3px rgba(15, 23, 42, 0.05);
}
.uc-card.uc-drag-over {
  border-color: #2563eb;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.16);
}
.uc-dock {
  border-radius: 16px;
  padding: 10px 12px;
}

.uc-refs-row {
  display: flex;
  align-items: center;
  gap: 8px;
  overflow-x: auto;
  scroll-snap-type: x mandatory;
  padding-bottom: 2px;
}
.uc-ref-chip {
  flex: 0 0 auto;
  scroll-snap-align: start;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 210px;
  padding: 4px 6px 4px 4px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: #f8fafc;
  font-size: 12px;
  color: #1e293b;
}
.uc-ref-chip.incompatible {
  border-color: #f59e0b;
  background: #fffbeb;
}
.uc-ref-thumb {
  width: 30px;
  height: 30px;
  border-radius: 7px;
  object-fit: cover;
  flex-shrink: 0;
}
.uc-ref-icon-box {
  width: 30px;
  height: 30px;
  border-radius: 7px;
  background: #e2e8f0;
  color: #334155;
  display: grid;
  place-items: center;
  flex-shrink: 0;
}
.uc-ref-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
}
.uc-ref-warn {
  font-size: 10px;
  color: #b45309;
  background: #fef3c7;
  padding: 1px 5px;
  border-radius: 999px;
  flex-shrink: 0;
}
.uc-ref-remove {
  width: 20px;
  height: 20px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #64748b;
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: background-color 140ms ease-out, scale 140ms ease-out;
}
.uc-ref-remove:hover { background: rgba(15, 23, 42, 0.08); color: #0f172a; }
.uc-ref-remove:active { scale: 0.94; }
.uc-ref-uploading {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #475569;
  padding: 0 8px;
}

.uc-input-wrap { width: 100%; }
.uc-textarea {
  display: block;
  width: 100%;
  resize: none;
  border: 0;
  background: transparent;
  padding: 4px 4px 2px;
  font: inherit;
  font-size: 14.5px;
  line-height: 1.65;
  color: #0f172a;
}
.uc-textarea:focus { outline: none; }
.uc-textarea::placeholder { color: #94a3b8; }

.uc-inline-error {
  margin: 0;
  font-size: 12px;
  color: #dc2626;
}

.uc-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  padding-top: 6px;
  border-top: 1px solid rgba(15, 23, 42, 0.06);
}
.uc-toolbar-left,
.uc-toolbar-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.uc-mode-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 10px;
  background: #f1f5f9;
  border: 1px solid rgba(15, 23, 42, 0.05);
}
.uc-mode-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: #475569;
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease-out, color 140ms ease-out, scale 140ms ease-out;
}
.uc-mode-btn:hover { color: #0f172a; }
.uc-mode-btn:active { scale: 0.97; }
.uc-mode-btn.active {
  background: #ffffff;
  color: #0f172a;
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.uc-hidden-file { display: none; }

.uc-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.09);
  background: #ffffff;
  color: #1e293b;
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease-out, box-shadow 140ms ease-out, scale 140ms ease-out;
}
.uc-pill:hover {
  background: #f8fafc;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.07);
}
.uc-pill:active { scale: 0.97; }
.uc-pill:focus-visible,
.uc-mode-btn:focus-visible,
.uc-send-btn:focus-visible,
.uc-pop-model-item:focus-visible,
.uc-param-chip:focus-visible {
  outline: 2px solid #0f172a;
  outline-offset: 2px;
}
.uc-pill-warn {
  border-color: rgba(245, 158, 11, 0.45);
  background: #fffbeb;
  color: #b45309;
}
.uc-pill-badge {
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: 999px;
  background: #0f172a;
  color: #ffffff;
  font-size: 10.5px;
  display: inline-grid;
  place-items: center;
}
.uc-vendor-dot {
  width: 18px;
  height: 18px;
  border-radius: 5px;
  font-size: 10px;
  font-weight: 700;
  display: inline-grid;
  place-items: center;
  flex-shrink: 0;
}
.uc-model-name {
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.uc-cost-tag {
  font-size: 12px;
  font-weight: 550;
  color: #475569;
  font-variant-numeric: tabular-nums;
  padding: 0 6px;
}
.uc-send-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 14px;
  border: 0;
  border-radius: 10px;
  background: #0f172a;
  color: #ffffff;
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 140ms ease-out, box-shadow 140ms ease-out, scale 140ms ease-out;
}
.uc-send-btn:hover:not(:disabled) {
  background: #1e293b;
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.22);
}
.uc-send-btn:active:not(:disabled) { scale: 0.97; }
.uc-send-btn:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

/* 原生 Popover + CSS Anchor Positioning（带 @supports 渐进增强兜底） */
.uc-popover {
  padding: 10px;
  border-radius: 14px;
  border: 1px solid rgba(15, 23, 42, 0.11);
  background: rgba(255, 255, 255, 0.98);
  box-shadow: 0 16px 42px rgba(15, 23, 42, 0.16);
  color: #0f172a;
  transform-origin: bottom left;
}
.uc-popover:is(:popover-open, .\:popover-open) {
  animation: uc-fade-in 150ms ease-out both;
}
@media (prefers-reduced-motion: no-preference) {
  .uc-popover:is(:popover-open, .\:popover-open) {
    animation:
      uc-grow 260ms linear(0, 0.45 15%, 1.06 35%, 0.98 55%, 1.01 75%, 1) both,
      uc-fade-in 150ms ease-out both;
  }
}
@keyframes uc-grow { from { scale: 0.92; } }
@keyframes uc-fade-in { from { opacity: 0; } }

@supports (position-area: block-start) {
  .uc-popover {
    inset: auto;
    margin: 0 0 8px 0;
    position-area: block-start span-inline-end;
    position-try-fallbacks: flip-block, flip-inline, flip-block flip-inline;
  }
}

.uc-model-popover {
  width: min(340px, 90vw);
  max-height: 360px;
}
.uc-pop-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.uc-pop-search {
  flex: 1;
  height: 30px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #f8fafc;
  font: inherit;
  font-size: 12px;
}
.uc-pop-link {
  border: 0;
  background: transparent;
  color: #2563eb;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
}
.uc-pop-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 280px;
  overflow-y: auto;
}
.uc-pop-model-item {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color 120ms ease-out;
}
.uc-pop-model-item:hover { background: #f1f5f9; }
.uc-pop-model-item.selected {
  background: #f1f5f9;
  border-color: rgba(15, 23, 42, 0.18);
}
.uc-vendor-badge {
  width: 26px;
  height: 26px;
  border-radius: 7px;
  font-size: 11px;
  font-weight: 700;
  display: grid;
  place-items: center;
  flex-shrink: 0;
}
.uc-pop-model-meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}
.uc-pop-model-meta strong {
  font-size: 12.5px;
  font-weight: 600;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.uc-pop-model-meta small {
  font-size: 11px;
  color: #64748b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.uc-pop-model-hint {
  font-size: 10.5px;
  color: #64748b;
  background: #f1f5f9;
  padding: 2px 6px;
  border-radius: 999px;
  max-width: 84px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.uc-pop-empty {
  margin: 12px 0;
  text-align: center;
  font-size: 12px;
  color: #94a3b8;
}

.uc-params-popover {
  width: min(320px, 90vw);
}
.uc-param-group + .uc-param-group {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid rgba(15, 23, 42, 0.06);
}
.uc-param-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: #475569;
  margin-bottom: 6px;
}
.uc-param-label strong { color: #0f172a; font-variant-numeric: tabular-nums; }
.uc-param-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.uc-param-chip {
  height: 26px;
  padding: 0 9px;
  border-radius: 8px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #ffffff;
  color: #334155;
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: background-color 120ms ease-out, border-color 120ms ease-out, scale 120ms ease-out;
}
.uc-param-chip:hover { background: #f8fafc; }
.uc-param-chip:active { scale: 0.96; }
.uc-param-chip.active {
  background: #0f172a;
  border-color: #0f172a;
  color: #ffffff;
  font-weight: 600;
}
.uc-param-slider input {
  width: 100%;
  accent-color: #0f172a;
}
.uc-param-switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  cursor: pointer;
}
.uc-spin { animation: uc-spin 1s linear infinite; }
@keyframes uc-spin { to { transform: rotate(360deg); } }
</style>
