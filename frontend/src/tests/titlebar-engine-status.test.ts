// @vitest-environment happy-dom
/** 10/30 验收 P1-3 / R1：「引擎就绪」分级显示，前后端版本不一致时直接说出来。 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import TitleBar from '../components/common/TitleBar.vue';
import { useAppStore } from '../stores/app-state';
import { apiClient } from '../services/api-client';
import { BUILD_APP_VERSION } from '../build-info';

const baseHealth = {
  status: 'ok', app_version: BUILD_APP_VERSION, api_version: 'v1', desktop: true,
  ffmpeg_available: true, ffprobe_available: true,
  capabilities: { mix: { available: true }, replicate: { available: true }, agent_plan: { available: true } },
} as any;

describe('标题栏引擎状态', () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => vi.restoreAllMocks());

  async function render(setup: (s: ReturnType<typeof useAppStore>) => void) {
    const store = useAppStore();
    store.healthLoading = false;
    setup(store);
    const wrapper = mount(TitleBar);
    await flushPromises();
    return wrapper.find('.status-text').text();
  }

  it('基础剪辑可用但出方案模型未就绪：不显示「引擎就绪」', async () => {
    const text = await render((s) => {
      s.health = baseHealth;
      s.legacyStatus = { available: true, status: 'running' } as any;
      s.aiReady = { ready: false, reason: '「剪辑参数决策」用的是「默认」档案，档案没有密钥' };
    });
    expect(text).toBe('基础剪辑可用 · AI 未就绪');
  });

  it('全部可用才显示「引擎就绪」', async () => {
    const text = await render((s) => {
      s.health = baseHealth;
      s.legacyStatus = { available: true, status: 'running' } as any;
      s.aiReady = { ready: true, reason: '' };
    });
    expect(text).toBe('引擎就绪');
  });

  it('原引擎冷启动时显示已等待秒数，就绪后回到「引擎就绪」', async () => {
    // 冷启动实测：原引擎约 23 秒才就绪。此前页头一直写「基础剪辑可用 · AI 未就绪」，
    // 用户分不清是在启动还是已经失败。
    vi.useFakeTimers();
    try {
      const store = useAppStore();
      store.healthLoading = false;
      store.health = baseHealth;
      store.legacyStatus = { available: false, status: 'starting' } as any;
      store.aiReady = { ready: false, reason: '原引擎未连接' };
      const wrapper = mount(TitleBar);
      await nextTick();
      expect(wrapper.find('.status-text').text()).toBe('原引擎启动中…');

      await vi.advanceTimersByTimeAsync(3200);
      expect(wrapper.find('.status-text').text()).toBe('原引擎启动中 · 已等待 3 秒');

      store.legacyStatus = { available: true, status: 'running' } as any;
      store.aiReady = { ready: true, reason: '' };
      await nextTick();
      expect(wrapper.find('.status-text').text()).toBe('引擎就绪');
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it('原引擎报错时如实显示未就绪，不伪装成「启动中」', async () => {
    const text = await render((s) => {
      s.health = baseHealth;
      s.legacyStatus = { available: false, status: 'error', error: '端口 58123 被占用' } as any;
      s.aiReady = { ready: false, reason: '原引擎未连接' };
    });
    expect(text).toBe('基础剪辑可用 · AI 未就绪');
  });

  it('前后端版本不一致优先提示重新安装', async () => {
    const text = await render((s) => {
      s.health = baseHealth;
      s.versionMismatch = '界面 2.2.3 / 引擎 2.2.2';
      s.aiReady = { ready: true, reason: '' };
    });
    expect(text).toBe('前后端版本不一致，请重新安装');
  });

  it('checkHealth 根据构建版本识别错配', async () => {
    vi.spyOn(apiClient, 'getHealth').mockResolvedValue({ ...baseHealth, app_version: '0.0.1-old' });
    vi.spyOn(apiClient, 'getLegacyStatus').mockResolvedValue({ available: true, status: 'running' } as any);
    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue({ ready: true, configured: true });
    const store = useAppStore();
    await store.checkHealth();
    if (BUILD_APP_VERSION) expect(store.versionMismatch).toContain('0.0.1-old');
    vi.mocked(apiClient.getHealth).mockResolvedValue(baseHealth);
    await store.checkHealth();
    expect(store.versionMismatch).toBe('');
    expect(store.aiReady).toEqual({ ready: true, reason: '' });
  });
});
