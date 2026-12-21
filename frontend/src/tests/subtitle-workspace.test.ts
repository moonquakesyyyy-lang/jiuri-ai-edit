// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import SubtitleWorkspace from '../components/agent/SubtitleWorkspace.vue';
import type { SubtitleDraftDocument } from '../types/subtitle';
import { isSubmissionUncertain, toolResult, workspaceErrorMessage } from '../utils/workspace-errors';
import { readWorkspaceDraft, WORKSPACE_DRAFTS_KEY, writeWorkspaceDraft } from '../utils/workspace-drafts';

let store: { sessionId: string; snapshot: { session: { session_id: string }; subtitle_draft?: SubtitleDraftDocument | null;
  subtitle_transcription_latest?: { job_id: string; asset_id: string; state: string } | null;
  subtitle_transcription_pending?: { state: string; client_request_id: string; asset_id: string; message?: string } | null;
  manifest: { assets: { asset_id: string; name: string; path: string }[] } }; callTool: ReturnType<typeof vi.fn>; refresh: ReturnType<typeof vi.fn> };
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));
const wrappers: VueWrapper[] = [];
function document(revision = 1, text = '一起阅读', sid = 'S1'): SubtitleDraftDocument {
  return { document_id: `subtitle-${sid}`, session_id: sid, asset_id: 'A1', revision,
    cues: [{ cue_id: 'cue-1', start: 0, end: 2, text }], created_at: '', updated_at: '' };
}
function render(active = true) { const wrapper = mount(SubtitleWorkspace, { props: { active } }); wrappers.push(wrapper); return wrapper; }
function result(doc: SubtitleDraftDocument) { return { ok: true, result: { subtitle_draft: doc } }; }
function localContent(text = '本地未保存字幕', srtText = '') {
  return {
    cues: [{ cue_id: 'local-cue', start: 0, end: 2, text }],
    assetId: 'A1',
    srtText,
    pendingTranscription: null,
  };
}
function largeDocument(count = 2000, sid = 'S1'): SubtitleDraftDocument {
  return { ...document(1, '', sid), cues: Array.from({ length: count }, (_, index) => ({
    cue_id: `cue-${index + 1}`, start: index * 2, end: index * 2 + 1,
    text: `阅读内容第${index + 1}条`,
  })) };
}
beforeEach(() => {
  localStorage.clear();
  store = reactive({ sessionId: 'S1', snapshot: { session: { session_id: 'S1' }, subtitle_draft: null,
    manifest: { assets: [{ asset_id: 'A1', name: '阅读.mp4', path: '/reading.mp4' }, { asset_id: 'IMG', name: '封面.png', path: '/cover.png' }] } }, callTool: vi.fn(), refresh: vi.fn() });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected request')));
});
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  expect(fetch).not.toHaveBeenCalled(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks();
});

describe('字幕与精剪工作区', () => {
  it.each([null, undefined, '异常文本', 0])('非Error异常%s有提示且保守保留未知提交', async cause => {
    expect(isSubmissionUncertain(cause)).toBe(true);
    expect(workspaceErrorMessage(cause)).toBe(cause === '异常文本' ? cause : '操作未完成，请重试。');
    store.snapshot.subtitle_draft = document(); const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('保留输入');
    store.callTool.mockRejectedValueOnce(cause);
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-error"]').text()).toBe(workspaceErrorMessage(cause));
    expect(wrapper.get('[data-testid="subtitle-save"]').attributes('disabled')).toBeUndefined();
  });

  it('业务响应保留code/status/detail', () => {
    expect(() => toolResult({ ok: false, result: { code: 'E_SUBTITLE_SUBMIT_REJECTED',
      status: 422, message: '拒绝', detail: '内部诊断' } }, '失败')).toThrow(expect.objectContaining({
      code: 'E_SUBTITLE_SUBMIT_REJECTED', status: 422, detail: '内部诊断',
    }));
  });

  it.each(['E_SUBTITLE_SUBMIT_REJECTED', 'E_MEDIA_SOURCE_CHANGED', 'E_SUBTITLE_EXISTING_SRT'])(
    '明确业务拒绝%s解除提交锁定并使用新请求重试', async code => {
      const wrapper = render();
      await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
      await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
      store.callTool.mockResolvedValueOnce({ ok: false, result: { code, message: '拒绝', detail: 'C:/private/key' } });
      await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
      expect(wrapper.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(false);
      expect(wrapper.get('[data-testid="subtitle-transcribe"]').attributes('disabled')).toBeUndefined();
      const previousId = store.callTool.mock.calls[0][1].client_request_id;
      store.callTool.mockResolvedValueOnce({ ok: true, result: { job_id: 'J1', state: 'succeeded', asset_id: 'A1' } });
      await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
      expect(store.callTool.mock.calls[1][1].client_request_id).not.toBe(previousId);
      expect(wrapper.text()).not.toContain('C:/private/key');
    }
  );

  it.each(['E_SUBTITLE_SUBMIT_UNKNOWN', 'E_SUBTITLE_SUBMITTING', 'E_TOOL_FAILED', 'NETWORK_ERROR'])(
    '不确定错误%s保持恢复入口且不重提', async code => {
      const wrapper = render();
      await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
      await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
      if (code === 'NETWORK_ERROR') store.callTool.mockRejectedValueOnce(Object.assign(new Error('网络中断'), { code, status: 0 }));
      else store.callTool.mockResolvedValueOnce({ ok: false, result: { code, message: '失败' } });
      await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
      expect(wrapper.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(true);
      await wrapper.get('[data-testid="subtitle-recover-submission"]').trigger('click'); await flushPromises();
      expect(wrapper.get('[data-testid="subtitle-transcribe"]').attributes('disabled')).toBeDefined();
      expect(store.callTool).toHaveBeenCalledTimes(1);
      store.refresh.mockImplementation(async () => { store.snapshot.subtitle_transcription_latest = { job_id: 'J1', asset_id: 'A1', state: 'unknown' }; });
      await wrapper.get('[data-testid="subtitle-recover-submission"]').trigger('click'); await flushPromises();
      expect(wrapper.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(false);
    }
  );

  it.each(['E_MEDIA_SOURCE_UNVERIFIED', 'E_MEDIA_SOURCE_CHANGED', 'E_MEDIA_SOURCE_BINDING', 'E_SUBTITLE_SOURCE_UNVERIFIED'])(
    '来源错误%s固定提示不泄露原错误，编辑保持可保存', async code => {
      store.snapshot.subtitle_draft = document(); const wrapper = render();
      await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('本地修改');
      store.callTool.mockRejectedValueOnce(Object.assign(new Error('C:/private/secret'), { code, status: 422, detail: 'token=secret' }));
      await wrapper.get('[data-testid="subtitle-save"]').trigger('click'); await flushPromises();
      expect(wrapper.get('[data-testid="subtitle-error"]').text()).toContain('重新转写');
      expect(wrapper.text()).not.toContain('private'); expect(wrapper.text()).not.toContain('secret');
      expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '本地修改');
      expect(wrapper.get('[data-testid="subtitle-save"]').attributes('disabled')).toBeUndefined();
    }
  );

  it('2000条字幕渲染节点基准', async () => {
    store.snapshot.subtitle_draft = largeDocument();
    const started = performance.now();
    const wrapper = render();
    await nextTick();
    const rows = wrapper.findAll('[data-testid="subtitle-cue"]');
    console.info(JSON.stringify({ cues: 2000, renderedRows: rows.length,
      editorFields: wrapper.findAll('[data-testid="subtitle-cue"] input, [data-testid="subtitle-cue"] textarea').length,
      mountMs: Math.round(performance.now() - started) }));
    expect(rows).toHaveLength(50);
    expect(wrapper.findAll('[data-testid="subtitle-cue"] input, [data-testid="subtitle-cue"] textarea')).toHaveLength(150);
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('1 / 40 页');
    expect(wrapper.get('[data-testid="subtitle-prev-page"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="subtitle-page"]').setValue('40');
    expect(wrapper.findAll('[data-testid="subtitle-cue"]')).toHaveLength(50);
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('1951–2000 / 2000 条');
    expect(wrapper.get('[data-testid="subtitle-next-page"]').attributes('disabled')).toBeDefined();
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('2000条跨页编辑时间和文字后整稿保存，保留页码与其余字幕', async () => {
    const original = largeDocument();
    store.snapshot.subtitle_draft = original;
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('第一页已修改');
    await wrapper.get('[data-testid="subtitle-next-page"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-cue"] strong').text()).toBe('字幕 51');
    await wrapper.get('[data-testid="subtitle-cue-start"]').setValue(100.25);
    await wrapper.get('[data-testid="subtitle-page"]').setValue('40');
    await wrapper.findAll('[data-testid="subtitle-cue-text"]')[49].setValue('最后一页已修改');
    await wrapper.get('[data-testid="subtitle-page"]').setValue('1');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '第一页已修改');
    await wrapper.get('[data-testid="subtitle-page"]').setValue('40');
    expect(wrapper.findAll('[data-testid="subtitle-cue-text"]')[49].element).toHaveProperty('value', '最后一页已修改');
    store.callTool.mockImplementation(async (_name, payload) => result({ ...original, revision: 2, cues: payload.cues }));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    const expected = largeDocument().cues;
    expected[0].text = '第一页已修改';
    expected[50].start = 100.25;
    expected[1999].text = '最后一页已修改';
    expect(store.callTool).toHaveBeenCalledWith('save_subtitle_draft', expect.objectContaining({
      asset_id: 'A1', base_revision: 1, cues: expected,
    }));
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('40 / 40 页');
    expect(wrapper.find('[data-testid="subtitle-unsaved"]').exists()).toBe(false);
  });

  it('跨页重复提示定位目标字幕并保持播放事件的素材与时间', async () => {
    const source = largeDocument();
    source.cues[1999].text = source.cues[0].text;
    store.snapshot.subtitle_draft = source;
    const wrapper = render();
    expect(wrapper.get('[data-testid="subtitle-duplicate-group"]').text()).toContain('字幕 1、2000');
    await wrapper.findAll('[data-testid="subtitle-duplicate-locate"]')[1].trigger('click');
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('40 / 40 页');
    expect(wrapper.get('.subtitle-cue-located strong').text()).toBe('字幕 2000');
    expect(wrapper.emitted('preview-position')).toEqual([['A1', 3998]]);
    await wrapper.get('[data-testid="subtitle-locate"]').trigger('click');
    expect(wrapper.emitted('preview-position')?.[1]).toEqual(['A1', 3900]);
    await wrapper.findAll('[data-testid="subtitle-cue-text"]')[49].setValue('新的独立字幕内容');
    expect(wrapper.findAll('[data-testid="subtitle-duplicate-group"]')).toHaveLength(0);
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('后页删除使用全局序号，删空末页回退，撤销恢复原页', async () => {
    store.snapshot.subtitle_draft = largeDocument(51);
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-next-page"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-cue"] strong').text()).toBe('字幕 51');
    await wrapper.get('[data-testid="subtitle-cue"] .subtitle-cue-heading button').trigger('click');
    expect(wrapper.find('[data-testid="subtitle-pagination"]').exists()).toBe(false);
    expect(wrapper.findAll('[data-testid="subtitle-cue"]')).toHaveLength(50);
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '阅读内容第1条');
    await wrapper.get('[data-testid="subtitle-undo"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('2 / 2 页');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '阅读内容第51条');
    await wrapper.get('[data-testid="subtitle-add-cue"]').trigger('click');
    expect(wrapper.findAll('[data-testid="subtitle-cue"]')).toHaveLength(2);
    await wrapper.get('[data-testid="subtitle-undo"]').trigger('click');
    expect(wrapper.findAll('[data-testid="subtitle-cue"]')).toHaveLength(1);
  });

  it('新增字幕自动进入末页，跨页撤销恢复编辑前内容及页码', async () => {
    store.snapshot.subtitle_draft = largeDocument(100);
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-add-cue"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('3 / 3 页');
    expect(wrapper.get('[data-testid="subtitle-cue"] strong').text()).toBe('字幕 101');
    await wrapper.get('[data-testid="subtitle-undo"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('1 / 2 页');
    await wrapper.get('[data-testid="subtitle-next-page"]').trigger('click');
    await wrapper.get('[data-testid="subtitle-cue-text"]').trigger('focus');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('编辑后');
    await wrapper.get('[data-testid="subtitle-prev-page"]').trigger('click');
    await wrapper.get('[data-testid="subtitle-undo"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('2 / 2 页');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '阅读内容第51条');
  });

  it('非当前页无效时间阻止保存，失败后跨页编辑仍保留', async () => {
    store.snapshot.subtitle_draft = largeDocument(100);
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-start"]').setValue('');
    await wrapper.get('[data-testid="subtitle-next-page"]').trigger('click');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('第二页未保存');
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="subtitle-error"]').text()).toContain('有效字幕区间');
    await wrapper.get('[data-testid="subtitle-prev-page"]').trigger('click');
    await wrapper.get('[data-testid="subtitle-cue-start"]').setValue(0);
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('第一页未保存');
    store.callTool.mockRejectedValueOnce(new Error('保存冲突'));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '第一页未保存');
    await wrapper.get('[data-testid="subtitle-next-page"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '第二页未保存');
    expect(wrapper.get('[data-testid="subtitle-export-srt"]').attributes('disabled')).toBeDefined();
  });

  it('会话切换保留各自页码和跨页脏稿，迟到保存不覆盖新会话', async () => {
    store.snapshot.subtitle_draft = largeDocument();
    const original = store.snapshot;
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('S1首页修改');
    await wrapper.get('[data-testid="subtitle-page"]').setValue('40');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('S1末页修改');
    let finish!: (value: unknown) => void;
    store.callTool.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    store.sessionId = 'S2';
    store.snapshot = { session: { session_id: 'S2' }, subtitle_draft: largeDocument(60, 'S2'), manifest: { assets: [] } };
    await nextTick();
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('1 / 2 页');
    finish(result(document(2, '旧会话响应')));
    await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '阅读内容第1条');
    store.sessionId = 'S1'; store.snapshot = original;
    await nextTick();
    expect(wrapper.get('[data-testid="subtitle-page-info"]').text()).toContain('40 / 40 页');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', 'S1末页修改');
    await wrapper.get('[data-testid="subtitle-page"]').setValue('1');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', 'S1首页修改');
  });

  it.each(['reload', 'import'])('后页%s较短字幕后重置页码', async action => {
    store.snapshot.subtitle_draft = largeDocument(100);
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-next-page"]').trigger('click');
    store.callTool.mockResolvedValueOnce(result(document(2, '替换后字幕')));
    if (action === 'import') {
      await wrapper.get('[data-testid="subtitle-srt-text"]').setValue('1\n00:00:00,000 --> 00:00:02,000\n替换后字幕');
      await wrapper.get('[data-testid="subtitle-import-text"]').trigger('click');
    } else await wrapper.get('[data-testid="subtitle-reload"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="subtitle-pagination"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="subtitle-cue"] strong').text()).toBe('字幕 1');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '替换后字幕');
  });

  it('仅选择当前视频，首次下载确认默认关闭，提交本地识别参数', async () => {
    const wrapper = render();
    expect(wrapper.get('[data-testid="subtitle-asset"]').findAll('option').map(option => option.attributes('value'))).toEqual(['', 'A1']);
    expect(wrapper.get('[data-testid="subtitle-allow-download"]').element).toHaveProperty('checked', false);
    await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    expect(wrapper.get('[data-testid="subtitle-transcribe"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockResolvedValue({ ok: true, result: { job_id: 'J1', state: 'queued', asset_id: 'A1' } });
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('start_subtitle_transcription', expect.objectContaining({ asset_id: 'A1',
      language: 'zh', model_size: 'base', allow_model_download: true, client_request_id: expect.any(String) }));
    expect(wrapper.get('[data-testid="subtitle-job"]').text()).toContain('排队中');
  });

  it('停止自动等待保留作业，手动查询并导入识别结果', async () => {
    const wrapper = render(); await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockResolvedValueOnce({ ok: true, result: { job_id: 'J1', state: 'running', asset_id: 'A1' } });
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    await wrapper.get('[data-testid="subtitle-stop-waiting"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-status"]').text()).toContain('识别作业继续运行');
    expect(store.callTool).toHaveBeenCalledTimes(1);
    store.callTool.mockResolvedValueOnce({ ok: true, result: { job_id: 'J1', state: 'succeeded', srt_available: true } });
    await wrapper.get('[data-testid="subtitle-observe"]').trigger('click'); await flushPromises();
    store.callTool.mockResolvedValueOnce(result(document()));
    await wrapper.get('[data-testid="subtitle-import-job"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('import_subtitle_transcription', expect.objectContaining({ job_id: 'J1', artifact_index: 0, base_revision: 0 }));
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '一起阅读');
  });

  it('手工SRT导入后编辑时间文字并保存基础版本', async () => {
    const wrapper = render(); await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    const text = '1\n00:00:00,000 --> 00:00:02,000\n一起阅读';
    await wrapper.get('[data-testid="subtitle-srt-text"]').setValue(text);
    store.callTool.mockResolvedValueOnce(result(document()));
    await wrapper.get('[data-testid="subtitle-import-text"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('import_subtitle_text', expect.objectContaining({ asset_id: 'A1', text, base_revision: 0 }));
    await wrapper.get('[data-testid="subtitle-cue-start"]').setValue(0.5);
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('睡前一起阅读');
    store.callTool.mockResolvedValueOnce(result(document(2, '睡前一起阅读')));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('save_subtitle_draft', expect.objectContaining({ base_revision: 1,
      cues: [{ cue_id: 'cue-1', start: 0.5, end: 2, text: '睡前一起阅读' }] }));
  });

  it('新增删除与一层撤销，定位显示准确时间', async () => {
    store.snapshot.subtitle_draft = document(); const wrapper = render();
    await wrapper.get('[data-testid="subtitle-add-cue"]').trigger('click');
    expect(wrapper.findAll('[data-testid="subtitle-cue"]')).toHaveLength(2);
    await wrapper.get('[data-testid="subtitle-undo"]').trigger('click');
    expect(wrapper.findAll('[data-testid="subtitle-cue"]')).toHaveLength(1);
    await wrapper.get('[data-testid="subtitle-locate"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-position"]').text()).toContain('00:00.000');
    expect(wrapper.emitted('preview-position')).toEqual([['A1', 0]]);
    await wrapper.get('[data-testid="subtitle-cue"] .subtitle-cue-heading button').trigger('click');
    await wrapper.get('[data-testid="subtitle-undo"]').trigger('click');
    expect(wrapper.findAll('[data-testid="subtitle-cue"]')).toHaveLength(1);
  });

  it('干净草稿随快照恢复，脏稿新版本保留输入且冲突后可重载', async () => {
    store.snapshot.subtitle_draft = document(); const wrapper = render();
    store.snapshot.subtitle_draft = document(2, '服务器版本2'); await nextTick();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '服务器版本2');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('本窗口输入');
    store.snapshot.subtitle_draft = document(3, '服务器版本3'); await nextTick();
    expect(wrapper.get('[data-testid="subtitle-new-version"]').text()).toContain('v3');
    store.callTool.mockRejectedValueOnce(new Error('字幕版本已更新，请重载'));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-error"]').text()).toContain('字幕版本已更新');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '本窗口输入');
    store.callTool.mockResolvedValueOnce(result(document(3, '服务器版本3')));
    await wrapper.get('[data-testid="subtitle-reload"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '服务器版本3');
  });

  it('会话切换隔离编辑，异步旧会话结果丢弃', async () => {
    store.snapshot.subtitle_draft = document(); let finish!: (value: unknown) => void;
    const wrapper = render(); await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('S1未保存');
    store.callTool.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    store.sessionId = 'S2'; store.snapshot = { session: { session_id: 'S2' }, subtitle_draft: document(5, 'S2字幕', 'S2'), manifest: { assets: [] } }; await nextTick();
    finish(result(document(2, '旧返回'))); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', 'S2字幕');
    store.sessionId = 'S1'; store.snapshot = { session: { session_id: 'S1' }, subtitle_draft: document(), manifest: { assets: [] } }; await nextTick();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', 'S1未保存');
  });

  it('导出已保存版本显示任务并通知父页面，脏稿禁止导出', async () => {
    store.snapshot.subtitle_draft = document(4); const wrapper = render();
    store.callTool.mockResolvedValue({ ok: true, result: { task_id: 'T-srt' } });
    await wrapper.get('[data-testid="subtitle-export-srt"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('export_subtitle', expect.objectContaining({ revision: 4, format: 'srt' }));
    expect(wrapper.emitted('export-result')).toEqual([['T-srt']]);
    expect(wrapper.get('[data-testid="subtitle-export-task"]').text()).toContain('T-srt');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('新修改');
    expect(wrapper.get('[data-testid="subtitle-export-video"]').attributes('disabled')).toBeDefined();
  });

  it('隐藏面板暂停自动轮询，恢复后查询，停止等待后不再自动查询', async () => {
    vi.useFakeTimers(); const wrapper = render(false);
    await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockResolvedValue({ ok: true, result: { job_id: 'J1', state: 'running', asset_id: 'A1' } });
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    await vi.advanceTimersByTimeAsync(3100); expect(store.callTool).toHaveBeenCalledTimes(1);
    await wrapper.setProps({ active: true }); await vi.advanceTimersByTimeAsync(1600); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('observe_subtitle_transcription', { job_id: 'J1' });
    await wrapper.get('[data-testid="subtitle-stop-waiting"]').trigger('click'); const calls = store.callTool.mock.calls.length;
    await vi.advanceTimersByTimeAsync(3100); expect(store.callTool).toHaveBeenCalledTimes(calls);
  });

  it('空白时间停止保存，显式起点0允许提交', async () => {
    store.snapshot.subtitle_draft = document(); const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-start"]').setValue('');
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-error"]').text()).toContain('有效字幕区间');
    expect(store.callTool).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="subtitle-cue-start"]').setValue(0);
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('修改字幕');
    store.callTool.mockResolvedValue(result(document(2, '修改字幕')));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click'); await flushPromises();
    expect(store.callTool.mock.calls[0][1].cues[0].start).toBe(0);
  });

  it('文字编辑可撤销到编辑前，异会话文档返回时保留输入', async () => {
    store.snapshot.subtitle_draft = document(); const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-text"]').trigger('focus');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('新文字');
    await wrapper.get('[data-testid="subtitle-undo"]').trigger('click');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '一起阅读');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('当前输入');
    store.callTool.mockResolvedValue(result(document(2, '另一会话', 'S-other')));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-error"]').text()).toContain('当前会话不一致');
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '当前输入');
  });

  it('刷新从持久作业标识恢复，等待用户手动查询且不重提', async () => {
    vi.useFakeTimers();
    store.snapshot.subtitle_transcription_latest = { job_id: 'J-saved', asset_id: 'A1', state: 'unknown' };
    const wrapper = render();
    expect(wrapper.get('[data-testid="subtitle-job"]').text()).toContain('J-saved');
    await vi.advanceTimersByTimeAsync(3100); expect(store.callTool).not.toHaveBeenCalled();
    store.callTool.mockResolvedValue({ ok: true, result: { job_id: 'J-saved', state: 'succeeded', srt_available: true } });
    await wrapper.get('[data-testid="subtitle-observe"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('observe_subtitle_transcription', { job_id: 'J-saved' });
    store.snapshot.subtitle_transcription_latest = { job_id: 'J-other', asset_id: 'A1', state: 'unknown' }; await nextTick();
    expect(wrapper.get('[data-testid="subtitle-job"]').text()).toContain('J-saved');
  });

  it('导出摘要要求对话确认，回传父页面且不伪造任务', async () => {
    store.snapshot.subtitle_draft = document(); const wrapper = render();
    store.callTool.mockResolvedValue({ ok: true, result: { requires_confirmation: true, confirmation: { confirmation_id: 'C1' } } });
    await wrapper.get('[data-testid="subtitle-export-video"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-status"]').text()).toContain('请在对话中确认执行');
    expect(wrapper.emitted('confirm-export')).toEqual([[]]);
    expect(wrapper.emitted('export-result')).toBeUndefined();
  });

  it('SRT替换脏稿需显式确认，已保存字幕锁定素材', async () => {
    store.snapshot.subtitle_draft = document(); const wrapper = render();
    expect(wrapper.get('[data-testid="subtitle-asset"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('未保存输入');
    await wrapper.get('[data-testid="subtitle-srt-text"]').setValue('1\n00:00:00,000 --> 00:00:01,000\n替换内容');
    await wrapper.get('[data-testid="subtitle-import-text"]').trigger('click'); await flushPromises();
    expect(store.callTool).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '未保存输入');
    await wrapper.get('[data-testid="subtitle-replace-unsaved"]').setValue(true);
    store.callTool.mockResolvedValue(result(document(2, '替换内容')));
    await wrapper.get('[data-testid="subtitle-import-text"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '替换内容');
  });

  it('提交结果未知锁定后续提交，恢复原作业后解除锁定', async () => {
    const wrapper = render(); await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockRejectedValue(Object.assign(new Error('提交未知'), { code: 'E_SUBTITLE_SUBMIT_UNKNOWN', status: 422 }));
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-submit-unknown"]').text()).toContain('提交结果待核对');
    expect(wrapper.get('[data-testid="subtitle-transcribe"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); expect(store.callTool).toHaveBeenCalledTimes(1);
    store.refresh.mockImplementation(async () => { store.snapshot.subtitle_transcription_latest = { job_id: 'J-recovered', asset_id: 'A1', state: 'unknown' }; });
    await wrapper.get('[data-testid="subtitle-recover-submission"]').trigger('click'); await flushPromises();
    expect(wrapper.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="subtitle-job"]').text()).toContain('J-recovered');
  });

  it('刷新恢复待核对提交后不发新请求，跨会话隔离并保留未知请求', async () => {
    store.snapshot.subtitle_transcription_pending = { state: 'unknown', client_request_id: 'REQ-persisted', asset_id: 'A1' };
    const original = store.snapshot; const wrapper = render();
    await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); expect(store.callTool).not.toHaveBeenCalled();
    store.sessionId = 'S2'; store.snapshot = { session: { session_id: 'S2' }, manifest: { assets: [] } }; await nextTick();
    expect(wrapper.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(false);
    store.sessionId = 'S1'; store.snapshot = original; await nextTick();
    expect(wrapper.get('[data-testid="subtitle-submit-unknown"]').text()).toContain('提交结果待核对');
  });

  it('确定未提交的参数错误允许修改参数后重试', async () => {
    const wrapper = render(); await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockRejectedValueOnce(Object.assign(new Error('模型参数不正确'), { status: 400, code: 'E_SUBTITLE_MODEL' }));
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    expect(wrapper.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(false);
    const firstId = store.callTool.mock.calls[0][1].client_request_id;
    await wrapper.get('[data-testid="subtitle-model"]').setValue('tiny');
    store.callTool.mockResolvedValueOnce({ ok: true, result: { job_id: 'J2', state: 'running', asset_id: 'A1' } });
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    expect(store.callTool.mock.calls[1][1].model_size).toBe('tiny');
    expect(store.callTool.mock.calls[1][1].client_request_id).not.toBe(firstId);
  });

  it('识别中断为终态，停止自动等待', async () => {
    vi.useFakeTimers(); const wrapper = render(); await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockResolvedValueOnce({ ok: true, result: { job_id: 'J1', state: 'running', asset_id: 'A1' } });
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    store.callTool.mockResolvedValue({ ok: true, result: { job_id: 'J1', state: 'interrupted' } });
    await wrapper.get('[data-testid="subtitle-observe"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-job"]').text()).toContain('识别中断');
    expect(wrapper.find('[data-testid="subtitle-resume-waiting"]').exists()).toBe(false);
    const calls = store.callTool.mock.calls.length; await vi.advanceTimersByTimeAsync(3100);
    expect(store.callTool).toHaveBeenCalledTimes(calls);
  });

  it.each([
    ['E_SUBTITLE_EXISTING_SRT', '当前素材已有SRT字幕，请直接导入'],
    ['E_SUBTITLE_ASSET_SCOPE', '素材不属于当前会话'],
  ])('明确409错误%s保留提示并解除提交锁定', async (code, message) => {
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-asset"]').setValue('A1');
    await wrapper.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockRejectedValueOnce(Object.assign(new Error(message), { status: 409, code }));
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-error"]').text()).toBe(message);
    expect(wrapper.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="subtitle-transcribe"]').attributes('disabled')).toBeUndefined();
    const priorId = store.callTool.mock.calls[0][1].client_request_id;
    store.callTool.mockResolvedValueOnce({ ok: true, result: { job_id: 'J-retry', state: 'running', asset_id: 'A1' } });
    await wrapper.get('[data-testid="subtitle-transcribe"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledTimes(2);
    expect(store.callTool.mock.calls[1][1].client_request_id).not.toBe(priorId);
  });

  it('刷新时快照未到仍保留旧 revision 与基线，后到新版本不覆盖本地稿', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'subtitle', documentId: 'A1', baseRevision: 2,
      baseline: JSON.stringify({ cues: [{ cue_id: 'old-cue', start: 0, end: 1, text: '旧基线字幕' }], assetId: 'A1' }),
      content: localContent('本地未保存字幕', '1\n00:00:00,000 --> 00:00:02,000\n待导入SRT'),
      pendingRequest: null,
    });
    store.snapshot = { session: { session_id: 'S1' }, subtitle_draft: null,
      manifest: { assets: [{ asset_id: 'A1', name: '阅读.mp4', path: '/reading.mp4' }] } };
    const wrapper = render();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '本地未保存字幕');
    expect(wrapper.get('[data-testid="subtitle-srt-text"]').element).toHaveProperty('value', expect.stringContaining('待导入SRT'));
    expect(wrapper.text()).toContain('字幕 v2');
    expect(wrapper.find('[data-testid="subtitle-unsaved"]').exists()).toBe(true);

    store.snapshot.subtitle_draft = document(4, '服务器v4');
    await nextTick();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '本地未保存字幕');
    expect(wrapper.get('[data-testid="subtitle-new-version"]').text()).toContain('v4');

    store.callTool.mockRejectedValueOnce(new Error('字幕版本已更新，请重载'));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('save_subtitle_draft', expect.objectContaining({
      base_revision: 2,
      cues: [expect.objectContaining({ text: '本地未保存字幕' })],
    }));
    const saved = readWorkspaceDraft<ReturnType<typeof localContent>>('S1', 'subtitle').draft;
    expect(saved?.baseRevision).toBe(2);
    expect(saved?.baseline).toContain('旧基线字幕');
  });

  it('失败保存请求 id 在 S1/S2 会话间隔离，返回 S1 后复用原 id', async () => {
    store.snapshot.subtitle_draft = document(1, '原始字幕');
    const original = store.snapshot;
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('同一待保存内容');
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    const firstId = store.callTool.mock.calls[0][1].client_request_id as string;

    store.sessionId = 'S2';
    store.snapshot = { session: { session_id: 'S2' }, subtitle_draft: document(1, '原始字幕', 'S2'),
      manifest: { assets: [{ asset_id: 'A1', name: '阅读.mp4', path: '/reading.mp4' }] } };
    await nextTick();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('同一待保存内容');
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    const secondId = store.callTool.mock.calls[1][1].client_request_id as string;
    expect(secondId).not.toBe(firstId);

    store.sessionId = 'S1';
    store.snapshot = original;
    await nextTick();
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls[2][1].client_request_id).toBe(firstId);
  });

  it('失败保存请求刷新后保持 client_request_id', async () => {
    store.snapshot.subtitle_draft = document();
    const first = render();
    await first.get('[data-testid="subtitle-cue-text"]').setValue('刷新后重试字幕');
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await first.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    const firstId = store.callTool.mock.calls[0][1].client_request_id as string;
    first.unmount();
    wrappers.splice(0);

    const restored = render();
    expect(restored.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '刷新后重试字幕');
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await restored.get('[data-testid="subtitle-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls[1][1].client_request_id).toBe(firstId);
  });

  it('坏本地基线不崩溃并保留本地字幕与旧 revision', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'subtitle', documentId: 'A1', baseRevision: 5,
      baseline: '{', content: localContent('坏基线本地字幕'), pendingRequest: null,
    });
    const wrapper = render();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '坏基线本地字幕');
    expect(wrapper.text()).toContain('字幕 v5');
    expect(wrapper.find('[data-testid="subtitle-error"]').exists()).toBe(false);
  });

  it('坏本地内容回退服务器字幕且不崩溃', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'subtitle', documentId: 'A1', baseRevision: 7,
      baseline: '{', content: { cues: 'broken', assetId: 'A1', srtText: '坏记录', pendingTranscription: null },
      pendingRequest: null,
    });
    store.snapshot.subtitle_draft = document(2, '服务器字幕');
    const wrapper = render();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '服务器字幕');
    expect(wrapper.find('[data-testid="subtitle-error"]').exists()).toBe(false);
  });

  it('未导入的 SRT 文本在没有字幕修改时也持久化恢复', async () => {
    store.snapshot.subtitle_draft = document();
    const first = render();
    const srt = '1\n00:00:00,000 --> 00:00:02,000\n尚未导入的字幕';
    await first.get('[data-testid="subtitle-srt-text"]').setValue(srt);
    expect(first.find('[data-testid="subtitle-unsaved"]').exists()).toBe(false);
    expect(readWorkspaceDraft<ReturnType<typeof localContent>>('S1', 'subtitle').draft?.content.srtText).toBe(srt);
    first.unmount();
    wrappers.splice(0);

    const restored = render();
    expect(restored.get('[data-testid="subtitle-srt-text"]').element).toHaveProperty('value', srt);
  });

  it('待核对转录请求刷新后仍锁定提交并显示恢复入口', async () => {
    store.snapshot.subtitle_draft = document();
    const first = render();
    await first.get('[data-testid="subtitle-allow-download"]').setValue(true);
    store.callTool.mockRejectedValueOnce(Object.assign(new Error('提交未知'), {
      code: 'E_SUBTITLE_SUBMIT_UNKNOWN', status: 422,
    }));
    await first.get('[data-testid="subtitle-transcribe"]').trigger('click');
    await flushPromises();
    expect(first.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(true);
    first.unmount();
    wrappers.splice(0);

    const restored = render();
    expect(restored.find('[data-testid="subtitle-submit-unknown"]').exists()).toBe(true);
    expect(restored.get('[data-testid="subtitle-transcribe"]').attributes('disabled')).toBeDefined();
    expect(store.callTool).toHaveBeenCalledTimes(1);
  });

  it('迟到保存结果不覆盖保存期间的新编辑', async () => {
    store.snapshot.subtitle_draft = document();
    let finish!: (value: unknown) => void;
    let submittedText = '';
    store.callTool.mockImplementation(async (_name, payload) => {
      submittedText = payload.cues[0].text;
      return new Promise(resolve => { finish = resolve; });
    });
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('提交时文字');
    await wrapper.get('[data-testid="subtitle-save"]').trigger('click');
    await nextTick();
    expect(submittedText).toBe('提交时文字');
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('保存中继续输入');
    finish(result(document(2, submittedText)));
    await flushPromises();
    expect(wrapper.get('[data-testid="subtitle-cue-text"]').element).toHaveProperty('value', '保存中继续输入');
    expect(wrapper.find('[data-testid="subtitle-unsaved"]').exists()).toBe(true);
    expect(wrapper.text()).toContain('字幕 v2');
    const saved = readWorkspaceDraft<ReturnType<typeof localContent>>('S1', 'subtitle').draft;
    expect(saved?.baseRevision).toBe(2);
    expect(saved?.content.cues[0].text).toBe('保存中继续输入');
  });

  it('unified 写入失败显示恢复入口，重试后保存字幕草稿', async () => {
    store.snapshot.subtitle_draft = document();
    const originalSetItem = localStorage.setItem.bind(localStorage);
    const setItem = vi.spyOn(localStorage, 'setItem').mockImplementation((key, value) => {
      if (key === WORKSPACE_DRAFTS_KEY) throw new Error('quota exceeded');
      originalSetItem(key, value);
    });
    const wrapper = render();
    await wrapper.get('[data-testid="subtitle-cue-text"]').setValue('恢复入口重试字幕');
    expect(wrapper.find('[data-testid="subtitle-storage-retry"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="subtitle-storage-notice"]').text()).toContain('quota exceeded');
    expect(readWorkspaceDraft('S1', 'subtitle').draft).toBeNull();

    setItem.mockRestore();
    await wrapper.get('[data-testid="subtitle-storage-retry"]').trigger('click');
    await nextTick();
    expect(readWorkspaceDraft<ReturnType<typeof localContent>>('S1', 'subtitle').draft?.content.cues[0].text)
      .toBe('恢复入口重试字幕');
    expect(wrapper.find('[data-testid="subtitle-storage-notice"]').exists()).toBe(false);
  });
});
