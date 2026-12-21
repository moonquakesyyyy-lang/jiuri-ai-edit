/**
 * 流畅性：后台轮询只在「页面激活 + 窗口可见」时跑。
 *
 * 实测由来：App 用 <KeepAlive> 缓存页面，切走的 Agent 工作台仍每 5 秒打
 * /agent/tasks + /agent/runtime/status；最小化时健康复查也照打；
 * 挂载、页头、设置页三处前后脚触发健康检查会并发打 3~4 组请求。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { KeepAlive, defineComponent, h, nextTick, ref } from 'vue';
import { mount } from '@vue/test-utils';
import { useVisiblePoll } from '../composables/useVisiblePoll';
import { useAppStore } from '../stores/app-state';
import { apiClient } from '../services/api-client';

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.useFakeTimers();
  setVisibility('visible');
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  setVisibility('visible');
});

function harness(tick: () => unknown) {
  const Polled = defineComponent({
    setup() {
      useVisiblePoll(tick, 1000);
      return () => h('div', 'polled');
    },
  });
  const Other = defineComponent({ render: () => h('div', 'other') });
  const which = ref<'polled' | 'other'>('polled');
  const Root = defineComponent({
    setup: () => () => h(KeepAlive, null, [which.value === 'polled' ? h(Polled) : h(Other)]),
  });
  return { wrapper: mount(Root), which };
}

describe('useVisiblePoll', () => {
  it('页面激活且可见时按节拍跑', async () => {
    const tick = vi.fn();
    const { wrapper } = harness(tick);
    await vi.advanceTimersByTimeAsync(3000);
    expect(tick).toHaveBeenCalledTimes(3);
    wrapper.unmount();
  });

  it('KeepAlive 切走后停止，切回来立刻补一次再继续', async () => {
    const tick = vi.fn();
    const { wrapper, which } = harness(tick);
    await vi.advanceTimersByTimeAsync(1000);
    expect(tick).toHaveBeenCalledTimes(1);
    which.value = 'other';
    await nextTick();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(tick).toHaveBeenCalledTimes(1);          // 切走期间一次都不打
    which.value = 'polled';
    await nextTick();
    await vi.advanceTimersByTimeAsync(0);
    expect(tick).toHaveBeenCalledTimes(2);          // 回来立即补一次
    await vi.advanceTimersByTimeAsync(1000);
    expect(tick).toHaveBeenCalledTimes(3);
    wrapper.unmount();
  });

  it('窗口最小化时不打，回到前台立刻补一次', async () => {
    const tick = vi.fn();
    const { wrapper } = harness(tick);
    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(5000);
    expect(tick).toHaveBeenCalledTimes(0);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(0);
    expect(tick).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('上一轮没回来就跳过，慢接口不会把请求叠起来', async () => {
    let release: () => void = () => {};
    const tick = vi.fn(() => new Promise<void>((r) => { release = r; }));
    const { wrapper } = harness(tick);
    await vi.advanceTimersByTimeAsync(5000);
    expect(tick).toHaveBeenCalledTimes(1);
    release();
    await vi.advanceTimersByTimeAsync(1000);
    expect(tick).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it('卸载后彻底停止', async () => {
    const tick = vi.fn();
    const { wrapper } = harness(tick);
    wrapper.unmount();
    await vi.advanceTimersByTimeAsync(5000);
    expect(tick).not.toHaveBeenCalled();
  });
});

describe('健康检查', () => {
  function stubBackend() {
    let release: () => void = () => {};
    const health = vi.spyOn(apiClient, 'getHealth').mockImplementation(
      () => new Promise((r) => { release = () => r({ app_version: '', api_version: 'v1' } as any); }),
    );
    vi.spyOn(apiClient, 'getLegacyStatus').mockResolvedValue({ available: true, status: 'running' } as any);
    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue({ ready: true, configured: true } as any);
    return { health, release: () => release() };
  }

  it('前后脚多次触发只打一轮', async () => {
    const { health, release } = stubBackend();
    const store = useAppStore();
    const calls = [store.checkHealth(), store.checkHealth(), store.checkHealth({ silent: true })];
    release();
    await Promise.all(calls);
    expect(health).toHaveBeenCalledTimes(1);
  });

  it('后台复查进行中又手动点：页头显示探查中，并在这一轮结束时收起', async () => {
    const { health, release } = stubBackend();
    const store = useAppStore();
    const bg = store.checkHealth({ silent: true });
    expect(store.healthLoading).toBe(false);
    const manual = store.checkHealth();
    expect(store.healthLoading).toBe(true);
    release();
    await Promise.all([bg, manual]);
    expect(store.healthLoading).toBe(false);
    expect(health).toHaveBeenCalledTimes(1);
  });

  it('原引擎已就绪但 AI 未配置时降到 15 秒一探', async () => {
    // 全新安装最常见的就是「引擎在跑、模型没填」：每轮 health + legacy + agent 三次本机请求，
    // 没必要 5 秒一轮；但也不能像全就绪那样 60 秒才看一次。
    const health = vi.spyOn(apiClient, 'getHealth').mockResolvedValue({ app_version: '', api_version: 'v1' } as any);
    vi.spyOn(apiClient, 'getLegacyStatus').mockResolvedValue({ available: true, status: 'running' } as any);
    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue({ ready: false, configured: false } as any);
    const store = useAppStore();
    store.startHealthAutoRefresh();
    await vi.advanceTimersByTimeAsync(5000);          // 首轮：此时还没查到原引擎，仍按 5s 档
    expect(health).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(14000);         // 累计 19s：第二档 15s 还没到
    expect(health).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1000);          // 累计 20s
    expect(health).toHaveBeenCalledTimes(2);
    store.stopHealthAutoRefresh();
  });

  it('窗口最小化时后台复查暂停，回到前台立刻补一次', async () => {
    const health = vi.spyOn(apiClient, 'getHealth').mockResolvedValue({ app_version: '', api_version: 'v1' } as any);
    vi.spyOn(apiClient, 'getLegacyStatus').mockResolvedValue({ available: false, status: 'starting' } as any);
    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue({ ready: false, configured: false } as any);
    const store = useAppStore();
    store.startHealthAutoRefresh();
    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(30_000);       // 未就绪本该每 5s 一次
    expect(health).toHaveBeenCalledTimes(0);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(0);
    expect(health).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5000);
    expect(health).toHaveBeenCalledTimes(2);
    store.stopHealthAutoRefresh();
  });
});
