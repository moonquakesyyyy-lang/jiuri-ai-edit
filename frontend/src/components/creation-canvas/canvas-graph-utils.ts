import type { CreationCanvasEdge, CreationCanvasNode, CreationCanvasNodeStatus, CreationCanvasNodeType } from '@/types/creation-canvas';
import type { CanvasActionKind, CanvasRunRuntimeState } from '@/types/creation-canvas-run';

export interface ConnectionValidation {
  ok: boolean;
  reason: string;
}

export const NODE_TYPE_LABELS: Record<CreationCanvasNodeType, string> = {
  asset: '素材引用',
  storyboard: '分镜方案',
  generation: '生成任务',
  review: '人工审核',
  character: '角色卡',
};

export const NODE_STATIC_STATUS_LABELS: Record<CreationCanvasNodeStatus, string> = {
  ready: '已核对',
  blocked: '依赖已更新',
  pending: '待审核',
  'fixture-complete': '已完成',
};

export const RUNTIME_STATE_LABELS: Record<CanvasRunRuntimeState, string> = {
  idle: '未运行',
  pending_confirmation: '待确认',
  queued: '排队中',
  running: '运行中',
  cancelling: '取消中',
  succeeded: '已完成',
  failed: '执行失败',
  interrupted: '服务重启中断',
  cancelled: '已取消',
  unknown: '状态待查回',
};

export const CANVAS_ACTION_OPTIONS: ReadonlyArray<{
  kind: CanvasActionKind;
  label: string;
  group: string;
}> = [
  { kind: 'workflow.mix', label: 'B01 图书批量混剪', group: '剪辑流程' },
  { kind: 'workflow.replicate', label: 'B02 参考片复刻', group: '剪辑流程' },
  { kind: 'workflow.precut', label: 'B03 真人讲书精剪', group: '剪辑流程' },
  { kind: 'gen.image', label: '文生图节点', group: '单次生成' },
  { kind: 'gen.video_t2v', label: '文生视频节点', group: '单次生成' },
  { kind: 'gen.video_i2v', label: '图生视频节点', group: '单次生成' },
  { kind: 'gen.video_r2v', label: '参考生视频节点', group: '单次生成' },
];

export function defaultActionForNodeType(type: CreationCanvasNodeType): CanvasActionKind {
  if (type === 'generation') return 'gen.video_t2v';
  if (type === 'storyboard') return 'workflow.mix';
  if (type === 'review') return 'workflow.precut';
  return 'workflow.mix';
}

export function validateCanvasConnection(
  { source, target }: { source: string | null | undefined; target: string | null | undefined },
  nodes: readonly CreationCanvasNode[],
  edges: readonly CreationCanvasEdge[],
): ConnectionValidation {
  if (!source || !target || source === target) {
    return { ok: false, reason: '请选择两个不同节点进行连接。' };
  }
  const nodeIds = new Set(nodes.map(node => node.id));
  if (!nodeIds.has(source) || !nodeIds.has(target)) {
    return { ok: false, reason: '目标或来源节点已不存在。' };
  }
  if (edges.some(edge => edge.source === source && edge.target === target)) {
    return { ok: false, reason: '这两个节点之间已存在相同连线。' };
  }

  const adjacency = new Map<string, string[]>(nodes.map(node => [node.id, []]));
  for (const edge of edges) adjacency.get(edge.source)?.push(edge.target);
  const stack = [target];
  const visited = new Set<string>();
  while (stack.length) {
    const current = stack.pop()!;
    if (current === source) {
      return { ok: false, reason: '该连线会形成循环依赖，已阻止。' };
    }
    if (visited.has(current)) continue;
    visited.add(current);
    for (const next of adjacency.get(current) ?? []) stack.push(next);
  }
  return { ok: true, reason: '' };
}

export function downstreamNodeIds(edges: readonly CreationCanvasEdge[], rootId: string): string[] {
  const adjacency = new Map<string, string[]>();
  for (const edge of edges) {
    const targets = adjacency.get(edge.source) ?? [];
    targets.push(edge.target);
    adjacency.set(edge.source, targets);
  }
  const visited = new Set<string>();
  const stack = [...(adjacency.get(rootId) ?? [])];
  while (stack.length) {
    const current = stack.pop()!;
    if (visited.has(current)) continue;
    visited.add(current);
    for (const next of adjacency.get(current) ?? []) stack.push(next);
  }
  return [...visited];
}

export function createClientRequestId(prefix = 'canvas-run'): string {
  const uuid = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
  return `${prefix}-${uuid}`;
}
