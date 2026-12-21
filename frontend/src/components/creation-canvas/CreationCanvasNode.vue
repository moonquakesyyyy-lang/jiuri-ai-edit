<script setup lang="ts">
import { computed, ref } from 'vue';
import { Handle, Position, type HandleConnectable } from '@vue-flow/core';
import { ChevronDown, FileAudio, Film, Maximize2, Table2, UserRound } from 'lucide-vue-next';
import { resolveStreamMediaUrl } from '@/services/generation-stream-api';
import type {
  CanvasNodeMediaItem,
  CreationCanvasNodeData,
  CreationCanvasNodeType,
} from '@/types/creation-canvas';
import type { CanvasNodeRunProjection } from '@/types/creation-canvas-run';
import {
  NODE_STATIC_STATUS_LABELS,
  NODE_TYPE_LABELS,
  RUNTIME_STATE_LABELS,
} from './canvas-graph-utils';

const props = defineProps<{
  id: string;
  type?: CreationCanvasNodeType | string;
  selected?: boolean;
  data?: CreationCanvasNodeData;
  projection?: CanvasNodeRunProjection | null;
  connectable?: HandleConnectable;
}>();

const emit = defineEmits<{
  (e: 'select-result', nodeId: string, index: number): void;
  (e: 'open-storyboard', nodeId: string): void;
}>();

const historyOpen = ref(false);

const nodeData = computed<CreationCanvasNodeData>(() => props.data ?? {
  title: '',
  description: '',
  revision: 1,
  status: 'ready',
  refs: [],
});

const nodeType = computed<CreationCanvasNodeType>(() => {
  if (
    props.type === 'asset' ||
    props.type === 'storyboard' ||
    props.type === 'generation' ||
    props.type === 'review' ||
    props.type === 'character'
  ) {
    return props.type;
  }
  return 'asset';
});

const typeLabel = computed(() => NODE_TYPE_LABELS[nodeType.value]);
const staticStatusLabel = computed(() => NODE_STATIC_STATUS_LABELS[nodeData.value.status] ?? nodeData.value.status);
const runtimeState = computed(() => props.projection?.runtime_state ?? 'idle');
const showRuntimeBadge = computed(() => Boolean(props.projection && runtimeState.value !== 'idle'));
const runtimeLabel = computed(() => RUNTIME_STATE_LABELS[runtimeState.value] ?? runtimeState.value);

const resultList = computed<CanvasNodeMediaItem[]>(() => {
  if (Array.isArray(nodeData.value.results) && nodeData.value.results.length > 0) {
    return nodeData.value.results;
  }
  return nodeData.value.media ? [nodeData.value.media] : [];
});

const activeIndex = computed(() => {
  const idx = Number(nodeData.value.active_result_index ?? 0);
  if (!Number.isInteger(idx) || idx < 0 || idx >= resultList.value.length) return 0;
  return idx;
});

const activeMedia = computed<CanvasNodeMediaItem | null>(() => resultList.value[activeIndex.value] ?? null);
const hasMultiResults = computed(() => resultList.value.length > 1);

const storyboardRows = computed(() => nodeData.value.storyboard_sheet?.rows ?? []);
const isStoryboardSheet = computed(() => nodeType.value === 'storyboard' && storyboardRows.value.length > 0);
const storyboardTotalSec = computed(() =>
  storyboardRows.value.reduce((acc, r) => acc + (Number(r.duration_sec) || 0), 0),
);

const character = computed(() => nodeData.value.character ?? null);

function toggleHistory() {
  historyOpen.value = !historyOpen.value;
}

function pickResult(idx: number) {
  historyOpen.value = false;
  emit('select-result', props.id, idx);
}

function handleDblClick() {
  if (nodeType.value === 'storyboard') {
    emit('open-storyboard', props.id);
  }
}
</script>

<template>
  <div
    class="cc-node"
    :class="[
      `cc-type-${nodeType}`,
      {
        selected,
        'cc-has-media': Boolean(activeMedia?.url),
        'cc-storyboard-card': isStoryboardSheet,
        'cc-character-card': nodeType === 'character',
      },
    ]"
    :data-node-type="nodeType"
    :data-node-id="id"
    :data-testid="`canvas-node-${id}`"
    :aria-label="`${typeLabel}：${nodeData.title}`"
    @dblclick.stop="handleDblClick"
  >
    <Handle
      id="in"
      type="target"
      :position="Position.Left"
      :connectable="connectable"
      :connectable-start="false"
      data-testid="flow-target-handle"
      @click.stop
    />

    <div class="cc-node-header">
      <span class="cc-node-type">{{ typeLabel }}</span>
      <div class="cc-header-right">
        <!-- 右上角 N ▾ 多结果归并历史切换器 -->
        <button
          v-if="hasMultiResults"
          type="button"
          class="cc-history-pill"
          :data-testid="`node-results-toggle-${id}`"
          title="切换该节点的历史生成版本"
          @click.stop="toggleHistory"
        >
          <span>{{ activeIndex + 1 }}/{{ resultList.length }}</span>
          <ChevronDown :size="11" aria-hidden="true" />
        </button>
        <button
          v-if="nodeType === 'storyboard'"
          type="button"
          class="cc-expand-sheet-btn"
          :data-testid="`node-open-storyboard-${id}`"
          title="展开分镜电子表格（可双击卡片）"
          @click.stop="emit('open-storyboard', id)"
        >
          <Maximize2 :size="11" aria-hidden="true" />
        </button>
        <span class="cc-node-rev">v{{ nodeData.revision }}</span>
      </div>
    </div>

    <!-- 多结果归并历史网格浮层 -->
    <div
      v-if="hasMultiResults && historyOpen"
      class="cc-history-popover"
      :data-testid="`node-results-grid-${id}`"
      @click.stop
    >
      <div class="cc-history-grid">
        <button
          v-for="(item, idx) in resultList"
          :key="`${item.media_id || idx}-${idx}`"
          type="button"
          class="cc-history-cell"
          :class="{ active: idx === activeIndex }"
          :data-testid="`node-result-pick-${id}-${idx}`"
          @click="pickResult(idx)"
        >
          <img
            v-if="item.kind === 'image' && item.url"
            :src="resolveStreamMediaUrl(item.url)"
            :alt="`版本 ${idx + 1}`"
          />
          <span v-else class="cc-history-fallback">
            <Film v-if="item.kind === 'video'" :size="14" aria-hidden="true" />
            <FileAudio v-else :size="14" aria-hidden="true" />
            <span>#{{ idx + 1 }}</span>
          </span>
          <span class="cc-history-num">{{ idx + 1 }}</span>
        </button>
      </div>
    </div>

    <!-- 角色卡节点主体 -->
    <template v-if="nodeType === 'character'">
      <div class="cc-char-body">
        <div class="cc-char-avatar">
          <img
            v-if="character?.avatar_url"
            :src="resolveStreamMediaUrl(character.avatar_url)"
            :alt="character.name || nodeData.title"
          />
          <UserRound v-else :size="24" aria-hidden="true" />
        </div>
        <div class="cc-char-meta">
          <strong class="cc-node-title">{{ character?.name || nodeData.title }}</strong>
          <span v-if="character?.role" class="cc-char-role">{{ character.role }}</span>
          <p class="cc-node-desc">{{ character?.appearance || nodeData.description }}</p>
        </div>
      </div>
      <div v-if="character?.outfit || character?.voice_hint" class="cc-char-anchors">
        <span v-if="character?.outfit" class="cc-anchor-pill">服饰：{{ character.outfit }}</span>
        <span v-if="character?.voice_hint" class="cc-anchor-pill">声线：{{ character.voice_hint }}</span>
      </div>
    </template>

    <!-- 分镜表 576×324 摘要卡主体 -->
    <template v-else-if="isStoryboardSheet">
      <div class="cc-sb-head-line">
        <strong class="cc-node-title">{{ nodeData.title }}</strong>
        <span class="cc-sb-meta"><Table2 :size="12" aria-hidden="true" />{{ storyboardRows.length }} 镜 · {{ storyboardTotalSec.toFixed(1) }}s</span>
      </div>
      <div class="cc-sb-mini-table">
        <table>
          <thead>
            <tr>
              <th>镜号</th>
              <th>景别</th>
              <th>画面摘要</th>
              <th>台词</th>
              <th>时长</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in storyboardRows.slice(0, 4)" :key="row.id">
              <td class="cc-sb-mono">{{ row.shot_no }}</td>
              <td>{{ row.shot_size }}</td>
              <td class="cc-sb-clip">{{ row.visual || '—' }}</td>
              <td class="cc-sb-clip">{{ row.dialogue || '—' }}</td>
              <td class="cc-sb-mono">{{ row.duration_sec }}s</td>
            </tr>
          </tbody>
        </table>
        <div v-if="storyboardRows.length > 4" class="cc-sb-more">
          还有 {{ storyboardRows.length - 4 }} 镜，双击展开完整表格
        </div>
      </div>
    </template>

    <!-- 真媒体预览卡片主体（图片 / 视频 / 音频） -->
    <template v-else>
      <div v-if="activeMedia && activeMedia.url" class="cc-media-stage">
        <img
          v-if="activeMedia.kind === 'image'"
          :src="resolveStreamMediaUrl(activeMedia.url)"
          :alt="nodeData.title"
          class="cc-media-img"
        />
        <video
          v-else-if="activeMedia.kind === 'video'"
          :src="resolveStreamMediaUrl(activeMedia.url)"
          preload="metadata"
          muted
          playsinline
          class="cc-media-video"
        />
        <div v-else-if="activeMedia.kind === 'audio'" class="cc-media-audio">
          <FileAudio :size="18" aria-hidden="true" />
          <audio :src="resolveStreamMediaUrl(activeMedia.url)" controls preload="metadata" @click.stop />
        </div>
        <span v-if="activeMedia.kind === 'video'" class="cc-media-kind-tag">视频</span>
      </div>

      <strong class="cc-node-title" :title="nodeData.title">{{ nodeData.title }}</strong>
      <span class="cc-node-desc" :title="nodeData.description">{{ nodeData.description }}</span>
    </template>

    <div class="cc-node-badges">
      <span class="cc-badge cc-static" :data-status="nodeData.status">{{ staticStatusLabel }}</span>
      <span
        v-if="showRuntimeBadge"
        class="cc-badge cc-runtime"
        :data-runtime-state="runtimeState"
        data-testid="canvas-node-runtime-badge"
      >
        {{ runtimeLabel }}
      </span>
      <span
        v-if="projection?.is_stale"
        class="cc-badge cc-stale"
        data-testid="canvas-node-stale-badge"
      >
        上游已变更
      </span>
    </div>

    <Handle
      id="out"
      type="source"
      :position="Position.Right"
      :connectable="connectable"
      data-testid="flow-source-handle"
      @click.stop
    />
  </div>
</template>

<style scoped>
.cc-node {
  position: relative;
  display: grid;
  gap: 8px;
  width: 244px;
  min-height: 146px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--surface);
  color: var(--text-title);
  box-shadow: var(--shadow-sm);
  user-select: none;
  transition: border-color var(--dur-fast) var(--ease-ui), box-shadow var(--dur-fast) var(--ease-ui);
}
.cc-node.cc-has-media {
  width: 272px;
}
.cc-node.cc-character-card {
  width: 276px;
  border-color: rgba(99, 102, 241, 0.25);
}
.cc-node.cc-storyboard-card {
  width: 576px;
  min-height: 324px;
  align-content: start;
}
.cc-node:hover {
  border-color: var(--border-light);
  box-shadow: var(--shadow-md);
}
.cc-node.selected {
  border-color: var(--brand);
  box-shadow: 0 0 0 2px var(--border-glow);
}
.cc-node:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

.cc-node-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.cc-header-right {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.cc-node-type,
.cc-node-rev,
.cc-node-desc {
  color: var(--text-secondary, #71717a);
  font-size: 11px;
}
.cc-node-type { font-weight: 600; }

.cc-history-pill,
.cc-expand-sheet-btn {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 20px;
  padding: 0 6px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #f8fafc;
  color: #0f172a;
  font: inherit;
  font-size: 10.5px;
  font-weight: 600;
  cursor: pointer;
}
.cc-history-pill:hover,
.cc-expand-sheet-btn:hover { background: #e2e8f0; }

.cc-history-popover {
  position: absolute;
  top: 36px;
  right: 10px;
  z-index: 30;
  width: 210px;
  padding: 8px;
  border-radius: 12px;
  border: 1px solid rgba(15, 23, 42, 0.14);
  background: rgba(255, 255, 255, 0.98);
  box-shadow: 0 14px 36px rgba(15, 23, 42, 0.18);
}
.cc-history-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}
.cc-history-cell {
  position: relative;
  aspect-ratio: 1;
  padding: 0;
  border: 2px solid transparent;
  border-radius: 8px;
  overflow: hidden;
  background: #f1f5f9;
  cursor: pointer;
}
.cc-history-cell.active { border-color: #2563eb; }
.cc-history-cell img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.cc-history-fallback {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 100%;
  gap: 2px;
  font-size: 10px;
  color: #475569;
}
.cc-history-num {
  position: absolute;
  right: 3px;
  bottom: 3px;
  padding: 0 4px;
  border-radius: 4px;
  background: rgba(15, 23, 42, 0.72);
  color: #ffffff;
  font-size: 9.5px;
}

.cc-media-stage {
  position: relative;
  border-radius: 9px;
  overflow: hidden;
  background: #0f172a;
}
.cc-media-img,
.cc-media-video {
  width: 100%;
  height: 152px;
  object-fit: cover;
  display: block;
}
.cc-media-audio {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px;
  background: #f8fafc;
  color: #334155;
}
.cc-media-audio audio { width: 100%; height: 28px; }
.cc-media-kind-tag {
  position: absolute;
  left: 6px;
  top: 6px;
  padding: 1px 6px;
  border-radius: 5px;
  background: rgba(15, 23, 42, 0.72);
  color: #ffffff;
  font-size: 10px;
}

.cc-char-body {
  display: flex;
  align-items: center;
  gap: 10px;
}
.cc-char-avatar {
  width: 56px;
  height: 56px;
  border-radius: 12px;
  background: #eef2ff;
  color: #4f46e5;
  display: grid;
  place-items: center;
  overflow: hidden;
  flex-shrink: 0;
}
.cc-char-avatar img { width: 100%; height: 100%; object-fit: cover; }
.cc-char-meta { min-width: 0; flex: 1; display: grid; gap: 3px; }
.cc-char-role { font-size: 11px; color: #4f46e5; font-weight: 500; }
.cc-char-anchors { display: flex; flex-wrap: wrap; gap: 4px; }
.cc-anchor-pill {
  font-size: 10.5px;
  color: #334155;
  background: #f1f5f9;
  padding: 2px 7px;
  border-radius: 6px;
}

.cc-sb-head-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.cc-sb-meta {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: #475569;
  font-variant-numeric: tabular-nums;
}
.cc-sb-mini-table {
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 9px;
  overflow: hidden;
  background: #ffffff;
}
.cc-sb-mini-table table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11px;
}
.cc-sb-mini-table th {
  text-align: left;
  padding: 5px 7px;
  background: #f8fafc;
  color: #64748b;
  font-weight: 600;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}
.cc-sb-mini-table td {
  padding: 5px 7px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.05);
  color: #1e293b;
}
.cc-sb-mono { font-variant-numeric: tabular-nums; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; white-space: nowrap; }
.cc-sb-clip { max-width: 170px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cc-sb-more {
  padding: 5px 8px;
  font-size: 10.5px;
  color: #64748b;
  background: #f8fafc;
  text-align: center;
}

.cc-node-title,
.cc-node-desc {
  overflow: hidden;
  overflow-wrap: anywhere;
  text-overflow: ellipsis;
}
.cc-node-title {
  display: -webkit-box;
  max-height: 38px;
  color: var(--text-primary, #18181b);
  font-size: 13px;
  font-weight: 650;
  line-height: 1.45;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
.cc-node-desc {
  margin: 0;
  display: -webkit-box;
  max-height: 34px;
  line-height: 1.5;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
.cc-node-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  align-items: center;
}
.cc-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: 4px;
  font-size: 11px;
  background: #f4f4f5;
  color: #52525b;
}
.cc-static[data-status="ready"],
.cc-static[data-status="fixture-complete"] {
  color: #1f6f43;
  background: #eef7f1;
}
.cc-static[data-status="blocked"] {
  color: #9b4424;
  background: #fff1e9;
}
.cc-static[data-status="pending"] {
  color: #8a5a00;
  background: #fef7e0;
}
.cc-runtime[data-runtime-state="running"],
.cc-runtime[data-runtime-state="queued"],
.cc-runtime[data-runtime-state="cancelling"] {
  color: #1d4ed8;
  background: #eff6ff;
}
.cc-runtime[data-runtime-state="succeeded"] {
  color: #1f6f43;
  background: #dcfce7;
}
.cc-runtime[data-runtime-state="failed"],
.cc-runtime[data-runtime-state="interrupted"] {
  color: #b91c1c;
  background: #fef2f2;
}
.cc-runtime[data-runtime-state="pending_confirmation"],
.cc-runtime[data-runtime-state="unknown"] {
  color: #9a3412;
  background: #ffedd5;
}
.cc-stale {
  color: #92400e;
  background: #fef3c7;
}
:deep(.vue-flow__handle) {
  width: 9px;
  height: 9px;
  border: 1px solid #ffffff;
  background: #52525b;
}
:deep(.vue-flow__handle:not(.connectable)) {
  visibility: hidden;
}
:deep(.vue-flow__handle:hover) {
  background: var(--brand-color, #c65e23);
}
</style>
