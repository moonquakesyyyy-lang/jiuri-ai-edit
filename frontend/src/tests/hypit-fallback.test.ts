// @vitest-environment happy-dom
/**
 * P5-3：Hypit 不可用时页面要**说明原因**并给「改用快速模式」，不静默降级；
 * `/hypit/health` 还没上线（404）时要优雅退到 `/hypit/status`，不能白屏。
 *
 * 另外覆盖：专业页标题，以及 `replicate` / `hypit` 归入创作工作台导航，
 * 以及 `hypit_replicate` 属于非终态任务（重启前不能被打断）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import ReplicateView from '../views/ReplicateView.vue';
import Sidebar from '../components/common/Sidebar.vue';
import { ApiError, apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { legacyApi } from '../services/legacy-api';
import { useAppStore } from '../stores/app-state';
import { useTaskStore } from '../stores/task-store';
import { isTaskInFlight, useUpdateStore } from '../stores/update-store';

/** 老后端：没有 /hypit/health 这个路由 */
function healthMissing() {
  vi.spyOn(apiClient, 'getHypitHealth').mockRejectedValue(
    new ApiError('当前程序缺少这个功能，可能是前后端版本不一致，请重新安装最新版本', 404, 'E_FEATURE_MISSING'),
  );
}

async function mountView() {
  const wrapper = mount(ReplicateView, {
    global: { stubs: { ReferencePlayer: true, ShotMappingEditor: true } },
  });
  await flushPromises();
  return wrapper;
}

describe('P5-3 Hypit 不可用的显式兜底', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline in test'));
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({ output_dir: 'D:\\输出' } as never);
  });
  afterEach(() => vi.restoreAllMocks());

  it('浏览器 ACL 坏：黄条说明原因（含「装到 D:\\JiuriAIEdit」）+ 显式「改用快速模式」', async () => {
    vi.spyOn(apiClient, 'getHypitHealth').mockResolvedValue({
      ok: false,
      enabled: true,
      reason: '',
      browser: { ok: false, code: 'E_HYPIT_BROWSER_ACL', detail: 'chrome 目录链上有 deny ACE' },
    } as never);

    const wrapper = await mountView();
    const banner = wrapper.get('[data-testid="hypit-fallback-banner"]');

    expect(banner.text()).toContain('权限受限');
    expect(banner.text()).toContain('D:\\JiuriAIEdit');
    expect(banner.text()).toContain('改用快速模式');

    // 不静默降级：这时仍停在 Hypit 向导，没有自动切到快速模式
    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="replicate-quick-mode"]').exists()).toBe(false);

    // 用户自己点了才切
    await wrapper.get('[data-testid="hypit-fallback-quick"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="replicate-quick-mode"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(false);
    // 切过去之后黄条不再碍事（顶部提示只挂在 Hypit 选项卡上）
    expect(wrapper.find('[data-testid="hypit-fallback-banner"]').exists()).toBe(false);

    wrapper.unmount();
  });

  it('health 接口 404（老后端）：退回 /hypit/status，仍然给出黄条与原因，不白屏', async () => {
    healthMissing();
    vi.spyOn(apiClient, 'getHypitStatus').mockResolvedValue({
      ok: false,
      enabled: false,
      reason: '执行开关未开启（execution_enabled=false）',
    } as never);

    const wrapper = await mountView();
    const banner = wrapper.get('[data-testid="hypit-fallback-banner"]');

    expect(banner.text()).toContain('执行开关未开启');
    expect(banner.text()).toContain('改用快速模式');
    // 向导照常渲染（不白屏），只是顶部有提示
    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(true);

    wrapper.unmount();
  });

  it('health 404 但 status 说可用：不给黄条，向导正常使用', async () => {
    healthMissing();
    vi.spyOn(apiClient, 'getHypitStatus').mockResolvedValue({ ok: true, enabled: true } as never);

    const wrapper = await mountView();
    expect(wrapper.find('[data-testid="hypit-fallback-banner"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(true);

    wrapper.unmount();
  });

  it('两个接口都失败：黄条说明「查不到环境状态」，不是白屏也不是假可用', async () => {
    vi.spyOn(apiClient, 'getHypitHealth').mockRejectedValue(new ApiError('后端离线', 503, 'E_LEGACY_API'));
    vi.spyOn(apiClient, 'getHypitStatus').mockRejectedValue(new ApiError('连不上引擎', 502, 'E_LEGACY_API'));

    const wrapper = await mountView();
    const banner = wrapper.get('[data-testid="hypit-fallback-banner"]');
    expect(banner.text()).toContain('查不到爆款复刻环境状态');
    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(true);

    wrapper.unmount();
  });

  it('页标题保持爆款复刻，replicate 与 hypit 高亮创作工作台', async () => {
    vi.spyOn(apiClient, 'getHypitHealth').mockResolvedValue({
      ok: true, enabled: true, browser: { ok: true },
    } as never);
    const appStore = useAppStore();

    const view = await mountView();
    expect(view.get('.page-title').text()).toBe('爆款复刻');
    view.unmount();

    appStore.currentView = 'replicate';
    const sidebar = mount(Sidebar);
    const active = sidebar.findAll('.nav-item.active');
    expect(active).toHaveLength(1);
    expect(active[0].text()).toContain('创作工作台');
    sidebar.unmount();

    // 专家模式（hypit）归入创作工作台
    appStore.currentView = 'hypit';
    const sidebar2 = mount(Sidebar);
    expect(sidebar2.get('.nav-item.active').text()).toContain('创作工作台');
    sidebar2.unmount();
  });
});

describe('P3-4 hypit_replicate 属于非终态任务（重启会打断）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline in test'));
    vi.spyOn(desktopBridge, 'onUpdateState').mockImplementation(() => () => {});
  });
  afterEach(() => vi.restoreAllMocks());

  it('isTaskInFlight 按 state 判定，type=hypit_replicate 不会被漏掉', () => {
    expect(isTaskInFlight({ state: 'queued', type: 'hypit_replicate' })).toBe(true);
    expect(isTaskInFlight({ state: 'running', type: 'hypit_replicate' })).toBe(true);
    expect(isTaskInFlight({ state: 'cancelling', type: 'hypit_replicate' })).toBe(true);
    expect(isTaskInFlight({ state: 'succeeded', type: 'hypit_replicate' })).toBe(false);
  });

  it('后端有 hypit_replicate 在跑时，「重启并更新」被拦住', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue({
      status: 'ready',
      current: '2.2.4',
      source: 'github.com/a/b',
      canInstall: true,
      pageAvailable: true,
      latest: { version: '2.2.5', buildId: 'b', notes: '', size: 1, publishedAt: '' },
      received: 1,
      total: 1,
      message: '',
      checkedAt: 0,
      lastResult: null,
    } as never);
    const install = vi.spyOn(desktopBridge, 'installUpdate').mockResolvedValue();
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [{ task_id: 'hypit-1', state: 'running', type: 'hypit_replicate' } as never],
    });
    vi.spyOn(legacyApi, 'listAgentTasks').mockResolvedValue({ tasks: [], total: 0 });
    vi.spyOn(legacyApi, 'listJobs').mockResolvedValue({ jobs: [], total: 0 });

    const store = useUpdateStore();
    await store.init();

    expect(await store.install()).toBe(false);
    expect(install).not.toHaveBeenCalled();
    // 本地缓存也认得这条任务
    useTaskStore().taskMap = {
      'hypit-1': { task_id: 'hypit-1', state: 'running', type: 'hypit_replicate' } as never,
    };
    expect(store.busyTasks).toBe(1);
  });
});
