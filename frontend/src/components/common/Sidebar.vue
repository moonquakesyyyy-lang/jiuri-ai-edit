<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useAppStore, type ViewType } from '@/stores/app-state';
import { useTaskStore } from '@/stores/task-store';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import type { ProjectSpaceRecord } from '@/services/agent-session-api';
import { projectSpaceApi } from '@/services/project-space-api';
import BrandLogo from '@/components/common/BrandLogo.vue';
import HairlineBurger from '@/components/common/HairlineBurger.vue';
import { Activity, Settings, LayoutDashboard, FolderOpen, ListChecks, BriefcaseBusiness, MessageSquareText, MessageSquarePlus, PanelsTopLeft, ChevronRight, RefreshCw, Sparkles } from 'lucide-vue-next';

const appStore = useAppStore();
const taskStore = useTaskStore();
const sessionStore = useAgentSessionStore();
const handoffStore = useCreationHandoffStore();
const props = defineProps<{ compact?: boolean }>();
const projects = ref<ProjectSpaceRecord[]>([]);
const sessionsOpen = ref(false);
const projectsOpen = ref(false);
const railOpen = ref(false);
const listError = ref('');
const actionError = ref('');
const loadingProjects = ref(false);
const projectsLoadedAt = ref(0);
const PROJECT_LIST_TTL_MS = 5_000;
const currentSessionId = computed(() => sessionStore.sessionId || '');
const currentProject = computed(() => projects.value.find(item => item.session_id === currentSessionId.value) ?? null);
const sessions = computed(() => projects.value.filter(item => item.workspace === 'agent'));
const newSessionBlocked = computed(() => Boolean(
  sessionStore.running || sessionStore.taskActive || sessionStore.pendingOps > 0
  || sessionStore.pendingConfirmations.length > 0 || sessionStore.snapshot?.active_run_id
  || sessionStore.snapshot?.project_busy || sessionStore.snapshot?.subtitle_transcription_pending
));

interface SidebarNavItem {
  id: ViewType;
  label: string;
  icon: any;
  /** 这些视图也算本项的子页面，用于高亮 */
  alsoActiveFor?: ViewType[];
  badge?: () => number | string | null;
}

const navItems: SidebarNavItem[] = [
  {
    id: 'creation-home',
    label: '创作工作台',
    icon: LayoutDashboard,
    alsoActiveFor: ['agent-chat', 'mix', 'replicate', 'hypit'],
  },
  {
    id: 'direct-gen',
    label: '快速生成',
    icon: Sparkles,
  },
  { id: 'projects', label: '探索作品', icon: BriefcaseBusiness },
  {
    id: 'assets',
    label: '素材库',
    icon: FolderOpen,
  },
  {
    id: 'tasks',
    label: '任务记录',
    icon: ListChecks,
    badge: () => {
      const activeCount = taskStore.taskList.filter(
        (t) => t.state === 'running' || t.state === 'queued'
      ).length;
      return activeCount > 0 ? activeCount : null;
    },
  },
  {
    id: 'local-ops',
    label: '本地运维',
    icon: Activity,
  },
];

function isActive(item: SidebarNavItem): boolean {
  const view = appStore.currentView;
  return view === item.id || Boolean(item.alsoActiveFor?.includes(view));
}

function selectView(view: ViewType) {
  appStore.currentView = view;
  railOpen.value = false;
}

function openCreatorHome() {
  handoffStore.conversationOpen = false;
  handoffStore.creationMode = 'generate';
  selectView('creation-home');
}

function selectProjectsView() {
  selectView('projects');
}

function describeError(cause: unknown): string {
  if (cause instanceof Error && cause.message) return cause.message;
  const text = String(cause ?? '').trim();
  return text || '操作未完成，请重试。';
}

async function loadProjects(force = false) {
  if (loadingProjects.value) return;
  if (!force && projects.value.length && Date.now() - projectsLoadedAt.value < PROJECT_LIST_TTL_MS) return;
  loadingProjects.value = true; listError.value = '';
  try {
    projects.value = (await projectSpaceApi.list('', false, 8)).projects;
    projectsLoadedAt.value = Date.now();
  } catch (cause) { listError.value = describeError(cause); }
  finally { loadingProjects.value = false; }
}

async function toggleSessions() {
  sessionsOpen.value = !sessionsOpen.value;
  if (sessionsOpen.value) await loadProjects();
}

async function toggleProjects() {
  projectsOpen.value = !projectsOpen.value;
  if (projectsOpen.value) await loadProjects();
}

function refreshProjects() {
  actionError.value = '';
  void loadProjects(true);
}

function getProjectStatusText(project: ProjectSpaceRecord): string {
  const taskCount = project.summary.task_count || project.activity?.task_count || 0;
  if (project.busy ?? project.activity?.busy) return '执行中';
  if (project.pending_items?.length) return '待确认';
  if (taskCount) return `${taskCount} 项任务`;
  if (project.summary.asset_count) return `${project.summary.asset_count} 个素材`;
  return '空作品';
}

async function openSession(sessionId: string) {
  actionError.value = '';
  if (sessionId === sessionStore.sessionId && sessionId) {
    handoffStore.creationMode = 'generate';
    handoffStore.conversationOpen = true;
    appStore.currentView = 'creation-home';
    railOpen.value = false;
    return;
  }
  try {
    if (sessionId) {
      await sessionStore.openProject(sessionId, 'agent');
    } else if (sessionStore.sessionId || newSessionBlocked.value) {
      if (newSessionBlocked.value) throw new Error('当前创作仍有待完成操作，处理完成后可开始新对话。');
      await sessionStore.reset();
    }
    handoffStore.creationMode = 'generate';
    handoffStore.conversationOpen = Boolean(sessionId);
    appStore.currentView = 'creation-home';
    projectsLoadedAt.value = 0;
    railOpen.value = false;
  } catch (cause) { actionError.value = describeError(cause); }
}

function creationModeCanvas() {
  handoffStore.conversationOpen = false;
  handoffStore.creationMode = 'canvas';
  appStore.currentView = 'creation-home';
  railOpen.value = false;
}

async function openCanvas(project: ProjectSpaceRecord | null = currentProject.value) {
  actionError.value = '';
  if (project && project.session_id !== sessionStore.sessionId) {
    try { await sessionStore.openProject(project.session_id, project.workspace as 'agent' | 'mix' | 'replicate' | 'hypit'); }
    catch (cause) { actionError.value = describeError(cause); return; }
  }
  creationModeCanvas();
}

watch(currentSessionId, () => { projectsLoadedAt.value = 0; });

function handleKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && railOpen.value) railOpen.value = false;
}

onMounted(() => window.addEventListener('keydown', handleKeydown));
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown));

</script>

<template>
  <aside class="sidebar" :class="{ 'rail-open': railOpen }">
    <button type="button" class="sidebar-brand" data-testid="sidebar-brand-home" aria-label="九日AI剪辑 创作工作台"
      title="九日AI剪辑" @click="openCreatorHome"><BrandLogo :size="24" class="sidebar-brand-mark" /><span>九日AI剪辑</span></button>
    <button
      v-if="!props.compact"
      type="button"
      class="rail-toggle"
      data-testid="toggle-sidebar-rail"
      aria-controls="sidebar-panels"
      :aria-expanded="railOpen"
      :aria-label="railOpen ? '收起对话与画布列表' : '展开对话与画布列表'"
      :title="railOpen ? '收起对话与画布列表' : '展开对话与画布列表'"
      @click="railOpen = !railOpen"
    >
      <HairlineBurger :open="railOpen" />
      <span v-if="actionError || listError" class="rail-dot" aria-hidden="true"></span>
    </button>

    <nav class="nav-list" aria-label="主导航">
      <span class="nav-section">工作区</span>
      <button
        v-for="item in navItems"
        :key="item.id"
        class="nav-item"
        :class="{ active: isActive(item) }"
        :data-view="item.id"
        :aria-label="item.label"
        :title="item.label"
        :aria-current="isActive(item) ? 'page' : undefined"
        @click="item.id === 'creation-home' ? openCreatorHome() : selectView(item.id)"
      >
        <component :is="item.icon" class="nav-icon" :size="16" :stroke-width="1.75" />
        <span class="nav-label">{{ item.label }}</span>
        <span v-if="item.badge && item.badge()" class="nav-badge">
          {{ item.badge() }}
        </span>
      </button>
    </nav>

    <div v-if="!props.compact" id="sidebar-panels" class="sidebar-panels">
    <p v-if="actionError" class="sidebar-error" role="alert" data-testid="sidebar-action-error">
      <span>{{ actionError }}</span>
      <button type="button" aria-label="关闭错误提示" @click="actionError = ''">关闭</button>
    </p>
    <p v-if="listError" class="sidebar-error" role="alert" data-testid="sidebar-list-error">
      <span>列表读取失败：{{ listError }}</span>
      <button type="button" @click="refreshProjects">重试</button>
    </p>

    <section class="sidebar-group" aria-label="对话列表">
      <header class="sidebar-group-heading">
        <button type="button" class="sidebar-group-toggle" data-testid="toggle-session-list" :aria-expanded="sessionsOpen"
          aria-label="切换对话列表" @click="toggleSessions">
          <ChevronRight :size="13" :class="{ expanded: sessionsOpen }" aria-hidden="true" />
          <span>对话</span>
        </button>
        <button type="button" class="sidebar-group-icon" data-testid="refresh-session-list" aria-label="刷新对话列表"
          title="刷新对话列表" @click="refreshProjects">
          <RefreshCw :size="13" aria-hidden="true" />
        </button>
        <button type="button" class="sidebar-group-icon" data-testid="new-creation-conversation" aria-label="开始新对话"
          :disabled="newSessionBlocked" :title="newSessionBlocked ? '当前创作有待完成操作' : '开始新对话'"
          @click="openSession('')"><MessageSquarePlus :size="14" aria-hidden="true" /></button>
      </header>
      <template v-if="sessionsOpen">
        <p v-if="!sessions.length && loadingProjects" class="sidebar-list-state" role="status">正在读取对话…</p>
        <p v-else-if="!sessions.length && listError" class="sidebar-list-state" role="status">
          读取失败<button @click="loadProjects(true)">重试</button>
        </p>
        <p v-else-if="!sessions.length" class="sidebar-list-state">暂无对话</p>
        <button v-for="session in sessions" :key="session.session_id" type="button"
          class="sidebar-entity-item" :class="{ active: session.session_id === currentSessionId }"
          :data-testid="`sidebar-session-${session.session_id}`" @click="openSession(session.session_id)">
          <MessageSquareText :size="14" aria-hidden="true" /><span>{{ session.title || session.summary.excerpt || '创作对话' }}</span>
        </button>
        <p v-if="currentSessionId && !sessions.some(item => item.session_id === currentSessionId)" class="sidebar-list-state">
          当前对话未出现在最近列表
        </p>
      </template>
    </section>

    <section class="sidebar-group" aria-label="画布列表">
      <header class="sidebar-group-heading">
        <button type="button" class="sidebar-group-toggle" data-testid="toggle-project-list" :aria-expanded="projectsOpen"
          aria-label="切换画布列表" @click="toggleProjects">
          <ChevronRight :size="13" :class="{ expanded: projectsOpen }" aria-hidden="true" />
          <span>画布</span>
        </button>
        <button type="button" class="sidebar-group-icon" data-testid="refresh-project-list" aria-label="刷新画布列表"
          title="刷新画布列表" @click="refreshProjects">
          <RefreshCw :size="13" aria-hidden="true" />
        </button>
        <button type="button" class="sidebar-group-icon" data-testid="open-creation-canvas" aria-label="打开创作画布"
          title="打开创作画布" @click="openCanvas()"><PanelsTopLeft :size="14" aria-hidden="true" /></button>
      </header>
      <template v-if="projectsOpen">
        <p v-if="loadingProjects" class="sidebar-list-state" role="status">正在读取作品…</p>
        <p v-else-if="listError && !projects.length" class="sidebar-list-state" role="status">
          读取失败<button @click="loadProjects(true)">重试</button>
        </p>
        <p v-else-if="!projects.length" class="sidebar-list-state">暂无作品</p>
        <button v-for="project in projects" :key="project.session_id" type="button"
          class="sidebar-entity-item" :class="{ active: project.session_id === currentSessionId }"
          :data-testid="`sidebar-project-${project.session_id}`" @click="openCanvas(project)">
          <BriefcaseBusiness :size="14" aria-hidden="true" /><span>{{ project.title || project.session_id }}</span>
          <small>{{ getProjectStatusText(project) }}</small>
        </button>
        <button type="button" class="sidebar-list-state sidebar-open-projects"
          data-testid="open-all-projects" @click="selectProjectsView">全部作品</button>
      </template>
    </section>
    </div>

    <!-- 底部：固定「设置」入口 + 桥状态（只在异常时醒目） -->
    <div class="sidebar-footer">
      <button
        class="nav-item settings-item"
        :class="{ active: appStore.currentView === 'settings' }"
        data-view="settings"
        aria-label="设置"
        title="设置"
        :aria-current="appStore.currentView === 'settings' ? 'page' : undefined"
        @click="selectView('settings')"
      >
        <Settings class="nav-icon" :size="16" :stroke-width="1.75" />
        <span class="nav-label">设置</span>
      </button>
      <div
        v-if="!appStore.isDesktopBridgeReady"
        class="bridge-warning"
        title="当前为浏览器调试，桌面原生文件拖放降级"
      >
        <span class="dot"></span>
        <span class="bridge-text">桌面桥未就绪</span>
      </div>
      <div v-else class="bridge-ok" title="已挂接桌面原生文件系统与窗口控制">
        <span class="dot"></span>
        <span class="bridge-text">本地模式</span>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.sidebar {
  overflow-y: auto;
  overscroll-behavior: contain;
  width: 204px;
  min-width: 184px;
  height: calc(100vh - 36px);
  display: flex;
  flex-direction: column;
  padding: 12px 10px;
  background: var(--bg-nav);
  border-right: 1px solid var(--border);
  z-index: 10;
}

.rail-toggle {
  display: none;
  position: relative;
  width: 40px;
  height: 36px;
  margin: 0 auto 6px;
  place-items: center;
  border: 0;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--text-body);
  cursor: pointer;
}

.rail-toggle:hover {
  background: var(--hover-bg);
  color: var(--text-hero);
}

.sidebar-brand { display: flex; align-items: center; gap: 9px; width: 100%; min-width: 0; height: 36px; margin: 0 0 10px; padding: 0 8px; border: 0; border-radius: var(--radius-md); background: transparent; color: var(--text-hero); font: inherit; font-size: 13px; font-weight: 650; letter-spacing: -0.01em; text-align: left; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui); }
.sidebar-brand:hover { background: var(--hover-bg); }
.sidebar-brand > span:last-child { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sidebar-brand-mark { flex: 0 0 24px; filter: drop-shadow(0 1px 2px rgba(15, 23, 42, 0.08)); }
.sidebar-brand:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }

.rail-dot {
  position: absolute;
  top: 5px;
  right: 5px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warning);
}

.nav-list {
  display: flex;
  flex-direction: column;
  gap: 1px;
  flex: 1;
}

.nav-section {
  padding: 0 10px 6px;
  font-size: 11px;
  color: var(--text-muted);
}

.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  height: 34px;
  padding: 0 10px;
  border-radius: var(--radius-md);
  border: none;
  background: transparent;
  color: var(--text-body);
  font-family: inherit;
  font-size: 13px;
  cursor: pointer;
  text-align: left;
  transition: background-color var(--dur-fast) var(--ease-ui),
    color var(--dur-fast) var(--ease-ui),
    box-shadow var(--dur-fast) var(--ease-ui);
}

.nav-item:hover {
  background: var(--hover-bg);
  color: var(--text-hero);
}

/* 选中项：轻浮雕白卡 + 品牌色图标点亮，干净有质感 */
.nav-item.active {
  background: var(--surface-card);
  box-shadow: 0 0 0 1px var(--border), var(--shadow-sm);
  color: var(--text-hero);
  font-weight: 600;
}

.nav-item.active::before {
  content: '';
  position: absolute;
  left: 0;
  top: 9px;
  bottom: 9px;
  width: 3px;
  border-radius: 2px;
  background: var(--brand);
}

.nav-icon {
  flex-shrink: 0;
  color: var(--text-muted);
  transition: color var(--dur-fast) var(--ease-ui);
}

.nav-item:hover .nav-icon {
  color: var(--text-title);
}

.nav-item.active .nav-icon {
  color: var(--brand);
}

.nav-label {
  flex: 1;
}

.nav-badge {
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 600;
  border-radius: var(--radius-full);
  background: var(--brand);
  color: #ffffff;
}

.sidebar-panels { display: flex; flex-direction: column; gap: 4px; margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--border-subtle); }
.sidebar-group { display: flex; flex-direction: column; gap: 2px; padding: 2px 0 0; }
.sidebar-group-heading { display: flex; align-items: center; gap: 2px; min-height: 30px; padding: 0 2px; color: var(--text-sub); font-size: 12px; font-weight: 550; }
.sidebar-group-toggle { flex: 1; min-width: 0; display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 6px; border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--text-sub); font: inherit; font-size: 12px; font-weight: 550; text-align: left; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui); }
.sidebar-group-toggle:hover { background: var(--hover-bg); color: var(--text-title); }
.sidebar-group-icon { display: grid; place-items: center; width: 26px; height: 26px; border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--text-muted); cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui); }
.sidebar-group-icon:hover:not(:disabled) { background: var(--hover-bg); color: var(--text-title); }
.sidebar-group-icon:disabled { opacity: 0.4; cursor: not-allowed; }
.sidebar-group-heading svg { transition: transform var(--dur-fast) var(--ease-ui); }
.sidebar-group-heading svg.expanded { transform: rotate(90deg); }
.sidebar-entity-item { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 30px; padding: 0 9px 0 12px; border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--text-body); text-align: left; font: inherit; font-size: 12px; cursor: pointer; transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui); }
.sidebar-entity-item:hover, .sidebar-entity-item.active { background: var(--hover-bg); color: var(--text-title); }
.sidebar-entity-item.active { font-weight: 550; }
.sidebar-entity-item svg { flex: 0 0 auto; color: var(--text-muted); }
.sidebar-entity-item.active svg { color: var(--text-title); }
.sidebar-entity-item > span { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sidebar-entity-item > small { flex: 0 0 auto; color: var(--text-muted); font-size: 10.5px; white-space: nowrap; }
.sidebar-list-state { display: flex; align-items: center; gap: 6px; min-width: 0; margin: 0; padding: 5px 10px; color: var(--text-muted); font-size: 11px; }
.sidebar-list-state button { border: 0; background: transparent; color: var(--brand); font: inherit; cursor: pointer; }
.sidebar-open-projects { width: 100%; padding-left: 30px; border: 0; background: transparent; text-align: left; cursor: pointer; transition: color var(--dur-fast) var(--ease-ui); }
.sidebar-open-projects:hover { color: var(--text-title); }

.sidebar-error {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0 0 4px;
  padding: 6px 9px;
  border-radius: var(--radius-sm);
  background: var(--warning-bg, rgba(234, 179, 8, 0.12));
  color: var(--warning-text, #8a5a00);
  font-size: 10.5px;
  line-height: 1.45;
}

.sidebar-error > span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.sidebar-error > button { flex: 0 0 auto; padding: 0; border: 0; background: transparent; color: var(--brand); font: inherit; cursor: pointer; }

.sidebar-footer {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 8px 0 2px;
  border-top: 1px solid var(--border);
}

.bridge-warning,
.bridge-ok {
  padding: 0 10px;
}

.bridge-warning,
.bridge-ok {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--text-muted);
}

.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.bridge-ok .dot { background: var(--success); }
.bridge-warning { color: var(--warning-text); }
.bridge-warning .dot { background: var(--warning); }

@media (max-width: 640px) {
  .sidebar {
    width: 56px;
    min-width: 56px;
    padding: 8px 6px;
    overflow: visible;
  }

  .rail-toggle { display: grid; }

  .nav-section { display: none; }
  .sidebar-brand { justify-content: center; width: 40px; margin-right: auto; margin-left: auto; padding: 0; }
  .sidebar-brand > span:last-child { display: none; }

  .nav-item {
    justify-content: center;
    gap: 0;
    height: 40px;
    padding: 0;
  }

  .nav-label { display: none; }

  .nav-badge {
    position: absolute;
    top: 3px;
    right: 3px;
    min-width: 14px;
    height: 14px;
    padding: 0 3px;
    font-size: 9px;
  }

  .sidebar-panels { display: none; }

  .sidebar.rail-open .sidebar-panels {
    display: flex;
    position: fixed;
    top: 36px;
    bottom: 0;
    left: 56px;
    width: min(200px, calc(100vw - 68px));
    padding: 10px;
    overflow-y: auto;
    background: var(--bg-nav);
    border-right: 1px solid var(--border);
    box-shadow: 0 12px 32px rgba(15, 23, 42, 0.16);
    z-index: 30;
  }

  .sidebar.rail-open { z-index: 30; }

  .sidebar-footer .nav-item { justify-content: center; padding: 0; }
  .sidebar-footer .nav-label { display: none; }
  .bridge-warning, .bridge-ok { justify-content: center; padding: 0; }
  .bridge-text { display: none; }
}
</style>
