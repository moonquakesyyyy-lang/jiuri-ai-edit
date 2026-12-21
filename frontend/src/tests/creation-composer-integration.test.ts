// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { useAppStore } from '../stores/app-state';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';

const wrappers: VueWrapper[] = [];
let root = '';
let revision = 0;
function snapshot(): AgentSessionSnapshot {
  return { session: { session_id: 'S1', workspace: 'agent', state: 'idle', material_root: root, output_dir: '', plan_revision: 0, asset_manifest_revision: revision, last_run_id: '' },
    manifest: { revision, assets: [], errors: [] }, plan: null, pending_confirmations: [], tools: [], active_run_id: '', watching_tasks: [], events_seq: 0 };
}
async function render() { const wrapper = mount(AgentChatView); wrappers.push(wrapper); await flushPromises(); return wrapper; }
beforeEach(() => {
  localStorage.clear(); setActivePinia(createPinia()); useAppStore().currentView = 'agent-chat'; root = ''; revision = 0;
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async () => snapshot());
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] }); vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream'); vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.spyOn(agentSessionApi, 'postMessage').mockResolvedValue({ run_id: 'R1', duplicate: false });
  vi.spyOn(agentSessionApi, 'callTool').mockImplementation(async (_sid, tool, args) => { root = String(args.root || ''); revision += 1; return { tool_call_id: tool, ok: true, result: {} }; });
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });
describe('创作输入素材与偏好', () => {
  it('读取显式目录后附偏好发送，续发相同目录沿用清单', async () => {
    const handoff = useCreationHandoffStore(); handoff.setCreationPreferences({ materialRoot: 'D:/素材', aspectRatio: '16:9', targetDuration: '2', researchWeb: true });
    const wrapper = await render(); await wrapper.get('[data-testid="agent-message-input"]').setValue('做图书视频'); await wrapper.get('.send-btn').trigger('click'); await flushPromises();
    expect(agentSessionApi.callTool).toHaveBeenCalledTimes(1); expect(agentSessionApi.callTool).toHaveBeenCalledWith('S1', 'inspect_materials', { root: 'D:/素材', max_depth: 2, max_files: 200 });
    expect(agentSessionApi.postMessage).toHaveBeenCalledWith('S1', '做图书视频\n\n创作偏好：\n画幅：16:9\n目标时长：2 秒\n先补充联网资料并附来源', expect.any(String));
    await wrapper.get('[data-testid="agent-message-input"]').setValue('继续改开场'); await wrapper.get('.send-btn').trigger('click'); await flushPromises();
    expect(agentSessionApi.callTool).toHaveBeenCalledTimes(1); expect(agentSessionApi.postMessage).toHaveBeenCalledTimes(2);
  });
  it('读取目录失败不发送且保留输入，允许修正后继续', async () => {
    useCreationHandoffStore().setCreationPreferences({ materialRoot: 'D:/失效目录' });
    vi.mocked(agentSessionApi.callTool).mockResolvedValueOnce({ tool_call_id: 'inspect', ok: false, result: { message: '素材路径无法读取' } });
    const wrapper = await render(); await wrapper.get('[data-testid="agent-message-input"]').setValue('保留这条需求'); await wrapper.get('.send-btn').trigger('click'); await flushPromises();
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled(); expect(wrapper.text()).toContain('素材路径无法读取');
    expect(wrapper.get('[data-testid="agent-message-input"]').element).toHaveProperty('value', '保留这条需求');
  });
  it('未设偏好发送原文，恢复已读取根路径后不会重复inspect', async () => {
    root = 'D:/已读取'; revision = 2; const wrapper = await render();
    expect(useCreationHandoffStore().materialRoot).toBe('D:/已读取');
    await wrapper.get('[data-testid="agent-message-input"]').setValue('保持原样'); await wrapper.get('.send-btn').trigger('click'); await flushPromises();
    expect(agentSessionApi.callTool).not.toHaveBeenCalled(); expect(agentSessionApi.postMessage).toHaveBeenCalledWith('S1', '保持原样', expect.any(String));
  });
  it('非正数时长在建立会话前阻止发送', async () => {
    useCreationHandoffStore().setCreationPreferences({ targetDuration: '-1' });
    const wrapper = await render(); await wrapper.get('[data-testid="agent-message-input"]').setValue('做视频'); await wrapper.get('.send-btn').trigger('click'); await flushPromises();
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled(); expect(agentSessionApi.callTool).not.toHaveBeenCalled(); expect(wrapper.text()).toContain('目标时长须为正数秒');
  });
});
