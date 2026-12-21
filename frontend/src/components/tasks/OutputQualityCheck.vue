<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { apiClient } from '@/services/api-client';
import { intervalTime, readQualityIntervals, type IntervalKind, type QualityRange } from '@/utils/quality-intervals';

const props = defineProps<{ taskId: string; index: number }>();
const emit = defineEmits<{ 'preview-interval': [taskId: string, index: number, start: number] }>();
interface QualityReport {
  sha256: string | null;
  duration: number | null;
  width: number | null;
  height: number | null;
  audio_present: boolean | null;
  decode: { ok: boolean };
  audio: { integrated_lufs: number | null; true_peak_dbfs: number | null } | null;
  warnings: string[];
  intervals?: unknown;
}
const result = ref<QualityReport | null>(null);
const error = ref('');
const busy = ref(false);
const note = ref('');
let generation = 0;
const intervalKinds = ['black', 'silence'] as const;
const statusLabels = { completed: '检查完成', partial: '部分结果', not_applicable: '不适用', skipped: '未检查（已跳过）', timeout: '检查超时', failed: '检查未完成' };
const intervalState = computed(() => {
  try { return { value: result.value ? readQualityIntervals(result.value.intervals, result.value.sha256, result.value.duration) : null, error: '' }; }
  catch (cause) { return { value: null, error: (cause as Error).message }; }
});
onBeforeUnmount(() => { generation++; });
function readReport(value: unknown): QualityReport {
  const report = value as Partial<QualityReport> | null;
  const numeric = (value: unknown) => value === null || (typeof value === 'number' && Number.isFinite(value));
  if (!report || typeof report.decode?.ok !== 'boolean'
    || !numeric(report.duration) || !numeric(report.width) || !numeric(report.height)
    || (report.audio_present !== null && typeof report.audio_present !== 'boolean')
    || (report.sha256 !== null && typeof report.sha256 !== 'string')
    || !Array.isArray(report.warnings) || !report.warnings.every(value => typeof value === 'string')
    || (report.audio !== null && (!report.audio || !numeric(report.audio.integrated_lufs) || !numeric(report.audio.true_peak_dbfs)))) {
    throw new Error('检查结果格式无效，请重新检查成片');
  }
  return report as QualityReport;
}
watch(() => [props.taskId, props.index], () => {
  generation++;
  result.value = null;
  error.value = '';
  busy.value = false;
  note.value = '';
}, { flush: 'sync' });
async function locateInterval(kind: IntervalKind, range: QualityRange) {
  if (busy.value || !intervalState.value.value || !result.value?.sha256) return;
  const token = generation;
  const taskId = props.taskId;
  const index = props.index;
  const sha256 = result.value.sha256;
  busy.value = true;
  error.value = '';
  note.value = '';
  try {
    const response = await apiClient.requestLegacy<{ status: string; report: QualityReport | null }>(
      `/tasks/${encodeURIComponent(taskId)}/outputs/${index}/quality`, { timeoutMs: 40000 });
    if (token !== generation) return;
    if (response.status !== 'verified') {
      if (response.status === 'stale' || response.status === 'not_checked') result.value = null;
      throw new Error('产物已变化或没有可核对的报告，请重新检查后定位。');
    }
    if (response.report && response.report.sha256 !== sha256) {
      result.value = null;
      throw new Error('产物内容已变化，请重新检查后定位。');
    }
    const saved = readReport(response.report);
    const intervals = readQualityIntervals(saved.intervals, saved.sha256, saved.duration);
    if (saved.sha256 !== sha256 || !intervals
      || !intervals[kind].ranges?.some(item => item.start === range.start && item.end === range.end)) {
      result.value = null;
      throw new Error('区间检查结果已变化，请重新读取报告后定位。');
    }
    emit('preview-interval', taskId, index, Math.min(range.start, Math.max(0, saved.duration! - .01)));
  } catch (cause) {
    if (token === generation) {
      error.value = cause instanceof Error ? cause.message : '区间核对失败，请重新读取报告。';
    }
  } finally {
    if (token === generation) busy.value = false;
  }
}
async function loadSaved() {
  if (busy.value) return;
  const token = generation;
  busy.value = true;
  error.value = '';
  note.value = '';
  result.value = null;
  try {
    const response = await apiClient.requestLegacy<{ status: string; report: QualityReport | null }>(
      `/tasks/${encodeURIComponent(props.taskId)}/outputs/${props.index}/quality`, { timeoutMs: 40000 });
    if (token !== generation) return;
    if (!['verified', 'stale', 'not_checked'].includes(response.status)) throw new Error('检查结果状态无效，请重新检查成片');
    result.value = response.status === 'verified' ? readReport(response.report) : null;
    note.value = response.status === 'verified' ? '已核对文件内容，与保存的报告一致。'
      : response.status === 'stale' ? '产物已变化或不存在，请重新检查。' : '尚未保存检查报告。';
  } catch (cause) {
    if (token === generation) error.value = (cause as Error).message;
  } finally {
    if (token === generation) busy.value = false;
  }
}
async function inspect() {
  if (busy.value) return;
  const token = generation;
  busy.value = true;
  error.value = '';
  note.value = '';
  result.value = null;
  try {
    const response = await apiClient.requestLegacy<{ report: QualityReport }>(
      `/tasks/${encodeURIComponent(props.taskId)}/outputs/${props.index}/quality`, { method: 'POST', timeoutMs: 360000 });
    if (token !== generation) return;
    result.value = readReport(response.report);
  } catch (cause) {
    if (token === generation) error.value = (cause as Error).message;
  } finally {
    if (token === generation) busy.value = false;
  }
}
</script>

<template>
  <section class="quality-check" data-testid="output-quality">
    <button class="btn btn-secondary btn-xs" :disabled="busy" data-testid="quality-start" @click="inspect">
      {{ busy ? '正在检查…' : '检查成片质量' }}
    </button>
    <button class="btn btn-ghost btn-xs" :disabled="busy" data-testid="quality-load" @click="loadSaved">读取上次检查</button>
    <span v-if="note" role="status">{{ note }}</span>
    <p>本地技术检查：单文件最多1 GiB、10分钟；读取与解码可能需要数分钟。</p>
    <span v-if="error" role="alert" data-testid="quality-error">{{ error }}</span>
    <div v-if="result" data-testid="quality-result">
      <p>完整解码：{{ result.decode.ok ? '通过' : '未通过' }} · {{ result.width ?? '未知' }}×{{ result.height ?? '未知' }} · {{ result.duration == null ? '未测得' : result.duration.toFixed(2) }}秒</p>
      <p>音轨：{{ result.audio_present == null ? '未测得' : result.audio_present ? '有' : '无' }} · 响度 {{ result.audio?.integrated_lufs ?? '未测得' }} LUFS · 真峰 {{ result.audio?.true_peak_dbfs ?? '未测得' }} dBTP</p>
      <p v-if="result.audio?.true_peak_dbfs != null && result.audio.true_peak_dbfs >= 0" role="alert">真峰达到或超过0 dBTP，存在播放削波风险；建议核对听感并使用成片音频处理。</p>
      <p v-for="warning in result.warnings" :key="warning">{{ warning }}</p>
      <section data-testid="quality-intervals">
        <p v-if="intervalState.error" role="alert" data-testid="quality-interval-error">{{ intervalState.error }}区间定位已停用。</p>
        <p v-else-if="!intervalState.value" data-testid="quality-interval-unchecked">黑画面与静音区间：未检查。</p>
        <template v-else>
          <p>黑画面与静音候选供人工核对。</p>
          <div v-for="kind in intervalKinds" :key="kind" :data-testid="`quality-interval-${kind}`">
            <strong>{{ kind === 'black' ? '黑画面候选' : '静音候选' }} · {{ statusLabels[intervalState.value[kind].status] }}</strong>
            <p>流 {{ intervalState.value[kind].stream }} · 最短 {{ intervalState.value[kind].thresholds.min_seconds }} 秒
              <template v-if="kind === 'black'"> · 画面黑色比例 {{ intervalState.value[kind].thresholds.picture_black_ratio }} · 像素黑色阈值 {{ intervalState.value[kind].thresholds.pixel_black_threshold }}</template>
              <template v-else> · 噪声阈值 {{ intervalState.value[kind].thresholds.noise_db }} dB</template>
            </p>
            <p v-if="intervalState.value[kind].status === 'completed' && intervalState.value[kind].ranges?.length === 0">无命中</p>
            <p v-if="intervalState.value[kind].truncated">结果已截断，最多显示 200 个区间。</p>
            <button v-for="range in intervalState.value[kind].ranges ?? []" :key="`${range.start}-${range.end}`"
              type="button" class="btn btn-ghost btn-xs" data-testid="quality-interval-locate" :disabled="busy"
              @click="locateInterval(kind, range)">{{ intervalTime(range.start) }}–{{ intervalTime(range.end) }}</button>
          </div>
        </template>
      </section>
      <p>技术检查结果；画面内容、商品事实与听感仍需人工核对。</p>
      <details><summary>文件绑定</summary><code>{{ result.sha256 }}</code></details>
    </div>
  </section>
</template>

<style scoped>
.quality-check { width: 100%; font-size: 12px; overflow-wrap: anywhere; }
.quality-check p { margin: 6px 0; }
[role=alert] { color: var(--danger); }
</style>
