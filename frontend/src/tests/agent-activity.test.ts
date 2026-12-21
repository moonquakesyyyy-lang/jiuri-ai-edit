import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import { summarizeAgentActivity } from '../utils/agent-activity';
import AgentActivityPanel from '../components/agent/AgentActivityPanel.vue';
import type { AgentEvent, AgentSessionSnapshot } from '../services/agent-session-api';
import type { ToolCard } from '../stores/agent-session-store';

const event = (seq: number, runId: string, type: string, payload: Record<string, unknown>, sid = 'S1'): AgentEvent => ({
  seq, run_id: runId, type, payload, session_id: sid, timestamp: '',
});
const card = (id: string, status: ToolCard['status']): ToolCard => ({ id, key: id, label: id, tool: 'inspect_materials', args: {}, seq: 1, status });
function snapshot(): AgentSessionSnapshot {
  return { session: { session_id: 'S1', last_run_id: 'r2', state: 'idle', workspace: 'agent',
    material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 0 }, active_run_id: '',
    events_seq: 3, manifest: { revision: 0, assets: [], errors: [] }, plan: null, pending_confirmations: [], tools: [] };
}

describe('本轮执行摘要', () => {
  it('只统计当前轮次，任务结果与等待列表按编号去重', () => {
    const state = { ...snapshot(), watching_tasks: ['T1', 'T1'] };
    const summary = summarizeAgentActivity('S1', [event(1, 'r1', 'tool_result', { tool_call_id: 'old' }),
      event(2, 'r2', 'tool_result', { tool_call_id: 'new', result: { task_id: 'T1' } }),
      event(3, 'other', 'tool_result', { tool_call_id: 'foreign' }, 'S2')],
    [card('old', 'failed'), card('new', 'ok'), card('foreign', 'ok')], state);
    expect(summary).toMatchObject({ runId: 'r2', completedTools: 1, failedTools: 0, taskCount: 1 });
  });
  it.each(['failed', 'unknown'] as const)('保留%s状态，末尾无run编号事件不抹去本轮', status => {
    const summary = summarizeAgentActivity('S1', [event(1, 'r2', 'tool_result', { tool_call_id: 'new' }),
      event(2, '', 'execution_result', { task_id: 'T1' })], [card('new', status)], snapshot());
    expect(summary.currentStatus).toBe(status);
  });
  it('确认入口和步骤定位发出对应事件', async () => {
    const state = snapshot();
    state.pending_confirmations = [{ confirmation_id: 'C1', action: 'start_render', args: {}, digest: 'd', state: 'pending' }];
    const summary = summarizeAgentActivity('S1', [event(1, 'r2', 'tool_result', { tool_call_id: 'new' })], [card('new', 'ok')], state);
    const wrapper = mount(AgentActivityPanel, { props: { summary } });
    await wrapper.get('[data-testid="activity-confirmations"]').trigger('click');
    expect(wrapper.emitted('focus-confirmations')).toHaveLength(1);
    await wrapper.get('[data-testid="activity-toggle"]').trigger('click');
    await wrapper.get('ol button').trigger('click');
    expect(wrapper.emitted('focus-step')).toEqual([['new']]);
    wrapper.unmount();
  });
});
