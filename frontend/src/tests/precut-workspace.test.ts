// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import PrecutWorkspace from '../components/agent/PrecutWorkspace.vue';
import type { PrecutDocument } from '../types/precut';
import { readWorkspaceDraft, writeWorkspaceDraft } from '../utils/workspace-drafts';

let store: any;
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));
const wrappers: VueWrapper[] = [];
const response = (result: any) => ({ ok: true, result });
function document(revision = 1, decision: 'pending' | 'accept' | 'reject' = 'pending', sid = 'S1'): PrecutDocument {
  return { document_id: `P-${sid}`, session_id: sid, asset_id: 'A1', revision, source_fingerprint: { path: '/reading.mp4', size_bytes: 1000, mtime_ns: 1 }, source_duration: 10,
    detector: { name: 'ffmpeg-silencedetect', noise_db: -35, min_silence: .4, padding_seconds: .1 },
    candidates: [{ candidate_id: 'C1', detected_start: 2, detected_end: 3, start: 2.1, end: 2.9, duration: .8, reason: 'silence', decision }], created_at: '', updated_at: '' };
}
function mapping(review = false, removed = false) {
  return { revision: 1, subtitle_revision: 2, asset_id: 'A1', duration_seconds: 9.2,
    keep_ranges: [], cut_ranges: [], removed_cue_ids: removed ? ['removed-1'] : [],
    subtitle_review: { review_required: review, duration_seconds: 9.2, cues: [
      { cue_id: 'Q1', start: 0, end: 1, text: '一起阅读', original_cue_id: 'O1', needs_review: review },
      { cue_id: 'Q2', start: 1, end: 2, text: '发现世界', original_cue_id: 'O2', needs_review: review },
    ] } };
}
function snapshot(sid = 'S1', draft: PrecutDocument | null = null) {
  return { session: { session_id: sid, plan_revision: 0 }, plan: null,
    precut_draft: draft, subtitle_draft: { revision: 2 }, manifest: { assets: [{ asset_id: 'A1', name: '阅读.mp4' }, { asset_id: 'IMG', name: '封面.png' }] } };
}
function render() { const wrapper = mount(PrecutWorkspace); wrappers.push(wrapper); return wrapper; }
function dispose(wrapper: VueWrapper) {
  wrapper.unmount();
  const index = wrappers.indexOf(wrapper);
  if (index >= 0) wrappers.splice(index, 1);
}
async function preview(wrapper: VueWrapper, value = mapping()) {
  store.callTool.mockResolvedValueOnce(response(value)); await wrapper.get('[data-testid="precut-preview-mapping"]').trigger('click'); await flushPromises();
}
beforeEach(() => {
  localStorage.clear();
  store = reactive({ sessionId: 'S1', snapshot: snapshot(), callTool: vi.fn() });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected request')));
});
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()); expect(fetch).not.toHaveBeenCalled(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('真人精剪工作区', () => {
  it.each(['matched', 'cue_id', 'original_cue_id', 'start', 'end'])(
    '来源错误后重新检测再映射，仅完全匹配编辑回填：%s', async change => {
      store.snapshot = snapshot('S1', document()); const wrapper = render();
      await preview(wrapper, mapping(true));
      await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('原用户编辑');
      await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
      await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
      store.callTool.mockResolvedValueOnce({ ok: false, result: { code: 'E_PRECUT_SOURCE_UNVERIFIED' } });
      await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
      store.callTool.mockResolvedValueOnce(response({ precut_draft: document(2) }));
      await wrapper.get('[data-testid="precut-detect"]').trigger('click'); await flushPromises();
      expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '原用户编辑');
      expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
      const updated = { ...mapping(true), revision: 2 };
      if (change === 'cue_id') updated.subtitle_review.cues[0].cue_id = 'Q-new';
      if (change === 'original_cue_id') updated.subtitle_review.cues[0].original_cue_id = 'O-new';
      if (change === 'start') updated.subtitle_review.cues[0].start = .1;
      if (change === 'end') updated.subtitle_review.cues[0].end = .9;
      await preview(wrapper, updated);
      const cueId = updated.subtitle_review.cues[0].cue_id;
      const expected = change === 'matched' ? '原用户编辑' : '一起阅读';
      expect(wrapper.get(`[data-testid="precut-cue-text-${cueId}"]`).element).toHaveProperty('value', expected);
      expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
      await wrapper.get(`[data-testid="precut-cue-check-${cueId}"]`).setValue(true);
      await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
      store.callTool.mockResolvedValueOnce(response({ ready: true, plan: { session_id: 'S1' } }));
      await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
      expect(store.callTool.mock.calls.at(-1)[1].reviewed_cues[0].text).toBe(expected);
    }
  );

  it.each([null, '普通异常'])('非Error异常%s不会卡住检测按钮', async cause => {
    store.snapshot = snapshot('S1', document()); const wrapper = render();
    store.callTool.mockRejectedValueOnce(cause);
    await wrapper.get('[data-testid="precut-detect"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="precut-error"]').text()).toBe(cause || '操作未完成，请重试。');
    expect(wrapper.get('fieldset').attributes('disabled')).toBeUndefined();
  });

  it.each(['E_PRECUT_SOURCE_UNVERIFIED', 'E_PRECUT_SOURCE_CHANGED', 'E_PRECUT_INPUT_CHANGED', 'E_MEDIA_SOURCE_UNVERIFIED', 'E_MEDIA_SOURCE_TIMEOUT'])(
    '来源失败%s清映射、保留文字，重新映射核对后可提交', async code => {
      store.snapshot = snapshot('S1', document()); const wrapper = render();
      await preview(wrapper, mapping(true));
      await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('用户核对后的文字');
      await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
      await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
      store.callTool.mockResolvedValueOnce({ ok: false, result: { code, message: 'C:/private/secret', detail: 'token=secret' } });
      await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
      expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
      expect(wrapper.find('[data-testid="precut-mapping"]').exists()).toBe(false);
      expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '用户核对后的文字');
      expect(wrapper.text()).not.toContain('private'); expect(wrapper.text()).not.toContain('secret');
      if (code === 'E_MEDIA_SOURCE_TIMEOUT') expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('稍后重新预览剪辑映射');
      await preview(wrapper, mapping(true));
      expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '用户核对后的文字');
      expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
      await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
      await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
      store.callTool.mockResolvedValueOnce(response({ ready: true, plan: { session_id: 'S1' } }));
      await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
      expect(wrapper.emitted('plan-prepared')).toEqual([[]]);
      expect(store.callTool.mock.calls.at(-1)[1].reviewed_cues[0].text).toBe('用户核对后的文字');
    }
  );

  it('语义候选只在语义面板显示，静音列表保持独立', async () => {
    const value = document();
    value.candidates.push({ candidate_id: 'SEM1', source: 'semantic', reason: 'filler', category: 'filler',
      start: .2, end: .5, duration: .3, source_quotes: ['嗯'], kept_quotes: [], decision: 'pending' });
    store.snapshot = snapshot('S1', value);
    const wrapper = render();
    expect(wrapper.findAll('[data-testid="precut-candidate"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="semantic-candidate-SEM1"]').text()).toContain('原字幕：嗯');
    expect(wrapper.find('[data-testid="precut-accept-SEM1"]').exists()).toBe(false);
  });
  it('只列当前视频，检测提交阈值和基础版本，处理中显示真实等待状态', async () => {
    const wrapper = render();
    expect(wrapper.get('[data-testid="precut-asset"]').findAll('option').map(option => option.attributes('value'))).toEqual(['', 'A1']);
    await wrapper.get('[data-testid="precut-asset"]').setValue('A1');
    await wrapper.get('[data-testid="precut-noise"]').setValue(-30);
    let finish!: (value: any) => void;
    store.callTool.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await wrapper.get('[data-testid="precut-detect"]').trigger('click');
    expect(wrapper.get('[data-testid="precut-spinner"]').text()).toContain('正在处理');
    expect(store.callTool).toHaveBeenCalledWith('inspect_silence_candidates', { asset_id: 'A1', noise_db: -30, min_silence: .4, padding_seconds: .1, base_revision: 0, client_request_id: expect.any(String) });
    finish(response({ precut_draft: document() })); await flushPromises();
    expect(wrapper.get('[data-testid="precut-candidate"]').text()).toContain('00:02.000–00:03.000');
    expect(wrapper.get('[data-testid="precut-candidate"]').text()).toContain('建议剪除 00:02.100–00:02.900');
    expect(wrapper.get('[data-testid="precut-candidate"]').text()).toContain('待处理');
  });
  it('采纳、保留和撤销均由服务端版本提交，失败保留已保存选择', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render();
    store.callTool.mockResolvedValueOnce(response({ precut_draft: document(2, 'accept') }));
    await wrapper.get('[data-testid="precut-accept-C1"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('decide_precut_candidates', expect.objectContaining({ base_revision: 1, decisions: [{ candidate_id: 'C1', decision: 'accept' }] }));
    expect(wrapper.text()).toContain('1 个将剪除');
    store.callTool.mockRejectedValueOnce(new Error('候选版本已更新'));
    await wrapper.get('[data-testid="precut-reject-C1"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('候选版本已更新'); expect(wrapper.text()).toContain('1 个将剪除');
    store.callTool.mockResolvedValueOnce(response({ precut_draft: document(3) }));
    await wrapper.get('[data-testid="precut-undo-C1"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('decide_precut_candidates', expect.objectContaining({ base_revision: 2, decisions: [{ candidate_id: 'C1', decision: 'pending' }] })); expect(wrapper.text()).toContain('0 个将剪除');
  });
  it('候选定位使用文档素材，映射预览只调用只读工具', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render();
    await wrapper.get('[data-testid="precut-locate-C1"]').trigger('click'); expect(wrapper.emitted('preview-position')).toEqual([['A1', 2.1]]);
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    await preview(wrapper);
    expect(store.callTool).toHaveBeenCalledTimes(1);
    expect(store.callTool).toHaveBeenCalledWith('preview_precut_mapping', { revision: 1, subtitle_revision: 2 });
    expect(wrapper.emitted('plan-prepared')).toBeUndefined(); expect(wrapper.get('[data-testid="precut-cue-start-Q1"]').attributes('disabled')).toBeDefined();
  });
  it('跨剪区字幕逐条核对后提交完整投影，重新改字使该条需再次确认', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true));
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('睡前一起阅读');
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
    store.callTool.mockResolvedValueOnce(response({ ready: true, plan: { revision: 1, session_id: 'S1' } }));
    await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('prepare_precut_plan', expect.objectContaining({ base_revision: 1, base_plan_revision: 0, subtitle_revision: 2, confirm_subtitle_review: true,
      reviewed_cues: [{ cue_id: 'Q1', start: 0, end: 1, text: '睡前一起阅读' }, { cue_id: 'Q2', start: 1, end: 2, text: '发现世界' }] }));
    expect(wrapper.emitted('plan-prepared')).toEqual([[]]);
  });
  it('完好字幕无需逐条确认，现有方案替换须勾选并携带方案版本', async () => {
    store.snapshot.precut_draft = document(); store.snapshot.plan = { revision: 7 }; store.snapshot.session.plan_revision = 7;
    const wrapper = render(); await preview(wrapper);
    expect(wrapper.find('[data-testid="precut-cue-check-Q1"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="precut-replace-plan"]').setValue(true);
    store.callTool.mockResolvedValueOnce(response({ ready: true, plan: { revision: 8, session_id: 'S1' } }));
    await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('prepare_precut_plan', expect.objectContaining({ base_plan_revision: 7, replace_existing_plan: true, confirm_subtitle_review: false }));
    store.snapshot.plan.revision = 9; await nextTick(); expect(wrapper.get('[data-testid="precut-replace-plan"]').element).toHaveProperty('checked', false);
  });
  it('移除字幕需额外确认，空文字阻止生成', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true, true));
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true); await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="precut-confirm-removed-cues"]').setValue(true);
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue(''); await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
    await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('字幕文字不能为空'); expect(store.callTool).toHaveBeenCalledTimes(1);
  });
  it('字幕版本变化保留编辑并使映射失效，同版本快照保留编辑', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('当前编辑');
    store.snapshot.precut_draft = document(); await nextTick();
    expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '当前编辑');
    store.snapshot.subtitle_draft.revision = 3; await nextTick();
    expect(wrapper.find('[data-testid="precut-stale-mapping"]').exists()).toBe(true); expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '当前编辑');
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
  });
  it('切换会话隔离未保存字幕并丢弃旧会话迟到响应', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('S1编辑');
    let finish!: (value: any) => void; store.callTool.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await wrapper.get('[data-testid="precut-accept-C1"]').trigger('click');
    store.sessionId = 'S2'; store.snapshot = snapshot('S2', document(3, 'reject', 'S2')); await nextTick();
    finish(response({ precut_draft: document(2, 'accept') })); await flushPromises();
    expect(wrapper.text()).toContain('候选 v3'); expect(wrapper.find('[data-testid="precut-cue-text-Q1"]').exists()).toBe(false);
    store.sessionId = 'S1'; store.snapshot = snapshot('S1', document()); await nextTick();
    expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', 'S1编辑');
  });
  it('ready false 展示服务端缺项消息，失败保留编辑', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('保留编辑');
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true); await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
    store.callTool.mockResolvedValueOnce(response({ ready: false, requirements: [{ code: 'MISSING', message: '素材指纹已变化' }] }));
    await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('素材指纹已变化'); expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '保留编辑'); expect(wrapper.emitted('plan-prepared')).toBeUndefined();
  });
  it('完整字幕只读，输入事件篡改文字也会阻止提交', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper);
    const text = wrapper.get('[data-testid="precut-cue-text-Q1"]');
    expect(text.attributes('readonly')).toBeDefined();
    expect(wrapper.text()).toContain('修改原字幕请回字幕工作区');
    await text.setValue('非法改字');
    await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('完整字幕保留原文');
    expect(store.callTool).toHaveBeenCalledTimes(1); expect(wrapper.emitted('plan-prepared')).toBeUndefined();
  });
  it('生成方案返回异会话时保留核对文字且不通知父页面', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('当前核对文字');
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true); await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
    store.callTool.mockResolvedValueOnce(response({ ready: true, plan: { revision: 2, session_id: 'S-other' } }));
    await wrapper.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('方案与当前会话不一致');
    expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '当前核对文字'); expect(wrapper.emitted('plan-prepared')).toBeUndefined();
  });
  it.each([{ revision: 999 }, { subtitle_revision: 999 }, { asset_id: 'A-other' }])('映射标识不匹配时显示错误并禁止生成 %o', async mismatch => {
    store.snapshot.precut_draft = document(); const wrapper = render();
    store.callTool.mockResolvedValueOnce(response({ ...mapping(), ...mismatch }));
    await wrapper.get('[data-testid="precut-preview-mapping"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('映射版本已变化');
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined(); expect(wrapper.emitted('plan-prepared')).toBeUndefined();
  });
  it.each(['precut-detect', 'precut-accept-C1'])('工具处理中快照更新后，迟到旧响应不回退候选版本且保留字幕编辑 %s', async button => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('本窗口待核对文字');
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
    let finish!: (value: any) => void;
    store.callTool.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await wrapper.get(`[data-testid="${button}"]`).trigger('click');
    store.snapshot.precut_draft = document(2, 'reject'); await nextTick();
    expect(wrapper.text()).toContain('候选 v1');
    finish(response({ precut_draft: document(1, 'accept') })); await flushPromises();
    expect(wrapper.text()).toContain('候选 v2'); expect(wrapper.text()).toContain('已保留');
    expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '本窗口待核对文字');
    expect(wrapper.find('[data-testid="precut-stale-mapping"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="precut-cue-check-Q1"]').element).toHaveProperty('checked', false);
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="precut-status"]').text()).toContain('候选已更新为 v2');
    expect(wrapper.emitted('plan-prepared')).toBeUndefined();
  });
  it('工具失败后解除busy时同步处理中收到的新快照，较旧快照不会覆盖版本', async () => {
    store.snapshot.precut_draft = document(); const wrapper = render(); await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('失败后保留文字');
    let fail!: (cause: Error) => void;
    store.callTool.mockReturnValueOnce(new Promise((_resolve, reject) => { fail = reject; }));
    await wrapper.get('[data-testid="precut-accept-C1"]').trigger('click');
    store.snapshot.precut_draft = document(2, 'reject'); await nextTick();
    fail(new Error('候选提交响应失败')); await flushPromises();
    expect(wrapper.text()).toContain('候选 v2');
    expect(wrapper.get('[data-testid="precut-error"]').text()).toContain('候选提交响应失败');
    expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '失败后保留文字');
    store.snapshot.precut_draft = document(); await nextTick();
    expect(wrapper.text()).toContain('候选 v2');
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
  });
  it('无候选时也保存检测参数，刷新后恢复素材与阈值', async () => {
    const wrapper = render();
    await wrapper.get('[data-testid="precut-asset"]').setValue('A1');
    await wrapper.get('[data-testid="precut-noise"]').setValue(-30);
    await wrapper.get('[data-testid="precut-min-silence"]').setValue(.6);
    await wrapper.get('[data-testid="precut-padding"]').setValue(.2);
    await nextTick();
    expect(readWorkspaceDraft('S1', 'precut').draft).not.toBeNull();
    dispose(wrapper);
    const restored = render();
    await nextTick();
    expect((restored.get('[data-testid="precut-asset"]').element as HTMLSelectElement).value).toBe('A1');
    expect(Number((restored.get('[data-testid="precut-noise"]').element as HTMLInputElement).value)).toBe(-30);
    expect(Number((restored.get('[data-testid="precut-min-silence"]').element as HTMLInputElement).value)).toBe(.6);
    expect(Number((restored.get('[data-testid="precut-padding"]').element as HTMLInputElement).value)).toBe(.2);
    expect(restored.get('[data-testid="precut-status"]').text()).toContain('检测参数');
  });
  it('刷新恢复映射、编辑文字与核对项，映射当前时可继续生成', async () => {
    store.snapshot = snapshot('S1', document());
    const wrapper = render();
    await preview(wrapper, mapping(true, true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('刷新前核对文字');
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
    await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
    await wrapper.get('[data-testid="precut-confirm-removed-cues"]').setValue(true);
    expect(wrapper.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeUndefined();
    dispose(wrapper);
    const restored = render();
    await nextTick();
    expect(restored.find('[data-testid="precut-mapping"]').exists()).toBe(true);
    expect(restored.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '刷新前核对文字');
    expect(restored.get('[data-testid="precut-cue-check-Q1"]').element).toHaveProperty('checked', true);
    expect(restored.get('[data-testid="precut-cue-check-Q2"]').element).toHaveProperty('checked', true);
    expect(restored.get('[data-testid="precut-confirm-removed-cues"]').element).toHaveProperty('checked', true);
    expect(restored.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeUndefined();
  });
  it('本地映射来源变化时保留文字但让确认项失效', async () => {
    store.snapshot = snapshot('S1', document());
    const wrapper = render();
    await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('待保留文字');
    await wrapper.get('[data-testid="precut-cue-check-Q1"]').setValue(true);
    await wrapper.get('[data-testid="precut-cue-check-Q2"]').setValue(true);
    dispose(wrapper);
    store.snapshot.subtitle_draft.revision = 3;
    const restored = render();
    await nextTick();
    expect(restored.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '待保留文字');
    expect(restored.find('[data-testid="precut-stale-mapping"]').exists()).toBe(true);
    expect(restored.get('[data-testid="precut-cue-check-Q1"]').element).toHaveProperty('checked', false);
    expect(restored.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
  });
  it('坏本地精剪草稿保留原记录并提示，服务端候选仍可用', async () => {
    writeWorkspaceDraft({ scope: 'S1', document: 'precut', baseRevision: 0, baseline: '',
      content: { schema_version: 1, draft: { bad: true } } });
    store.snapshot = snapshot('S1', document());
    const wrapper = render();
    await nextTick();
    expect(wrapper.get('[data-testid="precut-storage-notice"]').text()).toContain('格式无法读取');
    expect(wrapper.find('[data-testid="precut-storage-retry"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="precut-storage-recover"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="precut-candidate"]').exists()).toBe(true);
    expect(readWorkspaceDraft('S1', 'precut').draft).not.toBeNull();
  });
  it('切会话不把旧scope写入新记录，切回恢复原映射', async () => {
    store.snapshot = snapshot('S1', document());
    const wrapper = render();
    await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('S1本地文字');
    await wrapper.get('[data-testid="precut-noise"]').setValue(-28);
    await nextTick();
    store.sessionId = 'S2';
    store.snapshot = snapshot('S2', null);
    await nextTick();
    await flushPromises();
    expect(readWorkspaceDraft('S2', 'precut').draft).toBeNull();
    expect(Number((wrapper.get('[data-testid="precut-noise"]').element as HTMLInputElement).value)).toBe(-35);
    store.sessionId = 'S1';
    store.snapshot = snapshot('S1', document());
    await nextTick();
    expect(wrapper.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', 'S1本地文字');
    expect(Number((wrapper.get('[data-testid="precut-noise"]').element as HTMLInputElement).value)).toBe(-28);
    expect(wrapper.find('[data-testid="precut-mapping"]').exists()).toBe(true);
  });
  it('刷新遇服务端更新版本保留本地旧草稿并提示冲突', async () => {
    store.snapshot = snapshot('S1', document());
    const wrapper = render();
    await preview(wrapper, mapping(true));
    await wrapper.get('[data-testid="precut-cue-text-Q1"]').setValue('旧版本本地文字');
    dispose(wrapper);
    store.snapshot = snapshot('S1', document(2));
    const restored = render();
    await nextTick();
    expect(restored.get('[data-testid="precut-status"]').text()).toContain('服务端当前 v2');
    expect(restored.get('[data-testid="precut-cue-text-Q1"]').element).toHaveProperty('value', '旧版本本地文字');
    expect(readWorkspaceDraft('S1', 'precut').draft?.baseRevision).toBe(1);
    expect(restored.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
  });
});
