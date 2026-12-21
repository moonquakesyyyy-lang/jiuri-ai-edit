<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useAppStore } from '@/stores/app-state';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { apiClient } from '@/services/api-client';
import { desktopBridge } from '@/services/desktop-bridge';
import { legacyApi } from '@/services/legacy-api';
// Hypit 署名（许可证 1(c)：任何面向用户的界面都不得删改其名称/LOGO/版权）
import HypitAttribution from '@/components/replicate/hypit/HypitAttribution.vue';
import BrandLogo from '@/components/common/BrandLogo.vue';
import { Database, Activity, Minus, Square, X } from 'lucide-vue-next';

const appStore = useAppStore();
const sessionStore = useAgentSessionStore();

/**
 * 版本单源：只认真实注入的 `window.__JIURI_BOOTSTRAP__.appVersion`
 * （backend/jiuri/api.py `_bootstrap_payload` 写入，dev 模式由 desktop/main.py 注入）。
 * 取不到就显示 `v—`，绝不回落成写死的版本号。
 */
const desktopVersion = computed(() => {
  const raw = String(window.__JIURI_BOOTSTRAP__?.appVersion ?? '').trim();
  if (!raw) return '';
  return /^v/i.test(raw) ? raw : `v${raw}`;
});

const buildId = computed(() => String(window.__JIURI_BOOTSTRAP__?.buildId ?? '').trim());

const versionTag = computed(() => desktopVersion.value || 'v—');
const versionTitle = computed(() =>
  desktopVersion.value
    ? '点击查看桌面版本、构建标识与引擎版本'
    : '未注入 __JIURI_BOOTSTRAP__.appVersion，因此只显示占位'
);

const aboutOpen = ref(false);
const aboutWrapRef = ref<HTMLElement | null>(null);
const aboutLoading = ref(false);
const aboutError = ref('');
const engineVersion = ref('');
const compatVersion = ref('');

/**
 * 引擎版本来自 `/legacy/status` 原文：`sourceVersion`（原引擎）与
 * `compatLayerVersion`（兼容层，desktop/legacy_supervisor.py:237-238）。
 * 归一化后的 `LegacyServiceInfo` 只保留 `version`，所以这里读原始体。
 */
async function loadEngineVersions() {
  if (aboutLoading.value) return;
  aboutLoading.value = true;
  aboutError.value = '';
  try {
    const raw = await legacyApi.legacyStatusRaw();
    engineVersion.value =
      String(raw?.sourceVersion ?? '') ||
      String(raw?.version ?? '') ||
      appStore.legacyStatus?.version ||
      '';
    compatVersion.value = String(raw?.compatLayerVersion ?? '') || '';
  } catch (err) {
    engineVersion.value = appStore.legacyStatus?.version || '';
    compatVersion.value = '';
    aboutError.value = (err as Error).message || '引擎版本读取失败';
  } finally {
    aboutLoading.value = false;
  }
}

function toggleAbout() {
  aboutOpen.value = !aboutOpen.value;
  if (aboutOpen.value) void loadEngineVersions();
}

/**
 * 冷启动时原引擎要 20~30 秒才起来（实测 23 秒）。旧文案只会说「基础剪辑可用 · AI 未就绪」，
 * 用户看不出是在启动还是已经失败。这里只把「还在启动」单独标出来并给出已等秒数，
 * 失败/停止仍走原来的黄色提示（带错误原因），不会把真故障伪装成「再等等」。
 */
const legacyStarting = computed(() => {
  const s = appStore.legacyStatus;
  if (!s) return true;
  if (s.available) return false;
  return s.status === 'starting';
});

const waitingForLegacy = computed(() =>
  !appStore.healthLoading && !appStore.healthError && !!appStore.health
  && appStore.legacyStatus?.available !== true && legacyStarting.value
);

const waitedSeconds = ref(0);
let waitTimer: ReturnType<typeof setInterval> | null = null;
let waitSince = 0;

function stopWaitTimer() {
  if (waitTimer) clearInterval(waitTimer);
  waitTimer = null;
}

watch(waitingForLegacy, (waiting) => {
  stopWaitTimer();
  waitedSeconds.value = 0;
  if (!waiting) return;
  waitSince = Date.now();
  waitTimer = setInterval(() => {
    waitedSeconds.value = Math.floor((Date.now() - waitSince) / 1000);
  }, 1000);
}, { immediate: true });

function handleWindowPointerDown(e: MouseEvent) {
  if (!aboutOpen.value) return;
  if (aboutWrapRef.value && !aboutWrapRef.value.contains(e.target as Node)) {
    aboutOpen.value = false;
  }
}

function handleWindowKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && aboutOpen.value) {
    aboutOpen.value = false;
  }
}

onBeforeUnmount(() => {
  stopWaitTimer();
  window.removeEventListener('mousedown', handleWindowPointerDown);
  window.removeEventListener('keydown', handleWindowKeydown);
});

watch(() => sessionStore.sessionId, () => apiClient.clearAuthenticatedBlobCache());
onMounted(() => {
  apiClient.clearAuthenticatedBlobCache();
  window.addEventListener('mousedown', handleWindowPointerDown);
  window.addEventListener('keydown', handleWindowKeydown);
});

const healthStatus = computed(() => {
  if (appStore.healthLoading) {
    return { text: '服务探查中...', class: 'status-checking' };
  }
  if (appStore.healthError) {
    return { text: '服务离线 (点击重试)', class: 'status-offline' };
  }
  if (appStore.isMockMode) {
    return { text: 'Mock 契约模式', class: 'status-warning' };
  }
  const h = appStore.health;
  if (!h) {
    return { text: '服务未连接', class: 'status-checking' };
  }
  // 前后端错配时缺接口，任何「就绪」都是假的
  if (appStore.versionMismatch) {
    return { text: '前后端版本不一致，请重新安装', class: 'status-offline', title: appStore.versionMismatch };
  }
  const ffmpegOk = Boolean(h.ffmpeg_available ?? h.engine?.ffmpeg_available);
  const mixOk = Boolean(h.capabilities?.mix?.available);
  if (!(ffmpegOk && mixOk)) {
    return { text: '引擎功能受限', class: 'status-warning' };
  }
  // 「引擎就绪」= 基础剪辑 + 原引擎已连接 + 出方案的模型可用；否则分级显示
  const legacyOk = appStore.legacyStatus?.available === true;
  const ai = appStore.aiReady;
  if (legacyOk && ai?.ready) {
    return { text: '引擎就绪', class: 'status-online' };
  }
  if (!legacyOk && legacyStarting.value) {
    const secs = waitedSeconds.value;
    return {
      text: secs > 0 ? `原引擎启动中 · 已等待 ${secs} 秒` : '原引擎启动中…',
      class: 'status-checking',
      title: '原引擎冷启动约需 20~30 秒；期间基础剪辑仍可用',
    };
  }
  const reason = !legacyOk
    ? (appStore.legacyStatus?.error || '原引擎未连接')
    : (ai?.reason || '出方案的模型未就绪');
  return { text: '基础剪辑可用 · AI 未就绪', class: 'status-warning', title: reason };
});

const healthTitle = computed(() => {
  if (appStore.healthError) return `连接异常: ${appStore.healthError} (点击立即重试)`;
  const extra = (healthStatus.value as { title?: string }).title;
  return extra ? `${extra}（点击重新检查）` : '后端引擎状态正常';
});

function handleMinimize() {
  desktopBridge.minimize();
}

function handleToggleMaximize() {
  desktopBridge.toggleMaximize();
}

function handleClose() {
  desktopBridge.close();
}

function handleMouseDownDrag(e: MouseEvent) {
  // Electron 用 -webkit-app-region: drag，交给系统处理；只有 pywebview 需要原生调用
  if (e.button === 0 && desktopBridge.getHost() !== 'electron') {
    desktopBridge.dragWindow();
  }
}

const isElectronHost = computed(() => desktopBridge.getHost() === 'electron');
</script>

<template>
  <header class="titlebar" :class="{ 'electron-drag': isElectronHost }">
    <!-- 左侧：品牌 + 版本（整块可拖动，版本号除外） -->
    <div class="app-title-drag drag-region" @mousedown="handleMouseDownDrag">
      <BrandLogo :size="17" class="brand-mark" />
      <span class="app-name">九日AI剪辑</span>
      <!-- 版本号可点开「关于」：桌面版本 + 引擎版本 + 兼容层版本 -->
      <div ref="aboutWrapRef" class="about-wrap no-drag" @mousedown.stop>
        <button
          type="button"
          class="version-tag"
          :class="{ placeholder: !desktopVersion, open: aboutOpen }"
          :aria-expanded="aboutOpen"
          :title="versionTitle"
          @click="toggleAbout"
        >
          {{ versionTag }}
        </button>
        <div v-if="aboutOpen" class="about-pop" @mousedown.stop>
          <div class="about-row">
            <span class="about-key">桌面版本</span>
            <span class="about-val">{{ desktopVersion || '未注入' }}</span>
          </div>
          <div class="about-row">
            <span class="about-key">构建标识</span>
            <span class="about-val">{{ buildId || '未注入' }}</span>
          </div>
          <div class="about-row">
            <span class="about-key">引擎版本</span>
            <span class="about-val">
              <template v-if="aboutLoading">读取中…</template>
              <template v-else-if="engineVersion">
                {{ engineVersion
                }}<span v-if="compatVersion" class="about-sub">（兼容层 {{ compatVersion }}）</span>
              </template>
              <template v-else>未就绪</template>
            </span>
          </div>
          <p v-if="aboutError" class="about-note">{{ aboutError }}</p>
          <p v-else-if="!desktopVersion" class="about-note">
            页面未注入 appVersion，版本号显示占位而不是写死。
          </p>
          <!-- 署名：许可证 1(c) 要求所有面向用户的界面保留，不得删改 -->
          <HypitAttribution compact />
          <button type="button" class="about-close" @click="aboutOpen = false">关闭</button>
        </div>
      </div>
    </div>

    <!-- 右侧：健康状态、Mock 切换、主题切换 -->
    <div class="right-actions no-drag">
      <!-- 引擎能力健康指示 -->
      <div
        class="health-indicator"
        :class="{ clickable: healthStatus.class !== 'status-online' }"
        :title="healthTitle"
        data-testid="engine-status"
        @click="healthStatus.class !== 'status-online' ? appStore.checkHealth() : null"
      >
        <span class="status-dot" :class="healthStatus.class"></span>
        <span class="status-text">{{ healthStatus.text }}</span>
      </div>

      <!-- Mock 切换开关：仅在开发调试环境下允许出现，生产模式严格隐藏 -->
      <button
        v-if="appStore.canToggleMock"
        class="action-btn"
        :class="{ active: appStore.isMockMode }"
        :title="appStore.isMockMode ? '当前为本地 Mock 模式，点击切换真实服务' : '当前连接真实服务，点击开启 Mock 模式'"
        @click="appStore.toggleMockMode()"
      >
        <Database :size="14" />
        <span>{{ appStore.isMockMode ? 'Mock: 开' : 'Mock: 关' }}</span>
      </button>

      <!-- 重新探查健康检查 -->
      <button class="action-btn" title="刷新服务健康状态" @click="appStore.checkHealth()">
        <Activity :size="14" />
      </button>

    </div>

    <!-- 右侧：Windows 风格窗口控制（最小化 / 最大化 / 关闭） -->
    <div class="window-controls no-drag">
      <button class="win-btn" title="最小化" @click="handleMinimize">
        <Minus :size="14" :stroke-width="1.5" />
      </button>
      <button class="win-btn" title="最大化/还原" @click="handleToggleMaximize">
        <Square :size="11" :stroke-width="1.5" />
      </button>
      <button class="win-btn win-close" title="关闭窗口" @click="handleClose">
        <X :size="15" :stroke-width="1.5" />
      </button>
    </div>
  </header>
</template>

<style scoped>
.titlebar {
  height: 36px;
  min-height: 36px;
  display: flex;
  align-items: stretch;
  padding: 0 0 0 12px;
  background: var(--bg-nav);
  border-bottom: 1px solid var(--border);
  z-index: 100;
  user-select: none;
}

/* Electron 无边框窗口：整条顶栏可拖动，交互控件必须显式 no-drag */
.titlebar.electron-drag {
  -webkit-app-region: drag;
}

.titlebar.electron-drag .no-drag,
.titlebar.electron-drag button,
.titlebar.electron-drag .about-wrap,
.titlebar.electron-drag .health-indicator {
  -webkit-app-region: no-drag;
}

.no-drag {
  cursor: default;
}

/* Windows 风格：46×36 的实体按钮，紧贴右上角，按钮之间不留缝 */
.window-controls {
  display: flex;
  align-items: stretch;
  gap: 0;
  flex-shrink: 0;
  margin-left: 8px;
}

.win-btn {
  width: 46px;
  min-width: 24px;
  min-height: 24px;
  flex: 0 0 46px;
  border: none;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: default;
  background: transparent;
  color: var(--text-body);
  padding: 0;
  transition: background-color 0.1s ease;
}

.win-btn:hover {
  background: var(--active-bg);
}

.win-btn:active {
  background: var(--hover-bg);
}

.win-close:hover {
  background: #c42b1c;
  color: #ffffff;
}

.win-close:active {
  background: #b3271a;
  color: #ffffff;
}

.app-title-drag {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.brand-mark {
  flex-shrink: 0;
}

.app-name {
  font-size: 12px;
  font-weight: 550;
  color: var(--text-body);
  flex-shrink: 0;
  white-space: nowrap;
}

.app-title-drag { flex-shrink: 1; }
.right-actions { flex: 0 0 auto; }

@media (max-width: 520px) {
  .titlebar { padding-left: 6px; overflow: hidden; }
  .app-title-drag { gap: 3px; overflow: hidden; }
  .app-name { max-width: 56px; overflow: hidden; text-overflow: ellipsis; font-size: 11px; }
  .version-tag { min-width: 20px; padding: 0 2px; font-size: 9px; }
  .right-actions { gap: 0; min-width: 0; flex-shrink: 1; overflow: hidden; }
  .health-indicator { gap: 3px; padding: 0 4px; font-size: 10px; white-space: nowrap; min-width: 0; overflow: hidden; }
  .health-indicator .status-text { max-width: 96px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .action-btn { gap: 2px; padding: 0 3px; font-size: 10px; white-space: nowrap; flex-shrink: 0; }
  .window-controls { margin-left: 2px; }
  .win-btn { width: 28px; flex-basis: 28px; }
}

.version-tag {
  box-sizing: border-box;
  min-width: 24px;
  min-height: 24px;
  font-size: 11px;
  padding: 0 6px;
  border-radius: 4px;
  background: transparent;
  color: var(--text-muted);
  border: 1px solid transparent;
  font-family: inherit;
  cursor: pointer;
}

.version-tag:hover {
  color: var(--text-title);
  background: var(--hover-bg);
}
.version-tag.placeholder {
  color: var(--text-muted);
  border-style: dashed;
  cursor: help;
}

.about-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.about-pop {
  position: absolute;
  top: 30px;
  left: 0;
  transform-origin: top left;
  z-index: 200;
  min-width: 248px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 7px;
  background: var(--glass-surface);
  -webkit-backdrop-filter: var(--glass-blur);
  backdrop-filter: var(--glass-blur);
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-card);
  box-shadow: var(--glass-shadow);
  cursor: default;
  user-select: text;
}

@media (prefers-reduced-motion: no-preference) {
  .about-pop {
    animation: pop-in var(--dur-base) var(--ease-ui) both;
  }
}

@keyframes pop-in {
  from {
    opacity: 0;
    transform: translateY(-4px) scale(0.98);
  }
}

.about-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  font-size: 11px;
}

.about-key {
  color: var(--text-muted);
  white-space: nowrap;
}

.about-val {
  color: var(--text-title);
  font-weight: 600;
  word-break: break-all;
  text-align: right;
}

.about-note {
  margin: 0;
  font-size: 10.5px;
  color: var(--text-muted);
  line-height: 1.5;
}

.about-sub {
  color: var(--text-muted);
  font-weight: 400;
}

.about-close {
  box-sizing: border-box;
  min-width: 24px;
  min-height: 24px;
  align-self: flex-end;
  padding: 2px 8px;
  font-size: 10.5px;
  font-family: inherit;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: 4px;
  cursor: pointer;
}

.about-close:hover {
  color: var(--text-hero);
}

.right-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}

.health-indicator {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 8px;
  border-radius: 4px;
  font-size: 12px;
  color: var(--text-sub);
  transition: background-color var(--dur-fast) var(--ease-ui), color var(--dur-fast) var(--ease-ui);
}

.health-indicator.clickable {
  cursor: pointer;
}

.health-indicator.clickable:hover {
  background: var(--hover-bg);
  color: var(--text-title);
}

.health-indicator.clickable:has(.status-offline):hover {
  background: var(--danger-light);
  color: var(--danger-text);
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.status-online { background: var(--success); }
.status-warning { background: var(--warning); }
.status-offline { background: var(--danger); }
.status-checking { background: var(--text-muted); }

@media (prefers-reduced-motion: no-preference) {
  .status-checking {
    animation: pulse 1.2s ease-in-out infinite alternate;
  }
}

@keyframes pulse {
  0% { opacity: 0.4; }
  100% { opacity: 1; }
}

.action-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-width: 28px;
  height: 28px;
  padding: 0 6px;
  border-radius: 4px;
  border: none;
  background: transparent;
  color: var(--text-sub);
  font-family: inherit;
  font-size: 12px;
  cursor: pointer;
}

.action-btn:hover {
  background: var(--hover-bg);
  color: var(--text-title);
}

.action-btn.active {
  background: var(--active-bg);
  color: var(--text-title);
}
</style>
