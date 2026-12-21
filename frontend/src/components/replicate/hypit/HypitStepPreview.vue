<script setup lang="ts">
/**
 * 第 5 步：预览。
 *
 * 这里也承接原来「JSON 草稿（进阶）」的能力：自己贴的画面方案会作为
 * `inputs.hypit.draft_bundle` 一起提交（契约 §2.1，给了就跳过 Agent 生成直接校验），
 * 不再像旧版那样发一个 `shot_mapping: []` 的空 `replicate` 任务。
 */
import { computed, onMounted } from 'vue';
import { ClipboardCheck, FolderOpen, FileCode, CheckCircle2, XCircle, Loader2 } from 'lucide-vue-next';
import { useReplicateStore } from '@/stores/replicate-store';
import type { HypitWizardApi } from './useHypitWizard';

const props = defineProps<{ wizard: HypitWizardApi }>();
const replicateStore = useReplicateStore();

onMounted(() => {
  // 输出目录默认取设置页的值；用户已填过就不覆盖
  void replicateStore.loadDefaultOutputDir();
});

const summary = computed(() => [
  { label: '参考片', value: props.wizard.referenceAsset.value?.name || '不选（只按模板出片）' },
  { label: '模板', value: props.wizard.template.value?.name || '—' },
  { label: '素材', value: `${props.wizard.assetIds.value.length} 个` },
  { label: '替换项', value: `${Object.keys(props.wizard.replacePayload.value).length} 项` },
]);

async function pickDir() {
  await replicateStore.pickOutputDir();
}
</script>

<template>
  <section class="hypit-step" data-testid="hypit-step-preview">
    <div class="step-lead">
      <ClipboardCheck :size="16" class="lead-icon" />
      <p>最后确认一遍。没问题就点右下角「开始出片」，出片过程中可以在任务监视器里看进度。</p>
    </div>

    <dl class="summary">
      <div v-for="row in summary" :key="row.label" class="summary-row">
        <dt>{{ row.label }}</dt>
        <dd>{{ row.value }}</dd>
      </div>
    </dl>

    <div class="dir-row">
      <label class="field-label" for="hypit-output-dir">输出目录</label>
      <input
        id="hypit-output-dir"
        v-model="replicateStore.outputDir"
        class="input-field"
        type="text"
        data-testid="hypit-output-dir"
        placeholder="默认使用设置页里的输出目录"
      />
      <button class="btn btn-secondary" type="button" data-testid="hypit-pick-output" @click="pickDir">
        <FolderOpen :size="13" />
        <span>选择目录</span>
      </button>
    </div>

    <details class="draft-block">
      <summary class="draft-summary">
        <FileCode :size="14" />
        <span>高级：自己贴画面方案（JSON，可选）</span>
      </summary>
      <p class="draft-hint">
        懂格式的老用户可以在这里直接给一套画面方案。填了就不再让 AI 生成，会先做一遍语法校验；留空则由引擎自动生成。
      </p>
      <textarea
        v-model="wizard.draftText.value"
        class="draft-textarea"
        rows="8"
        spellcheck="false"
        data-testid="hypit-draft-json"
        placeholder='{"version": 1, "project": {"resolution": [1080, 1920], "fps": 30}}'
      ></textarea>
      <div class="draft-actions">
        <button
          class="btn btn-secondary"
          type="button"
          data-testid="hypit-validate-draft"
          :disabled="wizard.validatingDraft.value"
          @click="wizard.validateDraft()"
        >
          <Loader2 v-if="wizard.validatingDraft.value" :size="13" class="spin-anim" />
          <CheckCircle2 v-else :size="13" />
          <span>{{ wizard.validatingDraft.value ? '检查中...' : '检查一下格式' }}</span>
        </button>
        <span v-if="wizard.draftParseError.value" class="draft-error" data-testid="hypit-draft-error">
          <XCircle :size="12" />
          {{ wizard.draftParseError.value }}
        </span>
        <span
          v-else-if="wizard.draftCheck.value"
          class="draft-result"
          :class="{ ok: wizard.draftCheck.value.ok }"
          data-testid="hypit-draft-check"
        >
          <CheckCircle2 v-if="wizard.draftCheck.value.ok" :size="12" />
          <XCircle v-else :size="12" />
          {{ wizard.draftCheck.value.message }}
        </span>
      </div>
    </details>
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

.summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 8px;
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
}

.summary-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.summary-row dt {
  font-size: 11px;
  color: var(--text-muted);
}

.summary-row dd {
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-hero);
}

.dir-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.field-label {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.input-field {
  flex: 1;
  min-width: 240px;
  height: 32px;
  padding: 0 10px;
  font-family: inherit;
  font-size: 12.5px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-card);
  color: var(--text-title);
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 10px;
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-muted);
  color: var(--text-title);
  cursor: pointer;
}

.btn:disabled {
  opacity: 0.6;
  cursor: default;
}

.draft-block {
  padding: 10px 12px;
  border-radius: var(--radius-md);
  border: 1px dashed var(--border);
  background: var(--surface-alt);
}

.draft-summary {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-sub);
  cursor: pointer;
}

.draft-hint {
  margin: 8px 0 6px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-muted);
}

.draft-textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  font-family: monospace;
  font-size: 11.5px;
  line-height: 1.5;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface-card);
  color: var(--text-title);
  resize: vertical;
}

.draft-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
  flex-wrap: wrap;
}

.draft-error,
.draft-result {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--danger-text);
}

.draft-result.ok {
  color: var(--success-text);
}

.spin-anim {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
