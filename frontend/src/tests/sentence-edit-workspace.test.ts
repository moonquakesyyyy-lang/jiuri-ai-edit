// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import SentenceEditWorkspace from '../components/agent/SentenceEditWorkspace.vue';
import type { SubtitleDraftDocument } from '../types/subtitle';
import type {
  SentenceCue,
  SentenceDocument,
  SentenceDocumentsResult,
  SentenceSourceFingerprint,
} from '../services/sentence-edit-api';
import { readWorkspaceDraft, writeWorkspaceDraft } from '../utils/workspace-drafts';

const api = vi.hoisted(() => ({
  getSessionSentences: vi.fn(),
  saveAssetSentences: vi.fn(),
  importSubtitle: vi.fn(),
  planSentences: vi.fn(),
}));
vi.mock('../services/sentence-edit-api', () => ({ sentenceEditApi: api }));

type ManifestAsset = { asset_id: string; name: string; path: string };
type Plan = { session_id: string; revision: number };
type Snapshot = {
  session: { session_id: string; plan_revision: number };
  manifest: { assets: ManifestAsset[] };
  plan?: Plan | null;
  subtitle_draft?: SubtitleDraftDocument | null;
};
type Store = {
  sessionId: string;
  snapshot: Snapshot;
  refresh: ReturnType<typeof vi.fn>;
  backfill: ReturnType<typeof vi.fn>;
  error?: string;
};

let store: Store;
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));

const wrappers: VueWrapper[] = [];
const assets: ManifestAsset[] = [
  { asset_id: 'A1', name: '阅读一.mp4', path: '/reading-1.mp4' },
  { asset_id: 'A2', name: '阅读二.mp4', path: '/reading-2.mp4' },
];

function cue(cue_id: string, start: number, end: number, text: string): SentenceCue {
  return { cue_id, start, end, text };
}

function sentenceDoc(
  asset_id: string,
  revision: number,
  cues: SentenceCue[],
  source_fingerprint: SentenceSourceFingerprint = {
    path: `C:\\media\\${asset_id}.mp4`,
    size: 1000 + revision,
    mtime_ns: 1760000000000000 + revision,
  }
): SentenceDocument {
  return { asset_id, revision, cues, source_fingerprint };
}

function documents(): SentenceDocumentsResult {
  return {
    selection_version: 'selection-1',
    documents: [
      sentenceDoc('A1', 2, [
        cue('a1', 0, 2, '第一句开场介绍'),
        cue('a2', 2, 4, '第二句补充说明'),
      ]),
      sentenceDoc('A2', 5, [
        cue('b1', 0, 1.5, '另一段素材开头'),
        cue('b2', 1.5, 3.5, '另一段素材结尾'),
      ]),
    ],
  };
}

function render() {
  const wrapper = mount(SentenceEditWorkspace);
  wrappers.push(wrapper);
  return wrapper;
}
function dispose(wrapper: VueWrapper) {
  wrapper.unmount();
  const index = wrappers.indexOf(wrapper);
  if (index >= 0) wrappers.splice(index, 1);
}

function savedSubtitle(overrides: Partial<SubtitleDraftDocument> = {}): SubtitleDraftDocument {
  return {
    document_id: 'subtitle-S1', session_id: 'S1', asset_id: 'A1', revision: 7,
    cues: [cue('subtitle-1', 0.5, 2, '已保存字幕内容')],
    created_at: '', updated_at: '', ...overrides,
  };
}

function deferred<Value>() {
  let resolve!: (value: Value) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<Value>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  localStorage.clear();
  store = reactive({
    sessionId: 'S1',
    snapshot: {
      session: { session_id: 'S1', plan_revision: 0 },
      manifest: { assets },
      plan: null,
    },
    refresh: vi.fn().mockImplementation(async () => {
      store.snapshot.plan = { session_id: store.sessionId, revision: 1 };
    }),
    backfill: vi.fn().mockResolvedValue(undefined),
  });
  api.getSessionSentences.mockReset();
  api.getSessionSentences.mockResolvedValue(documents());
  api.saveAssetSentences.mockReset();
  api.importSubtitle.mockReset();
  api.planSentences.mockReset();
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

describe('按句剪辑工作区', () => {
  it.each([0, 408, 429, 502])('未知/超时%s冻结完整计划并原样重放', async status => {
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    api.planSentences.mockRejectedValue(Object.assign(new Error('响应待核对'), { status, code: status === 502 ? 'E_SENTENCE_RESPONSE' : status === 0 ? 'NETWORK_ERROR' : 'HTTP_ERROR' }));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    const first = api.planSentences.mock.calls[0][1];
    expect(Object.isFrozen(first)).toBe(true);
    expect(Object.isFrozen(first.selections)).toBe(true);
    expect(Object.isFrozen(first.selections[0])).toBe(true);
    await wrapper.get('[data-testid="sentence-reload"]').trigger('click'); await flushPromises();
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(api.planSentences.mock.calls[1][1]).toBe(first);
  });

  it('未知后外部版本变化及会话往返保留原请求，旧回执按当前方案展示', async () => {
    store.snapshot.plan = { session_id: 'S1', revision: 4 };
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    api.planSentences.mockRejectedValueOnce(new Error('响应丢失'));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    const first = api.planSentences.mock.calls[0][1];
    store.snapshot.plan = { session_id: 'S1', revision: 8 }; await nextTick();
    store.sessionId = 'S2'; await flushPromises();
    const updated = documents(); updated.documents[0].revision = 3; updated.selection_version = 'new-selection';
    api.getSessionSentences.mockResolvedValue(updated);
    store.sessionId = 'S1'; await flushPromises();
    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(0);
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeUndefined();
    api.planSentences.mockResolvedValueOnce({ ready: true, plan: { session_id: 'S1', revision: 5 }, validation: { ok: false, blockers: ['旧回执校验'], checks: [] } });
    store.refresh.mockImplementation(async () => { store.snapshot.plan = { session_id: 'S1', revision: 8 }; });
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(api.planSentences.mock.calls[1][1]).toEqual(first);
    expect(Object.isFrozen(api.planSentences.mock.calls[1][1].selections)).toBe(true);
    expect(wrapper.get('[data-testid="sentence-status"]').text()).toContain('当前剪辑方案 v8');
    expect(wrapper.text()).not.toContain('旧回执校验');
    expect(wrapper.emitted('focus-plan')).toEqual([[]]);
  });

  it('busy时禁止修改替换参数，dirty阻止恢复且还原输入后仍用原请求', async () => {
    store.snapshot.plan = { session_id: 'S1', revision: 4 };
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    const pending = deferred<unknown>(); api.planSentences.mockReturnValueOnce(pending.promise);
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    expect(wrapper.get('[data-testid="sentence-replace-plan"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').attributes('disabled')).toBeDefined();
    const first = api.planSentences.mock.calls[0][1]; pending.reject(new Error('未知')); await flushPromises();
    const textarea = wrapper.get('[data-testid="sentence-srt-text"]');
    const baseline = (textarea.element as HTMLTextAreaElement).value;
    await textarea.setValue(baseline + '新增编辑');
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    expect(api.planSentences).toHaveBeenCalledTimes(1);
    await textarea.setValue(baseline);
    api.planSentences.mockRejectedValueOnce(new Error('未知'));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(api.planSentences.mock.calls[1][1]).toEqual(first);
  });

  it.each(['selection', 'order', 'replace'])('明确修改%s开启新计划请求', async change => {
    store.snapshot.plan = { session_id: 'S1', revision: 4 };
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-cue-check-A2-b1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    api.planSentences.mockRejectedValue(new Error('未知'));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    const first = api.planSentences.mock.calls[0][1];
    if (change === 'selection') await wrapper.get('[data-testid="sentence-cue-check-A1-a2"]').setValue(true);
    if (change === 'order') await wrapper.findAll('[data-testid="sentence-move-down"]')[0].trigger('click');
    if (change === 'replace') {
      await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(false);
      await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    }
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(api.planSentences.mock.calls[1][1].client_request_id).not.toBe(first.client_request_id);
    if (change === 'order') expect(api.planSentences.mock.calls[1][1].selections[0].asset_id).toBe('A2');
  });

  it('明确409保留选句但重置替换确认，幂等冲突保留并锁定原请求', async () => {
    store.snapshot.plan = { session_id: 'S1', revision: 4 };
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    api.planSentences.mockRejectedValueOnce(Object.assign(new Error('计划版本冲突'), { status: 409, code: 'E_SENTENCE_PLAN_REVISION' }));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(wrapper.find('[data-testid="sentence-plan-pending"]').exists()).toBe(false);
    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="sentence-replace-plan"]').element).toHaveProperty('checked', false);
    await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    api.planSentences.mockRejectedValueOnce(Object.assign(new Error('同id参数冲突'), { status: 409, code: 'E_SENTENCE_IDEMPOTENCY' }));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="sentence-error"]').text()).toContain('原请求已保留');
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="sentence-reload"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a2"]').setValue(true);
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeUndefined();
  });

  it.each(['reject', 'store-error', 'bad-revision'])('成功回执后当前方案刷新%s不显示成功且保留请求', async mode => {
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    api.planSentences.mockResolvedValue({ ready: true, plan: { session_id: 'S1', revision: 1 }, validation: {} });
    if (mode === 'reject') store.refresh.mockRejectedValueOnce(Object.assign(new Error('刷新失败'), { status: 409 }));
    if (mode === 'store-error') store.refresh.mockImplementation(async () => { store.error = '刷新失败'; });
    if (mode === 'bad-revision') store.refresh.mockImplementation(async () => { store.snapshot.plan = { session_id: 'S1', revision: undefined as unknown as number }; });
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(wrapper.emitted('focus-plan')).toBeUndefined();
    expect(wrapper.find('[data-testid="sentence-plan-pending"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain('计划请求已核对');
  });

  it('计划迟到成功不污染新会话，切回仍可重放旧请求', async () => {
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    const pending = deferred<unknown>(); api.planSentences.mockReturnValueOnce(pending.promise);
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    const first = api.planSentences.mock.calls[0][1];
    store.sessionId = 'S2'; await flushPromises();
    pending.resolve({ ready: true, plan: { session_id: 'S1', revision: 1 }, validation: {} }); await flushPromises();
    expect(store.refresh).not.toHaveBeenCalled(); expect(wrapper.emitted('focus-plan')).toBeUndefined();
    store.sessionId = 'S1'; await flushPromises();
    api.planSentences.mockResolvedValueOnce({ ready: true, plan: { session_id: 'S1', revision: 1 }, validation: {} });
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click'); await flushPromises();
    expect(api.planSentences.mock.calls[1][1]).toEqual(first);
    expect(wrapper.emitted('focus-plan')).toEqual([[]]);
  });

  it('脏稿切回遇远端新版本仍用原基线，409后确认重载可恢复', async () => {
    const wrapper = render(); await flushPromises();
    const text = '1\n00:00:00,000 --> 00:00:02,000\n本地修改';
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text);
    store.sessionId = 'S2'; await flushPromises();
    const latest = documents(); latest.documents[0].revision = 3;
    latest.documents[0].cues[0].text = '远端新内容';
    api.getSessionSentences.mockResolvedValue(latest);
    store.sessionId = 'S1'; await flushPromises();
    expect(wrapper.get('[data-testid="sentence-save-conflict"]').text()).toContain('v2');
    expect(wrapper.get('[data-testid="sentence-srt-text"]').element).toHaveProperty('value', text);
    api.saveAssetSentences.mockRejectedValueOnce(Object.assign(new Error('冲突'), { status: 409 }));
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    expect(api.saveAssetSentences.mock.calls[0][2].base_revision).toBe(2);
    expect(wrapper.get('[data-testid="sentence-error"]').text()).toContain('重载句段');
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const count = api.getSessionSentences.mock.calls.length;
    await wrapper.get('[data-testid="sentence-reload"]').trigger('click');
    expect(api.getSessionSentences).toHaveBeenCalledTimes(count);
    confirm.mockReturnValue(true);
    await wrapper.get('[data-testid="sentence-reload"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="sentence-srt-text"]').element).toHaveProperty('value', expect.stringContaining('远端新内容'));
    expect(wrapper.find('[data-testid="sentence-save-conflict"]').exists()).toBe(false);
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text + '重新核对');
    api.saveAssetSentences.mockResolvedValueOnce(sentenceDoc('A1', 4, [cue('a1', 0, 2, '重新核对')]));
    api.getSessionSentences.mockResolvedValue({ ...latest, documents: [sentenceDoc('A1', 4, [cue('a1', 0, 2, '重新核对')])] });
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    expect(api.saveAssetSentences.mock.calls[1][2].base_revision).toBe(3);
    expect(api.saveAssetSentences.mock.calls[1][2].client_request_id).not.toBe(api.saveAssetSentences.mock.calls[0][2].client_request_id);
  });

  it('未知保存跨会话后原payload重放，编辑新id仍保留原baseRevision', async () => {
    const wrapper = render(); await flushPromises();
    const text = '1\n00:00:00,000 --> 00:00:02,000\n待核对保存';
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text);
    api.saveAssetSentences.mockRejectedValue(new Error('响应超时'));
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    const first = api.saveAssetSentences.mock.calls[0][2];
    expect(Object.isFrozen(first)).toBe(true);
    store.sessionId = 'S2'; await flushPromises();
    const latest = documents(); latest.documents[0].revision = 3;
    api.getSessionSentences.mockResolvedValue(latest);
    store.sessionId = 'S1'; await flushPromises();
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    expect(api.saveAssetSentences.mock.calls[1][2]).toEqual(first);
    expect(Object.isFrozen(api.saveAssetSentences.mock.calls[1][2])).toBe(true);
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text + '新增');
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    expect(api.saveAssetSentences.mock.calls[2][2]).toMatchObject({ text: text + '新增', base_revision: 2 });
    expect(api.saveAssetSentences.mock.calls[2][2].client_request_id).not.toBe(first.client_request_id);
  });

  it('保存成功后刷新失败清选择版本，重载成功才允许其他素材选句生成', async () => {
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A2-b1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue('1\n00:00:00,000 --> 00:00:02,000\n已保存');
    const saved = sentenceDoc('A1', 3, [cue('a1', 0, 2, '已保存')]);
    api.saveAssetSentences.mockResolvedValueOnce(saved);
    api.getSessionSentences.mockRejectedValueOnce(new Error('刷新失败'));
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="sentence-status"]').text()).toContain('选择版本刷新失败');
    api.getSessionSentences.mockResolvedValueOnce({ documents: [saved, documents().documents[1]], selection_version: 'new-version' });
    await wrapper.get('[data-testid="sentence-reload"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeUndefined();
  });

  it.each(['success', 'failure', 'switch-back'])('保存迟到%s不污染新会话或恢复缓冲', async mode => {
    const wrapper = render(); await flushPromises();
    const text = '1\n00:00:00,000 --> 00:00:02,000\n原会话脏稿';
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text);
    const pending = deferred<SentenceDocument>(); api.saveAssetSentences.mockReturnValueOnce(pending.promise);
    await wrapper.get('[data-testid="sentence-save"]').trigger('click');
    store.sessionId = 'S2'; await flushPromises();
    if (mode === 'switch-back') { store.sessionId = 'S1'; await flushPromises(); }
    const count = api.getSessionSentences.mock.calls.length;
    if (mode === 'failure') pending.reject(new Error('迟到错误'));
    else pending.resolve(sentenceDoc('A1', 8, [cue('late', 0, 2, '迟到内容')]));
    await flushPromises();
    expect(wrapper.text()).not.toContain('迟到');
    expect(api.getSessionSentences).toHaveBeenCalledTimes(count);
    if (mode !== 'switch-back') { store.sessionId = 'S1'; await flushPromises(); }
    expect(wrapper.get('[data-testid="sentence-srt-text"]').element).toHaveProperty('value', text);
    expect(wrapper.get('[data-testid="sentence-save"]').attributes('disabled')).toBeUndefined();
  });

  it('确认重载但GET失败仍保留脏稿与冻结请求', async () => {
    const wrapper = render(); await flushPromises();
    const text = '1\n00:00:00,000 --> 00:00:02,000\n保留文字';
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text);
    api.saveAssetSentences.mockRejectedValue(new Error('超时'));
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    const first = api.saveAssetSentences.mock.calls[0][2];
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    api.getSessionSentences.mockRejectedValueOnce(new Error('重载失败'));
    await wrapper.get('[data-testid="sentence-reload"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="sentence-srt-text"]').element).toHaveProperty('value', text);
    await wrapper.get('[data-testid="sentence-save"]').trigger('click'); await flushPromises();
    expect(api.saveAssetSentences.mock.calls[1][2]).toEqual(first);
  });

  it('导入本会话已保存字幕，更新文稿、清除该素材旧选择并刷新选择版本', async () => {
    store.snapshot.subtitle_draft = savedSubtitle();
    const imported = sentenceDoc('A1', 3, [cue('imported', 0.5, 2, '已保存字幕内容')]);
    api.importSubtitle.mockResolvedValue(imported);
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-cue-check-A2-b1"]').setValue(true);
    const refreshed = { selection_version: 'selection-imported', documents: [imported, documents().documents[1]] };
    const refresh = deferred<SentenceDocumentsResult>();
    api.getSessionSentences.mockReturnValueOnce(refresh.promise);
    expect(wrapper.get('[data-testid="sentence-import-subtitle"]').text()).toBe('导入已保存字幕 v7');
    await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
    await flushPromises();

    expect(api.importSubtitle).toHaveBeenCalledWith('S1', {
      asset_id: 'A1', subtitle_revision: 7, base_revision: 2, client_request_id: expect.any(String),
    });
    expect(wrapper.get('[data-testid="sentence-documents"]').text()).toContain('已保存字幕内容');
    expect((wrapper.get('[data-testid="sentence-srt-text"]').element as HTMLTextAreaElement).value)
      .toContain('已保存字幕内容');
    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="sentence-selected-item"]').text()).toContain('阅读二.mp4');
    expect(wrapper.get('[data-testid="sentence-import-subtitle"]').attributes('disabled')).toBeDefined();
    expect(api.getSessionSentences).toHaveBeenCalledTimes(2);
    refresh.resolve(refreshed);
    await flushPromises();
    expect(wrapper.find('[data-testid="sentence-unsaved"]').exists()).toBe(false);
    await wrapper.get('[data-testid="sentence-cue-check-A1-imported"]').setValue(true);
    api.planSentences.mockResolvedValue({ ready: true, plan: { session_id: 'S1' }, validation: {} });
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    await flushPromises();
    expect(api.planSentences).toHaveBeenCalledWith('S1', expect.objectContaining({
      selection_version: 'selection-imported',
      selections: [
        { asset_id: 'A2', revision: 5, cue_id: 'b1' },
        { asset_id: 'A1', revision: 3, cue_id: 'imported' },
      ],
    }));
  });

  it.each(['missing', 'wrong asset', 'wrong session', 'stale snapshot', 'unsaved revision', 'outside manifest'])(
    '字幕来源不可用时隐藏导入入口：%s', async scenario => {
      store.snapshot.subtitle_draft = savedSubtitle();
      if (scenario === 'missing') store.snapshot.subtitle_draft = null;
      if (scenario === 'wrong asset') store.snapshot.subtitle_draft!.asset_id = 'A2';
      if (scenario === 'wrong session') store.snapshot.subtitle_draft!.session_id = 'S2';
      if (scenario === 'stale snapshot') store.snapshot.session.session_id = 'S2';
      if (scenario === 'unsaved revision') store.snapshot.subtitle_draft!.revision = 0;
      if (scenario === 'outside manifest') store.snapshot.manifest.assets = [assets[1]];
      const wrapper = render();
      await flushPromises();
      await wrapper.get('[data-testid="sentence-asset"]').setValue('A1');
      expect(wrapper.find('[data-testid="sentence-import-subtitle"]').exists()).toBe(false);
      expect(api.importSubtitle).not.toHaveBeenCalled();
    }
  );

  it('未保存修改须显式确认替换，后续编辑重置确认', async () => {
    store.snapshot.subtitle_draft = savedSubtitle();
    const imported = sentenceDoc('A1', 3, [cue('imported', 0.5, 2, '已保存字幕内容')]);
    api.importSubtitle.mockResolvedValue(imported);
    const wrapper = render();
    await flushPromises();
    const textarea = wrapper.get('[data-testid="sentence-srt-text"]');
    await textarea.setValue('未保存的句段');
    const button = wrapper.get('[data-testid="sentence-import-subtitle"]');
    expect(button.attributes('disabled')).toBeDefined();
    await button.trigger('click');
    expect(api.importSubtitle).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="sentence-import-replace"]').setValue(true);
    expect(button.attributes('disabled')).toBeUndefined();
    await textarea.setValue('再次修改句段');
    expect(button.attributes('disabled')).toBeDefined();
    expect((wrapper.get('[data-testid="sentence-import-replace"]').element as HTMLInputElement).checked).toBe(false);
    await wrapper.get('[data-testid="sentence-import-replace"]').setValue(true);
    api.getSessionSentences.mockResolvedValue({ documents: [imported], selection_version: 'imported' });
    await button.trigger('click');
    await flushPromises();
    expect((textarea.element as HTMLTextAreaElement).value).toContain('已保存字幕内容');
    expect(wrapper.find('[data-testid="sentence-unsaved"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="sentence-import-replace"]').exists()).toBe(false);
  });

  it('导入失败保留输入与选择，重试复用冻结的完整请求', async () => {
    store.snapshot.subtitle_draft = savedSubtitle();
    api.importSubtitle.mockRejectedValue(new Error('导入响应超时'));
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue('未保存输入');
    await wrapper.get('[data-testid="sentence-import-replace"]').setValue(true);
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    const button = wrapper.get('[data-testid="sentence-import-subtitle"]');
    await button.trigger('click');
    await flushPromises();
    const first = api.importSubtitle.mock.calls[0][1];
    expect(Object.isFrozen(first)).toBe(true);
    store.snapshot.subtitle_draft = savedSubtitle();
    await nextTick();
    await button.trigger('click');
    await flushPromises();
    expect(api.importSubtitle.mock.calls[1][1]).toBe(first);
    expect(wrapper.get('[data-testid="sentence-error"]').text()).toContain('导入响应超时');
    expect((wrapper.get('[data-testid="sentence-srt-text"]').element as HTMLTextAreaElement).value).toBe('未保存输入');
    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(1);
  });

  it.each(['subtitle revision', 'sentence revision', 'draft text', 'asset'])(
    '相关输入变化后重置导入请求ID：%s', async change => {
      store.snapshot.subtitle_draft = savedSubtitle();
      api.importSubtitle.mockRejectedValue(new Error('导入失败'));
      const wrapper = render();
      await flushPromises();
      await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
      await flushPromises();
      const first = api.importSubtitle.mock.calls[0][1];
      if (change === 'subtitle revision') store.snapshot.subtitle_draft!.revision = 8;
      if (change === 'sentence revision') {
        const updated = documents();
        updated.documents[0].revision = 4;
        api.getSessionSentences.mockResolvedValueOnce(updated);
        await wrapper.get('[data-testid="sentence-reload"]').trigger('click');
        await flushPromises();
      }
      if (change === 'draft text') {
        await wrapper.get('[data-testid="sentence-srt-text"]').setValue('新的输入');
        await wrapper.get('[data-testid="sentence-import-replace"]').setValue(true);
      }
      if (change === 'asset') {
        await wrapper.get('[data-testid="sentence-asset"]').setValue('A2');
        store.snapshot.subtitle_draft = savedSubtitle({ asset_id: 'A2' });
      }
      await nextTick();
      await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
      await flushPromises();
      const second = api.importSubtitle.mock.calls[1][1];
      expect(second.client_request_id).not.toBe(first.client_request_id);
      expect(second).toMatchObject({
        asset_id: change === 'asset' ? 'A2' : 'A1',
        subtitle_revision: change === 'subtitle revision' ? 8 : 7,
        base_revision: change === 'sentence revision' ? 4 : change === 'asset' ? 5 : 2,
      });
      expect(first).toMatchObject({ asset_id: 'A1', subtitle_revision: 7, base_revision: 2 });
    }
  );

  it.each(['loading', 'saving', 'planning', 'importing'])(
    '%s 期间禁用导入并阻止重复提交', async operation => {
      store.snapshot.subtitle_draft = savedSubtitle();
      const pending = deferred<SentenceDocument>();
      const wrapper = render();
      await flushPromises();
      if (operation === 'loading') {
        api.getSessionSentences.mockReturnValueOnce(pending.promise);
        await wrapper.get('[data-testid="sentence-reload"]').trigger('click');
      }
      if (operation === 'saving') {
        await wrapper.get('[data-testid="sentence-srt-text"]').setValue('未保存句段');
        await wrapper.get('[data-testid="sentence-import-replace"]').setValue(true);
        api.saveAssetSentences.mockReturnValueOnce(pending.promise);
        await wrapper.get('[data-testid="sentence-save"]').trigger('click');
      }
      if (operation === 'planning') {
        await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
        api.planSentences.mockReturnValueOnce(pending.promise);
        await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
      }
      if (operation === 'importing') {
        api.importSubtitle.mockReturnValueOnce(pending.promise);
        await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
      }
      const button = wrapper.get('[data-testid="sentence-import-subtitle"]');
      expect(button.attributes('disabled')).toBeDefined();
      await button.trigger('click');
      expect(api.importSubtitle).toHaveBeenCalledTimes(operation === 'importing' ? 1 : 0);
      pending.reject(new Error('操作失败'));
      await flushPromises();
      expect(button.attributes('disabled')).toBeUndefined();
    }
  );

  it.each(['success', 'failure', 'switch back'])('切会话丢弃旧导入结果：%s', async outcome => {
    store.snapshot.subtitle_draft = savedSubtitle();
    const pending = deferred<SentenceDocument>();
    api.importSubtitle.mockReturnValueOnce(pending.promise);
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
    store.sessionId = 'S2';
    store.snapshot = {
      session: { session_id: 'S2', plan_revision: 0 }, manifest: { assets: [assets[1]] },
      subtitle_draft: savedSubtitle({ session_id: 'S2', asset_id: 'A2' }),
    };
    api.getSessionSentences.mockResolvedValue({
      documents: [sentenceDoc('A2', 1, [cue('new', 0, 1, '新会话句子')])],
      selection_version: 'new-session',
    });
    await flushPromises();
    if (outcome === 'switch back') {
      api.getSessionSentences.mockResolvedValue(documents());
      store.sessionId = 'S1';
      store.snapshot = {
        session: { session_id: 'S1', plan_revision: 0 }, manifest: { assets },
        subtitle_draft: savedSubtitle(),
      };
      await flushPromises();
    }
    const calls = api.getSessionSentences.mock.calls.length;
    if (outcome === 'failure') pending.reject(new Error('旧会话迟到错误'));
    else pending.resolve(sentenceDoc('A1', 9, [cue('late', 0, 1, '旧会话迟到导入')]));
    await flushPromises();
    expect(wrapper.text()).not.toContain('旧会话迟到');
    expect(wrapper.find('[data-testid="sentence-error"]').exists()).toBe(false);
    expect(api.getSessionSentences).toHaveBeenCalledTimes(calls);
    expect(wrapper.get('[data-testid="sentence-import-subtitle"]').attributes('disabled')).toBeUndefined();
  });

  it('导入成功但版本刷新失败时保留结果并禁止沿用旧选择版本', async () => {
    store.snapshot.subtitle_draft = savedSubtitle();
    api.importSubtitle.mockResolvedValue(sentenceDoc('A1', 3, [cue('imported', 0, 1, '导入成功内容')]));
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A2-b1"]').setValue(true);
    api.getSessionSentences.mockRejectedValueOnce(new Error('刷新超时'));
    await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="sentence-documents"]').text()).toContain('导入成功内容');
    expect(wrapper.get('[data-testid="sentence-status"]').text()).toContain('选择版本刷新失败');
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();
  });

  it('导入响应素材不匹配时保留原文稿与选择', async () => {
    store.snapshot.subtitle_draft = savedSubtitle();
    api.importSubtitle.mockResolvedValue(sentenceDoc('A2', 9, [cue('wrong', 0, 1, '错误素材内容')]));
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="sentence-error"]').text()).toContain('导入结果属于其他素材');
    expect(wrapper.get('[data-testid="sentence-documents"]').text()).not.toContain('错误素材内容');
    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(1);
    expect(api.getSessionSentences).toHaveBeenCalledTimes(1);
  });

  it('导入服务提交编码后的会话路径与完整payload，并解析SentenceDocument', async () => {
    const actual = await vi.importActual<typeof import('../services/sentence-edit-api')>('../services/sentence-edit-api');
    const { apiClient } = await import('../services/api-client');
    const imported = sentenceDoc('A1', 3, [cue('imported', 0, 1, '已保存字幕内容')]);
    const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValueOnce(imported);
    const payload = { asset_id: 'A1', subtitle_revision: 7, base_revision: 2, client_request_id: 'import-1' };
    try {
      expect(await actual.sentenceEditApi.importSubtitle('会话/1', payload)).toEqual(imported);
      expect(request).toHaveBeenCalledTimes(1);
      expect(request).toHaveBeenCalledWith(
        `/agent/sessions/${encodeURIComponent('会话/1')}/sentences/import-subtitle`,
        { method: 'POST', body: JSON.stringify(payload) }
      );
    } finally {
      request.mockRestore();
    }
  });

  it('按勾选顺序提交选句，并显示总时长', async () => {
    const wrapper = render();
    await flushPromises();

    expect(wrapper.get('[data-testid="sentence-source-fingerprint"]').text())
      .toContain('文件信息已绑定');
    expect(wrapper.get('[data-testid="sentence-source-fingerprint"]').text()).toContain('MB');
    await wrapper.get('[data-testid="sentence-cue-check-A2-b2"]').setValue(true);
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);

    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(2);
    expect(wrapper.get('[data-testid="sentence-selection"]').text()).toContain('总时长 00:04.000');

    api.planSentences.mockResolvedValue({
      ready: true,
      plan: { session_id: 'S1', revision: 1 },
      validation: { ok: true, checks: [], blockers: [] },
    });
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    await flushPromises();

    expect(api.planSentences).toHaveBeenCalledWith('S1', {
      selection_version: 'selection-1',
      base_plan_revision: 0,
      replace_existing_plan: false,
      client_request_id: expect.any(String),
      selections: [
        { asset_id: 'A2', revision: 5, cue_id: 'b2' },
        { asset_id: 'A1', revision: 2, cue_id: 'a1' },
      ],
    });
    expect(store.refresh).toHaveBeenCalledTimes(1);
    expect(store.backfill).toHaveBeenCalledTimes(1);
    expect(wrapper.emitted('focus-plan')).toEqual([[]]);
  });

  it('跨素材重复候选保留来源映射，且不自动删除句子', async () => {
    api.getSessionSentences.mockResolvedValue({
      selection_version: 'selection-dup',
      documents: [
        sentenceDoc('A1', 1, [
          cue('a1', 0, 2, '我们今天一起学习分数的意义'),
          cue('a2', 2, 4, '接下来做一道练习题'),
        ]),
        sentenceDoc('A2', 3, [
          cue('b1', 3, 5, '我们今天，一起学习分数的意义。'),
          cue('b2', 5, 7, '长方形面积等于长乘宽'),
        ]),
      ],
    });
    const wrapper = render();
    await flushPromises();

    const group = wrapper.get('[data-testid="sentence-duplicate-group"]');
    expect(group.text()).toContain('阅读一.mp4 00:00.000');
    expect(group.text()).toContain('阅读二.mp4 00:03.000');
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.findAll('[data-testid="sentence-duplicate-locate"]')[0].trigger('click');

    expect(wrapper.findAll('[data-testid="sentence-cue"]')).toHaveLength(4);
    expect(wrapper.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(1);
    expect(api.saveAssetSentences).not.toHaveBeenCalled();
    expect(wrapper.emitted('preview-position')).toEqual([['A1', 0]]);
  });

  it('切换会话时丢弃上一会话的延迟加载结果', async () => {
    let resolveFirst!: (value: SentenceDocumentsResult) => void;
    api.getSessionSentences.mockImplementation((sessionId: string) => {
      if (sessionId === 'S1') {
        return new Promise<SentenceDocumentsResult>(resolve => { resolveFirst = resolve; });
      }
      return Promise.resolve({
        selection_version: 'selection-2',
        documents: [sentenceDoc('A2', 1, [cue('s2', 0, 2, '新会话的句子')])],
      });
    });
    const wrapper = render();
    await flushPromises();

    store.sessionId = 'S2';
    store.snapshot = {
      session: { session_id: 'S2', plan_revision: 0 },
      manifest: { assets: [assets[1]] },
      plan: null,
    };
    await nextTick();
    await flushPromises();
    expect(wrapper.get('[data-testid="sentence-documents"]').text()).toContain('新会话的句子');

    resolveFirst({
      selection_version: 'selection-1',
      documents: [sentenceDoc('A1', 9, [cue('s1', 0, 2, '旧会话迟到结果')])],
    });
    await flushPromises();
    expect(wrapper.get('[data-testid="sentence-documents"]').text()).not.toContain('旧会话迟到结果');
  });

  it('保存失败保留输入和请求ID', async () => {
    api.saveAssetSentences.mockRejectedValueOnce(new Error('字幕版本冲突'));
    const wrapper = render();
    await flushPromises();

    const text = '1\n00:00:00,000 --> 00:00:02,500\n修改后的第一句';
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text);
    await wrapper.get('[data-testid="sentence-save"]').trigger('click');
    await flushPromises();

    expect((wrapper.get('[data-testid="sentence-srt-text"]').element as HTMLTextAreaElement).value).toBe(text);
    expect(wrapper.get('[data-testid="sentence-error"]').text()).toContain('字幕版本冲突');
    const firstRequestId = api.saveAssetSentences.mock.calls[0][2].client_request_id;

    await wrapper.get('[data-testid="sentence-save"]').trigger('click');
    await flushPromises();
    expect(api.saveAssetSentences).toHaveBeenCalledTimes(2);
    expect(api.saveAssetSentences.mock.calls[1][2].client_request_id).toBe(firstRequestId);
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();
  });

  it('计划请求失败保留已选句子', async () => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    api.planSentences.mockRejectedValueOnce(new Error('选择版本已更新'));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    await flushPromises();

    expect(wrapper.get('[data-testid="sentence-error"]').text()).toContain('选择版本已更新');
    expect(wrapper.get('[data-testid="sentence-selected-item"]').text()).toContain('第一句开场介绍');
  });

  it('任意文稿有未保存修改时禁用生成计划', async () => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeUndefined();

    await wrapper.get('[data-testid="sentence-asset"]').setValue('A2');
    await nextTick();
    const textarea = wrapper.get('[data-testid="sentence-srt-text"]');
    const savedA2Text = (textarea.element as HTMLTextAreaElement).value;
    await textarea.setValue('1\n00:00:00,000 --> 00:00:03,000\n尚未保存的A2修改');
    await nextTick();
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();

    await wrapper.get('[data-testid="sentence-asset"]').setValue('A1');
    await nextTick();
    expect(wrapper.find('[data-testid="sentence-plan-dirty"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();

    await wrapper.get('[data-testid="sentence-asset"]').setValue('A2');
    await nextTick();
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(savedA2Text);
    await nextTick();
    expect(wrapper.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeUndefined();
  });

  it('已有方案必须勾选替换，成功后才刷新并通知父页面', async () => {
    store.snapshot = {
      session: { session_id: 'S1', plan_revision: 4 },
      manifest: { assets },
      plan: { session_id: 'S1', revision: 4 },
    };
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);

    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    await flushPromises();
    expect(api.planSentences).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="sentence-error"]').text()).toContain('勾选替换当前剪辑方案 v4');

    api.planSentences.mockResolvedValue({
      ready: true,
      plan: { session_id: 'S1', revision: 5 },
      validation: { ok: true, checks: [], blockers: [] },
    });
    store.refresh.mockImplementation(async () => { store.snapshot.plan = { session_id: 'S1', revision: 5 }; });
    await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    await flushPromises();

    expect(api.planSentences).toHaveBeenCalledWith('S1', expect.objectContaining({
      base_plan_revision: 4,
      replace_existing_plan: true,
    }));
    expect(store.refresh).toHaveBeenCalledTimes(1);
    expect(store.backfill).toHaveBeenCalledTimes(1);
    expect(wrapper.emitted('focus-plan')).toEqual([[]]);
  });

  it('服务层直接解析保存文档、对象源指纹与计划校验结构', async () => {
    const actual = await vi.importActual<typeof import('../services/sentence-edit-api')>(
      '../services/sentence-edit-api'
    );
    const fingerprint = { path: 'C:\\media\\A1.mp4', size: 2048, mtime_ns: 1760000000000123 };
    const document = actual.normalizeSentenceDocument({
      asset_id: 'A1',
      revision: 2,
      cues: [{ cue_id: 'a1', start: 0, end: 2, text: '第一句' }],
      source_fingerprint: fingerprint,
    });
    expect(document.source_fingerprint).toEqual(fingerprint);

    const { apiClient } = await import('../services/api-client');
    const request = vi.spyOn(apiClient, 'requestLegacy')
      .mockResolvedValueOnce({
        asset_id: 'A1',
        revision: 3,
        cues: [{ cue_id: 'a1', start: 0, end: 2, text: '保存后的第一句' }],
        source_fingerprint: fingerprint,
      })
      .mockResolvedValueOnce({
        ready: true,
        plan: { session_id: 'S1', revision: 1 },
        validation: {
          ok: false,
          checks: [{ name: 'duration', ok: false, message: '成片时长不足' }],
          blockers: ['请至少选择一句有效内容'],
        },
      });
    const saved = await actual.sentenceEditApi.saveAssetSentences('S1', 'A1', {
      text: '1\n00:00:00,000 --> 00:00:02,000\n保存后的第一句',
      base_revision: 2,
      client_request_id: 'request-save',
    });
    expect(saved.revision).toBe(3);
    expect(saved.source_fingerprint).toEqual(fingerprint);

    const planned = await actual.sentenceEditApi.planSentences('S1', {
      selection_version: 'selection-1',
      base_plan_revision: 0,
      replace_existing_plan: false,
      client_request_id: 'request-plan',
      selections: [{ asset_id: 'A1', revision: 3, cue_id: 'a1' }],
    });
    expect(planned.validation).toEqual({
      ok: false,
      checks: [{ name: 'duration', ok: false, message: '成片时长不足' }],
      blockers: ['请至少选择一句有效内容'],
    });
    request.mockRestore();
  });
  it('刷新恢复本地文本、选句与拖动后的顺序', async () => {
    const wrapper = render();
    await flushPromises();
    const text = '1\n00:00:00,000 --> 00:00:02,000\n刷新保留文本';
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text);
    await wrapper.get('[data-testid="sentence-cue-check-A2-b2"]').setValue(true);
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.findAll('[data-testid="sentence-move-down"]')[0].trigger('click');
    await nextTick();
    dispose(wrapper);
    const restored = render();
    await flushPromises();
    expect((restored.get('[data-testid="sentence-srt-text"]').element as HTMLTextAreaElement).value).toBe(text);
    const selected = restored.findAll('[data-testid="sentence-selected-item"]');
    expect(selected).toHaveLength(2);
    expect(selected[0].text()).toContain('第一句开场介绍');
    expect(selected[1].text()).toContain('另一段素材结尾');
    expect(restored.get('[data-testid="sentence-status"]').text()).toContain('已恢复本地句段草稿与选句');
  });
  it('刷新恢复原计划请求并按原选句、顺序与替换参数重放', async () => {
    store.snapshot = {
      session: { session_id: 'S1', plan_revision: 4 },
      manifest: { assets },
      plan: { session_id: 'S1', revision: 4 },
    };
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A2-b2"]').setValue(true);
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    await wrapper.get('[data-testid="sentence-replace-plan"]').setValue(true);
    api.planSentences.mockRejectedValueOnce(Object.assign(new Error('响应待核对'), {
      status: 0, code: 'NETWORK_ERROR',
    }));
    await wrapper.get('[data-testid="sentence-plan"]').trigger('click');
    await flushPromises();
    const first = api.planSentences.mock.calls[0][1];
    expect(wrapper.find('[data-testid="sentence-plan-pending"]').exists()).toBe(true);
    dispose(wrapper);
    const restored = render();
    await flushPromises();
    expect(restored.find('[data-testid="sentence-plan-pending"]').exists()).toBe(true);
    expect(restored.get('[data-testid="sentence-plan"]').text()).toBe('恢复计划请求');
    api.planSentences.mockResolvedValueOnce({
      ready: true, plan: { session_id: 'S1', revision: 5 }, validation: {},
    });
    store.refresh.mockImplementation(async () => {
      store.snapshot.plan = { session_id: 'S1', revision: 5 };
    });
    await restored.get('[data-testid="sentence-plan"]').trigger('click');
    await flushPromises();
    const second = api.planSentences.mock.calls[1][1];
    expect(second).toEqual(first);
    expect(Object.isFrozen(second)).toBe(true);
    expect(second.replace_existing_plan).toBe(true);
    expect(second.selections).toEqual([
      { asset_id: 'A2', revision: 5, cue_id: 'b2' },
      { asset_id: 'A1', revision: 2, cue_id: 'a1' },
    ]);
  });
  it('刷新恢复原保存请求、旧基线并在远端更新后继续按旧版本提交', async () => {
    const wrapper = render();
    await flushPromises();
    const text = '1\n00:00:00,000 --> 00:00:02,000\n刷新前保存文字';
    await wrapper.get('[data-testid="sentence-srt-text"]').setValue(text);
    api.saveAssetSentences.mockRejectedValueOnce(new Error('响应超时'));
    await wrapper.get('[data-testid="sentence-save"]').trigger('click');
    await flushPromises();
    const first = api.saveAssetSentences.mock.calls[0][2];
    dispose(wrapper);
    const latest = documents();
    latest.documents[0].revision = 3;
    latest.documents[0].cues[0].text = '远端新内容';
    api.getSessionSentences.mockResolvedValue(latest);
    const restored = render();
    await flushPromises();
    expect((restored.get('[data-testid="sentence-srt-text"]').element as HTMLTextAreaElement).value).toBe(text);
    expect(restored.get('[data-testid="sentence-save-conflict"]').text()).toContain('v2');
    expect(restored.get('[data-testid="sentence-save"]').attributes('disabled')).toBeUndefined();
    api.saveAssetSentences.mockResolvedValueOnce(sentenceDoc('A1', 3, [cue('a1', 0, 2, '刷新前保存文字')]));
    await restored.get('[data-testid="sentence-save"]').trigger('click');
    await flushPromises();
    const second = api.saveAssetSentences.mock.calls[1][2];
    expect(second).toEqual(first);
    expect(second.base_revision).toBe(2);
    expect(Object.isFrozen(second)).toBe(true);
  });
  it('刷新后远端句段版本变化时旧本地选句失效并提示重选', async () => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-cue-check-A1-a1"]').setValue(true);
    dispose(wrapper);
    const latest = documents();
    latest.documents[0].revision = 3;
    latest.selection_version = 'selection-3';
    api.getSessionSentences.mockResolvedValue(latest);
    const restored = render();
    await flushPromises();
    expect(restored.findAll('[data-testid="sentence-selected-item"]')).toHaveLength(0);
    expect(restored.get('[data-testid="sentence-status"]').text()).toContain('旧版句段');
    expect(restored.get('[data-testid="sentence-plan"]').attributes('disabled')).toBeDefined();
  });
  it('坏本地句段草稿保留原记录并提示，服务器句段仍可用', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'sentence', baseRevision: 0, baseline: '',
      content: { schema_version: 1, documents: 'broken' },
    });
    const wrapper = render();
    await flushPromises();
    expect(wrapper.get('[data-testid="sentence-storage-notice"]').text()).toContain('格式无法读取');
    expect(wrapper.find('[data-testid="sentence-storage-retry"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="sentence-storage-recover"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="sentence-documents"]').text()).toContain('第一句开场介绍');
    expect(readWorkspaceDraft('S1', 'sentence').draft).not.toBeNull();
  });
  it('刷新恢复原导入请求并沿用同一请求编号重放', async () => {
    store.snapshot.subtitle_draft = savedSubtitle();
    api.importSubtitle.mockRejectedValueOnce(new Error('导入响应超时'));
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="sentence-import-subtitle"]').trigger('click');
    await flushPromises();
    const first = api.importSubtitle.mock.calls[0][1];
    expect(Object.isFrozen(first)).toBe(true);
    dispose(wrapper);
    const restored = render();
    await flushPromises();
    await restored.get('[data-testid="sentence-import-subtitle"]').trigger('click');
    await flushPromises();
    const second = api.importSubtitle.mock.calls[1][1];
    expect(second).toEqual(first);
    expect(Object.isFrozen(second)).toBe(true);
  });
});
