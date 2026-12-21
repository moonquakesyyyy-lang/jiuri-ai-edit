// @vitest-environment happy-dom
/**
 * 「停止等待」只在这一轮真的在跑时可点；空闲时禁用。
 * 回归：按钮曾写成 :disabled="store.running"，正好在需要它的时候点不了。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

function snapshot(state: 'idle' | 'running'): AgentSessionSnapshot {
  return {
    session: { session_id: 'S1', workspace: 'agent', state, material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
    manifest: { revision: 0, assets: [], errors: [] }, plan: null,
    pending_confirmations: [], active_run_id: state === 'running' ? 'r1' : '', tools: [], events_seq: 0,
  };
}

describe('停止等待按钮', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
    vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
    vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  it('运行中可点，点击会调取消接口', async () => {
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot('running'));
    const cancel = vi.spyOn(agentSessionApi, 'cancel').mockResolvedValue({} as never);
    const wrapper = mount(AgentChatView);
    await flushPromises();
    const button = wrapper.get('[data-testid="cancel-run"]');
    expect(button.attributes('disabled')).toBeUndefined();
    await button.trigger('click');
    await flushPromises();
    expect(cancel).toHaveBeenCalledWith('S1', '');
    wrapper.unmount();
  });

  it('空闲时禁用', async () => {
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot('idle'));
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.get('[data-testid="cancel-run"]').attributes('disabled')).toBeDefined();
    wrapper.unmount();
  });

  it('读取素材完成后再发送，Enter 与按钮使用同一等待规则', async () => {
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot('idle'));
    let release: (value: any) => void = () => {};
    const gate = new Promise<any>(resolve => { release = resolve; });
    vi.spyOn(agentSessionApi, 'callTool').mockReturnValue(gate);
    const send = vi.spyOn(agentSessionApi, 'postMessage');
    const wrapper = mount(AgentChatView);
    await flushPromises();
    await wrapper.get('textarea').setValue('选清晰素材');
    const read = wrapper.findAll('button').find(button => button.text().includes('读取素材'))!;
    await read.trigger('click');
    await flushPromises();
    expect(wrapper.get('.send-btn').attributes('disabled')).toBeDefined();
    await wrapper.get('textarea').trigger('keydown', { key: 'Enter' });
    expect(send).not.toHaveBeenCalled();
    release({ ok: true, result: {} });
    await flushPromises();
    expect(wrapper.get('.send-btn').attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });
});
