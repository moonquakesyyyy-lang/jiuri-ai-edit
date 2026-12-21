<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  AlertTriangle,
  ExternalLink,
  Film,
  Loader2,
  Play,
  RefreshCw,
  Scissors,
  ShieldAlert,
  Sparkles,
  Table2,
  Upload,
} from 'lucide-vue-next';
import { generationStreamApi } from '@/services/generation-stream-api';
import type {
  CanvasCharacterCard,
  CanvasNodeMediaItem,
  CreationCanvasAction,
  CreationCanvasNode,
  CreationCanvasNodeStatus,
} from '@/types/creation-canvas';

const props = defineProps<{
  node: CreationCanvasNode | null;
  actionKind: CreationCanvasAction | null;
  actionLabel: string;
  actionEnabled: boolean;
  flowState: string;
  flowReason: string;
  result: { result: { ok: boolean; tool: string; result: Record<string, unknown>; [key: string]: unknown } } | null;
  receiptState: 'pending' | 'done' | null;
  receiptRunId: string;
  requestPending: boolean;
  readOnly?: boolean;
  canvasRevision: number;
  runBusy?: boolean;
  runMessage?: string;
  saved: boolean;
  awaitingFlow: boolean;
}>();

const emit = defineEmits<{
  'update-node': [nodeId: string, patch: { title: string; description: string; status: CreationCanvasNodeStatus }];
  'update-character': [nodeId: string, character: CanvasCharacterCard];
  'select-result': [nodeId: string, index: number];
  'open-storyboard': [nodeId: string];
  'capture-frame': [nodeId: string, mediaId: string, position: 'last' | 'first'];
  'send-to-direct-gen': [media: CanvasNodeMediaItem];
  'continue-step': [nodeId: string];
  recover: [];
  'open-original-flow': [];
}>();

const titleDraft = ref('');
const descDraft = ref('');
const statusDraft = ref<CreationCanvasNodeStatus>('ready');
const charDraft = ref<CanvasCharacterCard>({ name: '', role: '', appearance: '', outfit: '', voice_hint: '' });
const uploadingAvatar = ref(false);
const inspectingVideo = ref(false);
const videoMeta = ref<{ duration?: number; width?: number; height?: number; fps?: number; video_codec?: string } | null>(null);
const capturingFrame = ref(false);

const activeMedia = computed<CanvasNodeMediaItem | null>(() => {
  const n = props.node;
  if (!n) return null;
  const list = n.data.results;
  if (Array.isArray(list) && list.length > 0) {
    const idx = Number(n.data.active_result_index ?? 0);
    return list[idx] ?? list[0];
  }
  return n.data.media ?? null;
});

watch(() => props.node, node => {
  titleDraft.value = node?.data.title ?? '';
  descDraft.value = node?.data.description ?? '';
  statusDraft.value = node?.data.status ?? 'ready';
  videoMeta.value = null;
  if (node?.type === 'character') {
    const c = node.data.character;
    charDraft.value = {
      name: c?.name ?? node.data.title,
      role: c?.role ?? '',
      appearance: c?.appearance ?? '',
      outfit: c?.outfit ?? '',
      voice_hint: c?.voice_hint ?? '',
      avatar_media_id: c?.avatar_media_id,
      avatar_url: c?.avatar_url,
    };
  }
}, { immediate: true });

async function inspectCurrentVideo() {
  const mid = activeMedia.value?.media_id;
  if (!mid || inspectingVideo.value) return;
  inspectingVideo.value = true;
  try {
    const res = await generationStreamApi.inspectMedia(mid);
    videoMeta.value = {
      duration: res.duration,
      width: res.width,
      height: res.height,
      fps: res.fps,
      video_codec: res.video_codec,
    };
  } catch {
    videoMeta.value = null;
  } finally {
    inspectingVideo.value = false;
  }
}

function triggerCapture(position: 'last' | 'first') {
  const mid = activeMedia.value?.media_id;
  if (!props.node || !mid || capturingFrame.value) return;
  capturingFrame.value = true;
  emit('capture-frame', props.node.id, mid, position);
  setTimeout(() => { capturingFrame.value = false; }, 1200);
}

async function onAvatarUpload(ev: Event) {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file || !props.node) return;
  uploadingAvatar.value = true;
  try {
    const uploaded = await generationStreamApi.uploadReference(file);
    charDraft.value = {
      ...charDraft.value,
      avatar_media_id: uploaded.media_id,
      avatar_url: uploaded.url,
    };
    emit('update-character', props.node.id, { ...charDraft.value });
  } finally {
    uploadingAvatar.value = false;
    input.value = '';
  }
}

function saveCharacter() {
  if (!props.node || props.readOnly) return;
  emit('update-character', props.node.id, { ...charDraft.value });
}

const hasEdits = computed(() => Boolean(props.node && (titleDraft.value.trim() !== props.node.data.title
  || descDraft.value.trim() !== props.node.data.description || statusDraft.value !== props.node.data.status)));

function saveNodeEdits() {
  if (!props.node || props.readOnly) return;
  emit('update-node', props.node.id, { title: titleDraft.value.trim() || props.node.data.title,
    description: descDraft.value.trim(), status: statusDraft.value });
}

const confirmationSummary = computed(() => {
  const raw = props.result?.result?.result?.confirmation;
  if (!raw || typeof raw !== 'object') return '请在原作品中核对本次操作详情后确认。';
  const info = raw as Record<string, unknown>;
  const parts = [info.title, info.summary, info.action, info.confirmation_id]
    .map(v => (typeof v === 'string' ? v.trim() : ''))
    .filter(Boolean);
  return parts.length ? parts.join(' / ') : '请在原作品中核对本次操作详情后确认。';
});
</script>

<template>
  <aside class="cc-inspector" data-testid="canvas-inspector" aria-label="画布节点检查器">
    <div v-if="!node" class="cc-inspector-empty" data-testid="canvas-inspector-empty">
      <strong>点选任意节点查看详情</strong>
      <p>可编辑节点标题与备注、查看关联素材，并直接推进当前作品步骤。</p>
    </div>

    <div v-else class="cc-inspector-body">
      <header class="cc-inspector-header">
        <div>
          <span class="cc-inspector-tag">{{ { asset: '素材引用', storyboard: '分镜方案', generation: '生成任务', review: '人工审核', character: '角色卡' }[node.type] }}</span>
          <h3>{{ node.data.title }}</h3>
        </div>
        <span class="cc-inspector-rev">节点 v{{ node.data.revision }} / 画布 v{{ canvasRevision }}</span>
      </header>

      <section class="cc-panel-block" aria-label="节点基本属性">
        <label class="cc-field"><span>标题</span><input v-model="titleDraft" type="text" data-testid="canvas-inspector-title" :disabled="readOnly" /></label>
        <label class="cc-field"><span>备注说明</span><textarea v-model="descDraft" rows="3" data-testid="canvas-inspector-description" :disabled="readOnly" /></label>
        <label class="cc-field"><span>核对状态</span>
          <select v-model="statusDraft" data-testid="canvas-inspector-status" :disabled="readOnly">
            <option value="ready">已核对</option><option value="blocked">依赖已更新</option>
            <option value="pending">待审核</option><option value="fixture-complete">已完成</option>
          </select>
        </label>
        <button type="button" class="cc-btn cc-btn-primary" data-testid="canvas-inspector-apply"
          :disabled="readOnly || !hasEdits" @click="saveNodeEdits">保存节点修改</button>
      </section>

      <!-- 分镜表电子表格入口 -->
      <section v-if="node.type === 'storyboard'" class="cc-panel-block" aria-label="分镜表格">
        <div class="cc-block-title">分镜电子表格</div>
        <button
          type="button"
          class="cc-btn cc-btn-primary"
          data-testid="inspector-open-storyboard"
          @click="emit('open-storyboard', node.id)"
        >
          <Table2 :size="13" aria-hidden="true" />
          {{ node.data.storyboard_sheet?.rows?.length ? `展开分镜表（${node.data.storyboard_sheet.rows.length} 镜）` : '创建并编辑分镜表' }}
        </button>
      </section>

      <!-- 角色卡锚点属性 -->
      <section v-if="node.type === 'character'" class="cc-panel-block" aria-label="角色卡锚点">
        <div class="cc-block-title">角色视觉与声线锚点</div>
        <label class="cc-field"><span>角色名</span><input v-model="charDraft.name" type="text" data-testid="inspector-char-name" :disabled="readOnly" /></label>
        <label class="cc-field"><span>身份定位</span><input v-model="charDraft.role" type="text" placeholder="主角 / 旁白 / 测评主播" :disabled="readOnly" /></label>
        <label class="cc-field"><span>外观特征</span><textarea v-model="charDraft.appearance" rows="2" placeholder="发色、五官、年龄、气质" data-testid="inspector-char-appearance" :disabled="readOnly" /></label>
        <label class="cc-field"><span>固定服饰</span><input v-model="charDraft.outfit" type="text" placeholder="米白色风衣、金丝眼镜" :disabled="readOnly" /></label>
        <label class="cc-field"><span>声线提示</span><input v-model="charDraft.voice_hint" type="text" placeholder="沉稳清亮青年男声" :disabled="readOnly" /></label>
        <div class="cc-action-row">
          <label class="cc-btn cc-btn-secondary">
            <Upload :size="13" aria-hidden="true" />{{ uploadingAvatar ? '上传中…' : '上传定妆照' }}
            <input type="file" accept="image/*" style="display: none" :disabled="readOnly || uploadingAvatar" @change="onAvatarUpload" />
          </label>
          <button type="button" class="cc-btn cc-btn-primary" data-testid="inspector-char-save" :disabled="readOnly" @click="saveCharacter">
            保存角色锚点
          </button>
        </div>
      </section>

      <!-- 媒体结果与本地 FFmpeg 截尾帧续镜 -->
      <section v-if="activeMedia && activeMedia.media_id" class="cc-panel-block" aria-label="媒体与续镜工具">
        <div class="cc-block-title">
          <span>媒体工具</span>
          <span v-if="(node.data.results?.length ?? 0) > 1" class="cc-runtime-pill">
            {{ (node.data.active_result_index ?? 0) + 1 }} / {{ node.data.results?.length }}
          </span>
        </div>
        <div v-if="(node.data.results?.length ?? 0) > 1" class="cc-action-row">
          <button
            v-for="(_, rIdx) in node.data.results"
            :key="rIdx"
            type="button"
            class="cc-btn"
            :class="{ 'cc-btn-primary': (node.data.active_result_index ?? 0) === rIdx }"
            @click="emit('select-result', node.id, rIdx)"
          >
            版本 {{ rIdx + 1 }}
          </button>
        </div>
        <div v-if="activeMedia.kind === 'video'" class="cc-action-row">
          <button
            type="button"
            class="cc-btn cc-btn-primary"
            data-testid="inspector-capture-tail"
            :disabled="readOnly || capturingFrame"
            @click="triggerCapture('last')"
          >
            <Loader2 v-if="capturingFrame" :size="13" class="cc-spin" aria-hidden="true" />
            <Scissors v-else :size="13" aria-hidden="true" />
            截尾帧续镜
          </button>
          <button
            type="button"
            class="cc-btn cc-btn-secondary"
            data-testid="inspector-capture-head"
            :disabled="readOnly || capturingFrame"
            @click="triggerCapture('first')"
          >
            截首帧
          </button>
          <button
            type="button"
            class="cc-btn cc-btn-secondary"
            data-testid="inspector-inspect-video"
            :disabled="inspectingVideo"
            @click="inspectCurrentVideo"
          >
            <Film :size="13" aria-hidden="true" />{{ inspectingVideo ? '探测中…' : '视频参数' }}
          </button>
        </div>
        <p v-if="videoMeta" class="cc-muted" data-testid="inspector-video-meta">
          {{ videoMeta.width }}×{{ videoMeta.height }} · {{ videoMeta.duration }}s · {{ videoMeta.fps }}fps · {{ videoMeta.video_codec }}
        </p>
        <button
          type="button"
          class="cc-btn cc-btn-secondary"
          data-testid="inspector-continue-direct-gen"
          @click="emit('send-to-direct-gen', activeMedia)"
        >
          <Sparkles :size="13" aria-hidden="true" />用作参考继续生成
        </button>
      </section>

      <section class="cc-panel-block" aria-label="关联素材与引用">
        <div class="cc-block-title">关联素材与引用</div>
        <ul v-if="node.data.refs.length" class="cc-ref-list"><li v-for="item in node.data.refs" :key="item"><code>{{ item }}</code></li></ul>
        <p v-else class="cc-muted">暂无关联引用</p>
      </section>

      <section class="cc-panel-block cc-run-block" aria-label="当前创作流程执行">
        <div class="cc-block-title"><span>当前作品步骤</span><span class="cc-runtime-pill" data-testid="inspector-runtime-state">{{ flowState }}</span></div>
        <p v-if="actionKind" class="cc-action-description" data-testid="inspector-current-action">{{ actionLabel }}（{{ actionKind }}）</p>
        <p v-else class="cc-action-description" data-testid="inspector-current-action">{{ awaitingFlow ? '正在同步当前作品步骤…' : '该节点暂无可直接触发的步骤。' }}</p>
        <p v-if="flowReason" class="cc-warning-box" data-testid="inspector-flow-reason"><AlertTriangle :size="14" aria-hidden="true" />{{ flowReason }}</p>

        <div v-if="requestPending" class="cc-recovery-box" data-testid="inspector-recovery-box">
          <p><ShieldAlert :size="14" aria-hidden="true" />请求 {{ receiptRunId || '提交结果待核查' }}；可查回这次原请求。</p>
          <button type="button" class="cc-btn cc-btn-secondary" data-testid="inspector-recover-run"
            :disabled="runBusy" @click="emit('recover')"><RefreshCw :size="13" aria-hidden="true" />核查原请求</button>
        </div>
        <div v-else-if="actionKind" class="cc-action-row">
          <button type="button" class="cc-btn cc-btn-primary" data-testid="inspector-prepare-run"
            :disabled="readOnly || runBusy || !saved || !actionEnabled || flowState === 'waiting_confirmation' || awaitingFlow"
            @click="emit('continue-step', node.id)"><Play :size="13" aria-hidden="true" />{{ saved ? '继续当前步骤' : '保存后继续' }}</button>
          <span v-if="!saved" class="cc-muted">保存完成后可继续</span>
          <span v-else-if="flowState === 'waiting_confirmation'" class="cc-muted">请前往原作品确认后再执行</span>
        </div>

        <template v-if="receiptState && result">
          <p v-if="result.result.result.requires_confirmation === true" class="cc-confirmation-card" data-testid="inspector-confirmation-card">
            等待确认（{{ result.result.tool }}）：{{ confirmationSummary }}
          </p>
          <p v-else-if="result.result.ok" class="cc-result-summary" data-testid="inspector-execution-result">
            {{ result.result.tool }} / 请求 {{ receiptRunId }} / {{ receiptState === 'pending' ? '执行中' : '已完成' }}
          </p>
          <p v-else class="cc-error-box" role="alert" data-testid="inspector-execution-failure">
            {{ result.result.result.message || result.result.result.error || result.result.result.code || '当前步骤执行失败，请打开原作品查看详情。' }}
          </p>
        </template>
        <p v-if="runMessage" class="cc-run-message" :role="requestPending ? 'status' : 'alert'" data-testid="inspector-run-message">{{ runMessage }}</p>
        <button v-if="receiptState || runMessage || flowState === 'waiting_confirmation'" type="button"
          class="cc-btn cc-btn-secondary" data-testid="inspector-open-original-flow" @click="emit('open-original-flow')">
          <ExternalLink :size="13" aria-hidden="true" />打开原作品流程
        </button>
      </section>
    </div>
  </aside>
</template>

<style scoped>
.cc-inspector{width:304px;flex-shrink:0;border:1px solid var(--border);border-radius:var(--radius-card);background:var(--surface);padding:14px;display:flex;flex-direction:column;gap:12px;min-width:0}
.cc-inspector-empty,.cc-inspector-body{display:flex;flex-direction:column;gap:12px;color:var(--text-body);font-size:12px;line-height:1.6}
.cc-inspector-empty p{margin:0;color:var(--text-sub)}.cc-inspector-empty strong{color:var(--text-title);font-size:13px}
.cc-inspector-header{display:flex;flex-direction:column;gap:4px;border-bottom:1px solid var(--border-subtle);padding-bottom:10px}
.cc-inspector-tag{font-size:11px;font-weight:600;color:var(--brand)}
.cc-inspector-header h3{margin:0;font-size:14px;color:var(--text-title);overflow-wrap:anywhere}.cc-inspector-rev{font-size:11px;color:var(--text-muted);font-variant-numeric:tabular-nums}
.cc-panel-block{display:flex;flex-direction:column;gap:8px;padding-bottom:10px;border-bottom:1px solid var(--border-subtle)}.cc-panel-block:last-child{border:0;padding:0}
.cc-block-title{display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:12px;font-weight:600;color:var(--text-title)}
.cc-field{display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--text-sub)}
.cc-field input,.cc-field textarea,.cc-field select{width:100%;box-sizing:border-box;padding:6px 8px;border:1px solid var(--border-light);border-radius:var(--radius-md);background:var(--surface);color:var(--text-title);font:inherit;font-size:12px;transition:border-color var(--dur-fast) var(--ease-ui)}
.cc-field textarea{resize:vertical}
.cc-field input:focus,.cc-field textarea:focus,.cc-field select:focus{border-color:var(--border-focus);outline:none}
.cc-ref-list{margin:0;padding-left:16px;display:grid;gap:4px;font-size:11px;color:var(--text-body)}.cc-ref-list code{overflow-wrap:anywhere;font-family:ui-monospace,SFMono-Regular,Consolas,monospace}.cc-muted{margin:0;font-size:11px;color:var(--text-muted)}
.cc-runtime-pill{padding:2px 7px;border-radius:var(--radius-sm);font-size:11px;background:var(--surface-alt);color:var(--text-sub)}.cc-action-description{margin:0;font-size:12px;color:var(--text-body);overflow-wrap:anywhere}
.cc-warning-box,.cc-error-box,.cc-recovery-box,.cc-confirmation-card{display:flex;flex-direction:column;gap:6px;padding:8px 10px;border-radius:var(--radius-md);font-size:12px;line-height:1.5;margin:0;overflow-wrap:anywhere}
.cc-warning-box{flex-direction:row;align-items:flex-start;background:var(--warning-light);border:1px solid var(--warning-border);color:var(--warning-text)}.cc-error-box{background:var(--danger-light);border:1px solid var(--danger-border);color:var(--danger-text)}.cc-recovery-box{background:var(--brand-soft);border:1px solid var(--border-glow);color:var(--warning-text)}.cc-recovery-box p{margin:0;display:flex;gap:6px}
.cc-confirmation-card{background:var(--surface-alt);border:1px solid var(--border);color:var(--text-title)}.cc-result-summary{margin:0;font-size:11.5px;color:var(--text-body);overflow-wrap:anywhere}.cc-action-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.cc-run-message{margin:0;font-size:11.5px;color:var(--danger-text);overflow-wrap:anywhere}
.cc-btn{display:inline-flex;align-items:center;justify-content:center;gap:5px;min-height:30px;padding:5px 11px;border-radius:var(--radius-md);font:inherit;font-size:12px;font-weight:500;cursor:pointer;border:1px solid var(--border-light);background:var(--surface);color:var(--text-title);transition:background-color var(--dur-fast) var(--ease-ui),border-color var(--dur-fast) var(--ease-ui),color var(--dur-fast) var(--ease-ui)}.cc-btn:disabled{opacity:.45;cursor:not-allowed}
.cc-btn-primary{border-color:var(--primary);background:var(--primary);color:var(--primary-fg)}.cc-btn-primary:hover:not(:disabled){background:var(--primary-hover);border-color:var(--primary-hover)}.cc-btn-secondary:hover:not(:disabled){border-color:var(--border-focus);background:var(--surface-alt)}
.cc-spin{animation:cc-spin 1s linear infinite}@keyframes cc-spin{to{transform:rotate(360deg)}}
@media(max-width:960px){.cc-inspector{width:100%}}
</style>
