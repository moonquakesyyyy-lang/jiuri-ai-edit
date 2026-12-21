// @vitest-environment happy-dom
/**
 * 10/30 验收：成片「播放预览」黑屏。原因是把本机路径当 <video src> 用，
 * http 页面不能读 file://。预览必须走后端签名流，拿不到就说清楚并给出系统播放器入口。
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import VideoPreviewModal from '../components/common/VideoPreviewModal.vue';
import TaskMonitorView from '../views/TaskMonitorView.vue';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { useTaskStore } from '../stores/task-store';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useAppStore } from '../stores/app-state';
import { useProjectSpaceStore } from '../stores/project-space-store';
import TaskDetailView from '../components/tasks/TaskDetailView.vue';
import { outputDerivationApi } from '../services/output-derivation-api';

const PATH = 'D:\\九日AI剪辑输出\\九日AI剪辑_复刻_01.mp4';

afterEach(() => vi.restoreAllMocks());

it.each(['close', 'switch', 'new-preview'])('预览%s丢弃迟到媒体响应', async action => {
  setActivePinia(createPinia()); const store = useTaskStore(); store.activeTaskId = 't1';
  let finish!: (value: string) => void;
  vi.spyOn(apiClient, 'getOutputMediaUrl').mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce('http://localhost/new.mp4');
  const wrapper = mount(TaskMonitorView, { global: { stubs: { TaskListView: true, TaskDetailView: true } } });
  wrapper.getComponent(TaskDetailView).vm.$emit('preview-video', PATH, 't1', 0, 4.5); await flushPromises();
  expect(wrapper.getComponent(VideoPreviewModal).props('initialTime')).toBe(4.5);
  if (action === 'close') wrapper.getComponent(VideoPreviewModal).vm.$emit('close');
  if (action === 'switch') store.activeTaskId = 't2';
  if (action === 'new-preview') wrapper.getComponent(TaskDetailView).vm.$emit('preview-video', PATH, 't1', 1);
  await flushPromises(); finish('http://localhost/old.mp4'); await flushPromises();
  const modal = wrapper.getComponent(VideoPreviewModal);
  expect(modal.props('videoUrl')).toBe(action === 'new-preview' ? 'http://localhost/new.mp4' : '');
  expect(modal.props('isOpen')).toBe(action === 'new-preview');
  expect(modal.props('initialTime')).toBe(0); wrapper.unmount();
});

describe('VideoPreviewModal', () => {
  it('不把本机路径 / file:// 交给 <video>，改为提示 + 系统播放器入口', async () => {
    const open = vi.spyOn(desktopBridge, 'openPath').mockResolvedValue(undefined as never);
    const wrapper = mount(VideoPreviewModal, {
      props: { isOpen: true, asset: null, videoUrl: 'file:///D:/x.mp4', filePath: PATH },
    });
    expect(wrapper.find('video').exists()).toBe(false);
    expect(wrapper.text()).toContain('没有可用的播放地址');
    expect(wrapper.text()).toContain('九日AI剪辑_复刻_01.mp4');
    const btn = wrapper.findAll('button').find((b) => b.text().includes('用系统播放器打开'))!;
    await btn.trigger('click');
    expect(open).toHaveBeenCalledWith(PATH);
    const folder = wrapper.findAll('button').find((b) => b.text().includes('打开所在文件夹'))!;
    await folder.trigger('click');
    expect(open).toHaveBeenLastCalledWith('D:\\九日AI剪辑输出');
  });

  it('http 地址正常交给播放器；播放出错时显示原因', async () => {
    const wrapper = mount(VideoPreviewModal, {
      props: { isOpen: true, asset: null, videoUrl: 'http://127.0.0.1:1/api/v1/tasks/t/outputs/0/media?sig=x', filePath: PATH },
    });
    const video = wrapper.find('video');
    expect(video.attributes('src')).toContain('/outputs/0/media');
    await video.trigger('error');
    expect(wrapper.text()).toContain('视频加载失败');
  });

  it('Esc 和「关闭」都能关掉', async () => {
    const wrapper = mount(VideoPreviewModal, { props: { isOpen: true, asset: null, filePath: PATH } });
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    expect(wrapper.emitted('close')).toHaveLength(1);
    await wrapper.find('button[aria-label="关闭预览"]').trigger('click');
    expect(wrapper.emitted('close')).toHaveLength(2);
    expect(wrapper.find('button[aria-label="关闭预览"]').text()).toContain('关闭');
  });
});

describe('任务页成片预览', () => {
  it('用快照里的签名地址播放，而不是本机路径', async () => {
    setActivePinia(createPinia());
    vi.spyOn(apiClient, 'getOutputMediaUrl').mockResolvedValue('http://127.0.0.1:9/api/v1/tasks/t1/outputs/0/media?exp=1&sig=s');
    const wrapper = mount(TaskMonitorView, {
      global: { stubs: { TaskListView: true, TaskDetailView: { template: '<button class="pv" @click="$emit(\'preview-video\', \'' + PATH.replace(/\\/g, '\\\\') + '\', \'t1\', 0)">pv</button>' } } },
    });
    await wrapper.find('.pv').trigger('click');
    await flushPromises();
    expect(apiClient.getOutputMediaUrl).toHaveBeenCalledWith('t1', 0);
    expect(wrapper.find('video').attributes('src')).toBe('http://127.0.0.1:9/api/v1/tasks/t1/outputs/0/media?exp=1&sig=s');
  });
});

describe('派生方案确认对话框', () => {
  it('显示父产物，核验完成后要求显式确认替换', async () => {
    setActivePinia(createPinia());
    const tasks = useTaskStore();
    tasks.taskMap.t1 = { task_id: 't1', type: 'mix', state: 'succeeded', stage: 'done', progress: 100, seq: 1,
      output_dir: '', created_at: '', updated_at: '', error: null, client_request_id: 'req',
      result: { output_files: ['first.mp4', 'second.mp4'] }, projects: [{ session_id: 's1', title: '关联作品', archived: false }] } as any;
    tasks.activeTaskId = 't1';
    const sessions = useAgentSessionStore();
    sessions.sessionId = 's1';
    sessions.snapshot = { session: { session_id: 's1', plan_revision: 4 }, plan: { session_id: 's1', revision: 4 } } as any;
    const prepare = vi.spyOn(outputDerivationApi, 'prepare').mockResolvedValue({ source_version: '{"digest":"version"}',
      summary: { parent_task_id: 't1', output_index: 1, shots: 3, duration: 6, width: 320, height: 568,
        fps: 25, output_sha256: 'a'.repeat(64) } });
    const plan = vi.spyOn(outputDerivationApi, 'plan');
    const openProject = vi.spyOn(useProjectSpaceStore(), 'open').mockResolvedValue();
    const app = useAppStore(); app.currentView = 'tasks';
    const wrapper = mount(TaskMonitorView, { global: { stubs: { TaskListView: true, VideoPreviewModal: true } } });
    wrapper.getComponent(TaskDetailView).vm.$emit('derive-output-plan', 't1', 1);
    await flushPromises();
    const dialog = wrapper.get('[data-testid="derive-output-plan-dialog"]');
    expect(dialog.get('[data-testid="derive-parent-task"]').text()).toBe('t1');
    expect(dialog.get('[data-testid="derive-output-index"]').text()).toBe('第 2 条');
    expect(dialog.get('[data-testid="derive-output-name"]').text()).toBe('second.mp4');
    expect((dialog.get('[data-testid="derive-prepare-confirm"]').element as HTMLButtonElement).disabled).toBe(false);
    await dialog.get('[data-testid="derive-prepare-confirm"]').trigger('click');
    await flushPromises();
    expect(prepare).toHaveBeenCalledWith('s1', { parent_task_id: 't1', output_index: 1 });
    expect(dialog.get('[data-testid="derive-plan-confirm"]').attributes('disabled')).toBeDefined();
    await dialog.get('[data-testid="derive-replace-confirm"]').setValue(true);
    expect(dialog.get('[data-testid="derive-plan-confirm"]').attributes('disabled')).toBeUndefined();
    expect(plan).not.toHaveBeenCalled();
    expect(useAppStore().currentView).toBe('tasks');
    expect(openProject).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('跨项目入口提示显式查看关联作品，不自动导航或启用确认', async () => {
    setActivePinia(createPinia());
    const tasks = useTaskStore();
    tasks.taskMap.t2 = { task_id: 't2', type: 'mix', state: 'succeeded', stage: 'done', progress: 100, seq: 1,
      output_dir: '', created_at: '', updated_at: '', error: null, client_request_id: 'req',
      result: { output_files: ['out.mp4'] }, projects: [{ session_id: 'owner', title: '原作品', archived: false }] } as any;
    tasks.activeTaskId = 't2';
    const sessions = useAgentSessionStore(); sessions.sessionId = 'other';
    sessions.snapshot = { session: { session_id: 'other', plan_revision: 2 }, plan: { revision: 2 } } as any;
    const space = useProjectSpaceStore();
    vi.spyOn(space, 'open').mockImplementation(async sessionId => { space.selected = { session_id: sessionId } as any; });
    const app = useAppStore(); app.currentView = 'tasks';
    const wrapper = mount(TaskMonitorView, { global: { stubs: { TaskListView: true, VideoPreviewModal: true } } });
    wrapper.getComponent(TaskDetailView).vm.$emit('derive-output-plan', 't2', 0);
    await flushPromises();
    const dialog = wrapper.get('[data-testid="derive-output-plan-dialog"]');
    expect(dialog.find('[data-testid="derive-linked-project-required"]').exists()).toBe(true);
    expect(dialog.find('[data-testid="derive-replace-confirm"]').exists()).toBe(false);
    expect((dialog.get('[data-testid="derive-prepare-confirm"]').element as HTMLButtonElement).disabled).toBe(true);
    expect(useAppStore().currentView).toBe('tasks');
    wrapper.unmount();
  });
});
