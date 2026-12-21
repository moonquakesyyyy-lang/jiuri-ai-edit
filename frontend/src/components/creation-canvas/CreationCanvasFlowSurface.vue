<script setup lang="ts">
import {
  ConnectionLineType,
  ConnectionMode,
  MarkerType,
  SelectionMode,
  VueFlow,
  getRectOfNodes,
  getTransformForBounds,
  useNodesInitialized,
  useVueFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type EdgeMouseEvent,
  type EdgeUpdateEvent,
  type Node,
  type NodeChange,
  type NodeMouseEvent,
} from '@vue-flow/core';
import { computed, onBeforeUnmount, onMounted, ref, toRaw, watch } from 'vue';
import { LocateFixed, Maximize, Plus, Trash2 } from 'lucide-vue-next';
import {
  CREATION_CANVAS_NODE_TYPES,
  type CreationCanvasEdge,
  type CreationCanvasNode,
  type CreationCanvasNodeData,
  type CreationCanvasNodeType,
} from '@/types/creation-canvas';
import type { CanvasNodeRunProjection } from '@/types/creation-canvas-run';
import CreationCanvasNodeView from './CreationCanvasNode.vue';
import { validateCanvasConnection } from './canvas-graph-utils';

const props = defineProps<{
  canvasId: string;
  nodes: CreationCanvasNode[];
  edges: CreationCanvasEdge[];
  projections?: Record<string, CanvasNodeRunProjection>;
  fitRevision?: number;
  readOnly?: boolean;
}>();

const emit = defineEmits<{
  'node-selected': [nodeId: string | null];
  changed: [label: string, nodes: CreationCanvasNode[], edges: CreationCanvasEdge[]];
  invalidConnection: [message: string];
  'select-result': [nodeId: string, index: number];
  'open-storyboard': [nodeId: string];
}>();

const flowId = computed(() => `creation-canvas-${props.canvasId}`);
const flowStore = useVueFlow(flowId.value);
const readOnly = computed(() => Boolean(props.readOnly));
const defaultEdgeOptions = { markerEnd: { type: MarkerType.ArrowClosed, color: '#71717a' } };

let dragBase: readonly CreationCanvasNode[] | null = null;
let activeNodeId: string | null = null;
let framingFrame = 0;
let framingRetries = 0;
const frameSequence = ref(0);
const overviewRequested = ref(false);
const allNodesInitialized = useNodesInitialized();
const narrowQuery = () => typeof window !== 'undefined' && typeof window.matchMedia === 'function'
  && window.matchMedia('(max-width: 600px)').matches;
let lastNarrowViewport = narrowQuery();
let pendingAutoFrame = true;

function cloneNode(value: CreationCanvasNode): CreationCanvasNode {
  const raw = toRaw(value);
  return JSON.parse(JSON.stringify({
    id: raw.id,
    type: raw.type,
    position: { x: raw.position.x, y: raw.position.y },
    data: raw.data,
  })) as CreationCanvasNode;
}

function cloneEdge(value: CreationCanvasEdge): CreationCanvasEdge {
  const raw = toRaw(value);
  return JSON.parse(JSON.stringify({
    id: raw.id,
    source: raw.source,
    target: raw.target,
    type: raw.type ?? 'smoothstep',
    ...(raw.label !== undefined ? { label: raw.label } : {}),
  })) as CreationCanvasEdge;
}

const flowNodes = computed<Node<CreationCanvasNodeData>[]>(() => props.nodes.map(node => ({
  ...cloneNode(node),
  ariaLabel: node.data?.title ?? node.id,
})));

const flowEdges = computed<Edge[]>(() => props.edges.map(edge => ({
  ...cloneEdge(edge),
  markerEnd: defaultEdgeOptions.markerEnd,
  domAttributes: { tabIndex: undefined, tabindex: readOnly.value ? undefined : 0 },
})));

const nodeTotal = computed(() => props.nodes.length);
const edgeTotal = computed(() => props.edges.length);
const selected = flowStore.getSelectedNodes;
const hasSelection = computed(() => selected.value.length > 0 || flowStore.getSelectedEdges.value.length > 0);

function announceSelection(id: string | null) {
  if (activeNodeId === id) return;
  activeNodeId = id;
  emit('node-selected', id);
}

watch(() => selected.value.map(node => node.id), (ids, previous) => {
  const focused = [...ids].reverse().find(id => !previous.includes(id)) ?? activeNodeId;
  announceSelection(readOnly.value ? null : focused && ids.includes(focused) ? focused : ids.at(-1) ?? null);
});

watch([() => props.canvasId, () => props.fitRevision, readOnly], () => {
  overviewRequested.value = false;
  pendingAutoFrame = true;
  flowStore.applyNodeChanges(selected.value.map(node => ({ id: node.id, type: 'select', selected: false })));
  flowStore.applyEdgeChanges(flowStore.getSelectedEdges.value.map(edge => ({ id: edge.id, type: 'select', selected: false })));
  announceSelection(null);
  scheduleFraming();
}, { flush: 'post', immediate: true });

function focusFirstNode() {
  overviewRequested.value = false;
  const first = props.nodes[0];
  const node = first && flowStore.findNode(first.id);
  const width = flowStore.dimensions.value.width;
  const height = flowStore.dimensions.value.height;
  if (!first || !node || !width || !height || !node.dimensions.width || !node.dimensions.height) {
    return Promise.resolve(false);
  }
  const nodeWidth = node.dimensions.width;
  const nodeHeight = node.dimensions.height;
  const nodeX = node.computedPosition?.x ?? node.position.x ?? first.position.x;
  const nodeY = node.computedPosition?.y ?? node.position.y ?? first.position.y;
  const paddingX = 16;
  const paddingY = 20;
  const fitZoom = Math.min((width - paddingX * 2) / nodeWidth, (height - paddingY * 2) / nodeHeight);
  const zoom = Math.max(flowStore.minZoom.value, Math.min(1, fitZoom));
  const leftOffset = Math.max(paddingX, Math.min(24, (width - nodeWidth * zoom) / 2));
  const topOffset = Math.max(paddingY, Math.min(32, (height - nodeHeight * zoom) / 2));
  return flowStore.setViewport({
    x: Math.round((leftOffset - nodeX * zoom) * 10) / 10,
    y: Math.round((topOffset - nodeY * zoom) * 10) / 10,
    zoom,
  });
}

function fitOverview(userTriggered = false) {
  if (userTriggered) overviewRequested.value = true;
  const nodes = flowStore.getNodes.value;
  const width = flowStore.dimensions.value.width;
  const height = flowStore.dimensions.value.height;
  if (!nodes.length || !width || !height || nodes.some(node => !node.dimensions.width || !node.dimensions.height)) {
    return Promise.resolve(false);
  }
  const padding = narrowQuery()
    ? ({ top: '16px', right: '16px', bottom: '16px', left: '16px' } as const)
    : 0.14;
  const transform = getTransformForBounds(
    getRectOfNodes(nodes),
    width,
    height,
    flowStore.minZoom.value,
    flowStore.maxZoom.value,
    padding,
  );
  return flowStore.setViewport(transform);
}

function applyAutoFraming(): boolean {
  if (!flowStore.dimensions.value.width || !flowStore.dimensions.value.height
      || !flowStore.viewportHelper.value.viewportInitialized) return false;
  const nodes = flowStore.getNodes.value;
  const first = props.nodes[0];
  const firstNode = first && flowStore.findNode(first.id);
  const narrow = narrowQuery();
  if (narrow && !overviewRequested.value) {
    if (!firstNode || !firstNode.dimensions.width || !firstNode.dimensions.height) return false;
    void focusFirstNode();
    return true;
  }
  if (!nodes.length || !allNodesInitialized.value || nodes.some(node => !node.dimensions.width || !node.dimensions.height)) {
    return false;
  }
  void fitOverview(overviewRequested.value);
  return true;
}

function scheduleFraming() {
  cancelAnimationFrame(framingFrame);
  framingRetries = 0;
  const sequence = ++frameSequence.value;
  const attempt = () => {
    if (sequence !== frameSequence.value) return;
    if (applyAutoFraming()) {
      pendingAutoFrame = false;
      return;
    }
    if (framingRetries < 20) {
      framingRetries += 1;
      framingFrame = requestAnimationFrame(attempt);
    }
  };
  framingFrame = requestAnimationFrame(attempt);
}

watch([() => flowStore.dimensions.value.width, () => flowStore.dimensions.value.height], ([width, height], [prevWidth, prevHeight]) => {
  if (!width || !height || (width === prevWidth && height === prevHeight)) return;
  const narrow = narrowQuery();
  if (narrow !== lastNarrowViewport) {
    lastNarrowViewport = narrow;
    overviewRequested.value = false;
  }
  pendingAutoFrame = true;
  scheduleFraming();
});

watch(allNodesInitialized, initialized => {
  if (initialized && pendingAutoFrame) scheduleFraming();
});

flowStore.onNodesInitialized(() => {
  if (pendingAutoFrame) scheduleFraming();
});

flowStore.onPaneReady(() => {
  if (pendingAutoFrame) scheduleFraming();
});

onMounted(scheduleFraming);
onBeforeUnmount(() => cancelAnimationFrame(framingFrame));

function commit(label: string, nodes = props.nodes, edges = props.edges) {
  if (!readOnly.value) emit('changed', label, nodes.map(cloneNode), edges.map(cloneEdge));
}

function commitPositions() {
  let moved = false;
  const next = props.nodes.map(node => {
    const position = flowStore.findNode(node.id)?.position;
    if (!position || (position.x === node.position.x && position.y === node.position.y)) return node;
    moved = true;
    return { ...node, position: { x: Math.round(position.x), y: Math.round(position.y) } };
  });
  if (moved) commit('移动节点', next);
}

function onNodesChange(changes: NodeChange[]) {
  const canMove = !readOnly.value && (!dragBase || dragBase === props.nodes);
  const allowed = changes.filter(change => change.type === 'dimensions'
    || (!readOnly.value && change.type === 'select')
    || (canMove && change.type === 'position'));
  if (!allowed.length) return;
  flowStore.applyNodeChanges(allowed);
  if (!dragBase && allowed.some(change => change.type === 'position' && change.position && !change.dragging)) {
    commitPositions();
  }
}

function onEdgesChange(changes: EdgeChange[]) {
  if (!readOnly.value) flowStore.applyEdgeChanges(changes.filter(change => change.type === 'select'));
}

function onNodeClick({ event, node }: NodeMouseEvent) {
  if (readOnly.value) return;
  if (event.currentTarget instanceof HTMLElement) event.currentTarget.focus({ preventScroll: true });
  announceSelection(node.id);
}

function onEdgeClick({ event, edge }: EdgeMouseEvent) {
  if (readOnly.value || !edge.selected) return;
  if (event.currentTarget instanceof SVGElement) event.currentTarget.focus({ preventScroll: true });
}

function addBusinessNode(type: CreationCanvasNodeType, preset: 'default' | 'sheet' = 'default') {
  if (readOnly.value) return;
  const titles: Record<CreationCanvasNodeType, string> = {
    asset: '新素材引用',
    storyboard: preset === 'sheet' ? '分镜表' : '新分镜方案',
    generation: '生成任务节点',
    review: '人工审核点',
    character: '主角角色卡',
  };
  const maxY = props.nodes.reduce((acc, node) => Math.max(acc, node.position.y), 40);
  const col = nodeTotal.value % 4;
  const idSuffix = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID().slice(0, 8)
    : `${Date.now().toString(36)}`;
  const extraData: Partial<CreationCanvasNodeData> = {};
  if (type === 'character') {
    extraData.character = {
      name: '新角色',
      role: '主角',
      appearance: '在右侧补充发色、年龄、面部特征锚点',
      outfit: '',
      voice_hint: '',
    };
  } else if (type === 'storyboard' && preset === 'sheet') {
    extraData.storyboard_sheet = {
      rows: [
        { id: `s-${idSuffix}-1`, shot_no: 'S01', shot_size: '中景', camera_move: '推进', visual: '开场吸睛镜头', dialogue: '', character: '', duration_sec: 3 },
        { id: `s-${idSuffix}-2`, shot_no: 'S02', shot_size: '特写', camera_move: '固定', visual: '核心卖点细节展示', dialogue: '', character: '', duration_sec: 4 },
        { id: `s-${idSuffix}-3`, shot_no: 'S03', shot_size: '全景', camera_move: '拉远', visual: '收尾转化引导', dialogue: '', character: '', duration_sec: 3 },
      ],
    };
  }
  const node: CreationCanvasNode = {
    id: `node-${type}-${idSuffix}`,
    type,
    position: {
      x: 48 + col * 284,
      y: nodeTotal.value < 4 ? 100 : maxY + 206,
    },
    data: {
      title: titles[type],
      description: type === 'character'
        ? '用于多镜头保持外观与声线一致的角色锚点'
        : preset === 'sheet'
          ? '3 镜 · 10.0s（双击展开电子表格）'
          : '在右侧编辑属性或发起执行',
      revision: 1,
      status: type === 'review' ? 'pending' : 'ready',
      refs: [],
      ...extraData,
    },
  };
  commit('新增节点', [...props.nodes, node]);
  announceSelection(node.id);
}

function onNodeDragStart() {
  if (!readOnly.value) dragBase = props.nodes;
}

function onNodeDragStop() {
  if (dragBase === props.nodes) commitPositions();
  dragBase = null;
}

function removeSelected() {
  if (readOnly.value || !hasSelection.value) return;
  const removedNodes = new Set(selected.value.map(node => node.id));
  const removedEdges = new Set(flowStore.getSelectedEdges.value.map(edge => edge.id));
  const nodes = props.nodes.filter(node => !removedNodes.has(node.id));
  const edges = props.edges.filter(edge => !removedEdges.has(edge.id)
    && !removedNodes.has(edge.source) && !removedNodes.has(edge.target));
  if (nodes.length !== nodeTotal.value || edges.length !== edgeTotal.value) {
    commit(removedNodes.size ? '删除节点' : '删除连线', nodes, edges);
    if (activeNodeId && removedNodes.has(activeNodeId)) announceSelection(null);
  }
}

function onKeyboard(event: KeyboardEvent) {
  if (!(event.target instanceof Element) || !event.target.closest('.vue-flow')
      || event.target.closest('input, textarea, select, [contenteditable]')) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a' && !event.shiftKey) {
    event.preventDefault();
    event.stopPropagation();
    if (!readOnly.value) flowStore.addSelectedNodes([...flowStore.nodes.value]);
    return;
  }
  if (event.key === 'Backspace' || event.key === 'Delete') {
    event.preventDefault();
    event.stopPropagation();
    removeSelected();
  }
}

function onConnect(connection: Connection) {
  if (readOnly.value) return;
  const verdict = validateCanvasConnection(connection, props.nodes, props.edges);
  if (!verdict.ok) {
    emit('invalidConnection', verdict.reason);
    return;
  }
  const idSuffix = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID().slice(0, 8)
    : `${Date.now().toString(36)}`;
  const edge: CreationCanvasEdge = {
    id: `edge-${idSuffix}`,
    source: connection.source,
    target: connection.target,
    type: 'smoothstep',
    label: '依赖',
  };
  commit('连接节点', props.nodes, [...props.edges, edge]);
}

function onEdgeUpdate({ edge, connection }: EdgeUpdateEvent) {
  if (readOnly.value || !props.edges.some(item => item.id === edge.id)) return;
  const remaining = props.edges.filter(item => item.id !== edge.id);
  const verdict = validateCanvasConnection(connection, props.nodes, remaining);
  if (!verdict.ok) {
    emit('invalidConnection', verdict.reason);
    return;
  }
  if (edge.source === connection.source && edge.target === connection.target) return;
  commit(
    '修改连线',
    props.nodes,
    props.edges.map(item => (item.id === edge.id
      ? { ...item, source: connection.source, target: connection.target }
      : item)),
  );
}

defineExpose({ flowStore, focusFirstNode, fitOverview });
</script>

<template>
  <section
    class="cc-flow-surface"
    data-testid="creation-canvas-flow"
    :aria-label="`创作画布：${nodeTotal} 个节点，${edgeTotal} 条连线`"
  >
    <header class="cc-flow-toolbar">
      <div class="cc-node-tools" aria-label="新增画布节点">
        <button
          v-if="!readOnly"
          type="button"
          data-testid="canvas-add-asset"
          @click="addBusinessNode('asset')"
        >
          <Plus :size="13" aria-hidden="true" />素材
        </button>
        <button
          v-if="!readOnly"
          type="button"
          data-testid="canvas-add-storyboard"
          @click="addBusinessNode('storyboard')"
        >
          <Plus :size="13" aria-hidden="true" />分镜
        </button>
        <button
          v-if="!readOnly"
          type="button"
          data-testid="canvas-add-storyboard-sheet"
          @click="addBusinessNode('storyboard', 'sheet')"
        >
          <Plus :size="13" aria-hidden="true" />分镜表
        </button>
        <button
          v-if="!readOnly"
          type="button"
          data-testid="canvas-add-character"
          @click="addBusinessNode('character')"
        >
          <Plus :size="13" aria-hidden="true" />角色卡
        </button>
        <button
          v-if="!readOnly"
          type="button"
          data-testid="canvas-add-generation"
          @click="addBusinessNode('generation')"
        >
          <Plus :size="13" aria-hidden="true" />生成
        </button>
        <button
          v-if="!readOnly"
          type="button"
          data-testid="canvas-add-review"
          @click="addBusinessNode('review')"
        >
          <Plus :size="13" aria-hidden="true" />审核
        </button>
        <button
          v-if="!readOnly"
          type="button"
          class="cc-danger-btn"
          data-testid="canvas-delete-selected"
          :disabled="!hasSelection"
          @click="removeSelected"
        >
          <Trash2 :size="13" aria-hidden="true" />删除选中
        </button>
      </div>
      <div class="cc-view-tools">
        <span class="cc-graph-counts" data-testid="canvas-graph-counts">
          {{ nodeTotal }} 节点 · {{ edgeTotal }} 连线
        </span>
        <button
          type="button"
          data-testid="canvas-focus-first"
          title="定位首个节点"
          aria-label="定位首个节点"
          :disabled="!nodeTotal"
          @click="focusFirstNode"
        >
          <LocateFixed :size="14" aria-hidden="true" />
        </button>
        <button
          type="button"
          data-testid="canvas-fit-overview"
          title="全览画布"
          aria-label="全览画布"
          :disabled="!nodeTotal"
          @click="fitOverview(true)"
        >
          <Maximize :size="14" aria-hidden="true" />
        </button>
      </div>
    </header>

    <VueFlow
      :id="flowId"
      :nodes="flowNodes"
      :edges="flowEdges"
      :apply-default="false"
      tabindex="0"
      aria-label="画布视口"
      :default-edge-options="defaultEdgeOptions"
      :connection-line-options="{ type: ConnectionLineType.SmoothStep }"
      :nodes-draggable="!readOnly"
      :nodes-connectable="!readOnly"
      :edges-updatable="!readOnly"
      :nodes-focusable="!readOnly"
      :edges-focusable="!readOnly"
      :connection-mode="ConnectionMode.Strict"
      :elements-selectable="!readOnly"
      :selection-key-code="!readOnly"
      :multi-selection-key-code="readOnly ? null : ['Control', 'Meta']"
      :delete-key-code="null"
      :select-nodes-on-drag="true"
      :pan-on-drag="true"
      :zoom-on-scroll="true"
      :zoom-on-double-click="false"
      :connect-on-click="true"
      :only-render-visible-elements="nodeTotal > 40"
      :min-zoom="0.2"
      :max-zoom="1.8"
      :selection-mode="SelectionMode.Full"
      @keydown.capture="onKeyboard"
      @pane-click="announceSelection(null)"
      @node-click="onNodeClick"
      @edge-click="onEdgeClick"
      @node-drag-start="onNodeDragStart"
      @node-drag-stop="onNodeDragStop"
      @nodes-change="onNodesChange"
      @edges-change="onEdgesChange"
      @connect="onConnect"
      @edge-update="onEdgeUpdate"
    >
      <div class="vue-flow__background" aria-hidden="true">
        <svg width="100%" height="100%">
          <defs>
            <pattern :id="`${flowId}-dots`" width="24" height="24" patternUnits="userSpaceOnUse">
              <circle cx="1" cy="1" r="1" fill="#d4d4d8" />
            </pattern>
          </defs>
          <rect width="100%" height="100%" :fill="`url(#${flowId}-dots)`" />
        </svg>
      </div>
      <template v-for="nodeType in CREATION_CANVAS_NODE_TYPES" :key="nodeType" #[`node-${nodeType}`]="slotProps">
        <CreationCanvasNodeView
          :id="slotProps.id"
          :type="slotProps.type"
          :data="slotProps.data"
          :selected="slotProps.selected"
          :projection="projections?.[slotProps.id] ?? null"
          :connectable="!readOnly"
          @select-result="(nid, idx) => emit('select-result', nid, idx)"
          @open-storyboard="(nid) => emit('open-storyboard', nid)"
        />
      </template>
    </VueFlow>
  </section>
</template>

<style>
@import '@vue-flow/core/dist/style.css';
@import '@vue-flow/core/dist/theme-default.css';
</style>

<style scoped>
.cc-flow-surface {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 420px;
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--bg-nav);
  overflow: hidden;
}
.cc-flow-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 44px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--surface);
}
.cc-node-tools,
.cc-view-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.cc-view-tools {
  flex-shrink: 0;
}
.cc-flow-toolbar button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 30px;
  padding: 4px 10px;
  border: 1px solid var(--border-light);
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--text-title);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease-ui),
    border-color var(--dur-fast) var(--ease-ui),
    color var(--dur-fast) var(--ease-ui);
}
.cc-flow-toolbar button:hover:not(:disabled) {
  border-color: var(--border-focus);
  background: var(--surface-alt);
}
.cc-flow-toolbar button:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}
.cc-flow-toolbar button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.cc-danger-btn:hover:not(:disabled) {
  border-color: var(--danger);
  color: var(--danger-text);
  background: var(--danger-light);
}
.cc-graph-counts {
  color: var(--text-sub);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
:deep(.vue-flow) {
  flex: 1;
  width: 100%;
  min-height: 374px;
  touch-action: none;
  user-select: none;
}
:deep(.vue-flow__pane) {
  touch-action: none;
}
:deep(.vue-flow__background) {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
:deep(.vue-flow__edge-text) {
  fill: #52525b;
  font-size: 10px;
}
:deep(.vue-flow__edge-textbg) {
  fill: #ffffff;
}
@media (max-width: 520px) {
  .cc-flow-surface {
    min-height: 360px;
  }
  .cc-flow-toolbar {
    flex-direction: column;
    align-items: flex-start;
    gap: 6px;
  }
  .cc-flow-toolbar button {
    min-height: 34px;
  }
  .cc-view-tools {
    width: 100%;
    justify-content: flex-end;
  }
  .cc-view-tools .cc-graph-counts {
    margin-right: auto;
  }
}
</style>
