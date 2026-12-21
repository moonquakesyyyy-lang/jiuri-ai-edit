<script setup lang="ts">
/**
 * 单镜卡片（深度拆解）。
 *
 * 一件事只做一件事：把后端标准结果里的**这一镜**如实摊开，并让用户能改采用区间。
 * 不发起任何请求，不改 store —— 全部通过 props/emit 交给面板，方便单独复用与测试。
 *
 * 容错原则：`visual.*` / `overlay.*` / `material.*` 这些字段后端可能整块缺失
 * （上游没跑到那一步），缺就显示"未识别"，绝不因为取不到就白屏或编一个值。
 */
import { computed, ref, watch } from 'vue';
import {
  ASPECT_KEY_LABELS,
  confidencePercent,
  confirmationReasonLabel,
  formatSeconds,
  resolveSignedUrl,
} from '@/types/analysis';
import type {
  AnalysisAspectFields,
  AnalysisShot,
  AnalysisShotRange,
} from '@/types/analysis';

const props = defineProps<{
  shot: AnalysisShot;
  /** apiBaseUrl：预览图是签名相对地址，必须前端拼绝对地址 */
  apiBase: string;
  selected: boolean;
  range?: AnalysisShotRange;
  /** 这一镜是否已经被用户确认过（确认不会抹掉 shot.needs_confirmation，要单独判） */
  confirmed?: boolean;
}>();

const emit = defineEmits<{
  (e: 'update:selected', value: boolean): void;
  (e: 'update:range', value: AnalysisShotRange): void;
}>();

const broken = ref(false);

const indexLabel = computed(() => {
  const index = Number(props.shot?.index);
  return Number.isFinite(index) && index > 0 ? `第 ${Math.trunc(index)} 镜` : '镜头';
});

const timeText = computed(() => `${formatSeconds(props.shot?.start)}–${formatSeconds(props.shot?.end)}s`);

const durationText = computed(() => {
  const duration = Number(props.shot?.duration);
  const fallback = Number(props.shot?.end) - Number(props.shot?.start);
  const value = Number.isFinite(duration) && duration > 0 ? duration : fallback;
  return `${formatSeconds(value)}s`;
});

/** 预览图优先首帧，其次故事板拼图、末帧；三张都没有就显示占位。 */
const previewSrc = computed(() => {
  const urls = props.shot?.preview?.urls;
  const raw = urls?.first || urls?.sheet || urls?.last || '';
  return resolveSignedUrl(props.apiBase, raw);
});

watch(previewSrc, () => {
  broken.value = false;
});

const productionLabel = computed(() => String(props.shot?.production?.label_zh || '待确认'));
const confidenceText = computed(() => confidencePercent(props.shot?.production?.confidence) || '—');
const decidedByText = computed(() => {
  const by = String(props.shot?.production?.decided_by || '');
  if (by === 'deterministic') return '像素统计判断';
  if (by === 'fused') return '视觉模型参与判断';
  if (by === 'user') return '人工纠正';
  return '';
});

const evidenceList = computed<string[]>(() => {
  const list = props.shot?.production?.evidence;
  return Array.isArray(list) ? list.map((item) => String(item || '').trim()).filter(Boolean) : [];
});

const reasons = computed<string[]>(() => {
  const list = props.shot?.confirmation_reasons;
  if (!Array.isArray(list)) return [];
  return list.map((item) => confirmationReasonLabel(item)).filter(Boolean);
});

function blockOf(key: 'framing' | 'camera' | 'lighting' | 'grade' | 'editing'): AnalysisAspectFields | undefined {
  const visual = props.shot?.visual;
  if (!visual) return undefined;
  const block = visual[key];
  return block && typeof block === 'object' ? block : undefined;
}

/** 画面维度 → "景别：中景；机位：固定" 这样的短句；空块返回空串。 */
function aspectText(key: 'framing' | 'camera' | 'lighting' | 'grade' | 'editing'): string {
  const block = blockOf(key);
  if (!block) return '';
  const parts: string[] = [];
  for (const [field, raw] of Object.entries(block)) {
    if (typeof raw === 'boolean') continue;
    const text = String(raw ?? '').trim();
    if (!text) continue;
    const label = ASPECT_KEY_LABELS[field] || field;
    parts.push(`${label}：${text}`);
    if (parts.length >= 4) break;
  }
  return parts.join('；');
}

const framingText = computed(() => aspectText('framing'));
const cameraText = computed(() => aspectText('camera'));
const lightingText = computed(() => aspectText('lighting'));
const gradeText = computed(() => aspectText('grade'));
const editingText = computed(() => aspectText('editing'));

const motionText = computed(() => {
  const motion = props.shot?.visual?.motion;
  if (!motion) return '';
  const parts: string[] = [];
  if (motion.temporal_family) parts.push(`节奏：${motion.temporal_family}`);
  const zoom = Number(motion.zoom_per_s);
  if (Number.isFinite(zoom) && Math.abs(zoom) > 0.001) parts.push(`缩放 ${zoom.toFixed(2)}/s`);
  const pan = Number(motion.pan_px_per_s);
  if (Number.isFinite(pan) && Math.abs(pan) > 0.001) parts.push(`平移 ${pan.toFixed(1)}px/s`);
  const rot = Number(motion.rot_deg_per_s);
  if (Number.isFinite(rot) && Math.abs(rot) > 0.001) parts.push(`旋转 ${rot.toFixed(1)}°/s`);
  return parts.join('；');
});

/** 叠加层：每层的种类 + 文字内容（字幕/花字/贴纸）。 */
const overlayText = computed(() => {
  const layers = props.shot?.overlay?.layers;
  if (!Array.isArray(layers) || !layers.length) return '';
  const parts: string[] = [];
  for (const layer of layers) {
    const name = String(layer?.kind_zh || layer?.kind || '').trim();
    if (!name) continue;
    const texts = (layer?.texts || [])
      .map((item) => String(item || '').trim())
      .filter(Boolean)
      .slice(0, 3);
    parts.push(texts.length ? `${name}：${texts.join(' / ')}` : name);
    if (parts.length >= 4) break;
  }
  return parts.join('；');
});

/** 真实素材需求：只取 `real_material=true` 的项（其余是合成元素，不需要用户备料）。 */
const materialText = computed(() => {
  const items = props.shot?.material?.items;
  if (!Array.isArray(items)) return '';
  const parts = items
    .filter((item) => item?.real_material)
    .map((item) => {
      const name = String(item?.kind_zh || item?.kind || '').trim();
      const desc = String(item?.description || '').trim();
      if (!name) return desc;
      return desc ? `${name}（${desc}）` : name;
    })
    .filter(Boolean)
    .slice(0, 4);
  return parts.join('；');
});

const rangeInvalid = computed(() => {
  if (!props.range) return false;
  const start = Number(props.range.start);
  const end = Number(props.range.end);
  return !Number.isFinite(start) || !Number.isFinite(end) || end <= start || start < 0;
});

function onToggle(event: Event) {
  emit('update:selected', (event.target as HTMLInputElement).checked);
}

function onRangeInput(field: 'start' | 'end', event: Event) {
  const target = event.target as HTMLInputElement;
  const raw = target.value;
  const value = raw === '' ? 0 : Number(raw);
  if (!Number.isFinite(value)) return;
  const current = props.range || {
    start: Number(props.shot?.start) || 0,
    end: Number(props.shot?.end) || 0,
  };
  emit('update:range', field === 'start'
    ? { start: value, end: Number(current.end) || 0 }
    : { start: Number(current.start) || 0, end: value });
}
</script>

<template>
  <div
    class="analysis-shot-card"
    :class="{ 'is-selected': selected, 'is-pending': !confirmed, 'has-range-error': rangeInvalid }"
    :data-shot-id="shot.shot_id"
  >
    <div class="card-head">
      <label class="pick" :title="selected ? '取消勾选这一镜' : '勾选这一镜后确认采用'">
        <input type="checkbox" :checked="selected" @change="onToggle" />
      </label>
      <span class="shot-index">{{ indexLabel }}</span>
      <span class="shot-id">{{ shot.shot_id }}</span>
      <span class="shot-time" :title="`参考片区间 ${timeText}`">{{ timeText }}</span>
      <span class="dur-chip">{{ durationText }}</span>
      <span v-if="!confirmed" class="pending-chip">待确认</span>
    </div>

    <div class="card-body">
      <div class="thumb">
        <img
          v-if="previewSrc && !broken"
          :src="previewSrc"
          :alt="`${indexLabel}预览`"
          loading="lazy"
          @error="broken = true"
        />
        <div v-else class="thumb-empty">
          <span>无预览图</span>
        </div>
      </div>

      <div class="facts">
        <div v-if="shot.visual_evidence" class="fact-line" data-testid="analysis-shot-visual-evidence">
          <span class="k">看图证据</span>
          <span class="v">{{ shot.visual_evidence.source === 'review' ? '逐镜复核' : shot.visual_evidence.observed ? '视觉模型已返回本镜结果' : '待逐镜看图' }}</span>
        </div>
        <div v-if="shot.description" class="fact-line" data-testid="analysis-shot-description">
          <span class="k">画面内容</span>
          <span class="v">{{ shot.description }}</span>
        </div>
        <div class="fact-line">
          <span class="k">制作方式</span>
          <span class="v strong">{{ productionLabel }}</span>
          <span class="conf" :title="`置信度 ${confidenceText}`">置信度 {{ confidenceText }}</span>
          <span v-if="decidedByText" class="muted">{{ decidedByText }}</span>
        </div>

        <div class="fact-line">
          <span class="k">景别</span>
          <span class="v">{{ framingText || '未识别' }}</span>
        </div>
        <div class="fact-line">
          <span class="k">机位/运镜</span>
          <span class="v">{{ cameraText || '未识别' }}</span>
        </div>
        <div v-if="motionText" class="fact-line">
          <span class="k">运动量</span>
          <span class="v">{{ motionText }}</span>
        </div>
        <div v-if="lightingText || gradeText || editingText" class="fact-line">
          <span class="k">光影/剪辑</span>
          <span class="v">{{ [lightingText, gradeText, editingText].filter(Boolean).join('；') }}</span>
        </div>
        <div v-if="overlayText" class="fact-line">
          <span class="k">叠加层</span>
          <span class="v">{{ overlayText }}</span>
        </div>
        <div v-if="materialText" class="fact-line">
          <span class="k">真实素材</span>
          <span class="v warn">{{ materialText }}</span>
        </div>
        <div v-if="reasons.length" class="fact-line">
          <span class="k">为啥要确认</span>
          <span class="v warn">{{ reasons.join('、') }}</span>
        </div>
        <div v-if="shot.verdict" class="fact-line">
          <span class="k">画面判断</span>
          <span class="v">{{ shot.verdict }}</span>
        </div>
      </div>
    </div>

    <details v-if="shot.replication_hint?.video_prompt" class="evidence" data-testid="analysis-shot-video-prompt">
      <summary>本镜生成提示词</summary>
      <p>{{ shot.replication_hint.video_prompt }}</p>
    </details>

    <div v-if="range" class="range-row">
      <span class="k">采用区间（秒）</span>
      <input
        type="number"
        class="input-field input-xs"
        step="0.1"
        min="0"
        :value="range.start"
        @input="onRangeInput('start', $event)"
      />
      <span class="tilde">~</span>
      <input
        type="number"
        class="input-field input-xs"
        step="0.1"
        min="0"
        :value="range.end"
        @input="onRangeInput('end', $event)"
      />
      <span class="len-chip">{{ formatSeconds(Number(range.end) - Number(range.start)) }}s</span>
      <span v-if="rangeInvalid" class="range-error">结束时间必须大于开始时间</span>
    </div>

    <details v-if="evidenceList.length" class="evidence">
      <summary>判断证据（{{ evidenceList.length }} 条）</summary>
      <ul>
        <li v-for="(item, i) in evidenceList" :key="i">{{ item }}</li>
      </ul>
    </details>
  </div>
</template>

<style scoped>
.analysis-shot-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-alt);
  transition: border-color 0.15s ease, background 0.15s ease;
}

.analysis-shot-card.is-selected {
  border-color: var(--primary);
  background: var(--surface-card);
}

.analysis-shot-card.is-pending {
  border-left: 3px solid #f59e0b;
}

.analysis-shot-card.has-range-error {
  border-color: var(--danger-border);
}

.card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-sub);
}

.pick {
  display: flex;
  align-items: center;
  gap: 4px;
  cursor: pointer;
}

.shot-index {
  font-weight: 700;
  color: var(--text-hero);
}

.shot-id {
  font-size: 10.5px;
  color: var(--text-muted);
}

.shot-time {
  font-family: monospace;
  font-size: 11.5px;
  color: var(--text-hero);
}

.dur-chip,
.len-chip {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--surface-card);
  color: var(--text-sub);
  border: 1px solid var(--border-subtle);
}

.pending-chip {
  margin-left: auto;
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: rgba(245, 158, 11, 0.14);
  color: #b45309;
}

.card-body {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.thumb {
  width: 132px;
  height: 74px;
  flex: 0 0 auto;
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--surface-alt);
  display: flex;
  align-items: center;
  justify-content: center;
}

.thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.thumb-empty {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 10.5px;
  color: var(--text-muted);
  border: 1px dashed var(--border-subtle);
  border-radius: var(--radius-sm);
  box-sizing: border-box;
}

.facts {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.fact-line {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-size: 11.5px;
  line-height: 1.45;
  min-width: 0;
}

.fact-line .k {
  flex: 0 0 auto;
  color: var(--text-muted);
  min-width: 62px;
}

.fact-line .v {
  color: var(--text-sub);
  word-break: break-word;
}

.fact-line .v.strong {
  color: var(--text-hero);
  font-weight: 600;
}

.fact-line .v.warn {
  color: #b45309;
}

.conf {
  font-size: 10.5px;
  color: var(--text-muted);
  padding: 0 4px;
  border-radius: 3px;
  background: var(--surface-card);
}

.muted {
  font-size: 10.5px;
  color: var(--text-muted);
}

.range-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-muted);
  flex-wrap: wrap;
}

.range-row .k {
  min-width: 62px;
}

.input-xs {
  height: 24px;
  padding: 0 6px;
  font-size: 11.5px;
  width: 62px;
}

.tilde {
  color: var(--text-muted);
}

.range-error {
  color: var(--danger-text);
  font-size: 11px;
}

.evidence {
  font-size: 11px;
  color: var(--text-muted);
}

.evidence summary {
  cursor: pointer;
  user-select: none;
}

.evidence ul {
  margin: 4px 0 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 120px;
  overflow-y: auto;
}
</style>
