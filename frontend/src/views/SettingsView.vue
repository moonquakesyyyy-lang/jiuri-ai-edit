<script setup lang="ts">
import { defineAsyncComponent, ref, onMounted } from 'vue';
import { useAppStore } from '@/stores/app-state';
import { apiClient } from '@/services/api-client';
import { desktopBridge } from '@/services/desktop-bridge';
import ChannelHubPanel from '@/components/settings/ChannelHubPanel.vue';
import { Settings, FolderOpen, Save, RotateCw, Download } from 'lucide-vue-next';
import { useUpdateStore } from '@/stores/update-store';
import HypitPaidStatus from '@/components/replicate/hypit/HypitPaidStatus.vue';

const appStore = useAppStore();
const SkillCatalogPanel = defineAsyncComponent(() => import('@/components/settings/SkillCatalogPanel.vue'));
const skillsOpen = ref(false);
const update = useUpdateStore();
const updateToken = ref('');
const savingUpdateToken = ref(false);
const updateTokenFeedback = ref('');

async function saveUpdateToken(clear = false) {
  if (savingUpdateToken.value) return;
  savingUpdateToken.value = true;
  updateTokenFeedback.value = '';
  try {
    const state = await desktopBridge.setUpdateGithubToken(clear ? '' : updateToken.value.trim());
    update.apply(state);
    updateToken.value = '';
    updateTokenFeedback.value = clear ? '令牌已清除' : '令牌已加密保存，可以检查更新了';
  } catch (err) {
    // 不打印输入值，也不把令牌放入 toast 或日志。
    updateTokenFeedback.value = err instanceof Error ? err.message : '保存失败，请稍后重试';
  } finally {
    updateToken.value = '';
    savingUpdateToken.value = false;
  }
}

function updateStatusText(): string {
  const s = update.state;
  if (!s) return '';
  switch (s.status) {
    case 'disabled': return s.message || '自动更新未开启';
    case 'checking': return '正在检查…';
    case 'up-to-date': return '已经是最新版';
    case 'available': return s.canInstall ? `发现新版本 ${s.latest?.version}，准备下载…` : `有新版本 ${s.latest?.version}`;
    case 'downloading': return `正在下载 ${s.latest?.version ?? ''}：${update.progress}%（${(s.received / 1048576).toFixed(0)} / ${(s.total / 1048576).toFixed(0)} MB）`;
    case 'ready': return `新版本 ${s.latest?.version} 已下载好，可以重启更新`;
    case 'installing': return '正在启动安装程序…';
    case 'error': return s.message || '检查更新失败';
    default: return s.checkedAt ? `上次检查：${new Date(s.checkedAt).toLocaleString('zh-CN', { hour12: false })}` : '还没检查过';
  }
}

const loading = ref(true);
const saving = ref(false);
const settingsReady = ref(false);

/**
 * 系统设置（路径 / 主题）。模型配置已整体搬进 ModelHubPanel：
 * 服务商 + 显式协议 + 用途分配，由它自己读写 /settings/models。
 */
const form = ref<{ output_dir: string; theme: 'light' }>({
  output_dir: '',
  theme: 'light',
});

async function loadSettings() {
  loading.value = true;
  try {
    const data = await apiClient.getSettings();
    // 旧配置里的 dark/system 不回显为可选项，运行时统一为浅色。
    form.value = { output_dir: data.output_dir || '', theme: 'light' };
    settingsReady.value = true;
  } catch (err: any) {
    appStore.addToast({
      type: 'error',
      title: '获取配置失败',
      message: err.message || '无法读取配置文件',
    });
  } finally {
    loading.value = false;
  }
}

async function saveSettings() {
  if (loading.value || saving.value || !settingsReady.value) return;
  saving.value = true;
  try {
    await apiClient.updateSettings({ output_dir: form.value.output_dir, theme: form.value.theme });
    appStore.addToast({ type: 'success', title: '系统设置已保存' });
    await appStore.checkHealth();
  } catch (err: any) {
    appStore.addToast({
      type: 'error',
      title: '保存失败',
      message: err.message || '无法保存配置',
    });
  } finally {
    saving.value = false;
  }
}

// 选择输出目录
async function selectOutputDir() {
  if (desktopBridge.isAvailable()) {
    const dir = await desktopBridge.pickDirectory();
    if (dir) {
      form.value.output_dir = dir;
    }
  } else {
    appStore.addToast({
      type: 'warning',
      title: '桌面原生桥未就绪',
      message: '请手动输入目录路径或在桌面版窗口中选择',
    });
  }
}

onMounted(() => {
  loadSettings();
});
</script>

<template>
  <div class="settings-view custom-scroll">
    <!-- 顶部标题 -->
    <header class="settings-header glass-panel">
      <div class="header-left">
        <div class="title-row">
          <Settings :size="20" class="title-icon" />
          <h2 class="title-text">模型与系统配置</h2>
        </div>
      </div>
    </header>

    <div class="settings-grid">
      <!-- 模块 1：渠道—模型—协议插件配置中心（主从两栏） -->
      <ChannelHubPanel />

      <details class="settings-card" data-testid="skill-settings" @toggle="skillsOpen = ($event.target as HTMLDetailsElement).open">
        <summary class="card-header">技能指引与版本管理</summary>
        <SkillCatalogPanel v-if="skillsOpen" />
      </details>

      <!-- 模块 2：系统输出与路径设置 -->
      <section class="settings-card glass-panel">
        <div class="card-header">
          <div class="card-title">
            <FolderOpen :size="18" class="card-icon" />
            <span>系统与存储路径</span>
          </div>
          <div class="header-actions">
            <button class="btn secondary" :disabled="loading || saving" @click="loadSettings">
              <RotateCw :size="14" :class="{ 'spin-anim': loading }" />
              <span>重新加载</span>
            </button>
            <button class="btn primary" data-testid="system-save" :disabled="loading || saving || !settingsReady" @click="saveSettings">
              <Save :size="14" />
              <span>保存系统设置</span>
            </button>
          </div>
        </div>

        <p v-if="loading" class="card-body" role="status" data-testid="system-loading">正在读取系统设置…</p>
        <fieldset class="card-body system-fields" :disabled="loading || saving || !settingsReady">
          <div class="form-item">
            <label class="form-label">成片默认输出目录</label>
            <div class="path-input-group">
              <input
                v-model="form.output_dir"
                type="text"
                class="form-input"
                placeholder="D:\九日AI剪辑输出 (留空使用默认目录)"
              />
              <button class="btn select-btn" @click="selectOutputDir">
                <FolderOpen :size="14" />
                <span>选择目录</span>
              </button>
            </div>
          </div>

          <div class="form-item">
            <label class="form-label">界面主题</label>
            <span class="field-hint" data-testid="theme-fixed-light">界面固定为浅色主题</span>
          </div>
        </fieldset>
      </section>

      <!-- 付费生成模型：只读状态。当前没有云端凭据，出片走纯本地渲染、零费用。 -->
      <section class="settings-card glass-panel">
        <div class="card-body">
          <HypitPaidStatus />
        </div>
      </section>

      <!-- 模块 3：软件更新 -->
      <section v-if="update.state" class="settings-card glass-panel" data-testid="update-card">
        <div class="card-header">
          <div class="card-title">
            <Download :size="18" class="card-icon" />
            <span>软件更新</span>
          </div>
          <span class="status-badge ok">当前版本 {{ update.state.current }}</span>
        </div>
        <div class="card-body">
          <div class="form-item">
            <span class="field-hint" data-testid="update-status">{{ updateStatusText() }}</span>
            <span v-if="update.supported" class="field-hint">
              {{ update.state.requiresToken === false
                ? `程序每 6 小时自动从官方更新源（${update.state.source}）检查一次，有新版会在后台断点续传下载，下好后页面顶部提示「重启并更新」。`
                : '程序每 6 小时自动从 GitHub 检查一次，有新版会在后台下载，下好后页面顶部提示「重启并更新」。' }}
            </span>
            <span v-if="update.state.latest?.notes && update.state.status !== 'up-to-date'" class="field-hint">
              更新内容：{{ update.state.latest.notes }}
            </span>
          </div>
          <div v-if="update.state.requiresToken !== false" class="form-item">
            <label for="update-github-token">GitHub 更新验证令牌</label>
            <span class="field-hint" data-testid="update-token-status">
              {{ update.state.tokenConfigured ? '已配置（安全保存，不回显）' : '未配置；公开更新源可留空' }}
            </span>
            <input id="update-github-token" v-model="updateToken" class="form-input" type="password" autocomplete="new-password"
              spellcheck="false" data-testid="update-token-input"
              :placeholder="update.state.tokenConfigured ? '填写新令牌以替换' : '粘贴有更新仓库读取权限的 GitHub 令牌'"
              :disabled="savingUpdateToken || ['checking', 'downloading', 'installing'].includes(update.status)"
              @keydown.enter.prevent="updateToken.trim() && saveUpdateToken()" />
            <span class="field-hint">用于读取私有仓库的更新包。细粒度令牌只需授予更新仓库 Contents（内容）读取权限，并确保令牌未过期、已通过组织授权。</span>
            <div class="update-actions" style="display: flex">
              <button class="btn secondary" data-testid="update-token-save"
                :disabled="!updateToken.trim() || savingUpdateToken || ['checking', 'downloading', 'installing'].includes(update.status)"
                @click="saveUpdateToken()">{{ savingUpdateToken ? '正在保存…' : '保存令牌' }}</button>
              <button class="btn secondary" data-testid="update-token-clear"
                :disabled="!update.state.tokenConfigured || savingUpdateToken || ['checking', 'downloading', 'installing'].includes(update.status)"
                @click="saveUpdateToken(true)">清除令牌</button>
            </div>
            <span v-if="updateTokenFeedback || update.state.tokenMessage" class="field-hint" role="status" data-testid="update-token-feedback">{{ updateTokenFeedback || update.state.tokenMessage }}</span>
          </div>
          <div class="form-item update-actions">
            <button
              class="btn secondary"
              data-testid="update-check"
              :disabled="!update.supported || ['checking', 'downloading', 'installing'].includes(update.status)"
              @click="update.check()"
            >
              <RotateCw :size="14" :class="{ 'spin-anim': update.status === 'checking' }" />
              <span>检查更新</span>
            </button>
            <button v-if="update.status === 'ready'" class="btn primary" @click="update.install()">
              <span>重启并更新</span>
            </button>
            <button v-if="update.status === 'available' && !update.state.canInstall && update.state.pageAvailable" class="btn secondary" @click="update.openPage()">
              <span>打开发布页</span>
            </button>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.update-actions {
  flex-direction: row;
  gap: 8px;
}

.settings-view {
  display: flex;
  flex-direction: column;
  padding: 18px 24px;
  gap: 16px;
  height: 100%;
  box-sizing: border-box;
  overflow-y: auto;
}

.settings-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px;
  border-radius: 12px;
  background: var(--surface);
  border: 1px solid var(--border);
}

.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.title-icon {
  color: var(--primary);
}

.title-text {
  font-size: 18px;
  font-weight: 700;
  margin: 0;
  color: var(--text-primary);
}

.title-desc {
  font-size: 12px;
  color: var(--text-muted);
  margin: 4px 0 0 0;
}

.header-actions {
  display: flex;
  gap: 10px;
}

.btn {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 14px;
  font-size: 13px;
  font-weight: 500;
  border-radius: 6px;
  cursor: pointer;
  border: 1px solid var(--border);
  transition: all 0.2s;
}

.btn.primary {
  background: var(--primary);
  color: #fff;
  border-color: var(--primary);
}

.btn.primary:hover {
  background: var(--primary-hover);
}

.btn.secondary {
  background: var(--surface-muted);
  color: var(--text-primary);
}

.btn.secondary:hover {
  background: var(--surface-hover);
}

.settings-grid {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 1080px;
}

.settings-card {
  padding: 20px;
  border-radius: 12px;
  background: var(--surface);
  border: 1px solid var(--border);
}

.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 14px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--border);
}

.card-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.card-icon {
  color: var(--primary);
}

.status-badge {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  padding: 3px 8px;
  border-radius: 4px;
  font-weight: 500;
}

.status-badge.ok {
  background: rgba(16, 185, 129, 0.15);
  color: #10b981;
}

.card-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.system-fields {
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}

.form-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.form-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
}

.form-input {
  width: 100%;
  padding: 9px 12px;
  font-size: 13px;
  border-radius: 6px;
  background: var(--surface-muted);
  color: var(--text-primary);
  border: 1px solid var(--border);
  box-sizing: border-box;
}

.form-input:focus {
  outline: none;
  border-color: var(--primary);
}

.field-hint {
  font-size: 11px;
  color: var(--text-muted);
}

.path-input-group {
  display: flex;
  gap: 8px;
}

.select-btn {
  white-space: nowrap;
  background: var(--surface-muted);
  color: var(--text-primary);
}

.spin-anim {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
