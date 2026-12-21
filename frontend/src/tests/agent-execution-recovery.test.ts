// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

const snapshot: AgentSessionSnapshot = {
  session: { session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
    plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
  manifest: { revision: 0, assets: [], errors: [] }, plan: null,
  pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0,
};

describe('查询原制作任务', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot);
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
    vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
    vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  it('延迟查询期间禁用入口，只查询原请求并回补成片事件', async () => {
    let release: (value: any) => void = () => {};
    const gate = new Promise<any>(resolve => { release = resolve; });
    const observe = vi.spyOn(agentSessionApi, 'callTool').mockReturnValue(gate);
    const postMessage = vi.spyOn(agentSessionApi, 'postMessage');
    const decide = vi.spyOn(agentSessionApi, 'decide');
    const wrapper = mount(AgentChatView);
    await flushPromises();
    const button = wrapper.get('[data-testid="observe-execution"]');
    await button.trigger('click');
    await flushPromises();
    expect(button.attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="new-session"]').attributes('disabled')).toBeDefined();
    await button.trigger('click');
    expect(observe).toHaveBeenCalledTimes(1);
    expect(observe).toHaveBeenCalledWith('S1', 'observe_execution', {});
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events: [{
      session_id: 'S1', run_id: '', seq: 1, timestamp: '', type: 'execution_result',
      payload: { task_id: 'T1', kind: 'render', state: 'succeeded', files: [], text: '成片已完成' },
    }], latest_seq: 1 });
    release({ ok: true, result: { task_id: 'T1', state: 'queued', observed: 'recovered' } });
    await flushPromises();
    expect(wrapper.get('[data-testid="execution-result"]').text()).toContain('已完成');
    expect(wrapper.get('[data-testid="execution-status"]').text()).toBe('任务已完成。');
    expect(button.attributes('disabled')).toBeUndefined();
    expect(postMessage).not.toHaveBeenCalled();
    expect(decide).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('账本尚未找到时显示继续查询提示', async () => {
    vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({
      tool_call_id: 'observe1', ok: true, result: { state: 'unknown', observed: 'unknown', found: false },
    });
    const wrapper = mount(AgentChatView);
    await flushPromises();
    await wrapper.get('[data-testid="observe-execution"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="execution-status"]').text()).toContain('稍后再次查询');
    wrapper.unmount();
  });

  it('查询失败显示原因并恢复入口', async () => {
    vi.spyOn(agentSessionApi, 'callTool').mockRejectedValue(new Error('任务账本暂不可用'));
    const wrapper = mount(AgentChatView);
    await flushPromises();
    await wrapper.get('[data-testid="observe-execution"]').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('任务账本暂不可用');
    expect(wrapper.get('[data-testid="observe-execution"]').attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });
});
