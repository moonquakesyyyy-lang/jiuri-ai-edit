// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import StoryDraftWorkspace from '../components/agent/StoryDraftWorkspace.vue';
import type { StoryDraftContent, StoryDraftDocument } from '../types/story-draft';
import { readWorkspaceDraft, writeWorkspaceDraft, WORKSPACE_DRAFTS_KEY } from '../utils/workspace-drafts';

let store: { sessionId: string; snapshot: { session: { session_id: string }; story_draft?: StoryDraftDocument | null;
  plan?: { session_id: string; revision: number; shots?: { asset_id: string; source_start_seconds: number; source_end_seconds: number }[];
    source?: { story_binding?: { story_id: string; story_revision: number; bindings: Record<string, unknown>[] } } } | null;
  manifest?: { assets: { asset_id: string; name: string; duration?: number }[] };
  story_generations?: Record<string, unknown>[] }; callTool: ReturnType<typeof vi.fn> };
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));
const wrappers: VueWrapper[] = [];
function content(title = '阅读奇遇'): StoryDraftContent {
  return { schema_version: 1, title, synopsis: '书页中的冒险', audience: '小学生', purpose: '阅读推广', style: '温暖', script: '小明翻开一本书。',
    episodes: [{ episode_id: 'E1', order: 1, title: '翻开书页', content: '小明走进图书馆。', synopsis: '发现新世界' }],
    characters: [{ character_id: 'C1', name: '小明', appearance: '蓝色外套', role: '主角', reference_asset_ids: ['A1'] }],
    scenes: [{ scene_id: 'SC1', name: '图书馆', description: '书架与木桌', lighting: '暖光', reference_asset_ids: ['A2'] }],
    shots: [{ shot_id: 'SH1', episode_id: 'E1', order: 1, character_ids: ['C1'], scene_id: 'SC1', duration_seconds: 5,
      visual_prompt: '翻书特写', video_prompt: '镜头推近', dialogue: '开始吧', voiceover: '新的旅程', continuity: '蓝色外套保持一致', source_asset_ids: ['A1'] }] };
}
function document(revision = 1, title = '阅读奇遇', sid = 'S1'): StoryDraftDocument {
  return { story_id: `story-${sid}`, session_id: sid, revision, content: content(title), created_at: '', updated_at: '' };
}
function render() { const wrapper = mount(StoryDraftWorkspace); wrappers.push(wrapper); return wrapper; }
function result(doc: StoryDraftDocument) { return { ok: true, result: { story_draft: doc } }; }
function readyForPlan() {
  store.snapshot.story_draft = document(3);
  store.snapshot.manifest = { assets: [{ asset_id: 'A1', name: '阅读素材.mp4', duration: 20 }, { asset_id: 'A2', name: '未引用.mp4', duration: 10 }] };
}
function linkedPlan(storyRevision = 3, overrides: Record<string, unknown> = {}) {
  return { session_id: 'S1', revision: 2, shots: [{ asset_id: 'A1', source_start_seconds: 0, source_end_seconds: 5 }],
    source: { story_binding: { story_id: 'story-S1', story_revision: storyRevision,
    bindings: [{ story_shot_id: 'SH1', plan_shot_index: 0, asset_id: 'A1', start: 0, end: 5, ...overrides }] } } };
}
async function fillBinding(wrapper: VueWrapper) {
  await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
  await wrapper.get('[data-testid="story-edit-asset-SH1"]').setValue('A1');
  await wrapper.get('[data-testid="story-edit-start-SH1"]').setValue('1.5');
  await wrapper.get('[data-testid="story-edit-end-SH1"]').setValue('6.5');
}
beforeEach(() => {
  localStorage.clear();
  store = reactive({ sessionId: 'S1', snapshot: { session: { session_id: 'S1' }, story_draft: null }, callTool: vi.fn() });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected network request')));
});
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals(); vi.restoreAllMocks();
});

describe('剧本与分镜草稿工作区', () => {
  it('刷新恢复旧版本冲突稿并复用原保存请求，不提交本地编辑器元数据', async () => {
    store.snapshot.story_draft = document(2);
    const first = render();
    await first.get('[data-testid="story-title"]').setValue('刷新前改稿');
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await first.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    const original = store.callTool.mock.calls[0][1];
    expect(readWorkspaceDraft('S1', 'story').draft?.pendingRequest?.id).toBe(original.client_request_id);
    first.unmount();
    store.snapshot.story_draft = document(3, '另一窗口更新');
    const restored = render();
    expect(restored.get('[data-testid="story-title"]').element).toHaveProperty('value', '刷新前改稿');
    expect(restored.get('[data-testid="story-new-version"]').text()).toContain('v3');
    store.callTool.mockRejectedValueOnce(new Error('版本冲突'));
    await restored.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool.mock.calls[1][1]).toEqual(original);
    expect(store.callTool.mock.calls[1][1].content).not.toHaveProperty('advanced');
    expect(readWorkspaceDraft('S1', 'story').draft?.baseRevision).toBe(2);
  });

  it('服务端快照未加载时仍恢复本地稿，晚到快照保留旧版本基线', async () => {
    writeWorkspaceDraft({ scope: 'S1', document: 'story', documentId: 'story-S1', baseRevision: 2,
      baseline: JSON.stringify(content()), content: content('等待快照时的输入') });
    const wrapper = render();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '等待快照时的输入');
    store.snapshot.story_draft = document(3, '新快照'); await nextTick();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '等待快照时的输入');
    expect(readWorkspaceDraft('S1', 'story').draft?.baseRevision).toBe(2);
  });

  it('会话切换的恢复中间状态不写入其他会话，刷新后仍独立恢复', async () => {
    store.snapshot.story_draft = document(2); const first = render();
    await first.get('[data-testid="story-title"]').setValue('S1独立草稿');
    store.sessionId = 'S2'; await nextTick();
    store.snapshot = { session: { session_id: 'S2' }, story_draft: document(7, 'S2基线', 'S2') }; await nextTick();
    await first.get('[data-testid="story-title"]').setValue('S2独立草稿');
    expect(readWorkspaceDraft<any>('S1', 'story').draft).toMatchObject({ baseRevision: 2, content: { title: 'S1独立草稿' } });
    expect(readWorkspaceDraft<any>('S2', 'story').draft).toMatchObject({ baseRevision: 7, content: { title: 'S2独立草稿' } });
    first.unmount();
    const restored = render();
    expect(restored.get('[data-testid="story-title"]').element).toHaveProperty('value', 'S2独立草稿');
  });

  it('畸形本地内容或基线保留原记录并展示服务端稿', () => {
    store.snapshot.story_draft = document(2);
    writeWorkspaceDraft({ scope: 'S1', document: 'story', baseRevision: 2,
      baseline: 'broken json', content: { title: '仍需保存的损坏记录' } });
    const original = localStorage.getItem(WORKSPACE_DRAFTS_KEY);
    const wrapper = render();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '阅读奇遇');
    expect(wrapper.get('[data-testid="story-storage-notice"]').text()).toContain('格式无法读取');
    expect(localStorage.getItem(WORKSPACE_DRAFTS_KEY)).toBe(original);
  });

  it('标题梗概剧本创建空结构，提交初始版本与请求标识', async () => {
    store.callTool.mockResolvedValue(result({ ...document(), content: { ...content(), episodes: [], characters: [], scenes: [], shots: [] } }));
    const wrapper = render();
    await wrapper.get('[data-testid="story-title"]').setValue('阅读奇遇');
    await wrapper.get('[data-testid="story-synopsis"]').setValue('书页中的冒险');
    await wrapper.get('[data-testid="story-script"]').setValue('小明翻开一本书。');
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('prepare_story_draft', expect.objectContaining({ base_revision: 0,
      source_text: '小明翻开一本书。', client_request_id: expect.any(String), content: expect.objectContaining({ title: '阅读奇遇', episodes: [], characters: [], scenes: [], shots: [] }) }));
    expect(wrapper.get('[data-testid="story-status"]').text()).toBe('已保存 v1');
    expect(wrapper.find('[data-testid="story-unsaved"]').exists()).toBe(false);
  });

  it('恢复章节角色场景镜头并编辑，保存核对基础版本', async () => {
    store.snapshot.story_draft = document(3);
    store.callTool.mockImplementation(async (_name, args) => result({ ...document(4), content: args.content }));
    const wrapper = render();
    expect(wrapper.get('[data-testid="story-episode"]').text()).toContain('第 1 章');
    await wrapper.get('[data-testid="story-episode"] input').setValue('新的章节');
    await wrapper.get('[data-testid="story-tab-characters"]').trigger('click');
    expect(wrapper.get('[data-testid="story-character"] input').element).toHaveProperty('value', '小明');
    await wrapper.get('[data-testid="story-tab-scenes"]').trigger('click');
    expect(wrapper.get('[data-testid="story-scene"] input').element).toHaveProperty('value', '图书馆');
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    await wrapper.get('[data-testid="story-shot"] textarea').setValue('书页上的光影');
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('update_story_draft', expect.objectContaining({ base_revision: 3,
      content: expect.objectContaining({ episodes: [expect.objectContaining({ title: '新的章节' })], shots: [expect.objectContaining({ visual_prompt: '书页上的光影' })] }) }));
  });

  it('未修改草稿随快照恢复，编辑后新版本仅提示并保留输入', async () => {
    store.snapshot.story_draft = document(); const wrapper = render();
    store.snapshot.story_draft = document(2, '服务器版本2'); await nextTick();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '服务器版本2');
    await wrapper.get('[data-testid="story-title"]').setValue('本窗口改稿');
    store.snapshot.story_draft = document(3, '服务器版本3'); await nextTick();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '本窗口改稿');
    expect(wrapper.find('[data-testid="story-new-version"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="story-status"]').text()).toContain('本地草稿仍基于 v2');
    expect(wrapper.get('[data-testid="story-unsaved"]').text()).toContain('未保存');
    expect(wrapper.get('[data-testid="story-save"]').attributes('disabled')).toBeUndefined();
    expect(wrapper.get('[data-testid="story-validate"]').attributes('disabled')).toBeDefined();
    store.callTool.mockResolvedValueOnce(result(document(4, '本地稿')));
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('update_story_draft', expect.objectContaining({ base_revision: 2 }));
  });

  it('新服务端版本到达后切换会话并恢复，仍保留旧基线并提交版本冲突检查', async () => {
    store.snapshot.story_draft = document(2, '服务端版本2'); const wrapper = render();
    await wrapper.get('[data-testid="story-title"]').setValue('本地改稿');
    store.snapshot.story_draft = document(3, '服务端版本3'); await nextTick();
    store.sessionId = 'S2'; await nextTick();
    store.snapshot = { session: { session_id: 'S2' }, story_draft: document(1, '其他会话', 'S2') }; await nextTick();
    store.sessionId = 'S1'; store.snapshot = { session: { session_id: 'S1' }, story_draft: document(3, '服务端版本3') }; await nextTick();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '本地改稿');
    expect(wrapper.find('[data-testid="story-new-version"]').exists()).toBe(true);
    store.callTool.mockRejectedValueOnce(new Error('版本冲突：当前草稿为 v3，请重载后再保存'));
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('update_story_draft', expect.objectContaining({ base_revision: 2,
      content: expect.objectContaining({ title: '本地改稿' }) }));
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '本地改稿');
    expect(wrapper.get('[data-testid="story-error"]').text()).toContain('当前草稿为 v3');
  });

  it('版本冲突展示具体错误、保留输入，由用户重载恢复', async () => {
    store.snapshot.story_draft = document(2);
    store.callTool.mockRejectedValueOnce(new Error('版本冲突：当前草稿为 v3，请重载后再保存'));
    const wrapper = render(); await wrapper.get('[data-testid="story-title"]').setValue('保留我的输入');
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="story-error"]').text()).toContain('当前草稿为 v3');
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '保留我的输入');
    store.callTool.mockResolvedValueOnce(result(document(3, '重载后的草稿')));
    await wrapper.get('[data-testid="story-reload"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('get_story_draft', {});
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '重载后的草稿');
    expect(wrapper.find('[data-testid="story-unsaved"]').exists()).toBe(false);
  });

  it('切换会话隔离草稿并恢复本窗口未保存输入', async () => {
    store.snapshot.story_draft = document(2); const wrapper = render();
    await wrapper.get('[data-testid="story-title"]').setValue('S1未保存输入');
    store.sessionId = 'S2'; await nextTick();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '');
    store.snapshot = { session: { session_id: 'S2' }, story_draft: document(1, 'S2草稿', 'S2') }; await nextTick();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', 'S2草稿');
    await wrapper.get('[data-testid="story-title"]').setValue('S2修改');
    store.callTool.mockImplementation(async (_name, args) => result({ ...document(2, '', 'S2'), content: args.content }));
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool.mock.calls[0][1].content.title).toBe('S2修改');
    store.sessionId = 'S1'; store.snapshot = { session: { session_id: 'S1' }, story_draft: document(2) }; await nextTick();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', 'S1未保存输入');
  });

  it('旧会话保存返回时不覆盖当前会话草稿', async () => {
    store.snapshot.story_draft = document(); let finish!: (value: unknown) => void;
    store.callTool.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const wrapper = render(); await wrapper.get('[data-testid="story-title"]').setValue('旧会话提交');
    await wrapper.get('[data-testid="story-save"]').trigger('click');
    store.sessionId = 'S2'; store.snapshot = { session: { session_id: 'S2' }, story_draft: document(7, '当前会话', 'S2') }; await nextTick();
    finish(result(document(2, '旧会话结果'))); await flushPromises();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '当前会话');
    expect(wrapper.find('[data-testid="story-status"]').exists()).toBe(false);
  });

  it('完整内容修改引用并保存，格式错误保留输入并停止提交', async () => {
    store.snapshot.story_draft = document(); const wrapper = render();
    await wrapper.get('[data-testid="story-full-content"]').setValue('{ broken');
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="story-error"]').text()).toContain('内容格式无法读取');
    expect(wrapper.get('[data-testid="story-full-content"]').element).toHaveProperty('value', '{ broken');
    expect(store.callTool).not.toHaveBeenCalled();
    const updated = content(); updated.shots[0].character_ids = []; updated.shots[0].source_asset_ids = ['new-asset'];
    await wrapper.get('[data-testid="story-full-content"]').setValue(JSON.stringify(updated));
    store.callTool.mockResolvedValue(result({ ...document(2), content: updated }));
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool.mock.calls[0][1].content.shots[0].source_asset_ids).toEqual(['new-asset']);
  });

  it('完整内容缺少引用字段时提示具体项并保留', async () => {
    const wrapper = render(); const invalid = content() as any; delete invalid.characters[0].reference_asset_ids;
    await wrapper.get('[data-testid="story-full-content"]').setValue(JSON.stringify(invalid));
    await wrapper.get('[data-testid="story-apply-content"]').trigger('click');
    expect(wrapper.get('[data-testid="story-error"]').text()).toContain('角色第 1 项字段不完整');
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('检查已保存版本并显示准备缺项，编辑后需先保存', async () => {
    store.snapshot.story_draft = document(); const wrapper = render();
    store.callTool.mockResolvedValue({ ok: true, result: { valid: false, issues: [{ code: 'E_ASSET', message: '角色参考素材不存在', path: 'characters[0]' }] } });
    await wrapper.get('[data-testid="story-validate"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('validate_story_draft', { revision: 1 });
    expect(wrapper.get('[data-testid="story-validation"]').text()).toBe('角色参考素材不存在');
    await wrapper.get('[data-testid="story-script"]').setValue('');
    expect(wrapper.get('[data-testid="story-validate"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="story-preparation"]').text()).toContain('剧本文本');
  });

  it('添加各类卡片形成可编辑骨架，缺少会话时禁用保存', async () => {
    const wrapper = render();
    for (const tab of ['episodes', 'characters', 'scenes', 'shots']) {
      await wrapper.get(`[data-testid="story-tab-${tab}"]`).trigger('click');
      await wrapper.get('[data-testid="story-add-item"]').trigger('click');
    }
    expect(wrapper.findAll('[data-testid="story-shot"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="story-preparation"]').text()).toContain('分镜素材引用');
    store.sessionId = ''; await nextTick();
    expect(wrapper.get('[data-testid="story-save"]').attributes('disabled')).toBeDefined();
    await wrapper.get('header button').trigger('click'); expect(wrapper.emitted('close')).toEqual([[]]);
  });

  it('删除首项再添加使用最大顺序递增', async () => {
    const doc = document();
    doc.content.episodes.push({ ...doc.content.episodes[0], episode_id: 'E2', order: 2 });
    doc.content.shots.push({ ...doc.content.shots[0], shot_id: 'SH2', order: 2 });
    store.snapshot.story_draft = doc; const wrapper = render();
    await wrapper.get('[data-testid="story-episode"] button').trigger('click');
    await wrapper.get('[data-testid="story-add-item"]').trigger('click');
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    await wrapper.get('[data-testid="story-shot"] button').trigger('click');
    await wrapper.get('[data-testid="story-add-item"]').trigger('click');
    store.callTool.mockImplementation(async (_name, args) => result({ ...document(2), content: args.content }));
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(store.callTool.mock.calls[0][1].content.episodes.map((item: { order: number }) => item.order)).toEqual([2, 3]);
    expect(store.callTool.mock.calls[0][1].content.shots.map((item: { order: number }) => item.order)).toEqual([2, 3]);
  });

  it('出场角色和各类素材引用可直接编辑，切tab保留修改', async () => {
    store.snapshot.story_draft = document();
    store.snapshot.manifest = { assets: [{ asset_id: 'A1', name: '角色图.png' }, { asset_id: 'A2', name: '图书馆.png' }] };
    const wrapper = render();
    await wrapper.get('[data-testid="story-tab-characters"]').trigger('click');
    await wrapper.get('[data-testid="story-character-assets"]').setValue(['A2']);
    await wrapper.get('[data-testid="story-tab-scenes"]').trigger('click');
    await wrapper.get('[data-testid="story-scene-assets"]').setValue(['A1']);
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    await wrapper.get('[data-testid="story-shot-characters"] input').setValue(false);
    await wrapper.get('[data-testid="story-shot-assets"]').setValue(['A2']);
    await wrapper.get('[data-testid="story-tab-characters"]').trigger('click');
    expect((wrapper.get('[data-testid="story-character-assets"]').element as HTMLSelectElement).selectedOptions[0].value).toBe('A2');
    store.callTool.mockImplementation(async (_name, args) => result({ ...document(2), content: args.content }));
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    const saved = store.callTool.mock.calls[0][1].content;
    expect(saved.characters[0].reference_asset_ids).toEqual(['A2']);
    expect(saved.scenes[0].reference_asset_ids).toEqual(['A1']);
    expect(saved.shots[0].character_ids).toEqual([]);
    expect(saved.shots[0].source_asset_ids).toEqual(['A2']);
  });

  it('响应返回其他会话文档时提示并保留输入', async () => {
    store.snapshot.story_draft = document(); const wrapper = render();
    await wrapper.get('[data-testid="story-title"]').setValue('当前输入');
    store.callTool.mockResolvedValue(result(document(9, '其他会话内容', 'S-other')));
    await wrapper.get('[data-testid="story-save"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="story-error"]').text()).toContain('返回草稿属于其他会话');
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '当前输入');
    expect(wrapper.find('[data-testid="story-unsaved"]').exists()).toBe(true);
  });

  it('剪辑区间默认空白、候选仅取已保存引用，缺区间停止请求', async () => {
    readyForPlan(); const wrapper = render();
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '');
    expect(wrapper.get('[data-testid="story-edit-end-SH1"]').element).toHaveProperty('value', '');
    expect(wrapper.get('[data-testid="story-edit-asset-SH1"]').findAll('option').map(option => option.attributes('value'))).toEqual(['', 'A1']);
    await wrapper.get('[data-testid="story-edit-asset-SH1"]').setValue('A1');
    expect(wrapper.get('[data-testid="story-binding-SH1"]').text()).toContain('素材时长 20 秒');
    expect(wrapper.get('[data-testid="story-binding-SH1"]').text()).toContain('镜头目标 5 秒');
    await wrapper.get('[data-testid="story-prepare-plan"]').trigger('click');
    expect(wrapper.get('[data-testid="story-plan-requirements"]').text()).toContain('素材起点与终点');
    expect(store.callTool).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="story-title"]').setValue('尚未保存');
    expect(wrapper.get('[data-testid="story-prepare-plan"]').attributes('disabled')).toBeDefined();
  });

  it('显式区间提交保存版本、未继承旧方案参数，成功通知父页', async () => {
    readyForPlan(); const wrapper = render(); await fillBinding(wrapper);
    store.callTool.mockResolvedValue({ ok: true, result: { ready: true, plan: { session_id: 'S1', revision: 1 }, validation: { ok: true }, story_binding: {} } });
    await wrapper.get('[data-testid="story-prepare-plan"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('prepare_story_edit_plan', {
      base_story_revision: 3, base_plan_revision: 0, client_request_id: expect.any(String), replace_existing_plan: false,
      bindings: [{ shot_id: 'SH1', asset_id: 'A1', source_start_seconds: 1.5, source_end_seconds: 6.5 }],
    });
    expect(wrapper.emitted('plan-prepared')).toEqual([[]]);
  });

  it('已有方案必须显式勾选替换并携带当前方案版本', async () => {
    readyForPlan(); store.snapshot.plan = { session_id: 'S1', revision: 8 };
    const wrapper = render(); await fillBinding(wrapper);
    await wrapper.get('[data-testid="story-prepare-plan"]').trigger('click');
    expect(store.callTool).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="story-error"]').text()).toContain('勾选替换当前剪辑方案 v8');
    await wrapper.get('[data-testid="story-replace-plan"]').setValue(true);
    store.callTool.mockResolvedValue({ ok: true, result: { ready: true, plan: { session_id: 'S1', revision: 9 } } });
    await wrapper.get('[data-testid="story-prepare-plan"]').trigger('click'); await flushPromises();
    expect(store.callTool.mock.calls[0][1]).toMatchObject({ base_plan_revision: 8, replace_existing_plan: true });
  });

  it('服务端准备缺项或版本冲突保留区间', async () => {
    readyForPlan(); const wrapper = render(); await fillBinding(wrapper);
    store.callTool.mockResolvedValueOnce({ ok: true, result: { ready: false, plan_unchanged: true,
      requirements: [{ shot_id: 'SH1', code: 'ASSET_DURATION', message: '素材长度不足，请核对区间' }] } });
    await wrapper.get('[data-testid="story-prepare-plan"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="story-plan-requirements"]').text()).toContain('分镜 1：素材长度不足');
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '1.5');
    expect(wrapper.emitted('plan-prepared')).toBeUndefined();
    store.callTool.mockRejectedValueOnce(new Error('剪辑方案版本已更新，请核对'));
    await wrapper.get('[data-testid="story-prepare-plan"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="story-error"]').text()).toContain('剪辑方案版本已更新');
    expect(wrapper.get('[data-testid="story-edit-end-SH1"]').element).toHaveProperty('value', '6.5');
  });

  it('草稿修订及会话切换清除旧绑定，方案更新清除替换确认', async () => {
    readyForPlan(); store.snapshot.plan = { session_id: 'S1', revision: 2 };
    const wrapper = render(); await fillBinding(wrapper);
    await wrapper.get('[data-testid="story-replace-plan"]').setValue(true);
    store.snapshot.plan.revision = 3; await nextTick();
    expect(wrapper.get('[data-testid="story-replace-plan"]').element).toHaveProperty('checked', false);
    store.snapshot.story_draft = document(4); await nextTick();
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '');
    await fillBinding(wrapper);
    store.sessionId = 'S2'; store.snapshot = { session: { session_id: 'S2' }, story_draft: document(1, '另一会话', 'S2') }; await nextTick();
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '');
    expect(wrapper.get('[data-testid="story-edit-asset-SH1"]').element).toHaveProperty('value', '');
  });

  it('起点0作为显式区间提交，切会话后旧准备结果不触发跳转', async () => {
    readyForPlan(); const wrapper = render(); await fillBinding(wrapper);
    await wrapper.get('[data-testid="story-edit-start-SH1"]').setValue('0');
    let finish!: (value: unknown) => void;
    store.callTool.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    await wrapper.get('[data-testid="story-prepare-plan"]').trigger('click');
    expect(store.callTool.mock.calls[0][1].bindings[0].source_start_seconds).toBe(0);
    store.sessionId = 'S2'; store.snapshot = { session: { session_id: 'S2' }, story_draft: document(1, '另一会话', 'S2') }; await nextTick();
    finish({ ok: true, result: { ready: true, plan: { session_id: 'S1', revision: 1 } } }); await flushPromises();
    expect(wrapper.emitted('plan-prepared')).toBeUndefined();
    expect(wrapper.get('[data-testid="story-title"]').element).toHaveProperty('value', '另一会话');
  });

  it('刷新挂载从同草稿版本的已保存方案恢复用户区间', async () => {
    readyForPlan(); store.snapshot.plan = linkedPlan(); const wrapper = render();
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    expect(wrapper.get('[data-testid="story-edit-asset-SH1"]').element).toHaveProperty('value', 'A1');
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '0');
    expect(wrapper.get('[data-testid="story-edit-end-SH1"]').element).toHaveProperty('value', '5');
    expect(wrapper.get('[data-testid="story-replace-plan"]').element).toHaveProperty('checked', false);
  });

  it('同会话刷新从 story_generations 恢复镜头任务与旧修订归属', async () => {
    store.snapshot.story_draft = document(4);
    store.snapshot.story_generations = [{
      generation_id: 'G1', session_id: 'S1', story_id: 'story-S1', story_revision: 3, shot_id: 'SH1',
      shot_digest: 'shot-digest', draft_digest: 'draft-digest', kind: 't2v', provider: 'provider-a', model: 'video-model',
      provider_signature: 'provider-sig', options: { duration: 5, aspect: '9:16', resolution: '720p' },
      estimate: { amount: null, currency: null, source: 'unavailable', status: 'unavailable' },
      status: 'done', request_state: 'resolved', job_id: 'JOB-SAVED',
      outputs: [{ index: 0, name: '已生成镜头.mp4', media_kind: 'video', available: true, duration: 5 }],
    }];
    const wrapper = render();
    expect(wrapper.get('[data-testid="story-generation-draft-G1"]').text()).toContain('JOB-SAVED');
    expect(wrapper.get('[data-testid="story-generation-shot-SH1"]').text()).toContain('生成自草稿 v3');
    expect(wrapper.get('[data-testid="story-generation-shot-SH1"]').text()).toContain('当前 v4');
    expect(wrapper.get('[data-testid="story-generation-adopt-G1-0"]').attributes('disabled')).toBeUndefined();
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('延迟到达的方案绑定不会覆盖当前窗口编辑或清空区间', async () => {
    readyForPlan(); const wrapper = render(); await fillBinding(wrapper);
    store.snapshot.plan = linkedPlan(); await nextTick();
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '1.5');
    expect(wrapper.get('[data-testid="story-edit-end-SH1"]').element).toHaveProperty('value', '6.5');
    await wrapper.get('[data-testid="story-edit-start-SH1"]').setValue('');
    store.snapshot.plan = { ...linkedPlan(), revision: 3 }; await nextTick();
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '');
  });

  it('方案绑定属于旧草稿修订或其他故事时保持空区间', async () => {
    readyForPlan(); store.snapshot.plan = linkedPlan(2); const wrapper = render();
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '');
    store.snapshot.plan = linkedPlan();
    store.snapshot.plan.source!.story_binding!.story_id = 'story-other'; await nextTick();
    expect(wrapper.get('[data-testid="story-edit-asset-SH1"]').element).toHaveProperty('value', '');
    store.snapshot.plan = linkedPlan(4); store.snapshot.story_draft = document(4); await nextTick();
    expect(wrapper.get('[data-testid="story-edit-end-SH1"]').element).toHaveProperty('value', '5');
  });

  it.each([
    ['非引用素材', { asset_id: 'A2' }], ['未知镜头', { story_shot_id: 'missing' }],
    ['越素材时长', { start: 18, end: 23 }], ['时长不符', { start: 0, end: 4 }],
    ['过短区间', { start: 0, end: 0.01 }], ['无穷数值', { start: 0, end: Infinity }],
  ])('持久绑定%s时保留空区间', async (_label, overrides) => {
    readyForPlan(); store.snapshot.plan = linkedPlan(3, overrides); const wrapper = render();
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '');
    expect(wrapper.get('[data-testid="story-edit-end-SH1"]').element).toHaveProperty('value', '');
  });

  it('重复故事镜头绑定全部拒绝恢复并提示核对', async () => {
    readyForPlan(); const plan = linkedPlan();
    plan.source.story_binding.bindings.push({ story_shot_id: 'SH1', plan_shot_index: 0, asset_id: 'A1', start: 0, end: 5 });
    store.snapshot.plan = plan; const wrapper = render();
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    expect(wrapper.get('[data-testid="story-edit-start-SH1"]').element).toHaveProperty('value', '');
    expect(wrapper.get('[data-testid="story-plan-requirements"]').text()).toContain('重新核对');
  });

  it.each([-1, 0.5, 1, Number.MAX_SAFE_INTEGER + 1])('方案镜头索引%s无效时不恢复', async index => {
    readyForPlan(); store.snapshot.plan = linkedPlan(3, { plan_shot_index: index }); const wrapper = render();
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    expect(wrapper.get('[data-testid="story-edit-asset-SH1"]').element).toHaveProperty('value', '');
  });

  it('持久方案镜头与绑定区间不一致时不恢复', async () => {
    readyForPlan(); const plan = linkedPlan(); plan.shots[0].source_start_seconds = 1;
    store.snapshot.plan = plan; const wrapper = render();
    await wrapper.get('[data-testid="story-tab-shots"]').trigger('click');
    expect(wrapper.get('[data-testid="story-edit-end-SH1"]').element).toHaveProperty('value', '');
  });
});
