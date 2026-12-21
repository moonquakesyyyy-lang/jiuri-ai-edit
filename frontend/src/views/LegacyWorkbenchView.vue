<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount } from 'vue';
import { useAppStore } from '@/stores/app-state';
import { apiClient } from '@/services/api-client';
import { desktopBridge } from '@/services/desktop-bridge';
import { createLegacyMessageHandler } from '@/services/legacy-message-bridge';
import {
  Sparkles,
  RotateCw,
  Cpu,
} from 'lucide-vue-next';

const appStore = useAppStore();

const iframeRef = ref<HTMLIFrameElement | null>(null);
const serviceBaseUrl = computed(() => appStore.legacyStatus?.url || '');
// 旧页面是裸 fetch：必须走兼容层的会话入口，裸 origin 会被 401。
const currentIframeSrc = computed(
  () => appStore.legacyStatus?.workbench_url || appStore.legacyStatus?.url || '',
);
const retrying = ref(false);
const frameError = ref('');
const retryError = ref('');
let disposed = false;
let retryTimer: ReturnType<typeof setTimeout> | undefined;
const messageBridge = createLegacyMessageHandler(() => iframeRef.value, () => serviceBaseUrl.value);

// 服务就绪判断
const isServiceRunning = computed(() => {
  return appStore.legacyStatus?.available === true && Boolean(currentIframeSrc.value);
});

function originOf(url: string): string {
  try {
    return new URL(url).origin;
  } catch {
    return '';
  }
}

// 当前文档的 CSP 实际放行了哪些 frame 源（由后端逐文档注入，精确 origin）
const documentFrameOrigins = computed<string[]>(() => {
  const list = window.__JIURI_BOOTSTRAP__?.frameOrigins;
  return Array.isArray(list) ? list : [];
});

const legacyOrigin = computed(() => originOf(currentIframeSrc.value));

/**
 * 旧引擎换端口后，当前文档的 CSP 不会自动放宽。
 * 这里只提示「需刷新」，不自动刷新——自动刷新会丢掉正在编辑的模型表单。
 */
const framePolicyStale = computed(() => {
  const origin = legacyOrigin.value;
  if (!origin) return false;
  return !documentFrameOrigins.value.includes(origin);
});

function confirmReloadDocument() {
  if (!framePolicyStale.value) return;
  window.location.reload();
}

// 刷新状态
async function refreshStatus() {
  await appStore.checkLegacyStatus();
}

// 重新加载内嵌工作台
function reloadIframe() {
  frameError.value = '';
  if (iframeRef.value) {
    iframeRef.value.src = currentIframeSrc.value;
  }
}

async function retryStart() {
  if (retrying.value || appStore.legacyChecking) return;
  retrying.value = true;
  retryError.value = '';
  try {
    if (desktopBridge.isAvailable()) {
      const result = await desktopBridge.restartLegacy();
      if (result) appStore.legacyStatus = apiClient.normalizeLegacyStatus(result);
    }
    await refreshStatus();
  } catch (err) { retryError.value = (err as Error).message; }
  finally { retrying.value = false; }
}

async function checkUntilReady() {
  await refreshStatus();
  if (!disposed && !isServiceRunning.value) retryTimer = setTimeout(checkUntilReady, 3000);
}
onMounted(() => {
  window.addEventListener('message', messageBridge.handler);
  void checkUntilReady();
});
onBeforeUnmount(() => {
  disposed = true;
  clearTimeout(retryTimer);
  messageBridge.dispose();
  window.removeEventListener('message', messageBridge.handler);
});
</script>

<template>
  <div class="legacy-workbench-container">
    <!-- 顶部状态栏与模式区分 -->
    <header class="workbench-header glass-panel">
      <div class="header-left">
        <div class="title-badge">
          <Sparkles :size="18" class="badge-icon" />
          <h2 class="title-text">完整工作台</h2>
          <span class="pro-tag">全功能引擎</span>
        </div>
        <p class="header-desc">
          完整混剪（转场、贴纸、LUT、字幕、音轨等 9 组参数）与全量音视频处理工具 · 侧边栏"快捷入口"提供简化版操作
        </p>
      </div>

      <div class="header-right">
        <!-- 运行状态指示 -->
        <div class="status-indicator" :class="{ ready: isServiceRunning, offline: !isServiceRunning }">
          <span class="status-dot"></span>
          <span class="status-text">
            {{ isServiceRunning ? '原引擎服务在线' : (appStore.legacyChecking ? '检测中...' : '原服务待唤醒') }}
          </span>
          <span v-if="appStore.legacyStatus?.port" class="port-tag">:{{ appStore.legacyStatus.port }}</span>
        </div>

        <button class="action-btn" title="刷新服务状态" :disabled="appStore.legacyChecking" @click="refreshStatus">
          <RotateCw :size="14" :class="{ 'spin-anim': appStore.legacyChecking }" />
          <span>刷新状态</span>
        </button>

        <button class="action-btn primary" title="重新载入工作台" @click="reloadIframe">
          <RotateCw :size="14" />
          <span>重载工作台</span>
        </button>
      </div>
    </header>

    <!-- 工作台主体区域 -->
    <div class="workbench-body">
      <!-- 中间主视图：内嵌原版工作台 iframe 或状态提示卡片 -->
      <main class="workbench-main glass-panel">
        <div v-if="isServiceRunning" class="iframe-wrapper">
          <div v-if="framePolicyStale" class="frame-policy-notice">
            <p class="notice-title">原引擎已就绪，但当前页面还没放行它</p>
            <p class="notice-desc">
              当前文档的 frame 策略只允许 {{ documentFrameOrigins.length ? documentFrameOrigins.join('、') : '同源页面' }}，
              原引擎在 {{ legacyOrigin }}。刷新主文档后即可内嵌工作台；刷新会丢失未保存的表单内容，所以需要你确认。
            </p>
            <button class="action-btn primary" @click="confirmReloadDocument">刷新并加载工作台</button>
          </div>
          <template v-else>
            <p>模块请使用工作台内部菜单切换；旧页面未提供外部导航协议。</p>
            <p v-if="frameError">{{ frameError }}</p>
            <iframe
              ref="iframeRef"
              title="原版专业工作台"
              @error="frameError = '工作台页面加载失败，请重载或重试服务'"
              :src="currentIframeSrc"
              class="legacy-iframe"
              sandbox="allow-scripts allow-forms allow-same-origin allow-popups allow-modals"
            ></iframe>
          </template>
        </div>

        <!-- 服务未就绪时的状态卡片 -->
        <div v-else class="service-pending-card">
          <div class="pending-icon-box">
            <Cpu :size="48" class="pending-icon" />
          </div>
          <h3 class="pending-title">原引擎尚未就绪</h3>
          <p class="pending-desc">
            {{ retryError || appStore.legacyStatus?.error || '请等待服务启动，或点击重试。未就绪不代表功能已完成。' }}
          </p>

          <div class="service-meta-box">
            <div class="meta-row">
              <span class="label">预期服务地址:</span>
              <span class="value">{{ serviceBaseUrl }}</span>
            </div>
            <div class="meta-row">
              <span class="label">已注册原功能:</span>
              <span class="value">{{ appStore.legacyStatus?.module_count ?? '尚未上报' }}</span>
            </div>
            <div class="meta-row">
              <span class="label">运行时模式:</span>
              <span class="value">原兼容运行时 (独立 127.0.0.1 动态端口)</span>
            </div>
          </div>

          <div class="pending-actions">
            <button class="primary-btn" :disabled="retrying || appStore.legacyChecking" @click="retryStart">
              <RotateCw :size="16" />
              <span>启动重试 / 刷新状态</span>
            </button>
          </div>
        </div>
      </main>
    </div>
  </div>
</template>

<style scoped>
.legacy-workbench-container {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 16px 20px;
  gap: 14px;
  box-sizing: border-box;
}

.workbench-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 20px;
  border-radius: 12px;
  background: var(--surface);
  border: 1px solid var(--border);
}

.title-badge {
  display: flex;
  align-items: center;
  gap: 10px;
}

.badge-icon {
  color: var(--primary);
}

.title-text {
  font-size: 18px;
  font-weight: 700;
  margin: 0;
  color: var(--text-primary);
}

.pro-tag {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 4px;
  background: linear-gradient(135deg, var(--primary-light), var(--primary-light));
  color: var(--primary);
  border: 1px solid var(--primary-border);
}

.header-desc {
  margin: 4px 0 0 0;
  font-size: 12px;
  color: var(--text-muted);
}

.header-right {
  display: flex;
  align-items: center;
  gap: 12px;
}

.status-indicator {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  padding: 4px 10px;
  border-radius: 6px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #f59e0b;
}

.status-indicator.ready .status-dot {
  background: #10b981;
  box-shadow: 0 0 6px rgba(16, 185, 129, 0.5);
}

.status-indicator.offline .status-dot {
  background: #ef4444;
}

.port-tag {
  font-family: monospace;
  font-size: 11px;
  color: var(--text-muted);
}

.action-btn {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  font-size: 12px;
  font-weight: 500;
  border-radius: 6px;
  background: var(--surface-muted);
  color: var(--text-primary);
  border: 1px solid var(--border);
  cursor: pointer;
  transition: all 0.2s;
}

.action-btn:hover {
  background: var(--surface-hover);
  border-color: var(--border-hover);
}

.action-btn.primary {
  background: var(--primary);
  color: #fff;
  border-color: var(--primary);
}

.action-btn.primary:hover {
  background: var(--primary-hover);
}

.workbench-body {
  display: flex;
  flex: 1;
  gap: 14px;
  min-height: 0;
}

.modules-sidebar {
  width: 280px;
  min-width: 260px;
  display: flex;
  flex-direction: column;
  padding: 12px;
  border-radius: 12px;
  background: var(--surface);
  border: 1px solid var(--border);
}

.sidebar-filter {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border);
}

.filter-chip {
  font-size: 11px;
  padding: 3px 8px;
  border-radius: 4px;
  background: var(--surface-muted);
  color: var(--text-muted);
  border: 1px solid transparent;
  cursor: pointer;
  transition: all 0.15s;
}

.filter-chip.active {
  background: var(--primary-light);
  color: var(--primary);
  font-weight: 600;
  border-color: var(--primary-border);
}

.module-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  overflow-y: auto;
  flex: 1;
  padding-right: 4px;
}

.module-item-btn {
  text-align: left;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  cursor: pointer;
  transition: all 0.15s;
}

.module-item-btn:hover {
  background: var(--surface-hover);
  border-color: var(--border-hover);
}

.module-item-btn.active {
  background: var(--primary-light);
  border-color: var(--primary);
}

.mod-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 4px;
}

.mod-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.badge-hunjian {
  font-size: 10px;
  background: #f59e0b;
  color: #fff;
  padding: 1px 4px;
  border-radius: 3px;
  font-weight: 700;
}

.mod-groups {
  font-size: 10px;
  color: var(--text-muted);
}

.mod-desc {
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.workbench-main {
  flex: 1;
  border-radius: 12px;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--border);
  position: relative;
  display: flex;
  flex-direction: column;
}

.iframe-wrapper {
  width: 100%;
  height: 100%;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.iframe-wrapper > p { margin: 6px 12px; font-size: 12px; }

.frame-policy-notice {
  margin: 24px;
  padding: 20px 22px;
  border-radius: 10px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: flex-start;
}

.notice-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--text-primary);
}

.notice-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-muted);
}

.legacy-iframe {
  width: 100%;
  flex: 1;
  min-height: 0;
  border: none;
  background: #fff;
}

.service-pending-card {
  margin: auto;
  max-width: 540px;
  padding: 32px;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.pending-icon-box {
  width: 80px;
  height: 80px;
  border-radius: 20px;
  background: var(--primary-light);
  color: var(--primary);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 18px;
}

.pending-title {
  font-size: 20px;
  font-weight: 700;
  color: var(--text-primary);
  margin: 0 0 10px 0;
}

.pending-desc {
  font-size: 13px;
  color: var(--text-muted);
  line-height: 1.6;
  margin: 0 0 24px 0;
}

.service-meta-box {
  width: 100%;
  padding: 14px 16px;
  border-radius: 8px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  margin-bottom: 24px;
  text-align: left;
}

.meta-row {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  padding: 4px 0;
}

.meta-row .label {
  color: var(--text-muted);
}

.meta-row .value {
  color: var(--text-primary);
  font-family: monospace;
}

.pending-actions {
  display: flex;
  gap: 12px;
}

.primary-btn {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 20px;
  border-radius: 8px;
  background: var(--primary);
  color: #fff;
  border: none;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.2s;
}

.primary-btn:hover {
  background: var(--primary-hover);
}

.secondary-btn {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 18px;
  border-radius: 8px;
  background: var(--surface-muted);
  color: var(--text-primary);
  border: 1px solid var(--border);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.spin-anim {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>

