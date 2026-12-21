<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useTaskStore, isTaskRemovable, newCategoryRequestId } from '@/stores/task-store';
import type {
  TaskCategory,
  TaskCleanupError,
  TaskDeleteResponse,
  TaskProject,
  TaskSnapshot,
} from '@/types/task';
import {
  Clock,
  FolderCog,
  Pencil,
  RefreshCw,
  Search,
  Trash2,
} from 'lucide-vue-next';

const taskStore = useTaskStore();
const SELECTION_LIMIT = 200;

const searchDraft = ref('');
const appliedQuery = ref('');
const projectFilter = ref('');
const categoryFilter = ref('');
const stateFilter = ref('');
const selectedIds = ref<string[]>([]);
const assignCategoryId = ref('');
const listActionError = ref('');
const busyAction = ref('');

const showCategoryManager = ref(false);
const newCategoryName = ref('');
const pendingCategoryCreate = ref<{ name: string; requestId: string } | null>(null);
const editingCategoryId = ref('');
const renameDraft = ref('');
const deleteCategoryId = ref('');

const removalIds = ref<string[]>([]);
const removeOutputs = ref(false);
const removalBusy = ref(false);
const removalError = ref('');
const removalSummary = ref('');

const STATE_OPTIONS = [
  { value: 'queued', label: '排队中' },
  { value: 'running', label: '渲染中' },
  { value: 'cancelling', label: '取消中' },
  { value: 'succeeded', label: '已完成' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
];

interface TaskGroup {
  key: string;
  label: string;
  tasks: TaskSnapshot[];
}

const projectOptions = computed<TaskProject[]>(() => {
  const map = new Map<string, TaskProject>();
  for (const project of taskStore.projects) {
    if (project.session_id) map.set(project.session_id, project);
  }
  for (const task of taskStore.taskList) {
    for (const project of task.projects || []) {
      if (project.session_id && !map.has(project.session_id)) map.set(project.session_id, project);
    }
    if (task.session_id && !map.has(task.session_id)) {
      map.set(task.session_id, {
        session_id: task.session_id,
        title: projectTitle(task),
        archived: false,
      });
    }
  }
  return [...map.values()].sort((a, b) => a.title.localeCompare(b.title, 'zh-CN'));
});

const groups = computed(() => {
  const map = new Map<string, TaskGroup>();
  for (const task of taskStore.historyTasks) {
    const label = projectTitle(task);
    const key = task.session_id || `unassigned:${label}`;
    const group = map.get(key) || { key, label, tasks: [] };
    group.tasks.push(task);
    map.set(key, group);
  }
  return [...map.values()];
});

const selectedTasks = computed(() => taskStore.historyTasks.filter((task) =>
  selectedIds.value.includes(task.task_id)));

const selectedBlocked = computed(() => selectedTasks.value.filter((task) => !isTaskRemovable(task)));

const bulkRemoveTitle = computed(() => {
  if (selectedTasks.value.length === 0) return '先选择任务';
  if (selectedBlocked.value.length > 0) return '运行中的任务不能移除';
  return '移除所选记录';
});

const isBusy = computed(() => !!busyAction.value || removalBusy.value);

function projectTitle(task: TaskSnapshot): string {
  if (task.project_title) return task.project_title;
  const matched = (task.projects || []).find((project) => project.session_id === task.session_id);
  if (matched?.title) return matched.title;
  const known = taskStore.projects.find((project) => project.session_id === task.session_id);
  if (known?.title) return known.title;
  return task.session_id ? '未命名项目' : '未归属项目';
}

function categoryName(task: TaskSnapshot): string {
  if (task.category_name) return task.category_name;
  const matched = taskStore.categories.find((category) => category.category_id === task.category_id);
  return matched?.name || '未分类';
}

function baseName(path: string): string {
  return path.replace(/[?#].*$/, '').split(/[\\/]/).filter(Boolean).pop() || '';
}

function shortTaskId(taskId: string): string {
  return taskId.length > 10 ? `#${taskId.slice(-8)}` : `#${taskId}`;
}

function taskRowTitle(task: TaskSnapshot): string {
  const filePath = task.result?.output_files?.[0];
  const fileName = filePath ? baseName(filePath) : '';
  if (fileName) return fileName;
  const outputName = task.result?.outputs?.[0]?.name;
  if (outputName) return baseName(outputName) || outputName;
  return `${typeLabel(task.type)} · ${shortTaskId(task.task_id)}`;
}

function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const today = new Date();
  const time = `${date.getHours().toString().padStart(2, '0')}:${date.getMinutes().toString().padStart(2, '0')}`;
  if (date.toDateString() === today.toDateString()) return time;
  return `${date.getMonth() + 1}/${date.getDate()} ${time}`;
}

function typeLabel(type: TaskSnapshot['type']): string {
  if (type === 'mix') return '混剪';
  if (type === 'replicate') return '复刻';
  if (type === 'hypit_replicate') return '一键出片';
  if (type === 'subtitle_export') return '字幕导出';
  if (type === 'precut_render') return '精剪';
  if (type === 'speech_render') return '口播成片';
  return 'Agent';
}

function stateLabel(state: TaskSnapshot['state']): string {
  if (state === 'running') return '渲染中';
  if (state === 'queued') return '排队中';
  if (state === 'succeeded') return '已完成';
  if (state === 'failed') return '失败';
  if (state === 'cancelling') return '取消中';
  return '已取消';
}

async function loadTasks(reset: boolean) {
  await taskStore.fetchTasks({
    limit: 50,
    offset: reset ? 0 : taskStore.historyNextOffset,
    query: appliedQuery.value,
    state: stateFilter.value,
    session_id: projectFilter.value,
    category_id: categoryFilter.value,
    append: !reset,
  });
}

function resetRemoval() {
  removalIds.value = [];
  removeOutputs.value = false;
  removalError.value = '';
}

function resetListInteractions() {
  resetRemoval();
  selectedIds.value = [];
  listActionError.value = '';
}

function onFilterChange() {
  resetListInteractions();
  void loadTasks(true);
}

function applySearch() {
  appliedQuery.value = searchDraft.value.trim();
  resetListInteractions();
  void loadTasks(true);
}

async function refreshAll() {
  resetListInteractions();
  await Promise.all([loadTasks(true), taskStore.fetchTaskCategories()]);
}

function toggleSelection(taskId: string) {
  if (removalBusy.value) return;
  if (selectedIds.value.includes(taskId)) {
    selectedIds.value = selectedIds.value.filter((id) => id !== taskId);
    return;
  }
  if (selectedIds.value.length >= SELECTION_LIMIT) {
    listActionError.value = `一次最多选择 ${SELECTION_LIMIT} 条任务，请分批操作`;
    return;
  }
  selectedIds.value = [...selectedIds.value, taskId];
}

function groupSelectableTasks(group: TaskGroup): TaskSnapshot[] {
  return group.tasks.slice(0, SELECTION_LIMIT);
}

function isGroupSelected(group: TaskGroup): boolean {
  const tasks = groupSelectableTasks(group);
  return tasks.length > 0 && tasks.every((task) => selectedIds.value.includes(task.task_id));
}

function isGroupPartial(group: TaskGroup): boolean {
  const tasks = groupSelectableTasks(group);
  const count = tasks.filter((task) => selectedIds.value.includes(task.task_id)).length;
  return count > 0 && count < tasks.length;
}

function toggleGroupSelection(group: TaskGroup) {
  if (removalBusy.value) return;
  if (isGroupSelected(group)) {
    const groupIds = new Set(group.tasks.map((task) => task.task_id));
    selectedIds.value = selectedIds.value.filter((id) => !groupIds.has(id));
    listActionError.value = '';
    return;
  }
  const missing = group.tasks.filter((task) => !selectedIds.value.includes(task.task_id));
  const room = Math.max(0, SELECTION_LIMIT - selectedIds.value.length);
  const nextIds = missing.slice(0, room).map((task) => task.task_id);
  selectedIds.value = [...new Set([...selectedIds.value, ...nextIds])];
  listActionError.value = nextIds.length < missing.length
    ? `一次最多选择 ${SELECTION_LIMIT} 条任务，请分批操作`
    : '';
}

function openRemoval(taskIds: string[]) {
  if (removalBusy.value) return;
  const ids = [...new Set(taskIds)];
  const blocked = ids
    .map((taskId) => taskStore.taskMap[taskId])
    .find((task) => task && !isTaskRemovable(task));
  if (blocked) {
    listActionError.value = '运行中的任务不能移除，请等任务结束后再操作';
    return;
  }
  if (ids.length === 0) return;
  listActionError.value = '';
  removalError.value = '';
  removalSummary.value = '';
  removeOutputs.value = false;
  removalIds.value = ids;
}

function cancelRemoval() {
  if (removalBusy.value) return;
  resetRemoval();
}

function cleanupErrorText(error: TaskCleanupError): string {
  if (typeof error === 'string') return error;
  return [error.path, error.message].filter(Boolean).join('：') || '清理失败';
}

function removalSummaryText(response: TaskDeleteResponse, cleanedOutputs: boolean): string {
  const deletedResults = (response.results || []).filter((result) => result.deleted);
  const removedFiles = deletedResults.reduce((sum, result) => sum + result.removed_files.length, 0);
  const retainedFiles = deletedResults.flatMap((result) => result.retained_files);
  const cleanupErrors = deletedResults.flatMap((result) => result.cleanup_errors);
  const parts = [`已移除 ${(response.deleted || []).length} 条记录。`];
  if (cleanedOutputs) parts.push(`清理成片 ${removedFiles} 个。`);
  if (cleanedOutputs && retainedFiles.length > 0) {
    const examples = retainedFiles
      .slice(0, 2)
      .map((file) => `${file.path}（${file.reason}）`)
      .join('、');
    parts.push(`共享文件保留 ${retainedFiles.length} 个：${examples}。`);
  }
  if (cleanupErrors.length > 0) {
    parts.push(`清理异常 ${cleanupErrors.length} 个：${cleanupErrors.slice(0, 2).map(cleanupErrorText).join('、')}。`);
  }
  return parts.join(' ');
}

async function confirmRemoval() {
  if (removalBusy.value || removalIds.value.length === 0) return;
  const ids = [...removalIds.value];
  const cleanedOutputs = removeOutputs.value;
  removalBusy.value = true;
  removalError.value = '';
  listActionError.value = '';
  try {
    const response = await taskStore.deleteTasks(ids, cleanedOutputs);
    const deleted = response.deleted || [];
    if (deleted.length > 0) {
      removalSummary.value = removalSummaryText(response, cleanedOutputs);
      selectedIds.value = selectedIds.value.filter((id) => !deleted.includes(id));
      removalIds.value = [];
    }
    const failed = response.failed || [];
    if (failed.length > 0) {
      removalError.value = `移除失败 ${failed.length} 条：${
        failed.slice(0, 3).map((item) => `${item.task_id}（${item.message}）`).join('；')
      }`;
    }
  } catch (error) {
    removalError.value = (error as Error).message || '移除任务失败';
  } finally {
    removalBusy.value = false;
  }
}

async function assignSelected() {
  if (isBusy.value || selectedIds.value.length === 0) return;
  busyAction.value = 'assign';
  listActionError.value = '';
  try {
    await taskStore.assignCategory([...selectedIds.value], assignCategoryId.value);
    selectedIds.value = [];
    await taskStore.fetchTaskCategories();
    await loadTasks(true);
  } catch (error) {
    listActionError.value = (error as Error).message || '归入分类失败';
  } finally {
    busyAction.value = '';
  }
}

function toggleCategoryManager() {
  showCategoryManager.value = !showCategoryManager.value;
  listActionError.value = '';
  editingCategoryId.value = '';
  deleteCategoryId.value = '';
  renameDraft.value = '';
}

async function handleCreateCategory() {
  const name = newCategoryName.value.trim();
  if (!name || isBusy.value) return;
  const requestId = pendingCategoryCreate.value?.name === name
    ? pendingCategoryCreate.value.requestId
    : newCategoryRequestId();
  pendingCategoryCreate.value = { name, requestId };
  busyAction.value = 'category-create';
  listActionError.value = '';
  try {
    await taskStore.createCategory(name, requestId);
    pendingCategoryCreate.value = null;
    newCategoryName.value = '';
  } catch (error) {
    listActionError.value = (error as Error).message || '创建分类失败';
  } finally {
    busyAction.value = '';
  }
}

function startRenameCategory(category: TaskCategory) {
  editingCategoryId.value = category.category_id;
  renameDraft.value = category.name;
  deleteCategoryId.value = '';
  listActionError.value = '';
}

function cancelRenameCategory() {
  editingCategoryId.value = '';
  renameDraft.value = '';
}

async function saveCategoryRename(category: TaskCategory) {
  const name = renameDraft.value.trim();
  if (!name || isBusy.value) return;
  if (name === category.name) {
    cancelRenameCategory();
    return;
  }
  busyAction.value = 'category-rename';
  listActionError.value = '';
  try {
    await taskStore.renameCategory(category.category_id, name, category.revision);
    cancelRenameCategory();
  } catch (error) {
    listActionError.value = (error as Error).message || '重命名分类失败';
  } finally {
    busyAction.value = '';
  }
}

function askDeleteCategory(category: TaskCategory) {
  deleteCategoryId.value = category.category_id;
  editingCategoryId.value = '';
  listActionError.value = '';
}

async function confirmDeleteCategory(category: TaskCategory) {
  if (isBusy.value) return;
  busyAction.value = 'category-delete';
  listActionError.value = '';
  try {
    await taskStore.deleteCategory(category.category_id, category.revision);
    deleteCategoryId.value = '';
    if (categoryFilter.value === category.category_id) {
      categoryFilter.value = '';
    }
    await loadTasks(true);
  } catch (error) {
    listActionError.value = (error as Error).message || '删除分类失败';
  } finally {
    busyAction.value = '';
  }
}

watch(() => taskStore.activeTaskId, () => {
  resetRemoval();
});

watch(
  () => taskStore.historyTasks.map((task) => task.task_id).join('|'),
  () => {
    const visible = new Set(taskStore.historyTasks.map((task) => task.task_id));
    selectedIds.value = selectedIds.value.filter((id) => visible.has(id));
  },
);

watch(newCategoryName, (value) => {
  if (pendingCategoryCreate.value && pendingCategoryCreate.value.name !== value.trim()) {
    pendingCategoryCreate.value = null;
  }
});

onMounted(() => {
  void Promise.all([loadTasks(true), taskStore.fetchTaskCategories()]);
});
</script>

<template>
  <div class="task-list-panel glass-card">
    <div class="panel-header">
      <div class="title-row">
        <Clock :size="15" class="title-icon" />
        <h3 class="panel-title">任务记录</h3>
        <span class="count-tag">{{ taskStore.historyTotal }}</span>
      </div>
      <div class="header-actions">
        <button
          class="btn btn-ghost btn-xs"
          :class="{ active: showCategoryManager }"
          data-testid="toggle-category-manager"
          title="分类管理"
          @click="toggleCategoryManager"
        >
          <FolderCog :size="13" />
        </button>
        <button
          class="btn btn-ghost btn-xs"
          title="刷新任务列表"
          data-testid="refresh-tasks"
          :disabled="taskStore.historyLoading"
          @click="refreshAll"
        >
          <RefreshCw :size="13" :class="{ spinning: taskStore.historyLoading }" />
        </button>
      </div>
    </div>

    <div class="panel-tools">
      <form class="search-row" data-testid="task-search-form" @submit.prevent="applySearch">
        <Search :size="12" class="search-icon" />
        <input
          v-model="searchDraft"
          data-testid="task-search"
          type="search"
          placeholder="搜索任务、项目或分类"
          aria-label="搜索任务"
        />
        <button class="mini-btn" type="submit">查询</button>
      </form>
      <div class="filter-grid">
        <select v-model="projectFilter" data-testid="project-filter" aria-label="按项目筛选" @change="onFilterChange">
          <option value="">全部项目</option>
          <option value="__unassigned__">未归属项目</option>
          <option v-for="project in projectOptions" :key="project.session_id" :value="project.session_id">
            {{ project.title }}
          </option>
        </select>
        <select v-model="categoryFilter" data-testid="category-filter" aria-label="按分类筛选" @change="onFilterChange">
          <option value="">全部分类</option>
          <option value="__uncategorized__">未分类</option>
          <option v-for="category in taskStore.categories" :key="category.category_id" :value="category.category_id">
            {{ category.name }}
          </option>
        </select>
        <select v-model="stateFilter" data-testid="state-filter" aria-label="按状态筛选" @change="onFilterChange">
          <option value="">全部状态</option>
          <option v-for="option in STATE_OPTIONS" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
      </div>
      <p v-if="taskStore.categoriesError" class="tool-error" role="alert" data-testid="category-error">
        <span>{{ taskStore.categoriesError }}</span>
        <button class="mini-btn ghost" @click="taskStore.fetchTaskCategories()">重试</button>
      </p>
    </div>

    <section v-if="showCategoryManager" class="category-manager" data-testid="category-manager">
      <form class="category-create" @submit.prevent="handleCreateCategory">
        <input
          v-model="newCategoryName"
          data-testid="new-category-name"
          placeholder="新分类名称"
          aria-label="新分类名称"
        />
        <button class="mini-btn" type="submit" :disabled="isBusy || !newCategoryName.trim()">创建</button>
      </form>
      <div v-if="taskStore.categories.length === 0" class="manager-empty">还没有命名分类</div>
      <div
        v-for="category in taskStore.categories"
        :key="category.category_id"
        class="category-row"
        :data-testid="`category-row-${category.category_id}`"
      >
        <template v-if="editingCategoryId === category.category_id">
          <input
            v-model="renameDraft"
            class="rename-input"
            data-testid="rename-category-input"
            @keyup.enter="saveCategoryRename(category)"
          />
          <button class="mini-btn" data-testid="save-category-name" :disabled="isBusy" @click="saveCategoryRename(category)">保存</button>
          <button class="mini-btn ghost" @click="cancelRenameCategory">取消</button>
        </template>
        <template v-else>
          <span class="category-name">{{ category.name }}</span>
          <span class="category-count">{{ category.task_count }}</span>
          <button
            class="icon-btn"
            :data-testid="`rename-category-${category.category_id}`"
            title="重命名分类"
            @click="startRenameCategory(category)"
          >
            <Pencil :size="11" />
          </button>
          <button
            class="icon-btn danger"
            :data-testid="`delete-category-${category.category_id}`"
            title="删除分类"
            @click="askDeleteCategory(category)"
          >
            <Trash2 :size="11" />
          </button>
        </template>
        <div v-if="deleteCategoryId === category.category_id" class="category-delete-confirm">
          <span>删除分类后，任务回到未分类。</span>
          <button
            class="mini-btn danger"
            :data-testid="`confirm-delete-category-${category.category_id}`"
            :disabled="isBusy"
            @click="confirmDeleteCategory(category)"
          >
            确认删除
          </button>
          <button class="mini-btn ghost" @click="deleteCategoryId = ''">取消</button>
        </div>
      </div>
    </section>

    <div v-if="listActionError" class="inline-error" role="alert" data-testid="task-action-error">
      <span>{{ listActionError }}</span>
      <button class="mini-btn ghost" @click="listActionError = ''">关闭</button>
    </div>

    <div v-if="removalError" class="inline-error" role="alert" data-testid="removal-error">
      <span>{{ removalError }}</span>
      <button class="mini-btn ghost" @click="removalError = ''">关闭</button>
    </div>

    <div v-if="removalSummary" class="inline-success" role="status" data-testid="removal-summary">
      {{ removalSummary }}
    </div>

    <section
      v-if="removalIds.length > 0"
      class="removal-confirm"
      data-testid="removal-confirm"
      role="dialog"
      aria-label="移除任务记录"
    >
      <div class="confirm-title">移除 {{ removalIds.length }} 条任务记录？</div>
      <label class="cleanup-toggle">
        <input v-model="removeOutputs" type="checkbox" data-testid="remove-outputs" :disabled="removalBusy" />
        <span>同时清理成片</span>
      </label>
      <p class="confirm-hint">成片被其他记录共用时会保留，并在结果里说明。</p>
      <div class="confirm-actions">
        <button class="mini-btn ghost" data-testid="cancel-removal" :disabled="removalBusy" @click="cancelRemoval">取消</button>
        <button class="mini-btn danger" data-testid="confirm-removal" :disabled="removalBusy" @click="confirmRemoval">
          {{ removalBusy ? '移除中…' : '确认移除' }}
        </button>
      </div>
    </section>

    <div v-if="selectedIds.length > 0" class="selection-bar" data-testid="selection-bar">
      <div class="selection-head">
        <span>已选 {{ selectedIds.length }} 条</span>
        <span v-if="selectedBlocked.length > 0" class="selection-warning">运行中的任务不能移除</span>
      </div>
      <div class="selection-actions">
        <select v-model="assignCategoryId" data-testid="assign-category" aria-label="归入分类">
          <option value="">未分类</option>
          <option v-for="category in taskStore.categories" :key="category.category_id" :value="category.category_id">
            {{ category.name }}
          </option>
        </select>
        <button class="mini-btn" data-testid="assign-category-button" :disabled="isBusy" @click="assignSelected">归入</button>
        <button
          class="mini-btn danger"
          data-testid="bulk-remove"
          :disabled="isBusy || selectedBlocked.length > 0"
          :title="bulkRemoveTitle"
          @click="openRemoval(selectedIds)"
        >
          移除记录
        </button>
      </div>
    </div>

    <div class="list-body">
      <div v-if="taskStore.historyLoading && taskStore.historyTasks.length === 0" class="empty-list">
        正在加载任务记录…
      </div>
      <div v-else-if="taskStore.historyError" class="empty-list error" role="alert" data-testid="list-error">
        <p>{{ taskStore.historyError }}</p>
        <button class="mini-btn" @click="loadTasks(true)">重试</button>
      </div>
      <div v-else-if="taskStore.historyInitialized && taskStore.historyTasks.length === 0" class="empty-list">
        没有符合条件的任务
      </div>

      <section v-for="(group, groupIndex) in groups" :key="group.key" class="task-group">
        <header class="group-head">
          <label class="group-select">
            <input
              type="checkbox"
              :checked="isGroupSelected(group)"
              :indeterminate.prop="isGroupPartial(group)"
              :aria-label="`选择 ${group.label} 的任务`"
              :data-testid="`select-group-${groupIndex}`"
              :disabled="removalBusy"
              @change="toggleGroupSelection(group)"
            />
          </label>
          <span class="group-name">{{ group.label }}</span>
          <span class="group-count">{{ group.tasks.length }}</span>
        </header>

        <div
          v-for="task in group.tasks"
          :key="task.task_id"
          class="task-item"
          :class="{ active: taskStore.activeTaskId === task.task_id }"
          @click="taskStore.trackTask(task.task_id)"
        >
          <label class="task-select" @click.stop>
            <input
              type="checkbox"
              :checked="selectedIds.includes(task.task_id)"
              :aria-label="`选择任务 ${task.task_id}`"
              :data-testid="`task-select-${task.task_id}`"
              :disabled="removalBusy"
              @change="toggleSelection(task.task_id)"
            />
          </label>
          <div class="item-main">
            <div class="item-top">
              <span class="task-title" :title="`${taskRowTitle(task)}\n${task.task_id}`">
                {{ taskRowTitle(task) }}
              </span>
              <span class="state-badge" :class="`state-${task.state}`">{{ stateLabel(task.state) }}</span>
            </div>
            <div class="item-meta">
              <span class="category-chip">{{ categoryName(task) }}</span>
              <span class="type-label">{{ typeLabel(task.type) }}</span>
              <span class="time-stamp">{{ formatTime(task.created_at) }}</span>
            </div>
            <div class="item-bottom">
              <span class="stage-name">{{ task.stage || '等待中' }}</span>
              <span v-if="task.queue_position" class="queue-pos">第 {{ task.queue_position }} 位</span>
              <span v-if="typeof task.progress === 'number'" class="progress-val">{{ task.progress.toFixed(0) }}%</span>
              <button
                class="delete-btn"
                :class="{ armed: removalIds.includes(task.task_id) }"
                :disabled="isBusy || !isTaskRemovable(task)"
                :title="isTaskRemovable(task) ? '移除任务记录' : '运行中的任务不能移除'"
                :data-testid="`remove-task-${task.task_id}`"
                @click.stop="openRemoval([task.task_id])"
              >
                <Trash2 :size="12" />
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>

    <div class="list-footer">
      <span class="loaded-count">已加载 {{ taskStore.historyTasks.length }} / {{ taskStore.historyTotal }}</span>
      <button
        v-if="taskStore.historyHasMore"
        class="mini-btn"
        data-testid="load-more"
        :disabled="taskStore.historyLoading"
        @click="loadTasks(false)"
      >
        {{ taskStore.historyLoading ? '加载中…' : '加载更多' }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.task-list-panel {
  width: min(286px, 100%);
  min-width: 0;
  max-width: 100%;
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
}

.panel-header {
  padding: 12px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--border-subtle);
  background: var(--surface-alt);
}

.title-row,
.header-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.title-icon {
  color: var(--primary);
}

.panel-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-hero);
}

.count-tag {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: var(--surface-card);
  color: var(--text-muted);
}

.btn-xs {
  height: 24px;
  width: 24px;
  padding: 0;
  border-radius: 4px;
}

.btn-xs.active {
  color: var(--primary);
  background: var(--primary-light);
}

.spinning {
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

.panel-tools {
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  border-bottom: 1px solid var(--border-subtle);
}

.search-row {
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 0 6px;
  height: 28px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--surface-card);
}

.search-icon {
  color: var(--text-muted);
  flex: none;
}

.search-row input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text-hero);
  font-size: 11px;
}

.filter-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 5px;
}

.filter-grid select:last-child {
  grid-column: 1 / -1;
}

select,
.category-create input,
.rename-input {
  min-width: 0;
  height: 26px;
  padding: 0 6px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--surface-card);
  color: var(--text-body);
  font-size: 11px;
  outline: none;
}

select:focus,
input:focus {
  border-color: var(--primary-border);
}

.mini-btn {
  flex: none;
  height: 24px;
  padding: 0 7px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--surface-card);
  color: var(--text-body);
  font-size: 10px;
  cursor: pointer;
}

.mini-btn:hover:not(:disabled) {
  border-color: var(--primary-border);
  color: var(--primary);
}

.mini-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.mini-btn.ghost {
  background: transparent;
}

.mini-btn.danger {
  color: var(--danger-text);
  border-color: var(--danger-border);
}

.category-manager {
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 220px;
  overflow-y: auto;
  border-bottom: 1px solid var(--border-subtle);
  background: var(--surface-alt);
}

.category-create {
  display: flex;
  gap: 5px;
}

.category-create input {
  flex: 1;
}

.manager-empty {
  font-size: 10px;
  color: var(--text-muted);
  padding: 2px 0;
}

.tool-error {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 10px;
  color: var(--danger-text);
}

.tool-error span {
  flex: 1;
}

.category-row {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  padding: 4px;
  border-radius: var(--radius-sm);
  background: var(--surface-card);
}

.category-name {
  flex: 1;
  min-width: 60px;
  font-size: 11px;
  color: var(--text-hero);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.category-count {
  font-size: 9px;
  color: var(--text-muted);
}

.rename-input {
  flex: 1;
  min-width: 60px;
}

.icon-btn {
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: 3px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.icon-btn:hover {
  color: var(--primary);
  background: var(--primary-light);
}

.icon-btn.danger:hover {
  color: var(--danger-text);
  background: var(--danger-light);
}

.category-delete-confirm {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 4px;
  padding-top: 4px;
  border-top: 1px dashed var(--border-subtle);
  font-size: 9px;
  color: var(--text-muted);
}

.category-delete-confirm span {
  flex: 1;
}

.inline-error,
.inline-success {
  margin: 6px 10px 0;
  padding: 6px 8px;
  display: flex;
  align-items: flex-start;
  gap: 6px;
  border-radius: var(--radius-sm);
  font-size: 10px;
  line-height: 1.45;
}

.inline-error {
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
}

.inline-error span,
.inline-success {
  flex: 1;
}

.inline-success {
  color: var(--success-text, #15803d);
  background: var(--success-light, #dcfce7);
  border: 1px solid var(--success-border, #bbf7d0);
}

.removal-confirm {
  margin: 6px 10px 0;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-md);
  background: var(--danger-light);
}

.confirm-title {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-hero);
}

.cleanup-toggle {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 10px;
  color: var(--text-body);
}

.confirm-hint {
  font-size: 9px;
  color: var(--text-muted);
  line-height: 1.4;
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 5px;
}

.selection-bar {
  margin: 6px 10px 0;
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-md);
  background: var(--primary-light);
}

.selection-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 10px;
  color: var(--text-body);
}

.selection-warning {
  color: var(--danger-text);
}

.selection-actions {
  display: flex;
  gap: 5px;
}

.selection-actions select {
  flex: 1;
}

.list-body {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.empty-list {
  padding: 30px 10px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
}

.empty-list.error {
  color: var(--danger-text);
}

.empty-list.error p {
  margin-bottom: 8px;
}

.task-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.group-head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 2px 2px;
  font-size: 11px;
  color: var(--text-muted);
}

.group-select,
.task-select {
  display: inline-flex;
  align-items: center;
  flex: none;
}

.group-select input,
.task-select input {
  accent-color: var(--primary);
}

.group-name {
  flex: 1;
  font-weight: 600;
  letter-spacing: 0.02em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.group-count {
  padding: 0 6px;
  border-radius: var(--radius-pill);
  background: var(--surface-alt);
}

.task-item {
  padding: 9px 10px;
  border-radius: var(--radius-md);
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
  cursor: pointer;
  display: flex;
  align-items: flex-start;
  gap: 7px;
  transition: background-color var(--dur-fast) var(--ease-ui), border-color var(--dur-fast) var(--ease-ui);
}

.task-item:nth-child(n + 15) {
  content-visibility: auto;
  contain-intrinsic-size: auto none auto 62px;
}

.task-item:hover {
  background: var(--hover-bg);
  border-color: var(--border-light);
}

.task-item.active {
  background: var(--primary-light);
  border-color: var(--primary-border);
}

.task-select {
  padding-top: 2px;
}

.item-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.item-top,
.item-meta,
.item-bottom {
  display: flex;
  align-items: center;
  gap: 5px;
}

.task-title {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-hero);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.state-badge {
  flex: none;
  font-size: 10px;
  font-weight: 500;
  padding: 1px 6px;
  border-radius: 4px;
}

.state-running { background: var(--primary-light); color: var(--primary-text); }
.state-queued { background: #f1f5f9; color: #475569; }
.state-succeeded { background: #dcfce7; color: #15803d; }
.state-failed { background: #fee2e2; color: #b91c1c; }
.state-cancelled,
.state-cancelling { background: #fef3c7; color: #b45309; }

.item-meta {
  font-size: 10px;
  color: var(--text-muted);
}

.category-chip {
  max-width: 88px;
  padding: 0 5px;
  border-radius: 3px;
  background: var(--surface-alt);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.type-label {
  flex: none;
}

.time-stamp {
  margin-left: auto;
  flex: none;
}

.item-bottom {
  font-size: 10px;
  color: var(--text-muted);
}

.stage-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.progress-val {
  flex: none;
  font-weight: 600;
  color: var(--primary);
}

.queue-pos {
  flex: none;
  font-size: 10px;
  color: var(--text-muted);
  white-space: nowrap;
}

.delete-btn {
  flex: none;
  width: 22px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border-subtle);
  border-radius: 4px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.delete-btn:hover:not(:disabled) {
  color: var(--danger-text);
  border-color: var(--danger-text);
}

.delete-btn.armed {
  color: #fff;
  background: var(--danger-text);
  border-color: var(--danger-text);
}

.delete-btn:disabled {
  opacity: 0.4;
  cursor: default;
}

.list-footer {
  padding: 6px 10px 8px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border-top: 1px solid var(--border-subtle);
}

.loaded-count {
  font-size: 9px;
  color: var(--text-muted);
}

@media (max-width: 1000px) {
  .task-list-panel {
    width: 100%;
    min-width: 0;
    height: min(42vh, 420px);
    min-height: 240px;
    max-height: 420px;
  }
}
</style>
