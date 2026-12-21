<script setup lang="ts">
/**
 * 单个参数字段的渲染器。
 *
 * 完全由原引擎 schema 驱动（`type` + `widget` + `tier`），不硬编码任何模块字段，
 * 因此 21 个模块共用同一套控件，参数语义与原版一致。
 */
import { computed, ref } from 'vue';
import { FolderOpen, Loader2 } from 'lucide-vue-next';
import type { ModuleField } from '@/types/legacy';
import { legacyApi } from '@/services/legacy-api';
import { useAppStore } from '@/stores/app-state';

const props = defineProps<{ field: ModuleField; modelValue: unknown }>();
const emit = defineEmits<{ (e: 'update:modelValue', value: unknown): void }>();

const appStore = useAppStore();
const picking = ref(false);

const type = computed(() => props.field.type ?? 'text');
const widget = computed(() => props.field.widget ?? '');
const options = computed<Record<string, string>>(() => props.field.options ?? {});
const optionKeys = computed(() => Object.keys(options.value));
const isPath = computed(() => type.value === 'dirpath' || type.value === 'filepath');

const textValue = computed<string>(() => (props.modelValue == null ? '' : String(props.modelValue)));
const numberValue = computed<number>(() => {
  const n = Number(props.modelValue);
  return Number.isFinite(n) ? n : 0;
});
const boolValue = computed<boolean>(() => Boolean(props.modelValue));

function emitValue(value: unknown) {
  emit('update:modelValue', value);
}

function setNumber(raw: string) {
  const n = Number(raw);
  emitValue(Number.isFinite(n) ? n : 0);
}

function stepBy(delta: number) {
  const min = props.field.min ?? Number.NEGATIVE_INFINITY;
  const max = props.field.max ?? Number.POSITIVE_INFINITY;
  const next = Math.min(max, Math.max(min, numberValue.value + delta));
  emitValue(Number(next.toFixed(4)));
}

async function pickPath() {
  picking.value = true;
  try {
    const res = await legacyApi.fsPick(type.value === 'dirpath' ? 'dir' : 'file', props.field.label);
    if (res?.path) {
      emitValue(res.path);
    } else {
      appStore.addToast({
        type: 'warning',
        title: '未取到路径',
        message: '原生选择对话框不可用，请手动填写路径',
      });
    }
  } catch (err) {
    appStore.addToast({
      type: 'error',
      title: '选择路径失败',
      message: (err as Error).message,
    });
  } finally {
    picking.value = false;
  }
}
</script>

<template>
  <div class="field" :class="{ 'field-wide': type === 'textarea' }">
    <label class="field-label">
      <span>{{ field.label }}</span>
      <span v-if="field.required" class="required">*</span>
      <span v-if="field.unit" class="unit">({{ field.unit }})</span>
    </label>

    <!-- 布尔 -->
    <label v-if="type === 'bool'" class="switch-row">
      <input
        type="checkbox"
        class="hidden-checkbox"
        :checked="boolValue"
        @change="emitValue(($event.target as HTMLInputElement).checked)"
      />
      <span class="custom-toggle" :class="{ on: boolValue }"></span>
      <span class="switch-text">{{ boolValue ? '已开启' : '已关闭' }}</span>
    </label>

    <!-- 分段选择 -->
    <div v-else-if="type === 'select' && widget === 'segmented'" class="segmented">
      <button
        v-for="key in optionKeys"
        :key="key"
        type="button"
        class="segmented-item"
        :class="{ active: textValue === key }"
        @click="emitValue(key)"
      >
        {{ options[key] }}
      </button>
    </div>

    <!-- 下拉 -->
    <select
      v-else-if="type === 'select'"
      class="input"
      :value="textValue"
      @change="emitValue(($event.target as HTMLSelectElement).value)"
    >
      <option v-for="key in optionKeys" :key="key" :value="key">{{ options[key] }}</option>
    </select>

    <!-- 滑块 -->
    <div v-else-if="type === 'number' && widget === 'slider'" class="slider-row">
      <input
        type="range"
        class="range"
        :min="field.min ?? 0"
        :max="field.max ?? 100"
        :step="field.step ?? 1"
        :value="numberValue"
        @input="setNumber(($event.target as HTMLInputElement).value)"
      />
      <input
        type="number"
        class="input input-num"
        :min="field.min"
        :max="field.max"
        :step="field.step ?? 1"
        :value="numberValue"
        @input="setNumber(($event.target as HTMLInputElement).value)"
      />
    </div>

    <!-- 步进 -->
    <div v-else-if="type === 'number' && widget === 'stepper'" class="stepper-row">
      <button type="button" class="step-btn" @click="stepBy(-(field.step ?? 1))">−</button>
      <input
        type="number"
        class="input input-num"
        :min="field.min"
        :max="field.max"
        :step="field.step ?? 1"
        :value="numberValue"
        @input="setNumber(($event.target as HTMLInputElement).value)"
      />
      <button type="button" class="step-btn" @click="stepBy(field.step ?? 1)">+</button>
    </div>

    <!-- 数字 -->
    <input
      v-else-if="type === 'number'"
      type="number"
      class="input"
      :min="field.min"
      :max="field.max"
      :step="field.step ?? 1"
      :value="numberValue"
      @input="setNumber(($event.target as HTMLInputElement).value)"
    />

    <!-- 多行 / 标签 -->
    <textarea
      v-else-if="type === 'textarea'"
      class="input textarea"
      :rows="widget === 'tags' ? 4 : 3"
      :value="textValue"
      :placeholder="widget === 'tags' ? '每行一个' : ''"
      @input="emitValue(($event.target as HTMLTextAreaElement).value)"
    ></textarea>

    <!-- 颜色 -->
    <div v-else-if="widget === 'color'" class="color-row">
      <input
        type="color"
        class="color-input"
        :value="textValue.startsWith('#') ? textValue : `#${textValue || 'ffffff'}`"
        @input="emitValue(($event.target as HTMLInputElement).value.replace('#', ''))"
      />
      <input
        type="text"
        class="input"
        :value="textValue"
        @input="emitValue(($event.target as HTMLInputElement).value)"
      />
    </div>

    <!-- 路径 -->
    <div v-else-if="isPath" class="path-row">
      <input
        type="text"
        class="input"
        :value="textValue"
        :placeholder="type === 'dirpath' ? '目录路径' : '文件路径'"
        @input="emitValue(($event.target as HTMLInputElement).value)"
      />
      <button type="button" class="pick-btn" :disabled="picking" @click="pickPath">
        <Loader2 v-if="picking" :size="14" class="spin" />
        <FolderOpen v-else :size="14" />
        <span>选择</span>
      </button>
    </div>

    <!-- 文本 -->
    <input
      v-else
      type="text"
      class="input"
      :value="textValue"
      @input="emitValue(($event.target as HTMLInputElement).value)"
    />

    <p v-if="field.help" class="field-help">{{ field.help }}</p>
  </div>
</template>

<style scoped>
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.field-label {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-title);
}

.required {
  color: var(--danger);
}

.unit {
  font-weight: 400;
  color: var(--text-muted);
  font-size: 11.5px;
}

.input {
  width: 100%;
  padding: 8px 10px;
  font-size: 13px;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  outline: none;
  transition: border-color 0.15s, box-shadow 0.15s;
  font-family: inherit;
}

.input:focus {
  border-color: var(--border-focus);
  box-shadow: 0 0 0 3px var(--border-glow);
}

.textarea {
  resize: vertical;
  min-height: 64px;
  line-height: 1.5;
}

.input-num {
  width: 92px;
  text-align: center;
}

.field-help {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-muted);
}

.switch-row {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  user-select: none;
}

.hidden-checkbox {
  position: absolute;
  opacity: 0;
  width: 0;
  height: 0;
}

.custom-toggle {
  position: relative;
  width: 38px;
  height: 21px;
  border-radius: var(--radius-pill);
  background: var(--border-light);
  transition: background 0.18s;
  flex-shrink: 0;
}

.custom-toggle::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 17px;
  height: 17px;
  border-radius: 50%;
  background: #fff;
  box-shadow: var(--shadow-sm);
  transition: transform 0.18s;
}

.custom-toggle.on {
  background: var(--primary);
}

.custom-toggle.on::after {
  transform: translateX(17px);
}

.switch-text {
  font-size: 12px;
  color: var(--text-sub);
}

.segmented {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.segmented-item {
  padding: 7px 12px;
  font-size: 12.5px;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
  font-family: inherit;
}

.segmented-item:hover {
  border-color: var(--primary-border);
  color: var(--text-title);
}

.segmented-item.active {
  background: var(--primary-light);
  border-color: var(--primary);
  color: var(--primary-text);
  font-weight: 600;
}

.slider-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.range {
  flex: 1;
  min-width: 0;
  accent-color: var(--primary);
}

.stepper-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.step-btn {
  width: 30px;
  height: 32px;
  font-size: 15px;
  line-height: 1;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
}

.step-btn:hover {
  border-color: var(--primary);
  color: var(--primary);
}

.color-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.color-input {
  width: 42px;
  height: 34px;
  padding: 2px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.path-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.pick-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 8px 10px;
  font-size: 12.5px;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.15s;
  font-family: inherit;
}

.pick-btn:hover:not(:disabled) {
  border-color: var(--primary);
  color: var(--primary);
}

.pick-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.spin {
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
