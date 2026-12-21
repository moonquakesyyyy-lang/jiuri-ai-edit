// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia, type Pinia } from 'pinia';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import TaskListView from '../components/tasks/TaskListView.vue';
import { apiClient } from '../services/api-client';
import { mockBackend } from '../services/mock-server';
import { useTaskStore } from '../stores/task-store';
import type {
  TaskCategory,
  TaskDeletionResult,
  TaskProject,
  TaskSnapshot,
} from '../types/task';

const PROJECT_A: TaskProject = {
  session_id: 'sess_project_books_123456',
  title: '图书带货混剪',
  archived: false,
};
const PROJECT_B: TaskProject = {
  session_id: 'sess_project_pages_987654',
  title: '书页翻拍合集',
  archived: false,
};

const CATEGORY_FOCUS: TaskCategory = {
  category_id: 'cat_focus',
  name: '重点书',
  revision: 3,
  task_count: 2,
};
const CATEGORY_BACKUP: TaskCategory = {
  category_id: 'cat_backup',
  name: '备选书',
  revision: 1,
  task_count: 0,
};

function makeTask(id: string, overrides: Partial<TaskSnapshot> = {}): TaskSnapshot {
  return {
    task_id: id,
    client_request_id: `req_${id}`,
    type: 'mix',
    state: 'succeeded',
    stage: '渲染完成',
    progress: 100,
    seq: 1,
    output_dir: 'D:\\输出',
    result: { output_files: [`D:\\输出\\${id}.mp4`] },
    error: null,
    created_at: '2026-11-14T10:00:00+08:00',
    updated_at: '2026-11-14T10:10:00+08:00',
    session_id: PROJECT_A.session_id,
    project_title: PROJECT_A.title,
    projects: [PROJECT_A, PROJECT_B],
    category_id: CATEGORY_FOCUS.category_id,
    category_name: CATEGORY_FOCUS.name,
    history_hidden: false,
    ...overrides,
  };
}

function resultFor(taskId: string, overrides: Partial<TaskDeletionResult> = {}): TaskDeletionResult {
  return {
    task_id: taskId,
    deleted: true,
    removed_files: [],
    retained_files: [],
    cleanup_errors: [],
    ...overrides,
  };
}

let pinia: Pinia;
let wrappers: VueWrapper[] = [];

function render(): VueWrapper {
  const wrapper = mount(TaskListView, { global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}

function mockCategories() {
  return vi.spyOn(apiClient, 'getTaskCategories').mockResolvedValue({
    categories: [{ ...CATEGORY_FOCUS }, { ...CATEGORY_BACKUP }],
    projects: [PROJECT_A, PROJECT_B],
    total: 4,
  });
}

beforeEach(() => {
  apiClient.setMockEnabled(false);
  pinia = createPinia();
  setActivePinia(pinia);
  mockCategories();
});

afterEach(() => {
  useTaskStore().stopAllSubscriptions();
  wrappers.forEach((wrapper) => wrapper.unmount());
  wrappers = [];
  vi.restoreAllMocks();
});

describe('任务记录分类管理', () => {
  it('按真实项目标题显示，并支持项目、分类、状态和文本组合筛选', async () => {
    const getTasks = vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [
        makeTask('task_a1'),
        makeTask('task_b1', {
          session_id: PROJECT_B.session_id,
          project_title: PROJECT_B.title,
          category_id: CATEGORY_BACKUP.category_id,
          category_name: CATEGORY_BACKUP.name,
        }),
        makeTask('task_speech', {
          type: 'speech_render',
          session_id: PROJECT_B.session_id,
          project_title: '口播成片项目',
        }),
      ],
      count: 3,
      total: 3,
      has_more: false,
    });

    const wrapper = render();
    await flushPromises();

    expect(wrapper.text()).toContain('图书带货混剪');
    expect(wrapper.text()).toContain('书页翻拍合集');
    expect(wrapper.text()).toContain('重点书');
    expect(wrapper.text()).toContain('口播成片');
    expect(wrapper.text()).not.toContain('123456');

    await wrapper.get('[data-testid="project-filter"]').setValue(PROJECT_B.session_id);
    await wrapper.get('[data-testid="category-filter"]').setValue(CATEGORY_FOCUS.category_id);
    await wrapper.get('[data-testid="state-filter"]').setValue('failed');
    await wrapper.get('[data-testid="task-search"]').setValue('书页');
    await wrapper.get('[data-testid="task-search-form"]').trigger('submit');
    await flushPromises();

    expect(getTasks).toHaveBeenLastCalledWith({
      limit: 50,
      offset: 0,
      query: '书页',
      state: 'failed',
      session_id: PROJECT_B.session_id,
      category_id: CATEGORY_FOCUS.category_id,
    });
  });

  it('命名分类可创建、重命名、删除，删除分类后任务仍在列表中', async () => {
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [makeTask('task_a1')],
      count: 1,
      total: 1,
      has_more: false,
    });
    const createCategory = vi.spyOn(apiClient, 'createTaskCategory').mockResolvedValue({
      category_id: 'cat_new',
      name: '新书',
      revision: 1,
      task_count: 0,
    });
    const renameCategory = vi.spyOn(apiClient, 'renameTaskCategory').mockResolvedValue({
      ...CATEGORY_FOCUS,
      name: '重点书目',
      revision: 4,
      task_count: 5,
    });
    const deleteCategory = vi.spyOn(apiClient, 'deleteTaskCategory').mockResolvedValue({
      deleted: true,
      category_id: CATEGORY_FOCUS.category_id,
    });

    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="toggle-category-manager"]').trigger('click');

    await wrapper.get('[data-testid="new-category-name"]').setValue('新书');
    await wrapper.get('.category-create').trigger('submit');
    await flushPromises();
    expect(createCategory).toHaveBeenCalledWith('新书', expect.any(String));
    expect(wrapper.text()).toContain('新书');

    await wrapper.get('[data-testid="rename-category-cat_focus"]').trigger('click');
    await wrapper.get('[data-testid="rename-category-input"]').setValue('重点书目');
    await wrapper.get('[data-testid="save-category-name"]').trigger('click');
    await flushPromises();
    expect(renameCategory).toHaveBeenCalledWith('cat_focus', '重点书目', 3);
    expect(wrapper.text()).toContain('重点书目');
    expect(wrapper.get('[data-testid="category-row-cat_focus"]').text()).toContain('5');

    await wrapper.get('[data-testid="delete-category-cat_focus"]').trigger('click');
    await wrapper.get('[data-testid="confirm-delete-category-cat_focus"]').trigger('click');
    await flushPromises();
    expect(deleteCategory).toHaveBeenCalledWith('cat_focus', 4);
    expect(wrapper.text()).toContain('图书带货混剪');
    expect(wrapper.find('[data-testid="category-row-cat_focus"]').exists()).toBe(false);
  });

  it('创建分类超时后重试复用同一 UUID', async () => {
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [makeTask('task_a1')],
      count: 1,
      total: 1,
      has_more: false,
    });
    const createCategory = vi.spyOn(apiClient, 'createTaskCategory')
      .mockRejectedValueOnce(new Error('请求已停止或超时'))
      .mockResolvedValueOnce({
        category_id: 'cat_retry',
        name: '重试分类',
        revision: 1,
        task_count: 0,
      });

    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="toggle-category-manager"]').trigger('click');
    await wrapper.get('[data-testid="new-category-name"]').setValue('重试分类');
    await wrapper.get('.category-create').trigger('submit');
    await flushPromises();
    expect(wrapper.get('[data-testid="task-action-error"]').text()).toContain('超时');

    await wrapper.get('.category-create').trigger('submit');
    await flushPromises();

    expect(createCategory).toHaveBeenCalledTimes(2);
    const firstRequestId = createCategory.mock.calls[0][1];
    expect(firstRequestId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(createCategory.mock.calls[1][1]).toBe(firstRequestId);
  });

  it('勾选历史任务后可归入命名分类，列表标记与选择状态同步更新', async () => {
    const task = makeTask('task_a1');
    const updatedTask = {
      ...task,
      category_id: CATEGORY_BACKUP.category_id,
      category_name: CATEGORY_BACKUP.name,
    };
    vi.spyOn(apiClient, 'getTasks')
      .mockResolvedValueOnce({ tasks: [task], count: 1, total: 1, has_more: false })
      .mockResolvedValue({ tasks: [updatedTask], count: 1, total: 1, has_more: false });
    const assignCategory = vi.spyOn(apiClient, 'assignTaskCategory').mockResolvedValue({
      updated: ['task_a1'],
      category_id: CATEGORY_BACKUP.category_id,
    });

    const wrapper = render();
    await flushPromises();

    await wrapper.get('[data-testid="task-select-task_a1"]').setValue(true);
    await wrapper.get('[data-testid="assign-category"]').setValue(CATEGORY_BACKUP.category_id);
    await wrapper.get('[data-testid="assign-category-button"]').trigger('click');
    await flushPromises();

    expect(assignCategory).toHaveBeenCalledWith(['task_a1'], CATEGORY_BACKUP.category_id);
    expect(wrapper.text()).toContain('备选书');
    expect(wrapper.find('[data-testid="selection-bar"]').exists()).toBe(false);
    expect(useTaskStore().taskMap.task_a1.category_name).toBe('备选书');
  });

  it('行标题优先显示成片文件名，缺失时回退中文类型和短 ID', async () => {
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [
        makeTask('task_file_first', {
          result: { output_files: ['D:\\输出\\2026\\成片A.mp4'] },
        }),
        makeTask('task_output_name', {
          result: {
            output_files: [],
            outputs: [{ path: 'D:\\输出\\口播成片B.mp4', name: '口播成片B.mp4' }],
          },
        }),
        makeTask('task_fallback_12345678', { result: null }),
      ],
      count: 3,
      total: 3,
      has_more: false,
    });

    const wrapper = render();
    await flushPromises();

    const titles = wrapper.findAll('.task-title');
    expect(titles.map((item) => item.text())).toEqual(expect.arrayContaining([
      '成片A.mp4',
      '口播成片B.mp4',
      '混剪 · #12345678',
    ]));
    const fallback = titles.find((item) => item.text() === '混剪 · #12345678');
    expect(fallback?.attributes('title')).toContain('task_fallback_12345678');
  });

  it('组头复选框只选择本组任务', async () => {
    const groupA = [
      makeTask('task_group_a1', {
        created_at: '2026-11-14T12:00:00+08:00',
        project_title: PROJECT_A.title,
      }),
      makeTask('task_group_a2', {
        created_at: '2026-11-14T11:00:00+08:00',
        project_title: PROJECT_A.title,
      }),
    ];
    const groupB = makeTask('task_group_b1', {
      created_at: '2026-11-14T10:00:00+08:00',
      session_id: PROJECT_B.session_id,
      project_title: PROJECT_B.title,
    });
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [...groupA, groupB],
      count: 3,
      total: 3,
      has_more: false,
    });

    const wrapper = render();
    await flushPromises();

    await wrapper.get('[data-testid="select-group-0"]').setValue(true);
    await nextTick();

    expect(wrapper.get('[data-testid="selection-bar"]').text()).toContain('已选 2 条');
    expect((wrapper.get('[data-testid="task-select-task_group_a1"]').element as HTMLInputElement).checked).toBe(true);
    expect((wrapper.get('[data-testid="task-select-task_group_a2"]').element as HTMLInputElement).checked).toBe(true);
    expect((wrapper.get('[data-testid="task-select-task_group_b1"]').element as HTMLInputElement).checked).toBe(false);
  });

  it('移除前显示确认面板，取消、切换任务或筛选都会收起确认', async () => {
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [makeTask('task_a1'), makeTask('task_b1', { project_title: PROJECT_B.title })],
      count: 2,
      total: 2,
      has_more: false,
    });
    const deleteTask = vi.spyOn(apiClient, 'deleteTask');
    const store = useTaskStore();
    vi.spyOn(store, 'trackTask').mockImplementation(async (taskId: string) => {
      store.activeTaskId = taskId;
    });

    const wrapper = render();
    await flushPromises();

    await wrapper.get('[data-testid="remove-task-task_a1"]').trigger('click');
    expect(wrapper.find('[data-testid="removal-confirm"]').exists()).toBe(true);
    expect(deleteTask).not.toHaveBeenCalled();

    await wrapper.get('[data-testid="cancel-removal"]').trigger('click');
    expect(wrapper.find('[data-testid="removal-confirm"]').exists()).toBe(false);

    await wrapper.get('[data-testid="remove-task-task_a1"]').trigger('click');
    await wrapper.findAll('.task-item')[1].trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="removal-confirm"]').exists()).toBe(false);

    await wrapper.get('[data-testid="remove-task-task_a1"]').trigger('click');
    await wrapper.get('[data-testid="state-filter"]').setValue('failed');
    await flushPromises();
    expect(wrapper.find('[data-testid="removal-confirm"]').exists()).toBe(false);
    expect(deleteTask).not.toHaveBeenCalled();
  });

  it('部分失败清晰可见，成功项显示清理成片与共享文件保留摘要', async () => {
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [
        makeTask('task_a1'),
        makeTask('task_b1', { project_title: PROJECT_B.title }),
      ],
      count: 2,
      total: 2,
      has_more: false,
    });
    const deleteTasks = vi.spyOn(apiClient, 'deleteTasks').mockResolvedValue({
      deleted: ['task_a1'],
      failed: [{ task_id: 'task_b1', message: '文件被占用' }],
      results: [
        resultFor('task_a1', {
          removed_files: ['D:\\输出\\a.mp4'],
          retained_files: [{ path: 'D:\\输出\\shared.mp4', reason: '被其他记录共用' }],
          cleanup_errors: ['D:\\输出\\locked.mp4 清理失败'],
        }),
        resultFor('task_b1', { deleted: false }),
      ],
    });

    const wrapper = render();
    await flushPromises();

    await wrapper.get('[data-testid="task-select-task_a1"]').setValue(true);
    await wrapper.get('[data-testid="task-select-task_b1"]').setValue(true);
    await wrapper.get('[data-testid="bulk-remove"]').trigger('click');
    await wrapper.get('[data-testid="remove-outputs"]').setValue(true);
    await wrapper.get('[data-testid="confirm-removal"]').trigger('click');
    await flushPromises();

    expect(deleteTasks).toHaveBeenCalledWith(
      expect.arrayContaining(['task_a1', 'task_b1']),
      true,
    );
    expect(wrapper.get('[data-testid="removal-error"]').text()).toContain('文件被占用');
    const summary = wrapper.get('[data-testid="removal-summary"]').text();
    expect(summary).toContain('已移除 1 条记录');
    expect(summary).toContain('清理成片 1 个');
    expect(summary).toContain('共享文件保留 1 个');
    expect(summary).toContain('被其他记录共用');
    expect(summary).toContain('清理异常 1 个');
    expect(useTaskStore().taskMap.task_a1).toBeUndefined();
    expect(useTaskStore().taskMap.task_b1).toBeDefined();
  });

  it('默认仅移除记录时也显示 cleanup_errors 清理异常', async () => {
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [makeTask('task_log')],
      count: 1,
      total: 1,
      has_more: false,
    });
    vi.spyOn(apiClient, 'deleteTask').mockResolvedValue(
      resultFor('task_log', {
        removed_files: [],
        cleanup_errors: ['D:\\输出\\work 临时目录清理失败'],
      }),
    );

    const wrapper = render();
    await flushPromises();

    await wrapper.get('[data-testid="remove-task-task_log"]').trigger('click');
    await wrapper.get('[data-testid="confirm-removal"]').trigger('click');
    await flushPromises();

    const summary = wrapper.get('[data-testid="removal-summary"]').text();
    expect(summary).toContain('清理异常 1 个');
    expect(summary).toContain('work 临时目录清理失败');
  });

  it('多页累计超过 200 条时全选上限为 200 并明确提示', async () => {
    const many = Array.from({ length: 205 }, (_, index) => makeTask(`task_many_${index}`, {
      project_title: '批量项目',
      created_at: `2026-11-14T${String(10 + Math.floor(index / 60)).padStart(2, '0')}:${String(index % 60).padStart(2, '0')}:00+08:00`,
    }));
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: many,
      count: many.length,
      total: many.length,
      has_more: false,
    });

    const wrapper = render();
    await flushPromises();

    await wrapper.get('[data-testid="select-group-0"]').setValue(true);
    expect(wrapper.get('[data-testid="selection-bar"]').text()).toContain('已选 200 条');
    expect(wrapper.get('[data-testid="task-action-error"]').text()).toContain('请分批操作');
  });

  it('分页加载按最新优先排序，刷新从第一页重新读取', async () => {
    const oldTask = makeTask('task_old', {
      created_at: '2026-11-14T08:00:00+08:00',
      project_title: '旧任务',
    });
    const midTask = makeTask('task_mid', {
      created_at: '2026-11-14T09:00:00+08:00',
      project_title: '中间任务',
    });
    const newestTask = makeTask('task_newest', {
      created_at: '2026-11-14T11:00:00+08:00',
      project_title: '最新任务',
    });
    const getTasks = vi.spyOn(apiClient, 'getTasks')
      .mockResolvedValueOnce({ tasks: [oldTask, midTask], count: 2, total: 3, has_more: true })
      .mockResolvedValueOnce({ tasks: [newestTask], count: 1, total: 3, has_more: false })
      .mockResolvedValueOnce({ tasks: [midTask, oldTask], count: 2, total: 2, has_more: false });

    const wrapper = render();
    await flushPromises();
    expect(useTaskStore().historyTasks.map((task) => task.task_id)).toEqual(['task_mid', 'task_old']);

    await wrapper.get('[data-testid="load-more"]').trigger('click');
    await flushPromises();
    expect(getTasks).toHaveBeenNthCalledWith(2, expect.objectContaining({ limit: 50, offset: 2 }));
    expect(useTaskStore().historyTasks.map((task) => task.task_id))
      .toEqual(['task_newest', 'task_mid', 'task_old']);

    await wrapper.get('[data-testid="refresh-tasks"]').trigger('click');
    await flushPromises();
    expect(getTasks).toHaveBeenNthCalledWith(3, expect.objectContaining({ limit: 50, offset: 0 }));
    expect(useTaskStore().historyTasks.map((task) => task.task_id)).toEqual(['task_mid', 'task_old']);
  });

  it('运行中的任务禁用移除，确认按钮在请求期间阻止重复点击', async () => {
    vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [
        makeTask('task_done'),
        makeTask('task_running', { state: 'running', stage: '渲染中', progress: 42 }),
      ],
      count: 2,
      total: 2,
      has_more: false,
    });
    let resolveDelete!: (value: TaskDeletionResult) => void;
    const pendingDelete = new Promise<TaskDeletionResult>((resolve) => {
      resolveDelete = resolve;
    });
    const deleteTask = vi.spyOn(apiClient, 'deleteTask').mockReturnValue(pendingDelete);

    const wrapper = render();
    await flushPromises();

    expect(wrapper.get('[data-testid="remove-task-task_running"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="remove-task-task_done"]').attributes('disabled')).toBeUndefined();

    await wrapper.get('[data-testid="remove-task-task_done"]').trigger('click');
    await wrapper.get('[data-testid="confirm-removal"]').trigger('click');
    await nextTick();
    expect(wrapper.get('[data-testid="confirm-removal"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="confirm-removal"]').trigger('click');
    expect(deleteTask).toHaveBeenCalledTimes(1);

    const store = useTaskStore();
    store.activeTaskId = 'task_running';
    await wrapper.get('[data-testid="state-filter"]').setValue('failed');
    await flushPromises();
    expect(wrapper.find('[data-testid="removal-confirm"]').exists()).toBe(false);

    resolveDelete(resultFor('task_done', { removed_files: ['D:\\输出\\done.mp4'] }));
    await flushPromises();
    expect(deleteTask).toHaveBeenCalledWith('task_done', false);
    expect(store.taskMap.task_done).toBeUndefined();
    expect(store.taskMap.task_running).toBeDefined();
    expect(wrapper.find('[data-testid="removal-confirm"]').exists()).toBe(false);
  });

  it('删除成功后清理缓存，晚到事件与旧分页结果都不会复活记录', async () => {
    const task = makeTask('task_done');
    const getTasks = vi.spyOn(apiClient, 'getTasks').mockResolvedValue({
      tasks: [task],
      count: 1,
      total: 1,
      has_more: false,
    });
    vi.spyOn(apiClient, 'deleteTask').mockResolvedValue(
      resultFor('task_done', { removed_files: ['D:\\输出\\done.mp4'] }),
    );
    const snapshot = vi.spyOn(apiClient, 'getTaskSnapshot').mockResolvedValue(task);

    const wrapper = render();
    await flushPromises();
    const store = useTaskStore();

    await wrapper.get('[data-testid="remove-task-task_done"]').trigger('click');
    await wrapper.get('[data-testid="remove-outputs"]').setValue(true);
    await wrapper.get('[data-testid="confirm-removal"]').trigger('click');
    await flushPromises();
    expect(store.taskMap.task_done).toBeUndefined();

    store.applyTaskEvent('task_done', {
      task_id: 'task_done',
      seq: 9,
      timestamp: '2026-11-14T12:00:00+08:00',
      event_type: 'status',
      state: 'succeeded',
      stage: '晚到事件',
      progress: 100,
      message: 'late event',
      result: null,
      error: null,
    });
    expect(store.taskMap.task_done).toBeUndefined();

    await expect(store.refreshTask('task_done')).resolves.toBeNull();
    expect(snapshot).not.toHaveBeenCalled();

    getTasks.mockResolvedValue({ tasks: [task], count: 1, total: 1, has_more: false });
    await store.fetchTasks({ limit: 50, offset: 0 });
    expect(store.taskMap.task_done).toBeUndefined();
    expect(store.historyTasks.map((item) => item.task_id)).not.toContain('task_done');
  });

  it('mock 默认任务列表排除已删除记录', async () => {
    const task = makeTask('task_mock_deleted');
    const mockTasks = (mockBackend as unknown as { tasks: Map<string, TaskSnapshot> }).tasks;
    mockTasks.set(task.task_id, task);
    apiClient.setMockEnabled(true);
    try {
      await expect(apiClient.deleteTask(task.task_id)).resolves.toMatchObject({ deleted: true });
      const listed = await apiClient.getTasks();
      expect(listed.tasks.map((item) => item.task_id)).not.toContain(task.task_id);
    } finally {
      mockTasks.delete(task.task_id);
      apiClient.setMockEnabled(false);
    }
  });

  it('删除接口只有明确 deleted=true 才按成功处理', async () => {
    const request = vi.spyOn(
      apiClient as unknown as {
        request: (endpoint: string, options?: RequestInit, timeoutMs?: number) => Promise<unknown>;
      },
      'request',
    );
    request.mockResolvedValueOnce({
      task_id: 'task_strict',
      deleted: true,
      removed_files: [],
      retained_files: [],
      cleanup_errors: [],
    });
    await expect(apiClient.deleteTask('task_strict')).resolves.toMatchObject({ deleted: true });

    request.mockResolvedValueOnce({});
    await expect(apiClient.deleteTask('task_empty')).resolves.toMatchObject({ deleted: false });
  });
});
