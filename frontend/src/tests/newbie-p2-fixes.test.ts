// @vitest-environment happy-dom
/**
 * 10/31 小白验收 P2（docs/evidence/newbie-acceptance/newbie-20261031-1319/REPORT.md）：
 * - P2-1 页头引擎状态冷启动后自己刷新；Agent 卡片「重新检查」顺带刷新页头
 * - P2-2 同一任务终态提示只弹一次；同文案进度 tick 只留一行日志
 * - P2-4 成片「打开目录」打开所在文件夹（选中文件），而不是把 mp4 交给播放器
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { useAppStore } from '../stores/app-state';
import { useAgentStore } from '../stores/agent-store';
import { useTaskStore } from '../stores/task-store';
import { apiClient } from '../services/api-client';
import { desktopBridge, parentDirOf } from '../services/desktop-bridge';
import { TaskEventSubscriber } from '../services/sse-client';
import { BUILD_APP_VERSION } from '../build-info';
import AgentPromptInput from '../components/agent/AgentPromptInput.vue';
import type { TaskSnapshot } from '../types/task';

const baseHealth = {
  status: 'ok', app_version: BUILD_APP_VERSION, api_version: 'v1', desktop: true,
  ffmpeg_available: true, ffprobe_available: true,
  capabilities: { mix: { available: true }, replicate: { available: true }, agent_plan: { available: true } },
} as any;

function snap(taskId: string, state: string, seq = 1): TaskSnapshot {
  const now = new Date().toISOString();
  return {
    task_id: taskId, client_request_id: 'req_x', type: 'mix', state, stage: 'done',
    progress: 100, seq, output_dir: 'D:\\out', result: null, error: null,
    created_at: now, updated_at: now,
  } as unknown as TaskSnapshot;
}

describe('P2-1 页头引擎状态自动复查', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.useFakeTimers();
  });
  afterEach(() => {
    useAppStore().stopHealthAutoRefresh();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('原引擎未就绪时每 5s 复查，就绪后降到 60s，且后台复查不闪「探查中」', async () => {
    vi.spyOn(apiClient, 'getHealth').mockResolvedValue(baseHealth);
    const legacy = vi.spyOn(apiClient, 'getLegacyStatus')
      .mockResolvedValue({ available: false, status: 'starting', error: '原引擎未连接' } as any);
    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue({ ready: true, configured: true });
    const store = useAppStore();
    await store.checkHealth();
    expect(store.engineFullyReady).toBe(false);

    store.startHealthAutoRefresh();
    store.startHealthAutoRefresh(); // 重复启动不叠加定时器
    const loadingSeen: boolean[] = [];
    vi.mocked(apiClient.getHealth).mockImplementation(async () => {
      loadingSeen.push(store.healthLoading);
      return baseHealth;
    });

    await vi.advanceTimersByTimeAsync(5000);
    expect(legacy).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(5000);
    expect(legacy).toHaveBeenCalledTimes(3);
    expect(loadingSeen.every((v) => v === false)).toBe(true);

    // 原引擎起来了：下一轮复查后页头变「引擎就绪」
    legacy.mockResolvedValue({ available: true, status: 'running' } as any);
    await vi.advanceTimersByTimeAsync(5000);
    expect(store.engineFullyReady).toBe(true);
    const callsWhenReady = legacy.mock.calls.length;

    // 就绪后 5s 不再复查，60s 才复查一次
    await vi.advanceTimersByTimeAsync(5000);
    expect(legacy).toHaveBeenCalledTimes(callsWhenReady);
    await vi.advanceTimersByTimeAsync(55000);
    expect(legacy).toHaveBeenCalledTimes(callsWhenReady + 1);

    store.stopHealthAutoRefresh();
    await vi.advanceTimersByTimeAsync(120000);
    expect(legacy).toHaveBeenCalledTimes(callsWhenReady + 1);
  });

  it('后台复查失败时报离线，恢复后清掉错误', async () => {
    const health = vi.spyOn(apiClient, 'getHealth').mockRejectedValue(new Error('连接被拒绝'));
    vi.spyOn(apiClient, 'getLegacyStatus').mockResolvedValue({ available: true, status: 'running' } as any);
    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue({ ready: true, configured: true });
    const store = useAppStore();
    store.startHealthAutoRefresh();
    await vi.advanceTimersByTimeAsync(5000);
    expect(store.healthError).toBe('连接被拒绝');
    health.mockResolvedValue(baseHealth);
    await vi.advanceTimersByTimeAsync(5000);
    expect(store.healthError).toBeNull();
    expect(store.engineFullyReady).toBe(true);
  });

  it('Agent 卡片「重新检查」同时刷新页头健康状态', async () => {
    vi.useRealTimers();
    const agentStore = useAgentStore();
    const appStore = useAppStore();
    agentStore.agentStatus = { ready: false, configured: false, reason: '模型未配置' } as any;
    const init = vi.spyOn(agentStore, 'initialize').mockResolvedValue();
    const health = vi.spyOn(appStore, 'checkHealth').mockResolvedValue();
    const wrapper = mount(AgentPromptInput);
    const btn = wrapper.findAll('button').find((b) => b.text().includes('重新检查'));
    expect(btn).toBeTruthy();
    await btn!.trigger('click');
    await flushPromises();
    expect(init).toHaveBeenCalledTimes(1);
    expect(health).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });
});

describe('P2-2 任务终态提示与进度日志不重复', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiClient.setMockEnabled(false);
  });
  afterEach(() => {
    useTaskStore().stopAllSubscriptions();
    vi.restoreAllMocks();
  });

  it('同一任务完成后再点开（重新 trackTask），不会再弹一次「全部完成」', async () => {
    const taskStore = useTaskStore();
    const appStore = useAppStore();
    const getSnap = vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValue(snap('task_a', 'succeeded', 9));

    await taskStore.trackTask('task_a');
    await taskStore.trackTask('task_a');
    await taskStore.trackTask('task_a');
    const done = appStore.toasts.filter((t) => t.title === '出片任务全部完成！');
    expect(done).toHaveLength(1);
    expect(getSnap).toHaveBeenCalledTimes(3);
  });

  it('列表里点开本地已知是终态的旧任务：只同步快照，不弹提示', async () => {
    const taskStore = useTaskStore();
    const appStore = useAppStore();
    taskStore.taskMap.task_old = snap('task_old', 'succeeded', 3);
    vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValue(snap('task_old', 'succeeded', 3));
    await taskStore.trackTask('task_old');
    expect(appStore.toasts.filter((t) => t.title === '出片任务全部完成！')).toHaveLength(0);
  });

  it('同一块 SSE 数据里出现多个终态帧，onComplete 只回调一次且停止解析后续帧', async () => {
    vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValue(snap('task_b', 'running', 0));
    vi.spyOn(apiClient, 'getBootstrap').mockReturnValue({ apiBaseUrl: 'http://127.0.0.1:1', sessionToken: '' } as any);
    const frame = (seq: number, state: string, message: string) =>
      `data: ${JSON.stringify({ task_id: 'task_b', seq, state, stage: 'x', progress: 100, message, timestamp: new Date().toISOString(), result: null, error: null })}\n\n`;
    const body = frame(1, 'running', 'a') + frame(2, 'succeeded', 'done') + frame(3, 'succeeded', 'done-again');
    const encoder = new TextEncoder();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: new ReadableStream({
        start(controller) { controller.enqueue(encoder.encode(body)); controller.close(); },
      }),
    }));
    const onComplete = vi.fn();
    const onEvent = vi.fn();
    const sub = new TaskEventSubscriber('task_b', { onComplete, onEvent });
    await sub.start();
    await vi.waitFor(() => expect(onComplete).toHaveBeenCalled());
    await flushPromises();
    expect(onComplete).toHaveBeenCalledTimes(1);
    expect(onEvent.mock.calls.map((c) => c[0].seq)).toEqual([1, 2]);
    vi.unstubAllGlobals();
  });

  it('同文案的连续进度 tick（不同 seq）只保留一行，换文案才追加', async () => {
    const taskStore = useTaskStore();
    vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValue(snap('task_c', 'running', 0));
    vi.spyOn(apiClient, 'getBootstrap').mockReturnValue({ apiBaseUrl: 'http://127.0.0.1:1', sessionToken: '' } as any);
    const msgs = [
      '第 1/2 个视频：渲染中（第 1/8 段）',
      '第 1/2 个视频：渲染中（第 1/8 段）',
      '第 1/2 个视频：渲染中（第 1/8 段）',
      '第 1/2 个视频：渲染中（第 1/8 段）',
      '第 1/2 个视频：片段 2/8',
    ];
    const body = msgs.map((m, i) =>
      `data: ${JSON.stringify({ task_id: 'task_c', seq: i + 1, state: 'running', stage: 'rendering', progress: 3 + i, message: m, timestamp: new Date().toISOString(), result: null, error: null })}\n\n`).join('');
    const encoder = new TextEncoder();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: new ReadableStream({
        start(controller) { controller.enqueue(encoder.encode(body)); controller.close(); },
      }),
    }));
    await taskStore.trackTask('task_c');
    await vi.waitFor(() =>
      expect(taskStore.logsMap.task_c.some((l) => l.message === '第 1/2 个视频：片段 2/8')).toBe(true));
    const rendering = taskStore.logsMap.task_c.filter((l) => l.message === '第 1/2 个视频：渲染中（第 1/8 段）');
    expect(rendering).toHaveLength(1);
    expect(rendering[0].seq).toBe(4);
    vi.unstubAllGlobals();
  });
});

describe('P2-4 成片「打开目录」打开所在文件夹', () => {
  const file = 'C:\\Users\\Demo\\Videos\\九日AI剪辑输出\\九日AI剪辑_复刻_20261031_132900_01.mp4';
  const dir = 'C:\\Users\\Demo\\Videos\\九日AI剪辑输出';

  beforeEach(() => {
    setActivePinia(createPinia());
    delete (window as any).pywebview;
    delete (window as any).jiuriDesktop;
  });
  afterEach(() => {
    delete (window as any).pywebview;
    delete (window as any).jiuriDesktop;
    vi.restoreAllMocks();
  });

  it('parentDirOf 处理盘符根、POSIX 与尾斜杠', () => {
    expect(parentDirOf(file)).toBe(dir);
    expect(parentDirOf('C:\\a.mp4')).toBe('C:\\');
    expect(parentDirOf('/media/a.mp4')).toBe('/media');
    expect(parentDirOf('/a.mp4')).toBe('/');
    expect(parentDirOf('a.mp4')).toBe('');
  });

  it('Electron 有 showItemInFolder：调用它（选中文件），不调用 openPath', async () => {
    const openPath = vi.fn().mockResolvedValue(file);
    const showItemInFolder = vi.fn().mockResolvedValue(file);
    (window as any).jiuriDesktop = { host: 'electron', openPath, showItemInFolder };
    await useTaskStore().revealOutputFile(file);
    expect(showItemInFolder).toHaveBeenCalledWith(file);
    expect(openPath).not.toHaveBeenCalled();
  });

  it('旧 preload 没有 showItemInFolder：openPath 收到父目录而不是 mp4', async () => {
    const openPath = vi.fn().mockResolvedValue(dir);
    (window as any).jiuriDesktop = { host: 'electron', openPath };
    await useTaskStore().revealOutputFile(file);
    expect(openPath).toHaveBeenCalledWith(dir);
  });

  it('pywebview 宿主同样传父目录', async () => {
    const openPath = vi.fn().mockResolvedValue(true);
    (window as any).pywebview = { api: { openPath } };
    await desktopBridge.revealInFolder(file);
    expect(openPath).toHaveBeenCalledWith(dir);
  });

  it('无宿主时给出错误提示，不静默失败', async () => {
    const store = useTaskStore();
    await store.revealOutputFile(file);
    expect(useAppStore().toasts.some((t) => t.title === '打开目录失败')).toBe(true);
  });

  it('任务详情成片行的「打开目录」走 revealOutputFile', async () => {
    const { default: TaskDetailView } = await import('../components/tasks/TaskDetailView.vue');
    const taskStore = useTaskStore();
    const s = snap('task_r', 'succeeded', 5) as any;
    s.type = 'replicate';
    s.result = { output_files: [file] };
    taskStore.taskMap.task_r = s;
    taskStore.activeTaskId = 'task_r';
    const reveal = vi.spyOn(taskStore, 'revealOutputFile').mockResolvedValue();
    const wrapper = mount(TaskDetailView);
    const btn = wrapper.findAll('button').find((b) => b.text() === '打开目录');
    expect(btn).toBeTruthy();
    await btn!.trigger('click');
    expect(reveal).toHaveBeenCalledWith(file);
    wrapper.unmount();
  });
});
