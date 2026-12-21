<script setup lang="ts">
import { computed } from 'vue';
import { Download, X } from 'lucide-vue-next';
import { useUpdateStore } from '@/stores/update-store';

const update = useUpdateStore();
const canInstall = computed(() => !!update.state?.canInstall);
const notes = computed(() => update.state?.latest?.notes?.trim() || '');
</script>

<template>
  <div v-if="update.showBanner" class="update-banner" data-testid="update-banner">
    <Download :size="15" class="icon" />
    <span class="text">
      <template v-if="canInstall">新版本 {{ update.latestVersion }} 已下载好，重启一下就装上（大约 1 分钟，素材和设置都保留）。</template>
      <template v-else>有新版本 {{ update.latestVersion }}，这份程序不是安装版，请到发布页下载安装包。</template>
      <span v-if="notes" class="notes" :title="notes">更新内容：{{ notes }}</span>
    </span>
    <button v-if="canInstall" class="btn primary" data-testid="update-install" @click="update.install()">重启并更新</button>
    <button v-else-if="update.state?.pageAvailable" class="btn primary" @click="update.openPage()">打开发布页</button>
    <button class="btn ghost" data-testid="update-later" title="这次先不装，下次启动再提醒" @click="update.dismiss()">
      <X :size="14" />
      <span>以后再说</span>
    </button>
  </div>
</template>

<style scoped>
.update-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 16px;
  background: var(--surface-alt);
  border-bottom: 1px solid var(--border);
  color: var(--text-primary);
  font-size: 13px;
}
.icon { flex-shrink: 0; color: var(--text-secondary); }
.text { flex: 1; min-width: 0; display: flex; gap: 12px; align-items: baseline; overflow: hidden; }
.notes { color: var(--text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.btn {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 4px 12px; border-radius: 6px; font-size: 12px; cursor: pointer;
  border: 1px solid var(--border); background: var(--surface); color: var(--text-primary);
  white-space: nowrap;
}
.btn.primary { background: var(--primary); color: var(--primary-fg); border-color: var(--primary); }
.btn.primary:hover { background: var(--primary-hover); }
.btn.ghost { background: transparent; border-color: transparent; color: var(--text-secondary); }
</style>
