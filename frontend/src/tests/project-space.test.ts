// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia, type Pinia } from 'pinia';
import ProjectSpaceView from '../views/ProjectSpaceView.vue';
import { agentSessionApi, type AgentSessionSnapshot, type ProjectSpaceRecord } from '../services/agent-session-api';
import { projectSpaceApi } from '../services/project-space-api';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useAppStore } from '../stores/app-state';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';
import { useProjectSpaceStore } from '../stores/project-space-store';

const SID = 'sess_12345678901234';
const OTHER_SID = 'sess_aaaaaaaaaaaaaa';
const originalOpenProject = agentSessionApi.openProject;
const wrappers: VueWrapper[] = [];

function snapshot(sessionId: string, overrides: Partial<AgentSessionSnapshot> = {}): AgentSessionSnapshot {
  return {
    session: {
      session_id: sessionId,
      workspace: 'agent',
      state: 'idle',
      material_root: '',
      output_dir: '',
      plan_revision: 2,
      asset_manifest_revision: 1,
      last_run_id: '',
    },
    manifest: {
      revision: 1,
      assets: [{ asset_id: 'asset_1', name: '读书.mp4', path: 'D:/media/读书.mp4' }],
      errors: [],
    },
    plan: null,
    pending_confirmations: [],
    active_run_id: '',
    tools: [],
    events_seq: 1,
    ...overrides,
  };
}

function record(sessionId: string, overrides: Partial<ProjectSpaceRecord> = {}): ProjectSpaceRecord {
  const base = {
    session_id: sessionId,
    workspace: 'agent',
    state: 'idle',
    created_at: '2026-11-13T08:00:00+08:00',
    updated_at: '2026-11-13T09:00:00+08:00',
    plan_revision: 2,
    title: `作品 ${sessionId}`,
    archived: 0,
    index_revision: 1,
    busy: false,
    summary: {
      kind: '批量混剪',
      asset_count: 1,
      task_count: 0,
      asset_names: ['读书.mp4'],
      story_title: '读书故事',
      speech_title: '读书口播',
      task_types: [],
      excerpt: '制作图书视频',
      plan_revision: 2,
      workspace: 'agent',
      state: 'idle',
    },
    tasks: [],
    snapshot: snapshot(sessionId),
  };
  return {
    ...base,
    ...overrides,
    summary: { ...base.summary, ...overrides.summary },
  };
}

let pinia: Pinia;
let activeProjects: ProjectSpaceRecord[];
let archivedProjects: ProjectSpaceRecord[];
let selection: { session_id: string; revision: number };
let pendingTarget: string;
let failedRead: string;

function render(): VueWrapper {
  const wrapper = mount(ProjectSpaceView, { global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  localStorage.clear();
  pinia = createPinia();
  setActivePinia(pinia);
  activeProjects = [record(SID)];
  archivedProjects = [];
  selection = { session_id: '', revision: 3 };
  pendingTarget = '';
  failedRead = '';

  vi.spyOn(projectSpaceApi, 'list').mockImplementation(async (query = '', archived = false) => {
    const source = archived ? archivedProjects : activeProjects;
    const needle = query.trim().toLocaleLowerCase();
    const projects = needle
      ? source.filter((item) => [
          item.title,
          item.summary.excerpt,
          item.summary.story_title,
          item.summary.speech_title,
          ...item.summary.asset_names,
          ...item.summary.task_types,
        ].join(' ').toLocaleLowerCase().includes(needle))
      : source;
    return { projects, count: projects.length };
  });
  vi.spyOn(projectSpaceApi, 'detail').mockImplementation(async (sessionId) => {
    const item = [...activeProjects, ...archivedProjects].find((candidate) => candidate.session_id === sessionId);
    if (!item) throw new Error('作品不存在');
    return item;
  });
  vi.spyOn(projectSpaceApi, 'rename').mockImplementation(async (sessionId, title, revision) => {
    const item = activeProjects.find((candidate) => candidate.session_id === sessionId);
    if (!item) throw new Error('作品不存在');
    if (item.index_revision !== revision) throw new Error('作品已在其他窗口更新，请刷新后重试');
    const renamed = record(sessionId, { ...item, title, index_revision: revision + 1 });
    activeProjects = activeProjects.map((candidate) => candidate.session_id === sessionId ? renamed : candidate);
    return renamed;
  });
  vi.spyOn(projectSpaceApi, 'archive').mockImplementation(async (sessionId, archived, revision) => {
    const item = [...activeProjects, ...archivedProjects].find((candidate) => candidate.session_id === sessionId);
    if (!item) throw new Error('作品不存在');
    if (item.index_revision !== revision) throw new Error('作品已在其他窗口更新，请刷新后重试');
    const changed = record(sessionId, {
      ...item,
      archived: Number(archived),
      index_revision: revision + 1,
    });
    activeProjects = activeProjects.filter((candidate) => candidate.session_id !== sessionId);
    archivedProjects = archivedProjects.filter((candidate) => candidate.session_id !== sessionId);
    (archived ? archivedProjects : activeProjects).push(changed);
    if (archived && selection.session_id === sessionId) {
      selection = { session_id: '', revision: selection.revision + 1 };
    }
    return changed;
  });
  vi.spyOn(agentSessionApi, 'getSelection').mockImplementation(async () => selection);
  vi.spyOn(projectSpaceApi, 'move').mockImplementation(async (sessionId, workspace, revision, requestId) => {
    const item = activeProjects.find((candidate) => candidate.session_id === sessionId);
    if (!item) throw new Error('作品不存在');
    if (item.index_revision !== revision) throw new Error('作品已在其他窗口更新，请刷新后重试');
    const moved = record(sessionId, { ...item, workspace, index_revision: revision + 1 });
    activeProjects = activeProjects.map((candidate) => candidate.session_id === sessionId ? moved : candidate);
    if (selection.session_id === sessionId) selection = { session_id: '', revision: selection.revision + 1 };
    expect(requestId).toMatch(/^[0-9a-f-]{36}$/i);
    return moved;
  });
  vi.spyOn(projectSpaceApi, 'remove').mockImplementation(async (sessionId, revision, requestId) => {
    const item = activeProjects.find((candidate) => candidate.session_id === sessionId);
    if (!item) throw new Error('作品不存在');
    if (item.index_revision !== revision) throw new Error('作品已在其他窗口更新，请刷新后重试');
    activeProjects = activeProjects.filter((candidate) => candidate.session_id !== sessionId);
    expect(requestId).toMatch(/^[0-9a-f-]{36}$/i);
    return { session_id: sessionId, deleted: true };
  });
  vi.spyOn(agentSessionApi, 'openProject').mockImplementation(async (sessionId, expectedRevision, currentSessionId = '') => {
    if (expectedRevision !== selection.revision) throw new Error('会话选择已被其他窗口修改，请重新读取后确认');
    if (currentSessionId && selection.session_id && currentSessionId !== selection.session_id) {
      throw new Error('当前会话已变化，请重新读取后确认');
    }
    if (selection.session_id === sessionId) return selection;
    selection = { session_id: sessionId, revision: selection.revision + 1 };
    return selection;
  });
  vi.spyOn(agentSessionApi, 'createSession').mockRejectedValue(new Error('续做不应创建会话'));
  vi.spyOn(agentSessionApi, 'setSelection').mockRejectedValue(new Error('续做应使用作品打开接口'));
  vi.spyOn(agentSessionApi, 'clearSelection').mockResolvedValue({ session_id: '', revision: 99 });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({
    messages: [{ message_id: 'msg_1', role: 'assistant', text: '继续制作', run_id: '', ts: '' }],
  });
  vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async (sessionId) => {
    if (failedRead === sessionId) throw new Error('作品快照读取失败');
    return snapshot(sessionId, sessionId === pendingTarget ? {
      pending_confirmations: [{
        confirmation_id: 'confirm_1',
        action: 'render',
        args: {},
        digest: 'digest_1',
        state: 'pending',
      }],
    } : {});
  });
  vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
});

afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount());
  delete (window as Window & { __JIURI_BOOTSTRAP__?: unknown }).__JIURI_BOOTSTRAP__;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('作品空间', () => {
  it('展示作品摘要，搜索按标题和素材查询', async () => {
    const wrapper = render();
    await flushPromises();

    expect(wrapper.get('[data-testid="project-list"]').text()).toContain('读书.mp4');
    await wrapper.get('[data-testid="project-search"]').setValue('读书');
    await flushPromises();

    const searchCalls = vi.mocked(projectSpaceApi.list).mock.calls.filter(([query]) => query === '读书');
    expect(searchCalls).toEqual([['读书']]);
    expect(wrapper.get('[data-testid="project-list"]').text()).toContain(SID);
  });

  it('打开详情并用作品版本保存标题', async () => {
    const wrapper = render();
    await flushPromises();

    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();
    expect(projectSpaceApi.detail).toHaveBeenCalledWith(SID);
    expect(wrapper.find('[data-testid="project-detail"]').exists()).toBe(true);

    await wrapper.get('[data-testid="project-title"]').setValue('新标题');
    await wrapper.get('.title-form').trigger('submit');
    await flushPromises();

    expect(projectSpaceApi.rename).toHaveBeenCalledWith(SID, '新标题', 1);
    expect(useProjectSpaceStore().selected?.title).toBe('新标题');
    expect(useProjectSpaceStore().selected?.index_revision).toBe(2);
  });

  it('归档和恢复都使用当前作品版本', async () => {
    const wrapper = render();
    await flushPromises();

    await wrapper.get(`[data-testid="project-archive-${SID}"]`).trigger('click');
    await flushPromises();
    expect(projectSpaceApi.archive).toHaveBeenCalledWith(SID, true, 1);
    expect(activeProjects).toHaveLength(0);
    expect(archivedProjects).toHaveLength(1);

    await wrapper.get('[data-testid="project-back"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="project-show-archived"]').trigger('click');
    await flushPromises();
    await wrapper.get(`[data-testid="project-restore-${SID}"]`).trigger('click');
    await flushPromises();
    expect(projectSpaceApi.archive).toHaveBeenLastCalledWith(SID, false, 2);
    expect(activeProjects).toHaveLength(1);
    expect(archivedProjects).toHaveLength(0);
  });

  it('归档当前会话后解除本地作品视图', async () => {
    const agent = useAgentSessionStore();
    agent.sessionId = SID;
    agent.snapshot = snapshot(SID);
    const wrapper = render();
    await flushPromises();

    await wrapper.get(`[data-testid="project-archive-${SID}"]`).trigger('click');
    await flushPromises();

    expect(projectSpaceApi.archive).toHaveBeenCalledWith(SID, true, 1);
    expect(agent.sessionId).toBe('');
    expect(agent.snapshot).toBeNull();
  });

  it('当前项目标记繁忙时阻止切换并保留原会话', async () => {
    const agent = useAgentSessionStore();
    const oldSnapshot = snapshot(OTHER_SID, { project_busy: true });
    agent.sessionId = OTHER_SID;
    agent.snapshot = oldSnapshot;

    await expect(agent.openProject(SID, 'agent')).rejects.toThrow('待完成操作');
    expect(agentSessionApi.openProject).not.toHaveBeenCalled();
    expect(agent.sessionId).toBe(OTHER_SID);
    expect(agent.snapshot).toStrictEqual(oldSnapshot);
  });

  it('续做通过作品打开接口切换，目标有待确认也可打开且不创建会话', async () => {
    pendingTarget = SID;
    activeProjects = [record(SID, {
      busy: true,
      summary: { ...record(SID).summary, state: 'running' },
    })];
    const wrapper = render();
    await flushPromises();

    await wrapper.get(`[data-testid="project-continue-${SID}"]`).trigger('click');
    await flushPromises();

    expect(agentSessionApi.openProject).toHaveBeenCalledWith(SID, 3, '');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(useAgentSessionStore().sessionId).toBe(SID);
    expect(useAgentSessionStore().pendingConfirmations).toHaveLength(1);
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    expect(useAppStore().currentView).toBe('creation-home');
  });

  it('旧会话打开传旧sid，同一会话重复打开传当前sid', async () => {
    selection = { session_id: OTHER_SID, revision: 3 };
    const agent = useAgentSessionStore();
    agent.sessionId = OTHER_SID;
    agent.snapshot = snapshot(OTHER_SID);

    await expect(agent.openProject(SID, 'agent')).resolves.toBe(true);
    await expect(agent.openProject(SID, 'agent')).resolves.toBe(true);

    expect(agentSessionApi.openProject).toHaveBeenNthCalledWith(1, SID, 3, OTHER_SID);
    expect(agentSessionApi.openProject).toHaveBeenNthCalledWith(2, SID, 4, SID);
    expect(agent.sessionId).toBe(SID);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
  });

  it('跨workspace字幕unknown按当前busy拦截且不写任何选择', async () => {
    selection = { session_id: OTHER_SID, revision: 3 };
    const agent = useAgentSessionStore();
    const oldSnapshot = snapshot(OTHER_SID, {
      subtitle_transcription_pending: {
        state: 'unknown',
        client_request_id: 'subtitle_request_1',
        asset_id: 'asset_1',
      },
    });
    agent.sessionId = OTHER_SID;
    agent.snapshot = oldSnapshot;

    await expect(agent.openProject(SID, 'mix')).rejects.toThrow('待完成操作');

    expect(agentSessionApi.openProject).not.toHaveBeenCalled();
    expect(agentSessionApi.setSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.clearSelection).not.toHaveBeenCalled();
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(agent.sessionId).toBe(OTHER_SID);
    expect(agent.snapshot).toStrictEqual(oldSnapshot);
    expect(selection).toStrictEqual({ session_id: OTHER_SID, revision: 3 });
  });

  it('作品读取失败时保留旧会话且不改服务端选择', async () => {
    const agent = useAgentSessionStore();
    const oldSnapshot = snapshot(OTHER_SID);
    agent.sessionId = OTHER_SID;
    agent.snapshot = oldSnapshot;
    failedRead = SID;

    await expect(agent.openProject(SID, 'agent')).rejects.toThrow('作品快照读取失败');

    expect(agent.sessionId).toBe(OTHER_SID);
    expect(agent.snapshot).toStrictEqual(oldSnapshot);
    expect(agent.error).toContain('作品快照读取失败');
    expect(agentSessionApi.openProject).not.toHaveBeenCalled();
  });

  it('作品打开请求使用现有 PUT 接口和选择版本', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ session_id: SID, revision: 5 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }));
    vi.stubGlobal('fetch', fetchMock);
    (window as Window & { __JIURI_BOOTSTRAP__?: unknown }).__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://api.test',
      sessionToken: 'token',
      appVersion: '',
      desktop: false,
      frontendMode: 'dev',
    };

    await expect(originalOpenProject(SID, 4)).resolves.toEqual({ session_id: SID, revision: 5 });
    expect(fetchMock).toHaveBeenCalledWith(
      `http://api.test/api/v1/projects/${SID}/open`,
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({ expected_revision: 4 }),
      }),
    );
  });

  it('播放成片通过作品任务接口读取媒体地址', async () => {
    activeProjects = [record(SID, {
      summary: { ...record(SID).summary, task_count: 1 },
      tasks: [{
        task_id: 'task_1',
        kind: 'render',
        system: 'v2',
        state: 'succeeded',
        files: [{ index: 0, name: '成片.mp4', exists: true }],
      }],
    })];
    vi.spyOn(projectSpaceApi, 'task').mockResolvedValue({
      task_id: 'task_1',
      outputs: [],
      result: { output_media_urls: ['/media/out.mp4'] },
    } as any);
    (window as Window & { __JIURI_BOOTSTRAP__?: unknown }).__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://api.test',
      sessionToken: '',
      appVersion: '',
      desktop: false,
      frontendMode: 'dev',
    };
    const wrapper = render();
    await flushPromises();

    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="project-output-task_1-0"]').trigger('click');
    await flushPromises();

    expect(projectSpaceApi.task).toHaveBeenCalledWith(SID, 'task_1');
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);
    expect(wrapper.get('video').attributes('src')).toBe('http://api.test/media/out.mp4');
  });

  it('移动作品使用当前索引版本并清除选择', async () => {
    selection = { session_id: SID, revision: 3 };
    const wrapper = render();
    await flushPromises();
    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();

    await wrapper.get('[data-testid="project-move-target"]').setValue('mix');
    await wrapper.get('[data-testid="project-detail-move"]').trigger('click');
    await flushPromises();

    expect(projectSpaceApi.move).toHaveBeenCalledWith(SID, 'mix', 1, expect.any(String));
    expect(useProjectSpaceStore().selected?.workspace).toBe('mix');
    expect(selection.session_id).toBe('');
  });

  it('永久删除需要二次确认，忙碌作品禁用', async () => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();

    const button = wrapper.get('[data-testid="project-detail-delete"]');
    await button.trigger('click');
    await flushPromises();
    expect(projectSpaceApi.remove).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="project-delete-warning"]').text()).toContain('素材与成片文件保留');

    await wrapper.get('[data-testid="project-detail-delete"]').trigger('click');
    await flushPromises();
    expect(projectSpaceApi.remove).toHaveBeenCalledWith(SID, 1, expect.any(String));
    expect(useProjectSpaceStore().selected).toBeNull();
    expect(wrapper.find(`[data-testid="project-detail-${SID}"]`).exists()).toBe(false);

    activeProjects = [record(OTHER_SID, { busy: true })];
    await useProjectSpaceStore().load();
    await flushPromises();
    await wrapper.get(`[data-testid="project-detail-${OTHER_SID}"]`).trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="project-detail-delete"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="project-detail-move"]').attributes('disabled')).toBeDefined();
  });
});
