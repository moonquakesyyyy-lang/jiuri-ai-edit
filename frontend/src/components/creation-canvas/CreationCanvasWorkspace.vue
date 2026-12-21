<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { AlertTriangle, Redo2, RefreshCw, Save, Undo2 } from 'lucide-vue-next';
import { useAppStore } from '@/stores/app-state';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useProjectSpaceStore } from '@/stores/project-space-store';
import {
  freshCreationCanvasGraph,
  type CanvasCharacterCard,
  type CanvasNodeMediaItem,
  type CanvasStoryboardRow,
  type CreationCanvasDocument,
  type CreationCanvasEdge,
  type CreationCanvasNode,
  type CreationCanvasNodeStatus,
} from '@/types/creation-canvas';
import { useCreationCanvasDraft } from '@/stores/creation-canvas-store';
import { useGenerationComposerStore } from '@/stores/generation-composer-store';
import { creationCanvasRunApi } from '@/services/creation-canvas-run-api';
import { generationStreamApi } from '@/services/generation-stream-api';
import type { CanvasNodeRunProjection } from '@/types/creation-canvas-run';
import CreationCanvasFlowSurface from './CreationCanvasFlowSurface.vue';
import CreationCanvasInspector from './CreationCanvasInspector.vue';
import StoryboardSheetDialog from './StoryboardSheetDialog.vue';
import { createClientRequestId } from './canvas-graph-utils';

const props = defineProps<{
  sessionId: string;
  projectTitle: string;
  assets: Array<{ asset_id: string; name: string }>;
  plan?: { plan_id?: string; revision: number; shots: unknown[] } | null;
  confirmationIds?: string[];
  taskIds?: string[];
}>();
const appStore = useAppStore();
const handoffStore = useCreationHandoffStore();
const agentSession = useAgentSessionStore();
const projectSpaceStore = useProjectSpaceStore();
const composerStore = useGenerationComposerStore();
const storyboardDialogNodeId = ref<string | null>(null);
const storyboardDialogNode = computed<CreationCanvasNode | null>(() =>
  storyboardDialogNodeId.value
    ? currentNodes.value.find(n => n.id === storyboardDialogNodeId.value) ?? null
    : null,
);

interface HistoryEntry {
  label: string;
  nodes: CreationCanvasNode[];
  edges: CreationCanvasEdge[];
}

const MAX_HISTORY = 40;
const canvasId = computed(() => `canvas-${props.sessionId}`);
const draftRef = shallowRef<ReturnType<typeof useCreationCanvasDraft> | null>(null);
const selectedNodeId = ref<string | null>(null);
const fitRevision = ref(0);
const transientNotice = ref('');
const conflictConfirmOpen = ref(false);
const undoStack = ref<HistoryEntry[]>([]);
const redoStack = ref<HistoryEntry[]>([]);

const runBusy = computed(() => draftRef.value?.executionBusy.value ?? false);
const runMessage = computed(() => draftRef.value?.executionError.value ?? '');
const canvasFlow = computed(() => draftRef.value?.flow.value ?? null);
const execution = computed(() => draftRef.value?.receipt.value ?? null);
const requestPending = computed(() => draftRef.value?.awaitingReceipt.value ?? false);
const projectionsMap = ref<Record<string, CanvasNodeRunProjection>>({});

async function refreshProjections() {
  if (!props.sessionId) return;
  try {
    const res = await creationCanvasRunApi.getProjection(props.sessionId, canvasId.value);
    const next: Record<string, CanvasNodeRunProjection> = {};
    if (res?.nodes) {
      for (const item of res.nodes) next[item.node_id] = item;
    }
    projectionsMap.value = next;
  } catch {
    // 投影读取失败不影响画布编辑与流程执行
  }
}

function cloneGraph<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

const currentDocument = computed<CreationCanvasDocument | null>(() => draftRef.value?.document.value ?? null);
const currentNodes = computed<CreationCanvasNode[]>(() => currentDocument.value?.nodes ?? []);
const currentEdges = computed<CreationCanvasEdge[]>(() => currentDocument.value?.edges ?? []);
const draftState = computed(() => draftRef.value?.state.value ?? 'loading');
const draftError = computed(() => draftRef.value?.error.value ?? '');
const currentRevision = computed(() => currentDocument.value?.revision ?? 0);
const isConflict = computed(() => draftState.value === 'conflict');
const isReadOnly = computed(() => ['loading', 'conflict', 'error'].includes(draftState.value));
const currentActionKind = computed(() => selectedNode.value ? draftRef.value?.actionForNode(selectedNode.value.id) ?? null : null);
const canOpenOriginalFlow = computed(() => Boolean(agentSession.sessionId === props.sessionId));

const selectedNode = computed<CreationCanvasNode | null>(() => {
  if (!selectedNodeId.value) return null;
  return currentNodes.value.find(node => node.id === selectedNodeId.value) ?? null;
});

const selectedResult = computed(() => execution.value?.node_id === selectedNodeId.value ? execution.value.result : null);

const saveBadgeText = computed(() => {
  switch (draftState.value) {
    case 'loading': return '读取画布中…';
    case 'ready': return `已保存 · rev v${currentRevision.value}`;
    case 'dirty': return `有未保存修改 · 基于 v${currentRevision.value}`;
    case 'saving': return '正在保存…';
    case 'conflict': return '修订冲突（已保留本地草稿）';
    case 'error': return '保存或读取失败';
    default: return '';
  }
});

function buildInitialDocument(): CreationCanvasDocument {
  return freshCreationCanvasGraph(
    props.sessionId,
    canvasId.value,
    props.projectTitle || '当前作品',
    props.assets,
    props.plan ?? undefined,
    props.confirmationIds ?? [],
    props.taskIds ?? [],
  );
}

async function initSessionCanvas() {
  draftRef.value?.dispose();
  draftRef.value = null;
  undoStack.value = [];
  redoStack.value = [];
  selectedNodeId.value = null;
  transientNotice.value = '';
  conflictConfirmOpen.value = false;
  projectionsMap.value = {};
  if (!props.sessionId) return;

  const instance = useCreationCanvasDraft(props.sessionId, canvasId.value);
  draftRef.value = instance;
  await instance.load(buildInitialDocument());
  fitRevision.value += 1;
  void refreshProjections();
}

watch(() => props.sessionId, () => {
  void initSessionCanvas();
}, { immediate: true });

onBeforeUnmount(() => {
  draftRef.value?.dispose();
});

function pushUndoSnapshot(label: string) {
  undoStack.value.push({
    label,
    nodes: cloneGraph(currentNodes.value),
    edges: cloneGraph(currentEdges.value),
  });
  if (undoStack.value.length > MAX_HISTORY) undoStack.value.shift();
  redoStack.value = [];
}

function handleGraphChanged(label: string, nodes: CreationCanvasNode[], edges: CreationCanvasEdge[]) {
  if (!draftRef.value || isReadOnly.value) return;
  pushUndoSnapshot(label);
  transientNotice.value = '';
  const ok = draftRef.value.replaceGraph(nodes, edges);
  if (!ok) {
    undoStack.value.pop();
    transientNotice.value = draftRef.value.error.value || '修改未通过画布校验。';
  }
}

function handleUpdateNode(
  nodeId: string,
  patch: { title: string; description: string; status: CreationCanvasNodeStatus },
) {
  const nextNodes = currentNodes.value.map(node => (
    node.id === nodeId
      ? {
          ...node,
          data: {
            ...node.data,
            title: patch.title,
            description: patch.description,
            status: patch.status,
            revision: node.data.revision + 1,
          },
        }
      : node
  ));
  handleGraphChanged('编辑节点属性', nextNodes, currentEdges.value);
}

function handleSelectResult(nodeId: string, index: number) {
  const nextNodes = currentNodes.value.map(node => {
    if (node.id !== nodeId) return node;
    const list = node.data.results;
    if (!Array.isArray(list) || index < 0 || index >= list.length) return node;
    return {
      ...node,
      data: {
        ...node.data,
        active_result_index: index,
        media: list[index],
        revision: node.data.revision + 1,
      },
    };
  });
  handleGraphChanged('切换节点结果版本', nextNodes, currentEdges.value);
}

function handleUpdateCharacter(nodeId: string, character: CanvasCharacterCard) {
  const nextNodes = currentNodes.value.map(node => (
    node.id === nodeId
      ? {
          ...node,
          data: {
            ...node.data,
            title: character.name.trim() || node.data.title,
            description: character.appearance.trim() || node.data.description,
            character,
            refs: character.avatar_media_id
              ? Array.from(new Set([...node.data.refs, character.avatar_media_id]))
              : node.data.refs,
            revision: node.data.revision + 1,
          },
        }
      : node
  ));
  handleGraphChanged('更新角色卡锚点', nextNodes, currentEdges.value);
}

function handleSaveStoryboardSheet(rows: CanvasStoryboardRow[]) {
  const nid = storyboardDialogNodeId.value;
  if (!nid) return;
  const totalSec = rows.reduce((acc, r) => acc + (Number(r.duration_sec) || 0), 0);
  const nextNodes = currentNodes.value.map(node => (
    node.id === nid
      ? {
          ...node,
          data: {
            ...node.data,
            description: `${rows.length} 镜 · 总计 ${totalSec.toFixed(1)}s`,
            storyboard_sheet: { rows },
            revision: node.data.revision + 1,
          },
        }
      : node
  ));
  handleGraphChanged('保存分镜表', nextNodes, currentEdges.value);
}

async function handleCaptureFrame(nodeId: string, mediaId: string, position: 'last' | 'first') {
  const srcNode = currentNodes.value.find(n => n.id === nodeId);
  if (!srcNode) return;
  transientNotice.value = position === 'last' ? '正在调用 FFmpeg 截取尾帧…' : '正在调用 FFmpeg 截取首帧…';
  try {
    const frame = await generationStreamApi.captureMediaFrame(mediaId, { position });
    const newNodeId = `frame-${Date.now().toString(36)}`;
    const mediaItem: CanvasNodeMediaItem = {
      kind: 'image',
      media_id: frame.media_id,
      url: frame.url,
      prompt: `源自「${srcNode.data.title}」${position === 'last' ? '尾帧' : '首帧'} (${frame.at_seconds}s)`,
    };
    const frameNode: CreationCanvasNode = {
      id: newNodeId,
      type: 'generation',
      position: { x: srcNode.position.x + 340, y: srcNode.position.y },
      data: {
        title: `${srcNode.data.title} · ${position === 'last' ? '尾帧续镜' : '首帧'}`,
        description: `${frame.width}×${frame.height} · ${frame.at_seconds}s`,
        revision: 1,
        status: 'ready',
        refs: [frame.media_id],
        media: mediaItem,
        results: [mediaItem],
        active_result_index: 0,
      },
    };
    const linkEdge: CreationCanvasEdge = {
      id: `edge-${Date.now().toString(36)}`,
      source: srcNode.id,
      target: newNodeId,
      type: 'smoothstep',
      label: position === 'last' ? '截尾帧续镜' : '截首帧',
    };
    handleGraphChanged('截帧续镜', [...currentNodes.value, frameNode], [...currentEdges.value, linkEdge]);
    selectedNodeId.value = newNodeId;
    transientNotice.value = `已截取${position === 'last' ? '尾帧' : '首帧'}并在右侧生成续镜节点`;
  } catch (err) {
    transientNotice.value = (err as Error).message || '截帧失败';
  }
}

function handleSendMediaToDirectGen(media: CanvasNodeMediaItem) {
  if (!media.media_id || !media.url) return;
  composerStore.addReferenceMedia({
    media_id: media.media_id,
    media_type: media.kind === 'video' ? 'video' : media.kind === 'audio' ? 'audio' : 'image',
    mime: media.kind === 'video' ? 'video/mp4' : media.kind === 'audio' ? 'audio/mpeg' : 'image/png',
    file_name: `${media.media_id}.${media.kind === 'video' ? 'mp4' : media.kind === 'audio' ? 'mp3' : 'png'}`,
    size_bytes: 0,
    url: media.url,
  });
  composerStore.setMode('video');
  appStore.currentView = 'direct-gen';
}

function undo() {
  if (!draftRef.value || !undoStack.value.length || isReadOnly.value) return;
  const previous = undoStack.value.pop()!;
  redoStack.value.push({
    label: previous.label,
    nodes: cloneGraph(currentNodes.value),
    edges: cloneGraph(currentEdges.value),
  });
  draftRef.value.replaceGraph(previous.nodes, previous.edges);
}

function redo() {
  if (!draftRef.value || !redoStack.value.length || isReadOnly.value) return;
  const next = redoStack.value.pop()!;
  undoStack.value.push({
    label: next.label,
    nodes: cloneGraph(currentNodes.value),
    edges: cloneGraph(currentEdges.value),
  });
  draftRef.value.replaceGraph(next.nodes, next.edges);
}

async function saveNow() {
  if (!draftRef.value || isConflict.value) return;
  transientNotice.value = '';
  await draftRef.value.flush();
}

async function confirmReloadFromServer() {
  if (!draftRef.value) return;
  conflictConfirmOpen.value = false;
  undoStack.value = [];
  redoStack.value = [];
  await draftRef.value.reload();
  fitRevision.value += 1;
}

async function continueCurrentStep(nodeId: string) {
  if (!draftRef.value?.canExecute.value) return;
  const action = draftRef.value.actionForNode(nodeId);
  if (!action || !canvasFlow.value || !currentDocument.value) return;
  const previous = draftRef.value.originalRequest.value;
  const clientRequestId = previous?.node_id === nodeId && previous.canvas_revision === currentRevision.value
    && previous.node_revision === selectedNode.value?.data.revision && previous.action === action
    ? previous.client_request_id : createClientRequestId('canvas-exec');
  await draftRef.value.executeNode(nodeId, clientRequestId);
}

async function openOriginalFlow() {
  if (!canOpenOriginalFlow.value || projectSpaceStore.loading) return;
  try {
    projectSpaceStore.resetSelection();
    await projectSpaceStore.open(props.sessionId);
    if (projectSpaceStore.selected?.session_id === props.sessionId) {
      handoffStore.conversationOpen = true;
      appStore.currentView = 'projects';
    }
  } catch {
    if (draftRef.value) draftRef.value.executionError.value = '打开原作品失败。';
  }
}
</script>

<template>
  <section class="cc-workspace" data-testid="creation-canvas-workspace" aria-label="正式无限画布工作区">
    <header class="cc-workspace-bar">
      <div class="cc-status-group">
        <span class="cc-save-badge" :data-state="draftState" data-testid="canvas-save-state">
          {{ saveBadgeText }}
        </span>
        <span v-if="transientNotice" class="cc-notice" role="status" data-testid="canvas-transient-notice">
          {{ transientNotice }}
        </span>
      </div>
      <div class="cc-bar-actions">
        <button
          type="button"
          class="cc-bar-btn"
          data-testid="canvas-undo"
          :disabled="isReadOnly || !undoStack.length"
          @click="undo"
        >
          <Undo2 :size="13" aria-hidden="true" />撤销
        </button>
        <button
          type="button"
          class="cc-bar-btn"
          data-testid="canvas-redo"
          :disabled="isReadOnly || !redoStack.length"
          @click="redo"
        >
          <Redo2 :size="13" aria-hidden="true" />重做
        </button>
        <button
          type="button"
          class="cc-bar-btn"
          data-testid="canvas-save-now"
          :disabled="isReadOnly || draftState === 'ready' || draftState === 'saving'"
          @click="saveNow"
        >
          <Save :size="13" aria-hidden="true" />保存
        </button>
        <button
          type="button"
          class="cc-bar-btn"
          data-testid="canvas-refresh-runs"
          :disabled="draftState === 'loading' || runBusy"
          @click="draftRef?.refreshFlow(); void refreshProjections()"
        >
          <RefreshCw :size="13" aria-hidden="true" />刷新当前步骤
        </button>
      </div>
    </header>

    <div v-if="isConflict" class="cc-conflict-banner" role="alert" data-testid="canvas-conflict-banner">
      <div class="cc-conflict-text">
        <AlertTriangle :size="15" aria-hidden="true" />
        <span>{{ draftError || '其他窗口已保存较新的画布修订；本地草稿已保留且已暂停自动保存。' }}</span>
      </div>
      <div class="cc-conflict-actions">
        <button
          v-if="!conflictConfirmOpen"
          type="button"
          class="cc-bar-btn cc-bar-danger"
          data-testid="canvas-conflict-reload-trigger"
          @click="conflictConfirmOpen = true"
        >
          读取服务器版本…
        </button>
        <template v-else>
          <span class="cc-conflict-warn-hint" data-testid="canvas-conflict-confirm-hint">
            确认后将丢弃当前未保存的本地修改：
          </span>
          <button
            type="button"
            class="cc-bar-btn cc-bar-danger"
            data-testid="canvas-conflict-reload-confirm"
            @click="confirmReloadFromServer"
          >
            确认丢弃本地草稿并重读
          </button>
          <button
            type="button"
            class="cc-bar-btn"
            data-testid="canvas-conflict-reload-cancel"
            @click="conflictConfirmOpen = false"
          >
            保留本地草稿
          </button>
        </template>
      </div>
    </div>

    <div v-else-if="draftError" class="cc-error-banner" role="alert" data-testid="canvas-error-banner">
      <span>{{ draftError }}</span>
      <button type="button" class="cc-bar-btn" data-testid="canvas-error-reload" @click="confirmReloadFromServer">
        重试读取
      </button>
    </div>

    <div class="cc-workspace-body">
      <CreationCanvasFlowSurface
        :canvas-id="canvasId"
        :nodes="currentNodes"
        :edges="currentEdges"
        :projections="projectionsMap"
        :fit-revision="fitRevision"
        :read-only="isReadOnly"
        @node-selected="selectedNodeId = $event"
        @changed="handleGraphChanged"
        @invalid-connection="transientNotice = $event"
        @select-result="handleSelectResult"
        @open-storyboard="storyboardDialogNodeId = $event"
      />
      <CreationCanvasInspector
        :node="selectedNode"
        :action-kind="currentActionKind"
        :action-label="canvasFlow?.next_action.label ?? ''"
        :action-enabled="Boolean(canvasFlow?.next_action.enabled)"
        :flow-state="canvasFlow?.state ?? 'blocked'"
        :flow-reason="canvasFlow?.next_action.reason ?? ''"
        :result="selectedResult"
        :receipt-state="selectedNode && selectedNode.id === draftRef?.originalRequest.value?.node_id ? execution?.receipt_state ?? 'pending' : null"
        :request-pending="requestPending"
        :receipt-run-id="execution?.run_id ?? ''"
        :read-only="isReadOnly"
        :canvas-revision="currentRevision"
        :run-busy="runBusy"
        :run-message="runMessage"
        :saved="draftState === 'ready'"
        :awaiting-flow="draftRef?.flowLoading.value ?? false"
        @continue-step="continueCurrentStep"
        @recover="draftRef?.checkOriginalRequest(true)"
        @open-original-flow="openOriginalFlow"
        @update-node="handleUpdateNode"
        @update-character="handleUpdateCharacter"
        @select-result="handleSelectResult"
        @open-storyboard="storyboardDialogNodeId = $event"
        @capture-frame="handleCaptureFrame"
        @send-to-direct-gen="handleSendMediaToDirectGen"
      />
    </div>

    <StoryboardSheetDialog
      :open="Boolean(storyboardDialogNodeId)"
      :title="storyboardDialogNode?.data.title ?? '分镜表'"
      :rows="storyboardDialogNode?.data.storyboard_sheet?.rows ?? []"
      :read-only="isReadOnly"
      @close="storyboardDialogNodeId = null"
      @save="handleSaveStoryboardSheet"
    />
  </section>
</template>

<style scoped>
.cc-workspace {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  width: 100%;
}
.cc-workspace-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
}
.cc-status-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.cc-save-badge {
  padding: 3px 9px;
  border-radius: var(--radius-md);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  background: var(--surface-alt);
  color: var(--text-body);
}
.cc-save-badge[data-state="ready"] {
  background: var(--success-light);
  color: var(--success-text);
}
.cc-save-badge[data-state="dirty"],
.cc-save-badge[data-state="saving"] {
  background: var(--surface-alt);
  color: var(--text-title);
  border: 1px solid var(--border-light);
}
.cc-save-badge[data-state="conflict"],
.cc-save-badge[data-state="error"] {
  background: var(--danger-light);
  color: var(--danger-text);
}
.cc-notice {
  font-size: 12px;
  color: var(--warning-text);
}
.cc-bar-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.cc-bar-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 28px;
  padding: 4px 10px;
  border: 1px solid var(--border-light);
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--text-title);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui);
}
.cc-bar-btn:hover:not(:disabled) {
  border-color: var(--border-focus);
  background: var(--surface-alt);
}
.cc-bar-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.cc-bar-danger {
  border-color: var(--danger-border);
  color: var(--danger-text);
  background: var(--danger-light);
}
.cc-bar-danger:hover:not(:disabled) {
  border-color: var(--danger);
  background: var(--danger-light);
}
.cc-conflict-banner,
.cc-error-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12px;
}
.cc-conflict-banner {
  background: #fff7ed;
  border: 1px solid #fdba74;
  color: #9a3412;
}
.cc-conflict-text {
  display: flex;
  align-items: center;
  gap: 6px;
}
.cc-conflict-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.cc-conflict-warn-hint {
  font-weight: 600;
}
.cc-error-banner {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
}
.cc-workspace-body {
  display: flex;
  gap: 12px;
  align-items: stretch;
  min-width: 0;
}
@media (max-width: 960px) {
  .cc-workspace-body {
    flex-direction: column;
  }
}
</style>
