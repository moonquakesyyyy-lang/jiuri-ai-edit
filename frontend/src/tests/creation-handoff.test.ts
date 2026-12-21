import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, KeepAlive, nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import AgentChatView from '../views/AgentChatView.vue';
import CreationWorkbenchView from '../views/CreationWorkbenchView.vue';
import Sidebar from '../components/common/Sidebar.vue';
import { agentSessionApi } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { projectSpaceApi } from '../services/project-space-api';
import { useAppStore } from '../stores/app-state';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';

function projectRecord(sessionId: string, title: string, workspace = 'agent') {
  return {
    session_id: sessionId, workspace, state: 'idle', created_at: '', updated_at: '', plan_revision: 0,
    title, archived: 0, index_revision: 1,
    summary: {
      kind: '自由创作', asset_count: 0, task_count: 0, asset_names: [], story_title: '',
      speech_title: '', task_types: [], excerpt: '', plan_revision: 0, workspace, state: 'idle',
    },
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue({
    session: { session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
    manifest: { revision: 0, assets: [], errors: [] }, plan: null,
    pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0,
  });
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('创作工作台需求交接', () => {
  it('按序接收多条需求，跳过空输入', () => {
    const handoff = useCreationHandoffStore();
    handoff.stagePrompt('   ');
    handoff.stagePrompt('  图书开箱  ');
    handoff.stagePrompt('补上封面特写');
    expect(handoff.consumePrompt()).toBe('图书开箱');
    expect(handoff.pendingPrompt).toBe('补上封面特写');
    expect(handoff.consumePrompt()).toBe('补上封面特写');
    expect(handoff.pendingPrompt).toBe('');
  });

  it('侧栏主入口与首页workflow往返，保留专业视图状态', async () => {
    const app = useAppStore();
    const sidebar = mount(Sidebar);
    expect(app.currentView).toBe('creation-home');
    expect(sidebar.find('[data-view="mix"]').exists()).toBe(false);
    expect(sidebar.find('[data-view="replicate"]').exists()).toBe(false);
    await sidebar.get('[data-view="creation-home"]').trigger('click');
    expect(app.currentView).toBe('creation-home');
    expect(sidebar.get('[data-view="creation-home"]').attributes('aria-current')).toBe('page');
    app.currentView = 'mix';
    expect(sidebar.get('[data-view="creation-home"]').attributes('aria-current')).toBe('page');
    await sidebar.get('[data-view="creation-home"]').trigger('click');
    expect(app.currentView).toBe('creation-home');
    sidebar.unmount();

    const workbench = mount(CreationWorkbenchView);
    await flushPromises();
    await workbench.get('[data-testid="workflow-mix"]').trigger('click');
    expect(app.currentView).toBe('mix');
    app.currentView = 'creation-home';
    await nextTick();
    await workbench.get('[data-testid="workflow-replicate"]').trigger('click');
    expect(app.currentView).toBe('replicate');
    app.currentView = 'creation-home';
    await nextTick();
    await workbench.get('[data-testid="workflow-free"]').trigger('click');
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    workbench.unmount();
  });

  it('侧栏对话列表读取现有会话并打开原会话', async () => {
    const app = useAppStore();
    vi.spyOn(projectSpaceApi, 'list').mockResolvedValue({
      projects: [{ session_id: 'S-history', workspace: 'agent', state: 'idle', created_at: '', updated_at: '', plan_revision: 0,
        title: 'S-history', archived: 0, index_revision: 1,
        summary: { kind: '自由创作', asset_count: 0, task_count: 0, asset_names: [], story_title: '',
          speech_title: '', task_types: [], excerpt: '保留的会话', plan_revision: 0, workspace: 'agent', state: 'idle' } }], count: 1,
    });
    vi.spyOn(agentSessionApi, 'openProject').mockResolvedValue({ session_id: 'S-history', revision: 2 });
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue({
      session: { session_id: 'S-history', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
        plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
      manifest: { revision: 0, assets: [], errors: [] }, plan: null, pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0,
    });
    const wrapper = mount(Sidebar);
    await flushPromises();
    await wrapper.get('[data-testid="toggle-session-list"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="sidebar-session-S-history"]').trigger('click');
    await flushPromises();
    expect(agentSessionApi.openProject).toHaveBeenCalledWith('S-history', 1, '');
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    expect(app.currentView).toBe('creation-home');
    wrapper.unmount();
  });

  it('侧栏复用最近作品列表生成会话导航', async () => {
    vi.spyOn(projectSpaceApi, 'list').mockResolvedValue({
      projects: [{ session_id: 'S-cached', workspace: 'agent', state: 'idle', created_at: '', updated_at: '',
        plan_revision: 4, title: '图书阅读讲解', archived: 0, index_revision: 2,
        summary: { kind: '批量混剪', asset_count: 2, task_count: 0, asset_names: ['书本.mp4'], story_title: '',
          speech_title: '', task_types: [], excerpt: '为三年级做三条阅读短视频', plan_revision: 4, workspace: 'agent', state: 'idle' } }], count: 1,
    });
    const wrapper = mount(Sidebar);
    await wrapper.get('[data-testid="toggle-session-list"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="sidebar-session-S-cached"]').text()).toContain('图书阅读讲解');
    await wrapper.get('[data-testid="toggle-project-list"]').trigger('click');
    expect(wrapper.get('[data-testid="sidebar-project-S-cached"]').text()).toContain('图书阅读讲解');
    wrapper.unmount();
  });

  it('开始新对话遵守当前任务与确认守卫', async () => {
    const session = useAgentSessionStore();
    session.sessionId = 'S-busy';
    session.snapshot = { session: { session_id: 'S-busy', workspace: 'agent', state: 'idle', material_root: '',
      output_dir: '', plan_revision: 1, asset_manifest_revision: 0, last_run_id: '' },
      manifest: { revision: 0, assets: [], errors: [] }, plan: null,
      pending_confirmations: [{ confirmation_id: 'C-busy' }], active_run_id: '', tools: [], events_seq: 0 } as any;
    const reset = vi.spyOn(session, 'reset');
    const wrapper = mount(Sidebar);
    const newConversation = wrapper.get('[data-testid="new-creation-conversation"]');
    expect(newConversation.attributes('disabled')).toBeDefined();
    await newConversation.trigger('click');
    expect(reset).not.toHaveBeenCalled();
    expect(session.sessionId).toBe('S-busy');
    wrapper.unmount();
  });

  it('窄屏图标栏可展开列表并保持真实点击路径', async () => {
    vi.spyOn(projectSpaceApi, 'list').mockResolvedValue({
      projects: [projectRecord('S-rail', '窄屏对话')], count: 1,
    });
    const session = useAgentSessionStore();
    const openProject = vi.spyOn(session, 'openProject').mockResolvedValue(true);
    const wrapper = mount(Sidebar);
    const railToggle = wrapper.get('[data-testid="toggle-sidebar-rail"]');
    expect(railToggle.attributes('aria-expanded')).toBe('false');
    expect(wrapper.get('aside').classes()).not.toContain('rail-open');

    await railToggle.trigger('click');
    expect(railToggle.attributes('aria-expanded')).toBe('true');
    expect(wrapper.get('aside').classes()).toContain('rail-open');
    await wrapper.get('[data-testid="toggle-session-list"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="sidebar-session-S-rail"]').trigger('click');
    await flushPromises();

    expect(openProject).toHaveBeenCalledWith('S-rail', 'agent');
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    expect(useAppStore().currentView).toBe('creation-home');
    expect(wrapper.get('aside').classes()).not.toContain('rail-open');
    wrapper.unmount();
  });

  it('历史列表再次展开会刷新，且同一时刻不重复请求', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-19T08:00:00Z'));
    const list = vi.spyOn(projectSpaceApi, 'list')
      .mockResolvedValueOnce({ projects: [projectRecord('S-old', '旧标题')], count: 1 })
      .mockResolvedValueOnce({
        projects: [projectRecord('S-old', '已改名'), projectRecord('S-new', '新建作品')], count: 2,
      });
    const wrapper = mount(Sidebar);

    await wrapper.get('[data-testid="toggle-session-list"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="sidebar-session-S-old"]').text()).toContain('旧标题');
    await wrapper.get('[data-testid="toggle-session-list"]').trigger('click');

    vi.setSystemTime(new Date('2026-11-19T08:00:06Z'));
    await wrapper.get('[data-testid="toggle-session-list"]').trigger('click');
    await flushPromises();
    expect(list).toHaveBeenCalledTimes(2);
    expect(wrapper.get('[data-testid="sidebar-session-S-old"]').text()).toContain('已改名');
    expect(wrapper.get('[data-testid="sidebar-session-S-new"]').text()).toContain('新建作品');

    await wrapper.get('[data-testid="toggle-project-list"]').trigger('click');
    await flushPromises();
    expect(list).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it('打开画布项目时使用项目自身 workspace', async () => {
    vi.spyOn(projectSpaceApi, 'list').mockResolvedValue({
      projects: [projectRecord('S-mix', '混剪作品', 'mix')], count: 1,
    });
    const session = useAgentSessionStore();
    const openProject = vi.spyOn(session, 'openProject').mockResolvedValue(true);
    const wrapper = mount(Sidebar);

    await wrapper.get('[data-testid="toggle-project-list"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="sidebar-project-S-mix"]').trigger('click');
    await flushPromises();

    expect(openProject).toHaveBeenCalledWith('S-mix', 'mix');
    expect(useCreationHandoffStore().creationMode).toBe('canvas');
    expect(useCreationHandoffStore().conversationOpen).toBe(false);
    expect(useAppStore().currentView).toBe('creation-home');
    wrapper.unmount();
  });

  it('切换失败显示可见原因并保留当前会话与模式', async () => {
    vi.spyOn(projectSpaceApi, 'list').mockResolvedValue({
      projects: [projectRecord('S-other', '另一个对话')], count: 1,
    });
    const app = useAppStore();
    app.currentView = 'creation-home';
    const session = useAgentSessionStore();
    session.sessionId = 'S-busy';
    session.snapshot = {
      session: { session_id: 'S-busy', workspace: 'agent', state: 'idle', material_root: '',
        output_dir: '', plan_revision: 1, asset_manifest_revision: 0, last_run_id: '' },
      manifest: { revision: 0, assets: [], errors: [] }, plan: null,
      pending_confirmations: [{ confirmation_id: 'C-busy' }], active_run_id: '', tools: [], events_seq: 0,
    } as any;
    const handoff = useCreationHandoffStore();
    handoff.creationMode = 'canvas';
    handoff.conversationOpen = false;
    const openProject = vi.spyOn(session, 'openProject');
    const wrapper = mount(Sidebar);

    await wrapper.get('[data-testid="toggle-sidebar-rail"]').trigger('click');
    await wrapper.get('[data-testid="toggle-session-list"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="sidebar-session-S-other"]').trigger('click');
    await flushPromises();

    expect(openProject).toHaveBeenCalled();
    expect(wrapper.get('[data-testid="sidebar-action-error"]').text()).toContain('待完成');
    expect(session.sessionId).toBe('S-busy');
    expect(handoff.creationMode).toBe('canvas');
    expect(handoff.conversationOpen).toBe(false);
    expect(app.currentView).toBe('creation-home');
    wrapper.unmount();
  });

  it('首次进入对话接收需求文本，由用户点击发送后提交', async () => {
    useAppStore().currentView = 'agent-chat';
    const post = vi.spyOn(agentSessionApi, 'postMessage');
    const tool = vi.spyOn(agentSessionApi, 'callTool');
    const handoff = useCreationHandoffStore();
    handoff.stagePrompt('剪一条20秒图书视频');
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect((wrapper.get('[data-testid="agent-message-input"]').element as HTMLTextAreaElement).value)
      .toBe('剪一条20秒图书视频');
    expect(handoff.pendingPrompt).toBe('');
    expect(post).not.toHaveBeenCalled();
    expect(tool).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('缓存对话保留原草稿，用户追加工作台需求后只接收一次', async () => {
    const app = useAppStore();
    app.currentView = 'agent-chat';
    const handoff = useCreationHandoffStore();
    const post = vi.spyOn(agentSessionApi, 'postMessage');
    const tool = vi.spyOn(agentSessionApi, 'callTool');
    const host = defineComponent({
      components: { AgentChatView, KeepAlive },
      setup: () => ({ app }),
      template: '<KeepAlive><AgentChatView v-if="app.currentView === \'agent-chat\'" /></KeepAlive>',
    });
    const wrapper = mount(host);
    await flushPromises();
    await wrapper.get('[data-testid="agent-message-input"]').setValue('保留我的开头');
    app.currentView = 'creation-home';
    await nextTick();
    handoff.stagePrompt('加入书本翻页特写');
    await nextTick();
    app.currentView = 'agent-chat';
    await flushPromises();
    const input = () => (wrapper.get('[data-testid="agent-message-input"]').element as HTMLTextAreaElement).value;
    expect(input()).toBe('保留我的开头');
    expect(handoff.pendingPrompt).toBe('加入书本翻页特写');
    await wrapper.get('[data-testid="append-creation-prompt"]').trigger('click');
    expect(input()).toBe('保留我的开头\n\n加入书本翻页特写');
    expect(handoff.pendingPrompt).toBe('');
    app.currentView = 'creation-home';
    await nextTick();
    app.currentView = 'agent-chat';
    await nextTick();
    expect(input()).toBe('保留我的开头\n\n加入书本翻页特写');
    expect(post).not.toHaveBeenCalled();
    expect(tool).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
