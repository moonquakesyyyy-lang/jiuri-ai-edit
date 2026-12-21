// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia, type Pinia } from 'pinia';
import ProjectSpaceView from '../views/ProjectSpaceView.vue';
import { ApiClient } from '../services/api-client';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';
import { projectSpaceApi, type ProjectSpaceDetailRecord } from '../services/project-space-api';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useAppStore } from '../stores/app-state';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';
import { useProjectSpaceStore } from '../stores/project-space-store';

const SOURCE_ID = 'sess_copy_source';
const COPY_ID = 'sess_copy_result';
const originalOpenProject = agentSessionApi.openProject;
const wrappers: VueWrapper[] = [];

function snapshot(sessionId: string): AgentSessionSnapshot {
  return {
    session: {
      session_id: sessionId, workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 1, asset_manifest_revision: 1, last_run_id: '',
    },
    manifest: { revision: 1, assets: [], errors: [] },
    plan: null, pending_confirmations: [], active_run_id: '', tools: [], events_seq: 1,
  };
}

function record(sessionId: string, overrides: Partial<ProjectSpaceDetailRecord> = {}): ProjectSpaceDetailRecord {
  return {
    session_id: sessionId,
    workspace: 'agent',
    state: 'idle',
    created_at: '2026-11-13T08:00:00+08:00',
    updated_at: '2026-11-13T08:00:00+08:00',
    plan_revision: 1,
    title: '读书视频',
    archived: 0,
    index_revision: 4,
    source_version: 'sha256:source-v1',
    busy: false,
    summary: {
      kind: '批量混剪', asset_count: 0, task_count: 0, asset_names: [], story_title: '',
      speech_title: '', task_types: [], excerpt: '', plan_revision: 1, workspace: 'agent', state: 'idle',
    },
    tasks: [],
    snapshot: snapshot(sessionId),
    ...overrides,
  };
}

let pinia: Pinia;
let source: ProjectSpaceDetailRecord;
let activeProjects: ProjectSpaceDetailRecord[];

function renderView() {
  const wrapper = mount(ProjectSpaceView, { global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  localStorage.clear();
  projectSpaceApi.clearCopyState();
  pinia = createPinia(); setActivePinia(pinia);
  source = record(SOURCE_ID);
  activeProjects = [source];
  vi.spyOn(projectSpaceApi, 'list').mockImplementation(async (_query = '', archived = false) => ({
    projects: archived ? [] : activeProjects, count: archived ? 0 : activeProjects.length,
  }));
  vi.spyOn(projectSpaceApi, 'detail').mockImplementation(async () => source);
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: '', revision: 1 });
  vi.spyOn(agentSessionApi, 'openProject').mockImplementation(originalOpenProject);
});

afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount());
  vi.restoreAllMocks();
});

describe('复制作品', () => {
  it('按接口合同发送源版本和UUID', async () => {
    const request = vi.spyOn(ApiClient.getInstance(), 'requestLegacy')
      .mockResolvedValue(record(COPY_ID));
    await projectSpaceApi.copy('源/作品', {
      baseRevision: 8,
      sourceVersion: 'sha256:source-v8',
      clientRequestId: 'request-uuid',
      title: '新标题',
    });
    expect(request).toHaveBeenCalledWith('/projects/%E6%BA%90%2F%E4%BD%9C%E5%93%81/copy', {
      method: 'POST',
      timeoutMs: 15000,
      body: JSON.stringify({
        base_revision: 8,
        source_version: 'sha256:source-v8',
        client_request_id: 'request-uuid',
        title: '新标题',
      }),
    });
  });

  it('默认标题复制，成功后切换新详情并保留编辑选择', async () => {
    const copied = record(COPY_ID, { title: '读书视频 副本', source_version: 'sha256:copy-v1' });
    activeProjects = [copied, source];
    const copyApi = vi.spyOn(projectSpaceApi, 'copy').mockResolvedValue(copied);
    const agent = useAgentSessionStore();
    const app = useAppStore();
    const handoff = useCreationHandoffStore();
    const initialView = app.currentView;
    const selection = { sessionId: agent.sessionId };
    const wrapper = renderView();
    await flushPromises();
    await wrapper.get(`[data-testid="project-detail-${SOURCE_ID}"]`).trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="project-detail-copy"]').trigger('click');
    await flushPromises();

    expect(copyApi).toHaveBeenCalledTimes(1);
    const [sourceId, input] = copyApi.mock.calls[0];
    expect(sourceId).toBe(SOURCE_ID);
    expect(input).toMatchObject({
      baseRevision: 4, sourceVersion: 'sha256:source-v1', title: '读书视频 副本',
    });
    expect(input.clientRequestId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(useProjectSpaceStore().selected?.session_id).toBe(COPY_ID);
    expect(wrapper.get('[data-testid="project-copy-notice"]').text()).toContain('已复制');
    expect(wrapper.get('[data-testid="project-detail-continue"]').attributes('disabled')).toBeUndefined();
    expect(app.currentView).toBe(initialView);
    expect({ sessionId: agent.sessionId }).toEqual(selection);
    expect(handoff.conversationOpen).toBe(false);
    expect(agentSessionApi.openProject).not.toHaveBeenCalled();
  });

  it('超时重入复用请求和UUID；失败保留原详情，允许继续创作', async () => {
    let rejectFirst!: (reason: Error) => void;
    const firstRequest = new Promise<ProjectSpaceDetailRecord>((_resolve, reject) => { rejectFirst = reject; });
    const copyApi = vi.spyOn(projectSpaceApi, 'copy')
      .mockReturnValueOnce(firstRequest)
      .mockResolvedValueOnce(record(COPY_ID));
    const store = useProjectSpaceStore();
    store.selected = source;
    const first = store.copy(source);
    const request = copyApi.mock.calls[0][1];
    expect(store.copying).toBe(true);
    const duplicate = store.copy(source);
    expect(copyApi).toHaveBeenCalledTimes(1);

    rejectFirst(new Error('请求超时'));
    await expect(first).rejects.toThrow('请求超时');
    await expect(duplicate).rejects.toThrow('请求超时');
    expect(store.selected).toStrictEqual(source);
    expect(store.error).toBe('请求超时');
    expect(store.copying).toBe(false);

    const result = await store.copy(source);
    expect(result.session_id).toBe(COPY_ID);
    expect(copyApi).toHaveBeenCalledTimes(2);
    expect(copyApi.mock.calls[1][1]).toEqual(request);
  });

  it('请求异常后源版本变化，才生成新UUID', async () => {
    vi.spyOn(projectSpaceApi, 'copy')
      .mockRejectedValueOnce(new Error('网络错误'))
      .mockResolvedValueOnce(record(COPY_ID));
    const store = useProjectSpaceStore();
    store.selected = source;
    await expect(store.copy(source)).rejects.toThrow('网络错误');
    const next = record(SOURCE_ID, { index_revision: 5, source_version: 'sha256:source-v2' });
    store.selected = next;
    await store.copy(next);
    const calls = vi.mocked(projectSpaceApi.copy).mock.calls;
    expect(calls[0][1].baseRevision).toBe(4);
    expect(calls[1][1].baseRevision).toBe(5);
    expect(calls[1][1].sourceVersion).toBe('sha256:source-v2');
    expect(calls[1][1].clientRequestId).not.toBe(calls[0][1].clientRequestId);
  });

  it('不同源作品不串用请求', async () => {
    vi.spyOn(projectSpaceApi, 'copy').mockImplementation(async (sessionId) => record(`copy_${sessionId}`));
    const store = useProjectSpaceStore();
    const first = await store.copy(source);
    const another = record('sess_another_source');
    const second = await store.copy(another);
    expect(first.session_id).not.toBe(second.session_id);
    expect(vi.mocked(projectSpaceApi.copy).mock.calls[0][1].clientRequestId)
      .not.toBe(vi.mocked(projectSpaceApi.copy).mock.calls[1][1].clientRequestId);
  });

  it('busy和archived详情不可复制', async () => {
    const copyApi = vi.spyOn(projectSpaceApi, 'copy');
    source = record(SOURCE_ID, { archived: 1, busy: true });
    const wrapper = renderView();
    await flushPromises();
    await wrapper.get(`[data-testid="project-detail-${SOURCE_ID}"]`).trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="project-detail-copy"]').attributes('disabled')).toBeDefined();

    expect(copyApi).not.toHaveBeenCalled();
  });
});
