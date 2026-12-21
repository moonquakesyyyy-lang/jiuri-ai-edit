// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { defineComponent, h } from 'vue';
import App from '../App.vue';
import AgentChatView from '../views/AgentChatView.vue';
import CreationWorkbenchView from '../views/CreationWorkbenchView.vue';
import { agentSessionApi, type AgentSessionMessage, type AgentSessionSnapshot } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';
import { useAppStore } from '../stores/app-state';
import { useTaskStore } from '../stores/task-store';
import { useUpdateStore } from '../stores/update-store';
import { desktopBridge } from '../services/desktop-bridge';
import { apiClient } from '../services/api-client';
import { creationProjectApi, emptyBriefContent } from '../services/creation-project-api';

vi.mock('../views/BatchRemixView.vue', () => ({ __esModule: true, default: defineComponent({ name: 'BatchRemixView', setup: () => () => h('div', { 'data-testid': 'mix-page' }, '批量混剪') }) }));
vi.mock('../views/ReplicateView.vue', () => ({ __esModule: true, default: defineComponent({ name: 'ReplicateView', setup: () => () => h('div', { 'data-testid': 'replicate-page' }, '爆款复刻') }) }));

let selected = '';
let selectionRevision = 0;
let messages: AgentSessionMessage[] = [];
const wrappers: VueWrapper[] = [];
function snapshot(sid = 'S-single-entry'): AgentSessionSnapshot {
  return { session: { session_id: sid, workspace: 'agent', state: 'idle', material_root: '',
    output_dir: '', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
  manifest: { revision: 0, assets: [], errors: [] }, plan: null, pending_confirmations: [],
  watching_tasks: [], active_run_id: '', tools: [], events_seq: 0 };
}
async function render() {
  const wrapper = mount(App, { attachTo: document.body, global: { stubs: {
    TitleBar: true, ToastContainer: true, UpdateBanner: true,
    StoryDraftWorkspace: true, SubtitleWorkspace: true, PrecutWorkspace: true, SentenceEditWorkspace: true,
    VideoPreviewModal: true,
  } } });
  wrappers.push(wrapper);
  await flushPromises();
  return wrapper;
}
async function settle() { await flushPromises(); }

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  selected = ''; selectionRevision = 0; messages = [];
  vi.spyOn(agentSessionApi, 'getSelection').mockImplementation(async () => ({ session_id: selected, revision: selectionRevision }));
  vi.spyOn(agentSessionApi, 'setSelection').mockImplementation(async (_workspace, sid) => {
    selected = sid; selectionRevision += 1;
    return { session_id: selected, revision: selectionRevision };
  });
  vi.spyOn(agentSessionApi, 'createSession').mockImplementation(async () => {
    selected = 'S-single-entry'; selectionRevision += 1;
    return snapshot(selected);
  });
  vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async sid => snapshot(sid));
  vi.spyOn(agentSessionApi, 'listMessages').mockImplementation(async () => ({ messages: [...messages] }));
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/single-entry-stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.spyOn(agentSessionApi, 'postMessage').mockImplementation(async (_sid, text) => {
    messages.push({ message_id: `M-${messages.length + 1}`, role: 'user', text, run_id: 'R-local', ts: '' });
    return { run_id: 'R-local', duplicate: false };
  });
  vi.spyOn(agentSessionApi, 'callTool').mockRejectedValue(new Error('Unexpected tool request'));
  vi.spyOn(apiClient, 'getModelHub').mockResolvedValue({ providers: [], assignments: {}, uses: [], protocols: [], presets: {} });
  vi.spyOn(creationProjectApi, 'getCreation').mockImplementation(async sessionId => ({
    brief: { session_id: sessionId, brief_id: `brief-${sessionId}`, revision: 0,
      content: emptyBriefContent(), created_at: '', updated_at: '' }, flow: null,
  }));
  const app = useAppStore();
  vi.spyOn(app, 'checkHealth').mockResolvedValue();
  vi.spyOn(app, 'startHealthAutoRefresh').mockImplementation(() => {});
  vi.spyOn(app, 'stopHealthAutoRefresh').mockImplementation(() => {});
  vi.spyOn(useTaskStore(), 'fetchTasks').mockResolvedValue();
  vi.spyOn(useUpdateStore(), 'init').mockResolvedValue();
  vi.spyOn(desktopBridge, 'onNativeDrop').mockReturnValue(() => {});
  vi.spyOn(desktopBridge, 'notifyReady').mockResolvedValue();
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  useAgentSessionStore().stopEventStream();
  vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear();
});

describe('首页同页创作入口', () => {
  it('正常会话工作台可打开按句剪辑入口', async () => {
    selected = 'S-single-entry'; selectionRevision = 1;
    const wrapper = await render();
    await wrapper.get('[data-testid="continue-session"]').trigger('click');
    await settle();
    const button = wrapper.get('[data-testid="show-sentence-workspace"]');
    expect(button.isVisible()).toBe(true);
    await button.trigger('click');
    await settle();
    expect(wrapper.find('sentence-edit-workspace-stub').exists()).toBe(true);
  });
  it.each(['running', 'task', 'confirmation'] as const)('当前创作有 %s 时保留素材与待发草稿', async busy => {
    selected = 'S-single-entry'; selectionRevision = 1;
    const current = snapshot(selected);
    current.session.material_root = 'D:/原素材';
    current.manifest = { revision: 2, assets: [{ asset_id: 'original', name: '原视频.mp4', path: 'D:/原素材/原视频.mp4' }], errors: [] };
    current.plan = { plan_id: 'P-protected', session_id: selected, revision: 3, mode: 'shots', options: {}, shots: [], unsupported: [] };
    if (busy === 'running') current.session.state = 'running';
    if (busy === 'task') current.watching_tasks = ['T-current'];
    if (busy === 'confirmation') current.pending_confirmations = [{ confirmation_id: 'C-current', action: 'start_render', args: {}, digest: 'digest', state: 'pending' }];
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(current);
    const wrapper = await render();
    const before = JSON.stringify(useAgentSessionStore().snapshot);
    await wrapper.get('[data-testid="creation-material-root"]').setValue('D:/新素材');
    await wrapper.get('[data-testid="creation-prompt"]').setValue('采用新素材调整视频');
    await wrapper.get('form.creation-composer').trigger('submit');
    await settle();
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
    expect(useCreationHandoffStore().homeDraft).toBe('采用新素材调整视频');
    expect(JSON.stringify(useAgentSessionStore().snapshot)).toBe(before);
    expect(wrapper.get('[data-testid="creation-submit-error"]').text()).toContain('草稿已保留');
  });

  it('首屏只保留创作工作台入口与一个内嵌 Agent', async () => {
    const wrapper = await render();
    expect(wrapper.findAll('.sidebar [data-view="creation-home"]')).toHaveLength(1);
    expect(wrapper.find('.sidebar [data-view="agent-chat"]').exists()).toBe(false);
    expect(wrapper.get('.sidebar [data-view="creation-home"] .nav-label').text()).toBe('创作工作台');
    expect(wrapper.get('.sidebar [aria-current="page"]').attributes('data-view')).toBe('creation-home');
    expect(wrapper.findAll('.sidebar [aria-label="对话列表"]')).toHaveLength(1);
    expect(wrapper.findAll('.sidebar [aria-label="画布列表"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="creation-prompt"]').isVisible()).toBe(true);
    expect(wrapper.get('[data-testid="agent-message-input"]').isVisible()).toBe(false);
    expect(wrapper.findAllComponents(AgentChatView)).toHaveLength(1);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
  });

  it('首页发送一次即提交消息，第二条沿用同一会话', async () => {
    const wrapper = await render();
    await wrapper.get('[data-testid="creation-prompt"]').setValue('  做三条图书视频  ');
    await wrapper.get('form.creation-composer').trigger('submit');
    await settle();
    expect(agentSessionApi.createSession).toHaveBeenCalledOnce();
    expect(agentSessionApi.postMessage).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.postMessage).toHaveBeenNthCalledWith(1, 'S-single-entry', '做三条图书视频', expect.any(String));
    expect(wrapper.get('[data-testid="creation-conversation"]').isVisible()).toBe(true);
    expect(wrapper.get('[data-testid="agent-message-input"]').isVisible()).toBe(true);
    expect(useAppStore().currentView).toBe('creation-home');
    expect(wrapper.findAllComponents(AgentChatView)).toHaveLength(1);
    await wrapper.get('[data-testid="agent-message-input"]').setValue('第二条开头突出年级');
    await wrapper.get('.send-btn').trigger('click');
    await settle();
    expect(agentSessionApi.postMessage).toHaveBeenCalledTimes(2);
    expect(agentSessionApi.postMessage).toHaveBeenNthCalledWith(2, 'S-single-entry', '第二条开头突出年级', expect.any(String));
    expect(agentSessionApi.createSession).toHaveBeenCalledOnce();
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
  });

  it('专业页面往返保持单一内嵌 Agent 与同会话草稿', async () => {
    selected = 'S-single-entry'; selectionRevision = 1;
    const wrapper = await render();
    await wrapper.get('[data-testid="continue-session"]').trigger('click');
    await settle();
    const agent = wrapper.getComponent(AgentChatView).vm.$.uid;
    const workbench = wrapper.getComponent(CreationWorkbenchView).vm.$.uid;
    const streamCalls = () => vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/single-entry-stream')).length;
    const streamsBefore = streamCalls();
    await wrapper.get('[data-testid="agent-message-input"]').setValue('保持原有节奏');
    await wrapper.get('[data-testid="back-to-creation-start"]').trigger('click');
    expect(wrapper.get('[data-testid="creation-prompt"]').isVisible()).toBe(true);
    await wrapper.get('[data-testid="continue-session"]').trigger('click');
    await settle();
    for (const view of ['mix', 'replicate'] as const) {
      await wrapper.get('[data-testid="back-to-creation-start"]').trigger('click');
      await wrapper.get(`[data-testid="workflow-${view}"]`).trigger('click');
      await settle();
      expect(useAppStore().currentView).toBe(view);
      expect(wrapper.find(`[data-testid="${view}-page"]`).exists()).toBe(true);
      await wrapper.get('.sidebar [data-view="creation-home"]').trigger('click');
      await settle();
      expect(wrapper.findAllComponents(AgentChatView)).toHaveLength(1);
      expect(wrapper.getComponent(AgentChatView).vm.$.uid).toBe(agent);
      expect(wrapper.getComponent(CreationWorkbenchView).vm.$.uid).toBe(workbench);
      await wrapper.get('[data-testid="continue-session"]').trigger('click');
      await settle();
      expect((wrapper.get('[data-testid="agent-message-input"]').element as HTMLTextAreaElement).value).toBe('保持原有节奏');
    }
    useAppStore().currentView = 'agent-chat';
    await settle();
    expect(useAppStore().currentView).toBe('creation-home');
    expect(wrapper.getComponent(CreationWorkbenchView).vm.$.uid).toBe(workbench);
    expect(wrapper.getComponent(AgentChatView).vm.$.uid).toBe(agent);
    expect(wrapper.get('.sidebar [aria-current="page"]').attributes('data-view')).toBe('creation-home');
    expect(streamCalls()).toBe(streamsBefore);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
  });

  it('首页消息发送失败时保留主页草稿和内嵌对话原草稿', async () => {
    selected = 'S-single-entry'; selectionRevision = 1;
    const handoff = useCreationHandoffStore();
    handoff.setAgentDraft(selected, '已写好的开场要求');
    vi.mocked(agentSessionApi.postMessage).mockRejectedValue(new Error('本地 fixture：发送失败'));
    const wrapper = await render();
    await wrapper.get('[data-testid="creation-prompt"]').setValue('本轮新增的年级要求');
    await wrapper.get('form.creation-composer').trigger('submit');
    await settle();
    expect(agentSessionApi.postMessage).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.postMessage).toHaveBeenCalledWith(selected, '本轮新增的年级要求', expect.any(String));
    expect(handoff.homeDraft).toBe('本轮新增的年级要求');
    expect(handoff.getAgentDraft(selected)).toBe('已写好的开场要求\n\n本轮新增的年级要求');
    expect((wrapper.get('[data-testid="agent-message-input"]').element as HTMLTextAreaElement).value)
      .toBe('已写好的开场要求\n\n本轮新增的年级要求');
    expect(wrapper.get('[data-testid="creation-submit-error"]').text()).toContain('草稿已保留');
    expect(useAgentSessionStore().error).toBe('本地 fixture：发送失败');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
  });
});
