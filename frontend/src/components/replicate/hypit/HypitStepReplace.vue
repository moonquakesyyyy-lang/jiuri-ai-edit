<script setup lang="ts">
/** 第 4 步：填替换内容。字段来自所选模板；也可以自己加（≤20 键）。 */
import { computed } from 'vue';
import { Type, Plus, Trash2, Info } from 'lucide-vue-next';
import type { HypitWizardApi } from './useHypitWizard';

const props = defineProps<{ wizard: HypitWizardApi }>();

const fields = computed(() => props.wizard.template.value?.fields || []);
const replaceCount = computed(() => Object.keys(props.wizard.replacePayload.value).length);
</script>

<template>
  <section class="hypit-step" data-testid="hypit-step-replace">
    <div class="step-lead">
      <Type :size="16" class="lead-icon" />
      <p>
        把「{{ wizard.template.value?.name || '模板' }}」里的占位词换成你的文案。带 <b>*</b> 的是必填项，
        漏了出不了片；没标星的留空会用模板默认值。已填 <b>{{ replaceCount }}</b> 项。
      </p>
    </div>

    <div class="field-grid">
      <label v-for="f in fields" :key="f.key" class="field-item" :for="`hypit-replace-${f.key}`">
        <span class="field-label">
          {{ f.label }}<b v-if="f.required" class="req-mark">*</b>
        </span>
        <input
          :id="`hypit-replace-${f.key}`"
          class="input-field"
          :class="{ 'is-missing': f.required && !String(wizard.replaceValues.value[f.key] || '').trim() }"
          type="text"
          :data-testid="`hypit-replace-${f.key}`"
          :placeholder="f.placeholder"
          :maxlength="f.maxLength || undefined"
          :value="wizard.replaceValues.value[f.key] || ''"
          @input="wizard.setReplaceValue(f.key, ($event.target as HTMLInputElement).value)"
        />
        <span v-if="f.maxLength" class="field-limit" :class="{ 'is-over': (wizard.replaceValues.value[f.key] || '').length > f.maxLength }">
          {{ (wizard.replaceValues.value[f.key] || '').length }} / {{ f.maxLength }}
        </span>
      </label>
    </div>

    <div class="custom-block">
      <div class="custom-head">
        <span class="custom-title">自定义替换项（可选）</span>
        <button class="btn btn-secondary" type="button" data-testid="hypit-replace-add" @click="wizard.addCustomField()">
          <Plus :size="12" />
          <span>加一项</span>
        </button>
      </div>

      <p v-if="wizard.customReplace.value.length === 0" class="custom-empty">
        模板里有你想换、但上面没列出来的词，可以在这里加。名字只能用字母、数字、下划线，例如 host_name。
      </p>

      <div v-for="(item, index) in wizard.customReplace.value" :key="index" class="custom-row">
        <input
          class="input-field key-field"
          type="text"
          placeholder="键名，如 host_name"
          :value="item.key"
          :data-testid="`hypit-replace-custom-key-${index}`"
          @input="wizard.setCustomField(index, { key: ($event.target as HTMLInputElement).value })"
        />
        <input
          class="input-field"
          type="text"
          placeholder="替换成什么"
          :value="item.value"
          :data-testid="`hypit-replace-custom-value-${index}`"
          @input="wizard.setCustomField(index, { value: ($event.target as HTMLInputElement).value })"
        />
        <button
          class="icon-btn"
          type="button"
          title="删掉这项"
          :data-testid="`hypit-replace-custom-remove-${index}`"
          @click="wizard.removeCustomField(index)"
        >
          <Trash2 :size="13" />
        </button>
      </div>

      <p v-if="wizard.invalidCustomKeys.value.length > 0" class="warn-line" data-testid="hypit-replace-invalid">
        这些名字不合法：{{ wizard.invalidCustomKeys.value.join('、') }}。只能用字母、数字、下划线，且不超过 32 个字符。
      </p>
    </div>

    <p class="tip-line">
      <Info :size="12" />
      <span>最多 20 个替换项，每项不超过 200 个字符。填多了会被引擎拒绝。</span>
    </p>
  </section>
</template>

<style scoped>
.hypit-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.step-lead {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-body);
}

.step-lead p {
  margin: 0;
}

.lead-icon {
  flex-shrink: 0;
  margin-top: 3px;
  color: var(--primary);
}

.field-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 10px;
}

.field-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-label {
  font-size: 11.5px;
  color: var(--text-muted);
}

/* 必填标记：跟 label 同一行，只用颜色和粗细区分，不另起一行 */
.req-mark {
  margin-left: 2px;
  color: var(--danger, #e5484d);
  font-weight: 700;
}

.input-field {
  height: 32px;
  padding: 0 10px;
  font-family: inherit;
  font-size: 12.5px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-card);
  color: var(--text-title);
}

/* 必填项还空着：只染边框，不弹红字，用户边输边消失 */
.input-field.is-missing {
  border-color: var(--danger, #e5484d);
}

/* 字数计：平时是灰色提示，超了才变红（maxlength 会先挡住，留着防粘贴绕过） */
.field-limit {
  align-self: flex-end;
  font-size: 10.5px;
  color: var(--text-muted);
}

.field-limit.is-over {
  color: var(--danger, #e5484d);
  font-weight: 600;
}

.input-field:focus {
  outline: none;
  border-color: var(--brand);
}

.custom-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  border: 1px dashed var(--border);
  background: var(--surface-alt);
}

.custom-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.custom-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-sub);
}

.custom-empty {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-muted);
}

.custom-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.key-field {
  max-width: 180px;
  font-family: monospace;
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 8px;
  font-family: inherit;
  font-size: 11.5px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface-card);
  color: var(--text-title);
  cursor: pointer;
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface-card);
  color: var(--text-muted);
  cursor: pointer;
}

.icon-btn:hover {
  color: var(--danger-text);
  border-color: var(--danger-border);
}

.warn-line {
  margin: 0;
  font-size: 11.5px;
  color: var(--danger-text);
}

.tip-line {
  display: flex;
  align-items: center;
  gap: 5px;
  margin: 0;
  font-size: 11.5px;
  color: var(--text-muted);
}
</style>
