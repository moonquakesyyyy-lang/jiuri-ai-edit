// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import ProjectKnowledgePanel from '../components/agent/ProjectKnowledgePanel.vue';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { ApiError } from '../services/api-client';
import type {
  ProjectKnowledgeDocument, ProjectKnowledgeSnapshot, ProjectKnowledgeSource,
} from '../services/project-knowledge-api';

const api = vi.hoisted(() => ({
  getKnowledge: vi.fn(),
  getSource: vi.fn(),
  readSource: vi.fn(),
  saveKnowledge: vi.fn(),
}));

vi.mock('../services/project-knowledge-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/project-knowledge-api')>();
  return { ...actual, projectKnowledgeApi: api };
});

const wrappers: VueWrapper[] = [];

function source(overrides: Partial<ProjectKnowledgeSource> = {}): ProjectKnowledgeSource {
  return {
    source_id: 'src_1',
    url: 'https://example.com/article',
    final_url: 'https://example.com/article',
    title: '公开资料',
    content_sha256: 'a'.repeat(64),
    retrieved_at: '2026-11-15T01:02:03Z',
    revision: 2,
    ...overrides,
  };
}

function document(overrides: Partial<ProjectKnowledgeDocument> = {}): ProjectKnowledgeDocument {
  return {
    session_id: 'S1',
    knowledge_id: 'K1',
    revision: 1,
    content: { entries: [], notes: '' },
    ...overrides,
  };
}

function snapshot(overrides: Partial<ProjectKnowledgeSnapshot> = {}): ProjectKnowledgeSnapshot {
  return { document: document(), sources: [source()], ...overrides };
}

function appSnapshot(overrides: Record<string, unknown> = {}) {
  return {
    session: {
      session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 0, asset_manifest_revision: 0, last_run_id: '',
    },
    manifest: { revision: 0, assets: [], errors: [] },
    plan: null,
    pending_confirmations: [],
    tools: [],
    active_run_id: '',
    events_seq: 0,
    project_busy: false,
    ...overrides,
  } as any;
}

function render() {
  const wrapper = mount(ProjectKnowledgePanel);
  wrappers.push(wrapper);
  return wrapper;
}

async function renderLoaded(value: ProjectKnowledgeSnapshot = snapshot()) {
  api.getKnowledge.mockResolvedValue(value);
  const wrapper = render();
  await flushPromises();
  return wrapper;
}

async function addDraftEntry(wrapper: VueWrapper, quote = '引用的连续原文', claim = '项目事实 A') {
  await wrapper.get('[data-testid="knowledge-view-source"]').trigger('click');
  await flushPromises();
  await wrapper.get('[data-testid="knowledge-quote"]').setValue(quote);
  await wrapper.get('[data-testid="knowledge-claim"]').setValue(claim);
  await wrapper.get('[data-testid="knowledge-add-entry"]').trigger('click');
}

beforeEach(() => {
  setActivePinia(createPinia());
  const store = useAgentSessionStore();
  store.sessionId = 'S1';
  store.snapshot = appSnapshot();
  api.getKnowledge.mockResolvedValue(snapshot());
  api.getSource.mockResolvedValue({ ...source(), text: '引用的连续原文，后面还有正文。' });
  api.readSource.mockResolvedValue({ ...source(), text: '读取到的来源正文' });
  api.saveKnowledge.mockImplementation(async (_sid: string, body: {
    content: ProjectKnowledgeDocument['content']; base_revision: number;
  }) => document({ revision: body.base_revision + 1, content: body.content }));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.clearAllMocks();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('项目知识与来源', () => {
  it('加载来源、抓取时间、来源版本；链接仅 http(s)，来源更新提示旧引用保留', async () => {
    const wrapper = await renderLoaded(snapshot({
      document: document({ revision: 3, content: {
        entries: [{ id: 'e1', claim: '已确认事实', source_id: 'src_1', quote: '旧引用原文' }],
        notes: '',
      } }),
      sources: [source({ source_changed: true }),
        source({ source_id: 'src_bad', url: 'javascript:alert(1)', final_url: '', title: '不安全来源' })],
    }));
    const text = wrapper.text();
    expect(text).toContain('公开资料');
    expect(text).toContain('来源 v2');
    expect(text).toContain('2026-11-15');
    expect(text).toContain('来源已更新');
    expect(text).toContain('旧引用仍保留');
    expect(wrapper.get('[data-testid="knowledge-source-src_1"] a').attributes('href'))
      .toBe('https://example.com/article');
    expect(wrapper.find('[data-testid="knowledge-source-src_bad"] a').exists()).toBe(false);
    expect(wrapper.find('a[href^="javascript:"]').exists()).toBe(false);
  });

  it('读取公开 URL，拦截非 http(s) 且不请求服务端', async () => {
    const wrapper = await renderLoaded();
    await wrapper.get('[data-testid="knowledge-url"]').setValue('ftp://example.com/file');
    await wrapper.get('[data-testid="knowledge-read"]').trigger('click');
    expect(api.readSource).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="knowledge-error"]').text()).toContain('公开 http(s)');

    api.readSource.mockResolvedValue({
      ...source({ source_id: 'src_2', title: '新读取来源', revision: 1 }),
      text: '新来源正文',
    });
    api.getKnowledge.mockResolvedValue(snapshot({
      sources: [source({ source_id: 'src_2', title: '新读取来源', revision: 1 })],
    }));
    await wrapper.get('[data-testid="knowledge-url"]').setValue('https://example.com/new');
    await wrapper.get('[data-testid="knowledge-read"]').trigger('click');
    await flushPromises();
    expect(api.readSource).toHaveBeenCalledWith('S1', { url: 'https://example.com/new' });
    expect(wrapper.text()).toContain('新读取来源');
    expect(wrapper.get('[data-testid="knowledge-source-text"]').text()).toContain('新来源正文');
  });

  it('原文只作为纯文本展示，不渲染 HTML', async () => {
    api.getSource.mockResolvedValue({
      ...source(),
      text: '<img src=x onerror=alert(1)> 正文 <script>alert(2)</script>',
    });
    const wrapper = await renderLoaded();
    await wrapper.get('[data-testid="knowledge-view-source"]').trigger('click');
    await flushPromises();
    const text = wrapper.get('[data-testid="knowledge-source-text"]');
    expect(text.text()).toContain('<img src=x onerror=alert(1)>');
    expect(wrapper.find('img').exists()).toBe(false);
    expect(wrapper.find('script').exists()).toBe(false);
  });

  it('引用原文和项目事实先入草稿，明确保存时提交完整内容与基线版本', async () => {
    const wrapper = await renderLoaded();
    await addDraftEntry(wrapper);
    expect(wrapper.get('[data-testid="knowledge-entries"]').text()).toContain('项目事实 A');
    await wrapper.get('[data-testid="knowledge-notes"]').setValue('项目备注');
    await wrapper.get('[data-testid="knowledge-save"]').trigger('click');
    await flushPromises();
    expect(api.saveKnowledge).toHaveBeenCalledTimes(1);
    const [, body] = api.saveKnowledge.mock.calls[0];
    expect(body.base_revision).toBe(1);
    expect(body.content.notes).toBe('项目备注');
    expect(body.content.entries).toHaveLength(1);
    expect(body.content.entries[0]).toMatchObject({
      claim: '项目事实 A', source_id: 'src_1', quote: '引用的连续原文',
    });
    expect(body.client_request_id).toBeTruthy();
    expect(wrapper.get('[data-testid="knowledge-revision"]').text()).toContain('v2');
  });

  it('CAS 冲突保留草稿，重试沿用同一 client_request_id', async () => {
    api.saveKnowledge
      .mockRejectedValueOnce(new ApiError('知识版本冲突', 409, 'E_KNOWLEDGE_REVISION_CONFLICT'))
      .mockImplementationOnce(async (_sid: string, body: {
        content: ProjectKnowledgeDocument['content']; base_revision: number;
      }) => document({ revision: body.base_revision + 1, content: body.content }));
    const wrapper = await renderLoaded();
    await addDraftEntry(wrapper);
    await wrapper.get('[data-testid="knowledge-notes"]').setValue('冲突时保留');
    await wrapper.get('[data-testid="knowledge-save"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="knowledge-conflict"]').text()).toContain('草稿已保留');
    expect(wrapper.find('[data-testid="knowledge-draft-copy"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="knowledge-entries"]').text()).toContain('项目事实 A');
    expect((wrapper.get('[data-testid="knowledge-notes"]').element as HTMLTextAreaElement).value)
      .toBe('冲突时保留');

    await wrapper.get('[data-testid="knowledge-save"]').trigger('click');
    await flushPromises();
    const ids = api.saveKnowledge.mock.calls.map(call => call[1].client_request_id);
    expect(ids).toHaveLength(2);
    expect(ids[0]).toBe(ids[1]);
    expect(api.saveKnowledge.mock.calls[1][1].content.entries).toHaveLength(1);
    expect(wrapper.find('[data-testid="knowledge-draft-copy"]').exists()).toBe(false);
  });

  it('引文不匹配显示保存错误并保留草稿', async () => {
    api.saveKnowledge.mockRejectedValueOnce(new ApiError('引文须为来源正文的连续原文', 422, 'E_KNOWLEDGE_QUOTE'));
    const wrapper = await renderLoaded();
    await addDraftEntry(wrapper);
    await wrapper.get('[data-testid="knowledge-save"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="knowledge-conflict"]').exists()).toBe(false);
    expect(wrapper.text()).toContain('引文须为来源正文的连续原文');
    expect(wrapper.get('[data-testid="knowledge-entries"]').text()).toContain('项目事实 A');
  });

  it('409 永久冲突可载入最新并恢复冲突草稿副本', async () => {
    api.saveKnowledge.mockRejectedValueOnce(new ApiError('知识版本冲突', 409, 'E_KNOWLEDGE_REVISION_CONFLICT'));
    const wrapper = await renderLoaded();
    await addDraftEntry(wrapper);
    await wrapper.get('[data-testid="knowledge-notes"]').setValue('冲突时保留');
    await wrapper.get('[data-testid="knowledge-save"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="knowledge-draft-copy"]').exists()).toBe(true);

    api.getKnowledge.mockResolvedValueOnce(snapshot({
      document: document({ revision: 5, content: { entries: [], notes: '最新服务端备注' } }),
      sources: [],
    }));
    await wrapper.get('[data-testid="knowledge-load-latest"]').trigger('click');
    await flushPromises();
    expect((wrapper.get('[data-testid="knowledge-notes"]').element as HTMLTextAreaElement).value)
      .toBe('最新服务端备注');
    expect(wrapper.get('[data-testid="knowledge-revision"]').text()).toContain('v5');

    await wrapper.get('[data-testid="knowledge-restore-copy"]').trigger('click');
    await nextTick();
    expect((wrapper.get('[data-testid="knowledge-notes"]').element as HTMLTextAreaElement).value)
      .toBe('冲突时保留');
    expect(wrapper.get('[data-testid="knowledge-entries"]').text()).toContain('项目事实 A');
  });

  it('project_busy 阻止保存，归档作品禁用读取本地来源', async () => {
    const store = useAgentSessionStore();
    store.snapshot = appSnapshot({ project_busy: true });
    const wrapper = await renderLoaded();
    expect(wrapper.get('[data-testid="knowledge-save"]').attributes('disabled')).toBeDefined();

    store.snapshot = appSnapshot({ tool_policy: { stage: 'archived', tools: [], groups: [], unavailable: [] } });
    await nextTick();
    expect(wrapper.get('[data-testid="knowledge-read"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="knowledge-save"]').attributes('disabled')).toBeDefined();
  });

  it('切 session 丢弃迟到响应，草稿按会话隔离', async () => {
    let resolveS1!: (value: ProjectKnowledgeSnapshot) => void;
    api.getKnowledge.mockImplementationOnce(() => new Promise(resolve => { resolveS1 = resolve; }));
    api.getKnowledge.mockResolvedValueOnce(snapshot({
      document: document({ session_id: 'S2', content: { entries: [], notes: 'S2 服务端备注' } }),
      sources: [source({ source_id: 'src_s2', title: 'S2 来源' })],
    }));
    const store = useAgentSessionStore();
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="knowledge-notes"]').setValue('S1 草稿备注');
    const storageKeys: string[] = [];
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (key) storageKeys.push(key);
    }
    expect(storageKeys.filter(key => key.includes('knowledge'))).toEqual([]);
    store.sessionId = 'S2';
    store.snapshot = { ...appSnapshot(), session: { ...appSnapshot().session, session_id: 'S2' } };
    await nextTick();
    await flushPromises();
    expect((wrapper.get('[data-testid="knowledge-notes"]').element as HTMLTextAreaElement).value)
      .toBe('S2 服务端备注');

    resolveS1(snapshot({
      document: document({ content: { entries: [], notes: '迟到的 S1 数据' } }),
      sources: [source({ source_id: 'src_stale', title: '迟到来源' })],
    }));
    await flushPromises();
    expect(wrapper.text()).not.toContain('迟到的 S1 数据');
    expect(wrapper.text()).not.toContain('迟到来源');
    expect((wrapper.get('[data-testid="knowledge-notes"]').element as HTMLTextAreaElement).value)
      .toBe('S2 服务端备注');

    api.getKnowledge.mockResolvedValue(snapshot());
    store.sessionId = 'S1';
    store.snapshot = appSnapshot();
    await nextTick();
    await flushPromises();
    expect((wrapper.get('[data-testid="knowledge-notes"]').element as HTMLTextAreaElement).value)
      .toBe('S1 草稿备注');
  });

  it('source_updated 事件只刷新知识快照，不重新请求来源正文', async () => {
    const wrapper = await renderLoaded();
    const calls = api.getKnowledge.mock.calls.length;
    api.getKnowledge.mockResolvedValueOnce(snapshot({
      sources: [source({ source_changed: true })],
    }));
    const store = useAgentSessionStore();
    store.events = [{
      session_id: 'S1', run_id: 'R1', seq: 1, timestamp: '', type: 'source_updated', payload: {},
    }];
    store.lastSeq = 1;
    await flushPromises();
    expect(api.getKnowledge).toHaveBeenCalledTimes(calls + 1);
    expect(api.getSource).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain('来源已更新');

    store.lastSeq = 2;
    await flushPromises();
    expect(api.getKnowledge).toHaveBeenCalledTimes(calls + 1);
  });

  it('A→B→A 后只按当前引用判断来源更新，public 刷新更新提示', async () => {
    const store = useAgentSessionStore();
    const oldSource = source({ source_id: 'src_old', title: '旧来源', source_changed: true });
    const freshSource = source({ source_id: 'src_new', title: '新来源', revision: 3 });
    api.getKnowledge.mockResolvedValueOnce(snapshot({
      document: document({ revision: 2, content: {
        entries: [{ id: 'e1', claim: '事实', source_id: 'src_old', quote: '旧引用' }], notes: '',
      } }),
      sources: [oldSource, freshSource],
    }));
    const wrapper = render();
    await flushPromises();
    expect(wrapper.find('[data-testid="knowledge-retained"]').exists()).toBe(true);

    api.getKnowledge.mockResolvedValueOnce(snapshot({
      document: document({ session_id: 'S2', revision: 1, content: { entries: [], notes: 'B 会话' } }),
      sources: [source({ source_id: 'src_b', title: 'B 来源' })],
    }));
    store.sessionId = 'S2';
    store.snapshot = { ...appSnapshot(), session: { ...appSnapshot().session, session_id: 'S2' } };
    await nextTick();
    await flushPromises();

    api.getKnowledge.mockResolvedValueOnce(snapshot({
      document: document({ revision: 3, content: {
        entries: [{ id: 'e1', claim: '事实', source_id: 'src_new', quote: '新引用' }], notes: '',
      } }),
      sources: [oldSource, freshSource],
    }));
    store.sessionId = 'S1';
    store.snapshot = appSnapshot();
    await nextTick();
    await flushPromises();
    expect(wrapper.find('[data-testid="knowledge-retained"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="knowledge-source-src_old"]').text()).toContain('来源已更新');

    api.getKnowledge.mockResolvedValueOnce(snapshot({
      document: document({ revision: 3, content: {
        entries: [{ id: 'e1', claim: '事实', source_id: 'src_new', quote: '新引用' }], notes: '',
      } }),
      sources: [oldSource, { ...freshSource, source_changed: true }],
    }));
    store.events = [{
      session_id: 'S1', run_id: 'R1', seq: 1, timestamp: '', type: 'source_updated', payload: {},
    }];
    store.lastSeq = 1;
    await flushPromises();
    expect(wrapper.find('[data-testid="knowledge-retained"]').exists()).toBe(true);
  });
});
