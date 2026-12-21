<script setup lang="ts">
import { computed, ref } from 'vue';
import {
  readWorkspaceDraft,
  recoverWorkspaceDraftStorage,
  WORKSPACE_DRAFTS_BACKUP_KEY,
  WORKSPACE_DRAFTS_KEY,
} from '@/utils/workspace-drafts';

const props = defineProps<{ scope: string; document: string; notice: string }>();
const emit = defineEmits<{ retry: [] }>();
const recoveryError = ref('');
const recovered = ref(false);
const storageProbe = computed(() => readWorkspaceDraft(
  props.scope || '__recovery_probe__',
  props.document || '__recovery_probe__',
).notice);
const globalCorrupt = computed(() => !recovered.value
  && /格式无法读取|超出容量|超过容量|容量上限/.test(storageProbe.value));

function recover() {
  if (!globalCorrupt.value) {
    recoveryError.value = '当前是单条草稿内容异常，其他记录已保留；请重试保存或导出记录。';
    return;
  }
  recoveryError.value = recoverWorkspaceDraftStorage();
  if (!recoveryError.value) {
    recovered.value = true;
    emit('retry');
  }
}

function exportBackup() {
  try {
    const backup = localStorage.getItem(WORKSPACE_DRAFTS_BACKUP_KEY);
    const main = localStorage.getItem(WORKSPACE_DRAFTS_KEY);
    const raw = main ?? backup;
    if (raw === null) {
      recoveryError.value = '当前没有可导出的草稿记录。';
      return;
    }
    const url = URL.createObjectURL(new Blob([raw], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = globalCorrupt.value || main === null
      ? 'workspace-drafts-backup.json' : 'workspace-drafts-records.json';
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    recoveryError.value = '';
  } catch {
    recoveryError.value = '备份导出失败，原记录仍保留。';
  }
}
</script>

<template>
  <div v-if="notice" class="draft-recovery" :data-testid="`${document}-draft-recovery`">
    <p role="alert" :data-testid="`${document}-storage-notice`">{{ notice }}</p>
    <button type="button" :data-testid="`${document}-storage-retry`" @click="emit('retry')">重试本地保存</button>
    <button v-if="globalCorrupt" type="button" :data-testid="`${document}-storage-recover`" @click="recover">保留备份并恢复本地存储</button>
    <button type="button" :data-testid="`${document}-storage-export`" @click="exportBackup">导出备份</button>
    <p v-if="recoveryError" role="alert" :data-testid="`${document}-storage-recovery-error`">{{ recoveryError }}</p>
  </div>
</template>

<style scoped>
.draft-recovery { font-size: 12px; overflow-wrap: anywhere; }
.draft-recovery button { margin: 3px 8px 3px 0; padding: 5px 8px; color: var(--text-body); background: var(--surface-card); border: 1px solid var(--border); border-radius: 5px; cursor: pointer; }
</style>
