import type { AgentEvent, AgentSessionSnapshot } from '../services/agent-session-api';
import type { ToolCard, ToolCardStatus } from '../stores/agent-session-store';

export interface AgentActivitySummary {
  runId: string;
  completedTools: number;
  failedTools: number;
  pendingTools: number;
  taskCount: number;
  pendingConfirmations: number;
  currentLabel: string;
  currentStatus: ToolCardStatus | 'waiting' | 'idle';
  steps: ToolCard[];
}

export function summarizeAgentActivity(sessionId: string, events: AgentEvent[], cards: ToolCard[],
  snapshot: AgentSessionSnapshot | null): AgentActivitySummary {
  const ownEvents = events.filter(event => event.session_id === sessionId).sort((left, right) => left.seq - right.seq);
  const ownSnapshot = snapshot?.session?.session_id === sessionId ? snapshot : null;
  const runId = ownSnapshot?.active_run_id || ownEvents.filter(event => event.run_id).at(-1)?.run_id || ownSnapshot?.session.last_run_id || '';
  const runEvents = ownEvents.filter(event => event.run_id === runId);
  const ids = new Set(runEvents.filter(event => ['tool_started', 'tool_result'].includes(event.type))
    .map(event => event.payload?.tool_call_id).filter(Boolean));
  const steps = cards.filter(card => ids.has(card.id));
  const terminal = runEvents.filter(event => ['run_finished', 'run_failed'].includes(event.type)).at(-1);
  const pendingConfirmations = ownSnapshot?.pending_confirmations.length ?? 0;
  const taskIds = new Set([
    ...(ownSnapshot?.watching_tasks ?? []),
    ...runEvents.flatMap(event => {
      const payload = event.payload ?? {};
      const taskId = event.type === 'tool_result' ? payload.result?.task_id : payload.task_id;
      return typeof taskId === 'string' && taskId ? [taskId] : [];
    }),
  ]);
  const active = steps.find(card => card.status === 'running');
  const failed = steps.filter(card => card.status === 'failed');
  const unknown = steps.find(card => card.status === 'unknown');
  let currentLabel = steps.at(-1)?.label || (runId ? '正在处理创作请求' : '暂无执行步骤');
  let currentStatus: AgentActivitySummary['currentStatus'] = steps.at(-1)?.status || 'idle';
  if (pendingConfirmations) { currentLabel = `有 ${pendingConfirmations} 项等待确认`; currentStatus = 'waiting'; }
  else if (active && !terminal) { currentLabel = active.label; currentStatus = 'running'; }
  else if (unknown || (active && terminal)) { currentLabel = '部分步骤结果待核对'; currentStatus = 'unknown'; }
  else if (terminal?.type === 'run_failed' || failed.length) { currentLabel = failed.at(-1)?.label || '本轮处理失败'; currentStatus = 'failed'; }
  else if (ownSnapshot?.watching_tasks?.length) { currentLabel = '正在等待制作任务'; currentStatus = 'running'; }
  else if (terminal) { currentLabel = '本轮步骤已完成'; currentStatus = 'ok'; }
  return { runId, steps, taskCount: taskIds.size, pendingConfirmations, currentLabel, currentStatus,
    completedTools: steps.filter(card => card.status === 'ok').length, failedTools: failed.length,
    pendingTools: steps.filter(card => ['running', 'unknown'].includes(card.status)).length };
}
