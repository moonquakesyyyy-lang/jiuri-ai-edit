<script setup lang="ts">
/**
 * 由原引擎 schema 驱动的模块参数表单。
 *
 * - `tier=core` 的字段直接铺开；`tier=adv` 收进「更多设置」；`tier=hidden` 只保留值不渲染。
 * - 默认值严格取自 schema，不做二次推断，保证与原版提交语义一致。
 * - 提交时把**全部字段**（含 hidden）一并送出，因为原版 `build()` 会读这些键。
 */
import { computed, ref, watch } from 'vue';
import { AlertCircle, ChevronDown, Loader2, RotateCcw, Play } from 'lucide-vue-next';
import type { ModuleBrief, ModuleField } from '@/types/legacy';
import { legacyApi } from '@/services/legacy-api';
import { useAppStore } from '@/stores/app-state';
import FieldRenderer from './FieldRenderer.vue';

const props = defineProps<{ module: ModuleBrief }>();
const emit = defineEmits<{ (e: 'submitted', jobId: string): void }>();

const appStore = useAppStore();

const values = ref<Record<string, unknown>>({});
const advOpen = ref(false);
const submitting = ref(false);
const errors = ref<string[]>([]);

function defaultFor(field: ModuleField): unknown {
  if (field.default !== undefined) return field.default;
  switch (field.type) {
    case 'bool':
      return false;
    case 'number':
      return 0;
    case 'select': {
      const keys = Object.keys(field.options ?? {});
      return keys.length > 0 ? keys[0] : '';
    }
    default:
      return '';
  }
}

function initValues() {
  const next: Record<string, unknown> = {};
  for (const group of props.module.groups ?? []) {
    for (const field of group.fields ?? []) {
      next[field.key] = defaultFor(field);
    }
  }
  values.value = next;
  errors.value = [];
}

watch(() => props.module.id, initValues, { immediate: true });

const coreGroups = computed(() =>
  (props.module.groups ?? [])
    .map((group) => ({
      title: group.title,
      fields: (group.fields ?? []).filter(
        (f) => (f.tier ?? 'core') !== 'adv' && f.tier !== 'hidden'
      ),
    }))
    .filter((group) => group.fields.length > 0)
);

const advFields = computed(() =>
  (props.module.groups ?? []).flatMap((group) =>
    (group.fields ?? []).filter((f) => f.tier === 'adv')
  )
);

const allFields = computed(() =>
  (props.module.groups ?? []).flatMap((group) => group.fields ?? [])
);

const advCount = computed(() => advFields.value.length);

function validate(): string[] {
  const missing: string[] = [];
  for (const field of allFields.value) {
    if (!field.required) continue;
    const value = values.value[field.key];
    if (value === '' || value === null || value === undefined) {
      missing.push(field.label);
    }
  }
  return missing;
}

async function submit() {
  const missing = validate();
  errors.value = missing;
  if (missing.length > 0) {
    appStore.addToast({
      type: 'warning',
      title: '还有必填项没填',
      message: missing.join('、'),
    });
    return;
  }
  submitting.value = true;
  try {
    const res = await legacyApi.runModule(props.module.id, values.value);
    appStore.addToast({
      type: 'success',
      title: '任务已提交',
      message: `${props.module.name} · 任务号 ${res.job_id}`,
    });
    emit('submitted', res.job_id);
  } catch (err) {
    appStore.addToast({
      type: 'error',
      title: '提交失败',
      message: (err as Error).message,
    });
  } finally {
    submitting.value = false;
  }
}

function reset() {
  initValues();
  appStore.addToast({ type: 'info', title: '已恢复默认参数', duration: 2000 });
}
</script>

<template>
  <div class="module-form">
    <header class="form-head">
      <div class="head-main">
        <h3 class="module-name">{{ module.name }}</h3>
        <p class="module-desc">{{ module.desc }}</p>
        <p v-if="module.oneof" class="module-oneof">适用：{{ module.oneof }}</p>
      </div>
      <div class="head-meta">
        <span class="meta-pill">{{ module.group_count }} 组参数</span>
        <span class="meta-pill">{{ module.field_count }} 项</span>
      </div>
    </header>

    <div v-if="errors.length > 0" class="error-banner">
      <AlertCircle :size="14" />
      <span>请先填写：{{ errors.join('、') }}</span>
    </div>

    <div class="form-body">
      <section v-for="group in coreGroups" :key="group.title" class="field-group">
        <h4 class="group-title">{{ group.title }}</h4>
        <div class="field-grid">
          <FieldRenderer
            v-for="field in group.fields"
            :key="field.key"
            :field="field"
            v-model="values[field.key]"
          />
        </div>
      </section>

      <section v-if="advCount > 0" class="field-group adv-group">
        <button type="button" class="adv-toggle" @click="advOpen = !advOpen">
          <ChevronDown :size="15" :class="{ rotated: advOpen }" />
          <span>更多设置（{{ advCount }} 项）</span>
        </button>
        <div v-show="advOpen" class="field-grid adv-grid">
          <FieldRenderer
            v-for="field in advFields"
            :key="field.key"
            :field="field"
            v-model="values[field.key]"
          />
        </div>
      </section>
    </div>

    <footer class="form-foot">
      <button type="button" class="btn-ghost" :disabled="submitting" @click="reset">
        <RotateCcw :size="14" />
        <span>恢复默认</span>
      </button>
      <button type="button" class="btn-primary" :disabled="submitting" @click="submit">
        <Loader2 v-if="submitting" :size="15" class="spin" />
        <Play v-else :size="15" />
        <span>{{ submitting ? '提交中…' : '开始执行' }}</span>
      </button>
    </footer>
  </div>
</template>

<style scoped>
.module-form {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-md);
  overflow: hidden;
}

.form-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid var(--border-subtle);
}

.module-name {
  margin: 0 0 4px;
  font-size: 16px;
  font-weight: 700;
  color: var(--text-hero);
}

.module-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--text-sub);
}

.module-oneof {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}

.head-meta {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.meta-pill {
  padding: 3px 8px;
  font-size: 11.5px;
  color: var(--primary-text);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-pill);
  white-space: nowrap;
}

.error-banner {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 10px 18px 0;
  padding: 8px 10px;
  font-size: 12.5px;
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-sm);
}

.form-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 18px 18px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.field-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.group-title {
  margin: 0;
  font-size: 12.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
  color: var(--text-sub);
  text-transform: none;
}

.field-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 12px 16px;
}

.adv-group {
  border-top: 1px dashed var(--border);
  padding-top: 12px;
}

.adv-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  align-self: flex-start;
  transition: all 0.15s;
  font-family: inherit;
}

.adv-toggle:hover {
  color: var(--primary);
  border-color: var(--primary-border);
}

.rotated {
  transform: rotate(180deg);
}

.adv-grid {
  margin-top: 10px;
}

.form-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 12px 18px;
  border-top: 1px solid var(--border-subtle);
  background: var(--surface-alt);
}

.btn-primary,
.btn-ghost {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 9px 16px;
  font-size: 13px;
  font-weight: 600;
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
  font-family: inherit;
  border: 1px solid transparent;
}

.btn-primary {
  color: #fff;
  background: var(--primary);
  box-shadow: var(--shadow-sm);
}

.btn-primary:hover:not(:disabled) {
  background: var(--primary-hover);
}

.btn-ghost {
  color: var(--text-body);
  background: transparent;
  border-color: var(--border);
}

.btn-ghost:hover:not(:disabled) {
  border-color: var(--primary-border);
  color: var(--primary);
}

.btn-primary:disabled,
.btn-ghost:disabled {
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
