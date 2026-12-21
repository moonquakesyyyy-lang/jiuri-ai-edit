/**
 * 出片监视器：窗口最小化时不应每秒拉日志，也不该维持事件流。
 * 任务在后台照跑；回到前台补一次快照与日志，再恢复 1 秒轮询。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import JobsView from '../views/JobsView.vue';
import { legacyApi } from '../services/legacy-api';
import type { LegacyJob } from '../types/legacy';

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

const runningJob = {
  id: 'job_1',
  module_id: 'mix',
  name: '成片任务',
  status: 'running',
  state: 'running',
  progress: 0.2,
  message: '',
  created_at: '',
  started_at: '',
  finished_at: '',
  outputs: [],
  result: null,
  error: '',
  interrupted: null,
  log_tail: [],
} as LegacyJob;

beforeEach(() => {
  setActivePinia(createPinia());
  vi.useFakeTimers();
  setVisibility('visible');
  // 事件流用 fetch 读 SSE；这里让它一直挂着，测试只关心日志轮询的节奏
  vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  setVisibility('visible');
});

describe('JobsView 最小化时不空转', () => {
  it('隐藏时停掉 1 秒日志轮询，回到前台立刻补一次再继续', async () => {
    vi.spyOn(legacyApi, 'listJobs').mockResolvedValue({ jobs: [runningJob], total: 1 });
    const log = vi.spyOn(legacyApi, 'getJobLog')
      .mockResolvedValue({ job_id: 'job_1', after: 0, next: 0, lines: [], eof: false });

    const wrapper = mount(JobsView);
    await flushPromises();
    // 自动选中第一个任务时本来就会补一次日志
    expect(log).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain('成片任务');

    await vi.advanceTimersByTimeAsync(3000);
    expect(log).toHaveBeenCalledTimes(4);

    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(5000);
    expect(log).toHaveBeenCalledTimes(4);

    setVisibility('visible');
    await flushPromises();
    expect(log).toHaveBeenCalledTimes(5);

    await vi.advanceTimersByTimeAsync(1000);
    expect(log).toHaveBeenCalledTimes(6);

    wrapper.unmount();
  });
});
