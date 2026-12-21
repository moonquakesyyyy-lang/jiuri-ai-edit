export const CREATION_CANVAS_NODE_TYPES = ['asset', 'storyboard', 'generation', 'review', 'character'] as const;
export type CreationCanvasNodeType = typeof CREATION_CANVAS_NODE_TYPES[number];
export type CreationCanvasNodeStatus = 'ready' | 'blocked' | 'pending' | 'fixture-complete';
export type CreationCanvasAction = 'inspect_materials' | 'analyze_reference' | 'propose_plan' | 'preview' | 'prepare_render';

export interface CanvasNodeMediaItem {
  kind: 'image' | 'video' | 'audio' | 'text' | 'file' | string;
  media_id?: string;
  url?: string;
  model_label?: string;
  prompt?: string;
  text?: string;
  created_at?: string;
}

export interface CanvasCharacterCard {
  name: string;
  role?: string;
  appearance: string;
  outfit?: string;
  voice_hint?: string;
  avatar_media_id?: string;
  avatar_url?: string;
  tags?: string[];
}

export interface CanvasStoryboardRow {
  id: string;
  shot_no: string;
  shot_size: string;
  camera_move: string;
  visual: string;
  dialogue: string;
  character: string;
  duration_sec: number;
  notes?: string;
}

export interface CanvasStoryboardSheet {
  rows: CanvasStoryboardRow[];
}

export interface CreationCanvasNodeData {
  title: string;
  description: string;
  revision: number;
  status: CreationCanvasNodeStatus;
  refs: string[];
  /** 主预览媒体（单结果或当前选中结果） */
  media?: CanvasNodeMediaItem;
  /** 同节点多结果归并历史（右上角 N ▾ 切换） */
  results?: CanvasNodeMediaItem[];
  active_result_index?: number;
  /** 角色卡结构化信息 */
  character?: CanvasCharacterCard;
  /** 分镜表结构化行数据（576x324 摘要卡 + 双击电子表格大弹窗） */
  storyboard_sheet?: CanvasStoryboardSheet;
}

export interface CreationCanvasNode {
  id: string;
  type: CreationCanvasNodeType;
  position: { x: number; y: number };
  data: CreationCanvasNodeData;
}

export interface CreationCanvasEdge {
  id: string;
  source: string;
  target: string;
  type?: 'smoothstep';
  label?: string;
}

export interface CreationCanvasGraph {
  nodes: CreationCanvasNode[];
  edges: CreationCanvasEdge[];
}

export interface CreationCanvasDocument extends CreationCanvasGraph {
  schema_version: 1;
  canvas_id: string;
  project_id: string;
  session_id: string;
  revision: number;
  owner_scope: 'single-user-local';
}

export interface CreationCanvasFlow {
  session_id: string;
  source_version: string;
  state: 'ready' | 'running' | 'waiting_confirmation' | 'blocked' | 'complete';
  next_action: { kind: CreationCanvasAction | string; label: string; enabled: boolean; reason?: string };
  pending_confirmation_ids: string[];
  steps: Array<{ id: string; label: string; state: string; detail: string; task_id?: string }>;
  [key: string]: unknown;
}

export interface CreationCanvasExecutionResponse {
  canvas_id: string;
  canvas_revision: number;
  node_id: string;
  node_revision: number;
  action: CreationCanvasAction;
  client_request_id: string;
  run_id: string;
  flow: CreationCanvasFlow;
  receipt_state: 'pending' | 'done';
  result: null | {
    action: CreationCanvasAction;
    result: { ok: boolean; tool: string; result: Record<string, unknown>; [key: string]: unknown };
    post_binding: string;
  };
}

export const CREATION_CANVAS_ACTIONS: Record<CreationCanvasNodeType, readonly CreationCanvasAction[]> = {
  asset: ['inspect_materials'],
  storyboard: ['analyze_reference', 'propose_plan'],
  generation: ['preview'],
  review: ['prepare_render'],
  character: [],
};

export type CreationCanvasRequest = Pick<CreationCanvasExecutionResponse,
  'canvas_revision' | 'node_id' | 'node_revision' | 'action' | 'client_request_id'>;

export function parseCreationCanvasFlow(value: unknown, sessionId: string): CreationCanvasFlow | null {
  const flow = value as CreationCanvasFlow | null;
  return flow?.session_id === sessionId && typeof flow.source_version === 'string'
    && /^[a-f0-9]{64}$/.test(flow.source_version)
    && ['ready', 'running', 'waiting_confirmation', 'blocked', 'complete'].includes(flow.state)
    && typeof flow.next_action?.kind === 'string' && typeof flow.next_action.label === 'string'
    && typeof flow.next_action.enabled === 'boolean'
    && Array.isArray(flow.pending_confirmation_ids) && flow.pending_confirmation_ids.every(id => typeof id === 'string')
    ? flow : null;
}

export function parseCreationCanvasDocument(value: unknown, sessionId: string, canvasId: string): CreationCanvasDocument | null {
  let raw = value;
  if (typeof raw === 'string') {
    try { raw = JSON.parse(raw) as unknown; } catch { return null; }
  }
  if (!raw || typeof raw !== 'object') return null;
  const candidate = raw as CreationCanvasDocument;
  if (candidate.schema_version !== 1 || candidate.session_id !== sessionId || candidate.project_id !== sessionId
      || candidate.canvas_id !== canvasId || candidate.owner_scope !== 'single-user-local'
      || !Number.isSafeInteger(candidate.revision) || candidate.revision < 0) return null;
  const result = validateCreationCanvasGraph(sessionId, canvasId, candidate);
  return result.ok ? candidate : null;
}

export function freshCreationCanvasGraph(sessionId: string, canvasId: string, title: string,
  assets: Array<{ asset_id: string; name: string }> = [], plan?: { plan_id?: string; revision: number; shots: unknown[] },
  confirmationIds: string[] = [], taskIds: string[] = []): CreationCanvasDocument {
  const nodes: CreationCanvasNode[] = [];
  const edges: CreationCanvasEdge[] = [];
  const normalizedAssets = assets.slice(0, 5);
  for (const [index, item] of normalizedAssets.entries()) {
    nodes.push({ id: `asset-${item.asset_id}`, type: 'asset', position: { x: 48, y: 64 + index * 206 },
      data: { title: item.name, description: '当前作品素材', revision: 1, status: 'ready', refs: [item.asset_id] } });
  }
  if (plan) {
    nodes.push({ id: `storyboard-${plan.plan_id || plan.revision}`, type: 'storyboard', position: { x: 340, y: 100 },
      data: { title: `${title} · 创作方案`, description: `${plan.shots.length} 个镜头`, revision: 1,
        status: 'ready', refs: [plan.plan_id || `plan-revision-${plan.revision}`, ...normalizedAssets.map(asset => asset.asset_id)] } });
    for (const asset of normalizedAssets) edges.push({ id: `edge-${asset.asset_id}-storyboard`,
      source: `asset-${asset.asset_id}`, target: nodes[nodes.length - 1].id, type: 'smoothstep', label: '引用素材' });
  }
  if (confirmationIds.length || taskIds.length) {
    const source = nodes.at(-1);
    const node: CreationCanvasNode = { id: 'review-current-actions', type: 'review',
      position: { x: plan ? 630 : 48, y: 100 },
      data: { title: confirmationIds.length ? '待确认操作' : '执行任务',
        description: `${confirmationIds.length || taskIds.length} 项当前创作记录`, revision: 1,
        status: confirmationIds.length ? 'pending' : 'ready', refs: [...confirmationIds, ...taskIds] } };
    nodes.push(node);
    if (source && source !== node) edges.push({ id: 'edge-current-review', source: source.id, target: node.id,
      type: 'smoothstep', label: '人工核对' });
  }
  if (!nodes.length) {
    nodes.push({ id: 'storyboard-new-creation', type: 'storyboard', position: { x: 48, y: 100 },
      data: { title: title || '新创作作品', description: '从当前创作目标整理脚本与分镜', revision: 1,
        status: 'ready', refs: [] } });
    nodes.push({ id: 'review-approval', type: 'review', position: { x: 340, y: 100 },
      data: { title: '人工审核', description: '核对分镜、素材与生成参数', revision: 1,
        status: 'pending', refs: [] } });
    edges.push({ id: 'edge-plan-review', source: nodes[0].id, target: nodes[1].id,
      type: 'smoothstep', label: '待确认' });
  }
  return { schema_version: 1, canvas_id: canvasId, project_id: sessionId, session_id: sessionId,
    revision: 0, owner_scope: 'single-user-local', nodes, edges };
}

export function validateCreationCanvasGraph(sessionId: string, canvasId: string,
  graph: CreationCanvasGraph): { ok: true } | { ok: false; error: string } {
  if (!graph || !Array.isArray(graph.nodes) || !Array.isArray(graph.edges)) return { ok: false, error: '画布节点或连线结构无效。' };
  if (graph.nodes.length > 5000 || graph.edges.length > 10000) return { ok: false, error: '画布已达到保存上限。' };
  const nodeIds = new Set<string>();
  for (const node of graph.nodes) {
    if (!node || typeof node.id !== 'string' || !node.id || node.id.startsWith('synthetic-')
        || nodeIds.has(node.id) || !CREATION_CANVAS_NODE_TYPES.includes(node.type as CreationCanvasNodeType)
        || !Number.isFinite(node.position?.x) || !Number.isFinite(node.position?.y)
        || Math.abs(node.position.x) > 1e7 || Math.abs(node.position.y) > 1e7
        || typeof node.data?.title !== 'string' || typeof node.data?.description !== 'string'
        || !Number.isSafeInteger(node.data?.revision) || node.data.revision < 1
        || !['ready', 'blocked', 'pending', 'fixture-complete'].includes(node.data?.status)
        || !Array.isArray(node.data?.refs) || !node.data.refs.every(item => typeof item === 'string')) {
      return { ok: false, error: `节点 ${node?.id || '(空)'} 的字段无效。` };
    }
    nodeIds.add(node.id);
  }
  const edgeIds = new Set<string>();
  const pairs = new Set<string>();
  const adjacency = new Map([...nodeIds].map(id => [id, [] as string[]]));
  const indegree = new Map([...nodeIds].map(id => [id, 0]));
  for (const edge of graph.edges) {
    const pair = `${edge?.source}\u0000${edge?.target}`;
    if (!edge || typeof edge.id !== 'string' || !edge.id || edge.id.startsWith('synthetic-')
        || edgeIds.has(edge.id) || !nodeIds.has(edge.source) || !nodeIds.has(edge.target)
        || edge.source === edge.target || pairs.has(pair) || (edge.type && edge.type !== 'smoothstep')
        || (edge.label !== undefined && typeof edge.label !== 'string')) {
      return { ok: false, error: `连线 ${edge?.id || '(空)'} 的端点或编号无效。` };
    }
    edgeIds.add(edge.id);
    pairs.add(pair);
    adjacency.get(edge.source)!.push(edge.target);
    indegree.set(edge.target, indegree.get(edge.target)! + 1);
  }
  const ready = [...indegree].filter(([, count]) => count === 0).map(([id]) => id);
  let visited = 0;
  while (ready.length) {
    const current = ready.pop()!;
    visited += 1;
    for (const target of adjacency.get(current)!) {
      indegree.set(target, indegree.get(target)! - 1);
      if (indegree.get(target) === 0) ready.push(target);
    }
  }
  if (visited !== nodeIds.size) return { ok: false, error: '画布连线形成循环依赖，已保留上次有效版本。' };
  if (!sessionId || !canvasId.startsWith('canvas-')) return { ok: false, error: '当前作品或画布标识无效。' };
  return { ok: true };
}
