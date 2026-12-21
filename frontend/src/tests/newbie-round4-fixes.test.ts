// @vitest-environment happy-dom
/**
 * 第 3 轮验收遗留的 P2（第 4 轮修复）：
 *  - P2-7 对话页「新建会话」：清掉选择 → 建新会话，旧历史不删；
 *  - C5 对话页没有模型配置入口：头部「模型设置」+ 没用上模型时的「去配置模型」；
 *  - P2-9 页头就绪后 Agent 卡片仍写「原引擎启动中」：agent-store 跟着页头重读。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { nextTick, reactive } from 'vue';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';

const appStoreMock = reactive({
  addToast: vi.fn(),
  currentView: 'agent-chat',
  aiReady: null as null | { ready: boolean; reason: string },
  legacyStatus: null as null | { available: boolean },
});
vi.mock('../stores/app-state', () => ({ useAppStore: () => appStoreMock }));

import AgentChatView from '../views/AgentChatView.vue';
import { useAgentStore } from '../stores/agent-store';
import { apiClient } from '../services/api-client';

function snapshot(id: string, state: 'idle' | 'running' = 'idle'): AgentSessionSnapshot {
  return {
    session: { session_id: id, workspace: 'agent', state, material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
    manifest: { revision: 0, assets: [], errors: [] }, plan: null,
    pending_confirmations: [], active_run_id: state === 'running' ? 'r1' : '', tools: [], events_seq: 0,
  };
}

function baseMocks() {
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
}

describe('对话页：新建会话（P2-7）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    appStoreMock.currentView = 'agent-chat';
    appStoreMock.addToast.mockClear();
    baseMocks();
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  it('清除选择后建新会话，不删旧历史', async () => {
    const getSelection = vi.spyOn(agentSessionApi, 'getSelection')
      .mockResolvedValueOnce({ session_id: 'OLD', revision: 1 })
      .mockResolvedValueOnce({ session_id: '', revision: 2 });
    const clear = vi.spyOn(agentSessionApi, 'clearSelection').mockResolvedValue({ session_id: '', revision: 2 });
    const create = vi.spyOn(agentSessionApi, 'createSession').mockResolvedValue(snapshot('NEW'));
    vi.spyOn(agentSessionApi, 'setSelection').mockResolvedValue({ session_id: 'NEW', revision: 3 });
    vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async (sid: string) => snapshot(sid));
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });

    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.text()).toContain('会话 OLD');

    await wrapper.get('[data-testid="new-session"]').trigger('click');
    await flushPromises();

    expect(clear).toHaveBeenCalledWith('agent', 1);
    expect(create).toHaveBeenCalledTimes(1);
    expect(getSelection).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain('会话 NEW');
    expect(appStoreMock.addToast).toHaveBeenCalledWith(expect.objectContaining({ title: '已新建会话' }));
    wrapper.unmount();
  });

  it('处理中禁用，免得以为任务丢了', async () => {
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot('S1', 'running'));
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.get('[data-testid="new-session"]').attributes('disabled')).toBeDefined();
    wrapper.unmount();
  });

  it('工具/确认请求没回来之前禁用（评审 01M6ATW1HNH7）', async () => {
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot('S1'));
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    let finish!: (v: unknown) => void;
    vi.spyOn(agentSessionApi, 'decide').mockImplementation(() => new Promise((r) => { finish = r; }) as never);
    const { useAgentSessionStore } = await import('../stores/agent-session-store');
    const wrapper = mount(AgentChatView);
    await flushPromises();
    const btn = () => wrapper.get('[data-testid="new-session"]');
    expect(btn().attributes('disabled')).toBeUndefined();
    const pending = useAgentSessionStore().decide('c1', 'd', 'approve');
    await nextTick();
    expect(btn().attributes('disabled')).toBeDefined();
    finish({});
    await pending;
    await flushPromises();
    expect(btn().attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });

  it('工具调用回来时另一次刷新还在跑：等排队的那次刷完才放开（评审 01M6B7Y8F781）', async () => {
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    const getSession = vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot('S1'));
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({} as never);
    const { useAgentSessionStore } = await import('../stores/agent-session-store');
    const wrapper = mount(AgentChatView);
    await flushPromises();
    const store = useAgentSessionStore();

    // 页头那次刷新先发出去，读到的还是没有任务的旧快照，迟迟不回
    let finishHeader!: (v: AgentSessionSnapshot) => void;
    getSession.mockImplementationOnce(() => new Promise((r) => { finishHeader = r; }));
    const headerRefresh = store.refresh();
    const tool = store.callTool('preview', {});
    await flushPromises();
    expect(store.pendingOps).toBe(1); // 旧实现这里已经是 0

    finishHeader(snapshot('S1'));
    await headerRefresh;
    await tool;
    await flushPromises();
    expect(getSession.mock.calls.length).toBeGreaterThanOrEqual(3); // 排队的那次确实跑了
    expect(store.pendingOps).toBe(0);
    wrapper.unmount();
  });
});

describe('对话页：模型配置入口（C5）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    appStoreMock.currentView = 'agent-chat';
    baseMocks();
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot('S1'));
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  /** 服务端每轮回复事件：generated_by 是结构化字段，界面只看它，不匹配正文。 */
  function delta(seq: number, payload: Record<string, unknown>) {
    return { session_id: 'S1', run_id: 'r', seq, timestamp: '', type: 'message_delta', payload: { role: 'assistant', text: '…', ...payload } };
  }
  function withEvents(...events: ReturnType<typeof delta>[]) {
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events, latest_seq: events.length });
  }

  it('头部「模型设置」跳到统一模型配置中心', async () => {
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    const wrapper = mount(AgentChatView);
    await flushPromises();
    await wrapper.get('[data-testid="model-settings"]').trigger('click');
    expect(appStoreMock.currentView).toBe('settings');
    wrapper.unmount();
  });

  it('上一轮没用上模型时给「去配置模型」（看 generated_by，不看正文）', async () => {
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    // 正文故意不带「本轮未使用模型」：后端改文案也不影响提示条
    withEvents(delta(1, { generated_by: 'model' }), delta(2, { generated_by: 'local_rules', text: '已识别需求' }));
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.find('[data-testid="model-fix"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it('正常用上模型时不出提示；不带 generated_by 的附加提示不算一轮', async () => {
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    withEvents(delta(1, { generated_by: 'local_rules' }), delta(2, { generated_by: 'model' }),
      delta(3, { text: '还没有素材目录：先在左侧选择目录' }));
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.find('[data-testid="model-fix"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe('工作台显示对话页进度（P2-5）', () => {
  beforeEach(() => { setActivePinia(createPinia()); appStoreMock.currentView = 'agent-work'; });
  afterEach(() => { vi.restoreAllMocks(); });

  it('对话里有方案时显示摘要，点按钮回对话；只读，不建会话', async () => {
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    const snap = snapshot('S1');
    snap.plan = { revision: 8, mode: 'shots', shots: [{}, {}, {}] } as never;
    snap.manifest = { revision: 1, assets: [{}, {}] as never, errors: [] };
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snap);
    const create = vi.spyOn(agentSessionApi, 'createSession');
    const { default: AgentChatSummary } = await import('../components/agent/AgentChatSummary.vue');
    const wrapper = mount(AgentChatSummary);
    await flushPromises();
    const text = wrapper.get('[data-testid="chat-summary"]').text();
    expect(text).toContain('方案 v8（逐镜，3 镜）');
    expect(text).toContain('素材 2 个');
    await wrapper.get('button').trigger('click');
    expect(appStoreMock.currentView).toBe('agent-chat');
    expect(create).not.toHaveBeenCalled();
  });

  it('在 KeepAlive 里切回来会重读（评审 01M6AV41JFDF / 01M6AV30AF8E）', async () => {
    const getSelection = vi.spyOn(agentSessionApi, 'getSelection')
      .mockResolvedValueOnce({ session_id: '', revision: 0 })
      .mockResolvedValue({ session_id: 'S1', revision: 1 });
    const snap = snapshot('S1');
    snap.plan = { revision: 2, mode: 'shots', shots: [{}] } as never;
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snap);
    const { default: AgentChatSummary } = await import('../components/agent/AgentChatSummary.vue');
    const { defineComponent, h, KeepAlive, ref } = await import('vue');
    const show = ref(true);
    const Other = defineComponent({ render: () => h('i') });
    const Host = defineComponent({
      setup: () => () => h(KeepAlive, null, [show.value ? h(AgentChatSummary, { key: 'w' }) : h(Other, { key: 'o' })]),
    });
    const wrapper = mount(Host);
    await flushPromises();
    expect(wrapper.find('[data-testid="chat-summary"]').exists()).toBe(false);
    show.value = false; await flushPromises();
    show.value = true; await flushPromises();
    expect(getSelection.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(wrapper.get('[data-testid="chat-summary"]').text()).toContain('方案 v2');
  });

  it('没有选中会话或读取失败时不显示', async () => {
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValueOnce({ session_id: '', revision: 0 });
    const { default: AgentChatSummary } = await import('../components/agent/AgentChatSummary.vue');
    const a = mount(AgentChatSummary);
    await flushPromises();
    expect(a.find('[data-testid="chat-summary"]').exists()).toBe(false);
    vi.spyOn(agentSessionApi, 'getSelection').mockRejectedValueOnce(new Error('503'));
    const b = mount(AgentChatSummary);
    await flushPromises();
    expect(b.find('[data-testid="chat-summary"]').exists()).toBe(false);
  });
});

describe('Agent 卡片跟着页头恢复（P2-9）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    appStoreMock.aiReady = null;
    appStoreMock.legacyStatus = null;
  });
  afterEach(() => { vi.restoreAllMocks(); });

  it('页头变成就绪时，卡片重读 agent/status', async () => {
    const status = vi.spyOn(apiClient, 'getAgentStatus')
      .mockResolvedValueOnce({ ready: false, configured: false, reason: '原引擎启动中' } as never)
      .mockResolvedValueOnce({ ready: true, configured: true, reason: '' } as never);
    const store = useAgentStore();
    await store.initialize();
    expect(store.isAiConfigured).toBe(false);

    appStoreMock.aiReady = { ready: true, reason: '' };
    await nextTick();
    await flushPromises();

    expect(status).toHaveBeenCalledTimes(2);
    expect(store.isAiConfigured).toBe(true);
  });

  it('两边结论一致时不重复请求', async () => {
    const status = vi.spyOn(apiClient, 'getAgentStatus')
      .mockResolvedValue({ ready: true, configured: true, reason: '' } as never);
    const store = useAgentStore();
    await store.initialize();
    appStoreMock.aiReady = { ready: true, reason: '' };
    await nextTick();
    await flushPromises();
    expect(status).toHaveBeenCalledTimes(1);
  });

  it('本机没配模型时，原引擎连上也重读，不停在「原引擎启动中」', async () => {
    const status = vi.spyOn(apiClient, 'getAgentStatus')
      .mockResolvedValueOnce({ ready: false, configured: false, reason: '原引擎启动中，就绪后会自动复查' } as never)
      .mockResolvedValueOnce({ ready: false, configured: false, reason: '未配置模型密钥' } as never);
    const store = useAgentStore();
    await store.initialize();
    expect(store.engineWarmingUp).toBe(true);

    // aiReady 一直是 false（没配模型），只有原引擎连上这一条线索
    appStoreMock.legacyStatus = { available: true };
    await nextTick();
    await flushPromises();

    expect(status).toHaveBeenCalledTimes(2);
    expect(store.engineWarmingUp).toBe(false);
    expect(store.aiMissingReason).toContain('未配置');
  });
});
