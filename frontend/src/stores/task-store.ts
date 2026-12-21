import { defineStore } from 'pinia';
import { ref, computed } from 'vue';
import type {
  TaskCategory,
  TaskDeleteResponse,
  TaskDeletionResult,
  TaskEventEnvelope,
  TaskListQuery,
  TaskProject,
  TaskSnapshot,
} from '../types/task';
import { apiClient, ApiError } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { TaskEventSubscriber } from '../services/sse-client';
import { useAppStore } from './app-state';

export interface TaskLogEntry {
  seq: number;
  time: string;
  level: 'info' | 'warn' | 'error' | 'success';
  message: string;
}

export interface FetchTasksOptions extends TaskListQuery {
  append?: boolean;
}

const TERMINAL_STATES: string[] = ['succeeded', 'failed', 'cancelled'];

export function isTaskRemovable(task: Pick<TaskSnapshot, 'state'>): boolean {
  return TERMINAL_STATES.includes(task.state);
}

function taskTimestamp(task: Pick<TaskSnapshot, 'created_at' | 'seq'>): number {
  const parsed = Date.parse(task.created_at);
  return Number.isFinite(parsed) ? parsed : task.seq || 0;
}

export function sortTaskSnapshots(a: TaskSnapshot, b: TaskSnapshot): number {
  return taskTimestamp(b) - taskTimestamp(a)
    || (b.seq || 0) - (a.seq || 0)
    || b.task_id.localeCompare(a.task_id);
}

export function newCategoryRequestId(): string {
  if (typeof globalThis.crypto?.randomUUID === 'function') return globalThis.crypto.randomUUID();
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (char) => {
    const random = Math.floor(Math.random() * 16);
    const value = char === 'x' ? random : (random & 0x3) | 0x8;
    return value.toString(16);
  });
}

export const useTaskStore = defineStore('tasks', () => {
  const taskMap = ref<Record<string, TaskSnapshot>>({});
  const logsMap = ref<Record<string, TaskLogEntry[]>>({});
  const activeTaskId = ref<string | null>(null);
  const activeSubscribers = new Map<string, TaskEventSubscriber>();
  const cancellingTasks = ref<Set<string>>(new Set());
  const notifiedTerminal = new Set<string>();
  const retryingTasks = new Map<string, Promise<string | null>>();
  const retryRequestIds = new Map<string, string>();

  const historyIds = ref<string[]>([]);
  const historyTotal = ref(0);
  const historyHasMore = ref(false);
  const historyNextOffset = ref(0);
  const historyLoading = ref(false);
  const historyError = ref('');
  const historyInitialized = ref(false);
  let historyRequestSeq = 0;

  const categories = ref<TaskCategory[]>([]);
  const projects = ref<TaskProject[]>([]);
  const categoryTotal = ref(0);
  const categoriesLoading = ref(false);
  const categoriesError = ref('');

  const deletedTaskIds = new Set<string>();

  const appStore = useAppStore();

  const taskList = computed(() => Object.values(taskMap.value).sort(sortTaskSnapshots));

  const historyTasks = computed(() => historyIds.value
    .map((taskId) => taskMap.value[taskId])
    .filter((task): task is TaskSnapshot => !!task && !task.history_hidden)
    .sort(sortTaskSnapshots));

  const activeTask = computed(() => {
    if (!activeTaskId.value) return null;
    return taskMap.value[activeTaskId.value] || null;
  });

  const activeLogs = computed(() => {
    if (!activeTaskId.value) return [];
    return logsMap.value[activeTaskId.value] || [];
  });

  function mergeTaskSnapshot(incoming: TaskSnapshot): TaskSnapshot | null {
    if (deletedTaskIds.has(incoming.task_id)) return null;
    const previous = taskMap.value[incoming.task_id];
    const next: TaskSnapshot = { ...incoming };
    if (next.session_id === undefined) next.session_id = previous?.session_id ?? '';
    if (next.project_title === undefined) next.project_title = previous?.project_title ?? '';
    if (next.projects === undefined) next.projects = previous?.projects ?? [];
    if (next.category_id === undefined) next.category_id = previous?.category_id ?? '';
    if (next.category_name === undefined) next.category_name = previous?.category_name ?? '';
    if (next.history_hidden === undefined) next.history_hidden = previous?.history_hidden ?? false;
    taskMap.value[incoming.task_id] = next;
    return next;
  }

  async function refreshTask(taskId: string): Promise<TaskSnapshot | null> {
    if (deletedTaskIds.has(taskId)) return null;
    try {
      const snap = await apiClient.getTaskSnapshot(taskId);
      return mergeTaskSnapshot(snap);
    } catch (err) {
      console.warn(`[TaskStore] 刷新任务快照失败 (${taskId})`, err);
      return null;
    }
  }

  function retryTask(taskId: string): Promise<string | null> {
    const pending = retryingTasks.get(taskId);
    if (pending) return pending;
    const requestId = retryRequestIds.get(taskId) ?? newCategoryRequestId();
    retryRequestIds.set(taskId, requestId);
    const operation = (async () => {
      let created;
      try {
        created = await apiClient.retryTask(taskId, requestId);
      } catch (error) {
        if (error instanceof ApiError && [400, 401, 403, 404, 405, 409, 422, 429].includes(error.status)) {
          retryRequestIds.delete(taskId);
        }
        throw error;
      }
      retryRequestIds.delete(taskId);
      await trackTask(created.task_id);
      return created.task_id;
    })();
    retryingTasks.set(taskId, operation);
    void operation.finally(() => {
      if (retryingTasks.get(taskId) === operation) retryingTasks.delete(taskId);
    }).catch(() => {});
    return operation;
  }

  async function fetchTasks(options: FetchTasksOptions = {}): Promise<void> {
    const historyMode = Object.keys(options).some((key) => key !== 'append') || options.append === true;
    if (!historyMode) {
      try {
        const res = await apiClient.getTasks();
        for (const task of res.tasks) mergeTaskSnapshot(task);
        if (!activeTaskId.value && res.tasks.length > 0) {
          activeTaskId.value = [...res.tasks].sort(sortTaskSnapshots)[0].task_id;
        }
      } catch (err) {
        console.warn('[TaskStore] 获取任务列表失败', err);
      }
      return;
    }

    const append = options.append === true;
    const query: TaskListQuery = {
      limit: options.limit ?? 50,
      offset: options.offset ?? 0,
      query: options.query,
      state: options.state,
      session_id: options.session_id,
      category_id: options.category_id,
    };
    const requestSeq = ++historyRequestSeq;
    historyLoading.value = true;
    historyError.value = '';
    try {
      const res = await apiClient.getTasks(query);
      if (requestSeq !== historyRequestSeq) return;
      const pageIds: string[] = [];
      for (const task of res.tasks) {
        if (deletedTaskIds.has(task.task_id) || task.history_hidden) continue;
        mergeTaskSnapshot(task);
        pageIds.push(task.task_id);
      }
      historyIds.value = append
        ? [...new Set([...historyIds.value, ...pageIds])]
        : [...new Set(pageIds)];
      const offset = query.offset ?? 0;
      const total = res.total ?? res.count ?? offset + pageIds.length;
      historyTotal.value = total;
      historyNextOffset.value = offset + res.tasks.length;
      historyHasMore.value = res.has_more ?? (offset + res.tasks.length < total);
      historyInitialized.value = true;
      if (!activeTaskId.value && historyTasks.value.length > 0) {
        activeTaskId.value = historyTasks.value[0].task_id;
      }
    } catch (err) {
      if (requestSeq === historyRequestSeq) {
        historyError.value = (err as Error).message || '任务列表加载失败';
      }
    } finally {
      if (requestSeq === historyRequestSeq) historyLoading.value = false;
    }
  }

  async function fetchTaskCategories(): Promise<void> {
    categoriesLoading.value = true;
    categoriesError.value = '';
    try {
      const res = await apiClient.getTaskCategories();
      categories.value = res.categories;
      projects.value = res.projects;
      categoryTotal.value = res.total;
    } catch (err) {
      categoriesError.value = (err as Error).message || '分类加载失败';
    } finally {
      categoriesLoading.value = false;
    }
  }

  async function createCategory(name: string, clientRequestId = newCategoryRequestId()): Promise<TaskCategory> {
    const created = await apiClient.createTaskCategory(name.trim(), clientRequestId);
    const index = categories.value.findIndex((item) => item.category_id === created.category_id);
    categories.value = index >= 0
      ? categories.value.map((item) => item.category_id === created.category_id ? created : item)
      : [...categories.value, created];
    categoriesError.value = '';
    return created;
  }

  async function renameCategory(categoryId: string, name: string, revision: number): Promise<TaskCategory> {
    const updated = await apiClient.renameTaskCategory(categoryId, name.trim(), revision);
    const previous = categories.value.find((item) => item.category_id === categoryId);
    const next = {
      ...previous,
      ...updated,
      task_count: updated.task_count ?? previous?.task_count ?? 0,
    };
    categories.value = categories.value.map((item) =>
      item.category_id === categoryId ? next : item);
    for (const [taskId, task] of Object.entries(taskMap.value)) {
      if (task.category_id === categoryId) {
        taskMap.value[taskId] = { ...task, category_name: updated.name };
      }
    }
    categoriesError.value = '';
    return next;
  }

  async function deleteCategory(categoryId: string, revision: number): Promise<void> {
    await apiClient.deleteTaskCategory(categoryId, revision);
    categories.value = categories.value.filter((item) => item.category_id !== categoryId);
    for (const [taskId, task] of Object.entries(taskMap.value)) {
      if (task.category_id === categoryId) {
        taskMap.value[taskId] = { ...task, category_id: '', category_name: '' };
      }
    }
    categoriesError.value = '';
  }

  async function assignCategory(taskIds: string[], categoryId: string): Promise<void> {
    if (taskIds.length === 0) return;
    const res = await apiClient.assignTaskCategory(taskIds, categoryId);
    const category = categories.value.find((item) => item.category_id === res.category_id);
    const updatedIds = new Set(res.updated);
    for (const taskId of updatedIds) {
      const task = taskMap.value[taskId];
      if (task) {
        taskMap.value[taskId] = {
          ...task,
          category_id: res.category_id,
          category_name: category?.name || '',
        };
      }
    }
    categoriesError.value = '';
  }

  function removeTaskFromCache(taskId: string) {
    deletedTaskIds.add(taskId);
    const task = taskMap.value[taskId];
    if (task?.category_id) {
      categories.value = categories.value.map((category) =>
        category.category_id === task.category_id
          ? { ...category, task_count: Math.max(0, category.task_count - 1) }
          : category);
    }
    if (taskMap.value[taskId]) {
      const remaining = { ...taskMap.value };
      delete remaining[taskId];
      taskMap.value = remaining;
    }
    delete logsMap.value[taskId];
    activeSubscribers.get(taskId)?.unsubscribe();
    activeSubscribers.delete(taskId);
    if (historyIds.value.includes(taskId)) {
      historyIds.value = historyIds.value.filter((id) => id !== taskId);
      historyTotal.value = Math.max(0, historyTotal.value - 1);
      historyNextOffset.value = Math.max(0, historyNextOffset.value - 1);
    }
    if (activeTaskId.value === taskId) {
      activeTaskId.value = historyTasks.value[0]?.task_id
        ?? Object.values(taskMap.value).sort(sortTaskSnapshots)[0]?.task_id
        ?? '';
    }
  }

  async function deleteTasks(taskIds: string[], removeOutputs = false): Promise<TaskDeleteResponse> {
    const ids = [...new Set(taskIds.filter(Boolean))];
    if (ids.length === 0) return { deleted: [], failed: [], results: [] };
    const active = ids
      .map((taskId) => taskMap.value[taskId])
      .find((task) => task && !isTaskRemovable(task));
    if (active) throw new Error('运行中的任务不能移除，请等任务结束后再操作');

    let response: TaskDeleteResponse;
    if (ids.length === 1) {
      const result = await apiClient.deleteTask(ids[0], removeOutputs);
      response = {
        deleted: result.deleted ? [ids[0]] : [],
        failed: result.deleted ? [] : [{ task_id: ids[0], message: '任务未被移除' }],
        results: [result],
      };
    } else {
      response = await apiClient.deleteTasks(ids, removeOutputs);
    }

    const deleted = new Set(response.deleted || []);
    const resultMap = new Map<string, TaskDeletionResult>(
      (response.results || []).map((result) => [result.task_id, result]));
    for (const taskId of ids) {
      const result = resultMap.get(taskId);
      if (deleted.has(taskId) || result?.deleted) removeTaskFromCache(taskId);
    }
    return response;
  }

  async function deleteTask(taskId: string, removeOutputs = false): Promise<TaskDeleteResponse> {
    return deleteTasks([taskId], removeOutputs);
  }

  async function trackTask(taskId: string): Promise<void> {
    if (deletedTaskIds.has(taskId)) return;
    activeTaskId.value = taskId;

    if (!logsMap.value[taskId]) {
      logsMap.value[taskId] = [];
    }

    if (activeSubscribers.has(taskId)) {
      return;
    }

    const known = taskMap.value[taskId];
    if (known && TERMINAL_STATES.includes(known.state)) {
      notifiedTerminal.add(taskId);
    }

    const subscriber = new TaskEventSubscriber(taskId, {
      onSnapshot: (snap) => {
        if (deletedTaskIds.has(taskId)) return;
        const merged = mergeTaskSnapshot(snap);
        if (!merged) return;
        appendLog(taskId, {
          seq: merged.seq,
          time: new Date().toLocaleTimeString(),
          level: 'info',
          message: `[快照同步] 状态: ${merged.state}, 阶段: ${merged.stage || '就绪'}, 进度: ${merged.progress ?? '未知'}%`,
        });
      },
      onEvent: (ev) => {
        handleIncomingEvent(taskId, ev);
      },
      onError: (err) => {
        appendLog(taskId, {
          seq: 9999,
          time: new Date().toLocaleTimeString(),
          level: 'warn',
          message: `[网络提示] 连接中断: ${err.message}，正在尝试自动重连...`,
        });
      },
      onComplete: (finalState) => {
        if (deletedTaskIds.has(taskId)) return;
        if (activeSubscribers.get(taskId) === subscriber) activeSubscribers.delete(taskId);
        cancellingTasks.value.delete(taskId);
        if (notifiedTerminal.has(taskId)) return;
        notifiedTerminal.add(taskId);
        if (finalState === 'succeeded') {
          appStore.addToast({
            type: 'success',
            title: '出片任务全部完成！',
            message: `任务 ${taskId} 渲染出片成功，可立即打开输出目录`,
            duration: 6000,
          });
        } else if (finalState === 'failed') {
          appStore.addToast({
            type: 'error',
            title: '出片任务失败',
            message: `任务 ${taskId} 渲染异常，请查看执行日志`,
            duration: 6000,
          });
        }
      },
    });

    activeSubscribers.set(taskId, subscriber);
    await subscriber.start();
  }

  function handleIncomingEvent(taskId: string, ev: TaskEventEnvelope) {
    if (deletedTaskIds.has(taskId)) return;
    const current = taskMap.value[taskId];
    if (current) {
      current.state = ev.state;
      current.stage = ev.stage;
      current.progress = ev.progress;
      current.seq = ev.seq;
      if (ev.result) current.result = ev.result;
      current.error = ev.error;
      current.queue_position = ev.queue_position;
      current.updated_at = ev.timestamp;
    }

    let level: TaskLogEntry['level'] = 'info';
    if (ev.state === 'failed' || ev.error) level = 'error';
    else if (ev.state === 'succeeded') level = 'success';
    else if (ev.state === 'cancelling' || ev.state === 'cancelled') level = 'warn';

    appendLog(taskId, {
      seq: ev.seq,
      time: new Date(ev.timestamp).toLocaleTimeString(),
      level,
      message: ev.message || `阶段推进: ${ev.stage}`,
    });
  }

  function appendLog(taskId: string, log: TaskLogEntry) {
    if (deletedTaskIds.has(taskId)) return;
    if (!logsMap.value[taskId]) {
      logsMap.value[taskId] = [];
    }
    const list = logsMap.value[taskId];
    if (list.some((item) => item.seq === log.seq && item.message === log.message)) return;
    const last = list[list.length - 1];
    if (last && last.message === log.message && last.level === log.level) {
      list[list.length - 1] = log;
      return;
    }
    list.push(log);
  }

  async function cancelTask(taskId: string): Promise<boolean> {
    if (deletedTaskIds.has(taskId)) return false;
    if (cancellingTasks.value.has(taskId)) return false;

    const task = taskMap.value[taskId];
    if (!task || ['succeeded', 'failed', 'cancelled'].includes(task.state)) {
      return false;
    }

    cancellingTasks.value.add(taskId);
    task.state = 'cancelling';

    try {
      await apiClient.cancelTask(taskId);
      appStore.addToast({
        type: 'warning',
        title: '已发送取消请求',
        message: '正在通知后台进程安全退出并清理临时文件...',
      });
      return true;
    } catch (err) {
      cancellingTasks.value.delete(taskId);
      appStore.addToast({
        type: 'error',
        title: '取消任务失败',
        message: (err as Error).message || '网络异常',
      });
      return false;
    }
  }

  async function openOutputDir(path?: string) {
    const target = path || activeTask.value?.output_dir;
    if (target) {
      await desktopBridge.openPath(target);
    } else {
      appStore.addToast({
        type: 'warning',
        title: '未找到输出路径',
        message: '该任务未包含输出目录信息',
      });
    }
  }

  async function revealOutputFile(filePath: string) {
    if (!filePath) {
      appStore.addToast({ type: 'warning', title: '未找到成片路径' });
      return;
    }
    try {
      await desktopBridge.revealInFolder(filePath);
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '打开目录失败',
        message: (err as Error).message,
      });
    }
  }

  function stopAllSubscriptions() {
    for (const sub of activeSubscribers.values()) {
      sub.unsubscribe();
    }
    activeSubscribers.clear();
  }

  return {
    taskMap,
    logsMap,
    activeTaskId,
    cancellingTasks,
    taskList,
    historyTasks,
    historyTotal,
    historyHasMore,
    historyNextOffset,
    historyLoading,
    historyError,
    historyInitialized,
    categories,
    projects,
    categoryTotal,
    categoriesLoading,
    categoriesError,
    activeTask,
    activeLogs,
    refreshTask,
    retryTask,
    fetchTasks,
    fetchTaskCategories,
    createCategory,
    renameCategory,
    deleteCategory,
    assignCategory,
    deleteTasks,
    deleteTask,
    trackTask,
    cancelTask,
    openOutputDir,
    revealOutputFile,
    stopAllSubscriptions,
    applyTaskEvent: handleIncomingEvent,
  };
});
