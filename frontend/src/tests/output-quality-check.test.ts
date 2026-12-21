import { afterEach, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import OutputQualityCheck from '../components/tasks/OutputQualityCheck.vue';
import { apiClient } from '../services/api-client';
import { createPinia, setActivePinia } from 'pinia';
import { useTaskStore } from '../stores/task-store';
import TaskDetailView from '../components/tasks/TaskDetailView.vue';

afterEach(() => vi.restoreAllMocks());

const report = { sha256: 'hash', duration: 12, width: 1080, height: 1920, audio_present: true,
  decode: { ok: true }, audio: { integrated_lufs: -16, true_peak_dbfs: -2 }, warnings: [] };

function intervalReport() {
  return { ...report, sha256: 'a'.repeat(64), intervals: { version: 1, source_sha256: 'a'.repeat(64),
    timeout_seconds: 60, elapsed_ms: 20, max_intervals_per_kind: 200,
    black: { status: 'completed', code: 'OK', stream: '0:v:0', thresholds: { min_seconds: .3, picture_black_ratio: .98, pixel_black_threshold: .1 }, ranges: [{ start: 1, end: 2 }], truncated: false },
    silence: { status: 'completed', code: 'OK', stream: '0:a:0', thresholds: { min_seconds: .4, noise_db: -50 }, ranges: [] as { start: number; end: number }[] | null, truncated: false },
  } };
}
async function inspected(value: unknown = intervalReport()) {
  const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValueOnce({ report: value });
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 1 } });
  await wrapper.get('[data-testid="quality-start"]').trigger('click'); await flushPromises();
  return { wrapper, request };
}

it('旧报告提示区间未检查，保持解码与音频显示', async () => {
  const { wrapper } = await inspected(report);
  expect(wrapper.get('[data-testid="quality-interval-unchecked"]').text()).toContain('未检查');
  expect(wrapper.text()).toContain('完整解码：通过'); wrapper.unmount();
});

it.each(['partial', 'not_applicable', 'skipped', 'timeout', 'failed'])('状态%s空结果不显示无命中，另一kind仍可定位', async status => {
  const value = intervalReport(); value.intervals.silence.status = status;
  value.intervals.silence.ranges = status === 'partial' ? [] : null;
  value.intervals.silence.truncated = status === 'partial';
  if (status === 'not_applicable') value.intervals.silence.code = 'NO_AUDIO';
  const { wrapper } = await inspected(value);
  expect(wrapper.get('[data-testid="quality-interval-silence"]').text()).not.toContain('无命中');
  expect(wrapper.findAll('[data-testid="quality-interval-locate"]')).toHaveLength(1);
  wrapper.unmount();
});

it('显示阈值时间码与完成后无命中，verified读回才定位', async () => {
  const value = intervalReport(); const { wrapper, request } = await inspected(value);
  expect(wrapper.text()).toContain('0.98'); expect(wrapper.text()).toContain('-50');
  expect(wrapper.get('[data-testid="quality-interval-silence"]').text()).toContain('无命中');
  expect(wrapper.get('[data-testid="quality-interval-locate"]').text()).toBe('00:00:01.000–00:00:02.000');
  request.mockResolvedValueOnce({ status: 'verified', report: value });
  await wrapper.get('[data-testid="quality-interval-locate"]').trigger('click'); await flushPromises();
  expect(request).toHaveBeenLastCalledWith('/tasks/task-a/outputs/1/quality', { timeoutMs: 40000 });
  expect(wrapper.emitted('preview-interval')).toEqual([['task-a', 1, 1]]); wrapper.unmount();
});

it.each(['stale', 'not_checked', 'hash', 'missing-range', 'error'])('读回%s禁止定位旧区间', async mode => {
  const { wrapper, request } = await inspected(); const saved = intervalReport();
  if (mode === 'hash') saved.sha256 = saved.intervals.source_sha256 = 'b'.repeat(64);
  if (mode === 'missing-range') saved.intervals.black.ranges = [{ start: 3, end: 4 }];
  if (mode === 'error') request.mockRejectedValueOnce(new Error('读取超时'));
  else request.mockResolvedValueOnce({ status: ['stale', 'not_checked'].includes(mode) ? mode : 'verified', report: saved });
  await wrapper.get('[data-testid="quality-interval-locate"]').trigger('click'); await flushPromises();
  expect(wrapper.emitted('preview-interval')).toBeUndefined();
  expect(wrapper.find('[data-testid="quality-error"]').exists()).toBe(true);
  expect(wrapper.find('[data-testid="quality-result"]').exists()).toBe(mode === 'error');
  expect(wrapper.findAll('[data-testid="quality-interval-locate"]')).toHaveLength(mode === 'error' ? 1 : 0);
  if (mode !== 'error') {
    expect(wrapper.text()).not.toContain('完整解码：通过');
    expect(wrapper.text()).not.toContain('检查完成');
    expect(wrapper.get('[data-testid="quality-error"]').text()).toContain(mode === 'missing-range' ? '重新读取报告' : '重新检查');
  }
  wrapper.unmount();
});

it.each(['hash', 'range', 'threshold', 'null', 'status', 'limit'])('区间坏数据%s独立降级', async mode => {
  const value = intervalReport();
  if (mode === 'hash') value.intervals.source_sha256 = 'b'.repeat(64);
  if (mode === 'range') value.intervals.black.ranges = [{ start: 12, end: 12.251 }];
  if (mode === 'threshold') value.intervals.black.thresholds.picture_black_ratio = NaN;
  if (mode === 'status') value.intervals.black.status = 'bad';
  if (mode === 'limit') value.intervals.black.ranges = Array.from({ length: 201 }, () => ({ start: 1, end: 2 }));
  const { wrapper } = await inspected(mode === 'null' ? { ...value, intervals: null } : value);
  expect(wrapper.text()).toContain('完整解码：通过'); expect(wrapper.text()).toContain('-16');
  expect(wrapper.find('[data-testid="quality-interval-error"]').exists()).toBe(true);
  expect(wrapper.findAll('[data-testid="quality-interval-locate"]')).toHaveLength(0); wrapper.unmount();
});

it('允许AAC尾部0.25秒并钳制播放时间', async () => {
  const value = intervalReport(); value.intervals.black.ranges = [{ start: 12.05, end: 12.25 }];
  const { wrapper, request } = await inspected(value);
  request.mockResolvedValueOnce({ status: 'verified', report: value });
  await wrapper.get('[data-testid="quality-interval-locate"]').trigger('click'); await flushPromises();
  expect(wrapper.emitted('preview-interval')).toEqual([['task-a', 1, 11.99]]); wrapper.unmount();
});

it('切任务后丢弃迟到定位读回', async () => {
  const { wrapper, request } = await inspected(); let finish!: (value: unknown) => void;
  request.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  await wrapper.get('[data-testid="quality-interval-locate"]').trigger('click');
  await wrapper.setProps({ taskId: 'new' }); finish({ status: 'verified', report: intervalReport() }); await flushPromises();
  expect(wrapper.emitted('preview-interval')).toBeUndefined(); wrapper.unmount();
});

it('同sha报告阈值更新但区间仍存在可以定位', async () => {
  const { wrapper, request } = await inspected(); const saved = intervalReport();
  saved.intervals.black.thresholds.min_seconds = .5;
  request.mockResolvedValueOnce({ status: 'verified', report: saved });
  await wrapper.get('[data-testid="quality-interval-locate"]').trigger('click'); await flushPromises();
  expect(wrapper.emitted('preview-interval')).toEqual([['task-a', 1, 1]]); wrapper.unmount();
});

it('截断结果标部分候选，另kind解析失败独立显示', async () => {
  const value = intervalReport(); value.intervals.black.status = 'partial'; value.intervals.black.truncated = true;
  value.intervals.silence.status = 'failed'; value.intervals.silence.code = 'PARSE_FAILED'; value.intervals.silence.ranges = null;
  const { wrapper } = await inspected(value);
  expect(wrapper.text()).toContain('部分结果'); expect(wrapper.text()).toContain('结果已截断');
  expect(wrapper.get('[data-testid="quality-interval-silence"]').text()).toContain('检查未完成');
  expect(wrapper.findAll('[data-testid="quality-interval-locate"]')).toHaveLength(1); wrapper.unmount();
});

it.each(['partial-not-truncated', 'black-not-applicable', 'silence-wrong-code'])(
  '拒绝状态不一致模块%s，保留原解码结果', async mode => {
    const value = intervalReport();
    if (mode === 'partial-not-truncated') value.intervals.black.status = 'partial';
    else if (mode === 'black-not-applicable') {
      Object.assign(value.intervals.black, { status: 'not_applicable', code: 'NO_AUDIO', ranges: null });
    } else Object.assign(value.intervals.silence, { status: 'not_applicable', code: 'OTHER', ranges: null });
    const { wrapper } = await inspected(value);
    expect(wrapper.find('[data-testid="quality-interval-error"]').exists()).toBe(true);
    expect(wrapper.text()).toContain('完整解码：通过');
    expect(wrapper.findAll('[data-testid="quality-interval-locate"]')).toHaveLength(0); wrapper.unmount();
  }
);

it('未知诊断code保留已知状态语义', async () => {
  const value = intervalReport(); value.intervals.black.code = 'FUTURE_OK';
  const { wrapper } = await inspected(value);
  expect(wrapper.findAll('[data-testid="quality-interval-locate"]')).toHaveLength(1); wrapper.unmount();
});

it('TaskDetailView把已核对区间转发到同任务同产物并拒绝旧任务事件', async () => {
  setActivePinia(createPinia()); const store = useTaskStore();
  store.taskMap = { task: { task_id: 'task', client_request_id: 'r', type: 'mix', state: 'succeeded',
    stage: 'done', progress: 100, seq: 1, output_dir: '/out', result: { output_files: ['/out/a.mp4', '/out/b.mp4'] },
    error: null, created_at: '', updated_at: '' } };
  store.activeTaskId = 'task';
  const wrapper = mount(TaskDetailView, { global: { stubs: { LogViewer: true } } });
  const child = wrapper.findAllComponents(OutputQualityCheck)[1];
  child.vm.$emit('preview-interval', 'task', 1, 3.5);
  expect(wrapper.emitted('preview-video')).toEqual([['/out/b.mp4', 'task', 1, 3.5]]);
  child.vm.$emit('preview-interval', 'old-task', 1, 2);
  expect(wrapper.emitted('preview-video')).toHaveLength(1); wrapper.unmount();
});

it('检查指定产物并显示技术范围', async () => {
  const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({ report });
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 1 } });
  await wrapper.get('[data-testid="quality-start"]').trigger('click');
  await flushPromises();
  expect(request).toHaveBeenCalledWith('/tasks/task-a/outputs/1/quality', { method: 'POST', timeoutMs: 360000 });
  expect(wrapper.text()).toContain('完整解码：通过');
  expect(wrapper.text()).toContain('仍需人工核对');
  wrapper.unmount();
});

it('切换任务丢弃旧检查响应', async () => {
  let resolve!: (value: unknown) => void;
  vi.spyOn(apiClient, 'requestLegacy').mockReturnValue(new Promise(done => { resolve = done; }));
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'old', index: 0 } });
  await wrapper.get('[data-testid="quality-start"]').trigger('click');
  await wrapper.setProps({ taskId: 'new' });
  resolve({ report });
  await flushPromises();
  expect(wrapper.find('[data-testid="quality-result"]').exists()).toBe(false);
  wrapper.unmount();
});

it('失败保持可重试而不显示通过', async () => {
  vi.spyOn(apiClient, 'requestLegacy').mockRejectedValue(new Error('文件不存在'));
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 0 } });
  await wrapper.get('[data-testid="quality-start"]').trigger('click');
  await flushPromises();
  expect(wrapper.get('[data-testid="quality-error"]').text()).toContain('文件不存在');
  expect(wrapper.get('[data-testid="quality-start"]').attributes('disabled')).toBeUndefined();
  wrapper.unmount();
});

it('不可解码产物的未知指标保持未知', async () => {
  vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({ report: {
    ...report, duration: null, width: null, height: null, audio_present: null,
    decode: { ok: false }, audio: null, warnings: ['无法探测有效视频流'],
  } });
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 0 } });
  await wrapper.get('[data-testid="quality-start"]').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('完整解码：未通过');
  expect(wrapper.text()).toContain('音轨：未测得');
  wrapper.unmount();
});

it('解码成功但真峰超限时仍提示声音风险', async () => {
  vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({ report: {
    ...report, audio: { integrated_lufs: -8.4, true_peak_dbfs: 0.56 },
  } });
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 0 } });
  await wrapper.get('[data-testid="quality-start"]').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('完整解码：通过');
  expect(wrapper.get('[role="alert"]').text()).toContain('削波风险');
  wrapper.unmount();
});

it('文件变化时不显示上次的通过报告', async () => {
  vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({ status: 'stale', report: null });
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 0 } });
  await wrapper.get('[data-testid="quality-load"]').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('产物已变化');
  expect(wrapper.find('[data-testid="quality-result"]').exists()).toBe(false);
  wrapper.unmount();
});

it.each([
  { status: 'verified', report: null },
  { status: 'verified', report: { ...report, duration: '12' } },
  { status: 'verified', report: { ...report, audio: {} } },
  { status: 'verified', report: { ...report, warnings: null } },
  { status: 'unknown', report },
])('拒绝无效的历史报告并允许重试 %#', async response => {
  vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue(response);
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 0 } });
  await wrapper.get('[data-testid="quality-load"]').trigger('click');
  await flushPromises();
  expect(wrapper.get('[data-testid="quality-error"]').text()).toContain('无效');
  expect(wrapper.find('[data-testid="quality-result"]').exists()).toBe(false);
  expect(wrapper.find('[role="status"]').exists()).toBe(false);
  expect(wrapper.get('[data-testid="quality-load"]').attributes('disabled')).toBeUndefined();
  wrapper.unmount();
});

it('重新读取失败后清除上次核对成功说明', async () => {
  vi.spyOn(apiClient, 'requestLegacy')
    .mockResolvedValueOnce({ status: 'verified', report })
    .mockRejectedValueOnce(new Error('读取超时'));
  const wrapper = mount(OutputQualityCheck, { props: { taskId: 'task-a', index: 0 } });
  await wrapper.get('[data-testid="quality-load"]').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('与保存的报告一致');
  await wrapper.get('[data-testid="quality-load"]').trigger('click');
  await flushPromises();
  expect(wrapper.text()).not.toContain('与保存的报告一致');
  expect(wrapper.find('[data-testid="quality-result"]').exists()).toBe(false);
  expect(wrapper.get('[data-testid="quality-error"]').text()).toContain('读取超时');
  wrapper.unmount();
});
