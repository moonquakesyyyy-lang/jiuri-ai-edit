// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useAppStore } from '../stores/app-state';
import {
  CREATION_DRAFTS_STORAGE_KEY,
  MAX_AGENT_DRAFT_SESSIONS,
  useCreationHandoffStore,
} from '../stores/creation-handoff-store';

const wrappers: VueWrapper[] = [];
function snapshot(sessionId = 'S1'): AgentSessionSnapshot {
  return {
    session: { session_id: sessionId, workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 3, asset_manifest_revision: 1, last_run_id: '' },
    plan: { plan_id: `P-${sessionId}`, session_id: sessionId, revision: 3, mode: 'shots', options: {}, unsupported: [],
      shots: [0, 1].map(index => ({ index, asset_id: 'book', asset_name: '图书.mp4',
        source_start_seconds: index * 2, source_end_seconds: index * 2 + 2,
        timeline_start_seconds: index * 2, timeline_end_seconds: index * 2 + 2 })) },
    manifest: { revision: 1, assets: [{ asset_id: 'book', name: '图书.mp4', path: '/book.mp4' }], errors: [] },
    pending_confirmations: [], tools: [], watching_tasks: ['T-first', 'T-selected'], active_run_id: '', events_seq: 0,
  };
}
function render() {
  const wrapper = mount(AgentChatView);
  wrappers.push(wrapper);
  return wrapper;
}
function input(wrapper: VueWrapper): HTMLTextAreaElement {
  return wrapper.get('[data-testid="agent-message-input"]').element as HTMLTextAreaElement;
}
function persisted() {
  return JSON.parse(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY) || '{}');
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  useAppStore().currentView = 'agent-chat';
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async sessionId => snapshot(sessionId));
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.spyOn(agentSessionApi, 'postMessage').mockResolvedValue({ run_id: 'R1', duplicate: false });
  vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({ tool_call_id: 'observe', ok: true,
    result: { task_id: 'T-selected', observed: 'explicit', state: 'running' } });
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('创作会话恢复与上下文集成', () => {
  it('恢复完成前禁用输入，先恢复该会话草稿并保留待追加需求', async () => {
    let resolveSelection!: (selection: { session_id: string; revision: number }) => void;
    vi.mocked(agentSessionApi.getSelection).mockImplementation(() => new Promise(resolve => { resolveSelection = resolve; }));
    const handoff = useCreationHandoffStore();
    handoff.setAgentDraft('S1', '已保存的开场');
    handoff.stagePrompt('工作台补充特写');
    const wrapper = render();
    await nextTick();
    expect(input(wrapper).disabled).toBe(true);
    expect(handoff.pendingPrompt).toBe('工作台补充特写');
    resolveSelection({ session_id: 'S1', revision: 1 });
    await flushPromises();
    expect(input(wrapper).disabled).toBe(false);
    expect(input(wrapper).value).toBe('已保存的开场');
    expect(handoff.pendingPrompt).toBe('工作台补充特写');
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
  });

  it('会话草稿容量已满时保留交接队列及持久化原文', async () => {
    const handoff = useCreationHandoffStore();
    for (let index = 0; index < MAX_AGENT_DRAFT_SESSIONS; index += 1) {
      handoff.setAgentDraft(`saved-${index}`, `原草稿 ${index}`);
    }
    handoff.stagePrompt('满额后的创作需求');
    const wrapper = render();
    await flushPromises();
    expect(input(wrapper).value).toBe('');
    expect(handoff.pendingPrompt).toBe('满额后的创作需求');
    expect(persisted().prompts).toEqual(['满额后的创作需求']);
    expect(Object.keys(persisted().agentDrafts)).toHaveLength(MAX_AGENT_DRAFT_SESSIONS);
    expect(wrapper.get('[data-testid="creation-handoff-pending"]').text()).toContain('满额后的创作需求');
    await wrapper.get('[data-testid="append-creation-prompt"]').trigger('click');
    expect(handoff.pendingCount).toBe(1);
    expect(input(wrapper).value).toBe('');
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
  });

  it('POST 失败且快照刷新成功时保留输入、持久草稿与原错误', async () => {
    vi.mocked(agentSessionApi.postMessage).mockRejectedValue(new Error('发送失败：连接中断'));
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="agent-message-input"]').setValue('失败后应保留的创作需求');
    const getSessionCount = vi.mocked(agentSessionApi.getSession).mock.calls.length;
    await wrapper.get('.send-btn').trigger('click');
    await flushPromises();
    expect(agentSessionApi.getSession).toHaveBeenCalledTimes(getSessionCount + 1);
    expect(input(wrapper).value).toBe('失败后应保留的创作需求');
    expect(useCreationHandoffStore().getAgentDraft('S1')).toBe('失败后应保留的创作需求');
    expect(persisted().agentDrafts.S1).toBe('失败后应保留的创作需求');
    expect(useAgentSessionStore().error).toBe('发送失败：连接中断');
    expect(wrapper.text()).toContain('发送失败：连接中断');
  });

  it('POST 成功清除当前会话草稿并保留其他会话草稿', async () => {
    const handoff = useCreationHandoffStore();
    handoff.setAgentDraft('S1', '本次发送的需求');
    handoff.setAgentDraft('S-other', '另一会话未完成的需求');
    const wrapper = render();
    await flushPromises();
    await wrapper.get('.send-btn').trigger('click');
    await flushPromises();
    expect(agentSessionApi.postMessage).toHaveBeenCalledWith('S1', '本次发送的需求', expect.any(String));
    expect(input(wrapper).value).toBe('');
    expect(handoff.getAgentDraft('S1')).toBe('');
    expect(persisted().agentDrafts).toEqual({ 'S-other': '另一会话未完成的需求' });
  });

  it('逐条追加交接需求后按序持久化，刷新恢复不会重复接收', async () => {
    const handoff = useCreationHandoffStore();
    handoff.setAgentDraft('S1', '原有草稿');
    handoff.stagePrompt('第一条补充');
    handoff.stagePrompt('第二条补充');
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="append-creation-prompt"]').trigger('click');
    expect(input(wrapper).value).toBe('原有草稿\n\n第一条补充');
    expect(persisted().prompts).toEqual(['第二条补充']);
    await wrapper.get('[data-testid="append-creation-prompt"]').trigger('click');
    expect(input(wrapper).value).toBe('原有草稿\n\n第一条补充\n\n第二条补充');
    expect(persisted().prompts).toEqual([]);
    const pinia = createPinia();
    setActivePinia(pinia);
    const restored = useCreationHandoffStore();
    expect(restored.pendingCount).toBe(0);
    expect(restored.getAgentDraft('S1')).toBe('原有草稿\n\n第一条补充\n\n第二条补充');
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
  });

  it('选镜需求追加到原草稿，方案修订后清除选中镜头', async () => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="agent-message-input"]').setValue('保留整体节奏要求');
    await wrapper.get('[data-testid="context-shot-1"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="agent-shot-1"]').attributes('data-selected')).toBe('true');
    await wrapper.get('[data-testid="context-use-shot"]').trigger('click');
    expect(input(wrapper).value).toContain('保留整体节奏要求\n\n请修改当前方案 v3 的第 2 镜');
    expect(useCreationHandoffStore().getAgentDraft('S1')).toBe(input(wrapper).value);
    useAgentSessionStore().snapshot!.plan!.revision = 4;
    await nextTick();
    expect(wrapper.find('[data-testid="context-selected-shot"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="context-use-shot"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="agent-shot-1"]').attributes('data-selected')).toBe('false');
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
  });

  it('定位会话任务后查询明确传入所选任务 ID', async () => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="context-focus-task"][data-task-id="T-selected"]').trigger('click');
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="observe-execution"]').trigger('click');
    await flushPromises();
    expect(agentSessionApi.callTool).toHaveBeenCalledWith('S1', 'observe_execution', { task_id: 'T-selected' });
  });

  it('切换会话恢复各自草稿并清除镜头和任务选择', async () => {
    const handoff = useCreationHandoffStore();
    handoff.setAgentDraft('S1', '第一会话内容');
    handoff.setAgentDraft('S2', '第二会话内容');
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="context-shot-0"]').trigger('click');
    await wrapper.get('[data-testid="context-focus-task"][data-task-id="T-selected"]').trigger('click');
    const store = useAgentSessionStore();
    const next = snapshot('S2');
    next.watching_tasks = ['T-S2'];
    store.snapshot = next;
    store.sessionId = 'S2';
    await nextTick();
    expect(input(wrapper).value).toBe('第二会话内容');
    expect(handoff.getAgentDraft('S1')).toBe('第一会话内容');
    expect(wrapper.find('[data-testid="context-selected-shot"]').exists()).toBe(false);
    expect(wrapper.find('[data-task-id="T-selected"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="execution-status"]').exists()).toBe(false);
    await wrapper.get('[data-testid="observe-execution"]').trigger('click');
    await flushPromises();
    expect(agentSessionApi.callTool).toHaveBeenCalledWith('S2', 'observe_execution', {});
  });

  it('剧本工作区关闭重开及会话重置往返保留各自未保存内容', async () => {
    const wrapper = render();
    await flushPromises();
    const store = useAgentSessionStore();
    await wrapper.get('[data-testid="show-story-draft"]').trigger('click');
    await wrapper.get('[data-testid="story-title"]').setValue('第一会话未保存标题');
    await wrapper.get('[data-testid="story-script"]').setValue('家长与孩子共同读一页。');
    await wrapper.get('[data-testid="show-agent-plan"]').trigger('click');
    expect(wrapper.get('[data-testid="story-draft-workspace"]').attributes('style')).toContain('display: none');
    await wrapper.get('[data-testid="show-story-draft"]').trigger('click');
    const title = () => (wrapper.get('[data-testid="story-title"]').element as HTMLInputElement).value;
    expect(title()).toBe('第一会话未保存标题');
    store.sessionId = '';
    store.snapshot = null;
    await nextTick();
    expect(wrapper.find('[data-testid="story-draft-workspace"]').exists()).toBe(true);
    expect(wrapper.get('.story-fields').attributes('disabled')).toBeDefined();
    store.snapshot = snapshot('S2');
    store.sessionId = 'S2';
    await nextTick();
    expect(title()).toBe('');
    await wrapper.get('[data-testid="story-title"]').setValue('第二会话未保存标题');
    store.sessionId = '';
    store.snapshot = null;
    await nextTick();
    store.snapshot = snapshot('S1');
    store.sessionId = 'S1';
    await nextTick();
    expect(title()).toBe('第一会话未保存标题');
    expect((wrapper.get('[data-testid="story-script"]').element as HTMLTextAreaElement).value).toBe('家长与孩子共同读一页。');
    expect(wrapper.find('[data-testid="story-unsaved"]').exists()).toBe(true);
    store.snapshot = snapshot('S2');
    store.sessionId = 'S2';
    await nextTick();
    expect(title()).toBe('第二会话未保存标题');
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
  });
});
