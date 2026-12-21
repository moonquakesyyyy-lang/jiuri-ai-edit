<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onBeforeUnmount, watch } from 'vue';
import type { Component } from 'vue';
import { useAppStore, type ViewType } from '@/stores/app-state';
import { useAssetStore } from '@/stores/asset-store';
import { useTaskStore } from '@/stores/task-store';
import { desktopBridge } from '@/services/desktop-bridge';
import TitleBar from '@/components/common/TitleBar.vue';
import Sidebar from '@/components/common/Sidebar.vue';
import ToastContainer from '@/components/common/ToastContainer.vue';
import UpdateBanner from '@/components/common/UpdateBanner.vue';
import { useUpdateStore } from '@/stores/update-store';

import CreationWorkbenchView from '@/views/CreationWorkbenchView.vue';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';

const appStore = useAppStore();
const assetStore = useAssetStore();
const taskStore = useTaskStore();
const updateStore = useUpdateStore();
const creationHandoff = useCreationHandoffStore();
watch(() => appStore.currentView, (view) => {
  if (view === 'agent-chat') {
    creationHandoff.conversationOpen = true;
    appStore.currentView = 'creation-home';
  }
}, { immediate: true, flush: 'sync' });

/**
 * 视图映射表：新增页面只改这里，不再堆三元表达式。
 * `legacy` 保留为原版 Web UI 兜底入口，已从主导航移除，不进正常业务流。
 */
const viewMap: Record<ViewType, Component> = {
  workbench: defineAsyncComponent(() => import('@/views/WorkbenchView.vue')),
  'creation-home': CreationWorkbenchView,
  'direct-gen': defineAsyncComponent(() => import('@/views/GenerationStreamView.vue')),
  mix: defineAsyncComponent(() => import('@/views/BatchRemixView.vue')),
  replicate: defineAsyncComponent(() => import('@/views/ReplicateView.vue')),
  agent: defineAsyncComponent(() => import('@/views/AgentPlanView.vue')),
  'agent-work': defineAsyncComponent(() => import('@/views/AgentWorkbenchView.vue')),
  'agent-chat': CreationWorkbenchView,
  tools: defineAsyncComponent(() => import('@/views/ToolsView.vue')),
  jobs: defineAsyncComponent(() => import('@/views/JobsView.vue')),
  tasks: defineAsyncComponent(() => import('@/views/TaskMonitorView.vue')),
  assets: defineAsyncComponent(() => import('@/views/MaterialLibraryView.vue')),
  projects: defineAsyncComponent(() => import('@/views/ProjectSpaceView.vue')),
  stores: defineAsyncComponent(() => import('@/views/StoresView.vue')),
  hypit: defineAsyncComponent(() => import('@/views/HypitView.vue')),
  'local-ops': defineAsyncComponent(() => import('@/views/LocalOpsView.vue')),
  settings: defineAsyncComponent(() => import('@/views/SettingsView.vue')),
  legacy: defineAsyncComponent(() => import('@/views/LegacyWorkbenchView.vue')),
};

const currentComponent = computed<Component>(
  () => viewMap[appStore.currentView] ?? CreationWorkbenchView
);

let disposeNativeDrop: (() => void) | null = null;
let idlePreloadHandle: number | null = null;
let idlePreloadIsCallback = false;

function scheduleFrequentViewPreload(): void {
  if (typeof window === 'undefined') return;
  const runPreload = () => {
    idlePreloadHandle = null;
    void Promise.allSettled([
      import('@/views/GenerationStreamView.vue'),
      import('@/views/ProjectSpaceView.vue'),
      import('@/views/MaterialLibraryView.vue'),
      import('@/views/TaskMonitorView.vue'),
      import('@/views/LocalOpsView.vue'),
      import('@/views/SettingsView.vue'),
      import('@/components/creation-canvas/CreationCanvasWorkspace.vue'),
    ]);
  };
  const win = window as Window & {
    requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
  };
  if (typeof win.requestIdleCallback === 'function') {
    idlePreloadIsCallback = true;
    idlePreloadHandle = win.requestIdleCallback(runPreload, { timeout: 1500 });
  } else {
    idlePreloadIsCallback = false;
    idlePreloadHandle = window.setTimeout(runPreload, 700);
  }
}
let lastDropKey = '';
let lastDropAt = 0;

/** 同一次拖放可能同时触发宿主回调与队列拉取，这里做 1 秒内同路径去重。 */
async function importDroppedPaths(paths: string[] | undefined): Promise<void> {
  if (!paths || paths.length === 0) return;
  const key = paths.join('|');
  const now = Date.now();
  if (key === lastDropKey && now - lastDropAt < 1000) return;
  lastDropKey = key;
  lastDropAt = now;
  await assetStore.importFromPaths(paths);
}

onMounted(async () => {
  // 界面固定浅色：清理历史残留的深色类名
  appStore.applyTheme();

  // Electron 薄壳：preload 捕获真实路径后回调（唯一可信的拖放来源）
  disposeNativeDrop = desktopBridge.onNativeDrop((paths) => {
    void importDroppedPaths(paths);
  });

  // 挂载桌面外壳原生拖放回调 (支持宿主直接传参和主动拉取队列两种契约模式)
  window.__JIURI_NATIVE_DROP__ = async (paths?: string[]) => {
    console.info('[App] 收到桌面原生拖放通知:', paths);
    let targetPaths = paths;
    if (!targetPaths || !Array.isArray(targetPaths) || targetPaths.length === 0) {
      try {
        targetPaths = await desktopBridge.takeDroppedFiles();
      } catch (err) {
        console.warn('[App] 主动拉取原生拖放队列失败:', err);
      }
    }
    await importDroppedPaths(targetPaths);
  };

  // 通知宿主前端已挂载（Electron 主进程据此显示窗口）
  try {
    await desktopBridge.notifyReady();
  } catch (err) {
    console.warn('[App] 通知桌面宿主就绪失败:', err);
  }

  // 服务健康检查
  await appStore.checkHealth();
  // 原引擎冷启动比后端慢：未就绪时每 5s 自动复查，页头不再停在「AI 未就绪」
  appStore.startHealthAutoRefresh();

  // 获取初始任务历史
  await taskStore.fetchTasks();

  // 自动更新状态（主进程在后台检查/下载，这里只接状态）
  void updateStore.init();

  // 空闲帧静默预热侧栏高频视图与画布，消除首次点击切页停顿
  scheduleFrequentViewPreload();
});

onBeforeUnmount(() => {
  if (idlePreloadHandle !== null && typeof window !== 'undefined') {
    const win = window as Window & { cancelIdleCallback?: (id: number) => void };
    if (idlePreloadIsCallback && typeof win.cancelIdleCallback === 'function') {
      win.cancelIdleCallback(idlePreloadHandle);
    } else {
      window.clearTimeout(idlePreloadHandle);
    }
    idlePreloadHandle = null;
  }
  // 组件卸载时释放所有活跃 SSE 订阅
  taskStore.stopAllSubscriptions();
  appStore.stopHealthAutoRefresh();
  updateStore.stop();
  if (disposeNativeDrop) {
    disposeNativeDrop();
    disposeNativeDrop = null;
  }
  delete window.__JIURI_NATIVE_DROP__;
});
</script>

<template>
  <div class="app-layout">
    <!-- 顶部原生无边框控制栏 -->
    <TitleBar />
    <UpdateBanner />

    <!-- 主工作区主体 -->
    <div class="main-body">
      <!-- 侧边导航栏 -->
      <Sidebar />

      <!-- 主视图区域：使用 KeepAlive 保持页面切换状态，限制最大驻留视图数防内存膨胀 -->
      <main class="content-viewport">
        <KeepAlive :max="8">
          <component :is="currentComponent" />
        </KeepAlive>
      </main>
    </div>

    <!-- 全局消息浮层 -->
    <ToastContainer />
  </div>
</template>

<style scoped>
@media (max-width: 520px) {
  .content-viewport { padding: 10px 8px; }
}

.app-layout {
  display: flex;
  flex-direction: column;
  height: 100vh;
  width: 100vw;
  overflow: hidden;
}

.main-body {
  display: flex;
  flex: 1;
  min-height: 0;
  position: relative;
  z-index: 2;
}

.content-viewport {
  flex: 1;
  min-width: 0;
  padding: 20px 24px;
  /* 竖向单层顺滑滚动，防滚到底穿透抖动，且预留稳定滚动条槽避免内容左右跳动 */
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  display: flex;
  flex-direction: column;
}
</style>
