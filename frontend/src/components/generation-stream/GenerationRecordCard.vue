<script setup lang="ts">
import { computed, ref } from 'vue';
import {
  AlertTriangle,
  Copy,
  Download,
  Edit3,
  Expand,
  FileAudio,
  Film,
  ImagePlus,
  Loader2,
  PanelsTopLeft,
  RefreshCw,
  RotateCcw,
  Trash2,
  XCircle,
} from 'lucide-vue-next';
import { resolveStreamMediaUrl } from '@/services/generation-stream-api';
import { resolveVendorMeta } from '@/components/settings/channel-hub/vendor-icons';
import type {
  GenerationPluginJob,
  GenerationRecord,
  PluginJobOutput,
  SendToCanvasItem,
  UploadedRefMedia,
} from '@/types/generation-stream';

const props = defineProps<{
  record: GenerationRecord;
  nowMs: number;
}>();

const emit = defineEmits<{
  (e: 'use-reference', refMedia: UploadedRefMedia): void;
  (e: 're-edit', record: GenerationRecord): void;
  (e: 'regenerate', record: GenerationRecord): void;
  (e: 'send-to-canvas', items: SendToCanvasItem[]): void;
  (e: 'retry-job', jobId: string): void;
  (e: 'cancel-job', jobId: string): void;
  (e: 'delete-record', recordId: string): void;
  (e: 'preview-image', payload: { url: string; output: PluginJobOutput; record: GenerationRecord }): void;
}>();

const expandedPrompt = ref(false);
const copiedText = ref(false);

const kindLabel = computed(() => {
  const map: Record<string, string> = { image: '图片', video: '视频', audio: '音频', text: '文本' };
  return map[props.record.kind] || props.record.kind;
});

const paramTags = computed(() => {
  const ui = props.record.input?._ui_params || props.record.input || {};
  const tags: string[] = [];
  if (ui.ratio || props.record.input?.aspect_ratio) tags.push(String(ui.ratio || props.record.input?.aspect_ratio));
  if (ui.duration || props.record.input?.duration) tags.push(`${ui.duration || props.record.input?.duration}s`);
  if (ui.resolution || props.record.input?.resolution) tags.push(String(ui.resolution || props.record.input?.resolution));
  if (ui.audio === true || props.record.input?.generate_audio === true) tags.push('含声');
  if (props.record.count > 1) tags.push(`×${props.record.count}`);
  return tags;
});

const costText = computed(() => {
  if (!props.record.estimated_cost || props.record.estimated_cost <= 0) return '';
  const sym = props.record.currency === 'USD' ? '$' : props.record.currency === 'CNY' ? '¥' : `${props.record.currency} `;
  return `${sym}${props.record.estimated_cost.toFixed(props.record.estimated_cost >= 1 ? 2 : 3).replace(/0+$/, '').replace(/\.$/, '')}`;
});

const succeededCanvasItems = computed<SendToCanvasItem[]>(() => {
  const out: SendToCanvasItem[] = [];
  for (const job of props.record.jobs) {
    if (job.status !== 'succeeded') continue;
    for (const o of job.outputs) {
      out.push({
        media_id: o.media_id,
        kind: o.kind,
        prompt: props.record.prompt,
        model_label: props.record.model_label,
        text: o.text,
        url: o.url,
      });
    }
  }
  return out;
});

const gridColumns = computed(() => {
  const totalSlots = props.record.jobs.length;
  if (props.record.kind === 'text') return 1;
  if (totalSlots === 1) return 1;
  if (totalSlots === 2) return 2;
  return 2;
});

function elapsedSeconds(job: GenerationPluginJob): string {
  const base = job.started_at || props.record.created_at;
  if (!base) return '0s';
  const start = Date.parse(base);
  if (!Number.isFinite(start)) return '0s';
  const end = job.finished_at ? Date.parse(job.finished_at) : props.nowMs;
  const sec = Math.max(0, Math.floor((end - start) / 1000));
  return `${sec}s`;
}

function errorBadgeText(job: GenerationPluginJob): string {
  if (job.status === 'submit_unknown') return '状态未知（防重扣费）';
  if (job.status === 'cancelled') return '已取消';
  const clsMap: Record<string, string> = {
    moderation: '内容审核拦截',
    provider_balance: '上游余额不足',
    retryable: '上游暂时繁忙',
    timeout: '等待超时',
  };
  return clsMap[job.error_class] || '生成失败';
}

function emitUseOutputAsRef(o: PluginJobOutput) {
  if (!o.media_id || !o.url) return;
  emit('use-reference', {
    media_id: o.media_id,
    media_type: o.kind === 'video' ? 'video' : o.kind === 'audio' ? 'audio' : 'image',
    mime: o.mime || 'image/png',
    file_name: o.file_name || `${o.media_id}.png`,
    size_bytes: o.size_bytes || 0,
    url: o.url,
  });
}

function emitSendOne(o: PluginJobOutput) {
  emit('send-to-canvas', [
    {
      media_id: o.media_id,
      kind: o.kind,
      prompt: props.record.prompt,
      model_label: props.record.model_label,
      text: o.text,
      url: o.url,
    },
  ]);
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    copiedText.value = true;
    setTimeout(() => { copiedText.value = false; }, 1400);
  } catch {
    // 忽略无剪贴板权限
  }
}

function formatTime(iso: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(11, 16);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}
</script>

<template>
  <article class="rec-card" :data-testid="`gen-record-${record.record_id}`">
    <header class="rec-head">
      <div class="rec-head-meta">
        <span class="rec-kind-pill">{{ kindLabel }}</span>
        <span
          class="rec-vendor-dot"
          :style="{ background: resolveVendorMeta(record.vendor, record.model_label).bg, color: resolveVendorMeta(record.vendor, record.model_label).fg }"
        >
          {{ resolveVendorMeta(record.vendor, record.model_label).glyph }}
        </span>
        <strong class="rec-model-label">{{ record.model_label }}</strong>
        <span v-for="t in paramTags" :key="t" class="rec-param-tag">{{ t }}</span>
        <span v-if="costText" class="rec-cost-pill">{{ costText }}</span>
      </div>
      <span class="rec-time">{{ formatTime(record.created_at) }}</span>
    </header>

    <!-- 本次提交所用的参考素材缩略条 -->
    <div v-if="record.references.length" class="rec-refs">
      <button
        v-for="r in record.references"
        :key="r.media_id"
        type="button"
        class="rec-ref-mini"
        title="点击加入参考槽"
        @click="emit('use-reference', r)"
      >
        <img v-if="r.media_type === 'image'" :src="resolveStreamMediaUrl(r.url)" :alt="r.file_name" />
        <Film v-else-if="r.media_type === 'video'" :size="14" aria-hidden="true" />
        <FileAudio v-else :size="14" aria-hidden="true" />
        <span>{{ r.file_name }}</span>
      </button>
    </div>

    <!-- 提示词 -->
    <div v-if="record.prompt" class="rec-prompt-wrap">
      <p class="rec-prompt" :class="{ collapsed: !expandedPrompt && record.prompt.length > 160 }">
        {{ record.prompt }}
      </p>
      <button
        v-if="record.prompt.length > 160"
        type="button"
        class="rec-expand-btn"
        @click="expandedPrompt = !expandedPrompt"
      >
        {{ expandedPrompt ? '收起' : '展开' }}
      </button>
    </div>

    <!-- 1-4 格结果区 -->
    <div class="rec-grid" :style="{ gridTemplateColumns: `repeat(${gridColumns}, minmax(0, 1fr))` }">
      <div
        v-for="job in record.jobs"
        :key="job.job_id"
        class="rec-slot"
        :class="[`status-${job.status}`, `kind-${job.kind}`]"
        :data-testid="`gen-slot-${job.job_id}`"
      >
        <!-- 排队 / 运行中 -->
        <div v-if="job.status === 'queued' || job.status === 'running'" class="rec-slot-pending">
          <Loader2 :size="20" class="rec-spin" aria-hidden="true" />
          <strong>{{ job.status === 'queued' ? '排队中' : `生成中 ${job.progress}%` }}</strong>
          <small>{{ elapsedSeconds(job) }}</small>
          <div class="rec-progress-track">
            <div class="rec-progress-bar" :style="{ width: `${Math.max(8, job.progress)}%` }" />
          </div>
          <button
            type="button"
            class="rec-mini-btn"
            data-testid="slot-cancel-btn"
            @click="emit('cancel-job', job.job_id)"
          >
            <XCircle :size="13" aria-hidden="true" />取消
          </button>
        </div>

        <!-- 失败 / submit_unknown / 取消 -->
        <div v-else-if="job.status !== 'succeeded'" class="rec-slot-error">
          <AlertTriangle :size="18" class="rec-err-icon" aria-hidden="true" />
          <span class="rec-err-badge">{{ errorBadgeText(job) }}</span>
          <p class="rec-err-msg">{{ job.error_message || '任务未完成' }}</p>
          <button
            type="button"
            class="rec-mini-btn rec-mini-retry"
            data-testid="slot-retry-btn"
            @click="emit('retry-job', job.job_id)"
          >
            <RotateCcw :size="13" aria-hidden="true" />重跑此格
          </button>
        </div>

        <!-- 成功产物（可能含多个） -->
        <template v-else>
          <div v-for="(out, idx) in job.outputs" :key="`${job.job_id}-${idx}`" class="rec-output-item">
            <template v-if="out.kind === 'image'">
              <button
                type="button"
                class="rec-img-btn"
                title="点击放大查看"
                @click="emit('preview-image', { url: resolveStreamMediaUrl(out.url), output: out, record })"
              >
                <img :src="resolveStreamMediaUrl(out.url)" :alt="record.prompt || '生成图片'" class="rec-media-img" />
              </button>
            </template>

            <template v-else-if="out.kind === 'video'">
              <video
                :src="resolveStreamMediaUrl(out.url)"
                controls
                preload="metadata"
                class="rec-media-video"
              />
            </template>

            <template v-else-if="out.kind === 'audio'">
              <div class="rec-media-audio">
                <FileAudio :size="22" aria-hidden="true" />
                <audio :src="resolveStreamMediaUrl(out.url)" controls preload="metadata" />
              </div>
            </template>

            <template v-else-if="out.kind === 'text'">
              <div class="rec-media-text">
                <pre>{{ out.text }}</pre>
                <button type="button" class="rec-mini-btn" @click="copyText(out.text || '')">
                  <Copy :size="12" aria-hidden="true" />{{ copiedText ? '已复制' : '复制全文' }}
                </button>
              </div>
            </template>

            <!-- 悬停与键盘聚焦均可见的产物操作栏 -->
            <div v-if="out.kind !== 'text'" class="rec-slot-actions">
              <button
                v-if="out.media_id"
                type="button"
                class="rec-action-chip"
                data-testid="slot-use-ref"
                title="用作参考素材"
                @click="emitUseOutputAsRef(out)"
              >
                <ImagePlus :size="13" aria-hidden="true" /><span>用作参考</span>
              </button>
              <button
                v-if="out.kind === 'image'"
                type="button"
                class="rec-action-chip"
                title="查看大图"
                @click="emit('preview-image', { url: resolveStreamMediaUrl(out.url), output: out, record })"
              >
                <Expand :size="13" aria-hidden="true" />
              </button>
              <a
                v-if="out.download_url"
                :href="resolveStreamMediaUrl(out.download_url)"
                :download="out.file_name || 'output'"
                class="rec-action-chip"
                title="下载到本地"
              >
                <Download :size="13" aria-hidden="true" />
              </a>
              <button
                type="button"
                class="rec-action-chip rec-action-primary"
                data-testid="slot-send-canvas"
                title="发送到创作画布"
                @click="emitSendOne(out)"
              >
                <PanelsTopLeft :size="13" aria-hidden="true" /><span>发到画布</span>
              </button>
            </div>
          </div>
        </template>
      </div>
    </div>

    <!-- 记录级操作行 -->
    <footer class="rec-footer">
      <button type="button" class="rec-foot-btn" data-testid="record-re-edit" @click="emit('re-edit', record)">
        <Edit3 :size="13" aria-hidden="true" />重新编辑
      </button>
      <button type="button" class="rec-foot-btn" data-testid="record-regenerate" @click="emit('regenerate', record)">
        <RefreshCw :size="13" aria-hidden="true" />再次生成
      </button>
      <button
        v-if="succeededCanvasItems.length > 0"
        type="button"
        class="rec-foot-btn"
        data-testid="record-send-canvas"
        @click="emit('send-to-canvas', succeededCanvasItems)"
      >
        <PanelsTopLeft :size="13" aria-hidden="true" />发到画布
      </button>
      <button
        type="button"
        class="rec-foot-btn rec-foot-danger"
        data-testid="record-delete"
        @click="emit('delete-record', record.record_id)"
      >
        <Trash2 :size="13" aria-hidden="true" />删除
      </button>
    </footer>
  </article>
</template>

<style scoped>
.rec-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border-radius: 16px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: #ffffff;
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.03);
}
.rec-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.rec-head-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}
.rec-kind-pill {
  font-size: 11px;
  font-weight: 600;
  color: #334155;
  background: #f1f5f9;
  padding: 2px 7px;
  border-radius: 6px;
}
.rec-vendor-dot {
  width: 18px;
  height: 18px;
  border-radius: 5px;
  font-size: 10px;
  font-weight: 700;
  display: inline-grid;
  place-items: center;
}
.rec-model-label {
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
}
.rec-param-tag {
  font-size: 11px;
  color: #64748b;
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.06);
  padding: 1px 6px;
  border-radius: 6px;
}
.rec-cost-pill {
  font-size: 11px;
  color: #0f766e;
  background: #f0fdfa;
  padding: 1px 6px;
  border-radius: 6px;
  font-variant-numeric: tabular-nums;
}
.rec-time {
  font-size: 11px;
  color: #94a3b8;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.rec-refs {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  scroll-snap-type: x mandatory;
}
.rec-ref-mini {
  flex: 0 0 auto;
  scroll-snap-align: start;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 7px 3px 3px;
  border-radius: 8px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: #f8fafc;
  color: #334155;
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.rec-ref-mini img {
  width: 24px;
  height: 24px;
  border-radius: 5px;
  object-fit: cover;
}
.rec-ref-mini span {
  max-width: 110px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rec-prompt-wrap {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
}
.rec-prompt {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.65;
  color: #1e293b;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.rec-prompt.collapsed {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.rec-expand-btn {
  border: 0;
  padding: 0;
  background: transparent;
  color: #2563eb;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.rec-grid {
  display: grid;
  gap: 10px;
}
.rec-slot {
  position: relative;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.07);
  background: #f8fafc;
  overflow: hidden;
  min-height: 168px;
  display: flex;
  flex-direction: column;
}
.rec-slot.kind-text { min-height: 80px; }

.rec-slot-pending,
.rec-slot-error {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 20px 14px;
  text-align: center;
}
.rec-slot-pending strong { font-size: 13px; color: #0f172a; }
.rec-slot-pending small { font-size: 11.5px; color: #64748b; font-variant-numeric: tabular-nums; }
.rec-progress-track {
  width: min(180px, 80%);
  height: 5px;
  border-radius: 999px;
  background: #e2e8f0;
  overflow: hidden;
}
.rec-progress-bar {
  height: 100%;
  background: #0f172a;
  border-radius: 999px;
  transition: width 260ms ease-out;
}
.rec-err-icon { color: #d97706; }
.rec-err-badge {
  font-size: 11.5px;
  font-weight: 600;
  color: #b45309;
  background: #fef3c7;
  padding: 2px 8px;
  border-radius: 999px;
}
.rec-err-msg {
  margin: 0;
  font-size: 12px;
  color: #64748b;
  max-width: 340px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.rec-mini-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #334155;
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: background-color 140ms ease-out, scale 140ms ease-out;
}
.rec-mini-btn:hover { background: #f1f5f9; }
.rec-mini-btn:active { scale: 0.96; }

.rec-output-item {
  position: relative;
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
}
.rec-img-btn {
  border: 0;
  padding: 0;
  background: transparent;
  cursor: zoom-in;
  display: block;
  width: 100%;
}
.rec-media-img {
  display: block;
  width: 100%;
  max-height: 400px;
  object-fit: cover;
}
.rec-media-video {
  width: 100%;
  max-height: 400px;
  background: #0f172a;
  display: block;
}
.rec-media-audio {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 18px 14px;
  color: #334155;
}
.rec-media-audio audio { flex: 1; min-width: 0; }
.rec-media-text {
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}
.rec-media-text pre {
  margin: 0;
  white-space: pre-wrap;
  font: inherit;
  font-size: 13px;
  line-height: 1.65;
  color: #0f172a;
}

/* 遵循无障碍规范：悬停、键盘 focus-within、无悬停触屏设备都可见 */
.rec-slot-actions {
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: 8px;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 5px;
  flex-wrap: wrap;
  opacity: 0;
  transition: opacity 150ms ease-out;
}
.rec-output-item:hover .rec-slot-actions,
.rec-output-item:focus-within .rec-slot-actions {
  opacity: 1;
}
@media (hover: none) {
  .rec-slot-actions { opacity: 1; }
}

.rec-action-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 9px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.25);
  background: rgba(15, 23, 42, 0.76);
  backdrop-filter: blur(8px);
  color: #ffffff;
  font: inherit;
  font-size: 11.5px;
  text-decoration: none;
  cursor: pointer;
  transition: background-color 130ms ease-out, scale 130ms ease-out;
}
.rec-action-chip:hover { background: rgba(15, 23, 42, 0.92); }
.rec-action-chip:active { scale: 0.96; }
.rec-action-primary {
  background: rgba(37, 99, 235, 0.88);
}
.rec-action-primary:hover { background: #1d4ed8; }

.rec-footer {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  padding-top: 6px;
  border-top: 1px solid rgba(15, 23, 42, 0.05);
}
.rec-foot-btn {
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
  cursor: pointer;
  transition: background-color 140ms ease-out, color 140ms ease-out, scale 140ms ease-out;
}
.rec-foot-btn:hover { background: #f1f5f9; color: #0f172a; }
.rec-foot-btn:active { scale: 0.97; }
.rec-foot-danger { margin-left: auto; }
.rec-foot-danger:hover { background: #fef2f2; color: #dc2626; }

button:focus-visible,
a:focus-visible {
  outline: 2px solid #0f172a;
  outline-offset: 2px;
}

.rec-spin { animation: rec-spin 1s linear infinite; color: #0f172a; }
@keyframes rec-spin { to { transform: rotate(360deg); } }
</style>
