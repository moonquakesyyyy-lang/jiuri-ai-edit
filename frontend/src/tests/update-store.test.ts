// @vitest-environment happy-dom
/**
 * 自动更新的页面侧：镜像主进程状态、顶部提示条、有任务在跑时拦住「重启并更新」、
 * 上次更新结果只提示一次。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import SettingsView from '../views/SettingsView.vue';
import { createPinia, setActivePinia } from 'pinia';
import { reactive } from 'vue';
import type { UpdateState } from '../types/bootstrap';

const appStoreMock = reactive({ addToast: vi.fn() });
vi.mock('../stores/app-state', () => ({ useAppStore: () => appStoreMock }));

import { desktopBridge } from '../services/desktop-bridge';
import { apiClient } from '../services/api-client';

beforeEach(() => {
  // 设置页里的模型配置中心挂载即读 /settings/models；更新相关测试不关心它
  vi.spyOn(apiClient, 'getModelHub').mockResolvedValue({
    providers: [], assignments: {}, uses: [], protocols: [], presets: {},
  } as never);
});
import { legacyApi } from '../services/legacy-api';
import { useUpdateStore } from '../stores/update-store';
import { useTaskStore } from '../stores/task-store';
import { useAgentSessionStore } from '../stores/agent-session-store';
import UpdateBanner from '../components/common/UpdateBanner.vue';

function st(over: Partial<UpdateState> = {}): UpdateState {
  return {
    status: 'idle', current: '2.2.4', source: 'github.com/a/b', canInstall: true, pageAvailable: true,
    latest: null, received: 0, total: 0, message: '', checkedAt: 0, lastResult: null, ...over,
  };
}
const latest = { version: '2.2.5', buildId: 'b', notes: '修了点东西', size: 1, publishedAt: '' };

describe('自动更新 store', () => {
  let push: ((s: UpdateState) => void) | null = null;
  beforeEach(() => {
    setActivePinia(createPinia());
    appStoreMock.addToast.mockClear();
    push = null;
    vi.spyOn(desktopBridge, 'onUpdateState').mockImplementation((cb) => { push = cb; return () => {}; });
  });
  afterEach(() => vi.restoreAllMocks());

  it('下载好后顶部出现提示条，点「以后再说」收起', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st());
    const store = useUpdateStore();
    await store.init();
    const wrapper = mount(UpdateBanner);
    expect(wrapper.find('[data-testid="update-banner"]').exists()).toBe(false);

    push!(st({ status: 'downloading', latest, received: 5, total: 10 }));
    expect(store.progress).toBe(50);
    push!(st({ status: 'ready', latest }));
    await wrapper.vm.$nextTick();
    expect(wrapper.text()).toContain('新版本 2.2.5 已下载好');
    expect(appStoreMock.addToast).toHaveBeenCalledWith(expect.objectContaining({ title: '新版本 2.2.5 已下载好' }));

    await wrapper.get('[data-testid="update-later"]').trigger('click');
    expect(wrapper.find('[data-testid="update-banner"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('有任务在跑时不重启；确认后才调主进程', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st({ status: 'ready', latest }));
    const install = vi.spyOn(desktopBridge, 'installUpdate').mockResolvedValue();
    const store = useUpdateStore();
    await store.init();
    // 以后端为准：对话里起的预览不在本地任务缓存里，也要拦
    const getTasks = vi.spyOn(apiClient, 'getTasks')
      .mockResolvedValueOnce({ tasks: [{ task_id: 'chat-preview', state: 'running' } as never] })
      .mockResolvedValueOnce({ tasks: [{ task_id: 't2', state: 'cancelling' } as never] })
      .mockResolvedValue({ tasks: [{ task_id: 't1', state: 'succeeded' } as never] });

    expect(await store.install()).toBe(false);
    expect(appStoreMock.addToast).toHaveBeenCalledWith(expect.objectContaining({ title: '还有 1 个任务在跑' }));
    expect(await store.install()).toBe(false); // 取消清理中也算
    expect(install).not.toHaveBeenCalled();

    expect(await store.install()).toBe(true);
    expect(install).toHaveBeenCalledTimes(1);
    expect(getTasks).toHaveBeenCalledTimes(3);
  });

  it('对话里预览请求还没回来（任务未登记）也拦；对话出片与后端计数重叠时宁可多拦', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st({ status: 'ready', latest }));
    const install = vi.spyOn(desktopBridge, 'installUpdate').mockResolvedValue();
    const getTasks = vi.spyOn(apiClient, 'getTasks').mockResolvedValue({ tasks: [] });
    const store = useUpdateStore();
    await store.init();
    const chat = useAgentSessionStore();
    chat.pendingOps = 1;
    expect(await store.install()).toBe(false);
    chat.pendingOps = 0;
    getTasks.mockResolvedValue({ tasks: [{ task_id: 'r1', state: 'running' } as never] });
    chat.snapshot = { session: { state: 'idle' }, watching_tasks: ['r1'] } as never;
    expect(await store.install()).toBe(false);
    const titles = appStoreMock.addToast.mock.calls.map((c) => c[0].title);
    // r1 在后端 /tasks 里已经数过，对话的 watching_tasks 也算一次 → 报 2。
    // 这是有意接受的重叠：对话出片可能在后端快照之后才登记，那时把 chatWatch 摘掉
    // 就会漏放，重启直接打断正在渲染的片子。多报一个数字只是让用户再确认一次。
    expect(titles.at(-1)).toBe('还有 2 个任务在跑');
    expect(install).not.toHaveBeenCalled();
  });

  it('工作台旧引擎在渲染也拦；旧引擎没起不影响', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st({ status: 'ready', latest }));
    const install = vi.spyOn(desktopBridge, 'installUpdate').mockResolvedValue();
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({ tasks: [] });
    const lt = vi.spyOn(legacyApi, 'listAgentTasks').mockResolvedValue({ tasks: [{ id: 'a1', state: 'running' }], total: 1 });
    const lj = vi.spyOn(legacyApi, 'listJobs').mockResolvedValue({ jobs: [{ id: 'j1', status: 'done', state: 'done' } as never], total: 1 });
    const store = useUpdateStore();
    await store.init();
    expect(await store.install()).toBe(false);
    lt.mockResolvedValue({ tasks: [{ id: 'a1', state: 'paused' }], total: 1 });
    lj.mockRejectedValue(new Error('旧引擎未启动'));
    expect(await store.install()).toBe(true);
    expect(install).toHaveBeenCalledTimes(1);
  });

  it('后端查不到任务列表时退回本地缓存', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st({ status: 'ready', latest }));
    const install = vi.spyOn(desktopBridge, 'installUpdate').mockResolvedValue();
    vi.spyOn(apiClient, 'getTasks').mockRejectedValue(new Error('offline'));
    const store = useUpdateStore();
    await store.init();
    useTaskStore().taskMap = { t1: { task_id: 't1', state: 'queued' } as never };
    expect(await store.install()).toBe(false);
    expect(install).not.toHaveBeenCalled();
  });

  it('上次更新结果只提示一次', async () => {
    const result = { ok: false, from: '2.2.4', to: '2.2.5', message: '更新到 2.2.5 没有装上' };
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st({ lastResult: result }));
    const store = useUpdateStore();
    await store.init();
    push!(st({ lastResult: result, status: 'checking' }));
    const titles = appStoreMock.addToast.mock.calls.map((c) => c[0].title);
    expect(titles.filter((t) => t === '更新没有装上')).toHaveLength(1);
  });

  it('不是安装版：提示条给「打开发布页」，不给「重启并更新」', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st({ status: 'available', canInstall: false, latest }));
    await useUpdateStore().init();
    const wrapper = mount(UpdateBanner);
    expect(wrapper.text()).toContain('打开发布页');
    expect(wrapper.find('[data-testid="update-install"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('手动检查：已是最新版 / 失败都有提示', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(st());
    const check = vi.spyOn(desktopBridge, 'checkForUpdate').mockResolvedValueOnce(st({ status: 'up-to-date' }))
      .mockResolvedValueOnce(st({ status: 'error', message: '连接更新源超时，请检查网络' }));
    const store = useUpdateStore();
    await store.init();
    await store.check();
    await store.check();
    expect(check).toHaveBeenCalledTimes(2);
    const titles = appStoreMock.addToast.mock.calls.map((c) => c[0].title);
    expect(titles).toContain('已经是最新版');
    expect(titles).toContain('检查更新失败');
  });

  it('更新页可保存和清除令牌，密码遮挡且保存后清空输入', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({ output_dir: '', ffmpeg_dir: '', theme: 'dark', llm: {} } as never);
    const save = vi.spyOn(desktopBridge, 'setUpdateGithubToken')
      .mockResolvedValueOnce(st({ tokenConfigured: true }))
      .mockResolvedValueOnce(st({ tokenConfigured: false }));
    useUpdateStore().apply(st({ tokenConfigured: false }));
    const wrapper = mount(SettingsView);
    await flushPromises();
    const input = wrapper.get('[data-testid="update-token-input"]');
    expect(input.attributes('type')).toBe('password');
    expect(wrapper.get('[data-testid="update-token-save"]').attributes('disabled')).toBeDefined();
    await input.setValue('github_pat_page_test');
    await wrapper.get('[data-testid="update-token-save"]').trigger('click');
    await flushPromises();
    expect(save).toHaveBeenCalledWith('github_pat_page_test');
    expect((input.element as HTMLInputElement).value).toBe('');
    expect(wrapper.get('[data-testid="update-token-status"]').text()).toContain('已配置');
    expect(wrapper.text()).not.toContain('github_pat_page_test');
    await wrapper.get('[data-testid="update-token-clear"]').trigger('click');
    await flushPromises();
    expect(save).toHaveBeenLastCalledWith('');
    expect(wrapper.get('[data-testid="update-token-status"]').text()).toContain('未配置');
    wrapper.unmount();
  });

  it('保存令牌失败有提示且清空输入，下载期间不允许改令牌', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({ llm: {} } as never);
    vi.spyOn(desktopBridge, 'setUpdateGithubToken').mockRejectedValue(new Error('本机加密存储不可用'));
    const store = useUpdateStore();
    store.apply(st());
    const wrapper = mount(SettingsView);
    await flushPromises();
    await wrapper.get('[data-testid="update-token-input"]').setValue('ghp_test');
    await wrapper.get('[data-testid="update-token-save"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="update-token-feedback"]').text()).toContain('加密存储不可用');
    expect((wrapper.get('[data-testid="update-token-input"]').element as HTMLInputElement).value).toBe('');
    store.apply(st({ status: 'downloading', tokenConfigured: true }));
    await wrapper.vm.$nextTick();
    expect(wrapper.get('[data-testid="update-token-input"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="update-token-clear"]').attributes('disabled')).toBeDefined();
    wrapper.unmount();
  });

  it('浏览器里（没有桌面桥）：不显示任何更新入口', async () => {
    vi.spyOn(desktopBridge, 'getUpdateState').mockResolvedValue(null);
    const store = useUpdateStore();
    await store.init();
    expect(store.state).toBeNull();
    expect(store.supported).toBe(false);
    expect(store.showBanner).toBe(false);
  });
});
