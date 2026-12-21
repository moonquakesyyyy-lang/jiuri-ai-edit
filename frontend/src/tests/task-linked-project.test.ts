// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import TaskDetailView from '../components/tasks/TaskDetailView.vue';
import { useTaskStore } from '../stores/task-store';
import { useAppStore } from '../stores/app-state';
import { useProjectSpaceStore } from '../stores/project-space-store';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { projectSpaceApi } from '../services/project-space-api';
import { agentSessionApi } from '../services/agent-session-api';
import { apiClient } from '../services/api-client';
import type { ProjectSpaceRecord } from '../services/agent-session-api';

const wrappers: VueWrapper[] = [];
const detail = (session_id: string, archived = 0) => ({ session_id, title: session_id, archived, busy: true } as ProjectSpaceRecord);
beforeEach(() => {
  setActivePinia(createPinia()); useAppStore().currentView = 'tasks';
  const store = useTaskStore();
  store.taskMap = { T1: { task_id: 'T1', client_request_id: 'r', type: 'replicate', state: 'failed', stage: 'failed',
    progress: 0, seq: 1, output_dir: '', created_at: '', updated_at: '', result: null, error: null,
    projects: [{ session_id: 'S1', title: '作品一', archived: false }, { session_id: 'S2', title: '作品二', archived: true }] } };
  store.activeTaskId = 'T1';
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected network')));
});
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()); expect(fetch).not.toHaveBeenCalled(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
function render() {
  const wrapper = mount(TaskDetailView, { global: { stubs: { LogViewer: true } } }); wrappers.push(wrapper); return wrapper;
}
it.each(['S1', 'S2'])('显式选择%s读取详情后导航，归档和busy可查看', async sid => {
  const request = vi.spyOn(projectSpaceApi, 'detail').mockResolvedValue(detail(sid, sid === 'S2' ? 1 : 0));
  const wrapper = render();
  expect(wrapper.get('[data-testid="task-linked-projects"]').text()).toContain('作品二（已归档）');
  await wrapper.get(`[data-testid="task-project-${sid}"]`).trigger('click'); await flushPromises();
  expect(request).toHaveBeenCalledTimes(1); expect(request).toHaveBeenCalledWith(sid);
  expect(useAppStore().currentView).toBe('projects'); expect(useProjectSpaceStore().selected?.session_id).toBe(sid);
});
it('404即使旧selected同id也不导航，并可重试', async () => {
  useProjectSpaceStore().selected = detail('S1');
  vi.spyOn(projectSpaceApi, 'detail').mockRejectedValueOnce(new Error('作品不存在')).mockResolvedValueOnce(detail('S1'));
  const wrapper = render(); await wrapper.get('[data-testid="task-project-S1"]').trigger('click'); await flushPromises();
  expect(useAppStore().currentView).toBe('tasks');
  expect(wrapper.get('[data-testid="task-project-error"]').text()).toBe('作品不存在');
  await wrapper.get('[data-testid="task-project-S1"]').trigger('click'); await flushPromises();
  expect(useAppStore().currentView).toBe('projects');
});
it.each(['task-switch', 'unmount', 'view-switch', 'wrong-id'])('迟到或不匹配详情%s不导航', async mode => {
  let resolve!: (value: ProjectSpaceRecord) => void;
  vi.spyOn(projectSpaceApi, 'detail').mockReturnValue(new Promise(done => { resolve = done; }));
  const wrapper = render(); await wrapper.get('[data-testid="task-project-S1"]').trigger('click');
  expect(wrapper.get('[data-testid="task-project-S2"]').attributes('disabled')).toBeDefined();
  if (mode === 'task-switch') useTaskStore().activeTaskId = null;
  if (mode === 'unmount') wrapper.unmount();
  if (mode === 'view-switch') useAppStore().currentView = 'creation-home';
  resolve(detail(mode === 'wrong-id' ? 'S2' : 'S1')); await flushPromises();
  expect(useAppStore().currentView).toBe(mode === 'view-switch' ? 'creation-home' : 'tasks');
});
it('无关联作品不显示入口', () => {
  useTaskStore().taskMap.T1.projects = []; expect(render().find('[data-testid="task-linked-projects"]').exists()).toBe(false);
});

it('成功mix的每个产物都按输出索引发出派生事件', async () => {
  useTaskStore().taskMap.T1 = { ...useTaskStore().taskMap.T1, type: 'mix', state: 'succeeded',
    result: { output_files: ['first.mp4', 'second.mp4'] } } as any;
  const wrapper = render();
  await wrapper.get('[data-testid="derive-output-plan-0"]').trigger('click');
  await wrapper.get('[data-testid="derive-output-plan-1"]').trigger('click');
  expect(wrapper.emitted('derive-output-plan')).toEqual([['T1', 0], ['T1', 1]]);
});

it('失败及非mix任务不显示派生入口', () => {
  useTaskStore().taskMap.T1 = { ...useTaskStore().taskMap.T1, type: 'replicate', state: 'succeeded',
    result: { output_files: ['replicate.mp4'] } } as any;
  expect(render().find('[data-testid="derive-output-plan-0"]').exists()).toBe(false);
  useTaskStore().taskMap.T1 = { ...useTaskStore().taskMap.T1, type: 'mix', state: 'failed' } as any;
  expect(render().find('[data-testid="derive-output-plan-0"]').exists()).toBe(false);
});

it('部分混剪续做恢复原作品并创建显式确认，不直接提交任务', async () => {
  const task = { task_id: 'T1', state: 'failed', error: { code: 'E_INTERRUPTED' }, partial_resume: {
    version: 1, source_task_id: 'T1', requested_outputs: 3,
    remaining_output_indices: [1, 2], completed_outputs: [{ output_index: 0 }],
  }, projects: [{ session_id: 'S1', title: '作品一', archived: false }] };
  useTaskStore().taskMap.T1 = { ...useTaskStore().taskMap.T1, type: 'mix', ...task } as any;
  vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValue(task as any);
  const space = useProjectSpaceStore();
  vi.spyOn(space, 'open').mockImplementation(async sid => { space.selected = detail(sid); space.error = ''; });
  vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue({
    session: { session_id: 'S1' },
  } as any);
  const agent = useAgentSessionStore(); agent.sessionId = '';
  const opened = vi.spyOn(agent, 'openProject').mockImplementation(async sid => {
    agent.sessionId = sid; agent.snapshot = { session: { session_id: sid } } as any; return true;
  });
  const create = vi.spyOn(apiClient, 'createTask');
  vi.spyOn(agent, 'callTool').mockResolvedValue({ ok: true, result: {
    requires_confirmation: true, confirmation: { confirmation_id: 'C1', action: 'retry_execution' },
  } } as any);
  const refresh = vi.spyOn(agent, 'refresh').mockImplementation(async () => {
    agent.snapshot = { session: { session_id: 'S1' }, pending_confirmations: [{ confirmation_id: 'C1' }] } as any;
  });
  const wrapper = render();
  expect(wrapper.get('[data-testid="partial-mix-resume"]').text()).toContain('已完成 1 / 3 条');
  await wrapper.get('[data-testid="resume-partial-mix"]').trigger('click'); await flushPromises();
  expect(apiClient.getTaskSnapshot).toHaveBeenCalledWith('T1');
  expect(space.open).toHaveBeenCalled();
  expect(opened).toHaveBeenCalledWith('S1', 'agent');
  expect(agent.callTool).toHaveBeenCalledWith('retry_execution', { task_id: 'T1' });
  expect(refresh).toHaveBeenCalled();
  expect(useAppStore().currentView).toBe('creation-home');
  expect(useAgentSessionStore().pendingConfirmations).toHaveLength(1);
  expect(create).not.toHaveBeenCalled();
});
it('读取中重复点击仅请求一次，失败后入口恢复', async () => {
  let reject!: (error: Error) => void;
  const request = vi.spyOn(projectSpaceApi, 'detail').mockReturnValue(new Promise((_resolve, fail) => { reject = fail; }));
  const wrapper = render();
  await wrapper.get('[data-testid="task-project-S1"]').trigger('click');
  await wrapper.get('[data-testid="task-project-S1"]').trigger('click');
  await wrapper.get('[data-testid="task-project-S2"]').trigger('click');
  expect(request).toHaveBeenCalledTimes(1);
  reject(new Error('读取超时')); await flushPromises();
  expect(wrapper.get('[data-testid="task-project-S1"]').attributes('disabled')).toBeUndefined();
  expect(wrapper.get('[data-testid="task-project-S2"]').attributes('disabled')).toBeUndefined();
  expect(useAppStore().currentView).toBe('tasks');
});
