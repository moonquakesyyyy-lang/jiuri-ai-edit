<script setup lang="ts">
import { nextTick, ref, watch } from 'vue';
import { Loader2, PanelsTopLeft, Plus, X } from 'lucide-vue-next';
import { generationStreamApi } from '@/services/generation-stream-api';
import type { CanvasTargetProject, SendToCanvasItem } from '@/types/generation-stream';

const props = defineProps<{
  open: boolean;
  items: SendToCanvasItem[];
}>();

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'sent', result: { session_id: string; canvas_id: string; revision: number; node_ids: string[] }): void;
}>();

const dialogEl = ref<HTMLDialogElement | null>(null);
const targetMode = ref<'new' | 'existing'>('new');
const newTitle = ref('');
const selectedSessionId = ref('');
const selectedCanvasId = ref('');
const targets = ref<CanvasTargetProject[]>([]);
const loadingTargets = ref(false);
const submitting = ref(false);
const errorMsg = ref('');

async function loadTargets() {
  loadingTargets.value = true;
  errorMsg.value = '';
  try {
    const res = await generationStreamApi.listCanvasTargets();
    targets.value = res.targets || [];
    if (targets.value.length > 0 && !selectedSessionId.value) {
      selectedSessionId.value = targets.value[0].session_id;
      selectedCanvasId.value = targets.value[0].canvases[0]?.canvas_id || '';
    }
  } catch (err) {
    errorMsg.value = (err as Error).message || '读取已有画布失败';
  } finally {
    loadingTargets.value = false;
  }
}

function onSelectProject(sessionId: string) {
  selectedSessionId.value = sessionId;
  const proj = targets.value.find((t) => t.session_id === sessionId);
  selectedCanvasId.value = proj?.canvases[0]?.canvas_id || '';
}

async function submit() {
  if (!props.items.length || submitting.value) return;
  submitting.value = true;
  errorMsg.value = '';
  try {
    const res = await generationStreamApi.sendToCanvas({
      target_mode: targetMode.value,
      title: targetMode.value === 'new' ? newTitle.value.trim() : undefined,
      session_id: targetMode.value === 'existing' ? selectedSessionId.value : undefined,
      canvas_id: targetMode.value === 'existing' ? selectedCanvasId.value || undefined : undefined,
      items: props.items,
    });
    emit('sent', res);
    emit('close');
  } catch (err) {
    errorMsg.value = (err as Error).message || '发送到画布失败';
  } finally {
    submitting.value = false;
  }
}

watch(
  () => props.open,
  async (val) => {
    await nextTick();
    const el = dialogEl.value;
    if (!el) return;
    if (val) {
      errorMsg.value = '';
      newTitle.value = (props.items[0]?.prompt || '').trim().slice(0, 20) || '直出作品画布';
      if (!el.open && typeof el.showModal === 'function') {
        el.showModal();
      } else if (!el.open) {
        el.setAttribute('open', 'true');
      }
      void loadTargets();
    } else if (el.open) {
      if (typeof el.close === 'function') el.close();
      else el.removeAttribute('open');
    }
  },
  { immediate: true },
);
</script>

<template>
  <dialog
    ref="dialogEl"
    class="ch-dialog stc-dialog"
    data-testid="send-to-canvas-dialog"
    @cancel.prevent="emit('close')"
  >
    <div class="stc-shell">
      <header class="stc-header">
        <div class="stc-title">
          <PanelsTopLeft :size="17" aria-hidden="true" />
          <h3>发送到创作画布</h3>
          <span class="stc-count">{{ items.length }} 项</span>
        </div>
        <button type="button" class="stc-close" aria-label="关闭弹窗" @click="emit('close')">
          <X :size="16" aria-hidden="true" />
        </button>
      </header>

      <div class="stc-body">
        <div class="stc-mode-tabs" role="group" aria-label="目标画布方式">
          <button
            type="button"
            class="stc-tab"
            :class="{ active: targetMode === 'new' }"
            data-testid="stc-mode-new"
            @click="targetMode = 'new'"
          >
            <Plus :size="14" aria-hidden="true" />新建作品画布
          </button>
          <button
            type="button"
            class="stc-tab"
            :class="{ active: targetMode === 'existing' }"
            data-testid="stc-mode-existing"
            @click="targetMode = 'existing'"
          >
            追加到已有作品
          </button>
        </div>

        <div v-if="targetMode === 'new'" class="stc-field">
          <label for="stc-new-title">作品名称</label>
          <input
            id="stc-new-title"
            v-model="newTitle"
            type="text"
            maxlength="60"
            placeholder="例如：国风咖啡海报分镜"
            data-testid="stc-title-input"
          />
        </div>

        <div v-else class="stc-field">
          <label>选择目标作品</label>
          <p v-if="loadingTargets" class="stc-muted">加载作品列表中…</p>
          <p v-else-if="!targets.length" class="stc-muted">暂无已有作品，请切换为「新建作品画布」。</p>
          <div v-else class="stc-target-list">
            <button
              v-for="t in targets"
              :key="t.session_id"
              type="button"
              class="stc-target-item"
              :class="{ selected: selectedSessionId === t.session_id }"
              @click="onSelectProject(t.session_id)"
            >
              <strong>{{ t.title }}</strong>
              <small>{{ t.canvases.length ? `画布 v${t.canvases[0].revision}` : '将自动初始化画布' }}</small>
            </button>
          </div>
        </div>

        <p v-if="errorMsg" class="stc-error" role="alert">{{ errorMsg }}</p>
      </div>

      <footer class="stc-footer">
        <button type="button" class="stc-btn" @click="emit('close')">取消</button>
        <button
          type="button"
          class="stc-btn stc-btn-primary"
          data-testid="stc-confirm-btn"
          :disabled="submitting || (targetMode === 'existing' && !selectedSessionId)"
          @click="submit"
        >
          <Loader2 v-if="submitting" :size="14" class="stc-spin" aria-hidden="true" />
          <span>{{ submitting ? '发送中…' : '确认发送' }}</span>
        </button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.stc-dialog {
  width: min(460px, 92vw);
  padding: 0;
  border: 1px solid rgba(15, 23, 42, 0.12);
  border-radius: 18px;
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.22);
}
.stc-shell { display: flex; flex-direction: column; }
.stc-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 18px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
}
.stc-title { display: flex; align-items: center; gap: 8px; }
.stc-title h3 { margin: 0; font-size: 15px; font-weight: 650; }
.stc-count {
  font-size: 11px;
  color: #475569;
  background: #f1f5f9;
  padding: 2px 7px;
  border-radius: 999px;
}
.stc-close {
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: #64748b;
  display: grid;
  place-items: center;
  cursor: pointer;
}
.stc-close:hover { background: #f1f5f9; color: #0f172a; }

.stc-body { padding: 16px 18px; display: flex; flex-direction: column; gap: 14px; }
.stc-mode-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  padding: 3px;
  border-radius: 10px;
  background: #f1f5f9;
}
.stc-tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 32px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: #475569;
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
}
.stc-tab.active {
  background: #ffffff;
  color: #0f172a;
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.stc-field { display: flex; flex-direction: column; gap: 6px; }
.stc-field label { font-size: 12.5px; font-weight: 600; color: #334155; }
.stc-field input {
  height: 36px;
  padding: 0 12px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.14);
  font: inherit;
  font-size: 13px;
}
.stc-muted { margin: 4px 0; font-size: 12.5px; color: #64748b; }
.stc-target-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 220px;
  overflow-y: auto;
}
.stc-target-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.09);
  background: #f8fafc;
  text-align: left;
  cursor: pointer;
}
.stc-target-item strong { font-size: 13px; color: #0f172a; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stc-target-item small { font-size: 11px; color: #64748b; flex-shrink: 0; }
.stc-target-item.selected {
  background: #eff6ff;
  border-color: #2563eb;
}
.stc-error { margin: 0; font-size: 12px; color: #dc2626; }

.stc-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 18px;
  border-top: 1px solid rgba(15, 23, 42, 0.07);
}
.stc-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border-radius: 10px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #334155;
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
}
.stc-btn-primary {
  background: #0f172a;
  border-color: #0f172a;
  color: #ffffff;
  font-weight: 600;
}
.stc-btn-primary:disabled { opacity: 0.45; cursor: not-allowed; }
.stc-spin { animation: stc-spin 1s linear infinite; }
@keyframes stc-spin { to { transform: rotate(360deg); } }
</style>
